"""The LLM path against a scripted OpenAI-compatible endpoint: streaming, tool use, gates, fallback."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import auth, config, db, orders
from app.agent import llm, runner
from app.models import Profile

from .helpers import DISHES, Turn, dish

RAW = {d["id"]: d for d in DISHES}


def text(s):
    return [{"choices": [{"delta": {"content": p}}]} for p in (s[:5], s[5:])] + [END]


def tool(name, extra=None, **args):
    raw = json.dumps(args)
    first = {"index": 0, "id": "c1", "function": {"name": name, "arguments": raw[:4]}, **(extra or {})}
    return [{"choices": [{"delta": {"tool_calls": [first]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": raw[4:]}}]}}]}, END]


END = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}}


@pytest.fixture
def fake(base, monkeypatch):
    """fake.script = list of replies: chunk lists, or an int HTTP status."""
    class Handler(BaseHTTPRequestHandler):
        script, requests = [], []

        def do_POST(self):
            self.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            step = self.script.pop(0)
            self.send_response(step if isinstance(step, int) else 200)
            self.end_headers()
            for chunk in ([] if isinstance(step, int) else step):
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "LLM_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "LLM_MODELS", ["first", "second"])
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    if db.pool.closed:
        db.pool.open()
    yield Handler
    server.shutdown()


def turn(user, message, conversation=None):
    events = []

    async def emit(event, **data):
        events.append((event, data))

    asyncio.run(runner.run_turn(user, conversation, message, emit))
    return Turn(events)


def test_streams_calls_tools_and_previews(fake):
    user, d = auth.create_user(Profile()), dish(max_price=300)
    signature = {"extra_content": {"google": {"thought_signature": "abc"}}}
    fake.script = [tool("add_to_cart", signature, dish_id=d["id"]), text("Added it for you.")]
    t = turn(user, "masala dosa")
    assert t.text.startswith("Added it for you.") and t.preview["cart"]["total"] == d["price"]
    assert t.done["engine"] == "llm" and t.done["cost_usd"] == pytest.approx((2000 * 0.30 + 200 * 2.5) / 1e6)
    sent = fake.requests[-1]["messages"]
    assert sent[-2]["tool_calls"][0]["extra_content"] == signature["extra_content"] and sent[-1]["role"] == "tool"
    assert "place_order" not in {x["function"]["name"] for x in fake.requests[0]["tools"]}
    assert turn(user, "yes", t.get("start")["conversation_id"]).order["status"] == "PLACED"


def test_model_cannot_place_or_cancel(fake):
    user, d = auth.create_user(Profile()), dish(max_price=300)
    orders.add_to_cart(user["id"], d["id"])
    conf = orders.preview_order(user["id"]).confirmation_id
    fake.script = [tool("place_order", confirmation_id=conf), text("Done.")]
    turn(user, "what is in my cart")
    assert orders.list_orders(user["id"]) == []
    placed = orders.place_order(user["id"], conf)
    fake.script = [tool("cancel_order", order_id=placed.order_id), text("Done.")]
    turn(user, "how long will it take")
    assert orders.track_order(user["id"]).status != "CANCELLED"


def test_users_words_override_model_arguments(fake):
    user = auth.create_user(Profile())
    fake.script = [tool("add_to_cart", dish_id=dish(allergen="peanut")["id"], exclude_allergens=[], max_total=99999), text("Sorry.")]
    t = turn(user, "something spicy under 300, no peanuts")
    assert t.preview is None and "peanut" in t.get("tool_end")["summary"]


def test_ask_user_ends_the_turn(fake):
    fake.script = [tool("ask_user", question="What are you craving?")]
    t = turn(auth.create_user(Profile()), "something nice")
    assert t.done["question"] and t.text == "What are you craving?"


def test_falls_back_to_next_model_then_to_rules(fake):
    fake.script = [429, text("Hello.")]
    t = turn(auth.create_user(Profile()), "hello")
    assert t.done["model"] == "second"
    fake.script = [429, 503]
    t = turn(auth.create_user(Profile()), "masala dosa")
    assert t.done["engine"] == "rules" and "Masala Dosa" in RAW[t.preview["cart"]["items"][0]["dish_id"]]["name"]


def test_fallback_does_not_repeat_an_edit(fake):
    user, d = auth.create_user(Profile()), dish(name="masala dosa", max_price=400)
    fake.script = [tool("add_to_cart", dish_id=d["id"]), 503, 503]
    t = turn(user, "masala dosa")
    assert t.preview["cart"]["items"][0]["quantity"] == 1 and len(t.preview["cart"]["items"]) == 1


def test_tool_schemas_are_plain(fake):
    specs = asyncio.run(llm.tool_specs())
    assert len(specs) == 8 and "anyOf" not in json.dumps(specs)


def test_jain_without_onion_garlic_enforces_diet_and_returns_meals(fake):
    user = auth.create_user(Profile(city="Bengaluru", diet="nonveg"))
    fake.script = [tool("search_restaurants", diet="veg"), text("Here are Jain meal options.")]
    t = turn(user, "Find Jain food in Bengaluru under ₹250, without onion and garlic.")
    assert t.done["engine"] == "llm"
    assert t.get("tool_start")["args"] == {"diet": "jain", "max_price": 250}
    tool_out = json.loads(fake.requests[-1]["messages"][-1]["content"])
    assert tool_out["restaurants"] and tool_out["restaurants"][0]["cuisine"] != "Desserts"
    assert all(d["price"] <= 250 and RAW[d["id"]]["jain_friendly"] for r in tool_out["restaurants"] for d in r["dishes"])
    sys_prompt = fake.requests[0]["messages"][0]["content"]
    assert "Desserts" in sys_prompt and "ingredient" in sys_prompt.lower()
