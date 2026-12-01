import hashlib
import secrets

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone


def normalize_email(email):
    return (email or "").strip().lower()


class UserManager(BaseUserManager):
    def create_user(self, email, name="", password=None, **extra):
        user = self.model(email=normalize_email(email), name=name, **extra)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()  # 購入者はパスワードを持たない
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password, name="", **extra):
        return self.create_user(email, name, password, is_staff=True, is_superuser=True, **extra)

    def get_by_natural_key(self, email):
        return self.get(email=normalize_email(email))


class User(AbstractBaseUser, PermissionsMixin):
    """購入者・受付スタッフ・管理者の共通アカウント。

    購入者はパスワードなし (メールの認証リンクのみ)。スタッフはパスワード + 管理者は TOTP。
    """

    email = models.EmailField("メールアドレス", unique=True)
    name = models.CharField("お名前", max_length=100, blank=True)
    is_staff = models.BooleanField("スタッフ", default=False)
    is_active = models.BooleanField("有効", default=True)
    date_joined = models.DateTimeField("登録日時", default=timezone.now)
    # 全端末からのログアウト用。値を変えると、それ以前に発行したセッションはすべて無効になる
    session_epoch = models.PositiveIntegerField(default=0)

    objects = UserManager()
    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = "利用者"
        verbose_name_plural = "利用者"

    def __str__(self):
        return f"{self.name or '(名前未登録)'} <{self.email}>"

    def save(self, *args, **kwargs):
        self.email = normalize_email(self.email)
        super().save(*args, **kwargs)

    @property
    def is_checkin_staff(self):
        return self.is_active and self.is_staff and (
            self.is_superuser or self.groups.filter(name__in=["受付", "管理者"]).exists()
        )


def hash_token(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


class LoginToken(models.Model):
    """メールの認証リンク。DB にはハッシュだけを保存し、1回だけ使える。"""

    PURPOSE_LOGIN = "login"
    PURPOSE_CHANGE_EMAIL = "change_email"
    PURPOSES = [(PURPOSE_LOGIN, "ログイン"), (PURPOSE_CHANGE_EMAIL, "メールアドレス変更")]

    token_hash = models.CharField(max_length=64, unique=True)
    email = models.EmailField()
    purpose = models.CharField(max_length=20, choices=PURPOSES, default=PURPOSE_LOGIN)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE)
    next_url = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["email", "created_at"])]

    @classmethod
    def issue(cls, email, ttl_seconds, purpose=PURPOSE_LOGIN, user=None, next_url=""):
        raw = secrets.token_urlsafe(32)
        obj = cls.objects.create(
            token_hash=hash_token(raw), email=normalize_email(email), purpose=purpose, user=user,
            next_url=next_url, expires_at=timezone.now() + timezone.timedelta(seconds=ttl_seconds),
        )
        return obj, raw

    @classmethod
    def consume(cls, raw, purpose):
        """有効なら使用済みにして返す。同時に使われても成功するのは1回だけ。"""
        now = timezone.now()
        h = hash_token(raw or "")
        n = cls.objects.filter(token_hash=h, purpose=purpose, used_at__isnull=True, expires_at__gt=now).update(used_at=now)
        if n != 1:
            return None
        return cls.objects.get(token_hash=h)


class SocialIdentity(models.Model):
    """外部ログイン (Google など) とアカウントの結び付け。issuer と sub で識別し、メールアドレスでは統合しない。"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="social_identities")
    provider = models.CharField(max_length=20)  # "google"
    issuer = models.CharField(max_length=200)
    subject = models.CharField(max_length=255)
    email = models.EmailField(blank=True)  # 連携時点の Google 側のアドレス (表示用)
    created_at = models.DateTimeField(auto_now_add=True)
    last_login_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["issuer", "subject"], name="uniq_social_issuer_sub"),
            models.UniqueConstraint(fields=["user", "provider"], name="uniq_social_user_provider"),
        ]
        verbose_name = "外部ログイン"
        verbose_name_plural = "外部ログイン"
