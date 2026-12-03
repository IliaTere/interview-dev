<img src="assets/icon.svg" width="64" height="64" alt="">

# interview_dev

Стартовый веб-чат с AI-ассистентом для технического интервью. С PostgreSQL приложение поддерживает регистрацию, вход и сохранение личных чатов. При пустом `DATABASE_URL` доступен текстовый чат с историей в памяти страницы.

Что изменено в тестовом задании, почему и с каким результатом: [docs/solution.md](docs/solution.md).

## Поток запроса

```text
ChatView / ChatComposer (frontend/src/components/chat/)
  → ChatStore (frontend/src/stores/ChatStore.ts)
  → Next.js same-origin proxy /api/* (frontend/next.config.ts)
  → POST /api/chats/{id}/messages (с PostgreSQL)
      ConversationService: занять чат → сжать старую часть → получить ответ → сохранить ход
    или POST /api/chat (диалог в памяти страницы)
  → ChatService (backend/services/chat.py): выбор модели, запасная модель
  → ChadClient (backend/integrations/chad.py) или локальный demo-режим
```

## Требования

- [Bun](https://bun.sh/) (управление пакетами и запуск фронтенда)
- [uv](https://docs.astral.sh/uv/) и Python 3.12+ (управление окружением и запуск бэкенда)

## Быстрый старт (demo-режим по умолчанию)

По умолчанию приложение работает с `CHAT_MODE=demo`: бэкенд возвращает предсказуемые локальные ответы через тот же контракт `POST /api/chat` и проверяет передачу истории диалога.

### 1. Запуск бэкенда (`backend/`)

```bash
cd backend
uv sync --locked
uv run uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

После запуска API доступен на `http://127.0.0.1:8000`. `GET /api/health` показывает режим приложения и наличие настройки PostgreSQL.

### 2. Запуск фронтенда (`frontend/`)

В отдельном терминале:

```bash
cd frontend
bun install --frozen-lockfile
bun run dev
```

Откройте `http://127.0.0.1:3000` (или `http://localhost:3000`). Next.js проксирует same-origin запросы из браузера на `BACKEND_URL` (по умолчанию `http://127.0.0.1:8000`).

## Аккаунты и сохранённые чаты

Для локального запуска нужен PostgreSQL и отдельная база проекта. Например, если локальная роль уже имеет право создавать базы:

```bash
createdb -h 127.0.0.1 interview_chat
```

Создайте `.env` из `.env.example`, если файла ещё нет, и добавьте свой DSN:

```dotenv
DATABASE_URL=postgresql+asyncpg://127.0.0.1/interview_chat
```

Если сервер требует отдельную роль и пароль, используйте DSN вида
`postgresql+asyncpg://имя:пароль@127.0.0.1:5432/interview_chat`.
Примените миграции из `backend/` перед запуском или перезапуском API:

```bash
uv run --locked alembic upgrade head
uv run --locked alembic check
```

Откройте приложение, нажмите «Создать аккаунт» и отправьте первое сообщение.
Чат появится в боковой панели. Из неё можно переключать диалоги, переименовывать и удалять их.
Для HTTPS установите `SESSION_COOKIE_SECURE=true`. Для локального HTTP оставьте `false`.

`/api/auth/{register,login,me,logout}` управляет сессией в HttpOnly cookie.
`/api/chats` возвращает чаты текущего пользователя и создаёт новый чат.
`/api/chats/{id}` читает, переименовывает или удаляет чат.
`POST /api/chats/{id}/messages` принимает `{id, content}`, где `id` — UUID хода, и возвращает чат,
номер хода `position` и два новых сообщения, а не всю переписку. Если номер не следует за последним
ходом на экране, в чат писали из другой вкладки, и клиент перечитывает его целиком.
Повтор с тем же UUID и текстом возвращает сохранённый ход без нового вызова модели.
`PUT /api/chats/{id}/turns/{turn_id}/rating` с телом `{"rating": 1 | -1 | null}` ставит или снимает оценку.
При включённом PostgreSQL исходный `POST /api/chat` тоже требует входа.

Бэкенд использует один асинхронный пул SQLAlchemy на процесс. Dishka выдаёт `AsyncSession`
на запрос, а сервисы управляют транзакциями через `session.begin()`. Пока отвечает модель,
ни транзакция, ни соединение с БД не заняты.

### Параллельные запросы

Перед вызовом модели чат помечается занятым на ограниченный срок. Второй запрос сразу получает
`409 chat_busy`, и модель за него не вызывается. Если чат всё же изменился, вернётся `409 chat_changed`.
В обоих случаях интерфейс обновляет историю, сохраняет текст и предлагает повторить.
После падения процесса отметка истекает сама, при настройках по умолчанию через 90 секунд.

`proxyTimeout` в [frontend/next.config.ts](frontend/next.config.ts) (120 с) должен быть больше этого срока:
`5 + 15 + 2 × CHAD_TIMEOUT_SECONDS + 10`. Если поднимаете `CHAD_TIMEOUT_SECONDS` выше 45, увеличьте и его.

### Память

Модель получает сводку ранней части диалога, свежие ходы целиком (до 12 000 токенов по осторожной
оценке) и текущее сообщение. Когда несжатая часть перерастает этот порог, старые ходы уходят в сводку.
Исходная переписка при этом не меняется. В чате без БД сводки нет, потому что хранить её негде:
действует только окно в 12 000 токенов.

## Реальный режим (`CHAT_MODE=chad`)

В реальном режиме бэкенд отправляет запросы в публичный API Chad (`POST https://ask.chadgpt.ru/api/v1/chat/completions`) с параметрами `model`, `messages` и `stream: false`. Серверный ключ `CHAD_API_KEY` передаётся только с бэкенда в заголовке `Authorization: Bearer ...` и никогда не попадает в браузер.

1. Если в репозитории ещё нет `.env`, скопируйте шаблон в корень:

   ```bash
   cp .env.example .env
   ```

2. Укажите параметры в `.env`:

   ```dotenv
   CHAT_MODE=chad
   CHAD_API_KEY=ваш_ключ_chad
   CHAD_MODEL=gpt-6.2-sol
   CHAD_FAST_MODEL=claude-5.5-haiku
   CHAD_CONTROL_PERCENT=50
   CHAD_API_BASE_URL=https://ask.chadgpt.ru/api/v1
   CHAD_TIMEOUT_SECONDS=30
   ```

   Актуальные ID доступных текстовых моделей можно проверить запросом к API:

   ```bash
   curl -H "Authorization: Bearer $CHAD_API_KEY" https://ask.chadgpt.ru/api/v1/models
   ```

3. Перезапустите бэкенд. Если при `CHAT_MODE=chad` не заданы `CHAD_API_KEY` или `CHAD_MODEL`, сервер вернёт понятную ошибку конфигурации (`HTTP 500`, `code: "configuration_error"`).

### Выбор модели

Дешёвая модель `CHAD_FAST_MODEL` оценивает сложность запроса. На простой отвечает она сама, на остальные —
`CHAD_MODEL`. Если оценка не удалась или неоднозначна, отвечает `CHAD_MODEL`.

- `CHAD_CONTROL_PERCENT` — доля пользователей, которым всегда отвечает `CHAD_MODEL`. Нужна для сравнения.
- `CHAD_CONTROL_PERCENT=100` и перезапуск API отключают выбор модели для всех.
- Пустой `CHAD_FAST_MODEL` тоже отключает выбор, а сводки начинает делать `CHAD_MODEL`.

Вызовы моделей записываются в таблицу `model_calls`: токены, стоимость, задержка, без текста сообщений.
Цены лежат в [backend/services/pricing.py](backend/services/pricing.py). Для модели, которой там нет,
стоимость будет пустой.

> Реальные `.env`-файлы исключены из Git через `.gitignore`. Не коммитьте ключи в репозиторий.

## Контракт `POST /api/chat` для диалога в памяти

Запрос:

```json
{
  "messages": [
    { "role": "user", "content": "Привет!" }
  ]
}
```

Ответ (`200 OK`):

```json
{
  "message": {
    "role": "assistant",
    "content": "Здравствуйте! Чем могу помочь?"
  }
}
```

История обрезается на сервере до 12 000 токенов по целым парам «вопрос — ответ».

Ошибки возвращаются в формате `{"detail": "...", "code": "..."}`. Chad не всегда объясняет отказ:
на слишком длинный контекст он может ответить `400` без причины. Тогда вернётся `422 request_rejected`,
а `413 context_too_long` — только если причина названа явно.

## Карта кода

| Область | Где смотреть |
| --- | --- |
| Страница и UI-компоненты чата | [frontend/app/page.tsx](frontend/app/page.tsx), [frontend/src/components/chat/](frontend/src/components/chat/) |
| Состояние диалога и повторы (MobX) | [frontend/src/stores/ChatStore.ts](frontend/src/stores/ChatStore.ts) |
| Вызов API и same-origin прокси | [frontend/src/api/chat.ts](frontend/src/api/chat.ts), [frontend/next.config.ts](frontend/next.config.ts) |
| Конфигурация и точка входа FastAPI | [backend/config.py](backend/config.py), [backend/main.py](backend/main.py) |
| Контроллеры и Pydantic-схемы | [backend/controllers/](backend/controllers/) |
| Аккаунты и хранение чатов | [backend/services/accounts.py](backend/services/accounts.py), [backend/services/chat_storage.py](backend/services/chat_storage.py) |
| Сессии, модели и миграции | [backend/db.py](backend/db.py), [backend/models/](backend/models/), [backend/alembic/](backend/alembic/) |
| Порядок шагов одного сообщения | [backend/services/conversation.py](backend/services/conversation.py) |
| Память и сводка | [backend/services/memory.py](backend/services/memory.py), [backend/services/summary.py](backend/services/summary.py) |
| Выбор модели, demo/chad логика | [backend/services/routing.py](backend/services/routing.py), [backend/services/chat.py](backend/services/chat.py) |
| Учёт вызовов и цены | [backend/services/model_calls.py](backend/services/model_calls.py), [backend/services/pricing.py](backend/services/pricing.py) |
| HTTP-клиент публичного API Chad | [backend/integrations/chad.py](backend/integrations/chad.py) |

## Проверки и сборка

```bash
# Бэкенд: тесты и линтер
cd backend && uv run pytest -v && uv run ruff check .

# Фронтенд: юнит-тесты стора, проверка типов и продакшен-сборка
cd frontend && bun test && bun run type-check && bun run build
```

Для тестов интеграции создайте отдельную БД и примените те же миграции. Из `backend/`:

```bash
createdb -h 127.0.0.1 interview_chat_test
export TEST_DATABASE_URL=postgresql+asyncpg://127.0.0.1/interview_chat_test
DATABASE_URL="$TEST_DATABASE_URL" uv run --locked alembic upgrade head
uv run --locked pytest -v
```

### Проверки на реальном API

Запускаются вручную и тратят баланс Chad: первая около 0,1 ₽, вторая около 12 ₽. Нужен ключ в `.env`.

```bash
cd backend
uv run --locked python -m evals.classifier_eval
uv run --locked python -m evals.memory_eval
```

### Метрики

```bash
psql postgresql://127.0.0.1/interview_chat -v ON_ERROR_STOP=1 -f docs/metrics.sql
```
