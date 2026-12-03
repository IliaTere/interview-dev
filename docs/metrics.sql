-- Метрики сравнения моделей и памяти. Запуск: psql "<DSN>" -v ON_ERROR_STOP=1 -f docs/metrics.sql
-- Группы: control — всегда CHAD_MODEL, router — модель по сложности запроса.
-- Демо-ответы в model_calls не попадают.

\set period '30 days'

\echo 'Стоимость на сохранённый ответ (главная метрика)'
-- В числителе все вызовы группы: ответы, классификация, сводки и неудачные попытки.
-- calls_without_cost — вызовы с неизвестной ценой, например таймауты. Если доля заметно
-- различается между группами, выводу о стоимости доверять нельзя.
WITH calls AS (
    SELECT experiment_group,
           sum(cost_rub) AS cost_rub,
           count(*) AS calls,
           count(*) FILTER (WHERE cost_rub IS NULL) AS calls_without_cost
    FROM model_calls
    WHERE experiment_group IS NOT NULL AND created_at > now() - :'period'::interval
    GROUP BY experiment_group
), answers AS (
    SELECT experiment_group, count(*) AS answers
    FROM chat_turns
    WHERE experiment_group IS NOT NULL AND created_at > now() - :'period'::interval
    GROUP BY experiment_group
)
SELECT experiment_group,
       answers,
       round(cost_rub / nullif(answers, 0), 4) AS rub_per_answer,
       calls,
       calls_without_cost
FROM calls LEFT JOIN answers USING (experiment_group)
ORDER BY experiment_group;

\echo 'Оценки ответов'
-- Решение принимаем по доле 👎 с доверительным интервалом, а не по точечной оценке.
SELECT experiment_group,
       count(*) AS answers,
       count(rating) AS rated,
       round(100.0 * count(rating) / count(*), 2) AS rated_percent,
       round(100.0 * count(*) FILTER (WHERE rating = -1) / nullif(count(rating), 0), 2)
           AS negative_percent
FROM chat_turns
WHERE experiment_group IS NOT NULL AND created_at > now() - :'period'::interval
GROUP BY experiment_group
ORDER BY experiment_group;

\echo 'Ошибки и задержка на запрос'
-- Запрос — один attempt_id. Сбой, который закрыла запасная модель, ошибкой не считается.
-- Считаем только ошибки моделей: редкий отказ при сохранении (409, 404) сюда не входит.
-- Задержка — сумма вызовов всех запросов, включая неудачные, поэтому таймауты поднимают p95.
WITH attempts AS (
    SELECT attempt_id,
           experiment_group,
           sum(latency_ms) AS latency_ms,
           coalesce(bool_or(status = 'ok') FILTER (WHERE purpose = 'answer'), false) AS is_answered
    FROM model_calls
    WHERE experiment_group IS NOT NULL AND created_at > now() - :'period'::interval
    GROUP BY attempt_id, experiment_group
)
SELECT experiment_group,
       count(*) AS requests,
       round(100.0 * count(*) FILTER (WHERE NOT is_answered) / count(*), 2) AS error_percent,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms
FROM attempts
GROUP BY experiment_group
ORDER BY experiment_group;

\echo 'Как выбиралась модель'
SELECT route_reason,
       answer_model,
       is_fallback,
       count(*) AS answers,
       count(*) FILTER (WHERE rating = -1) AS negative
FROM chat_turns
WHERE experiment_group IS NOT NULL AND created_at > now() - :'period'::interval
GROUP BY route_reason, answer_model, is_fallback
ORDER BY answers DESC;

\echo 'Память: размер контекста и сводки'
SELECT (SELECT round(avg(prompt_tokens))
        FROM model_calls
        WHERE purpose = 'answer' AND status = 'ok' AND created_at > now() - :'period'::interval)
           AS avg_prompt_tokens,
       (SELECT round(100.0 * count(summary) / nullif(count(*), 0), 2)
        FROM chats
        WHERE deleted_at IS NULL AND revision > 0) AS chats_with_summary_percent,
       (SELECT round(100.0 * count(*) FILTER (WHERE status <> 'ok') / nullif(count(*), 0), 2)
        FROM model_calls
        WHERE purpose = 'summary' AND created_at > now() - :'period'::interval)
           AS failed_summary_percent;

\echo 'Память: оценки до и после первого сжатия'
WITH first_summary AS (
    SELECT chat_id, min(created_at) AS summarized_at
    FROM model_calls
    WHERE purpose = 'summary' AND status = 'ok'
    GROUP BY chat_id
)
SELECT turns.created_at >= first_summary.summarized_at AS is_after_summary,
       count(*) AS answers,
       count(rating) AS rated,
       round(100.0 * count(*) FILTER (WHERE rating = -1) / nullif(count(rating), 0), 2)
           AS negative_percent
FROM chat_turns AS turns
JOIN first_summary USING (chat_id)
WHERE turns.created_at IS NOT NULL
GROUP BY is_after_summary
ORDER BY is_after_summary;
