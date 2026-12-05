<div align="center">
  <img src="assets/icon.svg" width="76" height="76" alt="Interview Chat logo">

  # Reliable AI Chat

  **Развитие стартового AI-чата: версионированная память, предсказуемая конкурентность и измеримая маршрутизация моделей.**

  FastAPI · PostgreSQL · React 19 · TypeScript · MobX · Chad API

  <p>
    <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
    <img src="https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white" alt="React 19">
    <img src="https://img.shields.io/badge/PostgreSQL-asyncpg-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL with asyncpg">
    <img src="https://img.shields.io/badge/tests-79_backend_%2F_16_frontend-2EA44F" alt="95 automated tests">
    <img src="https://img.shields.io/badge/evaluation-real_Chad_API-6F42C1" alt="Real Chad API evaluation">
  </p>

  <p>
    <a href="#быстрый-старт">Быстрый старт</a> ·
    <a href="#что-реализовано">Решение</a> ·
    <a href="#измеримый-результат">Метрики</a> ·
    <a href="#проверки">Тесты</a> ·
    <a href="#roadmap">Roadmap</a>
  </p>
</div>

---

<table align="center">
  <tr>
    <td width="72%" align="center">
      <img src="assets/readme-desktop.png" alt="Desktop: маршрутизация моделей и метаданные ответов">
      <sub>Desktop: фактическая модель, latency и автоматическая память</sub>
    </td>
    <td width="28%" align="center">
      <img src="assets/readme-mobile.png" alt="Mobile: burger-навигация и фиксированный composer">
      <sub>Mobile: drawer-навигация и fixed composer</sub>
    </td>
  </tr>
</table>

<sub>На изображениях используются synthetic demo-данные, а не реальная пользовательская переписка.</sub>

## О проекте

Репозиторий содержит решение [тестового задания](TASK.md) для веб-чата с AI-ассистентом. Базовые регистрация, сохранённые чаты и вызов Chad API сохранены; основная работа сосредоточена на двух проблемах:

1. **Длинные диалоги и параллельная работа:** модель теряет ранние вводные, ручное окно непредсказуемо, конкурентные запросы создают конфликты.
2. **Модель по умолчанию на 60% трафика:** одинаково дорогой путь используется и для короткого уточнения, и для сложной инженерной задачи.

Вместо переписывания проекта добавлены связанные инкременты: `ConversationService + versioned memory` и `ModelRouter + production-измерение`. Дополнительно есть lease для параллельных запросов, fallback модели, оценки ответов, delta-ответы и responsive UI.

> **Главный результат:** предварительный real-Chad замер показал снижение стоимости и latency у routing на простых запросах при равных objective checks. Память сохраняет ранние факты за счёт дополнительных summary-вызовов. Это не «бесплатная» оптимизация и не замена production A/B-проверке.

## Измеримый результат

| Проверка | Результат |
| --- | --- |
| Frozen held-out routing, предыдущий замер | **18/18 quality checks у обоих плеч**, 48/48 HTTP 200 |
| Held-out, простые запросы | **−89,1% стоимости**, **−76,0% HTTP mean** |
| Original paired, простые запросы | **−87,2% стоимости**, **−82,2% HTTP mean** |
| Реальный 20-turn диалог на 12/6 | Auto сохранил **все 11 групп фактов**, manual 10 потерял **10 групп** |
| Текущий regression | **79 backend + 16 frontend**, Ruff, type-check, production build |
| Новые failure-сценарии | Lease expiry, один upstream-вызов при `chat_busy`, model fallback, summary failure, retry, ratings |
| Production readiness | Sticky control, `model_calls` с usage/стоимостью/latency и `attempt_id` |

Подробные CI95, тарифы, сырые сценарии и ограничения — в [EVALUATION.md](EVALUATION.md).

### Что эти цифры доказывают — и чего не доказывают

- Цифры real-Chad относятся к зафиксированному ранее замеру routing/memory. Новые lease, fallback и ratings проверены отдельными интеграционными тестами с подменённым Chad API; **это не повторный real-Chad benchmark новой версии**.
- Для сложной routing-подгруппы confidence interval пересекает ноль: нужна большая выборка.
- Память не показала экономию. В 20-turn прогоне auto стоил 0,4690 ₽ против 0,2023 ₽ у manual, но сохранил ранний контекст.
- Ранее найденный refusal вместо summary теперь отклоняется: вместо повреждения памяти используется ограниченный сырой контекст и отложенный retry. Качество этого fallback нужно отдельно измерить на реальных диалогах.

