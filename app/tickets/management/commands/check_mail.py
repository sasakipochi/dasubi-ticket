from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "メール送信の設定を確認する (AWS のロールを引き受けられるか)。--send-to でテストメールを1通送る"

    def add_arguments(self, parser):
        parser.add_argument("--send-to", default="")

    def handle(self, send_to, **kw):
        self.stdout.write(f"EMAIL_BACKEND={settings.EMAIL_BACKEND}")
        if getattr(settings, "AWS_ROLE_ARN", ""):
            import boto3

            from config.ses_backend import botocore_session
            sess = boto3.session.Session(botocore_session=botocore_session(), region_name=settings.AWS_REGION)
            self.stdout.write("AWS caller: " + sess.client("sts").get_caller_identity()["Arn"])
        if send_to:
            from tickets.mailer import send_direct
            send_direct(send_to, "【テスト】ダスビダーニャ チケットのメール送信確認", "login_link",
                        {"link": settings.SITE_URL + "/", "minutes": 0})
            self.stdout.write(f"テストメールを送りました: {send_to}")
