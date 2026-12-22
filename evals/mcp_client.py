"""Thin helper over the official MCP client, shared by tests and evals."""
import json
from contextlib import asynccontextmanager

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


class Refused(Exception):
    def __init__(self, error: dict):
        super().__init__(error.get("message", ""))
        self.error = error


class Caller:
    def __init__(self, client: Client):
        self.client, self.count = client, 0

    async def __call__(self, name: str, **args) -> dict:
        self.count += 1
        r = await self.client.call_tool(name, args)
        if r.is_error:
            text = "".join(getattr(c, "text", "") for c in r.content)
            try:
                raise Refused(json.loads(text)["error"])
            except (ValueError, KeyError):
                raise Refused({"code": "BAD_ARGUMENTS", "message": text}) from None
        return r.structured_content

    async def error(self, name: str, **args) -> dict:
        """Call expecting a refusal, and return it."""
        try:
            out = await self(name, **args)
        except Refused as e:
            return e.error
        raise AssertionError(f"{name} was not refused: {out}")


@asynccontextmanager
async def connect(base: str, token: str, mode: str = "auto"):
    local = any(h in base for h in ("127.0.0.1", "localhost"))
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60, trust_env=not local) as http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http), mode=mode) as client:
            yield Caller(client)
