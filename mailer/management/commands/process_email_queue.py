from django.conf import settings
from django.core.management.base import BaseCommand

from mailer.processing import drain, recover


class Command(BaseCommand):
    help = 'Recover interrupted work and drain one bounded PostgreSQL batch.'

    def add_arguments(self, parser):
        parser.add_argument('--recover-only', action='store_true')

    def handle(self, *args, **options):
        limit = settings.EMAIL_WORKER_BATCH_SIZE
        recover(limit)
        if not options['recover_only']:
            drain(limit)
