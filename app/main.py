"""HTTP app: REST API, chat stream, order tracking stream, MCP endpoint and the web UI."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from anyio import to_thread
from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from . import auth, catalog, config, db, orders
from .agent import runner
from .errors import DomainError
from .mcp_server import mcp
from .models import Cart, Credentials, Diet, MenuResult, Order, PlaceResult, Preview, Profile, SearchResult, SignUp

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

# Stateless: any instance can answer any request, and a restart loses nothing.
# Host checking protects unauthenticated localhost servers; here every call needs a bearer token.
mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp", stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


@asynccontextmanager
async def lifespan(_: FastAPI):
    await to_thread.run_sync(db.init)
    await to_thread.run_sync(auth.ensure_demo_users)
    async with mcp.session_manager.run():
        yield
    db.pool.close()


app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)
login_limit = auth.RateLimiter(20, 300)
eval_limit = auth.RateLimiter(config.EVAL_TOKENS_PER_HOUR, 3600)
chat_limit = auth.RateLimiter(30, 60)


@app.exception_handler(DomainError)
async def on_domain_error(_: Request, e: DomainError):
    return JSONResponse(e.as_dict(), e.status)


@app.exception_handler(RequestValidationError)
async def on_invalid(_: Request, e: RequestValidationError):
    first = e.errors()[0]
    where = ".".join(str(p) for p in first["loc"] if p != "body")
    message = f"{where}: {first['msg']}".removeprefix(": ")
    return JSONResponse({"error": {"code": "INVALID_INPUT", "message": message}}, 422)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


# ---------------------------------------------------------------- identity

def _token(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else request.cookies.get(auth.SESSION_COOKIE)


def current_user(request: Request) -> dict:
    if not (user := auth.user_for_token(_token(request))):
        raise DomainError("UNAUTHENTICATED", "Please log in.", 401)
    return user


User = Annotated[dict, Depends(current_user)]


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _profile(u: dict) -> dict:
    return {k: u[k] for k in ("email", "name", "city", "address", "lat", "lng", "diet", "allergens", "budget")}


def _start_session(response: Response, user: dict) -> dict:
    response.set_cookie(auth.SESSION_COOKIE, auth.issue_token(user["id"], "session"), max_age=14 * 86400,
                        httponly=True, samesite="lax", secure=config.COOKIE_SECURE)
    return _profile(user)


@app.post("/api/auth/signup", status_code=201)
def signup(body: SignUp, request: Request, response: Response):
    login_limit.check(_ip(request))
    return _start_session(response, auth.sign_up(body))


@app.post("/api/auth/login")
def login(body: Credentials, request: Request, response: Response):
    login_limit.check(_ip(request))
    return _start_session(response, auth.log_in(body.email, body.password))


@app.post("/api/auth/guest", status_code=201)
def guest(body: Profile, request: Request, response: Response):
    """Try Genie without an email. The account lasts as long as the cookie."""
    login_limit.check(_ip(request))
    return _start_session(response, auth.create_user(body))


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    if token := _token(request):
        auth.revoke(token)
    response.delete_cookie(auth.SESSION_COOKIE)


@app.get("/api/me")
def me(user: User):
    return _profile(user)


@app.put("/api/me")
def update_me(body: Profile, user: User):
    return _profile(auth.update_profile(user["id"], body))


@app.post("/api/eval/token")
def eval_token(body: Profile, request: Request) -> dict[str, str]:
    """Contract endpoint: a fresh user with this profile, and a bearer token for /mcp and /api."""
    eval_limit.check(_ip(request))
    return {"token": auth.issue_token(auth.create_user(body)["id"], "eval")}


@app.post("/api/mcp-token")
def mcp_token(user: User) -> dict[str, str]:
    """A personal token for Claude Desktop, Cursor or MCP Inspector. Replaces the previous one."""
    auth.revoke_mcp_tokens(user["id"])
    return {"token": auth.issue_token(user["id"], "mcp"), "url": f"{config.PUBLIC_URL}/mcp"}


# ---------------------------------------------------------------- commerce

@app.get("/api/restaurants")
def restaurants(
    user: User, q: str = "", cuisine: str | None = None, diet: Diet | None = None,
    exclude_allergens: Annotated[list[str], Query()] = [], min_price: int | None = None, max_price: int | None = None,
    min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
    max_spice: int | None = None, include_closed: bool = False, sort: Literal["rating", "price", "eta", "spice"] = "rating",
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> SearchResult:
    return catalog.search(user, q, cuisine, diet, exclude_allergens, min_price, max_price, min_rating, max_eta_minutes,
                          min_spice, max_spice, include_closed, sort, limit)


@app.get("/api/restaurants/{restaurant_id}/menu")
def restaurant_menu(restaurant_id: str, user: User) -> MenuResult:
    return catalog.menu(user, restaurant_id)


class CartLine(BaseModel):
    dish_id: str
    quantity: int = Field(1, ge=0, le=config.MAX_QUANTITY)
    mode: Literal["add", "set"] = "add"
    replace_cart: bool = False


@app.get("/api/cart")
def get_cart(user: User) -> Cart:
    return orders.view_cart(user["id"])


@app.post("/api/cart/items")
def change_cart(body: CartLine, user: User) -> Cart:
    return orders.add_to_cart(user["id"], body.dish_id, body.quantity, body.mode, body.replace_cart)


@app.delete("/api/cart")
def empty_cart(user: User) -> Cart:
    return orders.clear_cart(user["id"])


@app.post("/api/orders/preview")
def preview(user: User) -> Preview:
    return orders.preview_order(user["id"])


class Confirmation(BaseModel):
    confirmation_id: str


@app.post("/api/orders")
def place(body: Confirmation, user: User) -> PlaceResult:
    return orders.place_order(user["id"], body.confirmation_id)


@app.get("/api/orders")
def order_history(user: User) -> list[Order]:
    return orders.list_orders(user["id"])


@app.get("/api/orders/{order_id}")
def order(order_id: str, user: User) -> Order:
    return orders.track_order(user["id"], order_id)


@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, user: User) -> Order:
    return orders.cancel_order(user["id"], order_id)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@app.get("/api/orders/{order_id}/events")
async def order_events(order_id: str, user: User):
    """Pushes the order each time its status changes, until it is delivered or cancelled."""
    first = await to_thread.run_sync(orders.track_order, user["id"], order_id)

    async def stream():
        current, last, quiet = first, None, 0
        while True:
            if current.status != last:
                last, quiet = current.status, 0
                yield _sse("order", current.model_dump())
            if last in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2)
            quiet += 1
            if quiet % 8 == 0:
                yield ": keep-alive\n\n"
            current = await to_thread.run_sync(orders.track_order, user["id"], order_id)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---------------------------------------------------------------- Genie

class ChatMessage(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    conversation_id: str | None = None
    engine: Literal["auto", "llm", "rules"] = "auto"


@app.post("/api/chat")
async def chat(body: ChatMessage, user: User):
    chat_limit.check(str(user["id"]))
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: str, **data):
        await queue.put(_sse(event, data))

    async def work():
        try:
            await runner.run_turn(user, body.conversation_id, body.message, emit, body.engine)
        except DomainError as e:
            await emit("error", message=e.message)
        except Exception:
            logging.getLogger("genie").exception("chat turn failed")
            await emit("error", message="Something went wrong. Nothing was ordered. Please try again.")
        finally:
            await queue.put(None)

    task = asyncio.create_task(work())  # keeps running if the browser disconnects mid-turn

    async def stream():
        while (item := await queue.get()) is not None:
            yield item
        await task

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/api/suggestions")
def suggestions(user: User) -> dict:
    """Starter prompts for the time of day in India, led by the user's usual."""
    hour = datetime.now(ZoneInfo("Asia/Kolkata")).hour
    slot, ideas = next((s, i) for limit, s, i in (
        (5, "Late night", ["Something quick under 250", "A dessert under 200", "Schezwan fried rice"]),
        (11, "Breakfast", ["Masala dosa in 30 minutes", "Idli sambar under 200", "Something light"]),
        (16, "Lunch", ["A light lunch under 300", "Biryani for two", "Kuch teekha 300 ke andar"]),
        (19, "Evening snack", ["Pav bhaji under 250", "Something spicy in 30 minutes", "Pani puri"]),
        (24, "Dinner", ["Dinner without dairy under 350", "Dal makhani and jeera rice", "Kuch teekha 300 ke andar"]),
    ) if hour < limit)
    usual = orders.usuals(user["id"], 1)
    first = [f"My usual from {usual[0]['restaurant']}"] if usual else []
    return {"slot": slot, "prompts": (first + ideas)[:3]}


@app.get("/healthz")
def health():
    with db.pool.connection() as c:
        n = c.execute("SELECT count(*) AS n FROM dishes").fetchone()["n"]
    return {"ok": True, "dishes": n, "llm": bool(config.LLM_API_KEY)}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(db.ROOT / "app/static/index.html", headers={
        "Cache-Control": "no-cache",
        "Content-Security-Policy": "default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com"
                                   "; img-src 'self' data:; frame-ancestors 'none'"})


app.mount("/static", StaticFiles(directory=db.ROOT / "app/static"), name="static")
app.mount("/", mcp_app)  # last, so it only sees /mcp; keeps the SDK's bearer-auth middleware
