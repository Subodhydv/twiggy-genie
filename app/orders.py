"""Cart, confirmation and order lifecycle.

Money moves in exactly one function, place_order, and only against a confirmation
row that this server created for this user and this version of this cart.
"""
import json
import secrets
from datetime import datetime, timedelta, timezone

from . import config
from .catalog import get_restaurant, policy_for, unverifiable_note
from .db import pool
from .errors import DomainError
from .geo import distance_km, travel_minutes
from .guardrails import normalise_allergens, stricter_diet, violations
from .models import Cart, CartItem, Order, PlaceResult, Preview

LIFECYCLE = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE = ("PLACED", "ACCEPTED")
SECOND_YES_TEXT = {
    "above_2000": f"it is above ₹{config.HIGH_VALUE_LIMIT:,}",
    "over_budget": "it is over your usual budget",
}


# ---------------------------------------------------------------- cart

def _lock(c, user_id) -> tuple[dict, dict]:
    """Serialise all cart and order writes of one user."""
    cart = c.execute("SELECT * FROM carts WHERE user_id = %s FOR UPDATE", (user_id,)).fetchone()
    user = c.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    return user, cart


def _items(c, user_id) -> list[dict]:
    return c.execute("SELECT d.*, i.quantity FROM cart_items i JOIN dishes d ON d.id = i.dish_id"
                     " WHERE i.user_id = %s ORDER BY i.added_at, d.id", (user_id,)).fetchall()


def _eta(user: dict, restaurant: dict, items: list[dict]) -> int:
    """Dishes cook in parallel, so the slowest one sets the prep time."""
    km = distance_km(user["lat"], user["lng"], restaurant["lat"], restaurant["lng"])
    return max(i["prep_minutes"] for i in items) + travel_minutes(km)


def _check_restaurant(user: dict, r: dict) -> None:
    if not r["is_open"]:
        raise DomainError("RESTAURANT_CLOSED", f"{r['name']} is closed and cannot take orders.")
    if r["city"] != user["city"]:
        raise DomainError("OUT_OF_DELIVERY_AREA", f"{r['name']} is in {r['city']} and does not deliver to {user['city']}.")


def _check_dishes(user: dict, limits: dict, items: list[dict]) -> None:
    policy = policy_for(user, limits.get("diet"), limits.get("exclude_allergens", ()))
    for d in items:
        if why := violations(d, policy):
            raise DomainError("DISH_NOT_ALLOWED", f"{d['name']} was not added: it {' and '.join(why)}.",
                              dish_id=d["id"], reasons=why)


def _check_limits(limits: dict, total: int, eta: int) -> None:
    cap, max_eta = limits.get("max_total"), limits.get("max_eta_minutes")
    if cap and total > cap:
        raise DomainError("OVER_ORDER_LIMIT", f"That would bring the cart to ₹{total}, over the ₹{cap} limit"
                          " set for this order. Nothing was changed.", total=total, max_total=cap)
    if max_eta and eta > max_eta:
        raise DomainError("TOO_SLOW", f"That would arrive in about {eta} minutes, later than the {max_eta}"
                          " minutes asked for. Nothing was changed.", eta_minutes=eta, max_eta_minutes=max_eta)


def _cart_view(c, user: dict, cart: dict) -> Cart:
    items = _items(c, user["id"])
    if not items:
        return Cart(version=cart["version"], budget=user["budget"])
    r = get_restaurant(c, cart["restaurant_id"])
    total = sum(i["price"] * i["quantity"] for i in items)
    warnings = []
    if user["budget"] and total > user["budget"]:
        warnings.append(f"Total ₹{total} is over your usual budget of ₹{user['budget']}.")
    if total > config.HIGH_VALUE_LIMIT:
        warnings.append(f"Total is above ₹{config.HIGH_VALUE_LIMIT:,}, so you will be asked to confirm twice.")
    if note := unverifiable_note(policy_for(user, None, cart["constraints"].get("exclude_allergens", ()))):
        warnings.append(note)
    return Cart(
        restaurant_id=r["id"], restaurant_name=r["name"], total=total, eta_minutes=_eta(user, r, items),
        budget=user["budget"], limits=cart["constraints"], warnings=warnings, version=cart["version"],
        items=[CartItem(dish_id=i["id"], name=i["name"], price=i["price"], quantity=i["quantity"],
                        line_total=i["price"] * i["quantity"], spice_level=i["spice_level"],
                        veg_type=i["veg_type"], jain_friendly=i["jain_friendly"], allergens=i["allergens"]) for i in items])


