import secrets

from django.conf import settings

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from accounts import ratelimit
from accounts.models import normalize_email

from . import render as rnd
from . import services
from .models import Coupon, Order, Performance, Seat, Ticket


# 座席表のタブ: 階ごとに並べ、広い 2階・3階は 左袖・中央・右袖 に分ける
ZONE_GROUPS = [
    ("1階", [("1", "1階")]),
    ("2階", [("2L", "左袖"), ("2C", "中央"), ("2R", "右袖"), ("2BL", "バルコニー左"), ("2BR", "バルコニー右")]),
    ("3階", [("3L", "左袖"), ("3C", "中央"), ("3R", "右袖")]),
]
ZONE_LABELS = {key: (g if key == "1" else f"{g} {label}") for g, items in ZONE_GROUPS for key, label in items}


def current_performance():
    perf = Performance.objects.order_by("-starts_at").first()
    if perf is None:
        raise Http404("公演がまだ登録されていません")
    return perf


def home(request):
    perf = current_performance()
    return render(request, "tickets/home.html", {"perf": perf})


# --- 申込の種類 (招待 / 一般販売) -------------------------------------------------------

def _mode(request):
    return "paid" if request.session.get("mode") == "paid" else "invite"


def buy(request):
    """一般販売の入口。"""
    from . import payments
    perf = current_performance()
    if perf.general_state != Performance.STATE_OPEN or not payments.enabled():
        messages.info(request, "現在、一般販売は受け付けていません。")
        return redirect("tickets:home")
    request.session["mode"] = "paid"
    request.session.pop("coupon_id", None)
    request.session.pop("sel", None)
    return redirect("tickets:seats")


def _limits(request, perf):
    """(使える座席ブロック, 1回に選べる枚数, クーポン)。招待で有効なクーポンがなければ None。"""
    if _mode(request) == "paid":
        return set(perf.general_block_list()), perf.general_max_per_order, None
    coupon = _coupon(request, perf)
    if coupon is None:
        return None
    return set(coupon.block_list()), min(coupon.max_per_order, coupon.remaining), coupon


# --- 招待クーポン ----------------------------------------------------------------

def invite(request):
    """招待状のクーポンを入力する。招待状のリンク (/invite/#c=...) からは入力済みで始まる。"""
    perf = current_performance()
    error = None
    if request.method == "POST":
        if not ratelimit.hit("coupon_ip", ratelimit.client_ip(request)):
            error = "入力の回数が多すぎます。しばらくしてからお試しください。"
        else:
            coupon = services.find_coupon(perf, request.POST.get("code", ""))
            try:
                services.check_coupon(coupon)
            except services.OrderError as e:
                error = str(e)
            else:
                request.session["coupon_id"] = coupon.id
                request.session["mode"] = "invite"
                request.session.pop("sel", None)
                return redirect("tickets:seats")
    return render(request, "tickets/invite.html", {"perf": perf, "error": error, "step": 1})


def _coupon(request, perf):
    cid = request.session.get("coupon_id")
    if not cid:
        return None
    c = Coupon.objects.filter(id=cid, performance=perf).first()
    if c is None or not c.usable_now():
        return None
    return c


# --- 座席 -------------------------------------------------------------------

def seats(request):
    perf = current_performance()
    lim = _limits(request, perf)
    if lim is None:
        messages.info(request, "はじめに招待状のクーポンを入力してください。")
        return redirect("tickets:invite")
    blocks, max_n, coupon = lim
    paid = _mode(request) == "paid"
    return render(request, "tickets/seats.html", {
        "perf": perf, "coupon": coupon, "paid": paid, "max_n": max_n, "quantities": range(1, max_n + 1),
        "step": 1 if paid else 2, "flow": "paid" if paid else "invite",
        "zone_groups": ZONE_GROUPS, "zone_labels": ZONE_LABELS, "selected": request.session.get("sel", {}).get("seats", []),
    })


def seats_data(request):
    """座席表の描画用データ。空席かどうかだけを返す (誰が取ったかは返さない)。"""
    perf = current_performance()
    lim = _limits(request, perf)
    blocks = lim[0] if lim else set()
    taken = services.taken_seat_ids(perf)
    out = []
    for s in Seat.objects.filter(performance=perf).order_by("floor", "section", "row", "number"):
        if s.id in taken:
            st = "taken"
        elif not s.sellable or s.block not in blocks:
            st = "na"
        else:
            st = "free"
        out.append([s.id, s.floor, s.section, s.row, s.number, round(s.x, 1), round(s.y, 1), st, s.zone])
    resp = JsonResponse({"seats": out})
    resp["Cache-Control"] = "no-store"
    return resp


