from math import asin, ceil, cos, radians, sin, sqrt

from . import config

# Delivery point used until the user shares an exact location.
CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946), "Mumbai": (19.0760, 72.8777), "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867), "Chennai": (13.0827, 80.2707), "Pune": (18.5204, 73.8567),
}
_ALIASES = {"bangalore": "Bengaluru", "blr": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai"}


def canonical_city(name: str) -> str | None:
    key = name.strip().lower()
    return _ALIASES.get(key) or next((c for c in CITY_CENTRES if c.lower() == key), None)


def distance_km(lat1, lng1, lat2, lng2) -> float:
    p1, p2 = radians(lat1), radians(lat2)
    h = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(radians(lng2 - lng1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def travel_minutes(km: float) -> int:
    return ceil(km * config.ROAD_FACTOR / config.SPEED_KMPH * 60)
