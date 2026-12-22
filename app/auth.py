"""Accounts and bearer tokens. A token, not a request parameter, decides who you are."""
import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from .db import pool
from .errors import DomainError
from .geo import CITY_CENTRES, distance_km
from .models import Profile, SignUp

SESSION_COOKIE = "twiggy_session"
LIFETIME_DAYS = {"session": 14, "mcp": 60, "eval": 2}


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    salt = base64.b64decode(stored.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


_DUMMY = hash_password("timing-equaliser")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def location(p: Profile) -> dict:
    """Resolve the delivery point. Without coordinates we use the city centre."""
    lat, lng = CITY_CENTRES[p.city]
    if p.lat is not None and p.lng is not None:
        if distance_km(p.lat, p.lng, lat, lng) > 60:
            raise DomainError("ADDRESS_OUTSIDE_CITY", f"That location is not in {p.city}.", 422)
        lat, lng = p.lat, p.lng
    return {"lat": lat, "lng": lng, "address": p.address.strip() or f"{p.city} city centre"}


def create_user(p: Profile, email: str | None = None, password: str | None = None) -> dict:
    row = {"email": email, "password_hash": hash_password(password) if password else None, "name": p.name,
           "city": p.city, "diet": p.diet, "allergens": p.allergens, "budget": p.budget, **location(p)}
    with pool.connection() as c:
        user = c.execute(
            f"INSERT INTO users ({','.join(row)}) VALUES ({','.join('%(' + k + ')s' for k in row)})"
            " ON CONFLICT (email) DO NOTHING RETURNING *", row).fetchone()
        if not user:
            raise DomainError("EMAIL_TAKEN", "An account with this email already exists.")
        c.execute("INSERT INTO carts (user_id) VALUES (%s)", (user["id"],))
    return user


def sign_up(body: SignUp) -> dict:
    return create_user(body, body.email, body.password)


def log_in(email: str, password: str) -> dict:
    with pool.connection() as c:
        user = c.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()
    ok = verify_password(password, user["password_hash"] if user else _DUMMY)
    if not (user and ok):
        raise DomainError("BAD_LOGIN", "Email or password is incorrect.", 401)
    return user


# Public logins for reviewers, listed in the README. They hold nothing but demo orders.
DEMO_PASSWORD = "twiggy-demo"
DEMO_USERS = {
    "veg@twiggy.test": Profile(name="Asha", diet="veg", allergens=["peanut"], city="Bengaluru", budget=500),
    "jain@twiggy.test": Profile(name="Mehul", diet="jain", city="Mumbai", budget=600),
    "nonveg@twiggy.test": Profile(name="Imran", diet="nonveg", allergens=["shellfish"], city="Chennai", budget=800),
}


def ensure_demo_users() -> None:
    for email, profile in DEMO_USERS.items():
        try:
            create_user(profile, email, DEMO_PASSWORD)
        except DomainError:
            pass  # already there


def update_profile(user_id, p: Profile) -> dict:
    """Bumping the cart version voids any confirmation given under the old profile."""
    row = {"name": p.name, "city": p.city, "diet": p.diet, "allergens": p.allergens, "budget": p.budget,
           **location(p), "id": user_id}
    with pool.connection() as c:
        user = c.execute(
            "UPDATE users SET name=%(name)s, city=%(city)s, diet=%(diet)s, allergens=%(allergens)s,"
            " budget=%(budget)s, lat=%(lat)s, lng=%(lng)s, address=%(address)s WHERE id=%(id)s RETURNING *",
            row).fetchone()
        c.execute("UPDATE carts SET version = version + 1 WHERE user_id = %s", (user_id,))
    return user


def issue_token(user_id, kind: str) -> str:
    token = f"twg_{kind}_{secrets.token_urlsafe(32)}"
    with pool.connection() as c:
        c.execute("DELETE FROM tokens WHERE expires_at < now()")
        c.execute("INSERT INTO tokens (token_hash, user_id, kind, expires_at)"
                  " VALUES (%s, %s, %s, now() + make_interval(days => %s))",
                  (_digest(token), user_id, kind, LIFETIME_DAYS[kind]))
    return token


def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    with pool.connection() as c:
        return c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id = t.user_id"
                         " WHERE t.token_hash = %s AND t.expires_at > now()", (_digest(token),)).fetchone()


def revoke(token: str) -> None:
    with pool.connection() as c:
        c.execute("DELETE FROM tokens WHERE token_hash = %s", (_digest(token),))


def revoke_mcp_tokens(user_id) -> None:
    with pool.connection() as c:
        c.execute("DELETE FROM tokens WHERE user_id = %s AND kind = 'mcp'", (user_id,))


class RateLimiter:
    """Sliding window per key, in process. Enough for one instance."""

    def __init__(self, limit: int, seconds: int):
        self.limit, self.seconds = limit, seconds
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 10_000:
                self.hits.clear()
            q = self.hits[key]
            while q and q[0] < now - self.seconds:
                q.popleft()
            if len(q) >= self.limit:
                raise DomainError("RATE_LIMITED", "Too many requests. Please wait and try again.", 429)
            q.append(now)
