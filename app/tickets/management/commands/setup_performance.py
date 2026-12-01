import datetime
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand

from tickets.models import Coupon, Performance

JST = ZoneInfo("Asia/Tokyo")


class Command(BaseCommand):
    help = "第33回定期演奏会を登録する (すでにあれば何もしない)。--demo でテスト用クーポンも作る"

    def add_arguments(self, parser):
        parser.add_argument("--demo", action="store_true", help="テスト用のクーポンを作り、招待の受付を開く")

    def handle(self, demo, **kw):
        perf, created = Performance.objects.get_or_create(
            slug="dasubi-33",
            defaults=dict(
                title="オーケストラ・ダスビダーニャ 第33回定期演奏会",
                venue="東京芸術劇場 コンサートホール",
                venue_address="東京都豊島区西池袋1-8-1",
                doors_at=datetime.datetime(2027, 2, 7, 13, 0, tzinfo=JST),
                starts_at=datetime.datetime(2027, 2, 7, 14, 0, tzinfo=JST),
                program="ショスタコーヴィチ\nロシアとキルギスの民謡による序曲\nミケランジェロの詩による組曲\n交響曲第5番",
                performers="指揮　長田雅人\nバス　松中哲平\n管弦楽　オーケストラ・ダスビダーニャ",
                price=2000,
                contact_email="info@dasubi.org",
            ),
        )
        self.stdout.write(("登録しました: " if created else "登録済み: ") + str(perf))
        if demo:
            perf.invite_state = Performance.STATE_OPEN
            perf.save(update_fields=["invite_state"])
            c, _ = Coupon.objects.get_or_create(
                performance=perf, name="テスト用 (団員配布)",
                defaults=dict(code="TEST-DSBN-0033", max_tickets=200, max_per_order=10, blocks="invite,general"))
            self.stdout.write(f"テスト用クーポン: {c.code} (残り {c.remaining} 枚)")
