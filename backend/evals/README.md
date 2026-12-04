# Paired evaluation

Запуск из `backend/` при работающем `CHAT_MODE=chad` backend:

```bash
uv run python -m evals.run \
  --base-url http://127.0.0.1:3000 \
  --suite all \
  --repeats 2 \
  --output evals/results/chad-paired.json
```

Для короткой проверки инструмента:

```bash
uv run python -m evals.run --suite router --repeats 1 --limit 1
```

Переменные `CHAD_API_KEY`, `CHAD_MODEL` и `CHAD_FAST_MODEL` должны быть заданы. Тарифы загружаются из `GET {CHAD_API_BASE_URL}/models`; ключ и текст реальной переписки в результат не записываются. Все входы сценариев синтетические.

## Сравнения

- `router`: candidate `model_mode=auto` против baseline `model_mode=default`; у обоих `memory_limit=1`, чтобы память не влияла на эксперимент.
- `memory`: candidate auto memory против baseline `memory_limit=10`; одинаковые фиксированные transcripts, `model_mode=auto` у обоих.
- Порядок candidate/baseline чередуется между сценариями.

Для memory-набора backend запускается с `CONTEXT_RECENT_TURNS=2` и `SUMMARY_BATCH=2`, чтобы компактизация происходила на коротком синтетическом transcript. Это ускоренная проверка механизма, а не оценка production-порогов.

## Метрики

- Качество: детерминированные обязательные факты, запрещённые строки, regex и JSON-проверки. Это не полноценный LLM/ human quality score.
- HTTP latency: время полного ответа через выбранный `--base-url`.
- Upstream latency: основной вызов модели плюс последовательный summary-вызов.
- Стоимость: основной и summary usage × актуальные тарифы Chad. Cached-токены не выделены в usage, поэтому расчёт является верхней оценкой без скидки кеша. Также считается стоимость успешного ответа с учётом стоимости неудачных вызовов.
- Paired bootstrap 2000 resamples для reduction CI95, Wilson interval для pass rate.

`backend/evals/results/` исключён из Git. Агрегированный отчёт и ограничения выводов — в корневом `EVALUATION.md`.

## Production memory 12/6

Для двух живых 20-ходовых диалогов с переносом summary state между запросами:

```bash
# На отдельном backend должны быть CONTEXT_RECENT_TURNS=12 и SUMMARY_BATCH=6.
uv run python -m evals.production_memory \
  --base-url http://127.0.0.1:8002 \
  --repeats 1 \
  --output evals/results/production-memory.json
```

Runner измеряет стоимость и latency всего диалога, фиксирует ходы обновления summary и проверяет финальный набор ранних/поздних фактов.

## Frozen held-out

24 сценария с ID, не пересекающимися с исходным paired-набором:

```bash
uv run python -m evals.run \
  --base-url http://127.0.0.1:8003 \
  --dataset heldout \
  --suite all \
  --repeats 1 \
  --output evals/results/heldout.json
```

SHA-256 файла dataset записывается в результат. После held-out запуска продуктовый код по его ответам не подгоняется; провалы входят в отчёт как ограничения.
