from django.apps import AppConfig


class TicketsConfig(AppConfig):
    name = "tickets"
    verbose_name = "チケット"

    def ready(self):
        from . import webhooks  # noqa: F401  (シグナルの登録)
