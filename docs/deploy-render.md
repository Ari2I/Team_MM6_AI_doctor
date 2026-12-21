# Тестовый стенд на Render

Инструкция рассчитана на временный стенд с синтетическими данными. Результат анализа носит рекомендательный характер и требует проверки человеком. Файлы заявок и справочник не содержат клинической истины.

## Что публикуется

Render запускает один Docker-контейнер. Внутри контейнера работают один worker `uvicorn` на `127.0.0.1:8000` и один процесс nginx на `0.0.0.0:$PORT`. В образ попадают frontend в режиме `accounts`, backend, миграции и библиотека `ai/src` с optional-зависимостями `ai-network`. `AI_MODE=network` вызывает GigaChat, EmbeddingsGigaR, ГРЛС и рубрикатор клинических рекомендаций Минздрава через существующий сетевой фасад. Во внешнюю модель передаётся только разрешённый деперсонифицированный минимум, файлы заявок не отправляются.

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

- `DATABASE_URL` или `POSTGRES_URL` — Internal Database URL из PostgreSQL Render.
- `AUTH_MODE` — `accounts`.
- `AUTH_LOGIN_KEY_HASH_SECRET` — случайная секретная строка не короче 32 байт.
- `AUTH_TRUSTED_ORIGINS` — JSON-массив с публичным HTTPS origin сервиса Render, например `["https://<service>.onrender.com"]`.
- `AUTH_COOKIE_SECURE` — `true`.
- `AUTH_DEV_ALLOW_INSECURE_COOKIE` — `false`.
- `AUTH_SECURITY_HEADERS_PROFILE` — `production`.
- `AI_MODE` — `network`.
- `AI_USE_BACKEND_REFERENCE` — `false`, чтобы анализ использовал сетевой фасад и официальные источники.
- `AI_APPLICATION_TIMEOUT_SECONDS` — `240`.
- `AI_BACKEND_REVISION` — полный 40-символьный SHA backend-коммита.
- `AI_LIBRARY_REVISION` — полный 40-символьный SHA последнего коммита в `ai/src`.
- `RAG_DATA_DIR` — `/var/lib/vrach/rag`. Каталог временный, но нужен для кэша ГРЛС, клинических источников и эмбеддингов во время работы контейнера.
- `GIGACHAT_CREDENTIALS` или `GIGACHAT_ACCESS_TOKEN` — один способ авторизации для генерации GigaChat.
- `GIGACHAT_SCOPE` — подтверждённый scope доступа, обычно `GIGACHAT_API_B2B` или `GIGACHAT_API_CORP`.
- `GIGACHAT_MODEL` — модель, доступная для выданного scope, например `GigaChat-2`.
- `GIGACHAT_EMBEDDING_CREDENTIALS` или `GIGACHAT_EMBEDDING_ACCESS_TOKEN` — отдельный или разрешённый тем же доступом способ авторизации для embeddings.
- `GIGACHAT_EMBEDDING_SCOPE` — корпоративный scope `GIGACHAT_API_B2B` или `GIGACHAT_API_CORP`.
- `GIGACHAT_EMBEDDING_MODEL` — `EmbeddingsGigaR`, если это имя доступно в проекте.
- `GIGACHAT_CA_BUNDLE_FILE` — путь к Secret File с CA bundle, например `/etc/ssl/certs/gigachat-ca.pem`.
- `BOOTSTRAP_DEMO_REFERENCE` — `false` для сетевого режима. Сетевой фасад использует источники Минздрава и не подменяется демонстрационным backend-справочником.
- `DB_WAIT_TIMEOUT_SECONDS` — `60`.
- `API_STARTUP_TIMEOUT_SECONDS` — `60`, время ожидания готовности uvicorn до запуска nginx.
- `BOOTSTRAP_ADMIN_LOGIN` — временный логин первого администратора. Удалите переменную после успешного deploy.
- `BOOTSTRAP_ADMIN_PASSWORD` — временный пароль первого администратора. Удалите переменную после успешного deploy.

Не задавайте `WEB_USER`, `WEB_PASSWORD`, `ALLOW_NO_AUTH` или значения секретов `GIGACHAT_*` через обычный текстовый файл или Git. Секреты вводите в защищённых полях Render. `PORT` Render задаёт автоматически.

