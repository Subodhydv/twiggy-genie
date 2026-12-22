"""Tests run against a real server process and a real Postgres, through public interfaces."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "postgresql://twiggy:twiggy@localhost:5432/twiggy_test")
os.environ["SIM_SECONDS"] = "2,4,5,6"
os.environ["LLM_API_KEY"] = ""


@pytest.fixture(scope="session")
def base():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"], cwd=ROOT)
    for _ in range(100):
        try:
            if httpx.get(url + "/healthz", trust_env=False).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    yield url
    proc.terminate()
    proc.wait()


@pytest.fixture
def user(base):
    """user(diet=..., city=...) -> an HTTP client acting as a fresh user."""
    clients = []

    def make(**profile):
        token = httpx.post(base + "/api/eval/token", json=profile, trust_env=False).raise_for_status().json()["token"]
        c = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=30)
        c.token = token
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.close()
