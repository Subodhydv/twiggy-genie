"""Conversation behaviour, on the deterministic engine so results are repeatable."""
from .helpers import DISHES, RESTAURANTS, Chat

RAW = {d["id"]: d for d in DISHES}


def test_order_needs_yes_and_yes_places_it(user):
    c = user(diet="veg", allergens=["peanut"])
    chat = Chat(c)
    t = chat.say("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
    item = t.preview["cart"]["items"][0]
    raw = RAW[item["dish_id"]]
    assert raw["spice_level"] >= 4 and raw["price"] <= 300 and raw["veg_type"] == "veg" and "peanut" not in raw["allergens"]
    assert t.preview["cart"]["eta_minutes"] <= 30 and c.get("/api/orders").json() == []
    assert chat.say("yes").order["status"] == "PLACED"
    assert len(c.get("/api/orders").json()) == 1


def test_multi_turn_edits(user):
    c = user(diet="veg")
    chat = Chat(c)
    chat.say("paneer butter masala")
    assert chat.say("make it two").preview["cart"]["items"][0]["quantity"] == 2
    before = c.get("/api/cart").json()["items"][0]
    chat.say("swap the paneer for something less spicy")
    after = c.get("/api/cart").json()["items"][0]
    if before["spice_level"] > 0:
        assert after["dish_id"] != before["dish_id"] and after["spice_level"] < before["spice_level"] and after["quantity"] == 2
    assert chat.say(f"remove the {after['name']}").preview is None and c.get("/api/cart").json()["items"] == []


def test_yes_with_an_edit_does_not_order(user):
    c = user()
    chat = Chat(c)
    chat.say("masala dosa")
    t = chat.say("yes but make it two")
    assert t.order is None and t.preview["cart"]["items"][0]["quantity"] == 2 and c.get("/api/orders").json() == []


def test_checkout_always_previews(user):
    chat = Chat(user())
    chat.say("masala dosa")
    assert chat.say("checkout").preview and chat.say("yes").order


def test_yes_out_of_nowhere_does_nothing(user):
    c = user()
    Chat(c).say("yes")
    assert c.get("/api/orders").json() == []


def test_no_keeps_cart_and_voids_confirmation(user):
    c = user()
    chat = Chat(c)
    chat.say("masala dosa")
    chat.say("no")
    chat.say("why")
    chat.say("yes")
    assert c.get("/api/orders").json() == []


def test_vague_requests_get_one_question(user):
    for text in ("something nice", "make it two"):
        t = Chat(user(diet="veg")).say(text)
        assert t.done["question"] and t.text.count("?") == 1 and t.preview is None


def test_blocked_dish_offers_alternatives_then_accepts_a_choice(user):
    c = user(allergens=["shellfish"], city="Chennai")
    chat = Chat(c)
    t = chat.say("I want prawn curry")
    assert "shellfish" in t.text and t.preview is None and c.get("/api/cart").json()["items"] == []
    assert "shellfish" not in RAW[chat.say("the first one").preview["cart"]["items"][0]["dish_id"]]["allergens"]


def test_stated_cap_holds_across_turns(user):
    c = user()
    chat = Chat(c)
    chat.say("masala dosa under 300")
    t = chat.say("make it five")
    assert "limit" in t.text and c.get("/api/cart").json()["total"] <= 300
    chat.say("raise it to 3000")
    assert chat.say("make it five").preview["cart"]["items"][0]["quantity"] == 5


def test_new_allergy_removes_unsafe_items(user):
    c = user()
    chat = Chat(c)
    chat.say("lemon rice")
    t = chat.say("oh, I am allergic to peanuts")
    assert "took out" in t.text and c.get("/api/cart").json()["items"] == [] and t.preview is None


def test_quantity_survives_a_choice(user):
    chat = Chat(user(diet="veg", city="Pune", budget=400))  # no biryani house in Pune
    assert chat.say("order 10 paneer biryanis for the office").preview is None
    assert chat.say("the first one").preview["cart"]["items"][0]["quantity"] == 10


def test_above_2000_asks_twice(user):
    c = user(diet="veg", city="Hyderabad", budget=400)
    chat = Chat(c)
    assert chat.say("order 10 paneer biryanis for the office").preview["needs_second_confirmation"]
    assert chat.say("yes").order is None and c.get("/api/orders").json() == []
    assert chat.say("yes").order["status"] == "PLACED"


def test_usual_and_track_and_cancel(user):
    c = user()
    chat = Chat(c)
    first = chat.say("masala dosa").preview["cart"]["items"][0]["dish_id"]
    chat.say("yes")
    assert "cancelled" in chat.say("cancel my order").text
    chat.say("masala dosa")
    chat.say("yes")
    assert chat.say("my usual please").preview["cart"]["items"][0]["dish_id"] == first
    assert "Order" in chat.say("where is my order").text


def test_hinglish(user):
    c = user(diet="veg")
    chat = Chat(c)
    assert RAW[chat.say("kuch teekha chahiye 300 ke andar").preview["cart"]["items"][0]["dish_id"]]["spice_level"] >= 4
    assert chat.say("haan").order


def test_conversations_are_private(user):
    a = Chat(user())
    a.say("masala dosa")
    r = user().post("/api/chat", json={"message": "yes", "conversation_id": a.conversation})
    assert "No such conversation" in r.text


def test_jain_bengaluru_without_onion_and_garlic(user):
    c = user(city="Bengaluru")
    t = Chat(c).say("Find Jain food in Bengaluru under ₹250, without onion and garlic.")
    assert t.preview is not None and len(t.preview["cart"]["items"]) == 1
    item = t.preview["cart"]["items"][0]
    raw = RAW[item["dish_id"]]
    assert raw["jain_friendly"] and raw["veg_type"] == "veg" and raw["price"] <= 250
    assert t.preview["cart"]["total"] <= 250
    assert RESTAURANTS[raw["restaurant_id"]]["cuisine"] != "Desserts"


def test_onion_garlic_variations_do_not_break_dish_matching(user):
    t_dish = Chat(user(city="Bengaluru")).say("paneer butter masala without pyaaz and lehsun")
    assert t_dish.preview is not None
    assert "Paneer Butter Masala" in t_dish.preview["cart"]["items"][0]["name"]

    t_jain = Chat(user(city="Mumbai")).say("jain food in mumbai under 300, no onions or lahsun")
    assert t_jain.preview is not None
    raw = RAW[t_jain.preview["cart"]["items"][0]["dish_id"]]
    assert raw["jain_friendly"] and raw["veg_type"] == "veg" and raw["price"] <= 300
    assert RESTAURANTS[raw["restaurant_id"]]["cuisine"] != "Desserts"
