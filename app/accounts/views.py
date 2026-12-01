"""メールの認証リンクによるログイン (パスワードなし)。

リンクのトークンは URL のフラグメント (#t=...) に入れる。フラグメントはサーバーに送られないので、
アクセスログ・Cloud Run のリクエストログ・Referer に残らない。確認ページの JavaScript が
フォームに移して POST したときだけ消費する (メールのリンクプレビューやセキュリティスキャンの GET では消費されない)。
"""
import logging

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from tickets.mailer import send_direct

from . import ratelimit
from .models import LoginToken, User, normalize_email

log = logging.getLogger(__name__)


class EmailForm(forms.Form):
    email = forms.EmailField(label="メールアドレス", max_length=254,
                             widget=forms.EmailInput(attrs={"autocomplete": "email", "inputmode": "email"}))


def _safe_next(request, url):
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return url
    return "/my/"


def login_view(request):
    next_url = _safe_next(request, request.GET.get("next") or request.POST.get("next"))
    if request.user.is_authenticated and request.method == "GET":
        return redirect(next_url)
    form = EmailForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = normalize_email(form.cleaned_data["email"])
        ip = ratelimit.client_ip(request)
        # 登録の有無・回数制限にかかわらず、画面の応答は同じにする
        if ratelimit.hit("login_email", email) and ratelimit.hit("login_ip", ip):
            _send_login_link(email, next_url, LoginToken.PURPOSE_LOGIN)
        else:
            log.warning("ログイン用メールの回数制限")
        request.session["login_email_hint"] = email
        return redirect("accounts:login_sent")
    step = 3 if next_url.startswith("/order/") else None  # 申込の途中なら手順を表示
    from . import google
    return render(request, "accounts/login.html", {"form": form, "next": next_url, "step": step,
                                                   "google_enabled": google.enabled()})


def _send_login_link(email, next_url, purpose, user=None):
    tok, raw = LoginToken.issue(email, settings.LOGIN_TOKEN_TTL, purpose=purpose, user=user, next_url=next_url)
    path = "/login/verify/" if purpose == LoginToken.PURPOSE_LOGIN else "/account/email/verify/"
    link = f"{settings.SITE_URL}{path}#t={raw}"
    try:
        send_direct(email, "【ログイン用リンク】オーケストラ・ダスビダーニャ チケット" if purpose == LoginToken.PURPOSE_LOGIN
                    else "【メールアドレスの確認】オーケストラ・ダスビダーニャ チケット",
                    "login_link" if purpose == LoginToken.PURPOSE_LOGIN else "change_email_link",
                    {"link": link, "minutes": settings.LOGIN_TOKEN_TTL // 60})
    except Exception:  # noqa: BLE001
        log.exception("ログイン用メールの送信に失敗")


def login_sent(request):
    return render(request, "accounts/login_sent.html", {
        "email": request.session.get("login_email_hint", ""), "minutes": settings.LOGIN_TOKEN_TTL // 60})


def login_verify(request):
    if request.method == "POST":
        tok = LoginToken.consume(request.POST.get("t", ""), LoginToken.PURPOSE_LOGIN)
        if tok is None:
            return render(request, "accounts/login_failed.html", status=400)
        user = User.objects.filter(email=tok.email).first()
        if user is None:
            try:
                with transaction.atomic():
                    user = User.objects.create_user(tok.email)
            except IntegrityError:
                user = User.objects.get(email=tok.email)
        if not user.is_active:
            return render(request, "accounts/login_failed.html", status=403)
        # スタッフのアカウントはメールのリンクではログインさせない (パスワード + 管理者は 2 段階認証)
        if user.is_staff:
            return render(request, "accounts/login_failed.html", {"staff": True}, status=403)
        keep = {k: request.session[k] for k in ("sel", "coupon_id") if k in request.session}
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")  # セッション ID を作り直す
        request.session["login_method"] = "email"
        request.session.update(keep)
        return redirect(_safe_next(request, tok.next_url))
    return render(request, "accounts/login_verify.html")


@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, "ログアウトしました。")
    return redirect("/")


@require_POST
@login_required
def logout_all(request):
    User.objects.filter(id=request.user.id).update(session_epoch=request.user.session_epoch + 1)
    logout(request)
    messages.info(request, "すべての端末からログアウトしました。")
    return redirect("/")


class NameForm(forms.Form):
    name = forms.CharField(label="お名前", max_length=100)


@login_required
def account_view(request):
    form = NameForm(request.POST or None, initial={"name": request.user.name})
    if request.method == "POST" and form.is_valid():
        request.user.name = form.cleaned_data["name"].strip()
        request.user.save(update_fields=["name"])
        messages.success(request, "お名前を変更しました。")
        return redirect("accounts:account")
    from . import google
    ident = request.user.social_identities.filter(provider="google").first()
    return render(request, "accounts/account.html", {"form": form, "google_enabled": google.enabled(), "google_ident": ident})


@login_required
def change_email(request):
    form = EmailForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = normalize_email(form.cleaned_data["email"])
        if ratelimit.hit("login_email", email) and ratelimit.hit("login_ip", ratelimit.client_ip(request)):
            if not User.objects.filter(email=email).exists():
                _send_login_link(email, "/account/", LoginToken.PURPOSE_CHANGE_EMAIL, user=request.user)
        return render(request, "accounts/change_email_sent.html", {"email": email})
    return render(request, "accounts/change_email.html", {"form": form})


@login_required
def change_email_verify(request):
    if request.method == "POST":
        tok = LoginToken.consume(request.POST.get("t", ""), LoginToken.PURPOSE_CHANGE_EMAIL)
        if tok is None or tok.user_id != request.user.id:
            return render(request, "accounts/login_failed.html", status=400)
        try:
            validate_email(tok.email)
            with transaction.atomic():
                request.user.email = tok.email
                request.user.save(update_fields=["email"])
        except Exception:  # noqa: BLE001
            return render(request, "accounts/login_failed.html", status=400)
        messages.success(request, "メールアドレスを変更しました。")
        return redirect("accounts:account")
    return render(request, "accounts/login_verify.html", {"change_email": True})