@require_POST
def seats_select(request):
    perf = current_performance()
    lim = _limits(request, perf)
    if lim is None:
        return redirect("tickets:invite")
    blocks, max_n, coupon = lim
    ids = [int(x) for x in request.POST.getlist("seat") if x.isdigit()]
    if request.POST.get("auto"):
        try:
            n = int(request.POST.get("quantity", "0"))
        except ValueError:
            n = 0
        n = max(0, min(n, max_n))
        ids = services.auto_pick(perf, list(blocks), n, request.POST.get("floor") or None) if n else []
        if not ids:
            messages.error(request, "ご希望の条件で並びの空席が見つかりませんでした。枚数や階を変えるか、座席表から選んでください。")
            return redirect("tickets:seats")
    if not ids:
        messages.error(request, "座席を選んでください。")
        return redirect("tickets:seats")
    if len(ids) > max_n:
        messages.error(request, f"選べるのは {max_n} 枚までです。")
        return redirect("tickets:seats")
    request.session["sel"] = {"perf": perf.id, "seats": ids, "auto": bool(request.POST.get("auto"))}
    return redirect("tickets:confirm")


# --- 申込の確認と確定 ---------------------------------------------------------------

@login_required
def confirm(request):
    perf = current_performance()
    paid = _mode(request) == "paid"
    lim = _limits(request, perf)
    sel = request.session.get("sel")
    if lim is None:
        return redirect("tickets:invite")
    coupon = lim[2]
    if not sel or sel.get("perf") != perf.id:
        messages.info(request, "座席を選んでください。")
        return redirect("tickets:seats")
    seat_objs = list(Seat.objects.filter(id__in=sel["seats"], performance=perf).order_by("floor", "section", "row", "number"))
    error = None
    if request.method == "POST":
        name = request.POST.get("name", "").strip()[:100]
        if not name:
            error = "お名前を入力してください。"
        else:
            if request.user.name != name:
                request.user.name = name
                request.user.save(update_fields=["name"])
            try:
                if paid:
                    from . import payments
                    order = payments.hold_seats(request.user, perf, sel["seats"], request.POST.get("request_key", ""), name)
                    request.session.pop("sel", None)
                    return _go_checkout(request, order)
                order = services.place_invite_order(request.user, perf, coupon.id, sel["seats"],
                                                    request.POST.get("request_key", ""), name)
            except services.SeatTaken as e:
                messages.error(request, str(e))
                request.session.pop("sel", None)
                return redirect("tickets:seats")
            except services.OrderError as e:
                error = str(e)
            else:
                request.session.pop("sel", None)
                return redirect("tickets:order_done", number=order.number)
    return render(request, "tickets/confirm.html", {
        "perf": perf, "coupon": coupon, "paid": paid, "seats": seat_objs, "auto": sel.get("auto"), "error": error,
        "total": perf.price * len(seat_objs) if paid else 0,
        "request_key": secrets.token_hex(16), "step": 3 if paid else 4, "flow": "paid" if paid else "invite",
        "checkout_minutes": settings.CHECKOUT_MINUTES,
    })


def _go_checkout(request, order):
    """Stripe の決済画面へ。作れなかったら注文の画面で「もう一度」を出す (席は確保したまま)。"""
    import stripe

    from . import payments
    try:
        url = payments.create_session(order)
    except stripe.StripeError:
        import logging
        logging.getLogger(__name__).exception("Checkout Session の作成に失敗 %s", order.number)
        messages.error(request, "決済画面を開けませんでした。座席は確保していますので、もう一度「支払いへ進む」を押してください。")
        return redirect("tickets:order_done", number=order.number)
    return redirect(url)


@login_required
def order_done(request, number):
    order = get_object_or_404(Order, number=number, user=request.user)
    if order.kind == Order.KIND_PAID and order.status == Order.STATUS_PENDING and request.GET.get("paid") and order.stripe_session_id:
        # 決済画面から戻ってきた: Webhook を待たずに Stripe に確かめて発券する (重複しても1回だけ)
        import stripe

        from . import payments
        try:
            sess = payments._retrieve(order.stripe_session_id)
            if sess.get("payment_status") == "paid":
                payments.fulfill(order.number, sess)
                order.refresh_from_db()
        except stripe.StripeError:
            pass
    paid_flow = order.kind == Order.KIND_PAID
    return render(request, "tickets/order_done.html", {
        "order": order, "perf": order.performance, "tickets": order.tickets.select_related("seat"),
        "step": 5 if order.status == Order.STATUS_CONFIRMED else (4 if paid_flow else 5),
        "flow": "paid" if paid_flow else "invite", "processing": bool(request.GET.get("paid")),
    })


@require_POST
@login_required
def order_pay(request, number):
    order = get_object_or_404(Order, number=number, user=request.user, kind=Order.KIND_PAID)
    if order.status != Order.STATUS_PENDING:
        return redirect("tickets:order_done", number=order.number)
    return _go_checkout(request, order)


