"""Amazon SES のイベント (SNS → anymail の Webhook) を送信待ちキューの記録に反映する。

SNS の署名検証と購読確認は anymail が行う。Webhook の URL には ANYMAIL_WEBHOOK_SECRET の
Basic 認証を付けて SNS に登録する (README 参照)。
"""
import logging

from anymail.signals import tracking
from django.dispatch import receiver

from .models import EmailOutbox

log = logging.getLogger(__name__)


@receiver(tracking)
def on_tracking(sender, event, esp_name, **kwargs):
    if not event.message_id:
        return
    qs = EmailOutbox.objects.filter(provider_message_id=str(event.message_id))
    if event.event_type in ("bounced", "complained", "rejected"):
        qs.update(status=EmailOutbox.STATUS_BOUNCED, last_error=f"{event.event_type}: {event.description or ''}"[:1000])
        log.warning("メール不着 %s", event.event_type)
