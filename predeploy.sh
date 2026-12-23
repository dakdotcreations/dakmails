#!/bin/sh
set -eu
.venv/bin/python manage.py migrate --noinput
# WhiteNoise assets are already collected into the image at build time.
case "${USE_AZURE:-False}" in
    1|[Tt][Rr][Uu][Ee]|[Yy][Ee][Ss]|[Oo][Nn])
        .venv/bin/python manage.py collectstatic --noinput
        ;;
esac
