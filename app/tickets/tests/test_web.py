"""画面を通した確認: ログイン (認証リンク)、申込、マイチケット、譲渡、受付、権限。"""
import re
import threading
import time

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.db import connection
from django.test import Client

from accounts.models import LoginToken, User
from tickets.models import Ticket

from .helpers import make_coupon, make_perf, make_seats


def _login(client, email, next_url="/my/"):
    mail.outbox.clear()
    r = client.post("/login/", {"email": email, "next": next_url})
    assert r.status_code == 302 and r["Location"] == "/login/sent/"
    body = mail.outbox[-1].body
    raw = re.search(r"/login/verify/#t=([A-Za-z0-9_-]+)", body).group(1)
    return raw


@pytest.mark.django_db(transaction=True)
def test_login_link_get_does_not_consume_and_single_use():
    make_perf()
    c = Client()
    raw = _login(c, "Buyer@Example.org")
    # メールのリンクプレビューなどの GET では消費されない
    assert c.get("/login/verify/").status_code == 200
    assert LoginToken.objects.get().used_at is None
    r = c.post("/login/verify/", {"t": raw})
    assert r.status_code == 302 and r["Location"] == "/my/"
    assert User.objects.get(email="buyer@example.org")
    # 2回目は使えない
    c2 = Client()
    assert c2.post("/login/verify/", {"t": raw}).status_code == 400


@pytest.mark.django_db(transaction=True)
def test_login_link_expired_and_unknown_same_response():
    make_perf()
    c = Client()
    raw = _login(c, "a@example.org")
    from django.utils import timezone
    LoginToken.objects.update(expires_at=timezone.now())
    assert c.post("/login/verify/", {"t": raw}).status_code == 400
    # 未登録でも登録済みでも同じ応答
    r1 = Client().post("/login/", {"email": "nobody@example.org"})
    r2 = Client().post("/login/", {"email": "a@example.org"})
    assert r1.status_code == r2.status_code == 302


