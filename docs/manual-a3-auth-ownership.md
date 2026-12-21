# Ручная проверка A3

Инструкция проверяет авторизацию `accounts`, владение заявками, карантин старых
заявок и аудит. Используйте отдельную синтетическую PostgreSQL-базу. Docker в
этой инструкции запускается оператором вручную.

Пароли не передаются в аргументах команд и не сохраняются в файлах. Все команды
выполняйте из каталога репозитория `/Users/ysl11/Proekt_Prac_2`.

## 1. Подготовка

В первом терминале перейдите в `ROOT` и подготовьте локальные значения. Не
вписывайте ключ и пароли в командную строку.

```sh
cd /Users/ysl11/Proekt_Prac_2
read -r -s AUTH_KEY
export AUTH_KEY
export AUTH_MODE=accounts
export AUTH_TRUSTED_ORIGINS='["http://localhost"]'
export AUTH_COOKIE_SECURE=false
export AUTH_DEV_ALLOW_INSECURE_COOKIE=true
```

Соберите API, поднимите базу и примените миграции.

```sh
docker compose build api
docker compose up -d db api
docker compose exec -T api alembic upgrade head
```

Создайте первого администратора. Пароль вводится интерактивно и показывается
только во время ввода.

```sh
docker compose exec -it \
  -e AUTH_MODE \
  -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS \
  -e AUTH_COOKIE_SECURE \
  -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.create_admin
```

Оставьте API-процесс из следующей команды запущенным во втором терминале.

```sh
docker compose exec -it \
  -e AUTH_MODE \
  -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS \
  -e AUTH_COOKIE_SECURE \
  -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-proxy-headers
```

Проверка health выполняется в третьем терминале.

```sh
docker compose exec -T api curl --noproxy '*' --fail --silent --show-error \
  http://127.0.0.1:8001/health
```

## 2. Создание двух секретарей

Создайте двух пользователей. Команда выводит временный пароль один раз. Запишите
его только в защищённом операторском хранилище.

```sh
docker compose exec -it \
  -e AUTH_MODE \
  -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS \
  -e AUTH_COOKIE_SECURE \
  -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.user_admin create secretary_a --role secretary

docker compose exec -it \
  -e AUTH_MODE \
  -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS \
  -e AUTH_COOKIE_SECURE \
  -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.user_admin create secretary_b --role secretary
```

Запросите UUID пользователей без вывода паролей и сохраните их в переменные.

```sh
read -r SECRETARY_A_ID
read -r SECRETARY_B_ID
```

UUID можно взять из сообщения `Пользователь создан. ID: ...` от CLI или проверить
только безопасные поля через SQL.

```sh
docker compose exec -T db sh -lc \
  'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT id, login, role, is_active, must_change_password FROM users ORDER BY login"'
```

## 3. Вспомогательный сценарий login и загрузки

Терминал с Uvicorn оставьте работать. Откройте ещё один терминал на хосте и
зайдите в контейнер `api`. Порт `8001` слушает loopback внутри контейнера, поэтому
команды `curl` из обычного терминала хоста к нему не подключатся.

```sh
cd /Users/ysl11/Proekt_Prac_2
docker compose exec -it api sh
```

Уже внутри контейнера создайте функцию, которая хранит cookie и CSRF в приватном
временном каталоге. Пароль вводится через `read -r -s`, а не передаётся в argv.

```sh
AUTH_TMP="$(mktemp -d)"
chmod 700 "$AUTH_TMP"
export AUTH_TMP_A="$AUTH_TMP"
touch "$AUTH_TMP/cookies" "$AUTH_TMP/body"
chmod 600 "$AUTH_TMP/cookies" "$AUTH_TMP/body"

auth_csrf() {
  curl --silent --show-error --noproxy '*' \
    --cookie "$AUTH_TMP/cookies" --cookie-jar "$AUTH_TMP/cookies" \
    -H 'Origin: http://localhost' \
    http://127.0.0.1:8001/auth/csrf
}

auth_login() {
  local login="$1" password csrf
  read -r -s password
  csrf="$(auth_csrf | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])')"
  curl --silent --show-error --noproxy '*' \
    --cookie "$AUTH_TMP/cookies" --cookie-jar "$AUTH_TMP/cookies" \
    -H 'Origin: http://localhost' -H "X-CSRF-Token: $csrf" \
    -H 'Content-Type: application/json' \
    --data-binary @- http://127.0.0.1:8001/auth/login \
    < <(printf '%s' "$password" | python3 -c \
      'import json,sys; print(json.dumps({"login":sys.argv[1],"password":sys.stdin.read()}))' "$login")
}

auth_me() {
  curl --silent --show-error --noproxy '*' \
    --cookie "$AUTH_TMP/cookies" --cookie-jar "$AUTH_TMP/cookies" \
    http://127.0.0.1:8001/auth/me
}
```

