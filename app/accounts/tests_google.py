"""Google ログイン。Google との通信 (authorize_access_token) はモックし、こちらの判断の部分を確かめる。"""
import re
import time
from unittest import mock

import pytest
from django.core import mail
from django.test import Client

from accounts.models import SocialIdentity, User
from tickets.tests.helpers import make_perf

ISS = "https://accounts.google.com"


@pytest.fixture(autouse=True)
def google_on(settings):
    settings.GOOGLE_CLIENT_ID = "test-client"
    settings.GOOGLE_CLIENT_SECRET = "test-secret"


def _token(sub="g-123", email="g@example.org", verified=True, iss=ISS, name="グーグル 太郎"):
    return {"userinfo": {"iss": iss, "sub": sub, "email": email, "email_verified": verified, "name": name}}


def _google(client, token, intent="login"):
    """ボタン → Google (リダイレクト先の確認) → コールバック。"""
    r = client.post("/login/google/", {"intent": intent, "next": "/my/"})
    assert r.status_code == 302
    loc = r["Location"]
    assert loc.startswith("https://accounts.google.com/")
    assert "code_challenge_method=S256" in loc and "state=" in loc and "nonce=" in loc
    assert "redirect_uri=http%3A%2F%2Ftestserver%2Flogin%2Fgoogle%2Fcallback%2F" in loc
    with mock.patch("authlib.integrations.django_client.apps.DjangoOAuth2App.authorize_access_token",
                    return_value=token):
        return client.get("/login/google/callback/")


@pytest.fixture
def no_metadata():
    meta = {"authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_endpoint": "https://oauth2.googleapis.com/token",
            "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs", "issuer": ISS}
    with mock.patch("authlib.integrations.django_client.apps.DjangoOAuth2App.load_server_metadata", return_value=meta):
        yield


@pytest.mark.django_db
def test_new_user_by_google(no_metadata):
    make_perf()
    c = Client()
    r = _google(c, _token())
    assert r.status_code == 302 and r["Location"] == "/my/"
    u = User.objects.get(email="g@example.org")
    assert SocialIdentity.objects.get(user=u).subject == "g-123"
    assert c.get("/my/").status_code == 200
    # 2回目は同じアカウントに入る (メールアドレスが変わっていても sub で識別)
    c2 = Client()
    _google(c2, _token(email="changed@example.org"))
    assert User.objects.count() == 1


@pytest.mark.django_db
def test_existing_email_is_not_auto_merged(no_metadata):
    make_perf()
    User.objects.create_user("g@example.org")
    r = _google(Client(), _token())
    assert r.status_code == 409
    assert SocialIdentity.objects.count() == 0


@pytest.mark.django_db
def test_unverified_email_and_wrong_issuer_rejected(no_metadata):
    make_perf()
    assert _google(Client(), _token(verified=False)).status_code == 400
    assert _google(Client(), _token(iss="https://evil.example")).status_code == 400
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_failed_validation_is_rejected(no_metadata):
    make_perf()
    c = Client()
    c.post("/login/google/", {"intent": "login"})
    with mock.patch("authlib.integrations.django_client.apps.DjangoOAuth2App.authorize_access_token",
                    side_effect=Exception("mismatching_state")):
        assert c.get("/login/google/callback/").status_code == 400


@pytest.mark.django_db
def test_get_does_not_start_flow():
    assert Client().get("/login/google/").status_code == 405


@pytest.mark.django_db(transaction=True)
def test_link_requires_recent_email_login(no_metadata):
    make_perf()
    c = Client()
    mail.outbox.clear()
    c.post("/login/", {"email": "member@example.org"})
    raw = re.search(r"#t=([A-Za-z0-9_-]+)", mail.outbox[-1].body).group(1)
    c.post("/login/verify/", {"t": raw})
    # 直近のメールログインなら連携できる
    _google(c, _token(email="other@gmail.com"), intent="link")
    u = User.objects.get(email="member@example.org")
    assert SocialIdentity.objects.get(user=u).email == "other@gmail.com"
    # 以後は Google でそのアカウントに入れる
    c2 = Client()
    _google(c2, _token(email="other@gmail.com"))
    assert c2.get("/account/").context["user"].email == "member@example.org"
    # 解除
    c.post("/account/google/unlink/")
    assert not SocialIdentity.objects.filter(user=u).exists()
    # 時間が経っていたら連携できない
    s = c.session
    s["login_at"] = time.time() - 3600
    s.save()
    _google(c, _token(email="other@gmail.com"), intent="link")
    assert not SocialIdentity.objects.filter(user=u).exists()


@pytest.mark.django_db
def test_staff_cannot_use_google(no_metadata):
    make_perf()
    s = User.objects.create_user("staff@example.org", password="pw-xyz-123456", is_staff=True)
    SocialIdentity.objects.create(user=s, provider="google", issuer=ISS, subject="g-staff", email="s@gmail.com")
    assert _google(Client(), _token(sub="g-staff")).status_code == 403


@pytest.mark.django_db
def test_button_hidden_when_not_configured(settings):
    make_perf()
    settings.GOOGLE_CLIENT_ID = ""
    assert "Google でログイン" not in Client().get("/login/").content.decode()
    assert Client().post("/login/google/").status_code == 404