## Что реализовано

### 1. Автоматическая память диалога

| Возможность | Поведение |
| --- | --- |
| Токен-бюджет | Ограничивает контекст по приблизительному размеру, а не только числу сообщений |
| Целые ходы | Контекст никогда не начинается с «осиротевшего» `assistant` |
| Версионированная summary | `summary_revision` связывает сводку с конкретным префиксом истории |
| Batch compaction | Старые ходы сжимаются пачками, а не через дополнительный вызов на каждом сообщении |
| Overflow protection | Текущий вопрос сохраняется полностью даже если сам превышает бюджет |
| Server-authoritative state | В сохранённых чатах клиент не может подменить summary или её ревизию |
| Summary validation | Пустые, слишком длинные и типичные refusal-ответы не сохраняются как память |
| Degraded mode | При ошибке summary ответ использует свежие целые ходы и старую summary; retry откладывается на 5 ходов |
| Manual fallback | `memory_limit=1…100` остаётся доступен для совместимости и воспроизводимых тестов |

Полная видимая переписка не удаляется: компактизируется только контекст, отправляемый модели.

### 2. Конкурентность и идемпотентность

- У каждого чата есть `revision`, у каждого хода — клиентский UUID и короткий lease (`pending_turn_id`, `pending_until`).
- Lease резервируется до вызова модели: параллельный запрос получает `409 chat_busy` **без второго upstream-вызова**.
- DB lock удерживается только на чтение snapshot/резервирование и сохранение, но не во время HTTP-запроса к модели.
- Истёкший lease можно перехватить новым запросом. Поздний ответ получает `409 chat_changed` и не перезаписывает новый ход.
- Повтор уже сохранённого UUID возвращает тот же delta-ответ **без нового вызова модели**. Повтор во время выполнения получает `409 chat_busy` и может быть повторён позже.
- Одинаковый UUID с другим текстом получает `409 turn_conflict`.
- Успешная summary сохраняется до основного ответа с проверкой lease/revision, поэтому не теряется при сбое основного вызова. Ход записывается в отдельной короткой транзакции.
- POST возвращает `position` и только два сообщения нового хода. При пропуске позиции UI восстанавливает историю через GET; полная видимая переписка не удаляется.

### 3. «Оптимальная модель»

Маршрутизация детерминированная: отдельный LLM-классификатор не добавляет стоимость и задержку.

| Запрос | Выбранная модель | `route_reason` |
| --- | --- | --- |
| Короткий простой вопрос | `CHAD_FAST_MODEL` | `simple_request` |
| Более 1200 символов | `CHAD_MODEL` | `long_request` |
| Inline code, code fence, SQL, traceback | `CHAD_MODEL` | `code_request` |
| Архитектура, анализ, оптимизация, debug | `CHAD_MODEL` | `complex_request` |
| Многошаговый структурированный запрос | `CHAD_MODEL` | `multi_step_request` |
| Режим «Основная» / holdout | `CHAD_MODEL` | `default` |

`CHAD_FAST_MODEL` по умолчанию — `gpt-4.1-mini`, основная — `gpt-6.2-sol`. Пустой `CHAD_FAST_MODEL` отключает routing.

- При recoverable timeout/unavailable/model error в `auto` делается **один** fallback на другую модель; ответ содержит `is_fallback=true` и суммарную latency попыток. Auth и quota ошибки не повторяются.
- `CHAD_CONTROL_PERCENT=50` стабильно распределяет пользователей по SHA-256 от user ID. Control использует только `CHAD_MODEL`, без routing и fallback. `0` отключает control, `100` назначает его всем.
- Ручной `model_mode=default` всегда означает `CHAD_MODEL`; такие ходы нужно исключать из A/B-анализа по `route_reason=default`.
- В UI 👍/👎 сохраняются через `PUT /api/chats/{chat_id}/turns/{turn_id}/rating`; повторный клик снимает оценку. Доступ к оценкам ограничен владельцем чата.

### 4. Телеметрия без содержимого переписки

API и сохранённый ход содержат:

```json
{
  "model": "gpt-4.1-mini",
  "model_mode": "auto",
  "route_reason": "simple_request",
  "latency_ms": 1100,
  "prompt_tokens": 180,
  "completion_tokens": 90,
  "memory": {
    "mode": "auto",
    "summary_revision": 4,
    "summary_updated": true,
    "summary_model": "gpt-4.1-mini",
    "summary_latency_ms": 550,
    "summary_prompt_tokens": 200,
    "summary_completion_tokens": 50
  }
}
```

