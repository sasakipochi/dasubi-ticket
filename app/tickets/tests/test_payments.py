"""一般販売 (Stripe Checkout)。Stripe の API は FakeStripe で置き換え、競合・重複・順不同・通信障害を確かめる。"""
import json
import re
import threading
from unittest import mock

import pytest
import stripe
from django.core import mail
from django.db import connection
from django.test import Client
from django.utils import timezone

from tickets import payments, services
from tickets.models import EmailOutbox, Order, StripeEvent, Ticket

from .helpers import key, make_coupon, make_perf, make_seats, make_user

WHSEC = "whsec_test_dummy"


class FakeSessions:
    def __init__(self):
        self.store = {}
        self.by_key = {}
        self.fail_create = 0
        self.lost_response = False
        self.n = 0

    def create(self, params=None, options=None):
        k = options["idempotency_key"]
        assert "payment_method_types" not in params and params["allowed_payment_method_types"] == ["card"]
        if k in self.by_key:
            prev_params, sess = self.by_key[k]
            assert prev_params == params, "冪等キーが同じなら同じパラメータで送ること"
            return sess
        if self.fail_create:
            self.fail_create -= 1
            raise stripe.APIConnectionError("network down")
        if params["expires_at"] < timezone.now().timestamp() + 30 * 60:  # 本物の Stripe と同じ制約
            raise stripe.InvalidRequestError("expires_at must be at least 30 minutes from creation", "expires_at")
        self.n += 1
        sid = f"cs_test_{self.n}"
        amount = params["line_items"][0]["price_data"]["unit_amount"] * params["line_items"][0]["quantity"]
        sess = {"id": sid, "url": f"https://checkout.stripe.test/{sid}", "status": "open", "payment_status": "unpaid",
                "amount_total": amount, "currency": "jpy", "livemode": False, "metadata": dict(params["metadata"]),
                "client_reference_id": params["client_reference_id"], "payment_intent": None}
        self.store[sid] = sess
        self.by_key[k] = (params, sess)
        if self.lost_response:
            self.lost_response = False
            raise stripe.APIConnectionError("response lost")  # Stripe 側では作られている
        return sess

    def retrieve(self, sid, params=None, options=None):
        return dict(self.store[sid])

    def expire(self, sid, params=None, options=None):
        s = self.store[sid]
        if s["status"] == "open":
            s["status"] = "expired"
        return dict(s)

    # テスト用: 支払い・期限切れを起こす
    def pay(self, sid):
        s = self.store[sid]
        s.update(status="complete", payment_status="paid", payment_intent=f"pi_{sid}")
        return dict(s)


class FakeClient:
    def __init__(self, sessions):
        self.v1 = mock.Mock()
        self.v1.checkout.sessions = sessions


@pytest.fixture
def fake(settings):
    settings.STRIPE_SECRET_KEY = "sk_test_dummy"
    settings.STRIPE_WEBHOOK_SECRET = WHSEC
    settings.STRIPE_LIVEMODE = False
    sessions = FakeSessions()
    with mock.patch.object(payments, "client", lambda: FakeClient(sessions)):
        yield sessions


def _perf(**kw):
    perf = make_perf(general_state="open", price=2000, **kw)
    seats = make_seats(perf)
    return perf, seats


def _event(etype, sess, eid=None):
    return {"id": eid or f"evt_{sess['id']}_{etype}", "type": etype, "livemode": False, "data": {"object": sess}}


def _post_webhook(client, event):
    payload = json.dumps(event)
    sig = stripe.WebhookSignature.generate_signature_header(payload, WHSEC)
    return client.post("/stripe/webhook/", payload, content_type="application/json", HTTP_STRIPE_SIGNATURE=sig)


@pytest.mark.django_db(transaction=True)
def test_paid_flow_hold_pay_fulfill_once(fake):
    perf, seats = _perf()
    u = make_user()
    order = payments.hold_seats(u, perf, [seats[0].id, seats[1].id], key(), "購入 太郎")
    assert order.status == Order.STATUS_PENDING and order.amount == 4000
    assert set(order.tickets.values_list("status", flat=True)) == {Ticket.STATUS_HELD}
    url = payments.create_session(order)
    assert url.startswith("https://checkout.stripe.test/")
    # 決済中の席はほかの人が取れない
    with pytest.raises(services.SeatTaken):
        services.place_invite_order(make_user(), perf, make_coupon(perf).id, [seats[0].id], key(), "X")
    sess = fake.pay(order.stripe_session_id)
    mail.outbox.clear()
    c = Client()
    assert _post_webhook(c, _event("checkout.session.completed", sess)).status_code == 200
    # Webhook の重複・戻り画面からの確認・照合が重なっても発券は1回
    assert _post_webhook(c, _event("checkout.session.completed", sess)).status_code == 200
    assert payments.fulfill(order.number, sess) == "already"
    assert payments.reconcile()["issued"] == 0
    order.refresh_from_db()
    assert order.status == Order.STATUS_CONFIRMED and order.stripe_payment_intent.startswith("pi_")
    assert set(order.tickets.values_list("status", flat=True)) == {Ticket.STATUS_VALID}
    assert EmailOutbox.objects.filter(kind="issued").count() == 1
    assert len(mail.outbox) == 1 and mail.outbox[0].to == [u.email]
    assert StripeEvent.objects.count() == 1  # 同じイベント ID は1件


