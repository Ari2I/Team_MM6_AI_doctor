# A1: модель данных и локальный CLI

Основание: текущий ADR 0001 утверждён пользователем; схема ADR имеет приоритет
над прежним перечнем имён в задаче. HTTP-вход, authorization/ownership,
frontend, nginx и переключение рабочего deployment на accounts в A1 не входят.
`AUTH_MODE=accounts` в новых настройках сам по себе не защищает существующие API.

## Принятый профиль

- `users`, `user_sessions`, `auth_pre_sessions`, `auth_throttles`, `audit_events`;
  `applications.created_by` nullable FK RESTRICT и индекс владельца/времени/UUID.
  Счётчики только в `auth_throttles`, отдельная `login_attempts` не нужна.
- Логин ASCII `[a-z0-9._-]`, 3–64 символа, канонизация в нижний регистр в сервисе;
  БД отвергает неканонические значения и имеет UNIQUE lower(login).
- Пароль 15–128 символов, без обрезки, trim и требований к классам. Argon2id:
  19456 KiB, time_cost=2, parallelism=1, salt 16 байт, hash 32 байта. PHC хранится
  только в `users.password_hash`. Успешная проверка возвращает replacement_hash,
  если изменились параметры; будущий login-сервис должен сохранить его транзакционно.
- Временный пароль CSPRNG (обычно 32 ASCII-символа), 24 часа,
  `must_change_password=true`. Генерация и однократный вывод CLI подтверждены
  отдельно от первоначального предложения ADR о ручном вводе временного пароля.
  Bootstrap-пароль всегда вводится getpass дважды, без argv и environment.
- Сессия: idle 30 минут, абсолютный срок 12 часов. Окно ошибок 15 минут,
  лимиты аккаунта/IP 5/50, блокировка 15 минут. Здесь созданы настройки и схема,
  механика входа, throttling, CSRF и выдачи сессий будет реализована следующим шагом.
- Хранение аудита 365 дней; автоматической очистки нет. RANGE partitioning
  подготовлен с default partition; создание периодических partitions, legal hold,
  экспорт и retention-процесс требуют отдельной реализации. PK `(occurred_at,id)`.
  UPDATE/DELETE запрещены ORM и DB triggers, TRUNCATE запрещён DB triggers также
  на default partition. Новые partitions должны получать собственный TRUNCATE trigger.
- CLI actor: `actor_user_id=NULL`, `details.origin="cli"`, версия `cli.1`, строго
  типизированные reason-коды. Активация записывает `account.unlocked` с reason
  `activation` (без сброса account/IP throttles). Отключение — `account.disabled`,
  создание — `account.created`, сброс — `password.reset_completed`.
- Все CLI-изменения и успешный audit атомарны. Отказы пишутся отдельной транзакцией.
  При недоступном аудите успешное изменение запрещено. Секретов в details нет.
  Каждый writer A1 до чтения берёт `SHARE ROW EXCLUSIVE` на users: защита bootstrap
  и последнего активного admin от гонок. Будущие account-writers должны использовать
  ту же блокировку. Физическое удаление users запрещено отдельным DB trigger.

Политика списка и происхождение: [app/resources/auth/README.md](../app/resources/auth/README.md).
Файл включён в Python package и Docker image, сетевых запросов при проверке нет.
Проверка существующего хеша не зависит от доступности списка.

`AuthSettings` читает только переменные процесса, без `.env`. Значения в
`.env.example` — образец; Compose A1 новые AUTH-настройки автоматически не передаёт.
Для CLI-переопределений используйте `docker compose exec -e AUTH_...`; для нового
deployment нужен отдельный явный environment-профиль. Production cookie по умолчанию
Secure; insecure допускается только с явным `AUTH_DEV_ALLOW_INSECURE_COOKIE=true`.
Профиль `AUTH_SECURITY_HEADERS_PROFILE=production` запрещает insecure/test-настройки;
сами HTTP security headers будут подключаться отдельным шагом.
Тестовый Argon2-профиль требует `AUTH_HASHING_PROFILE=test`, использует отдельные
`AUTH_TEST_ARGON2_*` и запрещён настройками при `AUTH_MODE=accounts`.

## Локальная проверка без Docker и без чтения .env

```sh
.venv/bin/python scripts/check_auth_a1_local.py
```

Скрипт создаёт временную копию без .env*, certs, скрытых служебных каталогов,
symlinks, .local, .git, .venv и node_modules (безопасная .env.example сохраняется).
Дочерние процессы получают только синтетическое окружение, без реальных ключей.
Запускаются `ruff check app tests alembic scripts`,
`ruff format --check app tests alembic scripts`, `pytest -q --tb=short`.
RUN_POSTGRES_TESTS=0: пропуски не являются проверкой PostgreSQL.

