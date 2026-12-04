"""注文・譲渡・取消・受付の処理。在庫やクーポン残数に触る処理はすべて DB のロックと制約で守る。"""
import math

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import normalize_email

from . import mailer
from .models import (CheckInLog, Coupon, Order, Performance, RetiredCode, Seat, Ticket, TicketEvent,
                     new_manual_code, new_qr_token, normalize_code)

ADJACENT_PT = 11.5  # 座席表上でこれより離れていれば通路をはさむ (連席とみなさない)


class OrderError(Exception):
    """利用者に見せるメッセージを持つ例外。"""


class SeatTaken(OrderError):
    pass


# --- 空席 -------------------------------------------------------------------

def taken_seat_ids(performance):
    return set(Ticket.objects.filter(seat__performance=performance, status__in=Ticket.ACTIVE)
               .values_list("seat_id", flat=True))


def available_seats(performance, blocks):
    taken = taken_seat_ids(performance)
    return [s for s in Seat.objects.filter(performance=performance, sellable=True, block__in=blocks)
            if s.id not in taken]


def auto_pick(performance, blocks, quantity, floor=None):
    """おまかせ: 通路をまたがない並びの空席を選ぶ。前方・中央を優先する。"""
    seats = available_seats(performance, blocks)
    if floor:
        seats = [s for s in seats if s.floor == int(floor)]
    rows = {}
    for s in seats:
        rows.setdefault((s.floor, s.section, s.row), []).append(s)
    if not rows:
        return []
    all_x = [s.x for s in seats]
    center_x = (min(all_x) + max(all_x)) / 2
    best, best_score = None, None
    for (fl, sec, row), lst in rows.items():
        lst.sort(key=lambda s: s.number)
        runs, cur = [], [lst[0]]
        for a, b in zip(lst, lst[1:]):
            if b.number == a.number + 1 and math.dist((a.x, a.y), (b.x, b.y)) < ADJACENT_PT:
                cur.append(b)
            else:
                runs.append(cur)
                cur = [b]
        runs.append(cur)
        for run in runs:
            for i in range(len(run) - quantity + 1):
                pick = run[i:i + quantity]
                mx = sum(s.x for s in pick) / quantity
                my = sum(s.y for s in pick) / quantity
                # 階が低いほど・前ほど・中央ほど良い。バルコニーは後回し
                score = (fl, 1 if sec else 0, round(my / 40), abs(mx - center_x))
                if best_score is None or score < best_score:
                    best, best_score = pick, score
    return [s.id for s in best] if best else []


# --- 招待の申込 ---------------------------------------------------------------

def find_coupon(performance, code):
    code = normalize_code(code)
    if not code:
        return None
    return Coupon.objects.filter(performance=performance, code=code).first()


def check_coupon(coupon):
    if coupon is None or not coupon.usable_now():
        raise OrderError("このクーポンは使えません。招待状の記載をご確認ください。")
    if coupon.performance.invite_state != Performance.STATE_OPEN:
        raise OrderError("現在、招待のお申し込みを受け付けていません。")
    if coupon.remaining <= 0:
        raise OrderError("このクーポンの枚数の上限に達しました。問合せ窓口へご連絡ください。")


