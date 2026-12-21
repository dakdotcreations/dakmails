from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mailer.processing import QUEUE_ERRORS, drain, recover


class Command(BaseCommand):
    help = 'Recover interrupted work and drain a bounded Azure Queue batch.'

    def add_arguments(self, parser):
        parser.add_argument('--recover-only', action='store_true')

    def handle(self, *args, **options):
        limit = settings.EMAIL_WORKER_BATCH_SIZE
        recover(limit)
        if not options['recover_only']:
            try:
                drain(limit)
            except QUEUE_ERRORS:
                raise CommandError('Queue unavailable. Check Azure configuration.') from None