Internal Database URL работает только для сервисов в том же регионе и не требует выхода через публичный адрес. Для локальной проверки или сервиса в другом регионе используйте External Database URL и сверяйте требуемый SSL-параметр. Internal и External URL нельзя публиковать в логах или коммитах.

## Деплой и проверка

После сохранения переменных запустите первый deploy из панели и дождитесь успешной проверки `/health`. Затем проверьте следующее.

1. Откройте `/health` без учётных данных. Ожидается HTTP 200.
2. Откройте корень стенда. Ожидается форма входа приложения.
3. Войдите пользователем, созданным после миграций, и откройте SPA.
4. Загрузите сетевую синтетическую книгу из `data/demo/`, например `network_single.xlsx` или `network_two.xlsx`. Старые `correct.xlsx`, `two_diagnoses.xlsx`, `typo.xlsx` и `unknown.xlsx` относятся к legacy-формату с одним листом.
5. Откройте карточку результата и скачайте отчёт Excel.
6. Убедитесь, что в результате присутствует дисклеймер о рекомендательном характере, а в AI-отчёте видны источники ГРЛС/Минздрава, цитаты, версия редакции и сведения об embeddings.

Бесплатный web-сервис засыпает после периода отсутствия трафика и при первом запросе просыпается примерно за минуту. Файловая система контейнера временная, поэтому важные данные хранятся только в PostgreSQL. Бесплатная база создана 21.12.2026, живёт 30 дней и не имеет резервных копий. Напомните себе пересоздать её до истечения срока. При переносе создайте новую БД, задайте новый Internal Database URL, выполните `alembic upgrade head`, затем включите `BOOTSTRAP_DEMO_REFERENCE=true` на один запуск или импортируйте справочник существующей командой `python -m app.scripts.import_reference data/reference/demo.json --activate`. Данные заявок переносите только отдельной согласованной процедурой с синтетическими данными.

Для отката выберите предыдущий успешный deploy или предыдущий commit ветки в панели Render. После отката проверьте миграции и `/health`. Миграции не откатывайте вручную через `reset`.

## Типичные проблемы

- **Неверный порт** — проверьте, что nginx слушает `$PORT`, а в панели health check указан `/health`.
- **Миграции не применились** — проверьте Internal Database URL, регион и доступность базы, затем посмотрите только сообщение о миграции в логах.
- **БД недоступна** — проверьте срок жизни бесплатной БД и отсутствие пробелов или кавычек в переменной URL.
- **502 после пробуждения** — подождите завершения холодного старта и проверьте `/health`. Если 502 сохраняется, проверьте состояние обоих процессов в deploy logs.
- **Нехватка памяти** — сетевой режим тяжелее template. Оставьте один worker uvicorn, один worker nginx и увеличьте тайм-ауты только при необходимости.
- **401 на health check** — проверьте, что `/health` совпадает с указанным путём и в конфигурации есть `auth_basic off` для этого location.
- **Форма входа не открывается** — проверьте `AUTH_MODE=accounts`, `AUTH_TRUSTED_ORIGINS` с точным HTTPS origin и создание первого пользователя.
- **ИИ возвращает AI_UNAVAILABLE** — проверьте оба GigaChat-доступа, scope, CA Secret File, SHA ревизий и наличие доступа к ГРЛС/Минздраву.

## Не проверено и требует сверки с документацией Render

- Точное текущее значение `PORT`, длительность простоя до засыпания и время пробуждения. В образе есть безопасное значение по умолчанию `10000`, но переменная панели имеет приоритет.
- Актуальная продолжительность жизни бесплатной PostgreSQL, наличие или отсутствие резервных копий и правила удаления после окончания срока.
- Ограничение памяти около 512 МБ для выбранного региона и текущего типа Free.
- Точное требование совпадения регионов для Internal Database URL и список допустимых параметров SSL для конкретной базы.
- Текущие названия пунктов панели Render, доступность Docker Web Service на Free и поведение health check во время пробуждения.

## Первый пользователь accounts

