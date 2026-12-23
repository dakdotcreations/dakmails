# DakDot Mail

Internal transactional email for trusted applications. Built on [eliHeist/scaffold](https://github.com/eliHeist/scaffold/tree/2b42696e014dd2d86851cc899bce7df1f0aac501) with Django Ninja, allauth, Cotton UI, Tailwind and Vite. PostgreSQL stores messages and queues them for a separate Django worker. SES v2 handles delivery.

## Local development

Install uv, Python 3.14, PostgreSQL 17, Node 24+ and pnpm 12. Create a PostgreSQL role and database for development. Tests need permission to create a separate test database.

```sh
cp .env.example .env
uv sync --frozen
pnpm --dir static install --frozen-lockfile
pnpm --dir static build
```

Set `DATABASE_URL=postgresql://user:password@localhost:5432/dakdot`, a random `SECRET_KEY`, `DEBUG=True`, `ALLOWED_HOSTS=localhost,127.0.0.1` and `CSRF_TRUSTED_ORIGINS=http://localhost:8000`. Generate a secret with `uv run python -c "import secrets; print(secrets.token_urlsafe(64))"`. Keep .env private. Set the remaining variables below for live operations. Tests mock SES and exercise real PostgreSQL locks and notifications.

```sh
uv run manage.py migrate
uv run manage.py createsuperuser
uv run manage.py collectstatic --noinput
uv run manage.py test
uv run manage.py runserver
```

Sign in at http://localhost:8000/ with the staff email and password. Public signup is closed. Enable MFA under Account. Rebuild static assets after changing templates or CSS. Keep `uv run manage.py run_email_worker` running in a second terminal. For a single batch use `uv run manage.py process_email_queue`.

## SES and DNS

1. Choose one AWS region for both identities and sending. Set `AWS_REGION`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` using dedicated IAM credentials. For temporary credentials also set `AWS_SESSION_TOKEN`.
2. Scope the web role to `ses:CreateEmailIdentity`, `ses:GetEmailIdentity` and `ses:DeleteEmailIdentity` for managed identities, plus `ses:SendEmail` for the verified account recovery sender in `DEFAULT_FROM_EMAIL`. Restrict the worker to `ses:GetEmailIdentity` and `ses:SendEmail` for authorized identity ARNs such as `arn:aws:ses:REGION:ACCOUNT:identity/example.org`. Use separate credentials per workload.
3. Under Domains, add a domain you control. An existing SES identity in this region is reused. Removing a domain also **deletes the SES identity**, so avoid identities shared with other services.
4. Expand DNS verification records. Publish each [Easy DKIM CNAME](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_DkimAttributes.html) exactly as shown, without DNS proxying. If the DNS host appends your zone automatically, enter only the selector and `._domainkey` as the name. Refresh status after propagation. Leave sending enabled. The worker checks SES again before every send.
5. In the [SES sandbox](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html), use verified recipients or the mailbox simulator. Request production access in that region before sending to other recipients.
6. Under Applications, create an active application and select its domains. Generate a key and copy it directly into the calling application's secret store. Only a prefix and a SHA-256 digest of the random 256-bit token persist. Rotate by deploying a new key before revoking the old one.

## REST API

Set `DAKDOT_URL` to your origin without a trailing slash and `DAKDOT_API_KEY` to the application's key. Replace the sender with a verified address on an assigned domain.

```sh
curl -i "$DAKDOT_URL/api/v1/emails" \
  -H "Authorization: Bearer $DAKDOT_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: welcome-42' \
  -d '{"from":"Scholar <info@example.org>","to":["success@simulator.amazonses.com"],
       "subject":"Welcome","text":"Welcome aboard.","html":"<h1>Welcome aboard.</h1>"}'

