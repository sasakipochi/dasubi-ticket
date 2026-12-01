"""受付スタッフ・管理者の画面。"""
import csv
import io
import json
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import render as rnd
from . import services
from .models import CheckInLog, Coupon, EmailOutbox, Order, Seat, Ticket
from .seatimport import import_seats
from .views import ZONE_GROUPS, ZONE_LABELS, current_performance


def checkin_staff_required(view):
    @wraps(view)
    def wrapper(request, *a, **kw):
        u = request.user
        if not (u.is_authenticated and u.is_checkin_staff):
            return redirect(f"/staff/login/?next={request.path}")
        return view(request, *a, **kw)
    return wrapper


def admin_required(view):
    """管理者 (2段階認証済み) だけ。"""
    @wraps(view)
    def wrapper(request, *a, **kw):
        u = request.user
        if not (u.is_authenticated and u.is_staff and (u.is_superuser or u.groups.filter(name="管理者").exists())):
            return redirect(f"/admin/login/?next={request.path}")
        if settings.ADMIN_REQUIRE_OTP and not request.user.is_verified():
            return redirect(f"/admin/login/?next={request.path}")
        return view(request, *a, **kw)
    return wrapper


class StaffLoginView(auth_views.LoginView):
    template_name = "staff/login.html"
    redirect_authenticated_user = False

    def get_success_url(self):
        return self.get_redirect_url() or "/staff/checkin/"


RESULT_VIEW = {
    CheckInLog.RESULT_OK: ("ok", "入場済みに更新しました"),
    CheckInLog.RESULT_ALREADY: ("warn", "すでに入場済みです"),
    CheckInLog.RESULT_INVALID: ("ng", "無効・該当なし"),
    CheckInLog.RESULT_RETIRED: ("ng", "無効（再発行済みの古いコード）"),
    CheckInLog.RESULT_CANCELLED: ("ng", "無効（取消済み）"),
}


def _result_json(result, t):
    cls, msg = RESULT_VIEW[result]
    data = {"result": result, "class": cls, "message": msg}
    if t is not None:
        data["seat"] = t.seat.label
        data["holder"] = t.holder_label
        data["buyer"] = t.order.buyer_name
        if t.checked_in_at:
            data["checked_in_at"] = timezone.localtime(t.checked_in_at).strftime("%H:%M:%S")
            data["checked_in_device"] = t.checked_in_device
    return data


@checkin_staff_required
def checkin(request):
    perf = current_performance()
    return render(request, "staff/checkin.html", {"perf": perf})


@require_POST
@checkin_staff_required
def checkin_scan(request):
    try:
        body = json.loads(request.body)
    except ValueError:
        body = {}
    device = str(body.get("device", ""))[:50]
    if body.get("ticket_id"):
        result, t = services.check_in(request.user, ticket_id=int(body["ticket_id"]), device=device, method="manual")
    else:
        token = rnd.parse_qr(body.get("qr", ""))
        if token is None:
            return JsonResponse(_result_json(CheckInLog.RESULT_INVALID, None))
        result, t = services.check_in(request.user, qr_token=token, device=device)
    return JsonResponse(_result_json(result, t))


@checkin_staff_required
def checkin_search(request):
    perf = current_performance()
    q = request.GET.get("q", "")
    rows = []
    for t in services.search_tickets(perf, q):
        rows.append({"id": t.id, "seat": t.seat.label, "status": t.status, "status_label": t.get_status_display(),
                     "holder": t.holder_label, "buyer": t.order.buyer_name, "order": t.order.number,
                     "code": t.manual_code})
    return JsonResponse({"rows": rows})


# --- 管理者: 集計 ------------------------------------------------------------------

@admin_required
def dashboard(request):
    perf = current_performance()
    seats = Seat.objects.filter(performance=perf)
    t = Ticket.objects.filter(order__performance=perf)
    by_block = []
    taken = services.taken_seat_ids(perf)
    for row in seats.values("block").annotate(n=Count("id"), sellable=Count("id", filter=Q(sellable=True))).order_by("block"):
        ids = set(seats.filter(block=row["block"], sellable=True).values_list("id", flat=True))
        by_block.append({**row, "taken": len(ids & taken), "free": len(ids - taken)})
    by_floor = []
    for fl in (1, 2, 3):
        ids = set(seats.filter(floor=fl, sellable=True).values_list("id", flat=True))
        by_floor.append({"floor": fl, "total": len(ids), "taken": len(ids & taken), "free": len(ids - taken)})
    ctx = {
        "perf": perf,
        "seat_total": seats.count(),
        "by_block": by_block,
        "by_floor": by_floor,
        "t_valid": t.filter(status=Ticket.STATUS_VALID).count(),
        "t_used": t.filter(status=Ticket.STATUS_USED).count(),
        "t_cancelled": t.filter(status=Ticket.STATUS_CANCELLED).count(),
        "t_held": t.filter(status=Ticket.STATUS_HELD).count(),
        "t_transferred": t.filter(status__in=[Ticket.STATUS_VALID, Ticket.STATUS_USED]).exclude(recipient_email="").count(),
        "orders_invite": Order.objects.filter(performance=perf, kind=Order.KIND_INVITE, status=Order.STATUS_CONFIRMED).count(),
        "orders_paid": Order.objects.filter(performance=perf, kind=Order.KIND_PAID, status=Order.STATUS_CONFIRMED).count(),
        "paid_tickets": Ticket.objects.filter(order__performance=perf, order__kind=Order.KIND_PAID, status__in=[Ticket.STATUS_VALID, Ticket.STATUS_USED]).count(),
        "revenue": sum(Order.objects.filter(performance=perf, kind=Order.KIND_PAID, status=Order.STATUS_CONFIRMED).values_list("amount", flat=True)),
        "orders_review": Order.objects.filter(performance=perf, status=Order.STATUS_REVIEW).count(),
        "orders_pending": Order.objects.filter(performance=perf, kind=Order.KIND_PAID, status=Order.STATUS_PENDING).count(),
        "coupons": Coupon.objects.filter(performance=perf).order_by("name"),
        "mail_failed": EmailOutbox.objects.filter(status__in=[EmailOutbox.STATUS_FAILED, EmailOutbox.STATUS_BOUNCED]).count(),
        "mail_queued": EmailOutbox.objects.filter(status=EmailOutbox.STATUS_QUEUED).count(),
        "holders": (Order.objects.filter(performance=perf, status=Order.STATUS_CONFIRMED)
                    .values("user__email", "buyer_name")
                    .annotate(n=Count("tickets", filter=Q(tickets__status__in=["valid", "used"])),
                              transferred=Count("tickets", filter=Q(tickets__status__in=["valid", "used"]) & ~Q(tickets__recipient_email="")))
                    .order_by("-n")[:200]),
    }
    return render(request, "staff/dashboard.html", ctx)