@require_POST
@login_required
def order_cancel(request, number):
    from . import payments
    order = get_object_or_404(Order, number=number, user=request.user, kind=Order.KIND_PAID)
    try:
        r = payments.cancel_by_buyer(order)
    except services.OrderError as e:
        messages.error(request, str(e))
        return redirect("tickets:order_done", number=order.number)
    if r == "released":
        messages.success(request, "購入を取りやめ、座席の確保を解除しました。")
        return redirect("tickets:home")
    return redirect("tickets:order_done", number=order.number)


# --- マイチケット -------------------------------------------------------------------

def _my_tickets(user):
    return (Ticket.objects.filter(order__user=user).exclude(status=Ticket.STATUS_HELD)
            .select_related("seat", "order", "order__performance")
            .order_by("status", "seat__floor", "seat__section", "seat__row", "seat__number"))


@login_required
def my_tickets(request):
    tickets = list(_my_tickets(request.user))
    active = [t for t in tickets if t.status in (Ticket.STATUS_VALID, Ticket.STATUS_USED)]
    by_recipient = {}
    for t in active:
        if t.recipient_email:
            by_recipient.setdefault((t.recipient_email, t.recipient_name), []).append(t)
    return render(request, "tickets/my.html", {
        "tickets": tickets, "active": active, "by_recipient": sorted(by_recipient.items()),
        "self_count": sum(1 for t in active if not t.recipient_email),
        "given_count": sum(1 for t in active if t.recipient_email),
        "request_key": secrets.token_hex(16),
    })


def _own(request, ticket_id):
    return get_object_or_404(Ticket.objects.select_related("seat", "order", "order__performance"),
                             id=ticket_id, order__user=request.user)


@login_required
def ticket_detail(request, ticket_id):
    t = _own(request, ticket_id)
    return render(request, "tickets/ticket.html", {"t": t, "qr_svg": rnd.qr_svg(t) if t.status == Ticket.STATUS_VALID else "",
                                                   "events": t.events.select_related("actor").all()})


@login_required
def ticket_qr_png(request, ticket_id):
    t = _own(request, ticket_id)
    if t.status != Ticket.STATUS_VALID:
        raise Http404()
    resp = HttpResponse(rnd.qr_png(t), content_type="image/png")
    fn = f"ticket-{t.seat.floor}F-{t.seat.section + '-' if t.seat.section else ''}{t.seat.row}{t.seat.number}.png"
    resp["Content-Disposition"] = f'attachment; filename="{fn}"'
    return resp


@login_required
def tickets_pdf(request):
    ids = [int(x) for x in request.GET.getlist("id") if x.isdigit()]
    qs = _my_tickets(request.user).filter(status=Ticket.STATUS_VALID)
    if ids:
        qs = qs.filter(id__in=ids)
    tickets = list(qs)
    if not tickets:
        raise Http404()
    resp = HttpResponse(rnd.tickets_pdf(tickets), content_type="application/pdf")
    resp["Content-Disposition"] = 'attachment; filename="tickets.pdf"'
    return resp


def _selected_ids(request):
    return [int(x) for x in request.POST.getlist("ticket") + request.GET.getlist("ticket") if x.isdigit()]


@login_required
def transfer(request):
    """譲渡: 選んだ席・譲渡先を確認して確定する。"""
    ids = _selected_ids(request)
    tickets = list(_my_tickets(request.user).filter(id__in=ids, status=Ticket.STATUS_VALID))
    if not tickets:
        messages.error(request, "譲る席を選んでください。")
        return redirect("tickets:my")
    step = request.POST.get("step", "input")
    email = normalize_email(request.POST.get("email", ""))
    email2 = normalize_email(request.POST.get("email2", ""))
    name = request.POST.get("name", "").strip()[:100]
    error = None
    if request.method == "POST" and step in ("confirm", "do"):
        from django.core.validators import validate_email
        try:
            validate_email(email)
        except Exception:  # noqa: BLE001
            error = "メールアドレスの形が正しくありません。"
        if not error and email != email2:
            error = "確認のため2回入力したメールアドレスが一致しません。"
        if not error and email == request.user.email:
            error = "ご自身のメールアドレスには譲渡できません。控えは「自分宛てにメールで送る」をお使いください。"
        if error:
            step = "input"
    if request.method == "POST" and step == "do":
        if not ratelimit.hit("transfer_user", request.user.id):
            messages.error(request, "操作の回数が多すぎます。しばらくしてからお試しください。")
            return redirect("tickets:my")
        try:
            done = services.transfer(request.user, [t.id for t in tickets], email, name,
                                     request.POST.get("request_key", ""))
        except services.OrderError as e:
            messages.error(request, str(e))
            return redirect("tickets:my")
        messages.success(request, f"{len(done)} 席を {name + ' 様' if name else email} に譲渡し、メールを送りました。")
        return redirect("tickets:my")
    return render(request, "tickets/transfer.html", {
        "tickets": tickets, "email": email, "email2": email2, "name": name, "error": error,
        "phase": "confirm" if (request.method == "POST" and step == "confirm") else "input",
        "changing": [t for t in tickets if t.recipient_email],
        "request_key": request.POST.get("request_key") or secrets.token_hex(16),
    })


