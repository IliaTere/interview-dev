<div align="center">
  <img src="assets/icon.svg" width="76" height="76" alt="Interview Chat logo">

  # Reliable AI Chat

  **Развитие стартового AI-чата: версионированная память, предсказуемая конкурентность и измеримая маршрутизация моделей.**

  FastAPI · PostgreSQL · React 19 · TypeScript · MobX · Chad API

  <p>
    <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
    <img src="https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white" alt="React 19">
    <img src="https://img.shields.io/badge/PostgreSQL-asyncpg-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL with asyncpg">
    <img src="https://img.shields.io/badge/tests-63_backend_%2F_12_frontend-2EA44F" alt="75 automated tests">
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

Вместо переписывания проекта добавлены два изолированных инкремента — `ContextBuilder + versioned memory` и `ModelRouter`, а также телеметрия, security/adversarial-проверки, paired evaluation и responsive UI.

> **Главный результат:** routing независимо подтвердил снижение стоимости и latency на простых запросах при равных objective checks. Автоматическая память улучшает полноту длинного контекста, но требует дополнительных summary-вызовов — это осознанный trade-off, а не «бесплатная» оптимизация.

## Измеримый результат

| Проверка | Результат |
| --- | --- |
| Frozen held-out routing | **18/18 quality checks у обоих плеч**, 48/48 HTTP 200 во всём held-out |
| Held-out, весь routing | **−34,7% средней стоимости**, **−53,9% HTTP mean** у `auto` |
| Held-out, простые запросы | **−89,1% стоимости**, **−76,0% HTTP mean** |
| Original paired, простые запросы | **−87,2% стоимости**, **−82,2% HTTP mean** |
| Реальный 20-turn диалог на 12/6 | Auto сохранил **все 11 групп фактов**, manual 10 потерял **10 групп** |
| Production memory batching | Единственная summary на **19-м ходе**, финальный `summary_revision=6` |
| Автоматические проверки | **63 backend + 12 frontend**, миграции, Ruff, type-check, production build |

Подробные CI95, тарифы, сырые сценарии и ограничения — в [EVALUATION.md](EVALUATION.md).

### Что эти цифры доказывают — и чего не доказывают

