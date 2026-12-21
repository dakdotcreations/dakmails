# DakDot Mail

Internal transactional email for trusted applications. Built on [eliHeist/scaffold](https://github.com/eliHeist/scaffold/tree/2b42696e014dd2d86851cc899bce7df1f0aac501) with Django Ninja, allauth, Cotton UI, Tailwind and Vite. PostgreSQL stores messages. Azure Storage Queue carries UUIDs only. SES v2 handles delivery.

## Local development

Install uv, Python 3.14, PostgreSQL 17, Node 24+ and pnpm 12. Create a PostgreSQL role and database for development. Tests need permission to create a separate test database.

```sh
cp .env.example .env
uv sync --frozen
pnpm --dir static install --frozen-lockfile
pnpm --dir static build
```

Set `DATABASE_URL=postgresql://user:password@localhost:5432/dakdot`, a random `SECRET_KEY`, `DEBUG=True`, `ALLOWED_HOSTS=localhost,127.0.0.1` and `CSRF_TRUSTED_ORIGINS=http://localhost:8000`. Generate a secret with `uv run python -c "import secrets; print(secrets.token_urlsafe(64))"`. Keep .env private. Set the remaining variables below for live operations. Tests mock AWS and Azure.

```sh
uv run manage.py migrate
uv run manage.py createsuperuser
uv run manage.py collectstatic --noinput
uv run manage.py test
uv run manage.py runserver
```

Sign in at http://localhost:8000/ with the staff email and password. Public signup is closed. Enable MFA under Account. Rebuild static assets after changing templates or CSS. Run `uv run manage.py process_email_queue` in another terminal after submitting mail. Each invocation exits after an empty receive or the configured batch limit.

## SES and DNS

1. Choose one AWS region for both identities and sending. Set `AWS_REGION`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` using dedicated IAM credentials. For temporary credentials also set `AWS_SESSION_TOKEN`.
2. Scope the web role to `ses:CreateEmailIdentity`, `ses:GetEmailIdentity` and `ses:DeleteEmailIdentity` for managed identities, plus `ses:SendEmail` for the verified account recovery sender in `DEFAULT_FROM_EMAIL`. Restrict the worker to `ses:GetEmailIdentity` and `ses:SendEmail` for authorized identity ARNs such as `arn:aws:ses:REGION:ACCOUNT:identity/example.org`. Use separate credentials per workload. The recovery-only job needs no AWS access.
3. Under Domains, add a domain you control. An existing SES identity in this region is reused. Removing a domain also **deletes the SES identity**, so avoid identities shared with other services.
4. Expand DNS verification records. Publish each [Easy DKIM CNAME](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_DkimAttributes.html) exactly as shown, without DNS proxying. If the DNS host appends your zone automatically, enter only the selector and `._domainkey` as the name. Refresh status after propagation. Leave sending enabled. The worker checks SES again before every send.
5. In the [SES sandbox](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html), use verified recipients or the mailbox simulator. Request production access in that region before sending to other recipients.
6. Under Applications, create an active application and select its domains. Generate a key and copy it directly into the calling application's secret store. Only a prefix and a SHA-256 digest of the random 256-bit token persist. Rotate by deploying a new key before revoking the old one.

## REST API

Set `DAKDOT_URL` to your origin without a trailing slash and `DAKDOT_KEY` to the application's key. Replace the sender with a verified address on an assigned domain.

```sh
curl -i "$DAKDOT_URL/api/v1/emails" \
  -H "Authorization: Bearer $DAKDOT_KEY" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: welcome-42' \
  -d '{"from":"Scholar <info@example.org>","to":["success@simulator.amazonses.com"],
       "subject":"Welcome","text":"Welcome aboard.","html":"<h1>Welcome aboard.</h1>"}'

curl "$DAKDOT_URL/api/v1/emails/$EMAIL_ID" -H "Authorization: Bearer $DAKDOT_KEY"
```

Use the UUID from HTTP 202 (`{"id":"…","status":"queued"}`) as `EMAIL_ID`. The GET response includes recipients, timestamps, attempts, provider ID and error code. Other applications receive 404.

- Send JSON up to 1 MiB. Supply a subject and at least one nonblank body. Supplying both creates a multipart alternative through [SES SendEmail](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html).
- Use bare ASCII addresses for `to` (string or array), optional `cc` and `bcc` arrays and optional `reply_to` string. Limit total recipients to 50. Only `from` accepts a display name.
- Reuse the same optional idempotency key (1–128 printable ASCII characters without spaces) for the same logical request. It is unique per application for the record's lifetime. Replays return current status. Changed content returns 409. Invalid credentials return 401, unauthorized domains 403 and invalid fields 422.

## Processing and recovery

A committed record starts pending. A failed queue publish returns 202 with `pending`. The recovery command republishes these rows. Concurrent workers claim queued rows with PostgreSQL row locks and commit processing before calling SES. Successful processing records the provider ID before acknowledging Azure.

**Sent means SES accepted the message.** Delivery is unconfirmed. Failed means a known rejection, disabled authorization or exhausted retries. Fix the cause and retry from Emails. Manual retry resets the retry budget and preserves the attempt count.

Temporary failures known to precede acceptance back off from 15 seconds, doubling up to one hour. The default is three retries. Visibility is 120 seconds. An ambiguous send timeout, server error or stale processing claim becomes unknown. Review provider evidence before deciding whether to submit a new request. Unknown records cannot be retried from the dashboard. A crash before the send can therefore require review too.

## Azure deployment

The [workflow](.github/workflows/image.yml) builds and tests pull requests. On main it publishes `ghcr.io/<owner>/<repository>:<commit-sha>` using the GitHub token. Local build command is `docker build -t dakdot .`. Use the same immutable image for each workload. For private GHCR packages configure registry credentials with read-only package access.

1. Create an Azure Container Apps environment using the Consumption profile, a Storage account with a queue named `dakdot-emails`, and PostgreSQL Flexible Server. Limit network access to trusted workloads. Use a dedicated database, TLS (`?sslmode=require` at minimum), encryption and backups. Restrict access to stored bodies and BCC addresses and define a retention policy.
2. Configure Container Apps secrets separately on the app and jobs. Map `DATABASE_URL`, `SECRET_KEY`, AWS credentials and `AZURE_STORAGE_CONNECTION_STRING` to secret references. Use the same database and queue across workloads. Set remaining variables from .env.example as environment values, including `DEBUG=False`, the exact ingress hostname in `ALLOWED_HOSTS`, its HTTPS origin in `CSRF_TRUSTED_ORIGINS`, region and sender. Keep secrets out of images and logs.
3. Before enabling traffic, run a manual job with command `uv` and arguments `run manage.py migrate --noinput`. Repeat once per release before activating the new revision. Bootstrap a staff user with `uv run manage.py createsuperuser` from a trusted interactive shell connected to that database. Set the Django Sites domain to your hostname in /admin/ for account recovery links.
4. Deploy the web app with the image default Gunicorn command, target port 8000, HTTPS-only ingress restricted to trusted networks and 0–3 replicas. Start with 0.5 CPU and 1 GiB. Use HTTP GET /healthz on port 8000 for startup, liveness and readiness with the allowed Host header. This probe checks the process. Monitor database and queue failures separately.
5. Create an [event-driven job](https://learn.microsoft.com/en-us/azure/container-apps/tutorial-event-driven-jobs) with command `uv`, arguments `run manage.py process_email_queue`, minimum executions **0**, maximum 4, parallelism 1, completion count 1, replica retry limit 0, timeout 1800 seconds and polling interval 30 seconds. Set rule type `azure-queue`, metadata `accountName=<storage-account>`, `queueName=dakdot-emails`, `queueLength=50` and authentication parameter `connection` referencing the queue connection-string secret. Match queueLength to EMAIL_WORKER_BATCH_SIZE. Tune maximum executions to SES quotas.
6. Create a scheduled recovery job with UTC cron `*/5 * * * *` and command `uv run manage.py process_email_queue --recover-only`. This short job recovers pending rows even when the queue has no messages to trigger scaling. It never sends mail. No worker runs continuously.
7. Verify /healthz, staff login and one simulator request. Watch the event job exit and check the SES ID in Emails. Alert on job errors, aging pending rows, failed messages and unknown outcomes.