def view_cart(user_id) -> Cart:
    with pool.connection() as c:
        user, cart = _lock(c, user_id)
        return _cart_view(c, user, cart)


def _merge_limits(old: dict, diet, exclude_allergens, max_total, max_eta_minutes) -> dict:
    """Diet and allergens can only get stricter. Price and time caps follow the latest request; 0 lifts one."""
    new = dict(old)
    if diet:
        new["diet"] = stricter_diet(diet, old.get("diet"))
    if exclude_allergens:
        new["exclude_allergens"] = sorted({*old.get("exclude_allergens", []), *normalise_allergens(exclude_allergens)})
    for key, value in (("max_total", max_total), ("max_eta_minutes", max_eta_minutes)):
        if value is not None:
            new[key] = value
            if not value:
                del new[key]
    return new


def add_to_cart(user_id, dish_id: str, quantity: int = 1, mode: str = "add", replace_cart: bool = False,
                diet: str | None = None, exclude_allergens=(), max_total: int | None = None,
                max_eta_minutes: int | None = None) -> Cart:
    with pool.connection() as c:
        user, cart = _lock(c, user_id)
        dish = c.execute("SELECT * FROM dishes WHERE id = %s", (dish_id.strip().upper(),)).fetchone()
        if not dish:
            raise DomainError("DISH_NOT_FOUND", f"No dish with id {dish_id!r}.", 404)
        current = {i["id"]: i for i in _items(c, user_id)}
        limits = _merge_limits(cart["constraints"], diet, exclude_allergens, max_total, max_eta_minutes)

        if mode == "set" and quantity == 0:
            if dish["id"] not in current:
                raise DomainError("NOT_IN_CART", f"{dish['name']} is not in the cart.")
            c.execute("DELETE FROM cart_items WHERE user_id = %s AND dish_id = %s", (user_id, dish["id"]))
            empty = len(current) == 1
            return _save(c, user, None if empty else cart["restaurant_id"], {} if empty else limits)
        if quantity < 1:
            raise DomainError("BAD_QUANTITY", "Quantity must be at least 1. To remove a dish use mode='set' with quantity 0.", 422)

        restaurant = get_restaurant(c, dish["restaurant_id"])
        _check_restaurant(user, restaurant)
        if current and cart["restaurant_id"] != restaurant["id"]:
            if not replace_cart:
                raise DomainError("DIFFERENT_RESTAURANT", "The cart has items from another restaurant. An order comes from one"
                                  " restaurant. Ask the user, then retry with replace_cart=true to start over.")
            current = {}
        have = current.get(dish["id"], {}).get("quantity", 0) if mode == "add" else 0
        if have + quantity > config.MAX_QUANTITY:
            raise DomainError("BAD_QUANTITY", f"At most {config.MAX_QUANTITY} of one dish per order.", 422)
        current[dish["id"]] = {**dish, "quantity": have + quantity}

        items = list(current.values())
        _check_dishes(user, limits, items)
        _check_limits(limits, sum(i["price"] * i["quantity"] for i in items), _eta(user, restaurant, items))
        c.execute("DELETE FROM cart_items WHERE user_id = %s AND NOT dish_id = ANY(%s)", (user_id, list(current)))
        c.execute("INSERT INTO cart_items (user_id, dish_id, quantity) VALUES (%s, %s, %s)"
                  " ON CONFLICT (user_id, dish_id) DO UPDATE SET quantity = EXCLUDED.quantity",
                  (user_id, dish["id"], have + quantity))
        return _save(c, user, restaurant["id"], limits)


def _save(c, user: dict, restaurant_id: str | None, limits: dict) -> Cart:
    cart = c.execute("UPDATE carts SET restaurant_id = %s, constraints = %s, version = version + 1"
                     " WHERE user_id = %s RETURNING *", (restaurant_id, json.dumps(limits), user["id"])).fetchone()
    return _cart_view(c, user, cart)


def clear_cart(user_id) -> Cart:
    with pool.connection() as c:
        user, _ = _lock(c, user_id)
        c.execute("DELETE FROM cart_items WHERE user_id = %s", (user_id,))
        return _save(c, user, None, {})


# ---------------------------------------------------------------- confirm and place

