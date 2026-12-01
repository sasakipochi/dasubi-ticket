"""一般販売 (Stripe Checkout)。

流れ:
1. start_checkout: 座席をロックして注文 (支払い待ち) と仮押さえのチケットを作る (ここで席が確保される)。
   コミット後、注文由来の冪等キーで Checkout Session を作る。Stripe と通信している間は DB のロックを持たない。
2. fulfill: Webhook (checkout.session.completed) と、支払い後に戻った画面と、定期の照合の3か所から呼ぶ。
   注文行をロックし、セッション・金額・通貨・支払い状態・本番/テストを確かめてから発券する。何度呼ばれても1回だけ発券。
3. release: Stripe でセッションが「未払いのまま期限切れ」になったと確かめてから、仮押さえを解放する。
   決済画面から戻っただけでは解放しない。Stripe と通信できないときは解放を保留する。
4. reconcile: 定期処理。作成結果が分からないセッションを同じ冪等キーで作り直して回復し、
   Webhook が届いていない支払い済み・期限切れの注文を照合する。
"""
import logging

import stripe
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import mailer
from .models import Order, Performance, Seat, Ticket, TicketEvent
from .services import OrderError, SeatTaken, _unique_order_number

log = logging.getLogger(__name__)


def enabled():
    return bool(settings.STRIPE_SECRET_KEY)


def client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY, max_network_retries=2)


def _d(obj):
    """Stripe のオブジェクトを dict にする (新しい stripe ライブラリの StripeObject は dict として読めない)。"""
    return obj.to_dict() if hasattr(obj, "to_dict") else obj


def _retrieve(sid):
    return _d(client().v1.checkout.sessions.retrieve(sid))


def _expire(sid):
    return _d(client().v1.checkout.sessions.expire(sid))


# --- 1. 仮押さえと決済画面 -----------------------------------------------------------

def hold_seats(user, performance, seat_ids, request_key, buyer_name):
    """座席を仮押さえして、支払い待ちの注文を作る (同じ request_key なら同じ注文を返す)。"""
    existing = Order.objects.filter(request_key=request_key).first()
    if existing:
        if existing.user_id != user.id:
            raise OrderError("このお申し込みは処理できません。")
        return existing
    if performance.general_state != Performance.STATE_OPEN:
        raise OrderError("現在、一般販売を受け付けていません。")
    seat_ids = sorted(set(int(i) for i in seat_ids))
    n = len(seat_ids)
    if n == 0:
        raise OrderError("座席を選んでください。")
    if n > performance.general_max_per_order:
        raise OrderError(f"1回にご購入できるのは {performance.general_max_per_order} 枚までです。")
    blocks = set(performance.general_block_list())
    try:
        with transaction.atomic():
            seats = list(Seat.objects.select_for_update().filter(id__in=seat_ids, performance=performance).order_by("id"))
            if len(seats) != n:
                raise OrderError("選んだ座席が見つかりません。選び直してください。")
            for s in seats:
                if not s.sellable or s.block not in blocks:
                    raise SeatTaken(f"{s.label} はご購入できない席です。選び直してください。")
            if Ticket.objects.filter(seat_id__in=seat_ids, status__in=Ticket.ACTIVE).exists():
                raise SeatTaken("選んだ座席の一部が、ほかの方のお申し込みで埋まりました。空いている席を選び直してください。")
            now = timezone.now()
            order = Order.objects.create(
                number=_unique_order_number(), performance=performance, user=user, kind=Order.KIND_PAID,
                status=Order.STATUS_PENDING, quantity=n, amount=performance.price * n, buyer_name=buyer_name,
                buyer_email=user.email, request_key=request_key,
                # Stripe の期限は 30 分以上。秒を切り捨て、作り直しても同じ値になるようにする
                checkout_expires_at=_new_deadline(),
            )
            for s in seats:
                Ticket.objects.create(order=order, seat=s, status=Ticket.STATUS_HELD)
            return order
    except IntegrityError:
        existing = Order.objects.filter(request_key=request_key, user=user).first()
        if existing:
            return existing
        raise SeatTaken("選んだ座席の一部が、ほかの方のお申し込みで埋まりました。空いている席を選び直してください。")


def _session_params(order):
    seats = ", ".join(t.seat.label for t in order.tickets.select_related("seat").order_by("seat_id"))
    perf = order.performance
    return {
        "mode": "payment",
        "allowed_payment_method_types": ["card"],  # 2026-09-30 以降の API では payment_method_types は使えない
        "line_items": [{
            "quantity": order.quantity,
            "price_data": {
                "currency": "jpy",
                "unit_amount": perf.price,
                "product_data": {"name": f"{perf.title}（全席指定）", "description": seats[:500]},
            },
        }],
        "customer_email": order.buyer_email,
        "client_reference_id": order.number,
        "metadata": {"order": order.number},
        "payment_intent_data": {"metadata": {"order": order.number}},
        "expires_at": int(order.checkout_expires_at.timestamp()),
        "success_url": f"{settings.SITE_URL}/order/{order.number}/?paid=1",
        "cancel_url": f"{settings.SITE_URL}/order/{order.number}/",
        "locale": "ja",
    }