def place_invite_order(user, performance, coupon_id, seat_ids, request_key, buyer_name):
    """招待 (0円) の注文を確定する。在庫・クーポン消費・チケット・メールを1つのトランザクションで。"""
    existing = Order.objects.filter(request_key=request_key).first()
    if existing:
        if existing.user_id != user.id:
            raise OrderError("このお申し込みは処理できません。")
        return existing  # 送信の再試行・二重送信
    seat_ids = sorted(set(int(i) for i in seat_ids))
    n = len(seat_ids)
    if n == 0:
        raise OrderError("座席を選んでください。")
    try:
        with transaction.atomic():
            coupon = Coupon.objects.select_for_update().select_related("performance").filter(id=coupon_id).first()
            check_coupon(coupon)
            if coupon.performance_id != performance.id:
                raise OrderError("このクーポンは使えません。")
            if n > coupon.max_per_order:
                raise OrderError(f"1回にお申し込みできるのは {coupon.max_per_order} 枚までです。")
            if coupon.remaining < n:
                raise OrderError(f"このクーポンで残っている枚数は {coupon.remaining} 枚です。枚数を減らすか、問合せ窓口へご連絡ください。")
            # 座席行を一定の順序でロックする (デッドロックを避ける)
            seats = list(Seat.objects.select_for_update().filter(id__in=seat_ids, performance=performance).order_by("id"))
            if len(seats) != n:
                raise OrderError("選んだ座席が見つかりません。選び直してください。")
            blocks = set(coupon.block_list())
            for s in seats:
                if not s.sellable or s.block not in blocks:
                    raise SeatTaken(f"{s.label} はお申し込みできない席です。選び直してください。")
            if Ticket.objects.filter(seat_id__in=seat_ids, status__in=Ticket.ACTIVE).exists():
                raise SeatTaken("選んだ座席の一部が、ほかの方のお申し込みで埋まりました。空いている席を選び直してください。")
            order = Order.objects.create(
                number=_unique_order_number(), performance=performance, user=user, kind=Order.KIND_INVITE,
                status=Order.STATUS_CONFIRMED, coupon=coupon, quantity=n, amount=0, buyer_name=buyer_name,
                buyer_email=user.email, request_key=request_key, confirmed_at=timezone.now(),
            )
            tickets = [Ticket.objects.create(order=order, seat=s) for s in seats]
            Coupon.objects.filter(id=coupon.id).update(used_tickets=coupon.used_tickets + n)
            for t in tickets:
                TicketEvent.objects.create(ticket=t, kind="issued", actor=user, detail={"order": order.number})
            _enqueue_issued(order, tickets)
            return order
    except IntegrityError:
        # 同時に同じ席が確定された (一意制約) か、同じ request_key の同時送信
        existing = Order.objects.filter(request_key=request_key, user=user).first()
        if existing:
            return existing
        raise SeatTaken("選んだ座席の一部が、ほかの方のお申し込みで埋まりました。空いている席を選び直してください。")


def _unique_order_number():
    for _ in range(10):
        num = Order.new_number()
        if not Order.objects.filter(number=num).exists():
            return num
    raise RuntimeError("注文番号を作れませんでした")


def _ctx(order, tickets):
    return {"order": order, "perf": order.performance, "tickets": tickets}


def _enqueue_issued(order, tickets):
    mailer.enqueue(
        f"issued:{order.number}", "issued", order.buyer_email,
        f"【チケット】{order.performance.title} {len(tickets)}枚",
        "issued", _ctx(order, tickets), attachments={"qr": [t.id for t in tickets]}, user=order.user,
    )


# --- 譲渡 ---------------------------------------------------------------------

def _lock_own_ticket(user, ticket_id):
    t = (Ticket.objects.select_for_update().select_related("order", "seat", "order__performance")
         .filter(id=ticket_id, order__user=user).first())
    if t is None:
        raise OrderError("チケットが見つかりません。")
    return t


def _reissue(t):
    RetiredCode.objects.create(ticket=t, qr_token=t.qr_token, manual_code=t.manual_code, code_version=t.code_version)
    t.qr_token = new_qr_token()
    t.manual_code = new_manual_code()
    t.code_version += 1


def _notify_invalidated(t, email, name, reason, version):
    """前の譲渡先に「お送りしたチケットは使えなくなりました」と知らせる (譲渡の悪用・行き違いへの対策)。

    新しい譲渡先は書かない。送り主に確認してもらうよう案内する。同じコードの版について1通だけ。
    """
    if not email:
        return
    order = t.order
    mailer.enqueue(
        f"invalidated:{t.id}:{version}", "invalidated", email,
        f"【ご注意】お送りしたチケットは使えなくなりました（{order.performance.title}）",
        "invalidated", {"order": order, "perf": order.performance, "t": t, "recipient_name": name, "reason": reason},
        ticket=t,
    )


