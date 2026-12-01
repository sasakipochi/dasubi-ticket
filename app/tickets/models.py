import secrets

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

# 受付用番号に使う文字 (0/O, 1/I/L など読み違えやすい文字を除く)
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def new_qr_token():
    return secrets.token_urlsafe(24)  # 192 ビット


def new_manual_code():
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def new_coupon_code():
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def normalize_code(s):
    s = (s or "").upper().replace(" ", "").replace("　", "").replace("-", "").replace("ー", "")
    return "-".join(s[i:i + 4] for i in range(0, len(s), 4))


class Performance(models.Model):
    STATE_CLOSED = "closed"
    STATE_OPEN = "open"
    STATE_PAUSED = "paused"
    STATES = [(STATE_CLOSED, "受付前・終了"), (STATE_OPEN, "受付中"), (STATE_PAUSED, "一時停止")]

    slug = models.SlugField("識別名", unique=True)
    title = models.CharField("公演名", max_length=200)
    subtitle = models.CharField("副題", max_length=200, blank=True)
    venue = models.CharField("会場", max_length=200)
    venue_address = models.CharField("会場の住所", max_length=200, blank=True)
    doors_at = models.DateTimeField("開場")
    starts_at = models.DateTimeField("開演")
    program = models.TextField("曲目", blank=True)
    performers = models.TextField("出演", blank=True)
    price = models.PositiveIntegerField("一般販売の価格 (税込・円)", default=2000)
    invite_state = models.CharField("招待の受付", max_length=10, choices=STATES, default=STATE_CLOSED)
    general_state = models.CharField("一般販売", max_length=10, choices=STATES, default=STATE_CLOSED)
    general_blocks = models.CharField("一般販売に使う座席ブロック", max_length=100, default="general",
                                      help_text="カンマ区切り")
    general_max_per_order = models.PositiveSmallIntegerField("一般販売の1回あたりの上限枚数", default=6)
    free_cancel_until = models.DateTimeField("無料券を本人が取消できる期限", null=True, blank=True)
    contact_email = models.EmailField("問合せ先", blank=True)
    notice = models.TextField("お知らせ (公演ページに表示)", blank=True)

    class Meta:
        verbose_name = "公演"
        verbose_name_plural = "公演"

    def __str__(self):
        return self.title

    @property
    def is_over(self):
        return timezone.now() > self.starts_at + timezone.timedelta(hours=4)

    def general_block_list(self):
        return [b.strip() for b in self.general_blocks.split(",") if b.strip()]

    def can_self_cancel_free(self):
        limit = self.free_cancel_until or self.doors_at
        return timezone.now() < limit


class Seat(models.Model):
    """座席。座標は公式座席表 PDF のポイント単位 (左上原点)。"""

    performance = models.ForeignKey(Performance, on_delete=models.PROTECT, related_name="seats")
    seat_key = models.CharField("座席キー", max_length=40)
    floor = models.PositiveSmallIntegerField("階")
    section = models.CharField("区分", max_length=10, blank=True, help_text="空=中央, LB/RB=バルコニー")
    row = models.CharField("列", max_length=4)
    number = models.PositiveSmallIntegerField("番")
    x = models.FloatField()
    y = models.FloatField()
    sellable = models.BooleanField("販売対象", default=True)
    block = models.CharField("ブロック", max_length=30, default="general",
                             help_text="general=一般販売, invite=招待, reserved=関係者 など")
    note = models.CharField("備考", max_length=100, blank=True)

    class Meta:
        verbose_name = "座席"
        verbose_name_plural = "座席"
        constraints = [models.UniqueConstraint(fields=["performance", "seat_key"], name="uniq_seat_key")]
        ordering = ["floor", "section", "row", "number"]

    def __str__(self):
        return self.label

    @property
    def zone(self):
        """座席表の表示区分 (広い 2階・3階は 左袖 L・中央 C・右袖 R に分ける)。

        2階のバルコニーは側壁沿いに離れているので 2BL・2BR として別に表示する。
        3階のバルコニーは客席の左右の端につながっているので袖に含める。
        """
        if self.floor == 1:
            return "1"
        if self.floor == 2:
            if self.section == "LB":
                return "2BL"
            if self.section == "RB":
                return "2BR"
            upper = self.row <= "H"  # A〜H 列 (上段) と I〜O 列 (下段) で袖の席番号が違う
            if (upper and self.number <= 16) or (not upper and self.number <= 9):
                return "2L"
            if (upper and self.number >= 39) or (not upper and self.number >= 47):
                return "2R"
            return "2C"
        if self.section == "LB":
            return "3L"
        if self.section == "RB":
            return "3R"
        upper = self.row <= "G"  # A〜G 列 と H〜K 列
        if (upper and self.number <= 27) or (not upper and self.number <= 28):
            return "3L"
        if (upper and self.number >= 43) or (not upper and self.number >= 42):
            return "3R"
        return "3C"

    @property
    def label(self):
        sec = {"LB": "バルコニー左 ", "RB": "バルコニー右 "}.get(self.section, "")
        return f"{self.floor}階 {sec}{self.row}列 {self.number}番"


