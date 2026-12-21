#!/bin/sh
set -eu

db_timeout="${DB_WAIT_TIMEOUT_SECONDS:-60}"
case "$db_timeout" in
    ''|*[!0-9]*)
        echo 'DB_WAIT_TIMEOUT_SECONDS должен быть целым числом секунд.' >&2
        exit 1
        ;;
esac
deadline=$(( $(date +%s) + db_timeout ))
while :; do
    if python -c 'from sqlalchemy import text; from app.db.session import engine; connection = engine.connect(); connection.execute(text("SELECT 1")); connection.close()' >/dev/null 2>&1; then
        break
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
        echo 'База данных недоступна: не удалось подключиться за заданное время.' >&2
        exit 1
    fi
    sleep 2
done

echo 'База данных доступна, применяю миграции.' >&2
alembic upgrade head

if [ "${BOOTSTRAP_DEMO_REFERENCE:-false}" = "true" ]; then
    if python -c 'from sqlalchemy import select; from app.db.session import SessionLocal; from app.models import ReferenceVersion; session = SessionLocal(); active = session.scalar(select(ReferenceVersion.id).where(ReferenceVersion.is_active.is_(True))); session.close(); raise SystemExit(0 if active is not None else 1)' >/dev/null 2>&1; then
        echo 'Активный демонстрационный справочник уже есть, импорт пропущен.' >&2
    else
        echo 'Активный справочник не найден, импортирую демонстрационный справочник.' >&2
        python -m app.scripts.import_reference data/reference/demo.json --activate
    fi
fi

if [ -n "${BOOTSTRAP_ADMIN_LOGIN:-}" ] || [ -n "${BOOTSTRAP_ADMIN_PASSWORD:-}" ]; then
    python -m app.scripts.bootstrap_render_admin
    unset BOOTSTRAP_ADMIN_LOGIN BOOTSTRAP_ADMIN_PASSWORD
fi

auth_mode="${AUTH_MODE:-accounts}"
case "$auth_mode" in
accounts)
    printf '%s\n' 'auth_basic off;' > /etc/nginx/basic-auth.conf
    ;;
basic)
    if [ -z "${WEB_USER:-}" ] || [ -z "${WEB_PASSWORD:-}" ]; then
        echo 'WEB_USER и WEB_PASSWORD обязательны для AUTH_MODE=basic.' >&2
        exit 1
    fi
    umask 077
    printf '%s\n' "$WEB_PASSWORD" | htpasswd -i -B -c /etc/nginx/.htpasswd "$WEB_USER" >/dev/null 2>&1
    chmod 640 /etc/nginx/.htpasswd
    printf '%s\n' 'auth_basic "Demo access";' 'auth_basic_user_file /etc/nginx/.htpasswd;' > /etc/nginx/basic-auth.conf
    ;;
*)
    echo 'AUTH_MODE должен быть accounts или basic.' >&2
    exit 1
    ;;
esac

port="${PORT:-10000}"
case "$port" in
    ''|*[!0-9]*)
        echo 'PORT должен быть целым числом.' >&2
        exit 1
        ;;
esac
sed "s/__PORT__/$port/g" /etc/nginx/nginx.conf.template > /etc/nginx/nginx.conf
nginx -t -c /etc/nginx/nginx.conf >/dev/null

uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips=127.0.0.1 &
api_pid=$!

startup_timeout="${API_STARTUP_TIMEOUT_SECONDS:-60}"
case "$startup_timeout" in
    ''|*[!0-9]*)
        echo 'API_STARTUP_TIMEOUT_SECONDS должен быть целым числом секунд.' >&2
        kill "$api_pid" 2>/dev/null || true
        wait "$api_pid" 2>/dev/null || true
        exit 1
        ;;
esac
startup_deadline=$(( $(date +%s) + startup_timeout ))
while kill -0 "$api_pid" 2>/dev/null; do
    if python -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:8000/health", timeout=2)' >/dev/null 2>&1; then
        break
    fi
    if [ "$(date +%s)" -ge "$startup_deadline" ]; then
        echo 'API не запустился за заданное время.' >&2
        kill "$api_pid" 2>/dev/null || true
        wait "$api_pid" 2>/dev/null || true
        exit 1
    fi
    sleep 1
done

if ! kill -0 "$api_pid" 2>/dev/null; then
    api_status=0
    wait "$api_pid" 2>/dev/null || api_status=$?
    echo "uvicorn завершился до запуска nginx с кодом $api_status." >&2
    exit "$api_status"
fi

nginx -g 'daemon off;' -c /etc/nginx/nginx.conf &
nginx_pid=$!

stop_children() {
    trap - TERM INT
    kill "$api_pid" "$nginx_pid" 2>/dev/null || true
    wait "$api_pid" 2>/dev/null || true
    wait "$nginx_pid" 2>/dev/null || true
}
trap 'stop_children; exit 143' TERM INT

while kill -0 "$api_pid" 2>/dev/null && kill -0 "$nginx_pid" 2>/dev/null; do
    sleep 1
done

if ! kill -0 "$api_pid" 2>/dev/null; then
    kill "$nginx_pid" 2>/dev/null || true
fi
if ! kill -0 "$nginx_pid" 2>/dev/null; then
    kill "$api_pid" 2>/dev/null || true
fi

api_status=0
nginx_status=0
wait "$api_pid" 2>/dev/null || api_status=$?
wait "$nginx_pid" 2>/dev/null || nginx_status=$?
if [ "$api_status" -ne 0 ]; then
    echo "uvicorn завершился с кодом $api_status." >&2
    exit "$api_status"
fi
if [ "$nginx_status" -ne 0 ]; then
    echo "nginx завершился с кодом $nginx_status." >&2
    exit "$nginx_status"
fi
