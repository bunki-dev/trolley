"""Out-of-stock substitution: find the best safe swap for a product, and explain the choice.

The rules live here, not in the prompt. A candidate is only ever *scored* after it passes every
hard filter; a candidate that fails one is rejected outright, never ranked, and never suggested:

1. Same aisle, in stock, and not the original product.
2. Free of the customer's allergens, strictly: "contains", "may contain" and products with no
   ingredient data are all out (the same strict filter search uses).
3. Keeps every allergen-free property of the original: if the original is not listed as containing
   an allergen, the substitute must not list it either. A swap must never quietly introduce an
   allergen the original didn't have.
4. Keeps all the original's dietary labels (vegan, gluten free, ...).
5. Similar enough to be the same kind of thing: shared name words and categories above a gate.

Scoring (0-100, weights below) then ranks what survives, so the trade-off is explicit: a swap can
win on size while losing on price, and the explanation says so instead of hiding it.

    similarity  40  how close the name and categories are
    price       30  how close the price is (cheaper and dearer count the same: closeness)
    size        20  how close the pack size is (neutral when either size is unknown)
    brand       10  same brand

Ties break towards the smaller price difference, then the cheaper product. The customer always
picks the swap and confirms it before anything changes in the basket (see substitute_in_basket
in tools.py); if the swap costs more, they pay the original item's price (policy P9).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .catalogue import ALLERGENS, Product

SIMILARITY_GATE = 0.5
WEIGHTS = {"similarity": 40.0, "price": 30.0, "size": 20.0, "brand": 10.0}

# Rejection categories, in the order they are checked. The first failing check is the reason given.
# The explanations are past-tense phrases so "N <phrase>" reads right for any N.
REJECTION_ORDER = ("wrong_aisle", "out_of_stock", "customer_allergen", "allergen_profile", "labels", "too_different")
REJECTION_EXPLAINED = {
    "wrong_aisle": "were in a different aisle",
    "out_of_stock": "were out of stock",
    "customer_allergen": "conflicted with the customer's allergy list",
    "allergen_profile": "listed an allergen the original doesn't",
    "labels": "didn't carry all the original's dietary labels",
    "too_different": "weren't the same kind of product",
}


def _money(cents: int) -> str:
    return f"${cents / 100:.2f}"


def _size_text(grams: float | None) -> str:
    if grams is None:
        return ""
    if grams >= 1000:
        return f"{grams / 1000:g} kg"
    return f"{grams:g} g"


@dataclass
class RankedSubstitute:
    product: Product
    score: float
    breakdown: dict[str, float]
    why: list[str]
    price_difference_cents: int
    size_difference: str

    def card(self) -> dict:
        """The product card plus the ranking: what the tool returns to the model and the UI."""
        return {
            **self.product.card(),
            "score": self.score,
            "score_breakdown": self.breakdown,
            "why": self.why,
            "price_difference": _money(self.price_difference_cents),
            "size_difference": self.size_difference,
        }


@dataclass
class SubstitutionResult:
    original: Product
    ranked: list[RankedSubstitute] = field(default_factory=list)
    rejected: dict[str, int] = field(default_factory=dict)

    @property
    def no_safe_substitute(self) -> bool:
        return not self.ranked

    @property
    def no_safe_reason(self) -> str:
        """One plain sentence for when nothing survived the hard filters."""
        if self.ranked:
            return ""
        parts = [f"{self.rejected[k]} {REJECTION_EXPLAINED[k]}" for k in REJECTION_ORDER if self.rejected.get(k)]
        if not parts:
            return "Nothing else in the catalogue is close enough to be a swap."
        joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"
        return f"No safe substitute found: {joined}."


# Words that say nothing about what a product is, so sharing them doesn't make two products alike.
FILLER = {"and", "with", "the", "for", "australian", "grown", "made", "style", "classic", "original", "pack"}


def _kind_words(name: str) -> set[str]:
    """Meaningful words in a product name, singular: "Diced Tomatoes 410g" -> {"diced", "tomatoe"}.
    Sizes, numbers and filler are dropped, so tinned peaches don't match tinned tomatoes on "410g"."""
    return {w.removesuffix("s") for w in re.findall(r"[a-z]{3,}", name.lower()) if w not in FILLER}


def _raw_overlap(original: Product, candidate: Product) -> float:
    """The similarity gate: shared meaningful name words, plus one for sharing one of the original's two
    most specific categories (Open Food Facts lists categories general to specific). Broad shared
    categories such as "canned foods" don't count on their own."""
    words = len(_kind_words(original.name) & _kind_words(candidate.name))
    specific = bool(set(original.categories[-2:]) & set(candidate.categories))
    return words + specific


def _similarity(original: Product, candidate: Product) -> float:
    """0-1: how much of the original's name and categories the candidate shares."""
    orig_words = _kind_words(original.name)
    name = len(orig_words & _kind_words(candidate.name)) / max(1, len(orig_words))
    orig_cats = set(original.categories)
    cats = len(orig_cats & set(candidate.categories)) / max(1, len(orig_cats))
    return 0.7 * name + 0.3 * cats


