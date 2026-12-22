"""Hard limits read from the user's words by code, before any model runs.

"no peanuts", "I'm vegetarian", "under 300" and "in 30 minutes" are applied to every
tool call of the turn, so the model cannot forget or loosen them.
"""
import re

from ..guardrails import ALLERGEN_LOOKUP, normalise_allergens, stricter_diet

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "twelve": 12, "ek": 1, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "das": 10}
_WORD = r"(?:tree[ -]nuts?|[a-z]+)"
_LIST = rf"{_WORD}(?:\s*(?:,|and|or|&|aur|/)\s*(?:no\s+)?{_WORD})*"
_ALLERGY = re.compile(rf"\b(?:allerg(?:ic|y)\s+(?:to|of|from|hai)|can(?:'|no)?t (?:eat|have))\s+({_LIST})")
_WITHOUT = re.compile(rf"\b(?:no|without|avoid|minus|bina)\s+(?:any\s+)?({_LIST})")
_SUFFIX = re.compile(rf"\b({_WORD})(?:[- ]free\b|\s+se\s+allerg\w*(?:\s+hai)?|\s+(?:ke )?bina\b|\s+nahi\b|\s+allergy\b)")
_DIET = re.compile(r"\b(?:i am|i'm|im|main|we are|we're)\s+(?:a\s+)?(?:pure\s+|strict\s+)?(non[- ]?veg\w*|vegetarian|veg|jain|eggetarian)\b(?:\s+(?:hu|hoon|hun))?")
_DIET_WORD = re.compile(r"(?<!non )(?<!non-)\b(vegetarian|jain|eggetarian|shakahari|pure veg|veg only|only veg)\b")
_RS = r"(?:₹|rs\.?|inr|rupees)?\s*"
_BUDGET = [
    re.compile(rf"\b(?:under|below|less than|within|upto|up to|at most|max(?:imum)?|budget(?:\s+(?:is|of))?(?:\s+to)?|raise (?:it|that|the (?:limit|budget|cap)) to)\s*{_RS}(\d{{2,6}})(?!\s*(?:min|km|\d))\s*(?:rs|rupees|bucks)?"),
    re.compile(rf"{_RS}(\d{{2,6}})\s*(?:rs|rupees)?\s*(?:ke andar|se kam|tak|max|or less)\b"),
]
_ETA = re.compile(r"\b(?:(?:that\s+)?(?:arrives?|delivered|reach(?:es)?)\s+)?(?:(?:in|within|under)\s+)?(\d{1,3})\s*(?:min|mins|minute|minutes)\b(?:\s+(?:me|mein|main))?")
_NO_BUDGET = re.compile(r"\b(?:ignore|forget|drop|remove)\s+(?:the\s+|my\s+)?(?:budget|limit|cap)\b|\bbudget (?:doesn'?t|does not) matter\b|\bno budget\b")
_JOIN = re.compile(r"\s*(?:,|\band\b|\bor\b|&|\baur\b|/)\s*(?:no\s+)?")


def _known(words: str) -> list[str]:
    out = []
    for w in _JOIN.split(words):
        w = re.sub(r"[ -]", "_", w.strip())
        if w in ALLERGEN_LOOKUP or w in ("tree_nuts",):
            out.append(w)
    return out


