"""PostgreSQL owns the queue. Notifications only reduce wake-up latency."""
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from . import ses
from .models import Email

S = Email.Status
CLAIM_TIMEOUT = 120


def notify_worker():
    # PostgreSQL releases NOTIFY at commit. No credentials or message data.
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('NOTIFY dakdot_mail')


def recover(limit):
    now = timezone.now()
    Email.objects.filter(
        status=S.PROCESSING, updated_at__lt=now - timedelta(seconds=CLAIM_TIMEOUT),
    ).update(status=S.UNKNOWN, updated_at=now, last_error='Worker interrupted during send')
    # Rescue pending records left by the old external publisher.
    with transaction.atomic():
        pending = Email.objects.select_for_update(skip_locked=True).filter(
            status=S.PENDING,
        ).order_by('created_at')
        ids = list(pending.values_list('pk', flat=True)[:limit])
        if ids:
            Email.objects.filter(pk__in=ids).update(status=S.QUEUED, updated_at=now, last_error='')
            notify_worker()


def process(pk=None):
    """Claim one available row, then release its lock before network I/O."""
    with transaction.atomic():
        ready = Email.objects.select_for_update(skip_locked=True).filter(
            Q(due=None) | Q(due__lte=timezone.now()), status=S.QUEUED,
        )
        if pk is not None:
            ready = ready.filter(pk=pk)
        item = ready.order_by('created_at', 'pk').first()
        if not item:
            return False
        item.status = S.PROCESSING
        item.attempts += 1
        item.save(update_fields=['status', 'attempts', 'updated_at'])

    sending = False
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
    Email.objects.filter(pk=item.pk, status=S.PROCESSING, attempts=item.attempts).update(
        status=item.status, last_error=item.last_error, provider_id=item.provider_id,
        retries=item.retries, due=item.due, updated_at=timezone.now(), sent_at=item.sent_at,
    )
    return True


def drain(limit, stopping=None):
    count = 0
    while count < limit and not (stopping and stopping.is_set()):
        if not process():
            break
        count += 1
    return count
