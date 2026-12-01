from django.contrib import admin, messages
from django.utils.html import format_html

from . import mailer, services
from .models import (CheckInLog, Coupon, EmailOutbox, Order, Performance, RetiredCode, Seat, StripeEvent, Ticket,
                     TicketEvent)


@admin.register(Performance)
class PerformanceAdmin(admin.ModelAdmin):
    list_display = ["title", "starts_at", "invite_state", "general_state"]


@admin.register(Seat)
class SeatAdmin(admin.ModelAdmin):
    list_display = ["seat_key", "floor", "section", "row", "number", "sellable", "block", "note"]
    list_filter = ["floor", "section", "block", "sellable"]
    search_fields = ["seat_key", "row", "note"]
    list_editable = ["sellable", "block"]
    list_per_page = 200
    actions = ["set_invite", "set_general", "set_reserved", "set_unsellable", "set_sellable"]

    def _set(self, request, qs, **kw):
        n = qs.update(**kw)
        self.message_user(request, f"{n} 席を変更しました。")

    @admin.action(description="ブロックを「招待 (invite)」にする")
    def set_invite(self, request, qs):
        self._set(request, qs, block="invite")

    @admin.action(description="ブロックを「一般販売 (general)」にする")
    def set_general(self, request, qs):
        self._set(request, qs, block="general")

    @admin.action(description="ブロックを「関係者 (reserved)」にする")
    def set_reserved(self, request, qs):
        self._set(request, qs, block="reserved")

    @admin.action(description="販売対象外にする")
    def set_unsellable(self, request, qs):
        self._set(request, qs, sellable=False)

    @admin.action(description="販売対象にする")
    def set_sellable(self, request, qs):
        self._set(request, qs, sellable=True)


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "max_tickets", "used_tickets", "remaining", "max_per_order", "blocks", "active", "valid_until"]
    readonly_fields = ["used_tickets", "invite_link"]
    list_filter = ["active"]
    actions = ["deactivate"]

    @admin.display(description="招待状に載せるリンク")
    def invite_link(self, obj):
        from django.conf import settings
        if not obj.pk:
            return "-"
        url = f"{settings.SITE_URL}/invite/#c={obj.code}"
        return format_html("<code>{}</code>", url)

    @admin.action(description="無効にする")
    def deactivate(self, request, qs):
        n = qs.update(active=False)
        self.message_user(request, f"{n} 件を無効にしました。")


class TicketInline(admin.TabularInline):
    model = Ticket
    fields = ["seat", "status", "manual_code", "recipient_email", "recipient_name", "checked_in_at"]
    readonly_fields = fields
    extra = 0
    can_delete = False
    show_change_link = True


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ["number", "kind", "status", "quantity", "amount", "buyer_name", "buyer_email", "coupon", "created_at", "review_note"]
    list_filter = ["kind", "status", "coupon"]
    search_fields = ["number", "buyer_name", "buyer_email"]
    readonly_fields = [f.name for f in Order._meta.fields]
    inlines = [TicketInline]

    def has_add_permission(self, request):
        return False


class EventInline(admin.TabularInline):
    model = TicketEvent
    fields = ["created_at", "kind", "actor", "detail"]
    readonly_fields = fields
    extra = 0
    can_delete = False


class EmailInline(admin.TabularInline):
    model = EmailOutbox
    fk_name = "ticket"
    fields = ["created_at", "kind", "to", "status", "attempts", "sent_at", "last_error"]
    readonly_fields = fields
    extra = 0
    can_delete = False


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ["seat", "status", "manual_code", "order", "buyer", "recipient_email", "recipient_name", "checked_in_at"]
    list_filter = ["status", "order__kind", "seat__floor"]
    search_fields = ["manual_code", "order__number", "order__buyer_name", "order__buyer_email", "recipient_email", "recipient_name"]
    readonly_fields = ["order", "seat", "status", "manual_code", "code_version", "recipient_email", "recipient_name",
                       "transferred_at", "checked_in_at", "checked_in_by", "checked_in_device", "cancelled_at", "tools"]
    exclude = ["qr_token"]
    inlines = [EventInline, EmailInline]
    actions = ["cancel_tickets"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="申込者")
    def buyer(self, obj):
        return obj.order.buyer_name

    @admin.display(description="操作")
    def tools(self, obj):
        if obj.status == Ticket.STATUS_USED:
            return format_html('<a href="/staff/tickets/{}/undo-checkin/">入場を取り消す (理由が必要)</a>', obj.id)
        return "-"

    @admin.action(description="取消する (返金なし・席は販売可能に戻る)")
    def cancel_tickets(self, request, qs):
        n = 0
        for t in qs:
            try:
                services.admin_cancel(request.user, t, "管理画面から一括取消")
                n += 1
            except services.OrderError as e:
                self.message_user(request, f"{t}: {e}", messages.WARNING)
        self.message_user(request, f"{n} 枚を取消しました。")


@admin.register(EmailOutbox)
class EmailOutboxAdmin(admin.ModelAdmin):
    list_display = ["created_at", "kind", "to", "subject", "status", "attempts", "sent_at", "last_error_short"]
    list_filter = ["status", "kind"]
    search_fields = ["to", "subject"]
    readonly_fields = [f.name for f in EmailOutbox._meta.fields]
    actions = ["requeue"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="エラー")
    def last_error_short(self, obj):
        return (obj.last_error or "")[:60]

    @admin.action(description="再送する")
    def requeue(self, request, qs):
        for ob in qs:
            mailer.requeue(ob)
        self.message_user(request, f"{qs.count()} 通を送信待ちに戻しました。")


@admin.register(CheckInLog)
class CheckInLogAdmin(admin.ModelAdmin):
    list_display = ["created_at", "result", "method", "ticket", "staff", "device"]
    list_filter = ["result", "method"]
    readonly_fields = [f.name for f in CheckInLog._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(RetiredCode)
class RetiredCodeAdmin(admin.ModelAdmin):
    list_display = ["ticket", "manual_code", "code_version", "retired_at"]
    readonly_fields = ["ticket", "manual_code", "code_version", "retired_at"]
    exclude = ["qr_token"]

    def has_add_permission(self, request):
        return False


@admin.register(StripeEvent)
class StripeEventAdmin(admin.ModelAdmin):
    list_display = ["received_at", "type", "order_number", "result", "livemode"]
    list_filter = ["type", "livemode"]
    search_fields = ["event_id", "order_number"]
    readonly_fields = [f.name for f in StripeEvent._meta.fields]

    def has_add_permission(self, request):
        return False
