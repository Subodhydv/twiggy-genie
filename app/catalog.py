"""Search and menus. The user's diet and allergens are applied here, not left to the caller."""
import re
from collections import Counter

from .db import pool
from .errors import DomainError
from .geo import distance_km, travel_minutes
from .guardrails import Policy, looks_injected, safe_description, violations
from .models import Dish, MenuResult, Restaurant, RestaurantMatch, SearchResult

CUISINES = ("South Indian", "Chinese", "Street Food", "Healthy", "North Indian", "Seafood", "Biryani", "Desserts")
_STOP = set("a an the some please food foods dish dishes meal order get me i want with and or for of from in restaurant".split())
_SYNONYMS = {"noodle": "noodles", "roti": "paratha", "sweets": "dessert", "desserts": "dessert", "sweet": "dessert",
             "prawns": "prawn", "vegetable": "veg", "vegetarian": "veg", "dosas": "dosa", "biriyani": "biryani",
             "biriyanis": "biryani", "kebab": "tikka"}


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in _STOP:
            continue
        w = _SYNONYMS.get(w, w)
        if len(w) > 4 and w.endswith("s") and w != "noodles" and not w.endswith("ss"):
            w = w[:-1]
        out.append(_SYNONYMS.get(w, w))
    return out


def policy_for(user: dict, diet: str | None = None, allergens=()) -> Policy:
    return Policy(user["diet"], tuple(user["allergens"])).tighten(diet, allergens)


def _distance(user: dict, r: dict) -> float:
    return distance_km(user["lat"], user["lng"], r["lat"], r["lng"])


def restaurant_view(r: dict, user: dict) -> dict:
    return dict(restaurant_id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"],
                description=safe_description(r), description_withheld=looks_injected(r["description"]),
                rating=float(r["rating"]), price_band=r["price_band"], is_open=r["is_open"],
                open_hours=r["open_hours"], distance_km=round(_distance(user, r), 1))


def dish_view(d: dict, km: float, blocked: list[str]) -> Dish:
    return Dish(dish_id=d["id"], name=d["name"], price=d["price"], veg_type=d["veg_type"],
                jain_friendly=d["jain_friendly"], spice_level=d["spice_level"], allergens=d["allergens"],
                rating=float(d["rating"]), prep_minutes=d["prep_minutes"],
                eta_minutes=d["prep_minutes"] + travel_minutes(km), allowed=not blocked, blocked_reasons=blocked)


def unverifiable_note(policy: Policy) -> str:
    if not policy.unverifiable:
        return ""
    names = ", ".join(a.replace("_", " ") for a in policy.unverifiable)
    return f"Menus carry no label for {names}, so only dish names were checked. Ask the restaurant before eating."


_SORTS = {
    "rating": lambda d: (-d.rating, d.eta_minutes, d.price, d.dish_id),
    "price": lambda d: (d.price, -d.rating, d.dish_id),
    "eta": lambda d: (d.eta_minutes, -d.rating, d.dish_id),
    "spice": lambda d: (-d.spice_level, -d.rating, d.dish_id),
}


def search(user: dict, query: str = "", cuisine: str | None = None, diet: str | None = None,
           exclude_allergens=(), min_price: int | None = None, max_price: int | None = None,
           min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
           max_spice: int | None = None, include_closed: bool = False, sort: str = "rating",
           limit: int = 5, dishes_per_restaurant: int = 3) -> SearchResult:
    """min_rating applies to the restaurant. Price, ETA and spice apply to each dish."""
    policy = policy_for(user, diet, exclude_allergens)
    wanted = tokens(query)
    with pool.connection() as c:
        restaurants = c.execute(
            "SELECT * FROM restaurants WHERE city = %s AND (%s OR is_open) AND rating >= %s"
            " AND (%s::text IS NULL OR lower(cuisine) = lower(%s))",
            (user["city"], include_closed, min_rating or 0, cuisine, cuisine)).fetchall()
        dishes = c.execute(
            "SELECT * FROM dishes WHERE restaurant_id = ANY(%s) AND price BETWEEN %s AND %s"
            " AND spice_level BETWEEN %s AND %s",
            ([r["id"] for r in restaurants], min_price or 0, max_price or 10**9,
             min_spice or 0, 5 if max_spice is None else max_spice)).fetchall()

    by_id = {r["id"]: r for r in restaurants}
    km = {r["id"]: _distance(user, r) for r in restaurants}
    haystack = {r["id"]: set(tokens(f"{r['name']} {r['cuisine']}")) for r in restaurants}
    names = {d["id"]: set(tokens(d["name"])) for d in dishes}
    # "chicken biryani" means the dish. Only if no dish has that name do the restaurant's name and cuisine count.
    by_name = any(set(wanted) <= n for n in names.values())
    matches: dict[str, list[Dish]] = {}
    blocked, reasons = 0, Counter()
    for d in dishes:
        if wanted and not set(wanted) <= names[d["id"]] | (set() if by_name else haystack[d["restaurant_id"]]):
            continue
        if max_eta_minutes and d["prep_minutes"] + travel_minutes(km[d["restaurant_id"]]) > max_eta_minutes:
            continue
        if why := violations(d, policy):
            blocked += 1
            reasons.update(why)
            continue
        matches.setdefault(d["restaurant_id"], []).append(dish_view(d, km[d["restaurant_id"]], []))

    key = _SORTS[sort]
    meal_first = not wanted and cuisine is None
    ranked = sorted(
        matches.items(),
        key=lambda kv: (meal_first and by_id[kv[0]]["cuisine"] == "Desserts", min(map(key, kv[1])), kv[0]),
    )
    applied = {k: v for k, v in dict(
        city=user["city"], diet=policy.diet, exclude_allergens=list(policy.allergens), query=query, cuisine=cuisine,
        min_price=min_price, max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes,
        min_spice=min_spice, max_spice=max_spice).items() if v not in (None, "", [])}
    return SearchResult(
        restaurants=[RestaurantMatch(**restaurant_view(by_id[rid], user),
                                     dishes=sorted(ds, key=key)[:dishes_per_restaurant]) for rid, ds in ranked[:limit]],
        total_restaurants=len(matches), total_dishes=sum(map(len, matches.values())), blocked_dishes=blocked,
        blocked_because=[r for r, _ in reasons.most_common()], applied=applied, note=unverifiable_note(policy))


def get_restaurant(c, restaurant_id: str) -> dict:
    r = c.execute("SELECT * FROM restaurants WHERE id = %s", (restaurant_id.strip().upper(),)).fetchone()
    if not r:
        raise DomainError("RESTAURANT_NOT_FOUND", f"No restaurant with id {restaurant_id!r}.", 404)
    return r


def menu(user: dict, restaurant_id: str) -> MenuResult:
    with pool.connection() as c:
        r = get_restaurant(c, restaurant_id)
        rows = c.execute("SELECT * FROM dishes WHERE restaurant_id = %s ORDER BY id", (r["id"],)).fetchall()
    policy = policy_for(user)
    dishes = [dish_view(d, _distance(user, r), violations(d, policy)) for d in rows]
    notes = [unverifiable_note(policy)]
    if not r["is_open"]:
        notes.append("This restaurant is closed and cannot take orders.")
    if r["city"] != user["city"]:
        notes.append(f"This restaurant is in {r['city']} and does not deliver to {user['city']}.")
    return MenuResult(restaurant=Restaurant(**restaurant_view(r, user)),
                      dishes=sorted(dishes, key=lambda d: not d.allowed), note=" ".join(filter(None, notes)))