Оставьте эту shell-сессию внутри контейнера для разделов 4 и 5, где используются
`curl` к `127.0.0.1:8001`. Команды, начинающиеся с `docker compose`, выполняйте
в отдельном терминале хоста из `/Users/ysl11/Proekt_Prac_2`.

Для секретаря A выполните `printf '%s' 'пароль' | auth_login secretary_a` только
если пароль уже находится в защищённом вводе. Предпочтительно вводить его вручную.
После входа сохраните CSRF из `/auth/me`.

```sh
auth_login secretary_a
CSRF_A="$(auth_me | tee "$AUTH_TMP/me-a.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])')"
```

Для B создайте отдельный каталог и повторите вход, чтобы сессии не смешивались.

```sh
AUTH_TMP_B="$(mktemp -d)"
chmod 700 "$AUTH_TMP_B"
touch "$AUTH_TMP_B/cookies"
chmod 600 "$AUTH_TMP_B/cookies"
AUTH_TMP="$AUTH_TMP_B"
auth_login secretary_b
CSRF_B="$(auth_me | tee "$AUTH_TMP_B/me-b.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])')"
AUTH_TMP="$AUTH_TMP_A"
```

## 4. Проверка порядка защиты POST

Подмените в тестовой среде `parse_excel` или поставьте breakpoint на начало
`create_application`. Отправьте upload без cookie и без CSRF.

```sh
curl --silent --show-error --noproxy '*' -o "$AUTH_TMP/no-session.json" \
  -w '%{http_code}\n' -F 'file=@tests/data/sample_ok.xlsx' \
  http://127.0.0.1:8001/applications
```

Ожидается `401`. Вызов парсера и анализа не должен произойти. В accounts также
проверьте, что запрос без CSRF не доходит до чтения multipart-тела на защищённом
маршруте.

## 5. Изоляция заявок секретарей

В сессии A загрузите заявку.

```sh
curl --silent --show-error --noproxy '*' \
  --cookie "$AUTH_TMP/cookies" --cookie-jar "$AUTH_TMP/cookies" \
  -H "X-CSRF-Token: $CSRF_A" \
  -F 'file=@tests/data/sample_ok.xlsx;filename=synthetic-a.xlsx' \
  http://127.0.0.1:8001/applications > "$AUTH_TMP/application-a.json"

APPLICATION_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["application"]["id"])' "$AUTH_TMP/application-a.json")"
```

Проверьте в сессии A карточку, AI-отчёт и Excel. Ожидается `200` для доступных
результатов или `409 report_not_ready` для ещё неготового результата.

В сессии B запросите тот же UUID и заведомо несуществующий UUID. Оба ответа должны
быть одинаковыми `404` с кодом `not_found` и сообщением «Заявка не найдена.».

```sh
curl --silent --show-error --noproxy '*' --cookie "$AUTH_TMP_B/cookies" \
  "http://127.0.0.1:8001/applications/$APPLICATION_ID"
curl --silent --show-error --noproxy '*' --cookie "$AUTH_TMP_B/cookies" \
  http://127.0.0.1:8001/applications/00000000-0000-0000-0000-000000000000
curl --silent --show-error --noproxy '*' --cookie "$AUTH_TMP_B/cookies" \
  "http://127.0.0.1:8001/applications/$APPLICATION_ID/ai-report"
curl --silent --show-error --noproxy '*' --cookie "$AUTH_TMP_B/cookies" \
  "http://127.0.0.1:8001/applications/$APPLICATION_ID/report.xlsx" \
  -o "$AUTH_TMP/foreign.xlsx" -w '%{http_code}\n'
```

Администратор также должен получить `404` на три content-URL. Список в accounts
для A и B должен содержать только их собственные заявки, с сортировкой по
`created_at DESC, id DESC`.

```sh
curl --silent --show-error --noproxy '*' --cookie "$AUTH_TMP_A/cookies" \
  'http://127.0.0.1:8001/applications?limit=20&offset=0'
```

## 6. `must_change_password`, деактивация и отзыв сессии

