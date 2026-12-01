import time

from django.core.management.base import BaseCommand

from tickets import mailer


class Command(BaseCommand):
    help = "定期処理: 一般販売の支払いの照合 (Stripe) と、送信待ちのメールの送信 (失敗は時間をおいて再試行)。--loop で常駐"

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true")
        parser.add_argument("--interval", type=int, default=30)

    def handle(self, loop, interval, **kw):
        from tickets import payments
        while True:
            if payments.enabled():
                r = payments.reconcile()
                if any(v for k, v in r.items() if k != "pending"):
                    self.stdout.write(f"支払いの照合: {r}")
            back = mailer.recover_stuck()
            n = mailer.send_pending()
            if n or back:
                self.stdout.write(f"送信 {n} 通 / 送信中から戻した {back} 通")
            if not loop:
                break
            time.sleep(interval)
