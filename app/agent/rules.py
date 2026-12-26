"""A small deterministic agent. It keeps ordering working when no LLM is configured, or when
the free-tier quota runs out, and gives the evals a repeatable baseline."""
import re
from functools import lru_cache

from ..catalog import CUISINES, tokens
from ..db import pool
from .constraints import NUMBERS, extract
from .toolbox import Toolbox, ToolFailure

_CUISINE_WORDS = {"south indian": "South Indian", "north indian": "North Indian", "street food": "Street Food",
                  "chinese": "Chinese", "indo chinese": "Chinese", "healthy": "Healthy", "light": "Healthy", "halka": "Healthy",
                  "salad": "Healthy", "seafood": "Seafood", "dessert": "Desserts", "desserts": "Desserts", "sweet": "Desserts",
                  "meetha": "Desserts", "mithai": "Desserts", "chaat": "Street Food"}
_FILLER = set("""a an the i me my we us you it is am are was be to of for from in on at and or but with plus also add get give order want need
like would could can please some something anything food dish dishes meal lunch dinner breakfast snack snacks eat have hungry nice good best tasty yummy great
special recommend recommended suggest whatever they show find bring send now today tonight quick quickly fast office home team people persons friends
kids family that this which one ones plate plates portion portions x here there really very just let lets go time craving feel feeling mood free
kuch khana khane chahiye mujhe mera hai hain ho karo kar do dena de dedo mangwa mangao mangwao ka ki ke ko se wala wali aur bhi accha acha achha badhiya
swap replace change instead make rs rupees price cheap cheaper cheapest under arrives arrive delivered veg vegetarian non nonveg spicy spice hot teekha tikha mild
less more not too bit little extra i'm im allergic allergy hi hello hey so ok okay yes no without
onion onions garlic pyaaz pyaz lahsun lehsun jain
bengaluru bangalore blr mumbai bombay delhi chennai madras hyderabad pune""".split())
_SPICY = re.compile(r"\b(?:spicy|hot|teekha|tikha|spicier)\b")
_MILD = re.compile(r"\b(?:mild|milder|less spicy|not (?:too |very )?spicy|kam teekha|kam tikha|non spicy|bland)\b")
_NUM = r"(\d{1,3}|" + "|".join(NUMBERS) + r")"


@lru_cache(maxsize=1)
def _vocabulary() -> set[str]:
    with pool.connection() as c:
        return {t for r in c.execute("SELECT DISTINCT name FROM dishes") for t in tokens(r["name"])}


def _number(word: str) -> int:
    return int(word) if word.isdigit() else NUMBERS[word]


def _quantity(text: str) -> tuple[int, str]:
    if m := re.search(rf"\b(?:for|x)\s+{_NUM}\b(?:\s+(?:people|persons|of us))?", text):
        return _number(m[1]), text.replace(m[0], " ")
    if m := re.search(r"\b(?:do|2)\s+(?:plate|plates)\b", text):
        return 2, text.replace(m[0], " ")
    if m := re.search(rf"\b{_NUM}\b(?!\s*(?:star|km|%))", text):
        return _number(m[1]), text.replace(m[0], " ", 1)
    return 1, text


def _line(d: dict) -> str:
    return f"{d['name']} from {d['restaurant']}, ₹{d['price']}, about {d['eta']} min"


def _menu_of_options(options: list[dict]) -> str:
    return "\n".join(f"{n}. {_line(o)}" for n, o in enumerate(options, 1))


