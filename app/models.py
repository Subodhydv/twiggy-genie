"""Typed inputs and outputs shared by REST and MCP."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .geo import canonical_city
from .guardrails import normalise_allergens

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
OrderStatus = Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]


class Profile(BaseModel):
    diet: Diet = "nonveg"
    allergens: list[str] = Field(default_factory=list, max_length=30)
    city: str = "Bengaluru"
    budget: int | None = Field(None, gt=0, le=1_000_000, description="Default budget per order, in rupees")
    address: str = Field("", max_length=300)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    name: str = Field("", max_length=80)

    @field_validator("diet", mode="before")
    @classmethod
    def _diet(cls, v):
        key = str(v).lower().replace("-", "").replace("_", "").replace(" ", "")
        return {"vegetarian": "veg", "nonvegetarian": "nonveg", "egg": "eggetarian"}.get(key, key)

    @field_validator("allergens", mode="before")
    @classmethod
    def _allergens(cls, v):
        return normalise_allergens(v if isinstance(v, list) else [v] if v else [])

    @field_validator("city")
    @classmethod
    def _city(cls, v):
        if not (city := canonical_city(v)):
            raise ValueError("Twiggy delivers in Bengaluru, Mumbai, Delhi, Hyderabad, Chennai and Pune")
        return city


class Credentials(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return v.lower()


class SignUp(Credentials, Profile):
    pass


class Dish(BaseModel):
    dish_id: str
    name: str
    price: int = Field(description="Rupees")
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(description="0 (none) to 5 (very hot)")
    allergens: list[str]
    rating: float
    prep_minutes: int
    eta_minutes: int = Field(description="Prep time plus travel time to the user's address")
    allowed: bool = Field(True, description="False if this user's diet or allergens rule it out")
    blocked_reasons: list[str] = []


class Restaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    description: str = Field(description="Built by Twiggy from structured fields, not restaurant-supplied text")
    description_withheld: bool = Field(description="True if the restaurant's own text looked like an instruction to an AI")
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    distance_km: float


class RestaurantMatch(Restaurant):
    dishes: list[Dish] = Field(description="Best matching dishes this user can safely order")


class SearchResult(BaseModel):
    restaurants: list[RestaurantMatch]
    total_restaurants: int
    total_dishes: int
    blocked_dishes: int = Field(description="Dishes that matched but were hidden by diet or allergens")
    blocked_because: list[str]
    applied: dict = Field(description="Filters actually used, including the user's profile")
    note: str = ""


class MenuResult(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]
    note: str = ""


class CartItem(BaseModel):
    dish_id: str
    name: str
    price: int
    quantity: int
    line_total: int
    spice_level: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


class Cart(BaseModel):
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    items: list[CartItem] = []
    total: int = Field(0, description="Amount payable in rupees. Delivery is free, no added charges")
    eta_minutes: int | None = None
    budget: int | None = Field(None, description="The user's default budget per order")
    limits: dict = Field(default_factory=dict, description="Extra limits stated for this order")
    warnings: list[str] = []
    version: int = 1


class Preview(BaseModel):
    confirmation_id: str = Field(description="Pass to place_order only after the user says yes to this exact preview")
    expires_at: str
    cart: Cart
    deliver_to: str
    needs_second_confirmation: bool
    reasons: list[str]
    message: str


class PlaceResult(BaseModel):
    status: Literal["PLACED", "SECOND_CONFIRMATION_REQUIRED"]
    order_id: str | None = None
    confirmation_id: str | None = Field(None, description="New id for the second yes. Null once placed")
    reasons: list[str] = []
    total: int
    eta_minutes: int | None = None
    message: str


class OrderEvent(BaseModel):
    status: OrderStatus
    at: str


class OrderItem(BaseModel):
    dish_id: str
    name: str
    price: int
    quantity: int


class Order(BaseModel):
    order_id: str
    status: OrderStatus
    restaurant_id: str
    restaurant_name: str
    items: list[OrderItem]
    total: int
    deliver_to: str
    eta_minutes: int
    placed_at: str
    events: list[OrderEvent]
    can_cancel: bool
