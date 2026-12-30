#!/bin/sh
# Prepare the app, then run whatever CMD/args were passed
# (gunicorn in production, `python manage.py test` in CI, etc.)
set -e

python manage.py migrate --noinput
python manage.py collectstatic --noinput

exec "$@"