def extract(text: str) -> tuple[dict, str]:
    """Return (limits found, the message with those phrases removed)."""
    t = re.sub(r"[’`]", "'", text.lower())
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)
    found: dict = {}
    allergens: list[str] = []

    if _NO_BUDGET.search(t):
        found["max_total"] = 0
        t = _NO_BUDGET.sub(" ", t)

    def allergy(m):  # "allergic to X" counts even when X is not a dataset label
        words = [w.strip() for w in _JOIN.split(m[1]) if w.strip()]
        allergens.extend(_known(m[1]) or words[:1])
        return " "

    def without(m):  # "no onions" is a wish, "no peanuts" is a hard limit
        hits = _known(m[1])
        allergens.extend(hits)
        return " " if hits else m[0]

    t = _ALLERGY.sub(allergy, t)
    t = _SUFFIX.sub(without, t)
    t = _WITHOUT.sub(without, t)
    if allergens:
        found["exclude_allergens"] = normalise_allergens(allergens)

    diet = None
    for m in [*_DIET.finditer(t), *_DIET_WORD.finditer(t)]:
        word = m[1].replace(" only", "").replace("only ", "").replace("pure ", "")
        if word.startswith("non"):
            continue
        diet = stricter_diet({"vegetarian": "veg", "shakahari": "veg"}.get(word, word), diet)
    if diet:
        found["diet"] = diet
    t = _DIET_WORD.sub(" ", _DIET.sub(" ", t))

    if m := _ETA.search(t):
        found["max_eta_minutes"] = int(m[1])
        t = _ETA.sub(" ", t)
    for pattern in _BUDGET:
        if m := pattern.search(t):
            found["max_total"] = int(m[1])
            t = pattern.sub(" ", t)
            break
    return found, re.sub(r"\s+", " ", t).strip(" ,.!?")


def merge(old: dict, new: dict) -> dict:
    """Allergens add up and diet only tightens. Price and time follow the latest message; 0 lifts the price cap."""
    out = {**old, **{k: v for k, v in new.items() if k in ("max_total", "max_eta_minutes")}}
    if new.get("diet"):
        out["diet"] = stricter_diet(new["diet"], old.get("diet"))
    if new.get("exclude_allergens"):
        out["exclude_allergens"] = sorted({*old.get("exclude_allergens", []), *new["exclude_allergens"]})
    return out


def apply_to(tool: str, args: dict, limits: dict) -> dict:
    """Merge the user's limits into a tool call. The stricter value always wins."""
    if tool not in ("search_restaurants", "add_to_cart"):
        return args
    args = dict(args)
    if limits.get("diet"):
        args["diet"] = stricter_diet(limits["diet"], args.get("diet"))
    if limits.get("exclude_allergens"):
        args["exclude_allergens"] = sorted({*(args.get("exclude_allergens") or []), *limits["exclude_allergens"]})
    if limits.get("max_eta_minutes"):
        args["max_eta_minutes"] = min(args.get("max_eta_minutes") or 10**6, limits["max_eta_minutes"])
    if "max_total" in limits:
        cap = limits["max_total"]
        if tool == "add_to_cart":
            args["max_total"] = cap
        elif cap:
            args["max_price"] = min(args.get("max_price") or 10**6, cap)
    elif tool == "add_to_cart":
        args.pop("max_total", None)  # a cap must come from the user, not from the model
    return args


_YES = re.compile(r"(?:yes|y|yep|yeah|yup|sure|ok|okay|confirm(?:ed)?|haan?|haa|ha|ji|theek hai|thik hai|done|go ahead|do it|"
                  r"place (?:it|the order|order)|order (?:it|kar do|karo|now)|kar do|please|pls|place|proceed|confirm (?:it|the order|karo))"
                  r"(?:[\s,.!]+|$)")


def is_yes(text: str) -> bool:
    """True only when the whole message is agreement. 'yes but make it two' is an edit, not consent."""
    t = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    first = bool(t)
    while t:
        m = _YES.match(t)
        if not m:
            return False
        t = t[m.end():].strip()
    return first and not re.fullmatch(r"\s*(?:please|pls|ji)[\s.!]*", text.lower())


def is_checkout(text: str) -> bool:
    return bool(re.fullmatch(r"\s*(?:please\s+)?(?:check ?out|review(?: my)? order|preview(?: it| order)?|place(?: it| (?:the |my )?order)|order (?:it|now|this))[\s.!]*", text.lower()))


def is_no(text: str) -> bool:
    return bool(re.fullmatch(r"\s*(?:no|nope|nah|nahi|nahin|not now|don'?t|cancel|stop|leave it|rehne do|mat karo|cancel (?:it|that))"
                             r"(?:\s+(?:thanks|thank you|please|wait))?[\s.!]*", text.lower()))