class Coupon(models.Model):
    """招待クーポン (100% 割引)。同じ文字列を何人でも使え、上限は発券枚数で数える。"""

    performance = models.ForeignKey(Performance, on_delete=models.PROTECT, related_name="coupons")
    code = models.CharField("クーポン", max_length=20, unique=True, default=new_coupon_code)
    name = models.CharField("配布先・用途", max_length=100)
    max_tickets = models.PositiveIntegerField("上限枚数 (合計)")
    used_tickets = models.PositiveIntegerField("使用枚数", default=0)
    max_per_order = models.PositiveSmallIntegerField("1回あたりの上限枚数", default=10)
    blocks = models.CharField("使える座席ブロック", max_length=100, default="invite,general", help_text="カンマ区切り")
    valid_from = models.DateTimeField("有効期間の開始", null=True, blank=True)
    valid_until = models.DateTimeField("有効期間の終了", null=True, blank=True)
    active = models.BooleanField("有効", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "招待クーポン"
        verbose_name_plural = "招待クーポン"
        constraints = [models.CheckConstraint(condition=Q(used_tickets__lte=models.F("max_tickets")),
                                              name="coupon_not_over")]

    def __str__(self):
        return f"{self.name} ({self.code})"

    @property
    def remaining(self):
        return max(self.max_tickets - self.used_tickets, 0)

    def block_list(self):
        return [b.strip() for b in self.blocks.split(",") if b.strip()]

    def usable_now(self):
        now = timezone.now()
        return (self.active and (self.valid_from is None or self.valid_from <= now)
                and (self.valid_until is None or now <= self.valid_until))


class Order(models.Model):
    KIND_INVITE = "invite"
    KIND_PAID = "paid"
    KINDS = [(KIND_INVITE, "招待"), (KIND_PAID, "一般販売")]
    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_CANCELLED = "cancelled"
    STATUS_EXPIRED = "expired"
    STATUS_REVIEW = "review"  # 支払いと注文の状態が食い違った (管理者が確認する)
    STATUSES = [(STATUS_PENDING, "支払い待ち"), (STATUS_CONFIRMED, "確定"),
                (STATUS_CANCELLED, "取消"), (STATUS_EXPIRED, "期限切れ"), (STATUS_REVIEW, "要確認")]

    number = models.CharField("注文番号", max_length=20, unique=True)
    performance = models.ForeignKey(Performance, on_delete=models.PROTECT, related_name="orders")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="orders")
    kind = models.CharField("種別", max_length=10, choices=KINDS)
    status = models.CharField("状態", max_length=10, choices=STATUSES, default=STATUS_PENDING)
    coupon = models.ForeignKey(Coupon, null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    quantity = models.PositiveSmallIntegerField("枚数")
    amount = models.PositiveIntegerField("合計 (円)", default=0)
    buyer_name = models.CharField("お名前", max_length=100)
    buyer_email = models.EmailField("メールアドレス")
    # 送信の再試行・二重送信で注文が重ならないようにするためのキー (画面ごとに発行)
    request_key = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # 一般販売: Stripe Checkout
    stripe_session_id = models.CharField(max_length=100, blank=True)
    stripe_payment_intent = models.CharField(max_length=100, blank=True)
    checkout_url = models.URLField(max_length=1000, blank=True)
    # 決済画面の期限 (仮押さえの期限)。Stripe に渡す値と同じにして、作成をやり直しても同じ要求になるようにする
    checkout_expires_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField("要確認の内容", blank=True)

    class Meta:
        verbose_name = "注文"
        verbose_name_plural = "注文"
        ordering = ["-created_at"]

    def __str__(self):
        return self.number

    @staticmethod
    def new_number():
        return "D" + "".join(secrets.choice("0123456789") for _ in range(8))


class Ticket(models.Model):
    """一席につき1枚。QR と受付用番号は譲渡先の変更・取りやめで作り直す。"""

    STATUS_VALID = "valid"
    STATUS_USED = "used"
    STATUS_CANCELLED = "cancelled"
    STATUS_HELD = "held"  # 一般販売の支払い待ち (第2段階)
    STATUSES = [(STATUS_VALID, "有効"), (STATUS_USED, "入場済み"), (STATUS_CANCELLED, "取消"), (STATUS_HELD, "仮押さえ")]
    ACTIVE = [STATUS_VALID, STATUS_USED, STATUS_HELD]

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="tickets")
    seat = models.ForeignKey(Seat, on_delete=models.PROTECT, related_name="tickets")
    status = models.CharField("状態", max_length=10, choices=STATUSES, default=STATUS_VALID)
    qr_token = models.CharField(max_length=64, unique=True, default=new_qr_token)
    manual_code = models.CharField("受付用番号", max_length=9, unique=True, default=new_manual_code)
    code_version = models.PositiveSmallIntegerField("コードの版", default=1)
    recipient_email = models.EmailField("譲渡先メールアドレス", blank=True)
    recipient_name = models.CharField("譲渡先の宛名", max_length=100, blank=True)
    transferred_at = models.DateTimeField("譲渡日時", null=True, blank=True)
    checked_in_at = models.DateTimeField("入場日時", null=True, blank=True)
    checked_in_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="+")
    checked_in_device = models.CharField("受付端末", max_length=50, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "チケット"
        verbose_name_plural = "チケット"
        constraints = [
            # 同じ席に有効なチケットが2枚存在できない (二重販売の防止)
            models.UniqueConstraint(fields=["seat"], condition=Q(status__in=["valid", "used", "held"]),
                                    name="one_active_ticket_per_seat"),
        ]
        ordering = ["seat__floor", "seat__section", "seat__row", "seat__number"]

    def __str__(self):
        return f"{self.seat.label} ({self.manual_code})"

    @property
    def is_transferred(self):
        return bool(self.recipient_email)

    @property
    def holder_label(self):
        if self.recipient_email:
            return f"{self.recipient_name or ''}{'様' if self.recipient_name else ''}".strip() or self.recipient_email
        return self.order.buyer_name


class RetiredCode(models.Model):
    """作り直す前の QR・受付用番号。受付で「無効 (再発行済み)」と表示するために残す。"""

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="retired_codes")
    qr_token = models.CharField(max_length=64, unique=True)
    manual_code = models.CharField(max_length=9, db_index=True)
    code_version = models.PositiveSmallIntegerField()
    retired_at = models.DateTimeField(auto_now_add=True)


