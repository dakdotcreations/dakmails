import signal
from contextlib import closing
from threading import Event
from time import monotonic

import psycopg
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, InterfaceError, connection

from mailer.processing import drain, recover


class Command(BaseCommand):
    help = 'Continuously claim queued emails on a direct PostgreSQL connection.'

    def handle(self, *args, **options):
        if connection.vendor != 'postgresql':
            raise CommandError('The continuous worker requires PostgreSQL.')
        stopping = Event()
        signals = (signal.SIGTERM, signal.SIGINT)
        old = {sig: signal.signal(sig, lambda *_: stopping.set()) for sig in signals}
        try:
            while not stopping.is_set():
                try:
                    self.listen(stopping)
                except (OperationalError, InterfaceError, psycopg.OperationalError,
                        psycopg.InterfaceError):
                    self.stderr.write('Database unavailable. Reconnecting in 5 seconds.')
                    connection.close()
                    stopping.wait(5)
        finally:
            connection.close()
            for sig, handler in old.items():
                signal.signal(sig, handler)

    def listen(self, stopping):
        limit = settings.EMAIL_WORKER_BATCH_SIZE
        # LISTEN before scanning, including on reconnect, to avoid a missed wake-up.
        with connection.cursor() as cursor:
            cursor.execute('LISTEN dakdot_mail')
        self.stdout.write('Email worker listening on PostgreSQL.')
        next_recovery = 0
        while not stopping.is_set():
            if monotonic() >= next_recovery:
                recover(limit)
                next_recovery = monotonic() + 30
            if drain(limit, stopping) < limit and not stopping.is_set():
                # Consume coalesced wake-ups. Timeout covers retries and missed signals.
                with closing(connection.connection.notifies(timeout=3, stop_after=1)) as wakeups:
                    next(wakeups, None)
