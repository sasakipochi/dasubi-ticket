from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from django_otp.admin import OTPAdminSite

from accounts import google as ag
from accounts import views as av
from tickets import staff_views as sv
from tickets import views as tv

# 管理画面は 2 段階認証 (TOTP) 必須。テスト期間だけ ADMIN_REQUIRE_OTP=false でパスワードのみにできる
if settings.ADMIN_REQUIRE_OTP:
    admin.site.__class__ = OTPAdminSite
admin.site.site_header = "ダスビダーニャ チケット 管理"
admin.site.site_title = "チケット管理"
admin.site.index_title = "管理"

accounts_patterns = ([
    path("login/", av.login_view, name="login"),
    path("login/sent/", av.login_sent, name="login_sent"),
    path("login/verify/", av.login_verify, name="login_verify"),
    path("login/google/", ag.start, name="google_start"),
    path("login/google/callback/", ag.callback, name="google_callback"),
    path("account/google/unlink/", ag.unlink, name="google_unlink"),
    path("logout/", av.logout_view, name="logout"),
    path("logout/all/", av.logout_all, name="logout_all"),
    path("account/", av.account_view, name="account"),
    path("account/email/", av.change_email, name="change_email"),
    path("account/email/verify/", av.change_email_verify, name="change_email_verify"),
], "accounts")

tickets_patterns = ([
    path("", tv.home, name="home"),
    path("invite/", tv.invite, name="invite"),
    path("buy/", tv.buy, name="buy"),
    path("seats/", tv.seats, name="seats"),
    path("seats/data.json", tv.seats_data, name="seats_data"),
    path("seats/select/", tv.seats_select, name="seats_select"),
    path("order/confirm/", tv.confirm, name="confirm"),
    path("order/<str:number>/", tv.order_done, name="order_done"),
    path("order/<str:number>/pay/", tv.order_pay, name="order_pay"),
    path("order/<str:number>/cancel/", tv.order_cancel, name="order_cancel"),
    path("my/", tv.my_tickets, name="my"),
    path("my/tickets/<int:ticket_id>/", tv.ticket_detail, name="ticket"),
    path("my/tickets/<int:ticket_id>/qr.png", tv.ticket_qr_png, name="ticket_qr"),
    path("my/tickets/<int:ticket_id>/<str:action>/", tv.ticket_action, name="ticket_action"),
    path("my/tickets.pdf", tv.tickets_pdf, name="tickets_pdf"),
    path("my/transfer/", tv.transfer, name="transfer"),
    path("my/mail/", tv.mail_to_self, name="mail_self"),
    path("guide/<str:page>/", tv.guide, name="guide"),
    path("check/", tv.check_ticket, name="check"),
], "tickets")

staff_patterns = ([
    path("login/", sv.StaffLoginView.as_view(), name="login"),
    path("checkin/", sv.checkin, name="checkin"),
    path("checkin/scan/", sv.checkin_scan, name="checkin_scan"),
    path("checkin/search/", sv.checkin_search, name="checkin_search"),
    path("", sv.dashboard, name="dashboard"),
    path("roster.csv", sv.roster_csv, name="roster_csv"),
    path("orders.csv", sv.orders_csv, name="orders_csv"),
    path("seats/import/", sv.seat_import, name="seat_import"),
    path("seats/map/", sv.seat_map_admin, name="seat_map"),
    path("seats/map/data.json", sv.seat_admin_data, name="seat_map_data"),
    path("tickets/<int:ticket_id>/undo-checkin/", sv.ticket_undo_checkin, name="undo_checkin"),
], "staff")

urlpatterns = [
    path("admin/", admin.site.urls),
    path("staff/", include(staff_patterns)),
    # Amazon SES の配信・バウンス・苦情イベント (SNS 経由)。処理は tickets/webhooks.py
    path("anymail/", include("anymail.urls")),
    path("healthz", tv.healthz, name="healthz"),
    path("stripe/webhook/", tv.stripe_webhook, name="stripe_webhook"),
    path("", include(accounts_patterns)),
    path("", include(tickets_patterns)),
]
