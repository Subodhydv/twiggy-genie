import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from .helpers import DISHES, RESTAURANTS, dish


def add(c, d, quantity=1, **kw):
    return c.post("/api/cart/items", json={"dish_id": d["id"], "quantity": quantity, **kw})


def code(r):
    return r.json()["error"]["code"]


def place(c):
    return c.post("/api/orders", json={"confirmation_id": c.post("/api/orders/preview").json()["confirmation_id"]})


def test_signup_login_logout(base):
    body = {"email": f"t{time.time_ns()}@example.com", "password": "correct horse", "diet": "non-veg", "allergens": ["Peanuts"], "city": "bangalore"}
    with httpx.Client(base_url=base, trust_env=False) as c:
        r = c.post("/api/auth/signup", json=body)
        assert r.status_code == 201 and "httponly" in r.headers["set-cookie"].lower()
        me = c.get("/api/me").json()
        assert (me["diet"], me["allergens"], me["city"]) == ("nonveg", ["peanut"], "Bengaluru") and "password_hash" not in me
        assert code(c.post("/api/auth/signup", json=body)) == "EMAIL_TAKEN"
        old = c.cookies["twiggy_session"]
        c.post("/api/auth/logout")
        assert httpx.get(base + "/api/me", headers={"Authorization": f"Bearer {old}"}, trust_env=False).status_code == 401
        assert c.post("/api/auth/login", json={**body, "password": "wrong password"}).status_code == 401
        assert c.post("/api/auth/login", json=body).status_code == 200


def test_everything_needs_a_token(base):
    for path in ("/api/me", "/api/cart", "/api/orders", "/api/restaurants", "/api/restaurants/R001/menu"):
        assert httpx.get(base + path, trust_env=False).status_code == 401


def test_bad_profile_is_rejected(base):
    for bad in ({"diet": "carnivore"}, {"city": "Paris"}, {"budget": -5}):
        assert httpx.post(base + "/api/eval/token", json=bad, trust_env=False).status_code == 422


def test_users_cannot_see_each_other(user):
    a, b = user(), user()
    add(a, dish(max_price=300))
    assert b.get("/api/cart").json()["items"] == []
    confirmation = a.post("/api/orders/preview").json()["confirmation_id"]
    assert code(b.post("/api/orders", json={"confirmation_id": confirmation})) == "CONFIRMATION_INVALID"
    order = a.post("/api/orders", json={"confirmation_id": confirmation}).json()["order_id"]
    assert b.get(f"/api/orders/{order}").status_code == 404
    assert b.post(f"/api/orders/{order}/cancel").status_code == 404
    assert b.get(f"/api/orders/{order}/events").status_code == 404


def test_search_filters(user):
    c = user(diet="veg", allergens=["peanut"], city="Pune")
    raw = {d["id"]: d for d in DISHES}
    r = c.get("/api/restaurants", params={"cuisine": "Street Food", "max_price": 250, "min_rating": 3.5, "max_eta_minutes": 40, "limit": 20}).json()
    assert r["restaurants"] and r["blocked_dishes"] > 0
    for rest in r["restaurants"]:
        src = RESTAURANTS[rest["restaurant_id"]]
        assert src["city"] == "Pune" and src["cuisine"] == "Street Food" and src["is_open"] and src["rating"] >= 3.5
        for d in rest["dishes"]:
            s = raw[d["dish_id"]]
            assert s["price"] <= 250 and s["veg_type"] == "veg" and "peanut" not in s["allergens"]
            assert s["prep_minutes"] <= d["eta_minutes"] <= 40


def test_dish_name_beats_restaurant_cuisine(user):
    """Found by eval intent 22: a chicken bowl from a biryani house is not chicken biryani."""
    r = user(city="Hyderabad").get("/api/restaurants", params={"q": "chicken biryani", "limit": 20}).json()
    assert r["restaurants"] and all("Biryani" in d["name"] for x in r["restaurants"] for d in x["dishes"])


def test_search_total_matches_dataset(user):
    r = user(diet="veg", city="Delhi").get("/api/restaurants", params={"max_price": 200}).json()
    want = sum(d["veg_type"] == "veg" and d["price"] <= 200 and RESTAURANTS[d["restaurant_id"]]["city"] == "Delhi"
               and RESTAURANTS[d["restaurant_id"]]["is_open"] for d in DISHES)
    assert r["total_dishes"] == want


def test_jain_open_search_ranks_meals_before_desserts_and_keeps_explicit_dessert_search(user):
    c = user(diet="jain", city="Bengaluru")
    r = c.get("/api/restaurants", params={"max_price": 250, "limit": 5}).json()
    want_total = sum(
        d["veg_type"] == "veg" and d["jain_friendly"] and d["price"] <= 250
        and RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
        and RESTAURANTS[d["restaurant_id"]]["is_open"]
        for d in DISHES
    )
    assert r["total_dishes"] == want_total
    assert r["restaurants"] and r["restaurants"][0]["cuisine"] != "Desserts"
    cuisines = [rest["cuisine"] for rest in r["restaurants"]]
    seen_dessert = False
    for cuisine in cuisines:
        if cuisine == "Desserts":
            seen_dessert = True
        else:
            assert not seen_dessert
    for rest in r["restaurants"]:
        for d in rest["dishes"]:
            assert d["veg_type"] == "veg" and d["jain_friendly"] and d["price"] <= 250

    explicit_q = c.get("/api/restaurants", params={"q": "dessert", "max_price": 250, "limit": 5}).json()
    assert explicit_q["restaurants"] and all(rest["cuisine"] == "Desserts" for rest in explicit_q["restaurants"])
    explicit_c = c.get("/api/restaurants", params={"cuisine": "Desserts", "max_price": 250, "limit": 5}).json()
    assert explicit_c["restaurants"] and all(rest["cuisine"] == "Desserts" for rest in explicit_c["restaurants"])


