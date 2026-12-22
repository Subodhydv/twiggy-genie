"""One chat turn, start to finish.

Code owns the decisions that matter: what counts as a yes, when an order is placed,
when a preview is shown. The model or the rules engine only fills the cart and talks.
"""
import json
import logging
import time

from anyio import to_thread

from .. import config, orders
from ..db import pool
from ..catalog import policy_for
from ..errors import DomainError
from ..guardrails import violations
from . import llm
from .constraints import extract, is_checkout, is_no, is_yes, merge
from .rules import RulesAgent
from .toolbox import Toolbox, ToolFailure

log = logging.getLogger("genie")
HISTORY = 10


def load(user_id, conversation_id: str | None) -> tuple[str, dict, list[dict]]:
    with pool.connection() as c:
        row = None
        if conversation_id:
            row = c.execute("SELECT * FROM conversations WHERE id::text = %s AND user_id = %s", (conversation_id, user_id)).fetchone()
            if not row:
                raise DomainError("CONVERSATION_NOT_FOUND", "No such conversation.", 404)
        row = row or c.execute("INSERT INTO conversations (user_id) VALUES (%s) RETURNING *", (user_id,)).fetchone()
        rows = c.execute("SELECT role, content FROM messages WHERE conversation_id = %s ORDER BY id DESC LIMIT %s", (row["id"], HISTORY)).fetchall()
    return str(row["id"]), row["state"], rows[::-1]


def save(conversation_id: str, state: dict, user_text: str, reply: str) -> None:
    with pool.connection() as c:
        c.execute("UPDATE conversations SET state = %s WHERE id = %s", (json.dumps(state), conversation_id))
        with c.cursor() as cur:
            cur.executemany("INSERT INTO messages (conversation_id, role, content) VALUES (%s, %s, %s)",
                            [(conversation_id, "user", user_text), (conversation_id, "assistant", reply or "(no reply)")])


async def run_turn(user: dict, conversation_id: str | None, text: str, emit, engine: str = "auto") -> None:
    started = time.perf_counter()
    conversation_id, state, history = await to_thread.run_sync(load, user["id"], conversation_id)
    await emit("start", conversation_id=conversation_id)
    box = Toolbox(user["id"], text, state, emit)
    usage = {"model": None, "input": 0, "output": 0}
    used, question = "code", False
    pending = state.pop("pending", None)  # any reply other than a plain yes voids the old confirmation

    async def say(message: str):
        await emit("delta", text=message)
        return message

    if pending and is_yes(text):
        reply = await _place(box, state, pending, say)
    elif pending and is_no(text):
        reply = await say("Okay, nothing was ordered. Your cart is still here if you want to change something.")
    elif is_checkout(text) and (await to_thread.run_sync(orders.view_cart, user["id"])).items:
        reply = await say("Here is your order.") + await _preview(box, state, say, force=True)
    else:
        new = extract(text)[0]
        state["limits"] = merge(state.get("limits", {}), new)
        reply = await _drop_unsafe(user, box, state, say) if new else ""
        planned, question, used = await _plan(user, box, state, history, text, usage, engine, say)
        reply += planned + await _preview(box, state, say)

    await to_thread.run_sync(save, conversation_id, state, text, reply)
    cost = (usage["input"] * config.LLM_PRICE_IN + usage["output"] * config.LLM_PRICE_OUT) / 1e6
    await emit("done", engine=used, model=usage["model"], question=question, awaiting_confirmation="pending" in state,
               tool_calls=box.calls, input_tokens=usage["input"], output_tokens=usage["output"], cost_usd=round(cost, 6),
               ms=round((time.perf_counter() - started) * 1000))


async def _drop_unsafe(user, box: Toolbox, state: dict, say) -> str:
    """"Oh, and no peanuts" after the cart is filled: remove what is no longer safe, whatever the planner does."""
    policy = policy_for(user, state["limits"].get("diet"), state["limits"].get("exclude_allergens", ()))
    cart = await to_thread.run_sync(orders.view_cart, user["id"])
    gone = []
    for i in cart.items:
        dish = {"name": i.name, "allergens": i.allergens, "veg_type": i.veg_type, "jain_friendly": i.jain_friendly}
        if why := violations(dish, policy):
            await box.call("add_to_cart", dish_id=i.dish_id, quantity=0, mode="set")
            gone.append(f"{i.name} ({', '.join(why)})")
    return await say(f"I took out {' and '.join(gone)}. ") if gone else ""


async def _place(box: Toolbox, state: dict, pending: str, say) -> str:
    try:
        placed = await box.call("place_order", confirmation_id=pending)
    except ToolFailure as e:
        if e.code in ("CONFIRMATION_EXPIRED", "CART_CHANGED"):
            return await say("That preview is out of date, so I haven't ordered. ") + await _preview(box, state, say, force=True)
        return await say(e.message)
    if placed["status"] == "SECOND_CONFIRMATION_REQUIRED":
        state["pending"] = placed["confirmation_id"]
        why = " and ".join(orders.SECOND_YES_TEXT[r] for r in placed["reasons"])
        return await say(f"Checking once more. The total is ₹{placed['total']:,}: {why}. Reply yes again to place it.")
    limits = state.get("limits", {})
    state["limits"] = {k: v for k, v in limits.items() if k in ("diet", "exclude_allergens")}  # caps were for that order
    state.pop("options", None)
    await box.call("view_cart")
    await box.emit("order", order=(await to_thread.run_sync(orders.track_order, box.user_id, placed["order_id"])).model_dump())
    return await say(placed["message"])


async def _plan(user, box, state, history, text, usage, engine, say) -> tuple[str, bool, str]:
    cart = (await to_thread.run_sync(orders.view_cart, user["id"])).model_dump()
    usual = await to_thread.run_sync(orders.usuals, user["id"])
    if engine != "rules" and config.LLM_API_KEY:
        try:
            facts = llm.context(user, cart, state, usual)
            reply, question = await llm.run(box, history, facts, text, usage)
            return reply, question, "llm"
        except llm.LLMUnavailable as e:
            log.warning("LLM unavailable, using rules: %s", e)
            if engine == "llm":
                return await say("The language model is unavailable right now. Please try again."), False, "llm_failed"
            if box.changed:  # the model already edited the cart; do not repeat the edit
                return await say("I've updated your cart."), False, "rules"
    reply, question = await RulesAgent(box, user, cart, usual).reply(text)
    return await say(reply), question, "rules"


async def _preview(box: Toolbox, state: dict, say, force: bool = False) -> str:
    """After any cart change the user always sees a preview and is asked for a yes."""
    if (box.changed or force) and not box.preview:
        try:
            await box.call("preview_order")
        except ToolFailure as e:
            return "" if e.code == "EMPTY_CART" else await say("\n" + e.message)
    if not box.preview:
        return ""
    p, cap = box.preview, state.get("limits", {}).get("max_total")
    if cap and p["cart"]["total"] > cap:
        return await say(f"\nThe cart is ₹{p['cart']['total']:,}, over the ₹{cap:,} you asked for. Remove something, or raise the limit?")
    state["pending"] = p["confirmation_id"]
    await box.emit("preview", preview=p)
    twice = " I'll check with you once more after that, because of the amount." if p["needs_second_confirmation"] else ""
    return await say(f"\nTotal ₹{p['cart']['total']:,}, about {p['cart']['eta_minutes']} minutes. Reply yes to place it.{twice}")
