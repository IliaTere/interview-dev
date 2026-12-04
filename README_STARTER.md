<img src="assets/icon.svg" width="64" height="64" alt="">

# interview_dev

> Это сохранённая документация стартового репозитория. Актуальное описание решения, метрик и roadmap находится в [README.md](README.md).

Стартовый веб-чат с AI-ассистентом для технического интервью. С PostgreSQL приложение поддерживает регистрацию, вход и сохранение личных чатов. При пустом `DATABASE_URL` доступен текстовый чат с историей в памяти страницы.

Реализованы версионированная автоматическая память и маршрутизация режима «Оптимальная модель». Архитектура, метрики, компромиссы и следующие шаги описаны в [SOLUTION.md](./SOLUTION.md).

## Поток запроса

```text
ChatView / ChatComposer (frontend/src/components/chat/)
  → ChatStore (frontend/src/stores/ChatStore.ts)
  → Next.js same-origin proxy /api/* (frontend/next.config.ts)
  → POST /api/chats/{id}/messages и ChatStorage (с PostgreSQL)
    или POST /api/chat (диалог в памяти)
  → ChatService (backend/services/chat.py)
  → ContextBuilder (backend/services/memory.py)
  → ModelRouter (backend/services/model_router.py)
  → ChadClient (backend/integrations/chad.py) или локальный demo-режим
```

## Требования

- [Bun](https://bun.sh/) 1.4+ (управление пакетами и запуск фронтенда; lockfile версии 2)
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
`POST /api/chats/{id}/messages` принимает UUID хода и текст вопроса, строит контекст на сервере
и возвращает сохранённую переписку. UUID позволяет повторить запрос после сбоя без дубля в истории
и без повторного вызова модели. `model_mode=auto` (по умолчанию) включает маршрутизацию,
`model_mode=default` фиксирует `CHAD_MODEL`. Необязательный `memory_limit` включает старое ручное
окно; без него используется автоматическая память с токен-бюджетом и сводкой.
При включённом PostgreSQL исходный `POST /api/chat` тоже требует входа.

Бэкенд использует один асинхронный пул SQLAlchemy на процесс. Dishka выдаёт `AsyncSession`
на запрос, а сервисы управляют транзакциями через `session.begin()`. Перед вызовом модели читаются
ревизия, сводка и ещё не компактизированные ходы. В отдельной транзакции проверяется ревизия,
затем новая пара «вопрос — ответ», метаданные генерации и сводка сохраняются атомарно.
При параллельном изменении чата выполняется один автоматический retry по свежей истории;
если конфликт повторяется, сервер возвращает `409`.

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
   CHAD_FAST_MODEL=gpt-4.1-mini
   CHAD_API_BASE_URL=https://ask.chadgpt.ru/api/v1
   CHAD_TIMEOUT_SECONDS=30
   CONTEXT_TOKEN_BUDGET=6000
   CONTEXT_RECENT_TURNS=12
   SUMMARY_BATCH=6
   ```

   Актуальные ID доступных текстовых моделей можно проверить запросом к API:

   ```bash
   curl -H "Authorization: Bearer $CHAD_API_KEY" https://ask.chadgpt.ru/api/v1/models
   ```

3. Перезапустите бэкенд. Если при `CHAT_MODE=chad` не заданы `CHAD_API_KEY` или `CHAD_MODEL`, сервер вернёт понятную ошибку конфигурации (`HTTP 500`, `code: "configuration_error"`).

В режиме «Оптимальная» простые запросы направляются в `CHAD_FAST_MODEL`, а сложные — в `CHAD_MODEL`. Пустой `CHAD_FAST_MODEL` отключает маршрутизацию. Фактическая модель, причина выбора, задержка и usage-токены возвращаются в `meta` и пишутся в JSON-лог `chat.metrics` без текста диалога.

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
  },
  "meta": {
    "model": "demo",
    "model_mode": "auto",
    "route_reason": "demo",
    "latency_ms": 0,
    "prompt_tokens": null,
    "completion_tokens": null,
    "memory": {
      "mode": "auto",
      "estimated_tokens": 12,
      "retained_messages": 1,
      "summarized_turns": 0,
      "summary_revision": 0,
      "summary": ""
    }
  }
}
```

Ошибки возвращаются в формате `{"detail": "...", "code": "..."}`.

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
| Сервис диалога и demo/chad логика | [backend/services/chat.py](backend/services/chat.py) |
| Автоматическая память и токен-бюджет | [backend/services/memory.py](backend/services/memory.py) |
| Маршрутизация оптимальной модели | [backend/services/model_router.py](backend/services/model_router.py) |
| HTTP-клиент публичного API Chad | [backend/integrations/chad.py](backend/integrations/chad.py) |

## Проверки и сборка

```bash
# Бэкенд: тесты и линтер
cd backend && uv run pytest -v && uv run ruff check .

# Фронтенд: юнит-тесты стора, проверка типов и продакшен-сборка
cd frontend && bun test && bun run type-check && bun run build
```

Для тестов интеграции создайте отдельную БД и примените ту же миграцию. Из `backend/`:

```bash
createdb -h 127.0.0.1 interview_chat_test
export TEST_DATABASE_URL=postgresql+asyncpg://127.0.0.1/interview_chat_test
DATABASE_URL="$TEST_DATABASE_URL" uv run --locked alembic upgrade head
uv run --locked pytest -v
```

## Security и paired A/B evaluation

Adversarial-проверки входят в backend-тесты. Воспроизводимый замер маршрутизации и памяти с рублёвой стоимостью, quality checks и paired confidence intervals описан в [backend/evals/README.md](backend/evals/README.md); методология и результаты — в [EVALUATION.md](EVALUATION.md). Готовый краткий текст для сдачи — [PR_DESCRIPTION.md](PR_DESCRIPTION.md).
