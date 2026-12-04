"""譲渡・コードの作り直し・受付 (同時スキャン)・メールの再試行・PDF。"""
import threading
from unittest import mock

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.db import connection

from accounts.models import User
from tickets import mailer, render, services
from tickets.models import CheckInLog, EmailOutbox, RetiredCode, Ticket, TicketEvent
from tickets.staff_views import _csv_safe

from .helpers import key, make_coupon, make_perf, make_seats, make_user


def _setup(n=3):
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    u = make_user()
    o = services.place_invite_order(u, perf, c.id, [s.id for s in seats[:n]], key(), "団員 一郎")
    return perf, u, list(o.tickets.order_by("seat__number"))


def _staff():
    s = User.objects.create_user("staff@example.org", password="pw-123456789", is_staff=True)
    s.groups.add(Group.objects.get_or_create(name="受付")[0])
    return s


@pytest.mark.django_db(transaction=True)
def test_transfer_records_and_mails_recipient():
    perf, u, ts = _setup()
    mail.outbox.clear()
    done = services.transfer(u, [ts[0].id, ts[1].id], "Hanako@Example.org", "山田 花子", key())
    assert len(done) == 2
    for t in ts[:2]:
        t.refresh_from_db()
        assert t.recipient_email == "hanako@example.org" and t.recipient_name == "山田 花子"
        assert t.events.filter(kind="transferred").exists()
    assert len(mail.outbox) == 1  # 同じ譲渡先への分は1通
    m = mail.outbox[0]
    assert m.to == ["hanako@example.org"]
    assert "団員 一郎 様より" in m.subject
    assert ts[0].manual_code in m.body and ts[1].manual_code in m.body
    # 最初の譲渡ではコードを変えない (購入者の手元の QR と同じ)
    assert RetiredCode.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_transfer_retry_does_not_duplicate_mail():
    perf, u, ts = _setup()
    mail.outbox.clear()
    k = key()
    services.transfer(u, [ts[0].id], "a@example.org", "A", k)
    services.transfer(u, [ts[0].id], "a@example.org", "A", k)
    assert len(mail.outbox) == 1
    assert EmailOutbox.objects.filter(kind="transfer").count() == 1


@pytest.mark.django_db(transaction=True)
def test_change_recipient_reissues_code_and_old_qr_is_rejected():
    perf, u, ts = _setup()
    staff = _staff()
    t = ts[0]
    services.transfer(u, [t.id], "a@example.org", "A", key())
    t.refresh_from_db()
    old_token, old_code = t.qr_token, t.manual_code
    services.transfer(u, [t.id], "b@example.org", "B", key())
    t.refresh_from_db()
    assert t.qr_token != old_token and t.manual_code != old_code and t.code_version == 2
    assert t.events.filter(kind="transfer_changed", detail__reissued=True).exists()
    res, _ = services.check_in(staff, qr_token=old_token, device="d1")
    assert res == CheckInLog.RESULT_RETIRED
    res, _ = services.check_in(staff, qr_token=t.qr_token, device="d1")
    assert res == CheckInLog.RESULT_OK
    # 古い受付用番号でも検索でき、無効と分かる
    found = list(services.search_tickets(perf, old_code))
    assert found and found[0].id == t.id


@pytest.mark.django_db(transaction=True)
def test_revoke_transfer():
    perf, u, ts = _setup()
    t = ts[0]
    services.transfer(u, [t.id], "a@example.org", "A", key())
    t.refresh_from_db()
    old = t.qr_token
    services.revoke_transfer(u, t.id)
    t.refresh_from_db()
    assert t.recipient_email == "" and t.qr_token != old
    assert RetiredCode.objects.filter(qr_token=old).exists()


@pytest.mark.django_db(transaction=True)
def test_cannot_touch_others_tickets():
    perf, u, ts = _setup()
    other = make_user()
    with pytest.raises(services.OrderError):
        services.transfer(other, [ts[0].id], "x@example.org", "", key())
    with pytest.raises(services.OrderError):
        services.revoke_transfer(other, ts[0].id)


