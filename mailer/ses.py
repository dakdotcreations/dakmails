"""SES v2 boundary. A send must never be transparently replayed by the SDK."""
import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError, ClientError, ConnectTimeoutError, EndpointConnectionError,
    NoCredentialsError, ParamValidationError,
)
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
from django.utils import timezone

from .models import Email

ERRORS = (ClientError, BotoCoreError)


def client():
    return boto3.client('sesv2', region_name=settings.AWS_REGION, config=Config(
        retries={'total_max_attempts': 1}, connect_timeout=3, read_timeout=10,
    ))


def refresh(domain, create=False):
    service = client()
    if create:
        try:
            service.create_email_identity(EmailIdentity=domain.name)
        except service.exceptions.AlreadyExistsException:
            pass
    try:
        data = service.get_email_identity(EmailIdentity=domain.name)
    except service.exceptions.NotFoundException:
        data = {'VerificationStatus': 'MISSING'}
    dkim = data.get('DkimAttributes', {})
    zone = dkim.get('SigningHostedZone') or 'dkim.amazonses.com'
    domain.records = [
        [f'{token}._domainkey.{domain.name}', f'{token}.{zone}']
        for token in dkim.get('Tokens', [])
    ]
    domain.verified = data.get('VerifiedForSendingStatus', False)
    domain.verification = data.get('VerificationStatus', 'PENDING')
    domain.checked_at = timezone.now()
    domain.save(update_fields=['records', 'verified', 'verification', 'checked_at'])
    return domain.verified


def remove(domain):
    service = client()
    try:
        service.delete_email_identity(EmailIdentity=domain.name)
    except service.exceptions.NotFoundException:
        pass


def send(message):
    body = {}
    for kind in ('text', 'html'):
        value = getattr(message, kind)
        if value:
            body[kind.title()] = {'Charset': 'UTF-8', 'Data': value}
    result = client().send_email(
        FromEmailAddress=message.sender,
        Destination={'ToAddresses': message.to, 'CcAddresses': message.cc,
                     'BccAddresses': message.bcc},
        ReplyToAddresses=[message.reply_to] if message.reply_to else [],
        Content={'Simple': {
            'Subject': {'Charset': 'UTF-8', 'Data': message.subject}, 'Body': body,
        }},
    )
    return result['MessageId']


def failure(exc, sending):
    """Only retry failures known to precede acceptance."""
    if isinstance(exc, ClientError):
        code = exc.response['Error']['Code']
        status = exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode', 0)
        if code in ('TooManyRequestsException', 'Throttling', 'ThrottlingException',
                    'LimitExceededException') or status == 429:
            return 'retry', code
        if status >= 500 or status == 408:
            return ('unknown' if sending else 'retry'), code
        return 'failed', code
    code = type(exc).__name__
    if isinstance(exc, (NoCredentialsError, ParamValidationError)):
        return 'failed', code
    if not sending or isinstance(exc, (ConnectTimeoutError, EndpointConnectionError)):
        return 'retry', code
    return 'unknown', code


class AccountBackend(BaseEmailBackend):
    """Keep allauth account recovery on SES without using application keys."""
    def send_messages(self, email_messages):
        count = 0
        for item in email_messages:
            try:
                send(Email(sender=settings.DEFAULT_FROM_EMAIL, to=item.to,
                           subject=item.subject, text=item.body))
                count += 1
            except ERRORS:
                if not self.fail_silently:
                    raise
        return count