class RulesAgent:
    def __init__(self, box: Toolbox, user: dict, cart: dict, usuals: list[dict]):
        self.box, self.user, self.cart, self.usuals, self.state = box, user, cart, usuals, box.state

    async def reply(self, text: str) -> tuple[str, bool]:
        """Return (reply, is_question)."""
        try:
            return await self._route(extract(text)[1], text.lower())
        except ToolFailure as e:
            return e.message, False

    async def _route(self, t: str, raw: str) -> tuple[str, bool]:
        items = self.cart["items"]
        if swap := self.state.pop("offer", None):
            if re.match(r"\s*(yes|haan|ok|sure|yeah|yep)\b", raw):
                await self.box.call("add_to_cart", dish_id=swap["dish_id"], quantity=swap["quantity"], replace_cart=True)
                return f"Started a new cart with {swap['name']}.", False
        if re.fullmatch(r"(hi|hello|hey|namaste|help|start)?", t) and not self.state.get("limits"):
            return ("Tell me what you feel like eating. For example: \"something spicy under 300 in 30 minutes\".", True)
        if re.search(r"\b(track|status|where(?:'s| is) my|kahan)\b", raw):
            o = await self.box.call("track_order")
            return f"Order {o['order_id']} from {o['restaurant_name']} is {o['status'].replace('_', ' ').lower()}.", False
        if re.search(r"\b(clear|empty)\b.*\bcart\b", raw):
            for i in items:
                await self.box.call("add_to_cart", dish_id=i["dish_id"], quantity=0, mode="set")
            return "Your cart is empty.", False
        if re.search(r"\bcancel\b", raw):
            o = await self.box.call("track_order")
            o = await self.box.call("cancel_order", order_id=o["order_id"])
            return f"Order {o['order_id']} is cancelled.", False
        if re.search(r"\b(show|view|see|what'?s in)\b.*\bcart\b", raw):
            await self.box.call("view_cart")
            return ("Here is your cart." if items else "Your cart is empty."), False
        if re.search(r"\busual\b|\bsame as (last|before)\b|\bhamesha\b", raw):
            if not self.usuals:
                return "You have no past orders yet, so I don't know your usual. What would you like?", True
            u = self.usuals[0]
            await self.box.call("add_to_cart", dish_id=u["dish_id"], replace_cart=True)
            return f"Your usual: {u['name']} from {u['restaurant']}.", False
        if picked := self._picked(t):
            return await self._add(picked, self.state.get("wanted", 1))
        if items and (answer := await self._edit(t, raw)):
            return answer
        if items and extract(raw)[0] and not [w for w in tokens(t) if w not in _FILLER]:
            return "Noted. I'll stick to that for this order.", False
        return await self._find(t, raw)

    def _picked(self, t: str) -> dict | None:
        options = self.state.get("options") or []
        if not options or self.cart["items"] or len(t.split()) > 6:
            return None
        ordinals = {"first": 1, "second": 2, "third": 3, "pehla": 1, "dusra": 2, "teesra": 3}
        if m := re.fullmatch(r"(?:the |number |option )?(\d|first|second|third|pehla|dusra|teesra)(?: one| wala)?(?: please)?", t):
            n = ordinals.get(m[1]) or int(m[1])
            return options[n - 1] if 1 <= n <= len(options) else None
        words = {w for w in tokens(t) if w not in _FILLER}
        hits = [o for o in options if words and words <= set(tokens(o["name"]))]
        return hits[0] if len(hits) == 1 else None

    async def _add(self, d: dict, quantity: int) -> tuple[str, bool]:
        try:
            await self.box.call("add_to_cart", dish_id=d["dish_id"], quantity=quantity)
        except ToolFailure as e:
            if e.code != "DIFFERENT_RESTAURANT":
                raise
            self.state["offer"] = {"dish_id": d["dish_id"], "name": d["name"], "quantity": quantity}
            return (f"Your cart has food from {self.cart['restaurant_name']}, and one order comes from one restaurant."
                    f" Start over with {_line(d)}?", True)
        return f"Added {quantity} × {_line(d)}.", False

    # ---- edits to a cart that already has something in it

    def _item(self, words: str) -> dict | None:
        items, wanted = self.cart["items"], {w for w in tokens(words) if w not in _FILLER}
        if wanted:
            return next((i for i in items if wanted & set(tokens(i["name"]))), None)
        return next((i for i in items if i["dish_id"] == self.state.get("last_dish")), items[-1])

    async def _edit(self, t: str, raw: str) -> tuple[str, bool] | None:
        if m := re.search(r"\b(?:swap|replace|change)\s+(?:the |my )?(.+?)\s+(?:for|with|to)\s+(.+)", t):
            return await self._swap(self._item(m[1]), m[2])
        if re.search(r"\b(?:something|make it|a bit)\b.*\b(?:milder|less spicy|spicier|cheaper|faster)\b", t):
            return await self._swap(self._item(""), t)
        if m := re.search(r"\b(?:remove|delete|drop|hata(?:o| do)?)\b(.*)", t):
            words = m[1] or t[:m.start()]
            if not (item := self._item(words)):
                return "That isn't in your cart.", False
            await self.box.call("add_to_cart", dish_id=item["dish_id"], quantity=0, mode="set")
            return f"Removed {item['name']}.", False
        if m := re.search(r"\b(?:one|ek|1)\s+(?:more|aur)\b(.*)|\banother\b(.*)", t):
            if item := self._item(m[1] or m[2] or ""):
                await self.box.call("add_to_cart", dish_id=item["dish_id"], quantity=1)
                return f"Added one more {item['name']}.", False
        m = (re.search(rf"\bmake (?:it|that|them|the (.+?))\s+{_NUM}\b", t) or re.search(rf"\b()(?:i want |only |just )?{_NUM} (?:of (?:it|them|those)|please)$", t)
             or re.search(rf"^()({'|'.join(NUMBERS)}|do|\d+) (?:kar do|kardo|karo)$", t) or re.search(rf"^(.+?) {_NUM} (?:kar do|kardo)$", t))
        if m and (item := self._item(m[1] or "")):
            n = 2 if m[2] == "do" else _number(m[2])
            await self.box.call("add_to_cart", dish_id=item["dish_id"], quantity=n, mode="set")
            return f"{item['name']} is now × {n}.", False
        return None

    async def _swap(self, item: dict | None, wish: str) -> tuple[str, bool]:
        if not item:
            return "I couldn't find that in your cart. Which dish should I swap?", True
        menu = await self.box.call("get_menu", restaurant_id=self.cart["restaurant_id"])
        in_cart = {i["dish_id"] for i in self.cart["items"]}
        choices = [d for d in menu["dishes"] if d["allowed"] and d["dish_id"] not in in_cart]
        if item["veg_type"] == "veg":
            choices = [d for d in choices if d["veg_type"] == "veg"]
        if _MILD.search(wish) or "milder" in wish:
            choices = [d for d in choices if d["spice_level"] < item["spice_level"]]
        elif _SPICY.search(wish):
            choices = [d for d in choices if d["spice_level"] > item["spice_level"]]
        if "cheap" in wish:
            choices = [d for d in choices if d["price"] < item["price"]]
        wanted = {w for w in tokens(wish) if w not in _FILLER and w in _vocabulary()}
        choices = [d for d in choices if wanted <= set(tokens(d["name"]))]
        if cap := self.state.get("limits", {}).get("max_total"):
            room = cap - self.cart["total"] + item["line_total"]
            choices = [d for d in choices if d["price"] * item["quantity"] <= room]
        if not choices:
            return f"{self.cart['restaurant_name']} has nothing like that which suits you. I left your cart as it was.", False
        new = max(choices, key=lambda d: d["rating"])
        await self.box.call("add_to_cart", dish_id=item["dish_id"], quantity=0, mode="set")
        try:
            await self.box.call("add_to_cart", dish_id=new["dish_id"], quantity=item["quantity"])
        except ToolFailure as e:
            await self.box.call("add_to_cart", dish_id=item["dish_id"], quantity=item["quantity"])
            return f"{e.message} I kept {item['name']}.", False
        return f"Swapped {item['name']} (spice {item['spice_level']}) for {new['name']} (spice {new['spice_level']}, ₹{new['price']}).", False

    # ---- new requests

    async def _find(self, t: str, raw: str) -> tuple[str, bool]:
        limits = self.state.get("limits", {})
        place = re.search(r"\bfrom\s+(.+?)(?:,|$| under| whatever)", t)
        quantity, rest = (1, t) if place else _quantity(t)
        cuisine = next((v for k, v in _CUISINE_WORDS.items() if re.search(rf"\b{k}\b", rest)), None)
        spice = {"max_spice": 2} if _MILD.search(rest) else {"min_spice": 4} if _SPICY.search(rest) else {}
        cleaned = re.sub(r"\bnew\s+delhi\b", " ", rest)
        words = [w for w in tokens(re.sub("|".join(rf"\b{k}\b" for k in _CUISINE_WORDS), " ", cleaned)) if w not in _FILLER and not w.isdigit()]
        filters = dict(spice)
        if cuisine:
            filters["cuisine"] = cuisine
        if re.search(r"(?<!non )(?<!non-)\bveg\b", rest):
            filters["diet"] = "veg"
        if re.search(r"\bcheap(est)?\b|\bsasta\b", rest):
            filters["sort"] = "price"
        elif re.search(r"\b(fast|quick|fastest|jaldi)\b", rest):
            filters["sort"] = "eta"

        self.state["wanted"] = quantity  # so that "the first one" after "10 paneer biryanis" still means ten
        if place:
            return await self._from_restaurant(place[1].strip())
        known = [w for w in words if w in _vocabulary()]
        if words and not known:
            return f"I couldn't find {' '.join(words)} on Twiggy. What else would you like? Biryani, dosa, noodles?", True
        if not (known or filters or extract(raw)[0]):
            return "What are you in the mood for? Tell me a dish or cuisine, and a budget if you have one.", True

        if known:
            filters["query"] = " ".join(known)
        if cap := limits.get("max_total"):
            filters["max_price"] = max(1, cap // quantity)
        found = await self.box.call("search_restaurants", **filters, limit=8)
        if not found["restaurants"]:
            return await self._nothing(found, known, cuisine, filters)
        if not known and not cuisine:  # an open request for food is a meal, so desserts go last
            self.state["options"].sort(key=lambda o: o["cuisine"] == "Desserts")
        options = self.state["options"] = self.state["options"][:5]
        same = next((r for r in found["restaurants"] if r["restaurant_id"] == self.cart["restaurant_id"]), None)
        if self.cart["items"] and not same:
            menu = await self.box.call("get_menu", restaurant_id=self.cart["restaurant_id"])
            fits = [d for d in menu["dishes"] if d["allowed"] and set(known) <= set(tokens(d["name"]))]
            if known and fits:
                same = {"name": self.cart["restaurant_name"], "dishes": sorted(fits, key=lambda d: -d["rating"])}
        best = options[0]
        if same:
            d = same["dishes"][0]
            best = {"dish_id": d["dish_id"], "name": d["name"], "price": d["price"], "eta": d["eta_minutes"], "restaurant": same["name"]}
        text, question = await self._add(best, quantity)
        others = [o for o in options if o["dish_id"] != best["dish_id"]][:2]
        if others and not question:
            text += " Other good options: " + "; ".join(_line(o) for o in others) + "."
        return text, question

    async def _nothing(self, found: dict, known: list[str], cuisine: str | None, filters: dict) -> tuple[str, bool]:
        """Say honestly why there is no match, then offer something that is safe. Adds nothing."""
        what = " ".join(known) or {"Desserts": "dessert", None: "a dish like that"}.get(cuisine, f"{cuisine} food")
        if found["blocked_dishes"]:
            why = f"I won't add {what}: every match {found['blocked_because'][0]}."
            keep = [w for w in known if not any(w in b for b in found["blocked_because"])]
            tries = [{**filters, "query": " ".join(keep)}] if keep and keep != known else []
            tries += [{k: v for k, v in filters.items() if k not in ("query", "cuisine")}]
        else:
            relaxed = {k: v for k, v in filters.items() if k != "max_price"}
            cap = self.state.get("limits", {}).get("max_total")
            why = f"I can't find {what} in {self.user['city']}" + (f" within ₹{cap}." if cap else " right now.")
            if cap:
                limits = self.state["limits"]
                self.state["limits"] = {k: v for k, v in limits.items() if k != "max_total"}  # look, don't add
                try:
                    near = await self.box.call("search_restaurants", **{**relaxed, "sort": "price", "limit": 3})
                finally:
                    self.state["limits"] = limits
                if near["restaurants"]:
                    cheapest = self.state["options"][0]
                    self.state["options"] = []
                    return f"{why} The cheapest is {_line(cheapest)}. Should I raise the limit, or look for something else?", True
            tries = [{k: v for k, v in filters.items() if k not in ("query", "cuisine", "min_spice", "max_spice")}]
        for attempt in tries:
            other = await self.box.call("search_restaurants", **{**attempt, "limit": 3})
            if other["restaurants"]:
                self.state["options"] = self.state["options"][:3]
                return f"{why} These are safe for you:\n{_menu_of_options(self.state['options'])}\nWhich one would you like?", True
        self.state["options"] = []
        return f"{why} Would you like to change something?", True

    async def _from_restaurant(self, name: str) -> tuple[str, bool]:
        with pool.connection() as c:
            rows = c.execute("SELECT id, name, is_open FROM restaurants WHERE city = %s", (self.user["city"],)).fetchall()
        wanted = set(re.findall(r"[a-z0-9]+", name.lower())) - {"the", "restaurant"}
        scored = sorted(rows, key=lambda r: -len(wanted & set(re.findall(r"[a-z0-9]+", r["name"].lower()))))
        exact = [r for r in scored if wanted and wanted <= set(re.findall(r"[a-z0-9]+", r["name"].lower()))]
        if not exact:
            near = [r["name"] for r in scored if r["is_open"] and wanted & set(re.findall(r"[a-z0-9]+", r["name"].lower()))][:3]
            hint = f" Did you mean {', '.join(near[:-1]) + ' or ' + near[-1] if len(near) > 1 else near[0]}?" if near else " What would you like to eat?"
            return f"I can't find {name.title()} in {self.user['city']}.{hint}", True
        r = exact[0]
        if not r["is_open"]:
            return f"{r['name']} is closed right now. What would you like from somewhere else?", True
        menu = await self.box.call("get_menu", restaurant_id=r["id"])
        cap = self.state.get("limits", {}).get("max_total") or 10**9
        safe = sorted((d for d in menu["dishes"] if d["allowed"] and d["price"] <= cap), key=lambda d: -d["rating"])
        if not safe:
            return f"Nothing at {r['name']} suits your diet, allergies and limits. Try somewhere else?", True
        d = safe[0]
        return await self._add({"dish_id": d["dish_id"], "name": d["name"], "price": d["price"], "eta": d["eta_minutes"], "restaurant": r["name"]}, 1)