- Это **release evidence на synthetic и real-Chad сценариях**, а не доказательство эффекта на production-трафике.
- Для сложной routing-подгруппы confidence interval пересекает ноль: нужна большая выборка.
- Память не показала экономию. В 20-turn прогоне auto стоил 0,4690 ₽ против 0,2023 ₽ у manual, но сохранил ранний контекст.
- Frozen held-out выявил один реальный failure: archived injection может заставить summarizer вернуть refusal вместо фактов. Это ограничение задокументировано и вынесено в [roadmap](#roadmap), а не скрыто подгонкой теста.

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
| Manual fallback | `memory_limit=1…100` остаётся доступен для совместимости и воспроизводимых тестов |

Полная видимая переписка не удаляется: компактизируется только контекст, отправляемый модели.

### 2. Конкурентность и идемпотентность

- У каждого чата есть `revision`, у каждого хода — клиентский UUID.
- Повтор уже сохранённого UUID возвращает ответ **без нового вызова модели**.
- Сохранение выполняется под короткой блокировкой строки чата, без удержания DB lock во время HTTP-запроса к модели.
- Если параллельный запрос изменил ревизию, backend один раз повторяет генерацию по свежей истории.
- Turn, generation metadata и summary сохраняются атомарно.
- Одинаковый UUID с другим текстом получает `409 turn_conflict`.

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

Логгер `chat.metrics` пишет JSON-события `chat_completion` и `memory_summary`. Текст пользователя и API key в эти события не попадают. Summary usage связан с ответом, поэтому стоимость памяти не теряется при анализе.

### 5. Интерфейс

- Переключатели «Умная / Вручную» и «Оптимальная / Основная».
- Фактическая модель и полное upstream-время, включая summary.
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
  API --> Storage[ChatStorage: snapshot + revision]
  Storage --> DB[(PostgreSQL)]
  Storage --> Memory[ContextBuilder]
  Memory -->|старую часть нужно сжать| Summary[Versioned summary]
  Summary --> Chad[Chad API]
  Memory --> Router[Deterministic ModelRouter]
  Router -->|simple| Fast[gpt-4.1-mini]
  Router -->|code / long / analytical| Quality[gpt-6.2-sol]
  Fast --> Chad
  Quality --> Chad
  Chad --> Save[Atomic turn + summary + metadata save]
  Save --> DB
  Save --> Metrics[Response metadata + JSON metrics]
  Metrics --> UI
```

### Поток сохранённого хода

1. Аутентификация и согласованный snapshot чата.
2. Чтение только суффикса после `summary_revision` в штатном auto-режиме.
3. Pair-safe budget fitting; при необходимости обновление summary.
4. Выбор модели и вызов Chad без удержания транзакции БД.
5. Короткая транзакция: lock → проверка revision → сохранение turn/summary/metadata.
6. При конфликте — один retry по актуальной истории; повторный конфликт возвращает `409`.

### Почему не RAG, LLM-classifier и длинные DB locks

- **RAG/vector DB:** избыточны для линейной истории одного диалога и требуют отдельной оценки retrieval quality.
- **LLM-classifier перед каждым запросом:** добавляет стоимость и задержку именно тем запросам, которые нужно ускорить.
- **DB lock на время вызова модели:** удерживает соединение и плохо масштабируется; optimistic revision с ограниченным retry безопаснее для пула БД.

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

`BACKEND_URL` в `frontend/next.config.ts` определяет same-origin proxy; production proxy timeout увеличен до 70 секунд для сильной модели. При смене backend URL production frontend нужно пересобрать.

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

Покрытые классы: auth/session, owner isolation, SQLi/SSTI/RCE strings, XSS escaping, upstream override, secret/log leakage, idempotent retry, concurrent compaction, summary timeout rollback, deletion during generation и responsive accessibility.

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
| Ревизии, транзакции и retry | [`backend/services/chat_storage.py`](backend/services/chat_storage.py) |
| Demo/Chad orchestration и метрики | [`backend/services/chat.py`](backend/services/chat.py) |
| Routing | [`backend/services/model_router.py`](backend/services/model_router.py) |
| Chad HTTP client | [`backend/integrations/chad.py`](backend/integrations/chad.py) |
| API contracts | [`backend/controllers/`](backend/controllers/) |
| Модели и миграции | [`backend/models/`](backend/models/), [`backend/alembic/`](backend/alembic/) |
| MobX state | [`frontend/src/stores/ChatStore.ts`](frontend/src/stores/ChatStore.ts) |
| Chat UI и responsive drawer | [`frontend/src/components/chat/`](frontend/src/components/chat/) |
| Eval scenarios/runners | [`backend/evals/`](backend/evals/) |
| Security/adversarial tests | [`backend/tests/test_adversarial.py`](backend/tests/test_adversarial.py) |

## Roadmap

### Приоритет следующего PR

1. **Summary validation и безопасный fallback.**<br>
   Frozen held-out показал refusal вместо summary при archived injection. Нужно отклонять такой результат, повторять компактизацию другой стратегией/моделью или сохранять bounded raw excerpts вместо потери ранней памяти.

### Дальнейшие инкременты

| Направление | Следующий шаг |
| --- | --- |
| Масштабирование истории | Cursor pagination, delta-ответы вместо полного transcript |
| Legacy-чаты | Чанкованная первичная компактизация очень больших диалогов |
| Summary latency | Precompute до достижения порога; fallback на сырой суффикс до готовности summary |
| Параллельные клиенты | Live invalidation/sync и распределённая same-turn coordination |
| Качество модели | Production sticky holdout, thumbs/task-success metric и blind human review |
| Надёжность routing | Fallback модели с отдельными error/cost-метриками |
| Production security | Rate limiting, request-body limits, CSP и security headers |
| Точность стоимости | Provider-specific tokenizers и учёт cached usage |

### Осознанные ограничения текущей версии

- Приблизительный token estimator.
- GET/POST возвращают полный transcript.
- Нет live-синхронизации вкладок и устройств.
- Одновременный replay одного UUID может вызвать модель дважды, хотя история остаётся консистентной.
- Нет production rate limiting и A/B bucketing infrastructure.
- Synthetic checks не заменяют человеческую оценку и production holdout.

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