class TicketEvent(models.Model):
    KINDS = [
        ("issued", "発券"), ("transferred", "譲渡"), ("transfer_changed", "譲渡先の変更"),
        ("transfer_revoked", "譲渡の取りやめ"), ("resent", "再送"), ("cancelled", "取消"),
        ("checkin", "入場"), ("checkin_undone", "入場の取消"), ("admin_note", "管理者の操作"),
    ]
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=20, choices=KINDS)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                              related_name="+")
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "チケットの履歴"
        verbose_name_plural = "チケットの履歴"


class CheckInLog(models.Model):
    RESULT_OK = "ok"
    RESULT_ALREADY = "already"
    RESULT_INVALID = "invalid"
    RESULT_RETIRED = "retired"
    RESULT_CANCELLED = "cancelled"
    RESULTS = [(RESULT_OK, "入場済みに更新"), (RESULT_ALREADY, "すでに入場済み"), (RESULT_INVALID, "該当なし"),
               (RESULT_RETIRED, "無効 (再発行済み)"), (RESULT_CANCELLED, "無効 (取消)")]
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.PROTECT, related_name="checkin_logs")
    result = models.CharField(max_length=10, choices=RESULTS)
    method = models.CharField(max_length=10, default="qr")  # qr / manual
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    device = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class EmailOutbox(models.Model):
    """送信待ちキュー。発券・譲渡と同じトランザクションで登録し、コミット後に送る。"""

    STATUS_QUEUED = "queued"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_BOUNCED = "bounced"
    STATUSES = [(STATUS_QUEUED, "送信待ち"), (STATUS_SENDING, "送信中"), (STATUS_SENT, "送信受付済み"),
                (STATUS_FAILED, "送信失敗"), (STATUS_BOUNCED, "不着")]

    dedupe_key = models.CharField(max_length=200, unique=True)
    kind = models.CharField(max_length=30)
    to = models.EmailField()
    subject = models.CharField(max_length=300)
    body_text = models.TextField()
    body_html = models.TextField(blank=True)
    # 添付は送信時に作る: {"qr": [ticket_id, ...], "pdf": [ticket_id, ...]}
    attachments = models.JSONField(default=dict, blank=True)
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="emails")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    status = models.CharField(max_length=10, choices=STATUSES, default=STATUS_QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_error = models.TextField(blank=True)
    provider_message_id = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "送信メール"
        verbose_name_plural = "送信メール"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "next_attempt_at"])]


class StripeEvent(models.Model):
    """受け取った Stripe のイベント (重複の確認と記録)。"""

    event_id = models.CharField(max_length=100, unique=True)
    type = models.CharField(max_length=100)
    livemode = models.BooleanField(default=False)
    order_number = models.CharField(max_length=20, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    result = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "Stripe のイベント"
        verbose_name_plural = "Stripe のイベント"
        ordering = ["-received_at"]