@pytest.mark.django_db(transaction=True)
def test_login_token_concurrent_use_once():
    make_perf()
    tok, raw = LoginToken.issue("x@example.org", 600)
    results = []
    barrier = threading.Barrier(5)

    def run():
        barrier.wait()
        results.append(LoginToken.consume(raw, "login") is not None)
        connection.close()

    ths = [threading.Thread(target=run) for _ in range(5)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert results.count(True) == 1


@pytest.mark.django_db(transaction=True)
def test_full_invite_flow_and_transfer_via_web():
    perf = make_perf()
    seats = make_seats(perf)
    coupon = make_coupon(perf)
    c = Client()
    assert c.get("/").status_code == 200
    r = c.post("/invite/", {"code": coupon.code.replace("-", "").lower()})
    assert r.status_code == 302 and r["Location"] == "/seats/"
    assert c.get("/seats/").status_code == 200
    data = c.get("/seats/data.json").json()["seats"]
    assert len(data) == len(seats) and all(s[7] == "free" for s in data)
    r = c.post("/seats/select/", {"seat": [seats[0].id, seats[1].id]})
    assert r["Location"] == "/order/confirm/"
    r = c.get("/order/confirm/")
    assert r.status_code == 302 and r["Location"].startswith("/login/")
    raw = _login(c, "member@example.org", "/order/confirm/")
    r = c.post("/login/verify/", {"t": raw})
    assert r["Location"] == "/order/confirm/"
    page = c.get("/order/confirm/").content.decode()
    k = re.search(r'name="request_key" value="([0-9a-f]+)"', page).group(1)
    r = c.post("/order/confirm/", {"name": "団員 花子", "request_key": k})
    assert r.status_code == 302 and r["Location"].startswith("/order/D")
    tickets = list(Ticket.objects.filter(order__user__email="member@example.org"))
    assert len(tickets) == 2
    # マイチケット
    my = c.get("/my/")
    assert my.status_code == 200 and my["Cache-Control"] == "no-store"
    assert "自分用" in my.content.decode()
    # 譲渡: 確認 → 実行
    t = tickets[0]
    r = c.post("/my/transfer/", {"ticket": [t.id], "step": "confirm", "email": "g@example.org", "email2": "g@example.org", "name": "招待 様子"})
    assert "この方に譲渡する" in r.content.decode()
    k2 = re.search(r'name="request_key" value="([0-9a-f]+)"', r.content.decode()).group(1)
    mail.outbox.clear()
    r = c.post("/my/transfer/", {"ticket": [t.id], "step": "do", "email": "g@example.org", "email2": "g@example.org", "name": "招待 様子", "request_key": k2})
    assert r.status_code == 302
    assert mail.outbox[0].to == ["g@example.org"]
    my = c.get("/my/").content.decode()
    assert "g@example.org" in my and "譲渡済み" in my
    # 確認用の2回目が違うとエラー
    r = c.post("/my/transfer/", {"ticket": [tickets[1].id], "step": "confirm", "email": "h@example.org", "email2": "x@example.org"})
    assert "一致しません" in r.content.decode()
    # QR 画像・PDF
    assert c.get(f"/my/tickets/{t.id}/qr.png")["Content-Type"] == "image/png"
    pdf = c.get("/my/tickets.pdf")
    assert pdf["Content-Type"] == "application/pdf" and pdf.content[:4] == b"%PDF"
    # 他人はアクセスできない
    other = Client()
    other.force_login(User.objects.create_user("other@example.org"))
    assert other.get(f"/my/tickets/{t.id}/qr.png").status_code == 404
    assert other.get(f"/my/tickets/{t.id}/").status_code == 404
    # 座席データには申込済みとだけ出る
    data = {s[0]: s[7] for s in c.get("/seats/data.json").json()["seats"]}
    assert data[seats[0].id] == "taken"


@pytest.mark.django_db(transaction=True)
def test_checkin_requires_staff_and_scan_api():
    perf = make_perf()
    seats = make_seats(perf)
    coupon = make_coupon(perf)
    from tickets import services
    u = User.objects.create_user("m@example.org", name="M")
    o = services.place_invite_order(u, perf, coupon.id, [seats[0].id], "k" * 32, "M")
    t = o.tickets.get()
    anon = Client()
    assert anon.get("/staff/checkin/").status_code == 302
    buyer = Client()
    buyer.force_login(u)
    assert buyer.get("/staff/checkin/").status_code == 302
    assert buyer.get("/staff/").status_code == 302
    staff = User.objects.create_user("s@example.org", password="pw-xyz-12345", is_staff=True)
    staff.groups.add(Group.objects.get_or_create(name="受付")[0])
    sc = Client(enforce_csrf_checks=False)
    r = sc.post("/staff/login/", {"username": "s@example.org", "password": "pw-xyz-12345"})
    assert r.status_code == 302
    assert sc.get("/staff/checkin/").status_code == 200
    import json
    r = sc.post("/staff/checkin/scan/", json.dumps({"qr": "DSB1:" + t.qr_token, "device": "受付1"}), content_type="application/json")
    assert r.json()["result"] == "ok"
    r = sc.post("/staff/checkin/scan/", json.dumps({"qr": "DSB1:" + t.qr_token, "device": "受付2"}), content_type="application/json")
    d = r.json()
    assert d["result"] == "already" and d["checked_in_device"] == "受付1"
    # 受付スタッフは管理者の集計を見られない (2段階認証が必要)
    assert sc.get("/staff/").status_code == 302
    # 手動検索
    r = sc.get("/staff/checkin/search/", {"q": t.manual_code.replace("-", "")})
    assert r.json()["rows"][0]["id"] == t.id
    r = sc.get("/staff/checkin/search/", {"q": "1階A列1番"})
    assert r.json()["rows"][0]["id"] == t.id


@pytest.mark.django_db(transaction=True)
def test_staff_cannot_login_with_email_link():
    make_perf()
    User.objects.create_user("staff2@example.org", password="pw-xyz-12345", is_staff=True)
    c = Client()
    raw = _login(c, "staff2@example.org")
    assert c.post("/login/verify/", {"t": raw}).status_code == 403


@pytest.mark.django_db(transaction=True)
def test_session_max_age_and_logout_all(settings):
    make_perf()
    u = User.objects.create_user("p@example.org")
    c = Client()
    raw = _login(c, "p@example.org")
    c.post("/login/verify/", {"t": raw})
    assert c.get("/my/").status_code == 200
    # 全端末ログアウト
    c2 = Client()
    raw = _login(c2, "p@example.org")
    c2.post("/login/verify/", {"t": raw})
    c.post("/logout/all/")
    assert c2.get("/my/").status_code == 302
    # 最長期間を過ぎたらログアウト
    c3 = Client()
    raw = _login(c3, "p@example.org")
    c3.post("/login/verify/", {"t": raw})
    s = c3.session
    s["login_at"] = time.time() - 91 * 24 * 3600
    s.save()
    assert c3.get("/my/").status_code == 302


@pytest.mark.django_db
def test_admin_otp_can_be_relaxed_for_test_period(settings):
    make_perf()
    a = User.objects.create_user("kanri@example.org", password="pw-xyz-12345", is_staff=True)
    a.groups.add(Group.objects.get_or_create(name="管理者")[0])
    c = Client()
    c.force_login(a)
    settings.ADMIN_REQUIRE_OTP = True
    assert c.get("/staff/").status_code == 302  # 2段階認証が済んでいない
    settings.ADMIN_REQUIRE_OTP = False
    assert c.get("/staff/").status_code == 200


@pytest.mark.django_db
def test_https_post_with_same_origin_passes_csrf(settings):
    """HTTPS では Origin/Referer で CSRF を確かめる。ページが no-referrer を返すと Origin が null になり失敗する。"""
    make_perf()
    settings.CSRF_TRUSTED_ORIGINS = ["https://testserver"]
    c = Client(enforce_csrf_checks=True)
    r = c.get("/login/", secure=True)
    assert r["Referrer-Policy"] != "no-referrer"
    token = r.cookies["csrftoken"].value
    r = c.post("/login/", {"email": "a@example.org", "csrfmiddlewaretoken": token}, secure=True,
               HTTP_ORIGIN="https://testserver")
    assert r.status_code == 302
    r = c.post("/login/", {"email": "a@example.org", "csrfmiddlewaretoken": token}, secure=True, HTTP_ORIGIN="null")
    assert r.status_code == 403


@pytest.mark.django_db
def test_admin_seat_map_has_zones(settings):
    settings.ADMIN_REQUIRE_OTP = False
    perf = make_perf()
    make_seats(perf, floor=2)
    a = User.objects.create_user("kanri2@example.org", password="pw-xyz-12345", is_staff=True)
    a.groups.add(Group.objects.get_or_create(name="管理者")[0])
    c = Client()
    c.force_login(a)
    page = c.get("/staff/seats/map/").content.decode()
    assert "バルコニー左" in page and "左袖" in page
    rows = c.get("/staff/seats/map/data.json").json()["seats"]
    assert all(r[11] in ("2L", "2C", "2R", "2BL", "2BR") for r in rows)
