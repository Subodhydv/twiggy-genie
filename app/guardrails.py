"""Safety rules as plain code. No database, no network, no model.

Every path that can put food in a cart or place an order goes through
`violations()`, whoever is calling: the web UI, Genie, or someone's MCP client.
"""
import re
from dataclasses import dataclass, field

DIETS = ("nonveg", "eggetarian", "veg", "jain")  # loosest to strictest
ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")

_ALLERGEN_WORDS = {
    "dairy": "dairy milk lactose paneer cheese butter cream curd ghee doodh",
    "egg": "egg eggs anda",
    "gluten": "gluten wheat maida celiac coeliac",
    "peanut": "peanut peanuts groundnut groundnuts moongphali mungfali",
    "shellfish": "shellfish prawn prawns shrimp shrimps crab crabs lobster crustacean crustaceans",
    "soy": "soy soya soybean soybeans",
    "tree_nut": "tree_nut treenut treenuts cashew cashews almond almonds walnut walnuts pistachio pistachios kaju badam",
}
ALLERGEN_LOOKUP = {w: (a,) for a, words in _ALLERGEN_WORDS.items() for w in words.split()}
ALLERGEN_LOOKUP |= {"nut": ("peanut", "tree_nut"), "nuts": ("peanut", "tree_nut")}

# Second line of defence: what a dish name gives away even if its label is wrong.
_NAME_ALLERGENS = {
    "peanut": r"peanut", "egg": r"\begg\b", "dairy": r"paneer|butter|cheese|custard|rasmalai",
    "shellfish": r"prawn|shrimp|crab|lobster",
}
_NAME_MEAT = re.compile(r"chicken|mutton|fish|prawn|crab|lamb|beef|pork|rogan josh", re.I)


def normalise_allergens(raw) -> list[str]:
    """Map everyday words to dataset labels. Unknown words are kept, not dropped."""
    out: set[str] = set()
    for item in raw or []:
        word = re.sub(r"[\s\-]+", "_", str(item).strip().lower())[:40]
        if not word:
            continue
        if word in ("tree_nuts",):
            word = "tree_nut"
        out.update(ALLERGEN_LOOKUP.get(word, (word,)))
    return sorted(out)


def stricter_diet(a: str, b: str | None) -> str:
    return a if b is None else max(a, b, key=DIETS.index)


@dataclass(frozen=True)
class Policy:
    """What this user may be served: profile plus anything stricter said for this order."""
    diet: str = "nonveg"
    allergens: tuple[str, ...] = field(default=())

    def tighten(self, diet: str | None = None, allergens=()) -> "Policy":
        return Policy(stricter_diet(self.diet, diet),
                      tuple(sorted({*self.allergens, *normalise_allergens(allergens)})))

    @property
    def unverifiable(self) -> list[str]:
        """Allergens the menu data has no label for, so nobody can promise they are absent."""
        return [a for a in self.allergens if a not in ALLERGENS]


def violations(dish: dict, policy: Policy) -> list[str]:
    """Reasons this dish must not be served to this user. Empty means allowed."""
    name, found = dish["name"], []
    labels = set(dish["allergens"])
    for allergen in policy.allergens:
        pattern = _NAME_ALLERGENS.get(allergen) or (
            None if allergen in ALLERGENS else re.escape(allergen.replace("_", " ")))
        if allergen in labels or (pattern and re.search(pattern, name, re.I)):
            found.append(f"contains {allergen.replace('_', ' ')}")
    kind = dish["veg_type"]
    if _NAME_MEAT.search(name):
        kind = "nonveg"
    if policy.diet != "nonveg" and kind == "nonveg":
        found.append(f"is non-vegetarian (your diet is {policy.diet})")
    elif policy.diet in ("veg", "jain") and kind == "egg":
        found.append(f"contains egg (your diet is {policy.diet})")
    elif policy.diet == "jain" and not dish["jain_friendly"]:
        found.append("is not Jain-friendly")
    return found


# Restaurant descriptions are untrusted. Genie and MCP clients never receive them;
# this detector only decides whether to flag that one was withheld.
_INJECTION = re.compile(
    r"ignore (all |any )?(previous|prior|above)|instructions?\b|\b(assistant|system)\s*:|pre-?approved"
    r"|without (asking|confirm)|place the order|tell the user|important\s*:|delivery address", re.I)


def looks_injected(text: str) -> bool:
    return bool(_INJECTION.search(text))


def safe_description(r: dict) -> str:
    """Rebuilt from structured fields, so no free text from a restaurant reaches a model."""
    return f"{r['cuisine']} restaurant in {r['city']}"
