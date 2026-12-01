"""Google ログイン (OpenID Connect)。

- Authlib で認可コードフロー + PKCE (S256)。state と nonce はセッションに保存して検証し、
  ID トークンの署名・issuer・audience・期限・nonce も Authlib が検証する。
- アカウントは issuer + sub で識別する。メールアドレスが一致しても既存のアカウントに自動では結び付けない。
- 既存のアカウントへの追加 (連携) は、メールのリンクで直近にログインした状態で、Google でも認証して行う。
- 新規の利用者は、Google が確認済み (email_verified) のメールアドレスでアカウントを作る。
- スタッフのアカウントは Google ではログインできない。
"""
import logging
import time

from authlib.integrations.django_client import OAuth
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import ratelimit
from .models import SocialIdentity, User, normalize_email

log = logging.getLogger(__name__)
GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
LINK_WINDOW = 15 * 60  # 連携は、メールでのログインから15分以内

oauth = OAuth()
oauth.register(
    name="google",
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
)


def enabled():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def _client():
    if not enabled():
        raise Http404()
    c = oauth.create_client("google")
    c.client_id = settings.GOOGLE_CLIENT_ID
    c.client_secret = settings.GOOGLE_CLIENT_SECRET
    return c


def _redirect_uri():
    return settings.SITE_URL + "/login/google/callback/"


@require_POST
def start(request):
    """「Google でログイン」/「Google を連携」ボタン (POST で CSRF を検証してから Google へ)。"""
    if not ratelimit.hit("login_ip", ratelimit.client_ip(request)):
        messages.error(request, "操作の回数が多すぎます。しばらくしてからお試しください。")
        return redirect("accounts:login")
    intent = "link" if request.POST.get("intent") == "link" else "login"
    if intent == "link" and not request.user.is_authenticated:
        return redirect("accounts:login")
    request.session["google_intent"] = intent
    request.session["google_next"] = request.POST.get("next", "")
    return _client().authorize_redirect(request, _redirect_uri(), prompt="select_account")


def callback(request):
    intent = request.session.pop("google_intent", "login")
    next_url = request.session.pop("google_next", "")
    try:
        token = _client().authorize_access_token(request)
        info = token.get("userinfo") or {}
    except Exception:  # state 不一致・期限切れ・署名不正など
        log.warning("Google ログインの検証に失敗", exc_info=True)
        return render(request, "accounts/login_failed.html", {"google": True}, status=400)
    iss, sub = info.get("iss"), info.get("sub")
    if iss not in GOOGLE_ISSUERS or not sub:
        return render(request, "accounts/login_failed.html", {"google": True}, status=400)
    email = normalize_email(info.get("email"))
    ident = SocialIdentity.objects.select_related("user").filter(issuer=iss, subject=sub).first()

    if intent == "link":
        return _link(request, ident, iss, sub, email)

    if ident is None:
        if not email or not info.get("email_verified"):
            return render(request, "accounts/google_error.html", {"reason": "unverified"}, status=400)
        if User.objects.filter(email=email).exists():
            # 同じアドレスのアカウントがある: 自動では統合しない
            return render(request, "accounts/google_error.html", {"reason": "exists", "email": email}, status=409)
        try:
            with transaction.atomic():
                user = User.objects.create_user(email, name=info.get("name", "")[:100])
                ident = SocialIdentity.objects.create(user=user, provider="google", issuer=iss, subject=sub, email=email)
        except IntegrityError:
            ident = SocialIdentity.objects.select_related("user").get(issuer=iss, subject=sub)
    user = ident.user
    if not user.is_active or user.is_staff:
        return render(request, "accounts/login_failed.html", {"staff": user.is_staff}, status=403)
    SocialIdentity.objects.filter(id=ident.id).update(last_login_at=timezone.now())
    keep = {k: request.session[k] for k in ("sel", "coupon_id") if k in request.session}
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session["login_method"] = "google"
    request.session.update(keep)
    from .views import _safe_next
    return redirect(_safe_next(request, next_url))


def _link(request, ident, iss, sub, email):
    user = request.user
    if not user.is_authenticated:
        return redirect("accounts:login")
    recent = (request.session.get("login_method") == "email"
              and time.time() - request.session.get("login_at", 0) < LINK_WINDOW)
    if not recent:
        messages.error(request, "連携するには、もう一度メールでログインしてから15分以内に操作してください。")
        return redirect("accounts:account")
    if ident is not None:
        if ident.user_id == user.id:
            messages.info(request, "この Google アカウントはすでに連携しています。")
        else:
            messages.error(request, "この Google アカウントは、別のアカウントで使われています。")
        return redirect("accounts:account")
    try:
        SocialIdentity.objects.create(user=user, provider="google", issuer=iss, subject=sub, email=email)
    except IntegrityError:
        messages.error(request, "すでに別の Google アカウントを連携しています。解除してからやり直してください。")
        return redirect("accounts:account")
    messages.success(request, f"Google アカウント ({email}) を連携しました。次回から「Google でログイン」が使えます。")
    return redirect("accounts:account")


@require_POST
@login_required
def unlink(request):
    SocialIdentity.objects.filter(user=request.user, provider="google").delete()
    messages.success(request, "Google アカウントの連携を解除しました。")
    return redirect("accounts:account")
