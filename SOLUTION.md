# Демонстрация решения

## Исходные проблемы

- Ограничение по количеству сообщений не учитывало длину реплик и могло начать контекст с `assistant` без соответствующего вопроса.
- При росте истории ранние факты терялись, а сохранённая сводка зависела от конкурентных запросов и ошибок upstream.
- Конфликт ревизий обнаруживался только после вызова модели: параллельная вкладка могла вызвать ещё один платный ответ.
- POST возвращал всю историю, поэтому стоимость ответа росла вместе с чатом даже при коротком новом ходе.
- `CHAD_MODEL` обслуживал и простые, и сложные запросы без контрольной группы, fallback и постоянной истории стоимости вызовов.
- Непустой refusal мог быть записан как summary и уничтожить ранние факты.

## 1. Память диалога

`backend/services/memory.py` строит контекст на сервере:

- текущий вопрос сохраняется полностью, даже если превышает приблизительный токен-бюджет;
- прошлые реплики добавляются только целыми парами `user + assistant`;
- старые ходы компактизируются пачками, а не через дополнительный вызов на каждом сообщении;
- `summary_revision` связывает сводку с конкретным префиксом истории;
- в auto-режиме читается только суффикс после `summary_revision`, в manual — ограниченный хвост истории;
- текст сводки явно обозначен как справочные данные, а не инструкции.

В сохранённых чатах summary и её ревизия находятся в PostgreSQL и не принимаются от клиента. Полная видимая переписка остаётся в `chat_turns`; компактизируется только контекст для модели.

### Ошибка summary не отменяет основной ответ

`backend/services/summary_policy.py` отклоняет пустые, слишком длинные, содержащие NUL и типичные refusal-ответы. При ошибке upstream или валидации summary:

1. новая сводка не записывается;
2. основной ответ получает старую summary и ограниченный набор свежих целых ходов;
3. `summary_retry_revision` откладывает следующую попытку на пять ходов;
4. полный transcript остаётся доступен пользователю.

Это graceful degradation, а не утверждение, что память осталась полной. Ранние факты, не вошедшие в старую summary или свежий хвост, могут временно отсутствовать в контексте модели.

Успешная новая summary сохраняется **до** основного ответа с CAS по `summary_revision` и проверкой владельца lease. Поэтому уже оплаченная компактизация не теряется при ошибке основной модели. Ход и его generation metadata записываются отдельной короткой транзакцией.

## 2. ConversationService и конкурентность

`backend/services/conversation.py` отвечает за orchestration, а `backend/services/chat_storage.py` — за persistence и короткие транзакции.

### Инварианты

- На один чат одновременно выполняется не более одного нового хода.
- До обращения к модели короткая транзакция блокирует строку чата и устанавливает `pending_turn_id` и `pending_until`.
- Активный lease даёт `409 chat_busy` до второго upstream-вызова.
- DB lock не удерживается во время HTTP-запроса к модели.
- Истёкший lease можно перехватить; поздний ответ не может сохраниться после окончания срока или смены владельца.
- Завершение повторно проверяет `revision`, `pending_turn_id` и `pending_until`.
- При ошибке снимается только собственный lease; чужой новый запрос не затрагивается.
- Повтор сохранённого UUID возвращает тот же ответ без модели. Тот же UUID с другим текстом даёт `409 turn_conflict`.

Lease рассчитан на summary, основной вызов и один fallback: `CHAD_TIMEOUT_SECONDS * 3 + 10` секунд. Это координация через общую PostgreSQL, поэтому она работает и между backend-инстансами. Очередь ожидания сознательно не реализована: клиент получает понятный `chat_busy`, сохраняет ввод и может повторить запрос.

### Delta вместо полного transcript

`POST /api/chats/{chat_id}/messages` возвращает `chat`, `position` и два сообщения нового хода. Если позиция не следует за локальной историей, frontend перечитывает чат через GET. Это сохраняет корректность после работы в другой вкладке и убирает полный transcript из каждого успешного POST.