def _csv_safe(v):
    """表計算ソフトが数式として扱わないようにする。"""
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _csv_response(name, header, rows):
    buf = io.StringIO()
    buf.write("﻿")  # Excel 用の BOM
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow([_csv_safe(x) for x in r])
    resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{name}"'
    return resp


@admin_required
def roster_csv(request):
    """受付名簿 (回線断に備えた紙・単一端末用)。有効なチケットのみ、連絡先は出さない。"""
    perf = current_performance()
    qs = (Ticket.objects.filter(order__performance=perf, status__in=[Ticket.STATUS_VALID, Ticket.STATUS_USED])
          .select_related("seat", "order").order_by("seat__floor", "seat__section", "seat__row", "seat__number"))
    import logging
    logging.getLogger("audit").info("roster_csv exported by user_id=%s", request.user.id)
    rows = [[t.seat.floor, t.seat.section, t.seat.row, t.seat.number, t.manual_code, t.order.buyer_name,
             t.recipient_name, t.order.number, t.get_status_display()] for t in qs]
    return _csv_response("roster.csv", ["階", "区分", "列", "番", "受付用番号", "申込者", "譲渡先の宛名", "注文番号", "状態"], rows)


@admin_required
def orders_csv(request):
    perf = current_performance()
    import logging
    logging.getLogger("audit").info("orders_csv exported by user_id=%s", request.user.id)
    qs = Order.objects.filter(performance=perf).select_related("coupon").order_by("created_at")
    rows = [[o.number, o.get_kind_display(), o.get_status_display(), o.quantity, o.amount, o.buyer_name, o.buyer_email,
             o.coupon.name if o.coupon else "", timezone.localtime(o.created_at).strftime("%Y-%m-%d %H:%M"),
             o.stripe_payment_intent] for o in qs]
    return _csv_response("orders.csv", ["注文番号", "種別", "状態", "枚数", "金額", "お名前", "メール", "クーポン", "日時", "決済参照"], rows)


@admin_required
def seat_import(request):
    """座席 CSV の取込み。まず差分を表示し、確認してから反映する。"""
    perf = current_performance()
    ctx = {"perf": perf}
    if request.method == "POST":
        f = request.FILES.get("csv")
        data = f.read().decode("utf-8-sig") if f else request.POST.get("data", "")
        apply = request.POST.get("apply") == "1"
        report = import_seats(perf, data, apply=apply)
        ctx.update({"report": report, "data": data, "applied": apply and report["ok"]})
        if apply and report["ok"]:
            messages.success(request, "座席を取り込みました。")
    return render(request, "staff/seat_import.html", ctx)


@admin_required
def seat_map_admin(request):
    perf = current_performance()
    return render(request, "staff/seat_map.html", {"perf": perf, "zone_groups": ZONE_GROUPS, "zone_labels": ZONE_LABELS})


@admin_required
def seat_admin_data(request):
    perf = current_performance()
    tickets = {t.seat_id: t for t in Ticket.objects.filter(order__performance=perf, status__in=Ticket.ACTIVE)
               .select_related("order")}
    out = []
    for s in Seat.objects.filter(performance=perf):
        t = tickets.get(s.id)
        out.append([s.id, s.floor, s.section, s.row, s.number, round(s.x, 1), round(s.y, 1),
                    t.status if t else ("free" if s.sellable else "na"), s.block,
                    (t.order.buyer_name if t else ""), (t.recipient_name or t.recipient_email if t else ""), s.zone])
    return JsonResponse({"seats": out})


@admin_required
def ticket_undo_checkin(request, ticket_id):
    t = get_object_or_404(Ticket, id=ticket_id)
    if request.method == "POST":
        try:
            services.undo_check_in(request.user, t, request.POST.get("reason", "").strip())
            messages.success(request, "入場を取り消しました。")
        except services.OrderError as e:
            messages.error(request, str(e))
        return redirect(f"/admin/tickets/ticket/{t.id}/change/")
    return render(request, "staff/undo_checkin.html", {"t": t})
