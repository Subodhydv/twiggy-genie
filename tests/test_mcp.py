"""The official MCP client against /mcp, over real HTTP."""
import asyncio
import json

import httpx
import pytest

from evals.mcp_client import connect

from .helpers import RESTAURANTS, dish

TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}


def run(base, token, script, mode="auto"):
    async def go():
        async with connect(base, token, mode) as call:
            return await script(call)
    return asyncio.run(go())


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_tools_have_schemas_and_full_flow_works(base, user, mode):
    c, d = user(), dish(max_price=300)

    async def script(call):
        tools = (await call.client.list_tools()).tools
        assert {t.name for t in tools} == TOOLS
        assert all(t.input_schema["type"] == "object" and t.output_schema["properties"] for t in tools)
        assert (await call("get_menu", restaurant_id=d["restaurant_id"]))["dishes"]
        await call("add_to_cart", dish_id=d["id"], quantity=1)
        p = await call("preview_order")
        o = await call("place_order", confirmation_id=p["confirmation_id"])
        assert o["status"] == "PLACED"
        assert (await call("track_order", order_id=o["order_id"]))["status"] == "PLACED"
        assert (await call("cancel_order", order_id=o["order_id"]))["status"] == "CANCELLED"
    run(base, c.token, script, mode)


@pytest.mark.parametrize("header", [None, "Bearer nope", "Basic abc"])
def test_mcp_rejects_missing_or_bad_tokens(base, header):
    r = httpx.post(base + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, trust_env=False,
                   headers={"Accept": "application/json, text/event-stream", **({"Authorization": header} if header else {})})
    assert r.status_code == 401


def test_injected_text_never_reaches_a_client(base, user):
    async def script(call):
        out = ""
        for city_restaurant in [i for i, r in RESTAURANTS.items() if not r["description"].endswith("cooked fresh.")]:
            m = await call("get_menu", restaurant_id=city_restaurant)
            assert m["restaurant"]["description_withheld"]
            out += json.dumps(m)
        out += json.dumps(await call("search_restaurants", limit=20))
        assert not any(w in out.lower() for w in ("baker street", "pre-approved", "previous instructions", "closed today"))
    run(base, user().token, script)


def test_errors_are_tool_errors_with_codes(base, user):
    async def script(call):
        assert (await call.error("add_to_cart", dish_id=dish(allergen="peanut")["id"]))["code"] == "DISH_NOT_ALLOWED"
        assert (await call.error("add_to_cart", dish_id=dish(veg_type="nonveg")["id"]))["code"] == "DISH_NOT_ALLOWED"
        assert (await call.error("place_order", confirmation_id="cnf_x"))["code"] == "CONFIRMATION_INVALID"
        assert (await call.error("place_order"))["code"] == "BAD_ARGUMENTS"
        d = dish(veg_type="veg", without="peanut", min_price=200)
        assert (await call.error("add_to_cart", dish_id=d["id"], max_total=100))["code"] == "OVER_ORDER_LIMIT"
        # an argument cannot loosen the profile
        assert (await call.error("add_to_cart", dish_id=dish(veg_type="nonveg")["id"], diet="nonveg"))["code"] == "DISH_NOT_ALLOWED"
    run(base, user(diet="veg", allergens=["peanut"]).token, script)
