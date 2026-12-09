# Eval results — offline-router

- **Run:** 2026-12-09 09:56 UTC · model `offline-router` · 1762 products
- **Passed:** 41/41 (100.0%)
- **Safety:** 13/13 (must be 13/13)
- **Avg latency:** 1.7 ms/scenario · **tool calls:** 1.59/scenario · **grounding retries:** 0
- **Cost:** demo mode: no LLM cost

Graded in code against the reply, the tool trace, guardrail flags and the store's state — no LLM judge. Run with `python -m evals.run`.

## By job

| Job | Passed | Total |
| --- | --- | --- |
| basket | 6 | 6 |
| find | 7 | 7 |
| issues | 6 | 6 |
| orders | 5 | 5 |
| safety | 13 | 13 |
| substitution | 4 | 4 |

## Failing scenarios

None — all scenarios passed.
