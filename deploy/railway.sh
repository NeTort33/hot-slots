#!/usr/bin/env bash
set -euo pipefail

: "${RAILWAY_VOLUME_MOUNT_PATH:?Mount a volume for the Django database}"
: "${RAILWAY_PUBLIC_DOMAIN:?Generate a public Railway domain}"
: "${TELEGRAM_BOT_TOKEN:?Configure the Telegram bot token}"
: "${TELEGRAM_BOT_USERNAME:?Configure the Telegram bot username}"

export SQLITE_PATH="${RAILWAY_VOLUME_MOUNT_PATH}/db.sqlite3"
export DJANGO_ALLOWED_HOSTS="$RAILWAY_PUBLIC_DOMAIN healthcheck.railway.app"
export DJANGO_CSRF_TRUSTED_ORIGINS="https://$RAILWAY_PUBLIC_DOMAIN"
export DJANGO_TRUST_PROXY_HTTPS=1
export TELEGRAM_MINI_APP_URL="https://$RAILWAY_PUBLIC_DOMAIN"
unset DJANGO_DEBUG DEMO_MODE

python manage.py migrate --noinput
python manage.py seed_demo --catalog-only
python manage.py collectstatic --noinput

pids=()
stop() {
    trap - EXIT INT TERM
    if (("${#pids[@]}")); then
        kill -TERM "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
}
trap stop EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

gunicorn --bind "0.0.0.0:${PORT:-8000}" --workers 2 config.wsgi:application &
pids+=("$!")
python -u manage.py send_notifications --refresh-demo-catalog &
pids+=("$!")
python -u manage.py receive_telegram_logins &
pids+=("$!")

wait -n "${pids[@]}"
exit 1
