FROM node:24-bookworm-slim AS assets
WORKDIR /app
RUN npm install -g pnpm@12.23.0
COPY static/package.json static/pnpm-lock.yaml static/
RUN pnpm --dir static install --frozen-lockfile
COPY . .
RUN pnpm --dir static build

FROM python:3.14-slim-bookworm
RUN pip install --no-cache-dir uv==0.13.9
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
COPY --from=assets /app/static/dist static/dist
RUN useradd -m dakdot && install -d -o dakdot -g dakdot /app/static/staticfiles
ENV UV_FROZEN=1 UV_NO_SYNC=1
USER dakdot
EXPOSE 8000
# Only the web service uses this command. The worker overrides it.
CMD ["sh", "-c", ".venv/bin/python manage.py migrate --noinput && .venv/bin/python manage.py collectstatic --noinput && exec .venv/bin/gunicorn scaffold.wsgi:application --bind=0.0.0.0:${PORT:-8000} --workers=${WEB_CONCURRENCY:-1} --timeout=60"]
