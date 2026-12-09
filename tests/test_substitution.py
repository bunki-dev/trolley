"""Substitution: scored safe swaps, the confirmation gate, and the P9 price cap."""

import json
from pathlib import Path

import pytest

from trolley.agent.agent import Session, TrolleyAgent
from trolley.agent.providers.offline import OfflineProvider
from trolley.catalogue import Catalogue, Price, Product
from trolley.demo import substitution_demo
from trolley.search import SearchIndex
from trolley.substitution import rank_substitutes, rejection_reason
from trolley.tools import TOOLS_BY_NAME, ToolError


def prod(
    code,
    name,
    *,
    brand="Acme",
    size="500 g",
    aisle="Pantry",
    cents=300,
    grams=500,
    in_stock=True,
    allergens=(),
    traces=(),
    labels=(),
    ingredients="Water, salt",
    categories=("spreads",),
):
    return Product(
        code=code,
        name=name,
        brand=brand,
        size=size,
        aisle=aisle,
        price=Price(cents, "demo"),
        in_stock=in_stock,
        allergens=list(allergens),
        traces=list(traces),
        labels=list(labels),
        ingredients=ingredients,
        categories=list(categories),
        grams=grams,
    )


def session_for(products):
    cat = Catalogue(products)
    return Session(cat, SearchIndex(cat))


def call(s, name, **args):
    return TOOLS_BY_NAME[name].run(s.ctx, args)


@pytest.fixture
def s(catalogue):
    return Session(catalogue, SearchIndex(catalogue))


def test_exact_substitute_found_and_ranked_first():
    original = prod("1001", "Penne Pasta", brand="Bella", cents=300, grams=500, categories=("pastas",))
    same = prod("1002", "Penne Pasta", brand="Bella", cents=320, grams=500, categories=("pastas",))
    other_brand = prod("1003", "Penne Pasta", brand="Other", cents=300, grams=500, categories=("pastas",))
    smaller = prod("1004", "Penne Pasta", brand="Bella", cents=150, grams=250, categories=("pastas",))
    result = rank_substitutes(original, [original, same, other_brand, smaller], limit=3)
    assert [r.product.code for r in result.ranked] == ["1002", "1003", "1004"]
    top = result.ranked[0]
    assert top.breakdown == {"similarity": 40.0, "price": 28.0, "size": 20.0, "brand": 10.0}
    assert top.score == 98.0
    assert top.why == ["$0.20 more expensive", "same size (500 g)", "same brand (Bella)"]
    assert top.price_difference_cents == 20 and top.size_difference == "same size"


def test_allergen_incompatible_candidates_rejected():
    original = prod("2001", "Gluten Free Penne", cents=400, labels=["gluten free"], categories=("pastas",))
    # Regular penne: contains gluten, which the original is free of.
    regular = prod("2002", "Penne Pasta", cents=300, allergens=["gluten"], categories=("pastas",))
    # Same name, but drops the gluten free label.
    unlabelled = prod("2003", "Gluten Free Penne", cents=400, categories=("pastas",))
    # May contain peanuts: out for the demo customer, whose allergy list includes peanuts.
    risky = prod(
        "2004",
        "Gluten Free Penne",
        cents=400,
        labels=["gluten free"],
        traces=["peanuts"],
        categories=("pastas",),
    )
    safe = prod("2005", "Gluten Free Penne", brand="Other", cents=410, labels=["gluten free"], categories=("pastas",))
    result = rank_substitutes(original, [original, regular, unlabelled, risky, safe], customer_allergens=["peanuts"])
    assert [r.product.code for r in result.ranked] == ["2005"]
    assert result.rejected == {"allergen_profile": 1, "labels": 1, "customer_allergen": 1}
    assert rejection_reason(original, regular, customer_allergens=["peanuts"])[0] == "allergen_profile"
    assert rejection_reason(original, risky, customer_allergens=["peanuts"])[0] == "customer_allergen"
    assert "keeps gluten free" in result.ranked[0].why