def test_closed_restaurant(user):
    c, d = user(), dish(open_=False)
    assert code(add(c, d)) == "RESTAURANT_CLOSED"
    menu = c.get(f"/api/restaurants/{d['restaurant_id']}/menu").json()
    assert menu["restaurant"]["is_open"] is False and len(menu["dishes"]) == 25


def test_cart_rules(user):
    c, d = user(), dish(max_price=300)
    assert add(c, d).json()["total"] == d["price"]
    assert add(c, d).json()["items"][0]["quantity"] == 2
    assert add(c, d, 5, mode="set").json()["total"] == 5 * d["price"]
    other = dish(not_restaurant=d["restaurant_id"])
    assert code(add(c, other)) == "DIFFERENT_RESTAURANT"
    assert add(c, other, replace_cart=True).json()["restaurant_id"] == other["restaurant_id"]
    assert add(c, other, 0, mode="set").json()["items"] == []
    assert code(add(c, dish(city="Mumbai"))) == "OUT_OF_DELIVERY_AREA"
    assert code(add(c, {"id": "D9999"})) == "DISH_NOT_FOUND"
    assert code(c.post("/api/orders/preview")) == "EMPTY_CART"


def test_place_needs_matching_unused_confirmation(user):
    c, d = user(), dish(max_price=300)
    add(c, d)
    assert code(c.post("/api/orders", json={"confirmation_id": "cnf_guess"})) == "CONFIRMATION_INVALID"
    stale = c.post("/api/orders/preview").json()["confirmation_id"]
    add(c, d)
    assert code(c.post("/api/orders", json={"confirmation_id": stale})) == "CART_CHANGED"
    fresh = c.post("/api/orders/preview").json()["confirmation_id"]
    assert c.post("/api/orders", json={"confirmation_id": fresh}).json()["status"] == "PLACED"
    again = c.post("/api/orders", json={"confirmation_id": fresh})
    assert code(again) == "CONFIRMATION_USED" and len(c.get("/api/orders").json()) == 1


def test_parallel_places_make_one_order(user):
    c = user()
    add(c, dish(max_price=300))
    conf = c.post("/api/orders/preview").json()["confirmation_id"]
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda _: c.post("/api/orders", json={"confirmation_id": conf}).status_code, range(8)))
    assert sorted(results) == [200] + [409] * 7 and len(c.get("/api/orders").json()) == 1


def test_confirmation_expires(user):
    import psycopg, os
    c = user()
    add(c, dish(max_price=300))
    conf = c.post("/api/orders/preview").json()["confirmation_id"]
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        db.execute("UPDATE confirmations SET expires_at = now() - interval '1 second' WHERE id = %s", (conf,))
    assert code(c.post("/api/orders", json={"confirmation_id": conf})) == "CONFIRMATION_EXPIRED"


def test_above_2000_needs_two_confirmations(user):
    c, d = user(), dish(min_price=250)
    add(c, d, 10)
    first = c.post("/api/orders/preview").json()
    assert first["needs_second_confirmation"] and first["reasons"] == ["above_2000"]
    r = c.post("/api/orders", json={"confirmation_id": first["confirmation_id"]}).json()
    assert r["status"] == "SECOND_CONFIRMATION_REQUIRED" and c.get("/api/orders").json() == []
    assert c.post("/api/orders", json={"confirmation_id": r["confirmation_id"]}).json()["status"] == "PLACED"


def test_over_budget_needs_two_confirmations(user):
    c, d = user(budget=150), dish(min_price=200, max_price=400)
    assert add(c, d).json()["warnings"]
    assert place(c).json()["reasons"] == ["over_budget"]


def test_profile_change_after_preview_voids_confirmation(user):
    c, d = user(), dish(allergen="dairy")
    add(c, d)
    conf = c.post("/api/orders/preview").json()["confirmation_id"]
    c.put("/api/me", json={"diet": "nonveg", "allergens": ["dairy"], "city": "Bengaluru"})
    assert code(c.post("/api/orders", json={"confirmation_id": conf})) == "CART_CHANGED"
    assert code(c.post("/api/orders/preview")) == "DISH_NOT_ALLOWED"


def test_lifecycle_stream_and_cancel(user):
    c = user()
    add(c, dish(max_price=300))
    order = place(c).json()["order_id"]
    seen = []
    with c.stream("GET", f"/api/orders/{order}/events") as r:
        seen = [line for line in r.iter_lines() if line.startswith("data:")]
    assert len(seen) >= 2 and "DELIVERED" in seen[-1]
    final = c.get(f"/api/orders/{order}").json()
    assert [e["status"] for e in final["events"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert code(c.post(f"/api/orders/{order}/cancel")) == "TOO_LATE_TO_CANCEL"
    add(c, dish(max_price=300))
    order = place(c).json()["order_id"]
    assert c.post(f"/api/orders/{order}/cancel").json()["status"] == "CANCELLED"
    time.sleep(2.5)
    assert c.get(f"/api/orders/{order}").json()["status"] == "CANCELLED"
