"""Amazon SES への送信 (anymail) を、AWS のアクセスキーなしで行う。

Cloud Run ではメタデータサーバーからサービスアカウントの ID トークンを取り、
AWS STS の AssumeRoleWithWebIdentity で SES 送信用ロールの一時的な認証情報を得る。
認証情報は期限の少し前に自動で取り直す (botocore の RefreshableCredentials)。
AWS_ROLE_ARN が空のときは boto3 の通常の方法 (環境変数・プロファイル) で認証する。
"""
import threading
import urllib.request

import boto3
import botocore.session
from anymail.backends.amazon_ses import EmailBackend as AnymailSESBackend
from botocore.credentials import RefreshableCredentials
from django.conf import settings

METADATA_URL = ("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/"
                "identity?audience={aud}&format=full")
_lock = threading.Lock()
_botocore_session = None


def _google_id_token(audience):
    req = urllib.request.Request(METADATA_URL.format(aud=audience), headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read().decode()


def _fetch_credentials():
    sts = boto3.client("sts", region_name=settings.AWS_REGION)
    res = sts.assume_role_with_web_identity(
        RoleArn=settings.AWS_ROLE_ARN,
        RoleSessionName="dasubi-ticket-run",
        WebIdentityToken=_google_id_token(settings.AWS_WEB_IDENTITY_AUDIENCE),
        DurationSeconds=3600,
    )
    c = res["Credentials"]
    return {"access_key": c["AccessKeyId"], "secret_key": c["SecretAccessKey"], "token": c["SessionToken"],
            "expiry_time": c["Expiration"].isoformat()}


def botocore_session():
    global _botocore_session
    with _lock:
        if _botocore_session is None:
            s = botocore.session.get_session()
            s._credentials = RefreshableCredentials.create_from_metadata(
                metadata=_fetch_credentials(), refresh_using=_fetch_credentials, method="gcp-web-identity")
            _botocore_session = s
        return _botocore_session


class EmailBackend(AnymailSESBackend):
    def open(self):
        if self.client:
            return False
        if not getattr(settings, "AWS_ROLE_ARN", ""):
            return super().open()
        try:
            session = boto3.session.Session(botocore_session=botocore_session(), region_name=settings.AWS_REGION)
            self.client = session.client("sesv2", **self.client_params)
        except Exception:
            if not self.fail_silently:
                raise
            return False
        return True
