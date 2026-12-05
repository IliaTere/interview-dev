# Reliable chat memory and optimal model routing

## Summary

- Replaces count-only context trimming with pair-safe, token-budgeted context and versioned summaries.
- Stores summary state atomically with each saved turn and retries a changed revision once against fresh history.
- Adds deterministic model routing: simple requests use `CHAD_FAST_MODEL`; code, long and analytical requests use `CHAD_MODEL`.
- Exposes model, route reason, main/summary latency and token usage in API metadata and structured logs.
- Preserves manual `memory_limit` and `model_mode=default` as compatibility/control modes.
- Adds responsive chat layout, mobile navigation drawer and summary-aware latency display.

## Validation

- 63 backend tests, including PostgreSQL integration, adversarial inputs, access control and concurrency.
- 12 frontend tests, type-check and production build.
- Security coverage: IDOR, SQLi/SSTI/RCE strings, XSS escaping, upstream override, secret/log leakage, replay and race cases.
- Failure injection: summary timeout rollback and retry, concurrent compaction, deletion during generation, oversized current message.
- Responsive browser checks: desktop, 320×568 and 568×320; fixed composer, overflow checks, keyboard focus trap and Escape handling.

## Measured evidence

### Routing

Paired real-Chad run, 24 pairs, 64/64 HTTP 200 across the complete original suite:

- all/simple/complex quality checks matched baseline in that run;
- simple-request mean cost reduced by 87.2% and HTTP mean by 82.2%;
- overall cost reduced by 21.5%, but the complex subgroup CI crossed zero;
- overall p95 did not improve, so no claim is made for long-response tail latency.

### Memory

Accelerated paired suite: auto memory passed 8/8 final checks versus 0/8 for manual 10.

Production-threshold run with recent turns 12 and summary batch 6:

- two real 20-turn conversations;
- auto memory updated summary only on turn 19 and finished with summary revision 6;
- auto retained all 11 checked fact groups; manual 10 missed 10;
- full-dialogue auto cost was 0.4690 ₽ versus 0.2023 ₽, with 32.04 s versus 27.66 s total HTTP time.

Memory therefore demonstrates better long-context completeness at an explicit cost/latency tradeoff, not cost savings.

Frozen held-out with disjoint IDs and recorded SHA-256 completed with 48/48 HTTP 200 and no product/dataset tuning afterwards:

- routing: 18/18 quality checks in both arms, 34.7% lower mean cost and 53.9% lower HTTP mean;
- memory: strict automatic score 4/6 versus 0/6; human review 5/6 after identifying a language-sensitive checker false negative;
- one genuine limitation remains: an archived injection caused the summarizer to return a refusal instead of facts, destroying early context. The proposed summary-validation/fallback increment is documented rather than silently tuned into the held-out result.

## Intentional limits

- Approximate token estimator, full transcript responses and no transcript pagination yet.
- No live cross-tab synchronization or distributed same-turn coordination.
- No rate limiting, CSP/security-header set or production A/B bucketing infrastructure.
- Synthetic quality checks are useful release evidence, not a substitute for production holdout and blind human review.

## Documentation

- `SOLUTION.md`: architecture, alternatives, tradeoffs and rollout metrics.
- `EVALUATION.md`: security matrix, paired results, production 12/6 run and proof criteria.
- `backend/evals/README.md`: reproducible evaluation commands.

## Run

```bash
cp .env.example .env
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run uvicorn main:app --host 127.0.0.1 --port 8000

cd ../frontend
bun install --frozen-lockfile
bun run dev
```
