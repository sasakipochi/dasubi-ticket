class NoStoreMiddleware:
    """ログインが必要な画面・チケット・受付はブラウザや中継にキャッシュさせない。"""

    PREFIXES = ("/my/", "/order/", "/staff/", "/login/", "/account/", "/admin/", "/check/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        resp = self.get_response(request)
        if request.path.startswith(self.PREFIXES) or getattr(request, "user", None) and request.user.is_authenticated:
            resp["Cache-Control"] = "no-store"
            # same-origin: 外部のサイトには URL を渡さない。no-referrer にするとブラウザが POST の Origin を null にし、
            # HTTPS での CSRF 検証 (Origin/Referer の確認) がすべて失敗する
            resp["Referrer-Policy"] = "same-origin"
        return resp
