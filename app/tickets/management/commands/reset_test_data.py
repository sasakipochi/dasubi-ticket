from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import LoginToken, User
from tickets.models import CheckInLog, Coupon, EmailOutbox, Order, RetiredCode, Ticket, TicketEvent


class Command(BaseCommand):
    help = ("テスト期間のデータを消す: 申込・チケット・履歴・受付記録・送信メール・購入者アカウント・ログイン状態。"
            "公演・座席・クーポンの設定とスタッフのアカウントは残し、クーポンの使用枚数は 0 に戻す。")

    def add_arguments(self, parser):
        parser.add_argument("--yes-delete-all-orders", action="store_true", help="確認のため必須")
        parser.add_argument("--delete-test-coupons", action="store_true", help="名前に「テスト」を含むクーポンも消す")

    def handle(self, yes_delete_all_orders, delete_test_coupons, **kw):
        counts = {
            "申込": Order.objects.count(), "チケット": Ticket.objects.count(),
            "送信メール": EmailOutbox.objects.count(), "購入者": User.objects.filter(is_staff=False).count(),
        }
        self.stdout.write("対象: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
        if not yes_delete_all_orders:
            raise CommandError("消すには --yes-delete-all-orders を付けてください (元に戻せません)")
        with transaction.atomic():
            CheckInLog.objects.all().delete()
            TicketEvent.objects.all().delete()
            RetiredCode.objects.all().delete()
            EmailOutbox.objects.all().delete()
            Ticket.objects.all().delete()
            Order.objects.all().delete()
            LoginToken.objects.all().delete()
            Coupon.objects.update(used_tickets=0)
            if delete_test_coupons:
                n = Coupon.objects.filter(name__contains="テスト").delete()[0]
                self.stdout.write(f"テスト用クーポン {n} 件を削除")
            User.objects.filter(is_staff=False).delete()
            Session.objects.all().delete()
        self.stdout.write("削除しました。スタッフも含めて全員ログアウトしています。")
