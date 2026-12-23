from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import timedelta
from unittest.mock import patch

from botocore.exceptions import ClientError, ReadTimeoutError
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from . import processing, ses
from .models import ApiKey, Application, Domain, Email


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_MAX_RETRIES=1)
class MailTests(TestCase):
    def setUp(self):
        self.app = Application.objects.create(name='Scholar')
        self.domain = Domain.objects.create(name='school.org', verified=True)
        self.app.domains.add(self.domain)
        self.token = ApiKey.issue(self.app)
        self.auth = {'HTTP_AUTHORIZATION': 'Bearer ' + self.token}
        self.payload = {'from': 'School <info@school.org>', 'to': ['a@example.com'],
                        'subject': 'Hello', 'text': 'Hi', 'html': '<script>alert(1)</script>'}
        service = patch('mailer.ses.client')
        self.ses = service.start().return_value
        self.addCleanup(service.stop)
        self.ses.get_email_identity.return_value = {'VerifiedForSendingStatus': True}
        self.ses.send_email.return_value = {'MessageId': 'ses-1'}

    def submit(self, **changes):
        return self.client.post('/api/v1/emails', self.payload | changes,
                                content_type='application/json', **self.auth)

    def create(self):
        result = self.submit()
        self.assertEqual(result.status_code, 202, result.content)
        return Email.objects.get()

    def login(self):
        user = get_user_model().objects.create(email='staff@example.com', is_staff=True)
        self.client.force_login(user, backend='django.contrib.auth.backends.ModelBackend')

    def test_authentication(self):
        self.assertEqual(self.client.get('/api/v1/emails').status_code, 405)
        self.assertEqual(self.client.post('/api/v1/emails').status_code, 401)
        self.app.active = False
        self.app.save()
        self.assertEqual(self.submit().status_code, 401)
        self.app.active = True
        self.app.save()
        self.app.keys.update(revoked_at=timezone.now())
        self.assertEqual(self.submit().status_code, 401)

    def test_idempotency_and_isolation(self):
        self.auth['HTTP_IDEMPOTENCY_KEY'] = 'unique'
        item = self.create()
        self.assertEqual(self.submit().json()['id'], str(item.pk))
        self.assertEqual(Email.objects.count(), 1)
        self.assertEqual(self.submit(subject='Changed').status_code, 409)
        path = f'/api/v1/emails/{item.pk}'
        self.assertEqual(self.client.get(path, **self.auth).json()['status'], 'queued')
        other = Application.objects.create(name='Other')
        self.assertEqual(self.client.get(path, HTTP_AUTHORIZATION='Bearer ' + ApiKey.issue(other)).status_code, 404)
        self.assertIsNotNone(self.app.keys.get().last_used)

    def test_validation(self):
        for change in [{'cc': ['bad']}, {'to': []}, {'subject': 'A\nCc: attack'},
                       {'from': 'X\r\n <a@school.org>'}, {'html': '', 'text': ''},
                       {'bcc': ['a@example.org'] * 50}, {'reply_to': 'x'}, {'to': ['bad']}]:
            with self.subTest(change=change):
                self.assertEqual(self.submit(**change).status_code, 422)
        self.assertFalse(Email.objects.exists())

    def test_large_body(self):
        self.assertEqual(self.submit(text='a' * 1048576).status_code, 413)

    def test_admin_controls(self):
        self.assertTemplateUsed(self.client.get('/accounts/signup/'), 'account/signup_closed.html')
        self.login()
        self.client.post('/domains/', {'action': 'add', 'name': 'HELLO.ORG'})
        domain = Domain.objects.get(name='hello.org')
        self.ses.create_email_identity.assert_called_once_with(EmailIdentity='hello.org')
        self.client.post('/domains/', {'action': 'toggle', 'id': domain.pk})
        domain.refresh_from_db()
        self.assertFalse(domain.enabled)
        self.client.post('/domains/', {'action': 'remove', 'id': domain.pk})
        self.ses.delete_email_identity.assert_called_once_with(EmailIdentity='hello.org')
        self.assertFalse(Domain.objects.filter(pk=domain.pk).exists())

    def test_domains(self):
        Domain.objects.create(name='other.org', verified=True)
        self.assertEqual(self.submit(**{'from': 'a@other.org'}).status_code, 403)
        for verified, enabled in [(False, True), (True, False)]:
            Domain.objects.filter(pk=self.domain.pk).update(verified=verified, enabled=enabled)
            self.assertEqual(self.submit().status_code, 403)

    def test_multipart_and_duplicate(self):
        item = self.create()
        call_command('process_email_queue')
        call_command('process_email_queue')
        self.ses.send_email.assert_called_once()
        body = self.ses.send_email.call_args.kwargs['Content']['Simple']['Body']
        self.assertEqual(set(body), {'Text', 'Html'})
        item.refresh_from_db()
        self.assertEqual((item.status, item.provider_id, item.attempts), ('sent', 'ses-1', 1))

    def test_authorization_rechecked(self):
        item = self.create()
        self.ses.get_email_identity.return_value = {'VerifiedForSendingStatus': False}
        processing.process(item.pk)
        self.ses.send_email.assert_not_called()
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.verified)

    def test_retry(self):
        item = self.create()
        self.ses.send_email.side_effect = ClientError({'Error': {'Code': 'TooManyRequestsException'}}, 'SendEmail')
        self.assertTrue(processing.process(item.pk))
        item.refresh_from_db()
        self.assertGreater(item.due, timezone.now())
        self.assertEqual(item.retries, 1)
        self.assertFalse(processing.process(item.pk))
        Email.objects.update(due=None)
        self.assertTrue(processing.process(item.pk))
        self.assertEqual(Email.objects.get().status, 'failed')
        self.login()
        self.client.post(f'/emails/{item.pk}/')
        self.assertEqual(Email.objects.get().status, 'queued')

    def test_login(self):
        get_user_model().objects.create_superuser('admin@example.org', 'test-login-only')
        response = self.client.post('/accounts/login/', {
            'login': 'admin@example.org', 'password': 'test-login-only',
        })
        self.assertRedirects(response, '/')

    def test_bounded_batch(self):
        self.submit(**{'from': 'a@school.org', 'to': 'user@example.org', 'html': ''})
        self.submit(subject='Next')
        self.assertEqual(processing.drain(1), 1)
        self.assertEqual(Email.objects.get(status='queued').subject, 'Next')
        body = self.ses.send_email.call_args.kwargs['Content']['Simple']['Body']
        self.assertEqual(set(body), {'Text'})

    def test_permanent(self):
        item = self.create()
        self.ses.send_email.side_effect = ClientError({'Error': {'Code': 'MessageRejected'}}, 'SendEmail')
        self.assertTrue(processing.process(item.pk))
        self.assertEqual(Email.objects.get().status, 'failed')

    def test_timeout(self):
        item = self.create()
        self.ses.send_email.side_effect = ReadTimeoutError(endpoint_url='https://example.org')
        processing.process(item.pk)
        processing.process(item.pk)
        self.assertEqual(Email.objects.get().status, 'unknown')
        self.ses.send_email.assert_called_once()

    def test_recovery(self):
        item = self.create()
        Email.objects.update(status='pending')
        call_command('process_email_queue', recover_only=True)
        self.assertEqual(Email.objects.get().status, 'queued')
        Email.objects.update(status='processing')
        self.assertFalse(processing.process(item.pk))
        Email.objects.update(updated_at=timezone.now() - timedelta(minutes=5))
        processing.recover(1)
        self.assertEqual(Email.objects.get().status, 'unknown')
        self.ses.send_email.assert_not_called()

    def test_dashboard(self):
        item = self.create()
        self.assertEqual(self.client.get('/').status_code, 302)
        self.assertEqual(self.client.get('/accounts/login/').status_code, 200)
        self.login()
        for path in ['/', '/domains/', '/applications/', '/applications/new/',
                     f'/applications/{self.app.pk}/', '/emails/?status=queued', '/accounts/profile/']:
            self.assertEqual(self.client.get(path).status_code, 200)
        detail = self.client.get(f'/emails/{item.pk}/')
        self.assertContains(detail, 'sandbox=""')
        self.assertNotContains(detail, self.payload['html'])
        self.assertContains(detail, '&lt;script&gt;')
        path = f'/applications/{self.app.pk}/'
        result = self.client.post(path, {'action': 'issue'})
        token = result.context['token']
        self.assertContains(result, token)
        self.assertNotContains(self.client.get(path), token)

    def test_identity(self):
        self.ses.get_email_identity.return_value = {
            'DkimAttributes': {'Tokens': ['abc'], 'SigningHostedZone': 'dkim.example.com'}}
        ses.refresh(self.domain, create=True)
        self.assertEqual(self.domain.records, [['abc._domainkey.school.org', 'abc.dkim.example.com']])
        self.assertFalse(self.domain.verified)


class ConcurrentTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update_skip_locked')
    def test_locked_row_does_not_block_next_email(self):
        app = Application.objects.create(name='Demo')
        first, second = [
            Email.objects.create(application=app, status='queued', to=['a@example.org'])
            for _ in range(2)
        ]

        def consume():
            try:
                return processing.drain(1)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool, transaction.atomic():
            Email.objects.select_for_update().get(pk=first.pk)
            self.assertEqual(pool.submit(consume).result(timeout=5), 1)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.status, second.status), ('queued', 'failed'))

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_live_worker_wakes_after_commit(self):
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL LISTEN requires a direct PostgreSQL session')
        from mailer.management.commands.run_email_worker import Command

        app = Application.objects.create(name='Live')
        app.domains.add(Domain.objects.create(name='school.org', verified=True))
        token = ApiKey.issue(app)
        idle, stop = Event(), Event()

        def drain(limit, stopping):
            count = processing.drain(limit, stopping)
            if count:
                stop.set()
            else:
                idle.set()
            return count

        def listen():
            try:
                Command().listen(stop)
            finally:
                connections.close_all()

        with patch('mailer.management.commands.run_email_worker.drain', drain), patch.object(
            ses, 'refresh', return_value=True
        ), patch.object(ses, 'send', return_value='accepted'), ThreadPoolExecutor(1) as pool:
            worker = pool.submit(listen)
            try:
                self.assertTrue(idle.wait(5))
                response = self.client.post('/api/v1/emails', {
                    'from': 'a@school.org', 'to': 'u@example.org', 'subject': 'Code', 'text': 'Hello',
                }, content_type='application/json', HTTP_AUTHORIZATION='Bearer ' + token)
                self.assertEqual(response.status_code, 202)
                worker.result(timeout=2)
                self.assertEqual(Email.objects.get().status, 'sent')
            finally:
                stop.set()


    @skipUnlessDBFeature('has_select_for_update')
    def test_second_worker_cannot_send_while_first_is_sending(self):
        app = Application.objects.create(name='Scholar')
        domain = Domain.objects.create(name='school.org', verified=True)
        app.domains.add(domain)
        item = Email.objects.create(application=app, domain=domain, status='queued',
                                    sender='a@school.org', to=['user@example.org'], subject='hello')
        started, finish = Event(), Event()

        def deliver(item):
            started.set()
            finish.wait(5)
            return 'accepted'

        def worker():
            try:
                return processing.process(item.pk)
            finally:
                connections.close_all()

        with patch.object(ses, 'refresh', return_value=True), patch.object(
            ses, 'send', side_effect=deliver
        ) as send, ThreadPoolExecutor(1) as pool:
            first = pool.submit(worker)
            self.assertTrue(started.wait(5))
            try:
                self.assertFalse(processing.process(item.pk))
            finally:
                finish.set()
            self.assertTrue(first.result())
            send.assert_called_once()


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class ConsoleTests(TestCase):
    def setUp(self):
        from allauth.account.models import EmailAddress

        self.user = get_user_model().objects.create(email='operator@example.org', is_staff=True)
        EmailAddress.objects.create(user=self.user, email=self.user.email, primary=True, verified=True)

    def test_public_integration_resources(self):
        import json

        for path in ('/docs/', '/llms.txt', '/openapi.json'):
            response = self.client.get(path, secure=True)
            self.assertContains(response, 'https://testserver')
            self.assertNotContains(response, self.user.email)
            self.assertEqual(self.client.post(path).status_code, 405)
        guide = self.client.get('/llms.txt')
        self.assertTrue(guide['Content-Type'].startswith('text/plain'))
        example = json.loads(guide.content.decode().split('```json')[1].split('```')[0])
        self.assertEqual(example['from'], 'Team <hello@example.org>')
        self.assertEqual(self.client.post('/api/v1/emails', example, content_type='application/json').status_code, 401)
        for path in ('/', '/applications/', '/domains/', '/emails/'):
            self.assertEqual(self.client.get(path).status_code, 302)

    def test_openapi_matches_public_contract(self):
        schema = self.client.get('/openapi.json', secure=True).json()
        self.assertEqual(schema['servers'], [{'url': 'https://testserver'}])
        paths = schema['paths']
        self.assertEqual(set(paths), {'/api/v1/emails', '/api/v1/emails/{id}'})
        send = paths['/api/v1/emails']['post']
        self.assertIn('202', send['responses'])
        self.assertEqual(send['parameters'][0]['name'], 'Idempotency-Key')
        self.assertEqual(send['security'], [{'Bearer': []}])
        self.assertEqual(paths['/api/v1/emails/{id}']['get']['security'], send['security'])
        fields = schema['components']['schemas']['Submission']
        self.assertIn('from', fields['required'])
        self.assertEqual([s['required'] for s in fields['anyOf']], [['text'], ['html']])

    def test_guide_and_filters(self):
        self.assertContains(self.client.get('/docs/'), '/llms.txt')
        self.client.force_login(self.user, backend='django.contrib.auth.backends.ModelBackend')
        self.assertContains(self.client.get('/docs/'), 'DAKDOT_API_KEY')
        self.assertContains(self.client.get('/'), 'Send your first email')
        app = Application.objects.create(name='Demo')
        Email.objects.create(application=app, subject='Login code', to=['contact@example.org'])
        self.assertContains(self.client.get('/emails/?q=contact'), 'Login code')
        self.assertNotContains(self.client.get('/emails/?q=missing'), 'Login code')
        self.assertEqual(len(self.client.get('/?days=7').context['series']), 7)
        self.assertEqual(len(self.client.get('/?days=999').context['series']), 14)

    def test_no_passwordless_email_without_enrollment(self):
        from django.core import mail
        from django.urls import reverse

        response = self.client.post(reverse('account_request_login_code'), {'email': self.user.email})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(mail.outbox)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_passwordless_login_requires_both_codes(self):
        from allauth.mfa.totp.internal import auth
        from django.core import mail
        from django.urls import reverse

        secret = auth.generate_totp_secret()
        auth.TOTP.activate(self.user, secret)
        with patch('mailer.adapter.InternalAdapter.generate_login_code', return_value='ABC123'):
            response = self.client.post(reverse('account_request_login_code'), {'email': self.user.email})
        self.assertRedirects(response, reverse('account_confirm_login_code'))
        self.assertIn('ABC123', mail.outbox[0].body)
        response = self.client.post(reverse('account_confirm_login_code'), {'code': 'ABC123'})
        self.assertRedirects(response, reverse('mfa_authenticate'))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.client.post(reverse('mfa_authenticate'), {'code': 'invalid'})
        self.assertNotIn('_auth_user_id', self.client.session)
        counter = next(auth.yield_hotp_counters_from_time())
        code = auth.format_hotp_value(auth.hotp_value(secret, counter))
        self.assertRedirects(self.client.post(reverse('mfa_authenticate'), {'code': code}), '/')
        self.assertEqual(self.client.session['_auth_user_id'], str(self.user.pk))
