"""Durable publication and bounded, at-most-one active sender per record."""
from datetime import timedelta
from uuid import UUID

from azure.core.exceptions import AzureError
from azure.storage.queue import QueueClient
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import ses
from .models import Email

S = Email.Status
VISIBILITY = 120
QUEUE_ERRORS = (AzureError, ValueError, KeyError, TypeError)


def queue():
    return QueueClient.from_connection_string(
        settings.AZURE_STORAGE_CONNECTION_STRING, settings.AZURE_EMAIL_QUEUE,
        retry_total=0, connection_timeout=3, read_timeout=8,
    )


@transaction.atomic
def publish(pk):
    # Hold the row until commit so a fast consumer cannot discard a pending ID.
    item = Email.objects.select_for_update().get(pk=pk)
    if item.status == S.PENDING:
        try:
            queue().send_message(str(pk), time_to_live=-1)
        except QUEUE_ERRORS:
            item.last_error = 'Queue publication deferred'
        else:
            item.status = S.QUEUED
            item.last_error = ''
        item.save(update_fields=['status', 'last_error', 'updated_at'])
    return item


def recover(limit):
    now = timezone.now()
    Email.objects.filter(status=S.PROCESSING, updated_at__lt=now - timedelta(
        seconds=VISIBILITY)).update(status=S.UNKNOWN, updated_at=now,
                                    last_error='Worker interrupted during send')
    pending = Email.objects.filter(status=S.PENDING).order_by('updated_at')
    for pk in list(pending.values_list('pk', flat=True)[:limit]):
        publish(pk)


def process(pk):
    """Return visibility delay in seconds or zero to acknowledge."""
    now = timezone.now()
    with transaction.atomic():
        item = Email.objects.select_for_update().filter(pk=pk).first()
        if not item or item.status in (S.SENT, S.UNKNOWN, S.FAILED):
            return 0
        if item.status != S.QUEUED:
            return VISIBILITY
        if item.due and item.due > now:
            return max(1, int((item.due - now).total_seconds()) + 1)
        item.status = S.PROCESSING
        item.attempts += 1
        item.save(update_fields=['status', 'attempts', 'updated_at'])

    sending = False
    delay = 0
    item.last_error = ''
    item.due = None
    try:
        app = item.application
        if not (app.active and item.domain_id and
                app.domains.filter(pk=item.domain_id, enabled=True).exists() and
                ses.refresh(item.domain)):
            item.status, item.last_error = S.FAILED, 'Sender no longer authorized'
        else:
            sending = True
            item.provider_id = ses.send(item)
            item.sent_at = timezone.now()
            item.status = S.SENT
    except ses.ERRORS as exc:
        outcome, item.last_error = ses.failure(exc, sending)
        if outcome == 'retry' and item.retries < settings.EMAIL_MAX_RETRIES:
            delay = min(3600, 15 * 2 ** item.retries)
            item.retries += 1
            item.due = timezone.now() + timedelta(seconds=delay)
            item.status = S.QUEUED
        else:
            item.status = S.UNKNOWN if outcome == 'unknown' else S.FAILED
    # Never overwrite a review decision or a recovered stale claim.
    Email.objects.filter(pk=pk, status=S.PROCESSING, attempts=item.attempts).update(
        status=item.status, last_error=item.last_error, provider_id=item.provider_id,
        retries=item.retries, due=item.due, updated_at=timezone.now(), sent_at=item.sent_at,
    )
    return delay


def drain(limit):
    client = queue()
    for _ in range(limit):
        msg = client.receive_message(visibility_timeout=VISIBILITY)
        if msg is None:
            break
        try:
            pk = UUID(msg.content)
        except (ValueError, AttributeError, TypeError):
            client.delete_message(msg)
            continue
        delay = process(pk)
        if delay:
            client.update_message(msg, visibility_timeout=delay)
        else:
            client.delete_message(msg)