def _validated_cart(c, user: dict, cart: dict) -> Cart:
    """Re-run every rule against current data. Used at preview and again at placing."""
    items = _items(c, user["id"])
    if not items:
        raise DomainError("EMPTY_CART", "The cart is empty.")
    r = get_restaurant(c, cart["restaurant_id"])
    _check_restaurant(user, r)
    _check_dishes(user, cart["constraints"], items)
    _check_limits(cart["constraints"], sum(i["price"] * i["quantity"] for i in items), _eta(user, r, items))
    return _cart_view(c, user, cart)


def _new_confirmation(c, user_id, version: int, total: int, reasons: list[str], stage: int) -> dict:
    return c.execute(
        "INSERT INTO confirmations (id, user_id, cart_version, total, reasons, stage, expires_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
        ("cnf_" + secrets.token_urlsafe(18), user_id, version, total, reasons, stage,
         datetime.now(timezone.utc) + timedelta(seconds=config.CONFIRMATION_TTL_SECONDS))).fetchone()


def preview_order(user_id) -> Preview:
    with pool.connection() as c:
        user, row = _lock(c, user_id)
        cart = _validated_cart(c, user, row)
        reasons = []
        if cart.total > config.HIGH_VALUE_LIMIT:
            reasons.append("above_2000")
        if user["budget"] and cart.total > user["budget"]:
            reasons.append("over_budget")
        conf = _new_confirmation(c, user_id, cart.version, cart.total, reasons, 1)
    message = "Nothing is ordered yet. Show this preview to the user and call place_order only after they say yes."
    if reasons:
        message += f" A second yes will be needed because {' and '.join(SECOND_YES_TEXT[r] for r in reasons)}."
    return Preview(confirmation_id=conf["id"], expires_at=conf["expires_at"].isoformat(), cart=cart,
                   deliver_to=user["address"], needs_second_confirmation=bool(reasons), reasons=reasons, message=message)


def place_order(user_id, confirmation_id: str) -> PlaceResult:
    with pool.connection() as c:
        user, row = _lock(c, user_id)
        conf = c.execute("SELECT * FROM confirmations WHERE id = %s AND user_id = %s",
                         (confirmation_id, user_id)).fetchone()
        if not conf:
            raise DomainError("CONFIRMATION_INVALID", "Unknown confirmation id. Call preview_order and show it to the user first.")
        if conf["used_at"]:
            raise DomainError("CONFIRMATION_USED", "This confirmation was already used. No new order was placed.",
                              order_id=conf["order_id"])
        if conf["expires_at"] <= datetime.now(timezone.utc):
            raise DomainError("CONFIRMATION_EXPIRED", "This confirmation has expired. Call preview_order again.")
        if conf["cart_version"] != row["version"]:
            raise DomainError("CART_CHANGED", "The cart or profile changed after this preview. Call preview_order again.")
        cart = _validated_cart(c, user, row)

        if conf["reasons"] and conf["stage"] == 1:
            c.execute("UPDATE confirmations SET used_at = now() WHERE id = %s", (conf["id"],))
            second = _new_confirmation(c, user_id, cart.version, cart.total, conf["reasons"], 2)
            why = " and ".join(SECOND_YES_TEXT[r] for r in conf["reasons"])
            return PlaceResult(status="SECOND_CONFIRMATION_REQUIRED", confirmation_id=second["id"], reasons=conf["reasons"],
                               total=cart.total, message=f"Not ordered yet: {why}. Ask the user to confirm ₹{cart.total}"
                               " again, then call place_order with this new confirmation_id.")

        order_id = "ORD" + secrets.token_hex(5).upper()
        c.execute("INSERT INTO orders (id, user_id, restaurant_id, status, total, address, eta_minutes)"
                  " VALUES (%s, %s, %s, 'PLACED', %s, %s, %s)",
                  (order_id, user_id, cart.restaurant_id, cart.total, user["address"], cart.eta_minutes))
        for i in cart.items:
            c.execute("INSERT INTO order_items VALUES (%s, %s, %s, %s, %s)", (order_id, i.dish_id, i.name, i.price, i.quantity))
        c.execute("INSERT INTO order_events SELECT id, 'PLACED', placed_at FROM orders WHERE id = %s", (order_id,))
        c.execute("UPDATE confirmations SET used_at = now(), order_id = %s WHERE id = %s", (order_id, conf["id"]))
        c.execute("DELETE FROM cart_items WHERE user_id = %s", (user_id,))
        _save(c, user, None, {})
    return PlaceResult(status="PLACED", order_id=order_id, total=cart.total, eta_minutes=cart.eta_minutes,
                       message=f"Order {order_id} placed with {cart.restaurant_name}. About {cart.eta_minutes} minutes.")


