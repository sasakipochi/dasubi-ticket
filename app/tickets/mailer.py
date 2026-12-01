"""メール送信。

発券・譲渡などのメールは送信待ちキュー (EmailOutbox) に、業務データと同じトランザクションで登録する。
コミット後にその場で送信を試み、失敗したものは定期ジョブ (send_outbox) が再試行する。
ログイン用の認証リンクはトークンを DB に平文で残さないため、キューを使わず直接送る。
"""
import logging
from email.mime.image import MIMEImage

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from . import render
from .models import EmailOutbox, Ticket

log = logging.getLogger(__name__)

RETRY_DELAYS = [60, 300, 900, 3600, 3 * 3600, 6 * 3600]  # 秒


class RecipientNotAllowed(Exception):
    pass


def _check_allowed(to):
    allowed = settings.EMAIL_ALLOWED_RECIPIENTS
    if allowed and to.lower() not in allowed:
        raise RecipientNotAllowed(f"この環境では {to} には送りません (EMAIL_ALLOWED_RECIPIENTS)")


def _message(to, subject, text, html=None):
    _check_allowed(to)
    msg = EmailMultiAlternatives(subject=subject, body=text, from_email=settings.DEFAULT_FROM_EMAIL, to=[to],
                                 reply_to=[settings.REPLY_TO_EMAIL])
    if html:
        msg.attach_alternative(html, "text/html")
        msg.mixed_subtype = "related"
    return msg


def send_direct(to, subject, template, context):
    """キューを通さずに送る (ログイン用リンク)。失敗したら例外。"""
    ctx = {**context, "site_url": settings.SITE_URL, "contact_email": settings.CONTACT_EMAIL}
    text = render_to_string(f"email/{template}.txt", ctx)
    msg = _message(to, subject, text)
    msg.send(fail_silently=False)


def enqueue(dedupe_key, kind, to, subject, template, context, attachments=None, ticket=None, user=None):
    """送信待ちに登録する。同じ dedupe_key があれば登録しない (連打・再試行で重複メールを作らない)。"""
    ctx = {**context, "site_url": settings.SITE_URL, "contact_email": settings.CONTACT_EMAIL}
    text = render_to_string(f"email/{template}.txt", ctx)
    html = render_to_string(f"email/{template}.html", ctx)
    obj, created = EmailOutbox.objects.get_or_create(
        dedupe_key=dedupe_key,
        defaults=dict(kind=kind, to=to, subject=subject, body_text=text, body_html=html,
                      attachments=attachments or {}, ticket=ticket, user=user),
    )
    if created:
        transaction.on_commit(lambda: send_ids([obj.id]))
    return obj, created


def _build(ob):
    msg = _message(ob.to, ob.subject, ob.body_text, ob.body_html or None)
    qr_ids = ob.attachments.get("qr", [])
    pdf_ids = ob.attachments.get("pdf", [])
    tickets = {t.id: t for t in Ticket.objects.filter(id__in=set(qr_ids) | set(pdf_ids))
               .select_related("seat", "order__performance")}
    for tid in qr_ids:
        t = tickets.get(tid)
        if not t:
            continue
        png = render.qr_png(t)
        # 本文に埋め込む画像 (cid) と、保存・印刷用の添付の両方を付ける
        img = MIMEImage(png, "png")
        img.add_header("Content-ID", f"<qr{t.id}>")
        img.add_header("Content-Disposition", "inline", filename=f"qr-{t.id}.png")
        msg.attach(img)
        fname = f"ticket-{t.seat.floor}F-{t.seat.section + '-' if t.seat.section else ''}{t.seat.row}{t.seat.number}.png"
        msg.attach(fname, png, "image/png")
    if pdf_ids:
        ts = [tickets[i] for i in pdf_ids if i in tickets]
        msg.attach("tickets.pdf", render.tickets_pdf(ts), "application/pdf")
    return msg


def send_ids(ids):
    """指定した送信待ちを送る。コミット直後の初回送信 (タイムアウト短め)。"""
    try:
        _send(EmailOutbox.objects.filter(id__in=ids), timeout=settings.EMAIL_TIMEOUT)
    except Exception:  # 初回送信の失敗はジョブが再試行する
        log.exception("初回送信に失敗")


def send_pending(limit=100):
    qs = EmailOutbox.objects.filter(status=EmailOutbox.STATUS_QUEUED, next_attempt_at__lte=timezone.now())
    return _send(qs.order_by("next_attempt_at")[:limit], timeout=30)


def _send(qs, timeout):
    sent = 0
    ids = list(qs.values_list("id", flat=True))
    for oid in ids:
        # 1通ずつ行ロックを取って「送信中」にする。並行するジョブ・Web と重ならない
        with transaction.atomic():
            ob = (EmailOutbox.objects.select_for_update(skip_locked=True)
                  .filter(id=oid, status=EmailOutbox.STATUS_QUEUED).first())
            if ob is None:
                continue
            ob.status = EmailOutbox.STATUS_SENDING
            ob.attempts += 1
            ob.next_attempt_at = timezone.now()  # 「送信中」で止まったものを見つけるための時刻
            ob.save(update_fields=["status", "attempts", "next_attempt_at"])
        try:
            msg = _build(ob)
            msg.connection = get_connection(timeout=timeout)
            msg.send(fail_silently=False)
            mid = ""
            status = getattr(msg, "anymail_status", None)
            if status is not None and status.message_id:
                mid = str(status.message_id)
            EmailOutbox.objects.filter(id=ob.id).update(status=EmailOutbox.STATUS_SENT, sent_at=timezone.now(),
                                                        provider_message_id=mid, last_error="")
            sent += 1
        except RecipientNotAllowed as e:
            EmailOutbox.objects.filter(id=ob.id).update(status=EmailOutbox.STATUS_FAILED, last_error=str(e)[:1000])
        except Exception as e:  # noqa: BLE001
            delay = RETRY_DELAYS[min(ob.attempts - 1, len(RETRY_DELAYS) - 1)]
            final = ob.attempts >= len(RETRY_DELAYS) + 1
            EmailOutbox.objects.filter(id=ob.id).update(
                status=EmailOutbox.STATUS_FAILED if final else EmailOutbox.STATUS_QUEUED,
                next_attempt_at=timezone.now() + timezone.timedelta(seconds=delay),
                last_error=f"{type(e).__name__}: {e}"[:1000],
            )
            log.warning("メール送信に失敗 id=%s attempts=%s", ob.id, ob.attempts)
    return sent


def recover_stuck(minutes=15):
    """「送信中」のまま止まったもの (プロセスが落ちた等) を送信待ちに戻す。

    送信結果が不明なので同じメールが2通届くことはありうるが、内容 (QR・受付用番号) は同じ。
    """
    cutoff = timezone.now() - timezone.timedelta(minutes=minutes)
    return EmailOutbox.objects.filter(status=EmailOutbox.STATUS_SENDING, next_attempt_at__lt=cutoff).update(
        status=EmailOutbox.STATUS_QUEUED, next_attempt_at=timezone.now())


def requeue(ob):
    """管理者による手動再送。"""
    EmailOutbox.objects.filter(id=ob.id).update(status=EmailOutbox.STATUS_QUEUED, next_attempt_at=timezone.now())
    transaction.on_commit(lambda: send_ids([ob.id]))