На Free-плане Render Shell может быть недоступен. Для первого deploy временно задайте `BOOTSTRAP_ADMIN_LOGIN` и `BOOTSTRAP_ADMIN_PASSWORD`. Entrypoint создаст администратора после миграций только если в базе ещё нет администратора, не выводя пароль в лог. После сообщения `Администратор создан.` войдите в приложение и удалите обе переменные из Render. При следующих deploy bootstrap будет пропущен, если администратор уже существует.

## Локальная проверка без записи секретов в файлы

Команды ниже выполняйте в отдельном терминале. Используйте синтетические данные. Не помещайте секреты в `.env`, shell history или вывод отчёта.

```sh
read -r POSTGRES_DB
read -r POSTGRES_USER
read -r -s POSTGRES_PASSWORD
export POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD
read -r AUTH_LOGIN_KEY_HASH_SECRET
export AUTH_LOGIN_KEY_HASH_SECRET
read -r AUTH_TRUSTED_ORIGINS
export AUTH_TRUSTED_ORIGINS
export AUTH_MODE=accounts AI_MODE=network AI_USE_BACKEND_REFERENCE=false
export AI_APPLICATION_TIMEOUT_SECONDS=240 RAG_DATA_DIR=/var/lib/vrach/rag
export BOOTSTRAP_DEMO_REFERENCE=false
export AI_BACKEND_REVISION=<backend-sha>
export AI_LIBRARY_REVISION=<ai-sha>

# Секреты GigaChat вводите скрыто в текущем терминале.
read -r -s GIGACHAT_CREDENTIALS
export GIGACHAT_CREDENTIALS GIGACHAT_SCOPE=GIGACHAT_API_B2B
read -r -s GIGACHAT_EMBEDDING_CREDENTIALS
export GIGACHAT_EMBEDDING_CREDENTIALS GIGACHAT_EMBEDDING_SCOPE=GIGACHAT_API_B2B

docker build --target render -t vrach-render:network .
```

Для запуска с PostgreSQL используйте существующий Compose только как локальную БД и не запускайте Docker автоматически от имени помощника. Вариант с временными переменными терминала выглядит так.

```sh
export POSTGRES_DB POSTGRES_USER
export WEB_PORT=18081

docker compose up -d db
docker run --rm --name vrach-render-dbwait --network <compose-network> \
  -e POSTGRES_HOST=db -e POSTGRES_PORT=5432 -e POSTGRES_DB -e POSTGRES_USER -e POSTGRES_PASSWORD \
  -e AUTH_MODE -e AI_MODE -e AI_USE_BACKEND_REFERENCE \
  -e AI_APPLICATION_TIMEOUT_SECONDS -e AI_BACKEND_REVISION -e AI_LIBRARY_REVISION \
  -e GIGACHAT_CREDENTIALS -e GIGACHAT_SCOPE \
  -e GIGACHAT_EMBEDDING_CREDENTIALS -e GIGACHAT_EMBEDDING_SCOPE \
  -e BOOTSTRAP_DEMO_REFERENCE -e PORT=10000 \
  -p 18081:10000 vrach-render:test
```

Имя сети `<compose-network>` и имена переменных задайте по фактическому выводу `docker compose config` или `docker network ls`. Если Compose запускает отдельный `api`, не поднимайте его одновременно с Render-образом на том же порту. Контейнер должен получить `DATABASE_URL` с адресом `db` внутри Compose, либо эквивалентные `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`.

В другом терминале проверьте endpoints и память.

```sh
curl -i http://127.0.0.1:18081/health
curl -i http://127.0.0.1:18081/applications
# В accounts сначала создайте пользователя и выполните вход через браузер.
# Для API используйте cookie сессии, не Basic Auth.
docker stats --no-stream vrach-render-dbwait
docker image inspect vrach-render:test --format '{{.Size}}'
```

Ожидается `/health` 200 без пароля, форма входа accounts, загрузка синтетической книги после входа и скачивание `.xlsx`. После проверки остановите контейнер и удалите только созданные ресурсы.

```sh
docker stop vrach-render-dbwait
docker rm vrach-render-dbwait
docker compose down
```

Пришлите вывод `git status --short`, `docker build` с итоговыми строками, `curl` только со статусами без заголовков cookie, `docker stats --no-stream` и размер образа. Не присылайте значения паролей, URL базы, cookies или токены.
