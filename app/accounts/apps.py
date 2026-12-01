from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "accounts"
    verbose_name = "アカウント"

    def ready(self):
        from django.contrib.auth.signals import user_logged_in

        from .middleware import mark_login

        def on_login(sender, request, user, **kwargs):
            if request is not None and hasattr(request, "session"):
                mark_login(request, user)

        user_logged_in.connect(on_login, dispatch_uid="accounts_mark_login", weak=False)