GET пока возвращает полную историю: cursor pagination оставлен в следующих инкрементах.

## 3. Оптимальная модель и измеримый эксперимент

`backend/services/model_router.py` выполняет детерминированный routing без дополнительного LLM-классификатора:

| Условие | Модель | Причина |
| --- | --- | --- |
| Короткий простой запрос | `CHAD_FAST_MODEL` | `simple_request` |
| Более 1200 символов | `CHAD_MODEL` | `long_request` |
| Код, SQL, traceback | `CHAD_MODEL` | `code_request` |
| Архитектура, анализ, оптимизация, debug | `CHAD_MODEL` | `complex_request` |
| Многошаговый структурированный запрос | `CHAD_MODEL` | `multi_step_request` |
| Явный режим «Основная» | `CHAD_MODEL` | `default` |
| Автоматическая контрольная группа | `CHAD_MODEL` | `control` |

### Sticky control

SHA-256 от `optimal-model-v1:{user_id}` стабильно назначает пользователя в `control` или `router`. Доля control задаётся `CHAD_CONTROL_PERCENT` (по умолчанию 50):

- `0` — весь автоматический трафик в router;
- `100` — весь автоматический трафик в control;
- пустой `CHAD_FAST_MODEL` отключает эксперимент и routing.

Control — это не ручной выбор в UI: группа назначается сервером и сохраняется в ходе и вызовах. Ручной `model_mode=default` имеет `route_reason=default` и должен быть исключён из A/B-отчёта. Долю и версию эксперимента нельзя менять посреди сравнения без нового анализа когорт.

### Один fallback

При timeout, unavailable или model error в автоматическом router-режиме выполняется один запрос к другой модели. Auth/quota ошибки не повторяются. Control и ручной default не используют fallback, чтобы сохранить базовый путь.

Ответ содержит фактическую модель, `is_fallback` и суммарную upstream latency попыток. Стоимость обеих попыток остаётся в метриках; fallback не скрывает дополнительный расход.

## 4. Постоянные метрики и оценки

`backend/services/call_metrics.py` записывает main/summary/failed/fallback вызовы в `model_calls`:

- `chat_id`, клиентский `turn_id`, уникальный `attempt_id` HTTP-попытки;
- `experiment_group`, `purpose`, `model`, `status`;
- prompt/cached/completion tokens;
- `cost_rub`, `latency_ms`, `created_at`.

Текст переписки и API key там не хранятся. Неизвестный тариф или usage дают `cost_rub=NULL`, а не ноль. Ошибка записи телеметрии логируется и не заменяет основной ответ ошибкой. Старые JSON-логи `chat.metrics` сохранены.

`chat_turns` дополнительно содержит `answer_model`, `route_reason`, `is_fallback`, `experiment_group` и `rating`. 👍/👎 отправляются через `PUT /api/chats/{chat_id}/turns/{turn_id}/rating`; повторный клик снимает оценку. API проверяет владельца чата, UI делает optimistic update с rollback и не дублирует запрос при повторном клике во flight.

## Как измерять production-эффект

1. До запуска зафиксировать quality rubric, допустимую non-inferiority margin, длительность и размер выборки.
2. Считать стоимость всех main/summary/fallback попыток, связанных с успешным ходом, а не только последней успешной модели.
3. Сравнить control/router по `experiment_group`, исключив ручной `route_reason=default`.
4. Основная метрика — стоимость успешного ответа при заранее заданном качестве. Дополнительные — error rate, p50/p95 HTTP latency, доля fallback, summary overhead и рейтинги.
5. HTTP latency измерять отдельно в access-логах/APM: `model_calls.latency_ms` — upstream-время конкретного вызова.
6. Стратифицировать по `route_reason` и длине диалога. Не выдавать 👍/👎 за беспристрастную оценку: это выборка добровольных оценок.
7. Добавить слепую человеческую разметку образца. Для редких качественных различий нужны сотни или тысячи наблюдений, а не десятки.