def _idem_key(order, params):
    """注文番号 + 要求内容の指紋。同じ内容なら同じキー (応答が失われても同じセッションが返る)。

    Stripe は失敗した要求もキーに結び付けて覚えるので、プログラムの修正で要求内容が変わったときに
    同じキーのままだと作り直せなくなる。内容が変わったときだけ別のキーになるようにする。
    """
    import hashlib
    import json
    digest = hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return f"dasubi-checkout-{order.number}-{digest}"


def _new_deadline():
    return (timezone.now() + timezone.timedelta(minutes=settings.CHECKOUT_MINUTES, seconds=60)).replace(microsecond=0)


def create_session(order, extend=True):
    """Checkout Session を作る。同じ内容なら同じ冪等キーなので、何度呼んでも同じセッションが返る。

    extend=True (購入者が「支払いへ進む」を押したとき): 期限まで 30 分を切っていたら、仮押さえを今から延ばす
    (Stripe は作成から 30 分以上先の期限しか受け付けない)。定期の照合では延ばさない。
    """
    if order.stripe_session_id and order.checkout_url:
        return order.checkout_url
    if extend and order.checkout_expires_at < timezone.now() + timezone.timedelta(minutes=30, seconds=30):
        with transaction.atomic():
            o = Order.objects.select_for_update().get(id=order.id)
            if o.status != Order.STATUS_PENDING or o.stripe_session_id:
                raise OrderError("この注文は支払いに進めません。")
            o.checkout_expires_at = _new_deadline()
            o.save(update_fields=["checkout_expires_at"])
            order.checkout_expires_at = o.checkout_expires_at
    params = _session_params(order)
    sess = _d(client().v1.checkout.sessions.create(params=params, options={"idempotency_key": _idem_key(order, params)}))
    sid, url = sess["id"], sess.get("url") or ""  # StripeObject も dict と同じように読める
    Order.objects.filter(id=order.id).update(stripe_session_id=sid, checkout_url=url)
    order.stripe_session_id, order.checkout_url = sid, url
    return order.checkout_url


# --- 2. 発券 ---------------------------------------------------------------------

def _check(order, sess):
    """セッションが、この注文のものとして正しく支払われているか。問題があれば理由を返す。"""
    if sess.get("id") != order.stripe_session_id:
        return "セッション ID が注文と一致しない"
    if bool(sess.get("livemode")) != settings.STRIPE_LIVEMODE:
        return "本番/テストの区別が一致しない"
    if (sess.get("metadata") or {}).get("order") != order.number:
        return "注文番号が一致しない"
    if sess.get("currency") != "jpy" or sess.get("amount_total") != order.amount:
        return f"金額が一致しない (Stripe {sess.get('amount_total')} {sess.get('currency')} / 注文 {order.amount})"
    if sess.get("payment_status") != "paid":
        return "支払いが完了していない"
    return None


def fulfill(order_number, sess):
    """支払い済みのセッションを受けて発券する。何度呼ばれても発券は1回。"""
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(number=order_number).first()
        if order is None:
            log.warning("fulfill: 注文が見つからない %s", order_number)
            return "no-order"
        if order.status == Order.STATUS_CONFIRMED:
            return "already"
        problem = _check(order, sess)
        if problem == "支払いが完了していない":
            return "unpaid"
        if problem:
            _review(order, problem)
            return "review"
        if order.status != Order.STATUS_PENDING:
            # 期限切れで解放した後に支払いが届いた (通常は起こらない)。席は他の人に渡っている可能性がある
            _review(order, f"{order.get_status_display()} の注文に支払いが届いた。返金または席の手配が必要")
            return "review"
        tickets = list(order.tickets.select_for_update().filter(status=Ticket.STATUS_HELD))
        if len(tickets) != order.quantity:
            _review(order, "仮押さえのチケット数が注文と一致しない")
            return "review"
        now = timezone.now()
        Ticket.objects.filter(id__in=[t.id for t in tickets]).update(status=Ticket.STATUS_VALID)
        pi = sess.get("payment_intent")
        Order.objects.filter(id=order.id).update(
            status=Order.STATUS_CONFIRMED, confirmed_at=now, paid_at=now,
            stripe_payment_intent=(pi if isinstance(pi, str) else (pi or {}).get("id", "")) or "")
        for t in tickets:
            t.status = Ticket.STATUS_VALID
            TicketEvent.objects.create(ticket=t, kind="issued", actor=order.user,
                                       detail={"order": order.number, "paid": order.amount})
        order.refresh_from_db()
        mailer.enqueue(
            f"issued:{order.number}", "issued", order.buyer_email,
            f"【チケット】{order.performance.title} {len(tickets)}枚",
            "issued", {"order": order, "perf": order.performance, "tickets": tickets},
            attachments={"qr": [t.id for t in tickets]}, user=order.user,
        )
        return "issued"


