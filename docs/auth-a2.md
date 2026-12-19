# A2: вход и сессии

A2 использует контракты ADR 0001. Маршруты работают только при
`AUTH_MODE=accounts`. В `basic` любой существующий `/auth/*` возвращает безопасный
404, а существующие маршруты заявок не получают новые зависимости.

Доступны следующие маршруты.

- `GET /auth/csrf` создаёт или восстанавливает CSRF-контур. Для anonymous-клиента
  создаётся pre-auth cookie `vrach-pre-session` с коротким TTL.
- `POST /auth/login` принимает `{login,password}`, требует pre-auth cookie,
  `X-CSRF-Token` и точный `Origin` из `AUTH_TRUSTED_ORIGINS`. В ответе только
  безопасный User и CSRF-токен. Cookie сессии HttpOnly, SameSite=Strict,
  Secure определяется настройкой, Path `/`.
- `GET /auth/me` проверяет cookie, атомарно продлевает idle-срок и выдаёт новый
  CSRF-токен. Ответ не содержит hash, пароль, токен сессии или счётчики.
- `POST /auth/logout` требует CSRF и Origin, отзывает текущую сессию и возвращает
  204 с удалением cookie.
- `POST /auth/password/change` требует текущий пароль, новый пароль по локальной
  политике, CSRF и Origin. Текущая сессия заменяется, остальные отзываются,
  `must_change_password` снимается.

Сессия хранит в БД SHA-256 хеш 32-байтного CSPRNG-токена. Сырой токен не пишется
в аудит, JSON, исключения или логи. CSRF хранится аналогично. Idle-срок обновляется
только до абсолютного deadline. Просроченная или отозванная сессия отвечает 401.

Неизвестный логин, неверный пароль, disabled-пользователь и блокировка возвращают
одинаковые 401 `invalid_credentials`. Для каждого password login выполняется
Argon2id-проверка настоящего либо фиктивного хеша. Счётчики аккаунта и IP изменяются
в PostgreSQL через upsert и блокировку строк. Успешный вход сбрасывает только
account-счётчик. Ошибки записываются в `audit_events`.

При `must_change_password=true` будущие защищённые маршруты должны использовать
`require_password_change_completed`. A2 экспортирует `get_current_user`,
`require_role` и эту зависимость, но они пока не навешаны на маршруты заявок.

Для accounts задайте настройки в окружении контейнера. Секрет ключа hash scopes
не коммитьте.

```sh
AUTH_MODE=accounts
AUTH_LOGIN_KEY_HASH_SECRET='значение длиной не менее 32 байт'
AUTH_TRUSTED_ORIGINS='["http://localhost"]'
AUTH_COOKIE_SECURE=false
AUTH_DEV_ALLOW_INSECURE_COOKIE=true
```

Соберите и примените миграции в отдельной синтетической БД.

```sh
docker compose build api
docker compose up -d db api
docker compose exec -T api alembic upgrade head
docker compose exec -T -e RUN_POSTGRES_TESTS=1 api sh -lc \
  'env -u DOCS_ENABLED -u LIST_ENDPOINT_ENABLED -u ENABLE_API_DOCS \
  ENABLE_APPLICATION_LIST=true pytest -q --tb=short'
```

Для ручного сценария передайте настройки через `docker compose exec -e`. Пароль
считывается терминалом, не попадает в аргументы или историю shell.

```sh
export AUTH_MODE=accounts
export AUTH_LOGIN_KEY_HASH_SECRET='локальный секрет минимум 32 байта'
export AUTH_TRUSTED_ORIGINS='["http://localhost"]'
export AUTH_COOKIE_SECURE=false
export AUTH_DEV_ALLOW_INSECURE_COOKIE=true
docker compose up -d db api
docker compose exec -T api alembic upgrade head
docker compose exec -it \
  -e AUTH_MODE \
  -e AUTH_LOGIN_KEY_HASH_SECRET \
  -e AUTH_TRUSTED_ORIGINS \
  -e AUTH_COOKIE_SECURE \
  -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.create_admin
```

В текущем A2 frontend/nginx ещё не проксирует `/auth`, поэтому curl выполняется
внутри API-контейнера по `127.0.0.1:8000`. Cookie сохраняется в временном файле
с ограниченными правами. Значение пароля передаётся только в stdin
вспомогательного Python-процесса, а тело запроса не печатается.

```sh
docker compose exec -it api sh
COOKIE_JAR="$(mktemp)"
chmod 600 "$COOKIE_JAR"
LOGIN_PASSWORD="$(python3 -c 'from getpass import getpass; print(getpass("Пароль: "))')"
CSRF_JSON="$(curl --silent --show-error --cookie-jar "$COOKIE_JAR" \
  -H 'Origin: http://localhost' http://127.0.0.1:8000/auth/csrf)"
CSRF_TOKEN="$(printf '%s' "$CSRF_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])')"
LOGIN_JSON="$(printf '%s' "$LOGIN_PASSWORD" | python3 -c \
  'import json,sys; print(json.dumps({"login":"admin","password":sys.stdin.read()}))')"
printf '%s' "$LOGIN_JSON" | curl --silent --show-error --cookie "$COOKIE_JAR" --cookie-jar "$COOKIE_JAR" \
  -H 'Origin: http://localhost' -H "X-CSRF-Token: $CSRF_TOKEN" \
  -H 'Content-Type: application/json' --data-binary @- \
  http://127.0.0.1:8000/auth/login
curl --silent --show-error --cookie "$COOKIE_JAR" http://127.0.0.1:8000/auth/me
ME_JSON="$(curl --silent --show-error --cookie "$COOKIE_JAR" http://127.0.0.1:8000/auth/me)"
ME_CSRF="$(printf '%s' "$ME_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])')"
curl --silent --show-error --include --cookie "$COOKIE_JAR" \
  -H 'Origin: http://localhost' -H "X-CSRF-Token: $ME_CSRF" \
  -X POST http://127.0.0.1:8000/auth/logout
rm -f "$COOKIE_JAR"
unset LOGIN_PASSWORD LOGIN_JSON AUTH_LOGIN_KEY_HASH_SECRET AUTH_TRUSTED_ORIGINS
exit
```

Агент Docker не запускал. Локально без Docker проверены `ruff check`,
`ruff format --check`, полный pytest и HTTP unit-контракт. PostgreSQL-тесты A1/A2,
реальная миграция, блокировки, upsert, cookie в браузере и ручной curl требуют
запуска команд выше.
