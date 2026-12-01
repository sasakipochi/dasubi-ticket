import io

import qrcode
from django.core.management.base import BaseCommand, CommandError
from django_otp.plugins.otp_totp.models import TOTPDevice

from accounts.models import User


class Command(BaseCommand):
    help = "管理者の 2 段階認証 (TOTP) を登録し、認証アプリで読む QR を端末に表示する"

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, email, **kw):
        user = User.objects.filter(email=email.lower()).first()
        if user is None or not user.is_staff:
            raise CommandError("スタッフのアカウントがありません")
        TOTPDevice.objects.filter(user=user).delete()
        d = TOTPDevice.objects.create(user=user, name="認証アプリ", confirmed=True)
        q = qrcode.QRCode(border=1)
        q.add_data(d.config_url)
        buf = io.StringIO()
        q.print_ascii(out=buf, invert=True)
        self.stdout.write(buf.getvalue())
        self.stdout.write("認証アプリ (Google Authenticator など) で上の QR を読んでください。")
