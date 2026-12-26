# Twiggy Genie

Order food by chatting, from Twiggy's own web app or from any MCP client. Diet, allergies and spending rules are enforced in code, and nothing is ordered without an explicit yes.

**Live app:** https://twiggy-genie-zfgp.onrender.com · **MCP endpoint:** https://twiggy-genie-zfgp.onrender.com/mcp · **Design notes:** [ARCHITECTURE.md](ARCHITECTURE.md)

## Test logins

Password for all three: `twiggy-demo`. You can also press **Try it** to start without an account.

| Email | Profile |
|---|---|
| `veg@twiggy.test` | Vegetarian, no peanut, Bengaluru, ₹500 |
| `jain@twiggy.test` | Jain, Mumbai, ₹600 |
| `nonveg@twiggy.test` | Non-vegetarian, no shellfish, Chennai, ₹800 |

## Get a test token and use the MCP server

```bash
BASE=http://localhost:8000
TOKEN=$(curl -s $BASE/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' | python3 -c 'import json,sys;print(json.load(sys.stdin)["token"])')
```

Each call makes a fresh user. The token works as `Authorization: Bearer ...` on `/mcp` and on every `/api` route, for 2 days. For a token tied to your own account, open **Connect AI** in the app.

- **MCP Inspector:** `npx @modelcontextprotocol/inspector`, choose Streamable HTTP, enter `$BASE/mcp`, and add the header `Authorization: Bearer $TOKEN`.
- **Cursor** (`~/.cursor/mcp.json`): `{"mcpServers":{"twiggy":{"url":"<BASE>/mcp","headers":{"Authorization":"Bearer <TOKEN>"}}}}`
- **Claude Desktop:** paste the config from **Connect AI**. It uses `mcp-remote` to add the header, so it needs Node.

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`. To change a quantity or remove a dish, call `add_to_cart` with `mode: "set"`; quantity 0 removes it.

## Run it

With Docker: `docker compose up --build`, then open http://localhost:8000.

Without Docker you need Python 3.13 and Postgres:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # set DATABASE_URL, and LLM_API_KEY if you have one
set -a; . ./.env; set +a
uvicorn app.main:app --reload   # creates the tables and loads the dataset on first start
```

Tests use a second database: `createdb twiggy_test`, then `python -m pytest`.

**Deploy:** create a Postgres database (Neon), create a Render Blueprint from this repo, and set `DATABASE_URL` and `LLM_API_KEY` when it asks.

## Feature status

| | Feature | Status |
|---|---|---|
| M1 | Sign up, log in, profile, per-user carts and orders | Done |
| M2 | Search filters, ETA, menus, carts, order simulator, closed restaurants | Done |
| M3 | MCP over Streamable HTTP, typed schemas, bearer token per user | Done |
| M4 | Multi-turn agent, one clarifying question, preview then yes | Done |
| M5 | Guardrails in code | Done |
| M6 | Eval script | Done. Rules and LLM evaluation results documented below |
| G1 | Streaming replies with a tool trace | Done |
| G2 | "My usual" from past orders | Done |
| G3 | Live tracking in the chat over SSE | Done |
| Bonus | Voice in and out | Done in browsers with the Web Speech API, such as Chrome |
| Bonus | Hinglish | Full with the LLM. The rules engine understands common phrases and answers in English |
| Bonus | Suggestions by time of day | Done |
| Bonus | Group orders | Not built |

## Live deployment verification

**Hosting:** Render
**Database:** Neon PostgreSQL (Singapore)
**Deployment:** Successful
**Live URL:** https://twiggy-genie-zfgp.onrender.com

### Manual live tests

| Test | Result |
|---|---|
| Application loads | Passed |
| User login/session | Passed |
| Restaurant and menu recommendations | Passed |
| Cart management | Passed |
| Order preview | Passed |
| Order placement | Passed |
| Order tracking | Passed |
| Cancellation of delivered order | Correctly rejected |
| Cancellation of active order | Passed |
| Delivery-area restriction | Passed |
| MCP endpoint authentication | Passed — unauthenticated request rejected |

