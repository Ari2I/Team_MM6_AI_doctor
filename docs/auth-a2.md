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

Все команды `docker compose` выполняйте в корне репозитория, где находится
`docker-compose.yml`. Соберите и примените миграции в отдельной синтетической БД.

```sh
docker compose build api
docker compose up -d db api
docker compose exec -T api alembic upgrade head
docker compose exec -T -e RUN_POSTGRES_TESTS=1 api sh -lc \
  'env -u DOCS_ENABLED -u LIST_ENDPOINT_ENABLED -u ENABLE_API_DOCS \
  ENABLE_APPLICATION_LIST=true pytest -q --tb=short'
```

Для ручного сценария используйте уже созданного администратора. Если его ещё
нет, выполните `docker compose exec -it api python -m app.scripts.create_admin`.

Основной Compose пока не передаёт AUTH-настройки процессу API. Запустите
отдельный процесс Uvicorn в API-контейнере на локальном порту 8001. Он получит
согласованные переменные через `docker compose exec -e`, а работающий API на
порту 8000 сохранит свой профиль. Используйте синтетическую БД.

```sh
export AUTH_MODE=accounts
export AUTH_LOGIN_KEY_HASH_SECRET="$(python3 -c 'from getpass import getpass; print(getpass("Локальный AUTH-ключ: "))')"
export AUTH_TRUSTED_ORIGINS='["http://localhost"]'
export AUTH_COOKIE_SECURE=false
export AUTH_DEV_ALLOW_INSECURE_COOKIE=true
docker compose exec -it \
  -e AUTH_MODE \
  -e AUTH_LOGIN_KEY_HASH_SECRET \
  -e AUTH_TRUSTED_ORIGINS \
  -e AUTH_COOKIE_SECURE \
  -e AUTH_DEV_ALLOW_INSECURE_COOKIE \
  api python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-proxy-headers
```

Оставьте Uvicorn запущенным в первом терминале. Во втором терминале перейдите
в тот же корень репозитория. Порт 8001 доступен внутри контейнера по loopback,
проверка через браузер хоста не предусмотрена. Убедитесь, что API отвечает:

```sh
docker compose exec -T api curl --noproxy '*' --fail --silent --show-error \
  --max-time 5 http://127.0.0.1:8001/health
```

Затем запустите проверку одной командой `docker compose exec`. После пересборки
образа в нём доступен `curl`. Python управляет последовательностью запросов и хранит
cookies и CSRF во временном каталоге с закрытыми правами. Пароль вводится через
`getpass` и передаётся curl через stdin. На экран выводятся только HTTP-статусы.

```sh
docker compose exec -it api python3 -c '
import json
import subprocess
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory(prefix="auth-check-") as directory:
    root = Path(directory)
    cookie = root / "cookies.txt"
    cookie.touch(mode=0o600)
    body = root / "response.json"
    headers = root / "headers.txt"

    def request(method, path, expected, *, csrf=None, payload=None):
        headers.write_text("Origin: http://localhost\n", encoding="utf-8")
        with headers.open("a", encoding="utf-8") as stream:
            if csrf is not None:
                stream.write("X-CSRF-Token: " + csrf + "\n")
            if payload is not None:
                stream.write("Content-Type: application/json\n")
        command = [
            "curl", "--silent", "--show-error", "--max-time", "15",
            "--noproxy", "*", "--cookie", str(cookie),
            "--cookie-jar", str(cookie), "--header", "@" + str(headers),
            "--request", method, "--output", str(body),
            "--write-out", "%{http_code}", "http://127.0.0.1:8001" + path,
        ]
        data = None
        if payload is not None:
            command += ["--data-binary", "@-"]
            data = json.dumps(payload).encode()
        result = subprocess.run(command, input=data, capture_output=True)
        if result.returncode:
            raise SystemExit("curl: ошибка соединения, код " + str(result.returncode))
        status = int(result.stdout)
        print(method, path, status)
        if status != expected:
            raise SystemExit("Ожидался статус " + str(expected))
        return json.loads(body.read_bytes()) if status == 200 else None

    csrf = request("GET", "/auth/csrf", 200)["csrf_token"]
    login = input("Логин: ")
    request("POST", "/auth/login", 200, csrf=csrf,
            payload={"login": login, "password": getpass("Пароль: ")})
    csrf = request("GET", "/auth/me", 200)["csrf_token"]
    request("POST", "/auth/logout", 204, csrf=csrf)
    request("GET", "/auth/me", 401)
'
```

Ожидаемые статусы `200, 200, 200, 204, 401`. После проверки остановите отдельный
Uvicorn через Ctrl+C в первом терминале.

Агент Docker не запускал. Локально без Docker проверены `ruff check`,
`ruff format --check`, полный pytest и HTTP unit-контракт. PostgreSQL-тесты A1/A2,
реальная миграция, блокировки, upsert, cookie в браузере и ручная HTTP-проверка требуют
запуска команд выше.
