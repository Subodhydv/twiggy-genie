# Architecture

```mermaid
flowchart LR
  B[Genie web app] -->|cookie, SSE| API[FastAPI]
  X[Claude, Cursor, Inspector] -->|bearer token| MCP["/mcp, 8 tools"]
  API -->|chat turn| R[Runner: limits, yes gate, preview]
  R --> L[LLM planner]
  R -.->|no key or quota| F[Rules engine]
  L --> T[Toolbox]
  F --> T
  T -->|same tools, in process| MCP
  API -->|REST| S
  MCP --> S[Catalogue, cart and order services]
  S --> G[guardrails.py]
  S --> DB[(Postgres)]
```

One service, one process. The web UI, Genie and outside MCP clients all reach the same service functions, so there is one place where a rule can be right or wrong.

| Path | Holds |
|---|---|
| `app/guardrails.py` | Diet, allergen and injection rules. Pure functions |
| `app/catalog.py` | Search, menus, ETA |
| `app/orders.py` | Cart, confirmations, orders, simulator |
| `app/mcp_server.py` | The eight MCP tools |
| `app/agent/constraints.py` | Limits read from the user's words; what counts as a yes |
| `app/agent/runner.py` | One chat turn |
| `app/agent/llm.py`, `rules.py` | The two planners |

## Data model

```mermaid
erDiagram
  users ||--o{ tokens : has
  users ||--|| carts : owns
  carts ||--o{ cart_items : holds
  users ||--o{ confirmations : gets
  users ||--o{ orders : places
  users ||--o{ conversations : has
  conversations ||--o{ messages : holds
  restaurants ||--o{ dishes : serves
  dishes ||--o{ cart_items : in
  orders ||--|{ order_items : contains
  orders ||--|{ order_events : logs
  confirmations |o--o| orders : creates
```

- `tokens` stores only a SHA-256 of each token. Passwords use scrypt with a salt per user.
- `carts.version` goes up on every cart or profile change. A confirmation stores the version it was given for.
- `order_items` copies name and price, so an old order does not change when the menu does.

## Why the confirmation id lives in code

A prompt can ask a model to wait for a yes, but a model can be persuaded, confused or replaced by someone else's client. So the order depends on a database row, not on the model's judgement. `place_order` succeeds only if the row:

1. was created by `preview_order` for this user,
2. is unused and less than 10 minutes old,
3. matches the current cart version.

It then re-runs every guardrail. All of this happens in one transaction holding a lock on the user's cart, so eight parallel calls with one id create one order.

Above ₹2,000, or over the profile budget, the first call returns `SECOND_CONFIRMATION_REQUIRED` and a new id. The order needs that second id.

Inside Genie the gate is stricter. The model is never given `place_order`. Only `runner.py` calls it, and only when the whole message is a yes. "Yes but make it two" is an edit.

**Limit:** with an outside MCP client, the server can prove that a preview happened, not that a human read it. The tool descriptions ask the client to wait, and `place_order` is marked destructive so clients can prompt.

## How Genie decides to ask or act

- **Act** when there is something to search for: a dish, cuisine, taste, diet, budget, deadline or restaurant. A wrong guess costs little, because nothing is ordered before the preview.
- **Ask** when acting would be a guess: "something nice", or "make it two" with an empty cart. The LLM asks through an `ask_user` tool that ends the turn, so it can ask only one question.
- **Offer** when nothing fits: say why, list safe options, add nothing.

## Guardrails

| Threat | Defence |
|---|---|
| Allergen or diet | Checked in search, add, preview and place. Arguments can tighten the profile, never loosen it |
| Wrong label in the data | Dish names are checked too, so a "Prawn Curry" labelled veg is still blocked |
| Limits said in chat | Code reads "no peanuts" or "under 300" and adds it to every tool call |
| Unknown allergen, such as sesame | Kept, matched on dish names, and shown with a warning that menus have no such label |
| Injected descriptions | The original text is never returned. Tools send a description built from structured fields |
| Changed delivery address | No tool accepts an address |

## ETA and simulator

ETA is prep time plus travel time. Travel is the straight-line distance × 1.3, at 30 km/h. A cart uses its slowest dish. Without a shared location, distance is measured from the city centre.

Order status is computed from time elapsed since placing and saved when read. It needs no background worker and survives restarts.

## Trade-offs

- **`is_open` decides whether a restaurant is open.** `open_hours` is only displayed. Enforcing both would make results depend on when tests run.
- **The profile budget asks again; a cap for one order blocks.** A default budget is a habit. "Under 300" is an instruction.
- **Totals have no fees,** so "under 300" means what the user pays.
- **Opaque tokens, not JWT.** Each request costs a lookup, and tokens can be revoked at once. There is no OAuth, so clients that accept only OAuth cannot connect.
- **Two planners.** The rules engine is more code, but the demo keeps working when a free LLM quota runs out.
- **Tracking polls the database every 2 seconds per open order.** Fine at this size. At scale I would use `LISTEN/NOTIFY`.
- **Rate limits live in memory,** which is correct for one instance only.

## Next

OAuth for MCP, group orders from a shared link, and a larger eval set with paraphrased and Hinglish requests.
