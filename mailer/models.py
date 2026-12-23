import hashlib
import secrets
import uuid

from django.db import models


class Domain(models.Model):
    name = models.CharField(max_length=253, unique=True)
    enabled = models.BooleanField(default=True)
    verified = models.BooleanField(default=False)
    verification = models.CharField(max_length=50, default='PENDING')
    records = models.JSONField(default=list)
    checked_at = models.DateTimeField(null=True)

    def __str__(self):
        return self.name


class Application(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    domains = models.ManyToManyField(Domain)

    def __str__(self):
        return self.name


class ApiKey(models.Model):
    application = models.ForeignKey(Application, models.CASCADE, related_name='keys')
    prefix = models.CharField(max_length=14)
    digest = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)

    @staticmethod
    def fingerprint(token):
        return hashlib.sha256(token.encode()).hexdigest()

    @classmethod
    def issue(cls, application):
        token = 'dak_' + secrets.token_urlsafe(32)
        cls.objects.create(application=application, prefix=token[:14], digest=cls.fingerprint(token))
        return token


class Email(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending'
        QUEUED = 'queued'
        PROCESSING = 'processing'
        SENT = 'sent'
        FAILED = 'failed'
        UNKNOWN = 'unknown'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(Application, models.PROTECT)
    domain = models.ForeignKey(Domain, models.SET_NULL, null=True)
    sender = models.CharField(max_length=512)
    to = models.JSONField()
    cc = models.JSONField(default=list)
    bcc = models.JSONField(default=list)
    reply_to = models.EmailField(blank=True)
    subject = models.CharField(max_length=255)
    text = models.TextField(blank=True)
    html = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status, default=Status.PENDING)
    provider_id = models.CharField(max_length=255, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    retries = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)
    due = models.DateTimeField(null=True)
    idempotency = models.CharField(max_length=128, null=True)
    fingerprint = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['application', 'idempotency'], name='unique_submission')
        ]
        indexes = [
            models.Index(fields=['status', 'updated_at']),
            models.Index(fields=['application', '-created_at']),
            models.Index(fields=['-created_at']),
            models.Index(fields=['created_at', 'id'], condition=models.Q(status='queued'),
                         name='email_queue_order'),
        ]
