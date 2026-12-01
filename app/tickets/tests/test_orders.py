"""招待の申込・二重販売の防止・クーポン・取消・おまかせ。競合は PostgreSQL 上で実際にスレッドを走らせる。"""
import threading

import pytest
from django.core import mail
from django.db import connection

from tickets import services
from tickets.models import Coupon, EmailOutbox, Order, Ticket

from .helpers import key, make_coupon, make_perf, make_seats, make_user


@pytest.mark.django_db(transaction=True)
def test_invite_order_issues_tickets_and_mail():
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    u = make_user()
    order = services.place_invite_order(u, perf, c.id, [seats[0].id, seats[1].id], key(), "山田 太郎")
    assert order.status == Order.STATUS_CONFIRMED and order.amount == 0 and order.quantity == 2
    assert Ticket.objects.filter(order=order, status=Ticket.STATUS_VALID).count() == 2
    c.refresh_from_db()
    assert c.used_tickets == 2
    ob = EmailOutbox.objects.get(kind="issued")
    assert ob.status == EmailOutbox.STATUS_SENT  # コミット後にその場で送信
    assert len(mail.outbox) == 1
    m = mail.outbox[0]
    assert m.to == [u.email]
    assert m.reply_to == ["info@dasubi.org"]
    # QR は本文埋め込み (inline) と添付の両方
    pngs = [a for a in m.attachments if getattr(a, "get_content_type", lambda: "")() == "image/png"
            or (isinstance(a, tuple) and a[2] == "image/png")]
    assert len(pngs) >= 2
    for t in order.tickets.all():
        assert t.manual_code in m.body


@pytest.mark.django_db(transaction=True)
def test_same_request_key_is_idempotent():
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    u = make_user()
    k = key()
    o1 = services.place_invite_order(u, perf, c.id, [seats[0].id], k, "A")
    o2 = services.place_invite_order(u, perf, c.id, [seats[0].id], k, "A")
    assert o1.id == o2.id
    assert Ticket.objects.count() == 1
    c.refresh_from_db()
    assert c.used_tickets == 1
    assert EmailOutbox.objects.count() == 1


def _race(n, fn):
    barrier = threading.Barrier(n)
    results = [None] * n

    def run(i):
        try:
            barrier.wait()
            results[i] = fn(i)
        except Exception as e:  # noqa: BLE001
            results[i] = e
        finally:
            connection.close()

    ths = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    return results


@pytest.mark.django_db(transaction=True)
def test_same_seat_concurrent_only_one_wins():
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    users = [make_user() for _ in range(6)]
    target = [seats[3].id, seats[4].id]
    res = _race(6, lambda i: services.place_invite_order(users[i], perf, c.id, target, key(), "X"))
    wins = [r for r in res if isinstance(r, Order)]
    losses = [r for r in res if isinstance(r, services.SeatTaken)]
    assert len(wins) == 1 and len(losses) == 5, res
    assert Ticket.objects.filter(status=Ticket.STATUS_VALID).count() == 2
    c.refresh_from_db()
    assert c.used_tickets == 2


@pytest.mark.django_db(transaction=True)
def test_coupon_last_slots_concurrent():
    """残り3枚に、2枚ずつの申込が同時に5件 → 1件だけ通り、超過しない。"""
    perf = make_perf()
    seats = make_seats(perf, rows="ABCDE")
    c = make_coupon(perf, max_tickets=3)
    users = [make_user() for _ in range(5)]
    res = _race(5, lambda i: services.place_invite_order(users[i], perf, c.id,
                                                         [seats[i * 10].id, seats[i * 10 + 1].id], key(), "X"))
    wins = [r for r in res if isinstance(r, Order)]
    assert len(wins) == 1, res
    c.refresh_from_db()
    assert c.used_tickets == 2 and c.remaining == 1
    errs = [str(r) for r in res if isinstance(r, services.OrderError)]
    assert any("残っている枚数は 1 枚" in e for e in errs)