Логгер `chat.metrics` по-прежнему пишет JSON-события. Для сохранённых чатов каждая попытка main/summary дополнительно записывается в PostgreSQL `model_calls`:

- `chat_id`, клиентский `turn_id` и `attempt_id` конкретной HTTP-попытки;
- `experiment_group`, `purpose`, фактическая модель и `status`;
- prompt/cached/completion tokens, рассчитанная стоимость, upstream latency и timestamp;
- `is_fallback`, `route_reason`, `experiment_group` и `rating` доступны в `chat_turns`.

Метрики сохраняются и при ошибке ответа, а сбой записи телеметрии не ломает ответ. `turn_id` связывает повторы одного пользовательского хода, `attempt_id` отделяет их модельные вызовы. Неизвестный тариф или отсутствующий usage дают `cost_rub=NULL`, а не нулевую стоимость. Текст переписки и API key в `model_calls` не сохраняются. Тарифы находятся в `backend/services/call_metrics.py`; для production их нужно синхронизировать с тарифами Chad.

### 5. Интерфейс

- Переключатели «Умная / Вручную» и «Оптимальная / Основная».
- Фактическая модель и полное upstream-время, включая summary и fallback.
- 👍/👎 с optimistic UI, защитой от повторного клика и rollback при ошибке сохранения.
- Delta-обновление истории после POST и восстановление полного состояния при пропущенной позиции.
- Только история прокручивается; composer остаётся на экране.
- Длинные названия обрезаются с ellipsis, полное имя доступно в tooltip.
- Mobile drawer: overlay, Escape, автоматическое закрытие после выбора чата.
- Keyboard accessibility: focus trap и возврат фокуса на burger.
- Проверены desktop, 320×568 и landscape 568×320.

## Архитектура

```mermaid
flowchart LR
  UI[React 19 + MobX] --> Proxy[Next.js same-origin proxy]
  Proxy --> API[FastAPI controllers]
  API --> Auth[Accounts / HttpOnly session]
  API --> Conversation[ConversationService]
  Conversation --> Storage[ChatStorage: lease + snapshot + revision]
  Storage --> DB[(PostgreSQL)]
  Conversation --> Memory[ContextBuilder + versioned summary]
  Memory --> Chad[Chad API]
  Conversation --> Router[Deterministic ModelRouter]
  Router -->|simple| Fast[gpt-4.1-mini]
  Router -->|code / long / analytical| Quality[gpt-6.2-sol]
  Fast -->|one recoverable fallback| Quality
  Quality -->|one recoverable fallback| Fast
  Fast --> Chad
  Quality --> Chad
  Conversation --> Save[Short turn/metadata transaction]
  Save --> DB
  Chad --> Metrics[Persistent model_calls + JSON logs]
  Metrics --> DB
  Conversation --> Delta[New turn + position]
  Delta --> UI
```

### Поток сохранённого хода

1. Аутентификация; короткая транзакция блокирует строку чата, проверяет сохранённый UUID и резервирует lease.
2. Чтение только суффикса после `summary_revision` в auto или ограниченного хвоста в manual.
3. Pair-safe budget fitting; summary вызывается через `ConversationService`, чтобы её usage попал в общий `attempt_id`.
4. Успешная summary сохраняется с CAS по ревизии и проверкой lease. При ошибке summary основной ответ продолжается с bounded raw context.
5. Выбор модели и вызов Chad без удержания DB lock; recoverable ошибка даёт право на один fallback.
6. Короткая транзакция повторно проверяет revision, владельца lease и срок действия; затем сохраняет turn/metadata и очищает lease.
7. При ошибке освобождается только собственный lease. Метрики записываются в `finally`; уже сохранённый UUID возвращает тот же ответ без upstream-вызова.

### Почему не RAG, LLM-classifier и длинные DB locks

- **RAG/vector DB:** избыточны для линейной истории одного диалога и требуют отдельной оценки retrieval quality.
- **LLM-classifier перед каждым запросом:** добавляет стоимость и задержку именно тем запросам, которые нужно ускорить.
- **DB lock на время вызова модели:** удерживает соединение и плохо масштабируется. Короткий lease в БД координирует вкладки и backend-инстансы, а expiry не оставляет чат заблокированным после сбоя.

## Быстрый старт

### Требования

