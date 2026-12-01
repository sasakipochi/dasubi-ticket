import datetime
import secrets
from zoneinfo import ZoneInfo

from accounts.models import User
from tickets.models import Coupon, Performance, Seat

JST = ZoneInfo("Asia/Tokyo")


def make_perf(**kw):
    defaults = dict(
        slug="t-" + secrets.token_hex(3), title="テスト公演", venue="テストホール",
        doors_at=datetime.datetime(2099, 2, 7, 13, 0, tzinfo=JST),
        starts_at=datetime.datetime(2099, 2, 7, 14, 0, tzinfo=JST),
        invite_state=Performance.STATE_OPEN, contact_email="info@example.org",
    )
    defaults.update(kw)
    return Performance.objects.create(**defaults)


def make_seats(perf, rows="AB", per_row=10, aisle_after=5, block="general", floor=1):
    """1列 per_row 席。aisle_after 番の後ろに通路 (座標を大きく空ける)。"""
    out = []
    for ri, row in enumerate(rows):
        for n in range(1, per_row + 1):
            x = 100 + n * 6.5 + (20 if n > aisle_after else 0)
            out.append(Seat.objects.create(performance=perf, seat_key=f"{floor}F-{row}-{n}", floor=floor, section="",
                                           row=row, number=n, x=x, y=100 + ri * 12, block=block))
    return out


def make_coupon(perf, max_tickets=100, max_per_order=10, **kw):
    return Coupon.objects.create(performance=perf, name="テスト", max_tickets=max_tickets, max_per_order=max_per_order,
                                 blocks=kw.pop("blocks", "general,invite"), **kw)


def make_user(email=None, name="山田 太郎"):
    return User.objects.create_user(email or f"u{secrets.token_hex(4)}@example.org", name=name)


def key():
    return secrets.token_hex(16)