@login_required
def ticket_action(request, ticket_id, action):
    """取りやめ・再送・取消。GET は確認画面、POST で実行。"""
    t = _own(request, ticket_id)
    if action not in ("revoke", "resend", "cancel"):
        raise Http404()
    if request.method == "POST":
        try:
            if action == "revoke":
                services.revoke_transfer(request.user, t.id)
                messages.success(request, f"{t.seat.label} の譲渡を取りやめました。前にお送りしたメールの QR は使えなくなりました。")
            elif action == "resend":
                if not ratelimit.hit("resend_ticket", t.id):
                    raise services.OrderError("再送の回数が多すぎます。しばらくしてからお試しください。")
                services.resend_transfer(request.user, t.id)
                messages.success(request, f"{t.recipient_email} にもう一度メールを送りました。")
            elif action == "cancel":
                services.cancel_free_ticket(request.user, t.id)
                messages.success(request, f"{t.seat.label} を取消しました。")
        except services.OrderError as e:
            messages.error(request, str(e))
        return redirect("tickets:my")
    return render(request, f"tickets/action_{action}.html", {"t": t})


@require_POST
@login_required
def mail_to_self(request):
    ids = _selected_ids(request)
    if not ratelimit.hit("self_mail_user", request.user.id):
        messages.error(request, "操作の回数が多すぎます。しばらくしてからお試しください。")
        return redirect("tickets:my")
    qs = _my_tickets(request.user).filter(status=Ticket.STATUS_VALID)
    if ids:
        qs = qs.filter(id__in=ids)
    try:
        tickets = services.mail_to_self(request.user, [t.id for t in qs], request.POST.get("request_key", ""))
    except services.OrderError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f"{request.user.email} に {len(tickets)} 席分の控え (PDF) を送りました。")
    return redirect("tickets:my")


def guide(request, page):
    if page not in ("terms", "privacy", "mail-settings", "help"):
        raise Http404()
    return render(request, f"tickets/guide_{page.replace('-', '_')}.html", {"perf": current_performance()})


def healthz(request):
    from django.db import connection
    with connection.cursor() as c:
        c.execute("SELECT 1")
    return HttpResponse("ok", content_type="text/plain")


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """Stripe の Webhook。生のリクエスト本文で署名を検証する。"""
    import stripe

    from . import payments
    if not settings.STRIPE_WEBHOOK_SECRET:
        return HttpResponse(status=404)
    try:
        event = stripe.Webhook.construct_event(request.body, request.META.get("HTTP_STRIPE_SIGNATURE", ""),
                                               settings.STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError):
        return HttpResponse(status=400)
    payments.handle_event(event)
    return HttpResponse("ok")


def check_ticket(request):
    """譲渡されたチケットが使えるかを、受け取った人がログインなしで確かめる。

    リンクは /check/#k=<QR のトークン>。トークンは URL の # 以降にあるのでサーバー・ログ・Referer に残らない。
    ページの JavaScript が POST で送り、席と「有効／入場済み／使えない」だけを返す。
    """
    if request.method != "POST":
        return render(request, "tickets/check.html", {})
    import json

    from .models import RetiredCode
    if not ratelimit.hit("check_ip", ratelimit.client_ip(request)):
        return JsonResponse({"status": "limited"}, status=429)
    try:
        token = json.loads(request.body).get("k", "")
    except ValueError:
        token = ""
    t = Ticket.objects.select_related("seat", "order__performance").filter(qr_token=token).first() if token else None
    if t is None and token:
        rc = RetiredCode.objects.select_related("ticket__seat", "ticket__order__performance").filter(qr_token=token).first()
        if rc:
            return JsonResponse(_check_info(rc.ticket, "retired"))
    if t is None or t.status == Ticket.STATUS_HELD:
        return JsonResponse({"status": "unknown"})
    status = {Ticket.STATUS_VALID: "valid", Ticket.STATUS_USED: "used", Ticket.STATUS_CANCELLED: "cancelled"}[t.status]
    return JsonResponse(_check_info(t, status))


def _check_info(t, status):
    from .render import date_label, time_label
    perf = t.order.performance
    return {"status": status, "seat": t.seat.label, "title": perf.title,
            "when": f"{date_label(perf.starts_at)} {time_label(perf.starts_at)} 開演", "from": t.order.buyer_name}