@pytest.mark.django_db(transaction=True)
def test_webhook_rejects_bad_signature(fake):
    perf, seats = _perf()
    r = Client().post("/stripe/webhook/", "{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="t=1,v1=bad")
    assert r.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_amount_or_livemode_mismatch_goes_to_review(fake):
    perf, seats = _perf()
    order = payments.hold_seats(make_user(), perf, [seats[0].id], key(), "A")
    payments.create_session(order)
    sess = fake.pay(order.stripe_session_id)
    sess["amount_total"] = 100
    assert payments.fulfill(order.number, sess) == "review"
    order.refresh_from_db()
    assert order.status == Order.STATUS_REVIEW and "金額" in order.review_note
    assert not order.tickets.filter(status=Ticket.STATUS_VALID).exists()
    # 本番/テストが違うイベントは処理しない
    order2 = payments.hold_seats(make_user(), perf, [seats[1].id], key(), "B")
    payments.create_session(order2)
    s2 = fake.pay(order2.stripe_session_id)
    ev = _event("checkout.session.completed", s2)
    ev["livemode"] = True
    assert payments.handle_event(ev).startswith("ignored")
    order2.refresh_from_db()
    assert order2.status == Order.STATUS_PENDING


@pytest.mark.django_db(transaction=True)
def test_return_without_paying_keeps_hold_until_stripe_expires(fake):
    perf, seats = _perf()
    u = make_user()
    order = payments.hold_seats(u, perf, [seats[0].id], key(), "A")
    payments.create_session(order)
    c = Client()
    c.force_login(u)
    # 決済画面から戻っただけでは解放しない
    assert c.get(f"/order/{order.number}/").status_code == 200
    assert payments.reconcile()["released"] == 0
    order.refresh_from_db()
    assert order.status == Order.STATUS_PENDING
    # Stripe で期限切れになったら解放 (Webhook または照合)
    fake.store[order.stripe_session_id]["status"] = "expired"
    assert payments.reconcile()["released"] == 1
    order.refresh_from_db()
    assert order.status == Order.STATUS_EXPIRED
    assert order.tickets.get().status == Ticket.STATUS_CANCELLED
    # 席はまた選べる
    payments.hold_seats(make_user(), perf, [seats[0].id], key(), "B")


@pytest.mark.django_db(transaction=True)
def test_expired_webhook_before_completed_out_of_order(fake):
    """支払い済みのセッションに対する expired は無視し、completed で発券する (順不同)。"""
    perf, seats = _perf()
    order = payments.hold_seats(make_user(), perf, [seats[0].id], key(), "A")
    payments.create_session(order)
    sess = fake.pay(order.stripe_session_id)
    stale = dict(sess, status="expired", payment_status="unpaid")
    # 古い情報の expired が先に届いても、Stripe で確かめた最新状態でなければ解放しない設計: release は渡された sess を見る
    assert payments.release(order.number, sess) == "paid"
    assert payments.handle_event(_event("checkout.session.completed", sess)) == "issued"
    assert payments.handle_event(_event("checkout.session.expired", stale)) == "skip"
    order.refresh_from_db()
    assert order.status == Order.STATUS_CONFIRMED


@pytest.mark.django_db(transaction=True)
def test_buyer_cancel_expires_session_and_releases(fake):
    perf, seats = _perf()
    u = make_user()
    order = payments.hold_seats(u, perf, [seats[0].id], key(), "A")
    payments.create_session(order)
    c = Client()
    c.force_login(u)
    r = c.post(f"/order/{order.number}/cancel/")
    assert r.status_code == 302
    order.refresh_from_db()
    assert order.status == Order.STATUS_EXPIRED
    assert fake.store[order.stripe_session_id]["status"] == "expired"


@pytest.mark.django_db(transaction=True)
def test_stripe_down_then_recovered_with_same_idempotency_key(fake):
    perf, seats = _perf()
    u = make_user()
    order = payments.hold_seats(u, perf, [seats[0].id], key(), "A")
    # 応答が失われた: Stripe 側には作られているが、こちらは ID を知らない
    fake.lost_response = True
    with pytest.raises(stripe.APIConnectionError):
        payments.create_session(order)
    order.refresh_from_db()
    assert order.stripe_session_id == "" and order.status == Order.STATUS_PENDING
    # 照合で同じ冪等キー・同じパラメータで回復 → 同じセッション
    Order.objects.filter(id=order.id).update(created_at=timezone.now() - timezone.timedelta(minutes=5))
    assert payments.reconcile()["recovered"] == 1
    order.refresh_from_db()
    assert order.stripe_session_id == "cs_test_1" and fake.n == 1
    # 支払い済みで画面に戻らなかった (Webhook も来ない) → 照合で発券
    fake.pay(order.stripe_session_id)
    assert payments.reconcile()["issued"] == 1
    order.refresh_from_db()
    assert order.status == Order.STATUS_CONFIRMED


@pytest.mark.django_db(transaction=True)
def test_stripe_unreachable_does_not_release(fake):
    perf, seats = _perf()
    order = payments.hold_seats(make_user(), perf, [seats[0].id], key(), "A")
    payments.create_session(order)

    def boom(*a, **k):
        raise stripe.APIConnectionError("down")
    fake.retrieve = boom
    r = payments.reconcile()
    assert r["error"] == 1 and r["released"] == 0
    order.refresh_from_db()
    assert order.status == Order.STATUS_PENDING


@pytest.mark.django_db(transaction=True)
def test_never_created_session_is_released_after_deadline(fake):
    perf, seats = _perf()
    order = payments.hold_seats(make_user(), perf, [seats[0].id], key(), "A")
    past = timezone.now() - timezone.timedelta(minutes=10)
    Order.objects.filter(id=order.id).update(created_at=past - timezone.timedelta(minutes=30), checkout_expires_at=past)
    assert payments.reconcile()["released"] == 1


@pytest.mark.django_db(transaction=True)
def test_paid_and_invite_race_for_same_seat(fake):
    perf, seats = _perf()
    coupon = make_coupon(perf)
    users = [make_user() for _ in range(6)]
    barrier = threading.Barrier(6)
    res = [None] * 6

    def run(i):
        try:
            barrier.wait()
            if i % 2:
                res[i] = payments.hold_seats(users[i], perf, [seats[2].id], key(), "P")
            else:
                res[i] = services.place_invite_order(users[i], perf, coupon.id, [seats[2].id], key(), "I")
        except Exception as e:  # noqa: BLE001
            res[i] = e
        finally:
            connection.close()

    ths = [threading.Thread(target=run, args=(i,)) for i in range(6)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert sum(isinstance(r, Order) for r in res) == 1, res
    assert Ticket.objects.filter(seat=seats[2], status__in=Ticket.ACTIVE).count() == 1


@pytest.mark.django_db(transaction=True)
def test_paid_web_flow(fake):
    perf, seats = _perf()
    u = make_user(email="buyer@example.org")
    c = Client()
    c.force_login(u)
    assert c.get("/buy/")["Location"] == "/seats/"
    page = c.get("/seats/").content.decode()
    assert "一般販売" in page
    c.post("/seats/select/", {"seat": [seats[0].id, seats[1].id]})
    page = c.get("/order/confirm/").content.decode()
    assert "4000円" in page and "返金はできません" in page
    k = re.search(r'name="request_key" value="([0-9a-f]+)"', page).group(1)
    r = c.post("/order/confirm/", {"name": "購入 花子", "request_key": k})
    assert r.status_code == 302 and r["Location"].startswith("https://checkout.stripe.test/")
    order = Order.objects.get(user=u)
    # 決済画面で支払って戻る (Webhook より先) → 画面側で確かめて発券
    fake.pay(order.stripe_session_id)
    page = c.get(f"/order/{order.number}/?paid=1").content.decode()
    assert "ご購入が完了しました" in page
    # 一般販売の券は本人が取消できない
    t = order.tickets.first()
    c.post(f"/my/tickets/{t.id}/cancel/")
    t.refresh_from_db()
    assert t.status == Ticket.STATUS_VALID


@pytest.mark.django_db(transaction=True)
def test_buy_closed_when_general_sale_not_open(fake):
    perf = make_perf(general_state="closed")
    assert Client().get("/buy/")["Location"] == "/"


@pytest.mark.django_db(transaction=True)
def test_retry_later_extends_hold_but_reconcile_does_not(fake):
    perf, seats = _perf()
    u = make_user()
    order = payments.hold_seats(u, perf, [seats[0].id], key(), "A")
    soon = timezone.now() + timezone.timedelta(minutes=5)
    Order.objects.filter(id=order.id).update(checkout_expires_at=soon, created_at=timezone.now() - timezone.timedelta(minutes=26))
    order.refresh_from_db()
    # 照合では延ばさない (Stripe は 30 分未満の期限を受け付けないので作られず、保留)
    assert payments.reconcile()["pending"] == 1
    order.refresh_from_db()
    assert order.checkout_expires_at == soon and order.stripe_session_id == ""
    # 購入者が「支払いへ進む」を押すと、今から 30 分以上に延ばして作る
    c = Client()
    c.force_login(u)
    r = c.post(f"/order/{order.number}/pay/")
    assert r["Location"].startswith("https://checkout.stripe.test/")
    order.refresh_from_db()
    assert order.checkout_expires_at > timezone.now() + timezone.timedelta(minutes=30)