- Python 3.12+ и [uv](https://docs.astral.sh/uv/).
- [Bun](https://bun.sh/) 1.4+ — lockfile версии 2.
- PostgreSQL для аккаунтов и сохранённых чатов. Без него доступен guest-чат в памяти страницы.

### 1. Конфигурация

```bash
cp .env.example .env
```

Для локального demo без внешнего API:

```dotenv
CHAT_MODE=demo
DATABASE_URL=
```

Для реального Chad и PostgreSQL:

```dotenv
CHAT_MODE=chad
CHAD_API_KEY=ваш_ключ
CHAD_MODEL=gpt-6.2-sol
CHAD_FAST_MODEL=gpt-4.1-mini
CHAD_CONTROL_PERCENT=50
CHAD_API_BASE_URL=https://ask.chadgpt.ru/api/v1
CHAD_TIMEOUT_SECONDS=30

DATABASE_URL=postgresql+asyncpg://user:password@127.0.0.1:5432/interview_chat
SESSION_COOKIE_SECURE=false

CONTEXT_TOKEN_BUDGET=6000
CONTEXT_RECENT_TURNS=12
SUMMARY_BATCH=6
```

`.env` исключён из Git. Для HTTPS установить `SESSION_COOKIE_SECURE=true`.

### 2. Backend

```bash
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

### 3. Frontend

```bash
cd frontend
bun install --frozen-lockfile
bun run dev
```

Открыть **http://127.0.0.1:3000**. FastAPI docs — **http://127.0.0.1:8000/docs**.

`BACKEND_URL` в `frontend/next.config.ts` определяет same-origin proxy; proxy timeout — 110 секунд, с запасом к стандартному lease 100 секунд для summary, основного ответа и fallback. При увеличении `CHAD_TIMEOUT_SECONDS` нужно синхронно увеличить `proxyTimeout`. При смене backend URL production frontend нужно пересобрать.

## Ручное демо

### Routing за два сообщения

1. «Назови столицу Франции. Ответь одним словом» → `gpt-4.1-mini`.
2. «Исправь inline-код `def add(a, b): return a - b`» → `gpt-6.2-sol`.
3. Переключить «Основная» и повторить простой вопрос → всегда `CHAD_MODEL`.

### Память за семь сообщений

Для короткой демонстрации запустить backend с `CONTEXT_RECENT_TURNS=2` и `SUMMARY_BATCH=2`, затем отправить по очереди:

```text
Меня зовут Илья, я живу в Уфе.
Мой проект называется PiratePress.
У меня кот Барсик.
Любимый язык Python и редактор Neovim.
На выходных еду в Казань.
Мой любимый напиток — flat white.
Назови моё имя, город, проект, кота, язык, редактор, поездку и напиток.
```

Ожидание: все факты сохранены, видна `сводка: 4`. Повторить в новом чате с ручным окном 10 — ранние факты исчезнут.

Для настоящих production-порогов 12/6 используйте 20-turn runner ниже.

## Проверки

### Backend

```bash
cd backend
uv run pytest -v
uv run ruff check .
```

Полные PostgreSQL integration/security/race-тесты:

```bash
export TEST_DATABASE_URL=postgresql+asyncpg://user:password@127.0.0.1:5432/interview_chat_test
DATABASE_URL="$TEST_DATABASE_URL" uv run --locked alembic upgrade head
TEST_DATABASE_URL="$TEST_DATABASE_URL" uv run --locked pytest -v
```

Покрытые классы: auth/session, owner isolation чатов и оценок, SQLi/SSTI/RCE strings, XSS escaping, upstream override, secret/log leakage, idempotent retry, lease expiry и `chat_busy` до вызова модели, concurrent compaction, сохранение summary при сбое основного ответа, bounded raw fallback при ошибке summary, model fallback/control, `model_calls` с usage/стоимостью/`attempt_id`, delta POST, ratings и responsive accessibility.

### Frontend

```bash
cd frontend
bun test
bun run type-check
bun run build
```

### Воспроизводимые eval-наборы

```bash
cd backend

# Original paired routing + memory
uv run python -m evals.run --base-url http://127.0.0.1:8003 --suite all --repeats 2

# Frozen 24-scenario held-out
uv run python -m evals.run --base-url http://127.0.0.1:8003 \
  --dataset heldout --suite all --repeats 1

# Два живых 20-turn диалога; backend должен работать с 12/6
uv run python -m evals.production_memory --base-url http://127.0.0.1:8002 --repeats 1
```

Тарифы загружаются из Chad `/models`; стоимость main и summary считается отдельно. Результаты пишутся в ignored `backend/evals/results/`.

## Карта кода

| Область | Файлы |
| --- | --- |
| Построение контекста и summary | [`backend/services/memory.py`](backend/services/memory.py) |
| Lease, ревизии и транзакции | [`backend/services/chat_storage.py`](backend/services/chat_storage.py) |
| Оркестрация сохранённого хода | [`backend/services/conversation.py`](backend/services/conversation.py) |
| Demo/Chad, fallback и summary | [`backend/services/chat.py`](backend/services/chat.py) |
| Постоянные метрики и тарифы | [`backend/services/call_metrics.py`](backend/services/call_metrics.py) |
| Routing и sticky control | [`backend/services/model_router.py`](backend/services/model_router.py) |
| Валидация summary | [`backend/services/summary_policy.py`](backend/services/summary_policy.py) |
| Chad HTTP client | [`backend/integrations/chad.py`](backend/integrations/chad.py) |
| API contracts | [`backend/controllers/`](backend/controllers/) |
| Модели и миграции | [`backend/models/`](backend/models/), [`backend/alembic/`](backend/alembic/) |
| MobX state | [`frontend/src/stores/ChatStore.ts`](frontend/src/stores/ChatStore.ts) |
| Chat UI и responsive drawer | [`frontend/src/components/chat/`](frontend/src/components/chat/) |
| Eval scenarios/runners | [`backend/evals/`](backend/evals/) |
| Security/adversarial tests | [`backend/tests/test_adversarial.py`](backend/tests/test_adversarial.py) |

## Roadmap

### Приоритет следующего PR

1. **Повторить real-Chad eval на итоговой версии.** Проверить новые summary fallback, experiment assignment и recovery на заранее замороженных сценариях; только затем включать production rollout с заранее заданным quality gate.
2. **Свести quality-метрики в отчёт.** Дашборд стоимости успешного ответа по `experiment_group`, выборка/доверительные интервалы и слепая человеческая разметка в дополнение к 👍/👎.

### Дальнейшие инкременты

| Направление | Следующий шаг |
| --- | --- |
| Масштабирование истории | Cursor pagination для GET; POST уже возвращает delta |
| Legacy-чаты | Чанкованная первичная компактизация очень больших диалогов |
| Summary latency | Precompute до достижения порога, с отдельной координацией фоновой задачи |
| Параллельные клиенты | Live invalidation/sync вместо обновления после собственного ответа или конфликта |
| Надёжность summary | Детерминированное извлечение фактов при повторных refusal; оценка полноты fallback |
| Точность стоимости | Provider-specific tokenizers и синхронизация тарифов с `/models` |
| Production security | Rate limiting, request-body limits, CSP и security headers |

### Осознанные ограничения текущей версии

- Приблизительный token estimator и статическая таблица тарифов для двух моделей; неизвестная стоимость остаётся `NULL`.
- GET возвращает полный transcript; курсорной пагинации и live-синхронизации пока нет.
- Параллельная отправка получает `409 chat_busy`, а не автоматически встаёт в очередь; клиент сохраняет ввод и предлагает retry.
- Summary fallback сохраняет старую summary и свежие целые ходы, но не гарантирует полноту ранних фактов до следующей успешной компактизации.
- Persistent experiment/metrics относятся к `/api/chats`; stateless `/api/chat` сохраняет совместимость и не пишет `model_calls`.
- Нет production rate limiting, CSP и глобального request-body cap.
- Synthetic checks и 👍/👎 не заменяют человеческую оценку и достаточно большой production holdout.

## Документация

| Документ | Назначение |
| --- | --- |
| [SOLUTION.md](SOLUTION.md) | Архитектурные решения, альтернативы и компромиссы |
| [EVALUATION.md](EVALUATION.md) | Security-матрица, paired/production/held-out результаты и CI95 |
| [backend/evals/README.md](backend/evals/README.md) | Все команды и методика замеров |
| [PR_DESCRIPTION.md](PR_DESCRIPTION.md) | Готовое краткое описание для pull request |
| [README_STARTER.md](README_STARTER.md) | Исходная документация стартового репозитория |
| [TASK.md](TASK.md) | Исходные требования задания |

---

<div align="center">
  <strong>Для ревью:</strong> начать с <a href="PR_DESCRIPTION.md">PR description</a>, затем посмотреть
  <code>memory.py</code>, <code>chat_storage.py</code>, <code>model_router.py</code> и воспроизвести ручное демо.
</div>