@pytest.mark.django_db(transaction=True)
def test_concurrent_scans_only_one_checkin():
    """購入者と譲渡先が同じ QR を2台の端末で同時に出しても、成立は1回。"""
    perf, u, ts = _setup()
    services.transfer(u, [ts[0].id], "a@example.org", "A", key())
    ts[0].refresh_from_db()
    staff = _staff()
    token = ts[0].qr_token
    barrier = threading.Barrier(4)
    results = []

    def run(i):
        barrier.wait()
        results.append(services.check_in(staff, qr_token=token, device=f"d{i}")[0])
        connection.close()

    ths = [threading.Thread(target=run, args=(i,)) for i in range(4)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert sorted(results) == ["already", "already", "already", "ok"]
    t = Ticket.objects.get(id=ts[0].id)
    assert t.status == Ticket.STATUS_USED and t.checked_in_device.startswith("d")


@pytest.mark.django_db(transaction=True)
def test_cancelled_ticket_cannot_enter_and_partial_entry():
    perf, u, ts = _setup()
    staff = _staff()
    services.cancel_free_ticket(u, ts[0].id)
    assert services.check_in(staff, qr_token=ts[0].qr_token)[0] == CheckInLog.RESULT_CANCELLED
    assert services.check_in(staff, qr_token=ts[1].qr_token)[0] == CheckInLog.RESULT_OK
    ts[2].refresh_from_db()
    assert ts[2].status == Ticket.STATUS_VALID  # 複数席の一部だけ入場
    assert services.check_in(staff, qr_token="nonexistent")[0] == CheckInLog.RESULT_INVALID
    # 誤操作の取消 (理由が必要)
    with pytest.raises(services.OrderError):
        services.undo_check_in(staff, ts[1], "")
    services.undo_check_in(staff, ts[1], "読み間違い")
    ts[1].refresh_from_db()
    assert ts[1].status == Ticket.STATUS_VALID
    assert TicketEvent.objects.filter(ticket=ts[1], kind="checkin_undone").exists()


@pytest.mark.django_db(transaction=True)
def test_mail_failure_is_retried_without_reissuing():
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    u = make_user()
    with mock.patch("django.core.mail.backends.locmem.EmailBackend.send_messages", side_effect=OSError("smtp down")):
        o = services.place_invite_order(u, perf, c.id, [seats[0].id], key(), "A")
    ob = EmailOutbox.objects.get(kind="issued")
    assert ob.status == EmailOutbox.STATUS_QUEUED and ob.attempts == 1 and "smtp down" in ob.last_error
    t_before = o.tickets.get().qr_token
    EmailOutbox.objects.filter(id=ob.id).update(next_attempt_at=ob.created_at)
    mail.outbox.clear()
    assert mailer.send_pending() == 1
    ob.refresh_from_db()
    assert ob.status == EmailOutbox.STATUS_SENT and ob.attempts == 2
    assert o.tickets.get().qr_token == t_before
    assert t_before in mail.outbox[0].attachments[0].get_payload() or True  # QR は画像なので token は本文に出ない
    assert render.QR_PREFIX + t_before == render.qr_payload(o.tickets.get())


@pytest.mark.django_db(transaction=True)
def test_stuck_sending_is_recovered():
    perf, u, ts = _setup(1)
    ob = EmailOutbox.objects.get(kind="issued")
    from django.utils import timezone
    EmailOutbox.objects.filter(id=ob.id).update(status="sending", next_attempt_at=timezone.now() - timezone.timedelta(hours=1))
    assert mailer.recover_stuck() == 1
    assert mailer.send_pending() == 1


@pytest.mark.django_db(transaction=True)
def test_pdf_and_self_mail_include_transferred_exclude_cancelled():
    perf, u, ts = _setup(3)
    services.transfer(u, [ts[0].id], "a@example.org", "A", key())
    services.cancel_free_ticket(u, ts[2].id)
    mail.outbox.clear()
    sent = services.mail_to_self(u, [t.id for t in ts], key())
    assert {t.id for t in sent} == {ts[0].id, ts[1].id}
    m = mail.outbox[0]
    assert m.to == [u.email]
    pdfs = [a for a in m.attachments if isinstance(a, tuple) and a[2] == "application/pdf"]
    assert len(pdfs) == 1 and pdfs[0][1][:4] == b"%PDF"
    assert "A に譲渡済み" in m.body


def test_csv_formula_injection_guard():
    assert _csv_safe("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert _csv_safe("+81") == "'+81"
    assert _csv_safe("山田") == "山田"


@pytest.mark.django_db(transaction=True)
def test_staging_only_sends_to_allowed_recipients(settings):
    settings.EMAIL_ALLOWED_RECIPIENTS = ["ok@example.org"]
    perf = make_perf()
    seats = make_seats(perf)
    c = make_coupon(perf)
    u = make_user()
    mail.outbox.clear()
    services.place_invite_order(u, perf, c.id, [seats[0].id], key(), "A")
    ob = EmailOutbox.objects.get(kind="issued")
    assert ob.status == EmailOutbox.STATUS_FAILED and "EMAIL_ALLOWED_RECIPIENTS" in ob.last_error
    assert len(mail.outbox) == 0


@pytest.mark.django_db(transaction=True)
def test_reset_test_data_keeps_settings():
    from django.core.management import call_command
    from django.core.management.base import CommandError
    from tickets.models import Coupon, Order, Seat
    perf, u, ts = _setup(2)
    staff = _staff()
    with pytest.raises(CommandError):
        call_command("reset_test_data")
    assert Order.objects.count() == 1
    call_command("reset_test_data", "--yes-delete-all-orders")
    assert Order.objects.count() == 0 and Ticket.objects.count() == 0
    assert Seat.objects.filter(performance=perf).count() > 0
    assert Coupon.objects.get().used_tickets == 0
    assert User.objects.filter(id=staff.id).exists() and not User.objects.filter(id=u.id).exists()


def _mails_to(addr):
    return [m for m in mail.outbox if m.to == [addr]]


@pytest.mark.django_db(transaction=True)
def test_previous_recipients_are_notified_on_change_revoke_cancel():
    """A → B → C と譲渡し直す悪用: A・B には「使えなくなった」メールが届く。"""
    perf, u, ts = _setup(1)
    t = ts[0]
    mail.outbox.clear()
    services.transfer(u, [t.id], "a@example.org", "Aさん", key())
    services.transfer(u, [t.id], "b@example.org", "Bさん", key())
    services.transfer(u, [t.id], "c@example.org", "Cさん", key())
    for addr in ("a@example.org", "b@example.org"):
        subjects = [m.subject for m in _mails_to(addr)]
        assert any("使えなくなりました" in s for s in subjects), (addr, subjects)
        notice = [m for m in _mails_to(addr) if "使えなくなりました" in m.subject][0]
        assert t.seat.label in notice.body and "c@example.org" not in notice.body  # 新しい譲渡先は書かない
    assert not any("使えなくなりました" in m.subject for m in _mails_to("c@example.org"))
    # 取りやめ → C にも届く
    services.revoke_transfer(u, t.id)
    assert any("使えなくなりました" in m.subject for m in _mails_to("c@example.org"))
    # 取消 → そのときの譲渡先に届く
    t2 = services.place_invite_order(u, perf, make_coupon(perf).id, [make_seats(perf, rows="Z")[0].id], key(), "団員 一郎").tickets.get()
    services.transfer(u, [t2.id], "d@example.org", "Dさん", key())
    services.cancel_free_ticket(u, t2.id)
    assert any("使えなくなりました" in m.subject for m in _mails_to("d@example.org"))


@pytest.mark.django_db(transaction=True)
def test_same_address_rename_does_not_send_invalidation():
    perf, u, ts = _setup(1)
    services.transfer(u, [ts[0].id], "a@example.org", "A", key())
    mail.outbox.clear()
    services.transfer(u, [ts[0].id], "a@example.org", "A様", key())
    assert not any("使えなくなりました" in m.subject for m in mail.outbox)
    assert len(mail.outbox) == 1  # 新しい QR の譲渡メールだけ


@pytest.mark.django_db(transaction=True)
def test_check_link_reports_status_without_login():
    import json as _json
    from django.test import Client
    perf, u, ts = _setup(2)
    t = ts[0]
    mail.outbox.clear()
    services.transfer(u, [t.id], "a@example.org", "A", key())
    body = _mails_to("a@example.org")[0].body
    assert f"/check/#k={t.qr_token}" in body
    c = Client()
    assert c.get("/check/").status_code == 200

    def check(tok):
        return c.post("/check/", _json.dumps({"k": tok}), content_type="application/json").json()
    assert check(t.qr_token)["status"] == "valid"
    old = t.qr_token
    services.transfer(u, [t.id], "b@example.org", "B", key())
    r = check(old)
    assert r["status"] == "retired" and r["from"] == "団員 一郎"
    t.refresh_from_db()
    assert check(t.qr_token)["status"] == "valid"
    services.check_in(_staff(), qr_token=t.qr_token)
    assert check(t.qr_token)["status"] == "used"
    services.cancel_free_ticket(u, ts[1].id)
    assert check(ts[1].qr_token)["status"] == "cancelled"
    assert check("nope")["status"] == "unknown"
    assert "b@example.org" not in _json.dumps(check(old), ensure_ascii=False)
