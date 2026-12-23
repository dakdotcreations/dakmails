import hashlib
import re
from email.utils import formataddr
from datetime import datetime
from uuid import UUID

from django.core.exceptions import RequestDataTooBig, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import NinjaAPI, Schema, Status
from ninja.errors import HttpError
from ninja.security import HttpBearer
from pydantic import Field, model_validator

from .models import ApiKey, Email
from .processing import notify_worker


class Bearer(HttpBearer):
    def __call__(self, request):
        scheme, _, token = request.headers.get('Authorization', '').partition(' ')
        if scheme.lower() == 'bearer' and re.fullmatch(r'dak_[A-Za-z0-9_-]{43}', token):
            return self.authenticate(request, token)

    def authenticate(self, request, token):
        key = ApiKey.objects.select_related('application').filter(
            digest=ApiKey.fingerprint(token), revoked_at=None, application__active=True,
        ).first()
        if key:
            key.last_used = timezone.now()
            key.save(update_fields=['last_used'])
            return key.application


api = NinjaAPI(title='DakDot Mail', auth=Bearer(), docs_url=None, openapi_url=None)


def address(value):
    if not value.isascii() or re.search(r'[\s<>\x00-\x1f\x7f]', value):
        raise ValueError('Invalid email address')
    try:
        validate_email(value)
    except ValidationError:
        raise ValueError('Invalid email address') from None
    if len(value) > 254 or len(value.rsplit('@', 1)[0]) > 64:
        raise ValueError('Address too long')
    return value


@api.exception_handler(RequestDataTooBig)
def oversized(request, exc):
    return api.create_response(request, {'detail': 'Request exceeds 1 MiB'}, status=413)


class Submission(Schema):
    model_config = {'extra': 'forbid'}
    sender: str = Field(alias='from', max_length=512)
    to: list[str] | str
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    reply_to: str = ''
    subject: str = Field(max_length=255)
    text: str = ''
    html: str = ''

    @model_validator(mode='after')
    def validate_message(self):
        if isinstance(self.to, str):
            self.to = [self.to]
        recipients = self.to + self.cc + self.bcc
        if not self.to or len(recipients) > 50:
            raise ValueError('Provide a To address and at most 50 recipients')
        for value in recipients:
            address(value)
        if self.reply_to:
            address(self.reply_to)
        if not self.subject.strip() or re.search(r'[\x00-\x1f\x7f]', self.sender + self.subject):
            raise ValueError('Invalid header')
        match = re.fullmatch(r'([^<>]+?)\s*<([^<>]+)>', self.sender)
        if match:
            self.sender = formataddr((match[1].strip().strip('"'), address(match[2])))
        else:
            address(self.sender)
        if len(self.sender) > 512 or '\x00' in self.text + self.html:
            raise ValueError('Invalid message')
        if not (self.text.strip() or self.html.strip()):
            raise ValueError('Provide text or html')
        return self


class Receipt(Schema):
    id: UUID
    status: str


class Detail(Receipt):
    subject: str
    sender: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    reply_to: str
    created_at: datetime
    sent_at: datetime | None
    updated_at: datetime
    attempts: int
    provider_id: str
    last_error: str


@api.post('/emails', response={202: Receipt})
def submit(request, payload: Submission):
    app = request.auth
    key = request.headers.get('Idempotency-Key')
    if key is not None and not re.fullmatch(r'[!-~]{1,128}', key):
        raise HttpError(400, 'Invalid idempotency key')
    fingerprint = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()
    with transaction.atomic():
        name = payload.sender.rsplit('@', 1)[1].rstrip('>').lower()
        domain = app.domains.filter(name=name, enabled=True, verified=True).first()
        if not domain:
            raise HttpError(403, 'Unauthorized sending domain')
        fields = dict(status=Email.Status.QUEUED, domain=domain, fingerprint=fingerprint, **payload.model_dump())
        if key:
            item, created = Email.objects.get_or_create(
                application=app, idempotency=key, defaults=fields,
            )
            if item.fingerprint != fingerprint:
                raise HttpError(409, 'Key already used for different content')
        else:
            created = True
            item = Email.objects.create(application=app, **fields)
        if created:
            notify_worker()
    return Status(202, item)


@api.get('/emails/{id}', response=Detail)
def retrieve(request, id: UUID):
    return get_object_or_404(Email, pk=id, application=request.auth)