def transfer(user, ticket_ids, email, name, request_key):
    """選んだ席をこのメールアドレスの方に譲る。すでに別の人に譲っていた席はコードを作り直す。"""
    email = normalize_email(email)
    if not email:
        raise OrderError("譲渡先のメールアドレスを入力してください。")
    done = []
    with transaction.atomic():
        for tid in sorted(set(ticket_ids)):
            t = _lock_own_ticket(user, tid)
            if t.status != Ticket.STATUS_VALID:
                raise OrderError(f"{t.seat.label} は譲渡できません ({t.get_status_display()})。")
            if t.recipient_email == email and t.recipient_name == name:
                done.append(t)  # 変更なし (再試行)
                continue
            changed = bool(t.recipient_email)
            old, old_name, old_version = t.recipient_email, t.recipient_name, t.code_version
            if changed:
                _reissue(t)  # 前の譲渡先に送ったコードを無効にする
                if old != email:
                    _notify_invalidated(t, old, old_name, "changed", old_version)
            t.recipient_email = email
            t.recipient_name = name
            t.transferred_at = timezone.now()
            t.save()
            TicketEvent.objects.create(
                ticket=t, kind="transfer_changed" if changed else "transferred", actor=user,
                detail={"to": email, "name": name, "from": old, "reissued": changed, "code_version": t.code_version},
            )
            done.append(t)
        # 同じ譲渡先への分は1通にまとめる
        if done:
            order = done[0].order
            mailer.enqueue(
                f"transfer:{request_key}", "transfer", email,
                f"【ご招待】{order.performance.title}（{order.buyer_name} 様より）",
                "transfer", {**_ctx(order, done), "recipient_name": name},
                attachments={"qr": [t.id for t in done]}, ticket=done[0], user=user,
            )
    return done


def revoke_transfer(user, ticket_id):
    """譲渡を取りやめて自分用に戻す。前の譲渡先のコードは無効になる。"""
    with transaction.atomic():
        t = _lock_own_ticket(user, ticket_id)
        if t.status != Ticket.STATUS_VALID or not t.recipient_email:
            raise OrderError("この席は取りやめできません。")
        old, old_name, old_version = t.recipient_email, t.recipient_name, t.code_version
        _reissue(t)
        _notify_invalidated(t, old, old_name, "revoked", old_version)
        t.recipient_email = ""
        t.recipient_name = ""
        t.transferred_at = None
        t.save()
        TicketEvent.objects.create(ticket=t, kind="transfer_revoked", actor=user,
                                   detail={"from": old, "reissued": True, "code_version": t.code_version})
    return t


def resend_transfer(user, ticket_id):
    with transaction.atomic():
        t = _lock_own_ticket(user, ticket_id)
        if t.status != Ticket.STATUS_VALID or not t.recipient_email:
            raise OrderError("再送できません。")
        n = t.events.filter(kind="resent").count()
        mailer.enqueue(
            f"resend:{t.id}:{t.code_version}:{n + 1}", "transfer", t.recipient_email,
            f"【ご招待・再送】{t.order.performance.title}（{t.order.buyer_name} 様より）",
            "transfer", {**_ctx(t.order, [t]), "recipient_name": t.recipient_name},
            attachments={"qr": [t.id]}, ticket=t, user=user,
        )
        TicketEvent.objects.create(ticket=t, kind="resent", actor=user, detail={"to": t.recipient_email})
    return t


def mail_to_self(user, ticket_ids, request_key):
    tickets = list(Ticket.objects.filter(id__in=ticket_ids, order__user=user, status=Ticket.STATUS_VALID)
                   .select_related("seat", "order__performance"))
    if not tickets:
        raise OrderError("送れるチケットがありません。")
    order = tickets[0].order
    mailer.enqueue(
        f"self:{request_key}", "self", user.email, f"【チケットの控え】{order.performance.title} {len(tickets)}枚",
        "self", _ctx(order, tickets), attachments={"pdf": [t.id for t in tickets]}, user=user,
    )
    return tickets


# --- 取消 ---------------------------------------------------------------------

def cancel_free_ticket(user, ticket_id):
    """無料券を本人が取消す。席は販売可能に戻る (一意制約の条件から外れる)。クーポン枠は戻さない。"""
    with transaction.atomic():
        t = _lock_own_ticket(user, ticket_id)
        if t.order.kind != Order.KIND_INVITE:
            raise OrderError("このチケットは取消できません。")
        if t.status != Ticket.STATUS_VALID:
            raise OrderError("このチケットは取消できません。")
        if not t.order.performance.can_self_cancel_free():
            raise OrderError("取消の受付期限を過ぎました。問合せ窓口へご連絡ください。")
        t.status = Ticket.STATUS_CANCELLED
        t.cancelled_at = timezone.now()
        t.save(update_fields=["status", "cancelled_at"])
        TicketEvent.objects.create(ticket=t, kind="cancelled", actor=user, detail={"by": "owner"})
        _notify_invalidated(t, t.recipient_email, t.recipient_name, "cancelled", t.code_version)
    return t


