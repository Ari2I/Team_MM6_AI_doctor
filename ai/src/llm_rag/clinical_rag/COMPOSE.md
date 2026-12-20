# Гибридный RAG в Docker Compose

Запускайте команды из корня репозитория в PowerShell. Два файла Compose включают сетевой обработчик и собирают `api` и `clinical-sync` из стадии `ai-network`.

Задайте `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `WEB_PORT` и доступ к GigaChat в локальном `.env` или в окружении. Для Lite и Pro нужны `GIGACHAT_CREDENTIALS` либо `GIGACHAT_ACCESS_TOKEN` и соответствующий `GIGACHAT_SCOPE` (по умолчанию B2B). Эмбеддинги используют тот же корпоративный доступ либо отдельные `GIGACHAT_EMBEDDING_CREDENTIALS` или `GIGACHAT_EMBEDDING_ACCESS_TOKEN` и `GIGACHAT_EMBEDDING_SCOPE`.

Обе ревизии должны указывать на код сборки. При сборке backend и библиотеки из одного коммита укажите один SHA. `config --quiet` проверяет конфигурацию без вывода подставленных значений.

```powershell
$dc = @('compose', '-f', 'docker-compose.yml', '-f', 'docker-compose.clinical.yml')
$env:AI_BACKEND_REVISION = git rev-parse HEAD
$env:AI_LIBRARY_REVISION = $env:AI_BACKEND_REVISION
docker @dc config --quiet
```

Бюджет сетевой обработки заявки по умолчанию составляет 240 секунд, его регулирует `AI_APPLICATION_TIMEOUT_SECONDS`.

| Переменная хоста | Путь по умолчанию от корня | Доступ |
|---|---|---|
| `RAG_CLINICAL_HOST_DIR` | `ai/.local/clinical-rag/managed` | `clinical-sync` читает и записывает, `api` читает |
| `RAG_REGISTRY_SOURCE` | `.local/official-inputs/grls/registry.json` | Оба процесса читают один JSON-снимок ГРЛС |
| `RAG_CLINICAL_CA_SOURCE` | `.local/certs/russian_trusted_root_ca_pem.crt` | Оба процесса читают один доверенный CA в формате PEM |

Создайте каталог индекса заранее. Для нестандартного расположения укажите существующие пути в переменных таблицы. CA-файл монтируется в оба контейнера как `/run/certs/gigachat-ca.pem`, этот же путь передаётся GigaChat SDK. Синхронизация получает публичные справочные данные КР и ГРЛС.

## Права на запись и запуск

Оба процесса работают под `appuser` из образа. Проверка ниже создаёт и удаляет временный файл в каталоге индекса и проверяет чтение ГРЛС и CA. На Docker Desktop каталог должен быть доступен Docker для записи. На Linux предоставьте UID/GID из `docker @dc run --rm --no-deps clinical-sync id` доступ на запись к выделенному каталогу индекса и к имеющимся `update.lock`, `dense.sqlite` и `lite.sqlite`. Снимок ГРЛС и CA должны быть доступны на чтение.

```powershell
docker @dc build api web clinical-sync
docker @dc run --rm --no-deps clinical-sync python -c "import os, ssl, tempfile; tempfile.TemporaryFile(dir=os.environ['RAG_CLINICAL_DIR']).close(); open(os.environ['RAG_CLINICAL_REGISTRY'], 'rb').close(); ssl.create_default_context(cafile=os.environ['GIGACHAT_CA_BUNDLE_FILE'])"
```

Первый однократный запуск синхронизации дожидается пригодного снимка и завершается. При построении нового снимка он обращается к рубрикатору и моделям. Затем запустите службу обновления и веб-приложение. API использует готовый снимок, а для отсутствующего или просроченного снимка возвращается результат без клинических оснований и с необходимостью ручной сверки.

```powershell
docker @dc run --rm --no-deps clinical-sync python -m llm_rag.clinical_rag.sync
docker @dc up -d --wait db api web
docker @dc exec -T api alembic upgrade head
docker @dc up -d clinical-sync
```

## Проверка загрузки синтетической заявки

Создайте встроенную книгу с четырьмя листами и загрузите её через веб-форму на `http://localhost:<WEB_PORT>/`. Через форму выполняется `POST /applications`. После ответа `201` сохранённый результат worker можно проверить запросом `GET /applications/<id>/ai-report`. В отчёте видны основания, причины ручной сверки и версии сборки. Для внешней проверки используйте синтетическую заявку.

```powershell
New-Item -ItemType Directory -Force .local | Out-Null
docker @dc exec -T -e PYTHONPATH=/app/ai/src api python -c "from llm_rag.clinical_rag.demo import make_demo; make_demo('/tmp/clinical-demo.xlsx')"
docker @dc cp api:/tmp/clinical-demo.xlsx .local/clinical-demo.xlsx
```

Встроенная книга запрашивает редакцию `295_4`. Если в снимке уже действует другая редакция, результат потребует сверки источника. Список подготовленных редакций виден в `counts` файла `current.json` в каталоге индекса.