def rejection_reason(
    original: Product, candidate: Product, *, customer_allergens: list[str] = ()
) -> tuple[str, str] | None:
    """The first hard filter `candidate` fails, as (category, plain-English detail), or None.

    The original itself is not a rejection: callers skip it before asking. A candidate that passes
    every check here is safe to offer, even if it scores badly.
    """
    if candidate.aisle != original.aisle:
        return "wrong_aisle", f"{candidate.title} is in {candidate.aisle}, not {original.aisle}."
    if not candidate.in_stock:
        return "out_of_stock", f"{candidate.title} is out of stock."
    for key in customer_allergens:
        status = candidate.allergen_status(key)
        if status in ("contains", "may_contain", "unknown"):
            return (
                "customer_allergen",
                f"{candidate.title} {status.replace('_', ' ')} {ALLERGENS[key]}, which is on the allergy list.",
            )
    for key in ALLERGENS:
        if original.allergen_status(key) == "not_listed" and candidate.allergen_status(key) != "not_listed":
            return (
                "allergen_profile",
                f"{candidate.title} {candidate.allergen_status(key).replace('_', ' ')} {ALLERGENS[key]} "
                f"and the original doesn't.",
            )
    if not set(original.labels) <= set(candidate.labels):
        missing = sorted(set(original.labels) - set(candidate.labels))
        return "labels", f"{candidate.title} doesn't carry {', '.join(missing)}."
    if _raw_overlap(original, candidate) <= SIMILARITY_GATE:
        return "too_different", f"{candidate.title} isn't close enough to {original.title} to be a swap."
    return None


def _score(original: Product, candidate: Product) -> tuple[float, dict[str, float], list[str]]:
    """Score a candidate that passed the hard filters. Returns (score, breakdown, reasons)."""
    why: list[str] = []
    similarity = _similarity(original, candidate)
    breakdown = {"similarity": round(WEIGHTS["similarity"] * similarity, 1)}

    price_diff = candidate.price.cents - original.price.cents
    closeness = 1 - min(abs(price_diff) / max(1, original.price.cents), 1)
    breakdown["price"] = round(WEIGHTS["price"] * closeness, 1)
    if price_diff == 0:
        why.append("same price")
    elif price_diff < 0:
        why.append(f"{_money(-price_diff)} cheaper")
    else:
        why.append(f"{_money(price_diff)} more expensive")

    if original.grams and candidate.grams:
        size_closeness = 1 - min(abs(candidate.grams - original.grams) / max(1.0, original.grams), 1)
        breakdown["size"] = round(WEIGHTS["size"] * size_closeness, 1)
        diff = candidate.grams - original.grams
        if diff == 0:
            why.append(f"same size ({_size_text(candidate.grams)})")
        else:
            why.append(f"{_size_text(abs(diff))} {'larger' if diff > 0 else 'smaller'}")
    else:
        breakdown["size"] = WEIGHTS["size"] / 2  # neutral: neither pack size is known
        why.append("pack size not listed")

    same_brand = bool(original.brand) and original.brand.lower() == candidate.brand.lower()
    breakdown["brand"] = WEIGHTS["brand"] if same_brand else 0.0
    if same_brand:
        why.append(f"same brand ({candidate.brand})")
    if original.labels:
        why.append(f"keeps {', '.join(original.labels)}")
    score = round(sum(breakdown.values()), 1)
    return score, breakdown, why


def _size_difference(original: Product, candidate: Product) -> str:
    if not original.grams or not candidate.grams:
        return "size unknown"
    diff = candidate.grams - original.grams
    if diff == 0:
        return "same size"
    return f"{_size_text(abs(diff))} {'larger' if diff > 0 else 'smaller'}"


def rank_substitutes(
    original: Product,
    products: list[Product],
    *,
    customer_allergens: list[str] = (),
    limit: int = 3,
) -> SubstitutionResult:
    """Rank safe substitutes for `original`, best first. Rejected candidates are counted, not scored."""
    result = SubstitutionResult(original)
    ranked: list[RankedSubstitute] = []
    for candidate in products:
        if candidate.code == original.code:
            continue
        rejected = rejection_reason(original, candidate, customer_allergens=list(customer_allergens))
        if rejected is not None:
            result.rejected[rejected[0]] = result.rejected.get(rejected[0], 0) + 1
            continue
        score, breakdown, why = _score(original, candidate)
        ranked.append(
            RankedSubstitute(
                candidate,
                score,
                breakdown,
                why,
                candidate.price.cents - original.price.cents,
                _size_difference(original, candidate),
            )
        )
    # Best score first; ties go to the closest price, then the cheaper product.
    ranked.sort(key=lambda r: (-r.score, abs(r.price_difference_cents), r.product.price.cents))
    result.ranked = ranked[:limit]
    return result