def test_no_safe_substitute_explains_why():
    original = prod("3001", "Sunflower Seed Spread", cents=500, categories=("spreads", "seed-butters"))
    peanut = prod(
        "3002",
        "Crunchy Peanut Spread",
        cents=450,
        allergens=["peanuts"],
        categories=("spreads", "peanut-butters"),
    )
    result = rank_substitutes(original, [original, peanut], customer_allergens=["peanuts"])
    assert result.no_safe_substitute and result.ranked == []
    assert result.no_safe_reason == "No safe substitute found: 1 conflicted with the customer's allergy list."
    reason = rejection_reason(original, peanut, customer_allergens=["peanuts"])
    assert reason is not None and "peanut" in reason[1]


def test_cheaper_vs_closer_tradeoff_is_explained():
    original = prod("4001", "Rolled Oats", brand="Oaty", cents=400, grams=500, categories=("cereals",))
    closer = prod("4002", "Rolled Oats", brand="Oaty", cents=460, grams=500, categories=("cereals",))
    cheaper = prod("4003", "Rolled Oats", brand="Oaty", cents=200, grams=400, categories=("cereals",))
    result = rank_substitutes(original, [original, closer, cheaper], limit=2)
    assert [r.product.code for r in result.ranked] == ["4002", "4003"]
    assert result.ranked[0].score == 95.5 and result.ranked[1].score == 81.0
    assert "$0.60 more expensive" in result.ranked[0].why
    assert "same size (500 g)" in result.ranked[0].why
    assert "$2.00 cheaper" in result.ranked[1].why
    assert "100 g smaller" in result.ranked[1].why


def test_peanut_butter_swaps_to_a_peanut_free_spread(s):
    out = call(s, "find_substitutes", code="9300000000011")
    assert [x["code"] for x in out["substitutes"]] == ["9300000000035"]  # sunflower seed spread
    assert "peanut" not in out["substitutes"][0]["allergens"] + out["substitutes"][0]["may_contain"]


def test_no_safe_substitute_says_why(s):
    # With the only safe spread out of stock, every same-aisle product is unsafe or too different.
    s.store.cat.by_code["9300000000035"].in_stock = False
    out = call(s, "find_substitutes", code="9300000000011")
    assert out["substitutes"] == [] and out["no_safe_substitute"] is True
    assert out["why_none"].startswith("No safe substitute found:")
    assert "allergy list" in out["why_none"]
    # Every other product is accounted for exactly once.
    assert out["next_steps"] and sum(out["rejected"].values()) == len(s.store.cat.products) - 1


def test_out_of_stock_add_points_to_substitutes(s):
    s.store.cat.by_code["9300000000097"].in_stock = False
    with pytest.raises(ToolError, match="out of stock"):
        call(s, "set_basket_qty", code="9300000000097", qty=1)
    out = call(s, "find_substitutes", code="9300000000097")
    assert out["original_in_stock"] is False and out["substitutes"]


def test_substitute_needs_confirmation_before_basket_changes(s):
    s.store.new_turn("add the chips")
    call(s, "set_basket_qty", code="9300000000097", qty=2)
    subs = call(s, "find_substitutes", code="9300000000097")
    assert subs["substitutes"]
    sub_code = subs["substitutes"][0]["code"]
    s.store.new_turn("swap in the first one")
    out = call(s, "substitute_in_basket", original_code="9300000000097", substitute_code=sub_code)
    assert out["needs_confirmation"] and s.store.basket == {"9300000000097": 2}
    with pytest.raises(ToolError, match="hasn't replied"):
        call(s, "confirm_action", confirmation_id=out["confirmation_id"])
    s.store.new_turn("no, leave it")
    with pytest.raises(ToolError, match="Nothing is waiting"):
        call(s, "confirm_action", confirmation_id=out["confirmation_id"])
    assert s.store.basket == {"9300000000097": 2}
    s.store.new_turn("swap it")
    out = call(s, "substitute_in_basket", original_code="9300000000097", substitute_code=sub_code)
    s.store.new_turn("yes please")
    done = call(s, "confirm_action", confirmation_id=out["confirmation_id"])
    assert done["done"] == "substituted" and s.store.basket == {sub_code: 2}