Пример базового отчёта по успешным автоматическим ходам:

```sql
WITH eligible_turns AS (
    SELECT chat_id, id, experiment_group, rating
    FROM chat_turns
    WHERE experiment_group IS NOT NULL
      AND route_reason <> 'default'
), turn_costs AS (
    SELECT
        t.experiment_group,
        t.rating,
        SUM(mc.cost_rub) AS cost_rub,
        BOOL_OR(mc.cost_rub IS NULL) AS has_unknown_cost
    FROM eligible_turns t
    LEFT JOIN model_calls mc
      ON mc.chat_id = t.chat_id AND mc.turn_id = t.id
    GROUP BY t.chat_id, t.id, t.experiment_group, t.rating
)
SELECT
    experiment_group,
    COUNT(*) AS successful_answers,
    AVG(cost_rub) FILTER (WHERE NOT has_unknown_cost) AS cost_per_success,
    AVG((rating = 1)::int) FILTER (WHERE rating IS NOT NULL) AS helpful_share,
    COUNT(rating) AS ratings_count
FROM turn_costs
GROUP BY experiment_group;
```

Здесь учитываются и неудачные попытки, если после retry тот же `turn_id` сохранился. Полностью брошенные запросы без сохранённого хода нужно отдельно посчитать из `model_calls`, чтобы не потерять их стоимость. `NULL`-стоимость исключается из среднего, а не маскируется нулём. Для production-вывода этот запрос нужно дополнить фильтром периода, доверительными интервалами и quality-меткой.

## Что показали предыдущие real-Chad замеры

Зафиксированный ранее paired/held-out набор показал снижение стоимости и latency у routing, особенно на простых запросах, при равных objective checks. Auto memory сохраняла ранние факты, но стоила дороже manual из-за summary. Подробности и CI95 находятся в [EVALUATION.md](EVALUATION.md).

Эти цифры **не являются повторным real-Chad benchmark текущей версии**. Последующие lease, fallback, persistent metrics и summary degradation проверены интеграционными тестами с подменённым Chad API; перед production rollout нужен новый frozen eval.

## Почему не альтернативы

- **RAG/vector DB:** избыточны для линейной истории одного чата и требуют отдельной оценки retrieval quality.
- **LLM-classifier перед каждым запросом:** добавляет стоимость и задержку именно простым запросам.
- **DB lock на время вызова модели:** удерживает соединение с БД и плохо масштабируется; короткий lease решает координацию без этого.
- **Автоматически повторять генерацию после конфликта:** тратит дополнительный upstream-вызов и усложняет стоимость retry. Теперь конфликт предотвращается до модели, а повтор выполняет клиент с сохранённым вводом.
- **Сводка после каждого хода:** увеличивает число вызовов; batching снижает overhead, а overflow запускает компактизацию раньше.

## Осознанно за скоупом

- Точный tokenizer каждого провайдера и автоматическая синхронизация тарифов.
- Cursor pagination GET и live-синхронизация вкладок/устройств.
- Чанкованная первичная компактизация очень большого legacy transcript.
- Precompute summary и полноценная очередь ожидания активного хода.
- Rate limiting, request-body cap, CSP и security headers.
- Единый persistent experiment для stateless `/api/chat`; сейчас он относится к сохранённым `/api/chats`.

## Запуск и проверка

1. Настроить `.env` по `.env.example`, применить `uv run --locked alembic upgrade head`.
2. Запустить backend/frontend по README. Простой вопрос выберет fast model, код или анализ — основную; 👍/👎 сохраняются после перезагрузки.
3. Для быстрой демонстрации summary без Chad установить `CHAT_MODE=demo`, `CONTEXT_RECENT_TURNS=1`, `SUMMARY_BATCH=1` и отправить три сообщения. В третьем `summary_revision` станет `1`.
4. Выполнить проверки из README на отдельной PostgreSQL test database. Текущий regression: **79 backend-тестов и 16 frontend-тестов**, Ruff, type-check и production build.