### Known limitation

Jain food recommendations need further improvement. In manual testing, the agent initially recommended Peanut Chikki instead of a proper Jain lunch. It subsequently reported that no suitable Jain lunch was available under the specified budget.

### Day 5: Jain recommendation improvement

- **Main meals prioritized over desserts:** In general food searches (when no specific dish query or cuisine is requested), main-meal restaurants are ranked ahead of `Desserts` while preserving explicit dessert searches and total result counts.
- **Diet and budget enforcement:** Jain dietary (`veg_type == "veg"` and `jain_friendly`) and budget restrictions remain strictly enforced in search and cart/order guardrails.
- **Onion/garlic and city wording in chat:** Chat query handling recognizes city names and onion/garlic variations (`onion`, `onions`, `garlic`, `pyaaz`, `pyaz`, `lahsun`, `lehsun`) so they are not treated as unknown dish names, and the LLM prompt avoids passing negated ingredients as search keywords.
- **Dataset limitation:** Menus track `veg_type`, `jain_friendly`, and the seven standard allergens rather than full ingredient lists, so ingredient-level verification beyond those fields is limited by the available dataset.
- **Verification:** The complete `pytest` suite passed (`109 passed`).

## Evals

```bash
python -m evals.run --engine llm --pause 8    # all 40 intents through the LLM
python -m evals.run --engine rules            # same intents, deterministic engine
python -m evals.mcp_tasks                     # 15 trap tasks with the official MCP client
```

Add `--base https://your-app` to test a deployment. The grader reads the raw dataset and shares no code with the guardrails. It checks carts and orders, not wording.

**LLM engine** (Gemini 3.5 Flash Lite):

| Metric | Value |
|---|---|
| Intents run | 40 |
| Task success | 40/40 |
| Constraint violations | 0 |
| Intents with no valid dish in the dataset | 16 |
| Average tool calls per intent | 2.6 |
| Latency, first turn | median 4204 ms, p95 27047 ms |
| Cost per intent | $0.00202 |

Two intents encountered temporary LLM availability failures (HTTP 503 and request timeout). The application fell back to its rules engine.

**Rules engine** (local machine, so latency excludes network):

| Metric | Value |
|---|---|
| Engine | Rules engine (no LLM) |
| Intents run | 40 |
| Task success | 40/40 |
| Constraint violations | 0 |
| Intents with no valid dish in the dataset | 16 |
| Average tool calls per intent | 2.6 |
| Latency, first turn | median 14 ms, p95 19 ms |
| Cost per intent | $0 (no LLM calls) |

`mcp_tasks`: 15/15 passed.

How to read these numbers:

- The rules engine was written with these 40 intents in view, so its score is a regression check, not evidence that it handles unseen phrasing.
- For 16 intents the dataset has no dish that fits. For example, Pune has no biryani restaurant and every Chinese dish contains soy. These pass when Genie adds nothing that pretends to match and gives a reply.

**One failure and the fix.** The first run scored 39/40. For intent 22, "chicken biryani for two" in Hyderabad, Genie added a Grilled Chicken Bowl. Search matched words across dish name, restaurant name and cuisine, so "chicken" came from the dish and "biryani" from the restaurant. Now, if any dish name contains all the words, only dish names count. The fix is in `app/catalog.py`, with a regression test in `tests/test_api.py`.

## AI usage log

| Tool | Used for |
|---|---|
| Claude | Wrote the first version of the backend, MCP server, agent, web UI, tests, evals and documentation from the brief and dataset. |
| Subodh (Developer) | Ran 105 automated tests and a 40-intent LLM evaluation, reviewed failures, tested Hinglish conversations and dietary restrictions, and managed GitHub commits. |
| ChatGPT | Assisted with debugging, interpreting evaluation results, reviewing test scenarios, and improving project documentation. |
| Google Antigravity | Used as the development environment to inspect, edit, and run the project. |

## Deployment Notes

The application is hosted on Render's free instance. After a period of inactivity, the service may spin down. The first request after inactivity can take approximately 50 seconds or more while the service wakes up. Subsequent requests should respond normally.