Сбросьте пароль секретаря A через CLI. Временный пароль не передавайте в argv.

```sh
docker compose exec -it \
  -e AUTH_MODE -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS -e AUTH_COOKIE_SECURE -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.user_admin reset-password "$SECRETARY_A_ID"
```

Старая сессия A должна получать `401`, а новая сессия до смены временного пароля
должна получать `403 must_change_password` на заявках. После смены пароля через
`POST /auth/password/change` доступ восстанавливается, а старые сессии отозваны.

Деактивируйте A и проверьте, что уже открытая сессия не отдаёт карточку, AI-отчёт
или Excel. Ожидается `401`.

## 7. Карантин старой заявки и CLI assignment

Для тестовой базы выберите заявку и временно снимите владельца.

```sh
docker compose exec -T db sh -lc \
  'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "UPDATE applications SET created_by = NULL WHERE id = '\''$APPLICATION_ID'\''"'
```

Секретарь A, B и admin должны получать `404` на карточку, AI-отчёт и Excel. Список
не должен показывать эту заявку.

Инвентаризация CLI выводит только счётчики.

```sh
docker compose exec -T \
  -e AUTH_MODE -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS -e AUTH_COOKIE_SECURE -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.legacy_ownership inventory
```

Назначьте ровно одну заявку и проверьте `ownership.assigned`.

```sh
docker compose exec -T \
  -e AUTH_MODE -e AUTH_LOGIN_KEY_HASH_SECRET="$AUTH_KEY" \
  -e AUTH_TRUSTED_ORIGINS -e AUTH_COOKIE_SECURE -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m app.scripts.legacy_ownership assign \
  --application-id "$APPLICATION_ID" \
  --user-id "$SECRETARY_A_ID" \
  --reason-code registry_review
```

После назначения только A получает заявку. Повторный `assign` для той же заявки
должен завершиться ошибкой и не менять владельца.

## 8. Проверка аудита и защиты журнала

Проверяйте только безопасные поля и счётчики. Медицинские данные, имена файлов,
пароли, cookie и user-agent в вывод не включайте.

```sh
docker compose exec -T db sh -lc \
  'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT action, outcome, count(*) FROM audit_events GROUP BY action, outcome ORDER BY action, outcome"'

docker compose exec -T db sh -lc \
  'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT action, details ? '\''schema_version'\'', details ? '\''origin'\'' FROM audit_events ORDER BY occurred_at DESC LIMIT 20"'
```

Для отказов переберите один UUID 25 раз и убедитесь, что число `access.denied`
для субъекта ограничено, а журнал не растёт без ограничения.

```sh
for _ in $(seq 1 25); do
  curl --silent --output /dev/null --write-out '%{http_code}\n' \
    --cookie "$AUTH_TMP_B/cookies" \
    "http://127.0.0.1:8001/applications/$APPLICATION_ID"
done
```

## 9. Проверка отсутствия canary-строк

Используйте синтетические маркеры, например `CANARY_DIAGNOSIS_01` и
`CANARY_FILE_01.xlsx`, только в тестовой заявке. После запроса проверьте сохранённый
JSON аудита и логи API. Эти строки не должны встречаться в `details`, stdout или
логах. Не публикуйте результаты grep, если они содержат содержимое заявки.

## 10. Проверка basic и downgrade

В отдельном процессе без `AUTH_MODE=accounts` проверьте, что существующие basic
тесты заявок работают прежним образом, а `/auth/*` остаётся недоступным.

Перед downgrade сохраните аудит в JSONL:

```sh
docker compose exec -T db sh -lc \
  'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c \
  "SELECT row_to_json(a) FROM audit_events a ORDER BY occurred_at, id"' \
  > audit_events.jsonl
```

Если `audit_events` непустой, команда ниже должна завершиться с сообщением
`Audit requires export and operator decision before downgrade`. Это штатная защита.
Не отключайте триггеры и не удаляйте аудит вручную. Для disposable-базы после
согласованного решения оператора проще удалить volume, поднять чистую БД и снова
выполнить `alembic upgrade head`.

## 11. Автоматические проверки после ручного сценария

```sh
docker compose exec -T api ruff check app tests alembic scripts
docker compose exec -T api ruff format --check app tests alembic scripts
docker compose exec -T -e RUN_POSTGRES_TESTS=1 api pytest -q --tb=short
```

Остановите временный Uvicorn через Ctrl+C. В рабочем дереве не должны появиться
файлы с паролями, cookie, токенами или экспортом аудита.
