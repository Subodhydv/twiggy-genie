import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
DISHES = json.loads((DATA / "dishes.json").read_text())
RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}


def dish(city="Bengaluru", open_=True, **want):
    """First dataset dish matching: allergen='peanut', without='soy', name='Paneer', veg_type='veg', max_price=..."""
    for d in DISHES:
        r = RESTAURANTS[d["restaurant_id"]]
        if (r["city"] == city and r["is_open"] == open_
                and ("allergen" not in want or want["allergen"] in d["allergens"])
                and ("without" not in want or want["without"] not in d["allergens"])
                and ("name" not in want or want["name"].lower() in d["name"].lower())
                and ("veg_type" not in want or d["veg_type"] == want["veg_type"])
                and ("jain" not in want or d["jain_friendly"] == want["jain"])
                and ("max_price" not in want or d["price"] <= want["max_price"])
                and ("min_price" not in want or d["price"] >= want["min_price"])
                and ("restaurant" not in want or d["restaurant_id"] == want["restaurant"])
                and ("not_restaurant" not in want or d["restaurant_id"] != want["not_restaurant"])):
            return d
    raise LookupError(want)


class Chat:
    def __init__(self, client, engine="rules"):
        self.client, self.engine, self.conversation = client, engine, None

    def say(self, text):
        events = []
        with self.client.stream("POST", "/api/chat", json={"message": text, "conversation_id": self.conversation, "engine": self.engine}, timeout=120) as r:
            assert r.status_code == 200, r.read()
            name = None
            for line in r.iter_lines():
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    events.append((name, json.loads(line[6:])))
        turn = Turn(events)
        self.conversation = turn.get("start")["conversation_id"]
        return turn


class Turn:
    def __init__(self, events):
        self.events = events
        self.text = "".join(d["text"] for e, d in events if e == "delta")
        self.tools = [d["name"] for e, d in events if e == "tool_start"]
        self.done = self.get("done") or {}
        self.error = self.get("error")
        self.preview = (self.get("preview") or {}).get("preview")
        self.order = (self.get("order") or {}).get("order")

    def get(self, name):
        return next((d for e, d in reversed(self.events) if e == name), None)
