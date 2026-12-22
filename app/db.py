"""Postgres pool, schema creation and dataset seeding."""
import json
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

ROOT = Path(__file__).resolve().parent.parent

# check= replaces connections that a serverless Postgres (Neon) closed while idle.
# prepare_threshold=None keeps it compatible with transaction poolers.
pool = ConnectionPool(
    config.DATABASE_URL, min_size=1, max_size=10, open=False, timeout=20,
    check=ConnectionPool.check_connection,
    kwargs={"row_factory": dict_row, "prepare_threshold": None},
)


def init() -> None:
    pool.open(wait=True, timeout=60)
    with pool.connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(712026)")  # two workers booting together
        c.execute((ROOT / "app/schema.sql").read_text())
        if c.execute("SELECT count(*) AS n FROM dishes").fetchone()["n"] == 0:
            seed(c)


def seed(c) -> None:
    restaurants = json.loads((ROOT / "data/restaurants.json").read_text())
    dishes = json.loads((ROOT / "data/dishes.json").read_text())
    with c.cursor() as cur:
        for table, rows in (("restaurants", restaurants), ("dishes", dishes)):
            cols = list(rows[0])
            cur.executemany(
                f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('%(' + k + ')s' for k in cols)})"
                " ON CONFLICT (id) DO NOTHING", rows)