def _review(order, note):
    Order.objects.filter(id=order.id).update(status=Order.STATUS_REVIEW, review_note=note[:1000])
    log.error("注文 %s を要確認にした: %s", order.number, note)


# --- 3. 解放 ---------------------------------------------------------------------

def release(order_number, sess=None, reason="expired"):
    """未払いのまま期限切れになった注文の仮押さえを解放する。sess は Stripe で確かめたセッション。"""
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(number=order_number).first()
        if order is None or order.status != Order.STATUS_PENDING:
            return "skip"
        if sess is not None:
            if sess.get("payment_status") == "paid" or sess.get("status") == "complete":
                return "paid"  # 支払い済みなら解放しない (発券する側で処理)
            if sess.get("status") != "expired":
                return "open"
        Ticket.objects.filter(order=order, status=Ticket.STATUS_HELD).update(
            status=Ticket.STATUS_CANCELLED, cancelled_at=timezone.now())
        Order.objects.filter(id=order.id).update(status=Order.STATUS_EXPIRED)
        return "released"


def cancel_by_buyer(order):
    """購入者が「購入をやめる」を選んだ。Stripe でセッションを期限切れにしてから解放する。"""
    if order.stripe_session_id:
        try:
            sess = _retrieve(order.stripe_session_id)
            if sess.get("status") == "open":
                sess = _expire(order.stripe_session_id)
        except stripe.StripeError:
            log.exception("セッションを期限切れにできない %s", order.number)
            raise OrderError("いま取りやめの処理ができません。しばらくすると自動で取りやめになります。")
        r = release(order.number, sess)
        if r == "paid":
            fulfill(order.number, sess)
        return r
    return "skip"


# --- 4. 照合 ---------------------------------------------------------------------

def reconcile(now=None):
    """支払い待ちのまま残っている注文を Stripe と照合する (定期処理)。"""
    now = now or timezone.now()
    out = {"issued": 0, "released": 0, "recovered": 0, "pending": 0, "error": 0}
    for order in Order.objects.filter(kind=Order.KIND_PAID, status=Order.STATUS_PENDING).order_by("created_at"):
        try:
            if not order.stripe_session_id:
                if now - order.created_at < timezone.timedelta(minutes=2):
                    out["pending"] += 1  # 画面の処理中かもしれない
                    continue
                # 作成結果が不明: 同じ内容・冪等キーで回復する (作られていれば同じセッションが返る)。期限は延ばさない
                try:
                    create_session(order, extend=False)
                    out["recovered"] += 1
                except stripe.InvalidRequestError:
                    # 作られていない (期限が近い・過ぎた)。期限を過ぎていれば解放、まだなら購入者のやり直しを待つ
                    if order.checkout_expires_at <= now:
                        release(order.number, None)
                        out["released"] += 1
                    else:
                        out["pending"] += 1
                continue
            sess = _retrieve(order.stripe_session_id)
            if sess.get("payment_status") == "paid":
                if fulfill(order.number, sess) == "issued":
                    out["issued"] += 1
            elif sess.get("status") == "expired":
                if release(order.number, sess) == "released":
                    out["released"] += 1
            else:
                out["pending"] += 1
        except stripe.StripeError:
            log.exception("照合に失敗 %s (解放は保留)", order.number)
            out["error"] += 1
    return out


# --- Webhook ---------------------------------------------------------------------

def handle_event(event):
    from .models import StripeEvent
    event = _d(event)
    obj = event["data"]["object"]
    order_number = (obj.get("metadata") or {}).get("order") or obj.get("client_reference_id") or ""
    rec, created = StripeEvent.objects.get_or_create(
        event_id=event["id"], defaults={"type": event["type"], "livemode": bool(event.get("livemode")),
                                       "order_number": order_number})
    if bool(event.get("livemode")) != settings.STRIPE_LIVEMODE:
        result = "ignored: livemode mismatch"
    elif event["type"] == "checkout.session.completed":  # カードのみなので非同期の支払いは扱わない
        result = fulfill(order_number, obj) if order_number else "no-order"
    elif event["type"] == "checkout.session.expired":
        result = release(order_number, obj) if order_number else "no-order"
    else:
        result = "ignored"
    StripeEvent.objects.filter(id=rec.id).update(processed_at=timezone.now(), result=str(result)[:200])
    return result
