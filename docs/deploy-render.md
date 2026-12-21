# Тестовый стенд на Render

Инструкция рассчитана на временный стенд с синтетическими данными. Результат анализа носит рекомендательный характер и требует проверки человеком. Файлы заявок и справочник не содержат клинической истины.

## Что публикуется

Render запускает один Docker-контейнер. Внутри контейнера работают один worker `uvicorn` на `127.0.0.1:8000` и один процесс nginx на `0.0.0.0:$PORT`. В образ попадает frontend из `frontend/`, backend, миграции и `data/reference/` с демо-справочником. `AI_MODE=template` оставляет только обычные зависимости backend. Пакет `ai-network` и GigaChat в этот образ не устанавливаются и не включаются.

Render обычно передаёт web-сервису `PORT`. В образе задано значение по умолчанию `10000`, которое совпадает с распространённым значением Render. Фактическое значение из панели всегда имеет приоритет. TLS терминируется на стороне Render, а локальный nginx передаёт `X-Forwarded-Proto` и `X-Forwarded-For` в uvicorn. Uvicorn доверяет forwarded-заголовкам только от локального nginx.

## Создание Web Service в панели

1. Создайте Web Service из репозитория и выберите ветку `deploy/render`.
2. Выберите среду `Docker`.
3. Укажите корень репозитория как Docker context и путь `Dockerfile` как Dockerfile path.
4. Выберите план `Free` и регион, в котором создана PostgreSQL.
5. Укажите health check path `/health`.
6. Не создавайте Blueprint и не добавляйте базу через Blueprint. PostgreSQL уже создана вручную.
7. В разделе Environment добавьте переменные из списка ниже. Значения вводятся только в панели Render.

### Переменные окружения

- `DATABASE_URL` или `POSTGRES_URL` — Internal Database URL из PostgreSQL Render. Приложение принимает `postgres://`, `postgresql://` и `postgresql+psycopg://`, приводит первые два варианта к `postgresql+psycopg://` и сохраняет параметры URL, включая `sslmode`.
- `WEB_USER` — имя Basic Auth пользователя.
- `WEB_PASSWORD` — пароль Basic Auth. Значение обязательно, контейнер откажется запускаться без него.
- `AUTH_MODE` — `basic`.
- `AI_MODE` — `template`.
- `BOOTSTRAP_DEMO_REFERENCE` — `true`, чтобы импортировать `data/reference/demo.json`, только если в БД нет активной версии справочника. Для повторного старта импорт пропускается.
- `PORT` — порт Render. Обычно его задаёт платформа автоматически, поэтому вручную задавать его не требуется.
- `DB_WAIT_TIMEOUT_SECONDS` — необязательное время ожидания БД перед миграциями.
- `AUTH_COOKIE_SECURE` — `true` для стенда с TLS.
- `AUTH_DEV_ALLOW_INSECURE_COOKIE` — `false`.
- `AUTH_SECURITY_HEADERS_PROFILE` — `production`, если приложение использует cookie-настройки production.
- `AUTH_TRUSTED_ORIGINS` — публичный HTTPS origin стенда, если этот параметр нужен текущему профилю backend.

Ключи GigaChat, `GIGACHAT_*`, `AI_MODE=network` и внешнюю AI-сеть для этого стенда не задавайте. `ALLOW_NO_AUTH=true` не используйте.

Internal Database URL работает только для сервисов в том же регионе и не требует выхода через публичный адрес. Для локальной проверки или сервиса в другом регионе используйте External Database URL и сверяйте требуемый SSL-параметр. Internal и External URL нельзя публиковать в логах или коммитах.

## Деплой и проверка

После сохранения переменных запустите первый deploy из панели и дождитесь успешной проверки `/health`. Затем проверьте следующее.

1. Откройте `/health` без учётных данных. Ожидается HTTP 200.
2. Откройте корень стенда. Ожидается запрос Basic Auth.
3. Введите `WEB_USER` и `WEB_PASSWORD` и откройте SPA.
4. Загрузите синтетическую книгу из `data/demo/`, например `correct.xlsx` или `two_diagnoses.xlsx`.
5. Откройте карточку результата и скачайте отчёт Excel.
6. Убедитесь, что в результате присутствует дисклеймер о рекомендательном характере, а демонстрационный справочник помечен как синтетический.

Бесплатный web-сервис засыпает после периода отсутствия трафика и при первом запросе просыпается примерно за минуту. Файловая система контейнера временная, поэтому важные данные хранятся только в PostgreSQL. Бесплатная база создана 21.12.2026, живёт 30 дней и не имеет резервных копий. Напомните себе пересоздать её до истечения срока. При переносе создайте новую БД, задайте новый Internal Database URL, выполните `alembic upgrade head`, затем включите `BOOTSTRAP_DEMO_REFERENCE=true` на один запуск или импортируйте справочник существующей командой `python -m app.scripts.import_reference data/reference/demo.json --activate`. Данные заявок переносите только отдельной согласованной процедурой с синтетическими данными.

