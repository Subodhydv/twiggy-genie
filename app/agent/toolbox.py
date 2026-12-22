"""One turn's access to the MCP tools: applies limits, records the trace, remembers options."""
import json
import re
import time

from mcp.server.mcpserver.exceptions import ToolError

from ..mcp_server import acting_as, mcp
from .constraints import apply_to


class ToolFailure(Exception):
    def __init__(self, error: dict):
        super().__init__(error["message"])
        self.code, self.message, self.error = error["code"], error["message"], error


class Toolbox:
    def __init__(self, user_id, text: str, state: dict, emit):
        self.user_id, self.text, self.state, self.emit = user_id, text, state, emit
        self.calls = 0
        self.changed = False      # cart edited this turn
        self.preview = None       # latest preview of the current cart
        self.order = None         # order touched this turn

    async def call(self, name: str, **args) -> dict:
        args = apply_to(name, args, self.state.get("limits", {}))
        if name == "cancel_order" and not re.search(r"cancel|radd", self.text, re.I):
            raise ToolFailure({"code": "NOT_ASKED", "message": "The user did not ask to cancel an order."})
        self.calls += 1
        await self.emit("tool_start", id=self.calls, name=name, args=args)
        started, ok, out = time.perf_counter(), True, {}
        try:
            with acting_as(self.user_id):
                result = await mcp.call_tool(name, args)
            out = result.structured_content
        except ToolError as e:
            ok = False
            try:
                out = json.loads(str(e))["error"]
            except (ValueError, KeyError):
                out = {"code": "BAD_ARGUMENTS", "message": str(e)[:300]}
        await self.emit("tool_end", id=self.calls, name=name, ok=ok, ms=round((time.perf_counter() - started) * 1000),
                        summary=summarise(name, out) if ok else out["message"])
        if not ok:
            raise ToolFailure(out)
        await self._remember(name, args, out)
        return out

    async def _remember(self, name: str, args: dict, out: dict) -> None:
        if name in ("add_to_cart", "view_cart"):
            await self.emit("cart", cart=out)
        if name == "add_to_cart":
            self.changed, self.preview = True, None
            if any(i["dish_id"] == args["dish_id"].upper() for i in out["items"]):
                self.state["last_dish"] = args["dish_id"].upper()
        elif name == "preview_order":
            self.preview = out
            await self.emit("cart", cart=out["cart"])
        elif name == "search_restaurants":
            self.state["options"] = [
                {"dish_id": d["dish_id"], "name": d["name"], "price": d["price"], "eta": d["eta_minutes"],
                 "restaurant": r["name"], "cuisine": r["cuisine"]} for r in out["restaurants"] for d in r["dishes"][:1]]
        elif name in ("track_order", "cancel_order"):
            self.order = out


def summarise(name: str, out: dict) -> str:
    if name == "search_restaurants":
        text = f"{out['total_dishes']} dishes at {out['total_restaurants']} restaurants"
        return text + (f", {out['blocked_dishes']} blocked for you" if out["blocked_dishes"] else "")
    if name == "get_menu":
        ok = sum(d["allowed"] for d in out["dishes"])
        return f"{out['restaurant']['name']}: {ok} of {len(out['dishes'])} dishes suit you"
    if name in ("add_to_cart", "view_cart"):
        n = sum(i["quantity"] for i in out["items"])
        return f"{n} item{'s' * (n != 1)}, ₹{out['total']}" if n else "cart is empty"
    if name == "preview_order":
        return f"₹{out['cart']['total']}, waiting for your yes"
    if name == "place_order":
        return out["order_id"] or "second yes needed"
    return out.get("status", "").replace("_", " ").lower()