curl "$DAKDOT_URL/api/v1/emails/$EMAIL_ID" -H "Authorization: Bearer $DAKDOT_API_KEY"
```

Use the UUID from HTTP 202 (`{"id":"…","status":"queued"}`) as `EMAIL_ID`. The GET response includes recipients, timestamps, attempts, provider ID and error code. Other applications receive 404.

- Send JSON up to 1 MiB. Supply a subject and at least one nonblank body. Supplying both creates a multipart alternative through [SES SendEmail](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html).
- Use bare ASCII addresses for `to` (string or array), optional `cc` and `bcc` arrays and optional `reply_to` string. Limit total recipients to 50. Only `from` accepts a display name.
- Reuse the same optional idempotency key (1–128 printable ASCII characters without spaces) for the same logical request. It is unique per application for the record's lifetime. Replays return current status. Changed content returns 409. Invalid credentials return 401, unauthorized domains 403 and invalid fields 422.

## Processing and recovery

The API writes a queued row and issues PostgreSQL `NOTIFY` in the same transaction. The worker uses `LISTEN` on a direct PostgreSQL session. A notification carries no email content. A startup scan and a three-second fallback check pick up missed notifications and due retries. Use a direct database URL, since transaction pooling can lose the listening session.

Workers claim the oldest eligible row with `FOR UPDATE SKIP LOCKED`, commit, then call SES. Each process handles one message at a time. `EMAIL_WORKER_BATCH_SIZE` limits a pass. The continuous worker starts another pass immediately after a full batch. It checks for stale claims and legacy pending rows every 30 seconds between batches. SIGTERM stops new claims and lets the current operation finish.

**Sent means SES accepted the message.** Delivery is unconfirmed. Failed means a known rejection, disabled authorization or exhausted retries. Fix the cause and retry from Emails. Manual retry resets the retry budget and preserves the attempt count.

Temporary failures known to precede acceptance back off from 15 seconds, doubling up to one hour. The default is three retries. A processing claim becomes stale after 120 seconds. An ambiguous send timeout, server error or stale processing claim becomes unknown. Review provider evidence before deciding whether to submit a new request. Unknown records cannot be retried from the dashboard. A crash before the send can therefore require review too.

## Railway deployment

Create **Postgres**, **web** and **worker** in one project and region. Connect both application services to the same repository, root directory and branch. In each service set the custom [Railway config file](https://docs.railway.com/config-as-code/reference) path before deploying. Both services build the Dockerfile directly. GitHub Actions is a manual test only.

| Service | Config path | Runtime |
| --- | --- | --- |
| web | [`/railway.web.toml`](railway.web.toml) | Docker startup runs migrations, collects static files, then starts Gunicorn on Railway’s PORT |
| worker | [`/railway.worker.toml`](railway.worker.toml) | Continuous `run_email_worker` command, no public network or HTTP probe |

Leave the web start and pre-deploy command overrides empty. The Dockerfile builds Vite assets during image creation. On each web start it runs `migrate --noinput` and `collectstatic --noinput` using runtime credentials. Either failure prevents Gunicorn from starting. Keep one web replica during migrations. For concurrent web rollouts, move migrations to a single release task first.

1. Set `DATABASE_URL=${{Postgres.DATABASE_URL}}` on both services, adjusting the resource name if needed. Use the private address. Enable backups, test restoring them and restrict production access. PostgreSQL contains recipient details and complete email bodies, including login codes. Set a retention and purge policy before accepting sensitive mail.
2. Share a strong `SECRET_KEY`, `DEBUG=False`, `DEFAULT_FROM_EMAIL`, `AWS_REGION`, `ALLOWED_HOSTS=mail.example.org,healthcheck.railway.app` and `CSRF_TRUSTED_ORIGINS=https://mail.example.org`. Replace the example domain with your HTTPS origin and include any generated web hostname you use. Register and use passkeys on the same public hostname. Add the separate AWS credentials above as service variables. Never commit secrets.
3. Start with one replica each and disable sleeping for both. Keep the worker continuously running. A sleeping worker cannot wake itself using PostgreSQL. Use the configured 45-second [shutdown window](https://docs.railway.com/deployments/deployment-teardown) for in-flight sends. The worker has no cron schedule. Remove old external queue consumers and recovery schedules before cutover.
4. Deploy web first so migrations finish. Assign only web a domain. Check `GET /healthz` for HTTP 200. In a Railway SSH session on web, run `.venv/bin/python manage.py createsuperuser`. Sign in, enable MFA and update the Django Sites hostname under /admin/.
5. Deploy worker and look for `Email worker listening on PostgreSQL.` in its logs. Register a domain and app, then run the SES simulator request above. Confirm one provider ID, including after repeating the same idempotency key. Alert on old queued messages, unknown results and worker restarts. A healthy web probe alone does not establish that mail is being processed.

WhiteNoise serves the bundled assets by default. No Azure account is required. For optional Azure Blob static hosting set `USE_AZURE=True`, `AZURE_CONNECTION_STRING` and `AZURE_STATIC_CONTAINER` on web only. Use a dedicated container with public read access for static assets only. The startup static collection uploads the files. No email bodies go there.

## Moving to Coolify

Use [Docker Compose](https://coolify.io/docs/knowledge-base/docker/compose) with [compose.yaml](compose.yaml) and a separate PostgreSQL resource reachable on the same private network. The file uses WhiteNoise, starts web and waits for Gunicorn to listen before starting the worker. Set the variables from [.env.example](.env.example) in Coolify, including the two WORKER_AWS variables. Set a domain with target port 8000 on web only. Keep PostgreSQL and worker private. Validate locally with `docker compose config -q` after setting the variables.

The worker runs the same command on both hosts. Docker restarts it after crashes with `unless-stopped`. Additional workers can share the database, subject to available RAM, database connections and SES quotas. A single VPS failure can stop web, worker and database together. Monitor disk space, memory, queue age and backup health. Keep encrypted off-site backups and test recovery.

For a database move, pause submissions, drain queued mail and stop the Railway worker. Back up PostgreSQL with `pg_dump -Fc`, restore into an empty database with `pg_restore --no-owner --no-acl`, and verify row counts. Preserve SECRET_KEY and the public hostname. Never run senders against both copies. Start Coolify, test one simulator send, switch traffic and resume clients. Keep the old stack stopped. Reconcile any new submissions before rolling back to an older copy.

## Administrator sign-in

Use the same HTTPS hostname for enrollment and sign-in. Confirm your address under Account → Email addresses. Configure SES for DEFAULT_FROM_EMAIL first. Under Security, register a passkey with passwordless sign-in checked, or enroll your authenticator app by scanning the QR code and confirming a time-based code. Store recovery codes offline.

Choose Passkey on the login screen to use your device directly. Choose Authenticator to enter an emailed code followed by your enrolled authenticator code. The second flow requires verified staff email, active TOTP enrollment and working account email delivery. Password and MFA sign-in remain available.

Public integration resources include the [API guide](https://mail.dakdot.com/docs/), [agent instructions](https://mail.dakdot.com/llms.txt) and [OpenAPI schema](https://mail.dakdot.com/openapi.json). Give coding agents the instructions URL and supply credentials separately through the calling application's secret store. Applications call the REST endpoints from a trusted backend with an application key, independently of the dashboard login.