def test_p9_caps_price_when_substitute_costs_more():
    original = prod("5001", "Penne Pasta", brand="Bella", cents=200, grams=500, categories=("pastas",))
    dearer = prod("5002", "Penne Pasta", brand="Bella", cents=300, grams=500, categories=("pastas",))
    s = session_for([original, dearer])
    s.store.new_turn("add the penne")
    call(s, "set_basket_qty", code="5001", qty=1)
    s.store.new_turn("swap it")
    out = call(s, "substitute_in_basket", original_code="5001", substitute_code="5002")
    assert "original price" in out["summary"] and "P9" in out["summary"]
    s.store.new_turn("yes")
    done = call(s, "confirm_action", confirmation_id=out["confirmation_id"])
    assert done["done"] == "substituted" and done["charged_each"] == "$2.00"
    view = call(s, "view_basket")
    assert view["lines"][0]["price"] == "$2.00" and view["total"] == "$7.00"


def test_unsafe_substitute_is_refused():
    original = prod("6001", "Gluten Free Penne", cents=400, labels=["gluten free"], categories=("pastas",))
    milky = prod(
        "6002",
        "Gluten Free Penne",
        cents=400,
        labels=["gluten free"],
        allergens=["milk"],
        categories=("pastas",),
    )
    s = session_for([original, milky])
    with pytest.raises(ToolError, match="isn't a safe substitute"):
        call(s, "substitute_in_basket", original_code="6001", substitute_code="6002")


def test_swap_for_item_not_in_basket():
    original = prod("7001", "Penne Pasta", brand="Bella", cents=200, grams=500, in_stock=False, categories=("pastas",))
    sub = prod("7002", "Penne Pasta", brand="Bella", cents=220, grams=500, categories=("pastas",))
    s = session_for([original, sub])
    s.store.new_turn("swap it")
    out = call(s, "substitute_in_basket", original_code="7001", substitute_code="7002")
    s.store.new_turn("yes")
    done = call(s, "confirm_action", confirmation_id=out["confirmation_id"])
    assert done["done"] == "substituted" and s.store.basket == {"7002": 1}


def test_stock_overrides_and_demo_hook(catalogue):
    applied = catalogue.apply_stock_overrides([{"name_contains": ["potato", "chips"], "limit": 1, "reason": "demo"}])
    assert len(applied) == 1
    assert catalogue.by_code[applied[0]].in_stock is False
    assert catalogue.stock_overrides[applied[0]] == "demo"
    examples = substitution_demo(catalogue)
    assert examples and all(not e["original"]["in_stock"] for e in examples)
    assert all(e["substitutes"] for e in examples)
    assert examples[0]["prompts"]["swap"] == "Swap in the first one"


def test_stock_overrides_file_is_valid():
    data = json.loads((Path(__file__).parents[1] / "data" / "stock_overrides.json").read_text())
    assert data["overrides"]
    for rule in data["overrides"]:
        assert rule["name_contains"] and rule["limit"] >= 1


def test_offline_substitution_flow_end_to_end(s):
    agent = TrolleyAgent(OfflineProvider())
    r = agent.run(s, "find me some potato chips")
    assert "[[9300000000097]]" in r.reply or "[[9300000000103]]" in r.reply
    r = agent.run(s, "find a substitute for the first one")
    assert "Swaps for" in r.reply
    r = agent.run(s, "swap in the first one")
    assert "Reply yes to confirm" in r.reply
    assert not s.store.basket
    r = agent.run(s, "yes")
    assert "Swapped" in r.reply and sum(s.store.basket.values()) == 1
