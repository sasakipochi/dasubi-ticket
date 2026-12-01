from django.core.management.base import BaseCommand, CommandError

from tickets.models import Coupon, Performance, normalize_code


class Command(BaseCommand):
    help = "招待クーポンを作る (同じコードがあれば設定を更新)"

    def add_arguments(self, parser):
        parser.add_argument("--code", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--max", type=int, required=True, help="上限枚数 (合計)")
        parser.add_argument("--per-order", type=int, default=10)
        parser.add_argument("--blocks", default="invite,general")

    def handle(self, code, name, max, per_order, blocks, **kw):
        perf = Performance.objects.order_by("-starts_at").first()
        if perf is None:
            raise CommandError("公演がありません")
        c, created = Coupon.objects.update_or_create(
            code=normalize_code(code),
            defaults=dict(performance=perf, name=name, max_tickets=max, max_per_order=per_order, blocks=blocks, active=True))
        self.stdout.write(f"{'作成' if created else '更新'}: {c.code} 「{c.name}」 上限 {c.max_tickets} 枚 (使用 {c.used_tickets})、1回 {c.max_per_order} 枚まで")
