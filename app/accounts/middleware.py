import time

from django.conf import settings
from django.contrib.auth import logout


class SessionPolicyMiddleware:
    """ログインからの経過時間 (購入者90日・スタッフは短い) と、全端末ログアウトを強制する。

    セッションの期限は通常のアクセスでは延長しない (ログイン時刻を基準にする)。
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            s = request.session
            login_at = s.get("login_at", 0)
            max_age = settings.STAFF_SESSION_MAX_AGE if user.is_staff else settings.CUSTOMER_SESSION_MAX_AGE
            if time.time() - login_at > max_age or s.get("epoch") != user.session_epoch:
                logout(request)
            else:
                # Cookie とサーバー側の期限もログイン時刻に合わせる
                remain = int(login_at + max_age - time.time())
                if s.get_expiry_age() > remain:
                    s.set_expiry(max(remain, 1))
        return self.get_response(request)


def mark_login(request, user):
    request.session["login_at"] = time.time()
    request.session["epoch"] = user.session_epoch
    max_age = settings.STAFF_SESSION_MAX_AGE if user.is_staff else settings.CUSTOMER_SESSION_MAX_AGE
    request.session.set_expiry(max_age)