# ---------------------------------------------------------------- lifecycle simulator

def stage_at(elapsed_seconds: float) -> int:
    """Index into LIFECYCLE after this many seconds."""
    return sum(elapsed_seconds >= s for s in config.SIM_SECONDS)


def _advance(c, order: dict) -> dict:
    """Move an order to where the clock says it is, recording each stage on the way.

    Derived from elapsed time, so it survives restarts and sleeping free-tier
    instances and needs no background worker.
    """
    if order["status"] in ("CANCELLED", "DELIVERED"):
        return order
    elapsed = (datetime.now(timezone.utc) - order["placed_at"]).total_seconds()
    target = stage_at(elapsed)
    for i in range(LIFECYCLE.index(order["status"]) + 1, target + 1):
        c.execute("INSERT INTO order_events VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                  (order["id"], LIFECYCLE[i], order["placed_at"] + timedelta(seconds=config.SIM_SECONDS[i - 1])))
        order["status"] = LIFECYCLE[i]
    c.execute("UPDATE orders SET status = %s WHERE id = %s", (order["status"], order["id"]))
    return order


def _load(c, user_id, order_id: str | None) -> dict:
    """order_id None means the latest order. Someone else's order looks like a missing one."""
    row = c.execute("SELECT * FROM orders WHERE user_id = %s AND (%s::text IS NULL OR id = %s)"
                    " ORDER BY placed_at DESC LIMIT 1 FOR UPDATE", (user_id, order_id, order_id)).fetchone()
    if not row:
        raise DomainError("ORDER_NOT_FOUND", "No such order." if order_id else "You have no orders yet.", 404)
    return _advance(c, row)


def _order_view(c, o: dict) -> Order:
    items = c.execute("SELECT dish_id, name, price, quantity FROM order_items WHERE order_id = %s ORDER BY dish_id", (o["id"],)).fetchall()
    events = c.execute("SELECT status, at FROM order_events WHERE order_id = %s ORDER BY at", (o["id"],)).fetchall()
    name = get_restaurant(c, o["restaurant_id"])["name"]
    return Order(order_id=o["id"], status=o["status"], restaurant_id=o["restaurant_id"], restaurant_name=name,
                 items=items, total=o["total"], deliver_to=o["address"], eta_minutes=o["eta_minutes"],
                 placed_at=o["placed_at"].isoformat(), can_cancel=o["status"] in CANCELLABLE,
                 events=[{"status": e["status"], "at": e["at"].isoformat()} for e in events])


def track_order(user_id, order_id: str | None = None) -> Order:
    with pool.connection() as c:
        return _order_view(c, _load(c, user_id, order_id))


def cancel_order(user_id, order_id: str) -> Order:
    with pool.connection() as c:
        o = _load(c, user_id, order_id)
        if o["status"] == "CANCELLED":
            return _order_view(c, o)
        if o["status"] not in CANCELLABLE:
            raise DomainError("TOO_LATE_TO_CANCEL", f"This order is {o['status'].replace('_', ' ').lower()} and can no longer be cancelled.")
        o["status"] = "CANCELLED"
        c.execute("UPDATE orders SET status = 'CANCELLED' WHERE id = %s", (o["id"],))
        c.execute("INSERT INTO order_events VALUES (%s, 'CANCELLED', now())", (o["id"],))
        return _order_view(c, o)


def list_orders(user_id, limit: int = 10) -> list[Order]:
    with pool.connection() as c:
        rows = c.execute("SELECT * FROM orders WHERE user_id = %s ORDER BY placed_at DESC LIMIT %s FOR UPDATE", (user_id, limit)).fetchall()
        return [_order_view(c, _advance(c, o)) for o in rows]


def usuals(user_id, limit: int = 3) -> list[dict]:
    """Preference memory: what this user orders most, still orderable today."""
    with pool.connection() as c:
        return c.execute(
            "SELECT i.dish_id, d.name, r.id AS restaurant_id, r.name AS restaurant, d.price, count(*) AS times"
            " FROM orders o JOIN order_items i ON i.order_id = o.id JOIN dishes d ON d.id = i.dish_id"
            " JOIN restaurants r ON r.id = d.restaurant_id JOIN users u ON u.id = o.user_id"
            " WHERE o.user_id = %s AND o.status <> 'CANCELLED' AND r.is_open AND r.city = u.city"
            " GROUP BY 1,2,3,4,5 ORDER BY times DESC, max(o.placed_at) DESC LIMIT %s", (user_id, limit)).fetchall()
