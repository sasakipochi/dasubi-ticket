"""ダスビダーニャ チケットシステムの設定。

値はすべて環境変数から読む。k3s では ConfigMap/Secret、Cloud Run では環境変数と Secret Manager で渡す。
"""
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=None):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


TESTING = "pytest" in sys.modules or env_bool("DJANGO_TESTING")
if TESTING:
    os.environ.setdefault("EMAIL_MODE", "locmem")
    os.environ.setdefault("SITE_URL", "http://testserver")
    os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "testserver,localhost")
DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = env("DJANGO_SECRET_KEY") or ("dev-insecure-key" if DEBUG or TESTING else None)
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY が設定されていません")

# 公開 URL (メール中のリンクに使う)。末尾の / なし
SITE_URL = env("SITE_URL", "http://dasubi-ticket.localhost").rstrip("/")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", urlparse(SITE_URL).hostname + ",localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", SITE_URL)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "anymail",
    "accounts",
    "tickets",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "accounts.middleware.SessionPolicyMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "tickets.middleware.NoStoreMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "tickets.context.site",
            ],
        },
    },
]


def _database_from_url(url):
    u = urlparse(url)
    opts = {}
    host = u.hostname or ""
    # Cloud SQL の Unix ソケット: postgresql://user:pass@/db?host=/cloudsql/PROJECT:REGION:INSTANCE
    if u.query:
        for kv in u.query.split("&"):
            k, _, v = kv.partition("=")
            if k == "host":
                host = v
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": u.path.lstrip("/"),
        "USER": u.username or "",
        "PASSWORD": u.password or "",
        "HOST": host,
        "PORT": str(u.port or ""),
        "CONN_MAX_AGE": int(env("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": opts,
    }


DATABASES = {"default": _database_from_url(env("DATABASE_URL", "postgresql://dasubi:dev@127.0.0.1:55432/dasubi"))}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
LOGIN_URL = "accounts:login"

# 複数インスタンスで共有するため DB キャッシュを使う (回数制限に使用)
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
    }
}

LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not DEBUG and not TESTING
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

# --- セッション -------------------------------------------------------------
# DB に保存し、Cookie にはセッション ID だけを入れる。
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 90 * 24 * 3600
SESSION_SAVE_EVERY_REQUEST = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_DOMAIN = None  # ホスト限定
SECURE = SITE_URL.startswith("https://")
SESSION_COOKIE_SECURE = SECURE
CSRF_COOKIE_SECURE = SECURE
CSRF_COOKIE_HTTPONLY = True
if SECURE:
    SESSION_COOKIE_NAME = "__Host-sessionid"
    CSRF_COOKIE_NAME = "__Host-csrftoken"
# 購入者のログインは最長90日 (通常のアクセスでは延長しない)。スタッフは当日の業務時間に合わせる。
CUSTOMER_SESSION_MAX_AGE = int(env("CUSTOMER_SESSION_MAX_AGE", str(90 * 24 * 3600)))
STAFF_SESSION_MAX_AGE = int(env("STAFF_SESSION_MAX_AGE", str(12 * 3600)))
# 認証リンクの有効期限 (メールを開くのが遅い利用者に合わせて 30 分)
LOGIN_TOKEN_TTL = int(env("LOGIN_TOKEN_TTL", str(30 * 60)))

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if SECURE else None
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_HSTS_SECONDS = int(env("SECURE_HSTS_SECONDS", "0"))
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
X_FRAME_OPTIONS = "DENY"

# --- メール -----------------------------------------------------------------
# EMAIL_MODE=smtp (Mailpit) / ses (Amazon SES) / locmem (テスト)
EMAIL_MODE = env("EMAIL_MODE", "smtp")
AWS_REGION = env("AWS_REGION", "ap-northeast-1")
# Cloud Run のサービスアカウントで引き受ける AWS のロール (空なら boto3 の通常の認証)
AWS_ROLE_ARN = env("AWS_ROLE_ARN", "")
AWS_WEB_IDENTITY_AUDIENCE = env("AWS_WEB_IDENTITY_AUDIENCE", "sts.amazonaws.com")
if EMAIL_MODE == "ses":
    EMAIL_BACKEND = "config.ses_backend.EmailBackend"
    ANYMAIL = {
        "AMAZON_SES_CLIENT_PARAMS": {"region_name": AWS_REGION},
        "AMAZON_SES_CONFIGURATION_SET_NAME": env("SES_CONFIGURATION_SET", "dasubi-ticket"),
        "WEBHOOK_SECRET": env("ANYMAIL_WEBHOOK_SECRET", ""),
    }
elif EMAIL_MODE == "locmem":
    EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env("EMAIL_HOST", "127.0.0.1")
    EMAIL_PORT = int(env("EMAIL_PORT", "1025"))
EMAIL_TIMEOUT = int(env("EMAIL_TIMEOUT", "10"))
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "オーケストラ・ダスビダーニャ チケット係 <noreply@ticket.dasubi.org>")
REPLY_TO_EMAIL = env("REPLY_TO_EMAIL", "info@dasubi.org")
# ステージング用: 空でなければ、ここに挙げた宛先 (カンマ区切り) 以外にはメールを送らない
EMAIL_ALLOWED_RECIPIENTS = [a.lower() for a in env_list("EMAIL_ALLOWED_RECIPIENTS")]
CONTACT_EMAIL = env("CONTACT_EMAIL", "info@dasubi.org")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# 回数制限
RATE_LIMITS = {
    # (回数, 秒)
    "login_email": (5, 3600),  # 宛先ごと
    "login_ip": (30, 3600),  # 送信元 IP ごと
    "coupon_ip": (20, 3600),
    "coupon_user": (20, 3600),
    "transfer_user": (100, 3600),
    "resend_ticket": (5, 3600),  # チケットごと
    "self_mail_user": (10, 3600),
    "check_ip": (60, 3600),  # チケットが有効か確かめる
}
# レート制限で使う送信元 IP の取り方 (Cloud Run / Traefik の前段が付ける X-Forwarded-For の右から何番目か)
TRUSTED_PROXY_COUNT = int(env("TRUSTED_PROXY_COUNT", "1"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        # リクエストの URL をログに出さない (django.server は runserver のアクセスログ)
        "django.server": {"level": "WARNING"},
    },
}

OTP_TOTP_ISSUER = "dasubi-ticket"
# 管理画面の 2 段階認証。テスト期間だけ false にして、パスワードだけで試せるようにする (正式公開前に必ず true に戻す)
ADMIN_REQUIRE_OTP = env_bool("ADMIN_REQUIRE_OTP", True)

# 一般販売 (Stripe Checkout)。キーが空なら一般販売は動かない
STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = env("STRIPE_WEBHOOK_SECRET", "")
STRIPE_LIVEMODE = env_bool("STRIPE_LIVEMODE", False)  # 本番キーを使うときだけ true
# 決済画面 (仮押さえ) の期限。Stripe の制約で 30 分以上
CHECKOUT_MINUTES = int(env("CHECKOUT_MINUTES", "30"))

# Google ログイン (空なら「Google でログイン」を出さない)
GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET", "")
