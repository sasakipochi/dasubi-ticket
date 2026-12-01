from django.core.management.base import BaseCommand, CommandError

from tickets.models import Performance

STATES = {"open", "paused", "closed"}


class Command(BaseCommand):
    help = "受付の状態を変える: --invite open|paused|closed / --general open|paused|closed"

    def add_arguments(self, parser):
        parser.add_argument("--invite", choices=sorted(STATES))
        parser.add_argument("--general", choices=sorted(STATES))

    def handle(self, invite, general, **kw):
        perf = Performance.objects.order_by("-starts_at").first()
        if perf is None:
            raise CommandError("公演がありません")
        if invite:
            perf.invite_state = invite
        if general:
            perf.general_state = general
        perf.save(update_fields=["invite_state", "general_state"])
        self.stdout.write(f"招待: {perf.invite_state} / 一般販売: {perf.general_state}")
