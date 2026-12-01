from django.core.management.base import BaseCommand, CommandError

from tickets.models import Performance
from tickets.seatimport import import_seats


class Command(BaseCommand):
    help = "座席 CSV を取り込む (--apply を付けないと差分の表示だけ)"

    def add_arguments(self, parser):
        parser.add_argument("csv")
        parser.add_argument("--performance", default=None, help="公演の識別名 (省略時は最新)")
        parser.add_argument("--apply", action="store_true")

    def handle(self, csv, performance, apply, **kw):
        perf = (Performance.objects.get(slug=performance) if performance
                else Performance.objects.order_by("-starts_at").first())
        if perf is None:
            raise CommandError("公演がありません。先に setup_performance を実行してください。")
        with open(csv, encoding="utf-8-sig") as f:
            rep = import_seats(perf, f.read(), apply=apply)
        self.stdout.write(f"公演: {perf}")
        self.stdout.write(f"席数 {rep['total']} (販売対象外 {rep['unsellable']})")
        for (fl, sec), n in rep["by_floor"]:
            self.stdout.write(f"  {fl}階 {sec}: {n}")
        for b, n in rep["by_block"]:
            self.stdout.write(f"  ブロック {b}: {n} (販売対象)")
        self.stdout.write(f"追加 {len(rep['added'])} / 変更 {len(rep['changed'])} / 削除 {len(rep['removed'])}")
        for k, diff in rep["changed"][:30]:
            self.stdout.write(f"  変更 {k}: {', '.join(diff)}")
        for e in rep["errors"]:
            self.stderr.write("エラー: " + e)
        if not rep["ok"]:
            raise CommandError("取り込めません")
        self.stdout.write("反映しました" if apply else "(差分の表示のみ。反映するには --apply)")
