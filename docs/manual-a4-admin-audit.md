# Ручная проверка A4

Используйте синтетическую PostgreSQL-базу и отдельный API-процесс в accounts-
режиме. Пароли вводятся интерактивно и не передаются в argv.

## Миграции и тесты

```sh
cd /Users/ysl11/Proekt_Prac_2
docker compose build api
docker compose up -d db api
docker compose exec -T api alembic upgrade head
docker compose exec -T api ruff check app tests alembic scripts
docker compose exec -T api ruff format --check app tests alembic scripts
docker compose exec -T -e RUN_POSTGRES_TESTS=1 api pytest -q --tb=short
```

## API в accounts-режиме

Сгенерируйте ключ в shell и запустите временный API внутри контейнера.

```sh
read -r -s AUTH_KEY
export AUTH_KEY AUTH_MODE=accounts
export AUTH_TRUSTED_ORIGINS='["http://localhost"]'
export AUTH_COOKIE_SECURE=false AUTH_DEV_ALLOW_INSECURE_COOKIE=true
docker compose exec -it \
  -e AUTH_MODE -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS -e AUTH_COOKIE_SECURE -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-proxy-headers
```

В другом терминале создайте admin и секретаря. Временные пароли вводятся CLI и
показываются один раз.

```sh
docker compose exec -it \
  -e AUTH_MODE -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS -e AUTH_COOKIE_SECURE -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.create_admin

docker compose exec -it \
  -e AUTH_MODE -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS -e AUTH_COOKIE_SECURE -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.user_admin create secretary_a --role secretary
```

Получите CSRF и войдите admin через cookie-файл. Пароль вводите через `read -s`.

```sh
AUTH_TMP="$(mktemp -d)"
chmod 700 "$AUTH_TMP"
touch "$AUTH_TMP/cookies"
chmod 600 "$AUTH_TMP/cookies"
CSRF="$(docker compose exec -T api curl --silent --cookie-jar /tmp/a4.cookies \
  -H 'Origin: http://localhost' http://127.0.0.1:8001/auth/csrf |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])')"
read -r -s ADMIN_PASSWORD
docker compose exec -T api curl --silent --cookie /tmp/a4.cookies --cookie-jar /tmp/a4.cookies \
  -H 'Origin: http://localhost' -H "X-CSRF-Token: $CSRF" \
  -H 'Content-Type: application/json' --data-binary @- \
  http://127.0.0.1:8001/auth/login <<JSON
{"login":"admin","password":"$ADMIN_PASSWORD"}
JSON
```

Для дальнейших запросов обновите CSRF через `GET /auth/me` и сохраните только
полученный CSRF-токен в shell-переменную.

## Проверки admin API

```sh
curl --silent --cookie /tmp/a4.cookies \
  'http://127.0.0.1:8001/auth/users?limit=1'

read -r -s TEMP_PASSWORD
curl --silent --cookie /tmp/a4.cookies -H 'Origin: http://localhost' \
  -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  --data-binary @- http://127.0.0.1:8001/auth/users <<JSON
{"login":"secretary_b","role":"secretary","temporary_password":"$TEMP_PASSWORD"}
JSON
```

Проверьте `PATCH /auth/users/{id}` для деактивации, `POST /unlock`, `POST
/reset-password` и `POST /sessions/revoke-all`. Ожидаются безопасные User-ответы
без hash и token. Отключение или понижение последнего active admin должно вернуть
`409 last_admin`.

Секретарь должен получать `403 forbidden` на admin API, anonymous — `401
unauthorized`. Запросы без CSRF или с неверным Origin должны получать
`403 csrf_failed`.

## Просмотр и экспорт аудита

```sh
curl --silent --cookie /tmp/a4.cookies \
  'http://127.0.0.1:8001/auth/audit?limit=20&action=account.created'

FROM='2026-01-01T00:00:00Z'
TO="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
curl --silent --cookie /tmp/a4.cookies \
  "http://127.0.0.1:8001/auth/audit/export?from=$FROM&to=$TO&limit=1000" \
  -H 'Accept: application/x-ndjson' -o /tmp/a4-audit.jsonl
```

Экспорт ограничен периодом не более 31 дня, максимумом 10 000 строк и частотой
трёх запросов за десять минут на admin. В JSONL не должны присутствовать password,
hash, token, cookie, filename, диагнозы или препараты. Для application events
details скрываются при чтении аудита.

## Dry-run retention и append-only

```sh
docker compose exec -T api python -m app.scripts.audit_retention
docker compose exec -T api python -m app.scripts.audit_retention --before 2026-12-01T00:00:00Z
```

Команда только показывает count и границы. Удаление не реализовано и включить его
флагом нельзя. `UPDATE`, `DELETE` и `TRUNCATE` для `audit_events` должны отклоняться
триггерами миграции A1.