@pytest.mark.django_db(transaction=True)
def test_shared_coupon_many_people_counts_tickets():
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf, max_tickets=5, max_per_order=3)
    services.place_invite_order(make_user(), perf, c.id, [s.id for s in seats[:3]], key(), "A")
    services.place_invite_order(make_user(), perf, c.id, [s.id for s in seats[3:5]], key(), "B")
    with pytest.raises(services.OrderError):
        services.place_invite_order(make_user(), perf, c.id, [seats[6].id], key(), "C")  # 上限5枚に達した
    with pytest.raises(services.OrderError):
        services.place_invite_order(make_user(), perf, make_coupon(perf, max_per_order=2).id,
                                    [s.id for s in seats[10:13]], key(), "D")  # 1回の上限


@pytest.mark.django_db(transaction=True)
def test_coupon_blocks_and_state():
    perf = make_perf()
    seats = make_seats(perf, block="reserved")
    c = make_coupon(perf, blocks="invite")
    with pytest.raises(services.SeatTaken):
        services.place_invite_order(make_user(), perf, c.id, [seats[0].id], key(), "A")
    perf.invite_state = "paused"
    perf.save()
    with pytest.raises(services.OrderError):
        services.check_coupon(Coupon.objects.get(id=c.id))
    c2 = make_coupon(perf, active=False)
    with pytest.raises(services.OrderError):
        services.check_coupon(c2)


@pytest.mark.django_db(transaction=True)
def test_cancel_free_ticket_frees_seat_and_keeps_coupon_count():
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    u = make_user()
    o = services.place_invite_order(u, perf, c.id, [seats[0].id], key(), "A")
    t = o.tickets.get()
    services.cancel_free_ticket(u, t.id)
    t.refresh_from_db()
    assert t.status == Ticket.STATUS_CANCELLED
    # 席は再び申し込める
    o2 = services.place_invite_order(make_user(), perf, c.id, [seats[0].id], key(), "B")
    assert o2.tickets.count() == 1
    c.refresh_from_db()
    assert c.used_tickets == 2  # クーポン枠は自動では戻さない
    with pytest.raises(services.OrderError):
        services.cancel_free_ticket(make_user(), o2.tickets.get().id)  # 他人のチケット


def test_auto_pick_does_not_cross_aisle(db):
    perf = make_perf()
    seats = make_seats(perf, rows="A", per_row=10, aisle_after=5)
    picked = services.auto_pick(perf, ["general"], 5)
    nums = sorted(s.number for s in seats if s.id in picked)
    assert nums in ([1, 2, 3, 4, 5], [6, 7, 8, 9, 10])
    assert services.auto_pick(perf, ["general"], 6) == []  # 通路をまたがないと6席並びはない


def test_second_floor_zones_split_real_seat_chart(db):
    """公式座席表から作った CSV で、2階が 左袖・中央・右袖 に左右対称に分かれること。"""
    import collections
    from pathlib import Path

    from tickets.seatimport import import_seats
    perf = make_perf()
    data = (Path(__file__).resolve().parents[3] / "data" / "seats-geigeki-concert.csv").read_text(encoding="utf-8")
    assert import_seats(perf, data, apply=True)["ok"]
    zones = collections.Counter(s.zone for s in perf.seats.all())
    assert zones["2L"] == zones["2R"] > 0 and zones["2C"] > 0
    assert zones["2L"] + zones["2C"] + zones["2R"] == 274 + 287
    assert zones["2BL"] == zones["2BR"] == 61
    assert zones["1"] == 536 + 82 + 29 + 29
    assert zones["3L"] + zones["3C"] + zones["3R"] == 414 + 136 + 45 + 45
    assert zones["3L"] == zones["3R"] > 0 and zones["3C"] > 0
    # 中央の席は x の範囲がまとまっている (袖が混ざっていない)
    xs = [s.x for s in perf.seats.all() if s.zone == "2C"]
    assert max(xs) - min(xs) < 300
