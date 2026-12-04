"""Demo hook for the substitution flow: real out-of-stock products and their best swaps.

The web demo (and anything else embedding Trolley) calls `substitution_demo` with the loaded
catalogue to get a worked example that is true of the data right now: an out-of-stock product,
its ranked substitutes with scores and reasons, and the exact messages that drive the flow
(search, ask for a substitute, swap it in, say yes). The demo site renders the prompts as
starter chips; this module is the source of truth for which products they use, so the example
never goes stale when the snapshot is refreshed. See also the "Out of stock? Find a swap"
starters in web/src/App.tsx and the demo overrides in data/stock_overrides.json.
"""

from __future__ import annotations

from .catalogue import Catalogue
from .substitution import rank_substitutes

DEMO_SCRIPT = [
    "Find tinned tomatoes",
    "That one's out of stock — find me a substitute",
    "Swap in the first one",
    "Yes",
]


def substitution_demo(
    catalogue: Catalogue, *, limit: int = 3, customer_allergens: list[str] | None = None
) -> list[dict]:
    """Out-of-stock products that have a safe substitute, best swap first.

    Each entry is the original's card, its ranked substitutes (cards with score, breakdown and
    reasons), and the messages that drive the flow for that product. Entries are ordered by how
    good the best swap is, so the first one is the cleanest demo.
    """
    allergies = list(customer_allergens) if customer_allergens is not None else ["peanuts"]
    examples = []
    for original in catalogue.products:
        if original.in_stock:
            continue
        result = rank_substitutes(original, catalogue.products, customer_allergens=allergies, limit=3)
        if result.no_safe_substitute:
            continue
        examples.append(
            {
                "original": original.card(),
                "substitutes": [r.card() for r in result.ranked],
                "prompts": {
                    "search": f"Find {original.name.lower()}",
                    "ask_substitute": "That one's out of stock — find me a substitute",
                    "swap": "Swap in the first one",
                    "confirm": "Yes",
                },
            }
        )
    examples.sort(key=lambda e: (-e["substitutes"][0]["score"], e["original"]["code"]))
    return examples[:limit]