Для отката выберите предыдущий успешный deploy или предыдущий commit ветки в панели Render. После отката проверьте миграции и `/health`. Миграции не откатывайте вручную через `reset`.

## Типичные проблемы

- **Неверный порт** — проверьте, что nginx слушает `$PORT`, а в панели health check указан `/health`.
- **Миграции не применились** — проверьте Internal Database URL, регион и доступность базы, затем посмотрите только сообщение о миграции в логах.
- **БД недоступна** — проверьте срок жизни бесплатной БД и отсутствие пробелов или кавычек в переменной URL.
- **502 после пробуждения** — подождите завершения холодного старта и проверьте `/health`. Если 502 сохраняется, проверьте состояние обоих процессов в deploy logs.
- **Нехватка памяти** — оставьте `AI_MODE=template`, не используйте `ai-network`, один worker uvicorn и один worker nginx.
- **401 на health check** — проверьте, что `/health` совпадает с указанным путём и в конфигурации есть `auth_basic off` для этого location.

## Не проверено и требует сверки с документацией Render

- Точное текущее значение `PORT`, длительность простоя до засыпания и время пробуждения. В образе есть безопасное значение по умолчанию `10000`, но переменная панели имеет приоритет.
- Актуальная продолжительность жизни бесплатной PostgreSQL, наличие или отсутствие резервных копий и правила удаления после окончания срока.
- Ограничение памяти около 512 МБ для выбранного региона и текущего типа Free.
- Точное требование совпадения регионов для Internal Database URL и список допустимых параметров SSL для конкретной базы.
- Текущие названия пунктов панели Render, доступность Docker Web Service на Free и поведение health check во время пробуждения.

## Локальная проверка без записи секретов в файлы

Команды ниже выполняйте в отдельном терминале. Используйте синтетические данные. Не помещайте секреты в `.env`, shell history или вывод отчёта.

```sh
read -r POSTGRES_DB
read -r POSTGRES_USER
read -r -s POSTGRES_PASSWORD
export POSTGRES_PASSWORD
read -r WEB_USER
read -r -s WEB_PASSWORD
export WEB_PASSWORD
export POSTGRES_DB POSTGRES_USER WEB_USER AUTH_MODE AI_MODE BOOTSTRAP_DEMO_REFERENCE
export AUTH_MODE=basic AI_MODE=template BOOTSTRAP_DEMO_REFERENCE=true
export WEB_USER

docker build --target template -t vrach-render:test .
```

Для запуска с PostgreSQL используйте существующий Compose только как локальную БД и не запускайте Docker автоматически от имени помощника. Вариант с временными переменными терминала выглядит так.

```sh
export POSTGRES_DB POSTGRES_USER
export WEB_PORT=18081
export ALLOW_NO_AUTH=false

docker compose up -d db
docker run --rm --name vrach-render-dbwait --network <compose-network> \
  -e POSTGRES_HOST=db -e POSTGRES_PORT=5432 -e POSTGRES_DB -e POSTGRES_USER -e POSTGRES_PASSWORD \
  -e WEB_USER -e WEB_PASSWORD -e AUTH_MODE -e AI_MODE \
  -e BOOTSTRAP_DEMO_REFERENCE -e PORT=10000 \
  -p 18081:10000 vrach-render:test
```

Имя сети `<compose-network>` и имена переменных задайте по фактическому выводу `docker compose config` или `docker network ls`. Если Compose запускает отдельный `api`, не поднимайте его одновременно с Render-образом на том же порту. Контейнер должен получить `DATABASE_URL` с адресом `db` внутри Compose, либо эквивалентные `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`.

В другом терминале проверьте endpoints и память.

```sh
curl -i http://127.0.0.1:18081/health
curl -i http://127.0.0.1:18081/applications
curl -i -u "$WEB_USER:$WEB_PASSWORD" http://127.0.0.1:18081/
curl -sS -u "$WEB_USER:$WEB_PASSWORD" -F file=@data/demo/correct.xlsx http://127.0.0.1:18081/applications
curl -sS -u "$WEB_USER:$WEB_PASSWORD" -o report.xlsx http://127.0.0.1:18081/applications/<id>/report.xlsx
docker stats --no-stream vrach-render-dbwait
docker image inspect vrach-render:test --format '{{.Size}}'
```

Ожидается `/health` 200 без пароля, API без пароля 401, успешный Basic Auth 200, загрузка с JSON-карточкой и скачивание `.xlsx`. После проверки остановите контейнер и удалите только созданные ресурсы.

```sh
docker stop vrach-render-dbwait
docker rm vrach-render-dbwait
docker compose down
```

Пришлите вывод `git status --short`, `docker build` с итоговыми строками, `curl` только со статусами без заголовков cookie, `docker stats --no-stream` и размер образа. Не присылайте значения паролей, URL базы, cookies или токены.