Проверено агентом без Docker: ruff check и ruff format --check прошли;
полный pytest — 613 passed, 144 skipped, одно предупреждение Starlette/httpx.
Все 40 новых PostgreSQL-проверок (включая параметризации) пропущены;
реальное применение/откат миграции, триггеры, права и DB-транзакции CLI
до запуска команд ниже не подтверждены. Unit-проверки новых паролей/CLI:
37 passed. Исходные тесты не переписывались.

## Команды Docker для оператора

Эти команды агент не запускал. Используйте отдельную БД с синтетическими данными.
Сначала пересоберите API с новой зависимостью argon2-cffi:

```sh
docker compose build api
docker compose up -d db api
docker compose exec -T api alembic upgrade head
```

Проверка downgrade **до CLI и появления аудита**, затем повторный upgrade:

```sh
docker compose exec -T api alembic downgrade e1f2a3b4c5d6
docker compose exec -T api alembic upgrade head
```

При непустом audit_events downgrade намеренно отказывает: ADR запрещает удалять
аудит без экспорта и решения оператора. Не отключать триггеры ради отката.
Автоматический roundtrip и отказ отката с аудитом проверяются в случайных
тестовых схемах PostgreSQL, существующие заявки не удаляются.

Все тесты с PostgreSQL в контейнере:

```sh
docker compose exec -T -e RUN_POSTGRES_TESTS=1 api pytest -q --tb=short
```

Отдельно только новые DB-тесты A1:

```sh
docker compose exec -T -e RUN_POSTGRES_TESTS=1 api pytest -q --tb=short tests/test_auth_schema_postgres.py tests/test_account_admin_postgres.py tests/test_auth_permissions_postgres.py tests/test_auth_concurrency_postgres.py
```

Они проверяют полный upgrade цепочки, nullable legacy owner, FK/CHECK/UNIQUE,
session hash/сроки, append-only родителя и partition, downgrade, реальные
транзакции CLI и отказ при недоступном аудите, гонки bootstrap/last-admin и права.
Тест ролей требует CREATEROLE (иначе явный skip); используемые случайные роли
откатываются транзакцией. Конкурентный тест создаёт отдельную случайную схему,
фиксирует её для двух соединений и удаляет только эту схему в teardown.

Создание первого администратора:

```sh
docker compose exec -it api python -m app.scripts.create_admin
```

Логин запрашивается интерактивно; пароль — дважды через getpass.
Повторный bootstrap отказывает при наличии любого admin, включая неактивного.
Явное добавление резервного admin без сброса существующего:

```sh
docker compose exec -it api python -m app.scripts.create_admin backup.admin --allow-existing-admin
docker compose exec -it api python -m app.scripts.user_admin create demo.secretary
```

CLI печатает UUID пользователя и однократно временный пароль. Для следующих
команд замените значение ACCOUNT_ID на полученный UUID (это не секрет):

```sh
ACCOUNT_ID='UUID_ИЗ_КОМАНДЫ_CREATE'
docker compose exec -it api python -m app.scripts.user_admin deactivate "$ACCOUNT_ID"
docker compose exec -it api python -m app.scripts.user_admin activate "$ACCOUNT_ID"
docker compose exec -it api python -m app.scripts.user_admin reset-password "$ACCOUNT_ID"
```

Bootstrap и CLI сейчас запускаются оператором с текущей migration-role. Они не
дают права читать медицинское содержимое через будущие accounts-эндпоинты.

## Разделение ролей БД

Текущий Compose использует одну учётную запись БД. Триггеры действуют уже сейчас,
но owner/superuser способен их отключить: до перехода на отдельную runtime-role
нельзя заявлять полную гарантию прав из ADR. A1 не меняет Compose credentials.

Подготовить две групповые роли NOLOGIN (однократно, выполняет оператор):

```sh
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
CREATE ROLE vrach_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE vrach_audit_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
SQL
```

Назначить права скриптом, запущенным от владельца миграций:

```sh
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v runtime_role=vrach_runtime -v audit_reader_role=vrach_audit_reader' < scripts/auth_db_permissions.sql
```

Runtime не получает SELECT аудита, UPDATE/DELETE/TRUNCATE, владение или прямой
доступ к partition; INSERT разрешён только без id/occurred_at. Reader получает
только SELECT родительской таблицы. Будущий AuditWriter runtime должен выполнять
INSERT без RETURNING: PostgreSQL требует SELECT для RETURNING, который runtime
намеренно не выдан. CLI пишет ORM-события с RETURNING через migration-role.

Скрипт даёт права только на новые auth-таблицы, не меняет доступ к существующим
заявкам. Provisioning отдельных LOGIN/секретов, права на остальные таблицы,
audit-reader connection и переключение runtime credentials — отдельный этап
deployment. Не выдавайте runtime членство в migration-role или audit-reader.