def admin_cancel(staff, ticket, reason):
    with transaction.atomic():
        t = Ticket.objects.select_for_update().get(id=ticket.id)
        if t.status not in (Ticket.STATUS_VALID, Ticket.STATUS_HELD):
            raise OrderError("取消できない状態です。")
        t.status = Ticket.STATUS_CANCELLED
        t.cancelled_at = timezone.now()
        t.save(update_fields=["status", "cancelled_at"])
        TicketEvent.objects.create(ticket=t, kind="cancelled", actor=staff, detail={"by": "admin", "reason": reason})
        _notify_invalidated(t, t.recipient_email, t.recipient_name, "cancelled", t.code_version)
    return t


# --- 受付 ---------------------------------------------------------------------

def check_in(staff, *, qr_token=None, ticket_id=None, device="", method="qr"):
    """入場の消込み。同じ QR を同時に読んでも成功は1回だけ (条件付き UPDATE)。"""
    t = None
    if qr_token:
        t = Ticket.objects.select_related("seat", "order").filter(qr_token=qr_token).first()
        if t is None:
            rc = RetiredCode.objects.select_related("ticket__seat", "ticket__order").filter(qr_token=qr_token).first()
            if rc:
                CheckInLog.objects.create(ticket=rc.ticket, result=CheckInLog.RESULT_RETIRED, method=method,
                                          staff=staff, device=device)
                return CheckInLog.RESULT_RETIRED, rc.ticket
    elif ticket_id:
        t = Ticket.objects.select_related("seat", "order").filter(id=ticket_id).first()
    if t is None:
        CheckInLog.objects.create(ticket=None, result=CheckInLog.RESULT_INVALID, method=method, staff=staff,
                                  device=device)
        return CheckInLog.RESULT_INVALID, None
    if t.status == Ticket.STATUS_CANCELLED:
        result = CheckInLog.RESULT_CANCELLED
    else:
        now = timezone.now()
        n = Ticket.objects.filter(id=t.id, status=Ticket.STATUS_VALID).update(
            status=Ticket.STATUS_USED, checked_in_at=now, checked_in_by=staff, checked_in_device=device[:50])
        if n == 1:
            result = CheckInLog.RESULT_OK
            TicketEvent.objects.create(ticket=t, kind="checkin", actor=staff, detail={"device": device, "method": method})
        elif t.status == Ticket.STATUS_HELD:
            result = CheckInLog.RESULT_INVALID
        else:
            result = CheckInLog.RESULT_ALREADY
        t.refresh_from_db()
    CheckInLog.objects.create(ticket=t, result=result, method=method, staff=staff, device=device)
    return result, t


def undo_check_in(admin, ticket, reason):
    if not reason:
        raise OrderError("理由を入力してください。")
    with transaction.atomic():
        n = Ticket.objects.filter(id=ticket.id, status=Ticket.STATUS_USED).update(
            status=Ticket.STATUS_VALID, checked_in_at=None, checked_in_by=None, checked_in_device="")
        if n != 1:
            raise OrderError("入場済みではありません。")
        TicketEvent.objects.create(ticket=ticket, kind="checkin_undone", actor=admin, detail={"reason": reason})


def search_tickets(performance, q):
    """受付の手動検索: 受付用番号・注文番号・座席・お名前・譲渡先の宛名。"""
    q = (q or "").strip()
    if not q:
        return Ticket.objects.none()
    qs = Ticket.objects.filter(order__performance=performance).select_related("seat", "order")
    code = normalize_code(q)
    cond = Q(manual_code=code) | Q(order__number__iexact=q) | Q(order__buyer_name__icontains=q) | Q(
        recipient_name__icontains=q)
    rc = RetiredCode.objects.filter(manual_code=code).values_list("ticket_id", flat=True)
    cond |= Q(id__in=list(rc))
    # 「1階 K列 12番」「1F-K-12」形式
    import re
    m = re.match(r"^\s*(\d)\s*(?:階|F)?\s*-?\s*(LB|RB)?\s*-?\s*([A-Za-z])\s*列?\s*-?\s*(\d+)\s*番?\s*$", q, re.I)
    if m:
        fl, sec, row, num = m.groups()
        cond |= Q(seat__floor=int(fl), seat__section=(sec or "").upper(), seat__row=row.upper(), seat__number=int(num))
    return qs.filter(cond).order_by("seat__floor", "seat__row", "seat__number")[:30]
