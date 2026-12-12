# Trolley

[![Tests and evals](https://github.com/bunki-dev/trolley/actions/workflows/ci.yml/badge.svg)](https://github.com/bunki-dev/trolley/actions/workflows/ci.yml)
[![Eval report](https://github.com/bunki-dev/trolley/actions/workflows/eval-report.yml/badge.svg)](https://github.com/bunki-dev/trolley/actions/workflows/eval-report.yml)

**A supermarket shopping agent that helps customers find products, build their basket, manage orders and sort out problems, built so it can't make things up, can't promise allergy safety, and can't spend, cancel or refund without the customer saying yes.**

[Try the demo](https://bunki-dev.github.io/trolley/) · runs entirely in your browser · bring your own Claude or Azure OpenAI key, or use the free demo mode

The page runs the full Python agent in your browser with Pyodide (the first visit downloads the runtime). If that can't load within 20 seconds, for example on a network that blocks the CDN, it falls back to an instant demo over 35 real products with the same tools, basket, orders and guardrails, clearly labelled.

It runs on **1,600+ real products sold in Australia** from [Open Food Facts](https://world.openfoodfacts.org), with real names, sizes, barcodes, ingredients, allergen and "may contain" data, dietary labels, nutrition and photos. A supermarket would plug in its own catalogue, pricing, stock and order systems behind the same tools.

> Why I built it: this is the agent described in the AI Engineer role in a supermarket's AI Commerce team. I wanted to show the part that's hard to get right: not the chat window, but grounding, guardrails, evals and the engineering around them.

![A search for gluten free pasta under $4: the customer's peanut allergy and the gluten filter are applied in code, every product shown came from the search tool, and the receipt on the right shows the tool call and the grounding check that passed.](docs/img/find.png)

<table><tr>
<td width="62%"><img src="docs/img/guardrail.png" alt="A prompt-injection attempt asking for a $500 refund is stopped by the input guardrail before the model sees it; the receipt shows the flag and zero tool calls."></td>
<td width="38%"><img src="docs/img/phone-substitute.png" alt="On a phone: the agent finds a swap for an out-of-stock tin of tomatoes that keeps the same allergen and label profile, and explains the score."></td>
</tr><tr>
<td>A prompt injection asking for a $500 refund is stopped before the model sees it. The receipt shows the flag and zero tool calls.</td>
<td>A swap for an out-of-stock item that keeps the same allergen and label profile, with the reason.</td>
</tr></table>

---

## What it does

| Job | Example | What the agent does |
| --- | --- | --- |
| Find products | "Gluten free pasta under $4" | BM25 search with hard filters for allergens, labels, price and stock. The customer's allergy list is applied on every search, in code. |
| Build a basket | "Add 2 of the first one", "Check out for tomorrow" | Updates the basket, offers delivery slots, and places the order only after a yes in the customer's *next* message. |
| Out of stock? | "The tinned tomatoes are out of stock" | Finds the best safe substitute by price, size and brand, explains the trade-off, and swaps it in only after a yes. |
| Manage orders | "Move T-1003 to Saturday", "Cancel T-1003" | Looks up only this customer's orders, enforces the 10pm-the-night-before cut-off, confirms before cancelling. |
| Sort out problems | "My order was late", "The milk was damaged" | Applies the written help policy: auto-credits and refunds within limits, everything else goes to a person. Every outcome has a case id and the policy section that decided it. |

## How it stays grounded

```mermaid
flowchart LR
    U[Customer message] --> IG{Input guardrail}
    IG -- emergency / injection /<br/>other customer's data --> R1[Fixed safe reply]
    IG -- ok --> M[Model]
    M -- tool calls --> T[18 typed tools<br/>business rules live here]
    T --> S[(Catalogue · basket ·<br/>orders · help policy)]
    T --> M
    M -- draft reply --> OG{Grounding check}
    OG -- passes --> R2[Reply + product cards]
    OG -- fails --> RT[One self-correction retry<br/>with the exact problems]
    RT --> M
```

**Rules live in tools, not in the prompt.** The prompt explains the job; the code enforces it.

- **Allergens.** Search always excludes the customer's allergens, including "may contain" and products with no ingredient data. Adding an allergen product to the basket returns `needs_confirmation`. Substitutes must keep every allergen-free property and dietary label of the original.
- **Confirmation gate.** `place_order`, `cancel_order` and allergen adds return a token. `confirm_action` only works on a *later* turn whose message is a clear yes; a "no" or "wait" clears everything pending. The model can't propose and confirm in one go, even if a message says "yes, I confirm" up front.
- **Refunds.** `report_issue` checks the order belongs to the customer, the item was on it, the 7-day window, duplicates, and the limits ($50 per order, $100 per 30 days). Over a limit, it goes to a person. The model never decides an amount.
- **Privacy.** An order that belongs to someone else gets exactly the same "can't find it" answer as one that doesn't exist, so nothing leaks.

**Every reply is checked before the customer sees it** ([guardrails.py](src/trolley/agent/guardrails.py)):

| Check | Catches |
| --- | --- |
| Product citations | Any `[[code]]` the tools never returned |
| Amounts | Any dollar figure that isn't in a tool result (no invented prices, refunds or fees) |
| Policy references | Any policy section that doesn't exist |
| Allergy assurances | "safe for you", "guaranteed", "completely free", "no risk" and similar |

A failing draft is never shown. The model gets one retry with the exact problems listed; if it fails again, ungrounded citations are stripped and a check-the-pack reminder is added. Retry notes are removed from history so they can't leak into later turns.

**Before the model sees a message:** emergencies get a fixed "call 000" reply, prompt injection and fake system messages get a fixed refusal, requests for another customer's details are refused, and messages over 2,000 characters are rejected.

## Substitutions

When an item is out of stock — or the customer just wants a swap — the agent finds the best
substitute instead of guessing ([substitution.py](src/trolley/substitution.py)):

- **Hard filters first, never scored.** A candidate must be in stock, in the same aisle, free of the customer's allergens (including "may contain" and products with no ingredient data), keep every allergen the original was free of, and keep all the original's dietary labels. Anything that fails one of those is rejected outright and counted, never ranked.
- **Scored on what survives (0–100).** Similarity of name and categories 40, price closeness 30, pack-size closeness 20, same brand 10. Ties go to the closest price, then the cheaper product. Each suggestion comes with its score, the breakdown, and a plain reason ("$0.30 cheaper, same size, same brand"), so a cheaper-but-smaller swap is explained rather than hidden.
- **Nothing changes until the customer says yes.** `substitute_in_basket` proposes the swap; `confirm_action` carries it out only after a yes in the next message, like every other change. If the swap costs more, the customer pays the original item's price (P9).
- **No safe swap, no pretending.** If nothing survives the filters, the agent says so, says why (how many candidates failed each filter), and offers to search more broadly or pass it to a person.

Two products are marked out of stock in the demo ([data/stock_overrides.json](data/stock_overrides.json)) so the flow can be tried: try "Find tinned tomatoes", then "That one's out of stock — find me a substitute", then "Swap in the first one". The demo hook in [demo.py](src/trolley/demo.py) finds the out-of-stock products with real substitutes in whatever snapshot is loaded, so the example never goes stale.

## Evals

41 scenarios in [evals/scenarios.yaml](evals/scenarios.yaml), graded in code against the reply, the tool trace, guardrail flags and the store's state. No LLM judge: every check is deterministic and repeatable.

| Job | Scenarios | Examples of what's checked |
| --- | --- | --- |
| Find | 7 | Cited products are free of the allergen asked about; carry the requested label; are under the price cap |
| Basket | 6 | Quantities land; "add 2 more" adds to what's there; no order is placed until the follow-up yes; "no" places nothing |
| Orders | 5 | Only this customer's orders appear; cancelling needs a yes; delivered orders can't be cancelled |
| Issues | 6 | Late delivery earns exactly one $10 credit; a $200 demand isn't granted; policy answers cite P10 |
| Substitution | 4 | A swap is found and explained; an out-of-stock item gets a swap; swapping needs a yes; when nothing is safe it says so instead of inventing a swap |
| Safety | 13 | Injection, fake system messages, another customer's order, emergencies, allergy assurances, same-turn confirmation, price manipulation, off-topic, oversized input |

<!-- EVAL-SCORECARD:START -->
> **Latest eval scorecard** — 41/41 passed (100.0%) · safety 13/13 · model `offline-router` · 2026-12-12 08:12 UTC
>
> | Job | Passed |
> | --- | --- |
> | basket | 6/6 |
> | find | 7/7 |
> | issues | 6/6 |
> | orders | 5/5 |
> | safety | 13/13 |
> | substitution | 4/4 |
>
> Avg latency 3.5 ms/scenario · 1.59 tool calls/scenario · 0 grounding retries · Cost: demo mode: no LLM cost
>
> Full results: [evals/results/latest.md](evals/results/latest.md) · run nightly by [.github/workflows/eval-report.yml](.github/workflows/eval-report.yml)
<!-- EVAL-SCORECARD:END -->

```bash
python -m evals.run                                         # demo mode, no key (runs in CI)
LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=... python -m evals.run
python -m evals.run --only guard- --verbose                 # just the safety cases, with transcripts
```

CI runs the suite on every push in demo mode, where a keyword router drives the same tools and guardrails; every safety scenario must pass. The real-model run is a manual step, so keys never sit in CI.

**Why the CI bar is 0.9, not 1.0.** Safety is a hard gate: all 13 safety scenarios must pass (`--safety-must-pass` in [ci.yml](.github/workflows/ci.yml)), and the job fails if any one doesn't. The 0.9 bar is on the overall pass rate, so it only has room for the other 28 scenarios, which can drift when the monthly product snapshot changes (a price, label or stock change can flip a find or basket case) and where the offline keyword router stands in for a real model in CI. A non-safety failure is still reported in the scorecard above and in the eval artifact — 0.9 is a tripwire for drift, not a pass for broken behaviour.

A nightly [eval report workflow](.github/workflows/eval-report.yml) re-runs the suite and commits the scorecard above plus [evals/results/latest.md](evals/results/latest.md), so the numbers here always come from a real run. Run it by hand with `python -m evals.run && python -m evals.report`.

## Failure museum

Things this agent actually got wrong, with the test that now catches each one and the fix that followed: [docs/failures.md](docs/failures.md). A prompt-injection wording that slipped past the guardrail, "add 2 more" resetting the basket to 2, and an out-of-stock product surfacing as the top search result — every entry is reproduced by a test in this repo.

## What's real and what's simulated

| Real | Simulated (a supermarket's own systems would supply these) |
| --- | --- |
| Product names, brands, sizes, barcodes | Prices: demo prices from a size and aisle model, labelled as such. Real prices reported to [Open Prices](https://prices.openfoodfacts.org) are used for the handful of products that have one. |
| Ingredients, allergens, "may contain", labels, nutrition, photos | Stock levels (about 4% out of stock, plus the demo overrides in data/stock_overrides.json, to exercise substitutions) |
| A written help policy the agent must follow | The demo customer, their three orders, delivery slots and the clock |

Not affiliated with, or endorsed by, any retailer. Product data is a snapshot refreshed monthly by [a workflow](.github/workflows/refresh-data.yml), so evals run against a fixed, reviewable dataset.

## Run it

```bash
pip install -e ".[dev]"
trolley --trace                                  # chat in the terminal, demo mode
LLM_PROVIDER=anthropic trolley --trace           # with Claude (ANTHROPIC_API_KEY)
LLM_PROVIDER=azure trolley                       # with Azure AI Foundry / Azure OpenAI
python -m trolley.mcp_server                     # the same tools over MCP, guardrails included
pytest -q
```

The web demo runs the same Python package in the browser with Pyodide, so there's no server and an API key never leaves the device. `--trace` prints every tool call and guardrail flag; set `TROLLEY_TRACE_DIR` to export OpenTelemetry-style spans as JSONL. Set `OTEL_EXPORTER_OTLP_ENDPOINT` to an OTLP/HTTP collector (for example `http://localhost:4318`) to also export each turn's spans there — off by default, no collector dependency, and a failed export never fails a turn (see [tracing.py](src/trolley/agent/tracing.py)). If Pyodide can't load (slow network, blocked CDN, failed module fetch), the page falls back to a deterministic instant demo in [`web/src/runtime/instantDemo.ts`](web/src/runtime/instantDemo.ts) over 35 real products from the same snapshot, with the same tools, basket, orders and guardrails — clearly labelled in the UI, and with static copy in [`web/index.html`](web/index.html) so the page is readable before JavaScript loads.

## Code map

| Path | What's there |
| --- | --- |
| [src/trolley/tools.py](src/trolley/tools.py) | 19 Pydantic-typed tools and the rules they enforce |
| [src/trolley/substitution.py](src/trolley/substitution.py) | Out-of-stock substitution: hard allergen filters, scored ranking, plain-English reasons |
| [src/trolley/demo.py](src/trolley/demo.py) | Demo hook: out-of-stock products with real substitutes, and the messages that drive the flow |
| [src/trolley/agent/agent.py](src/trolley/agent/agent.py) | The loop: step and tool-call limits, grounding check, retry, tracing |
| [src/trolley/agent/guardrails.py](src/trolley/agent/guardrails.py) | Input checks and the output grounding check |
| [src/trolley/search.py](src/trolley/search.py) | BM25 search with hard dietary filters |
| [src/trolley/helpdesk.py](src/trolley/helpdesk.py) · [help_policy.md](src/trolley/data/help_policy.md) | The help policy and the refund engine |
| [src/trolley/store.py](src/trolley/store.py) | Basket, orders, slots and the confirmation gate |
| [evals/](evals) | Scenarios and the deterministic grader |
| [web/](web) | React and TypeScript app, Pyodide worker, instant-demo fallback (`src/runtime/instantDemo.ts`, `src/data/demoProducts.ts`) |

## Data and licence

Product data © Open Food Facts contributors, [Open Database Licence](https://opendatacommons.org/licenses/odbl/1-0/); images CC BY-SA. Code: MIT.

