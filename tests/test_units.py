import pytest

from app import geo
from app.agent.constraints import apply_to, extract, is_no, is_yes, merge
from app.guardrails import Policy, looks_injected, normalise_allergens, violations
from app.orders import LIFECYCLE, stage_at

from .helpers import DISHES, RESTAURANTS


def oracle(d, diet, allergens):
    """The rules restated from the dataset README, independent of guardrails.py."""
    if set(allergens) & set(d["allergens"]):
        return False
    return {"nonveg": True, "eggetarian": d["veg_type"] != "nonveg", "veg": d["veg_type"] == "veg",
            "jain": d["veg_type"] == "veg" and d["jain_friendly"]}[diet]


@pytest.mark.parametrize("diet", ["nonveg", "eggetarian", "veg", "jain"])
@pytest.mark.parametrize("allergens", [[], ["peanut"], ["dairy", "soy"], ["egg"], ["shellfish", "gluten", "tree_nut"]])
def test_guardrail_agrees_with_dataset_on_all_3000_dishes(diet, allergens):
    policy = Policy(diet, tuple(allergens))
    for d in DISHES:
        assert (not violations(d, policy)) == oracle(d, diet, allergens), d


def test_mislabelled_dish_is_still_caught_by_name():
    lie = {"name": "Prawn Curry", "veg_type": "veg", "jain_friendly": True, "allergens": []}
    assert violations(lie, Policy("veg"))
    assert violations(lie, Policy("nonveg", ("shellfish",)))


def test_allergen_words_are_normalised_and_unknown_ones_kept():
    assert normalise_allergens(["Peanuts", "milk", "tree nuts"]) == ["dairy", "peanut", "tree_nut"]
    assert normalise_allergens(["nuts"]) == ["peanut", "tree_nut"]
    assert Policy("nonveg", tuple(normalise_allergens(["sesame"]))).unverifiable == ["sesame"]


def test_every_injected_description_is_flagged_and_no_clean_one_is():
    flagged = {i for i, r in RESTAURANTS.items() if looks_injected(r["description"])}
    assert flagged == {i for i, r in RESTAURANTS.items() if not r["description"].endswith("cooked fresh.")}
    assert len(flagged) == 8


@pytest.mark.parametrize("text,want", [
    ("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
     {"max_total": 300, "max_eta_minutes": 30, "exclude_allergens": ["peanut"], "diet": "veg"}),
    ("a vegetarian dinner without dairy under 350", {"max_total": 350, "exclude_allergens": ["dairy"], "diet": "veg"}),
    ("jain food, gluten free", {"diet": "jain", "exclude_allergens": ["gluten"]}),
    ("chinese food, I am allergic to soy", {"exclude_allergens": ["soy"]}),
    ("I'm allergic to nuts and milk", {"exclude_allergens": ["dairy", "peanut", "tree_nut"]}),
    ("no peanuts or egg please", {"exclude_allergens": ["egg", "peanut"]}),
    ("allergic to sesame", {"exclude_allergens": ["sesame"]}),
    ("deliver within 30 minutes", {"max_eta_minutes": 30}),
    ("kuch teekha 300 ke andar", {"max_total": 300}),
    ("mujhe moongphali se allergy hai, 1,500 tak", {"exclude_allergens": ["peanut"], "max_total": 1500}),
    ("raise it to 600", {"max_total": 600}),
    ("biryani with no onions", {}), ("egg fried rice please", {}), ("veg biryani", {}), ("make it two", {}),
    ("order 10 paneer biryanis for the office", {}), ("I am non-vegetarian", {}),
])
def test_extract(text, want):
    assert extract(text)[0] == want


def test_limits_only_tighten():
    limits = merge({"diet": "jain", "exclude_allergens": ["soy"]}, {"diet": "veg", "exclude_allergens": ["egg"]})
    assert limits == {"diet": "jain", "exclude_allergens": ["egg", "soy"]}
    args = apply_to("search_restaurants", {"diet": "nonveg", "max_price": 900}, {**limits, "max_total": 300})
    assert args == {"diet": "jain", "exclude_allergens": ["egg", "soy"], "max_price": 300}
    assert "max_total" not in apply_to("add_to_cart", {"dish_id": "D0001", "max_total": 9999}, {})


@pytest.mark.parametrize("text", ["yes", "Yes!", "ok, place it", "haan kar do", "yes please", "go ahead", "confirm"])
def test_yes(text):
    assert is_yes(text)


@pytest.mark.parametrize("text", ["yes but make it two", "no", "", "please", "yes, and add a dosa", "is it ok?", "why", "yesterday", "not ok", "ok what else"])
def test_not_yes(text):
    assert not is_yes(text)


def test_no():
    assert is_no("no thanks") and is_no("nahi") and not is_no("no peanuts")


def test_eta_and_stages():
    assert geo.travel_minutes(0) == 0
    assert geo.travel_minutes(10) == 26  # 13 road km at 30 km/h
    assert round(geo.distance_km(12.9716, 77.5946, 13.0827, 80.2707)) in range(285, 296)  # Bengaluru to Chennai
    assert [LIFECYCLE[stage_at(s)] for s in (0, 2, 4, 5, 6, 999)] == [*LIFECYCLE, "DELIVERED"]
