# Idempotent E-Commerce Backend (Checkout, Payment Webhook & AI Support)

A small e-commerce backend built to solve the problems real shops hit: **double charges, overselling, forged payment webhooks, and an AI support agent that must not be tricked into giving money away.**

**Stack:** FastAPI · PostgreSQL · Redis · LangGraph + Groq · Docker Compose · plain JS frontend

> ▶️ **[Watch the 3-minute demo](https://www.youtube.com/watch?v=RyAmEayC30M)**

---

## Run it (needs only Docker)

```bash
git clone https://github.com/mohantalupulaoct-alt/Ecommerce_site
cd Ecommerce_site
docker compose up --build
```

Open **http://localhost:8000** (shop UI) · **http://localhost:8000/docs** (interactive API docs)

No setup file is needed. To enable the AI assistant, add your free [Groq](https://console.groq.com) key:

```bash
cp .env.example .env     # then set GROQ_API_KEY=...
docker compose up --build
```

Without a key everything works except AI replies: chat messages are safely handed to a human ticket instead.

### Try it in 2 minutes
1. **Register** with `admin@shop.com`. This email becomes the admin. Open **Admin** and add a product.
2. **Logout, register a second user**, add the product to the cart and click **Checkout**. The order is `pending payment`.
3. The payment provider confirms by webhook. Simulate it with the command shown on the Orders tab:
   `docker compose exec api python scripts/simulate_provider.py pay <payment_ref> <amount_paise>`
   The order becomes `paid`.
4. Open **Support chat**: *"refund my order"*. Orders under ₹500 within 2 days are refunded instantly; others go to a human ticket.
5. Log in as admin → **Staff** tab to approve or close tickets.

---

## Problems this project solves

| Problem | How it's solved |
|---|---|
| A double-click or network retry creates **two orders** | `Idempotency-Key` header. The key and the order are saved in **one transaction**, so a retry replays the saved response instead of buying again. |
| **20 users buy the last 5 items** at the same instant | Postgres `SELECT … FOR UPDATE` row locks (taken in id order, so no deadlocks) with a Redis lock in front as a fast first guard. Exactly 5 orders succeed. |
| **Fake or replayed payment webhooks** | HMAC-SHA256 over `timestamp.body`, constant-time comparison, a 5-minute replay window, and a unique-event-id **dedupe table**. The provider gets a 2xx as soon as an event is handled, so it stops retrying. |
| Payment fails or the customer cancels | Stock is returned once. Refunds are unique per order, so they can never be paid twice. A payment that arrives **after** a cancel is refunded automatically. |
| AI support agent gets **prompt-injected** | The LLM never supplies a user id (tools read the logged-in user). Refund rules are plain code, not the LLM's decision. Max 8 steps per message. Every action is written to an audit log. |
| Anything fails in the AI path | Falls back to a **human ticket** (LLM down, tool crash, endless loop). Humans approve or close tickets in the Staff tab. |
| Chat spam / LLM cost | Redis rate limit: **10 messages per minute per user**, checked before the LLM is called. |

## Architecture

```mermaid
flowchart LR
    UI[Browser UI] --> API[FastAPI]
    PAY[Payment provider] -- signed webhook --> API
    API --> PG[(PostgreSQL)]
    API --> RD[(Redis<br/>locks + rate limit)]
    API --> AG[LangGraph agent]
    AG --> LLM[Groq LLM]
    AG -- "verified tools only" --> API
```

**Order lifecycle:** `pending_payment` → `paid` → (`refunded`) · or `failed` / `cancelled`. Stock is reserved at checkout and returned on failure or cancel.

## API overview

| Area | Endpoints | Access |
|---|---|---|
| Auth | `POST /auth/register` · `/auth/login` · `/auth/refresh` · `GET /auth/me` | public / logged in |
| Roles | `PATCH /auth/users/{id}/role` | admin |
| Products | `GET /products` · `POST/PATCH/DELETE /products` | public / admin |
| Cart | `GET/POST/PATCH/DELETE /cart…` | logged in |
| Checkout | `POST /checkout` (needs `Idempotency-Key`) · `GET /orders` · `POST /orders/{id}/cancel` | logged in |
| Webhook | `POST /webhooks/payment` | signed requests only |
| Support | `POST /support/chat` · `GET /support/tickets` · `POST /support/tickets/{id}/resolve` | logged in / staff |

Roles: `customer`, `support`, `admin`. The role is read from the database on every request, so changes apply immediately.

## AI agent rules (refunds)

- **Under ₹500 and within 48 hours of purchase** → refunded instantly.
- Larger or older orders → ticket for a human, order left untouched.
- Unpaid or already-refunded orders → refused, no ticket.
- Tools: `get_my_cart`, `get_my_orders`, `get_order_status`, `request_refund`, `escalate_to_human`.

## Project structure

```
app/
  main.py          app + router list         config.py     settings from environment
  models.py        all DB tables             schemas.py    all request/response shapes
  security.py      passwords, JWT, RBAC      cache.py      Redis lock + rate limiter
  agent.py         LangGraph agent, tools, refund policy, audit log
  routers/         auth · products · cart · checkout · webhooks · support
frontend/          index.html · style.css · app.js  (served at /ui)
scripts/           simulate_provider.py  (fake payment provider)
Dockerfile · docker-compose.yml
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `JWT_SECRET` | dev value | Signs login tokens. **Change in production.** |
| `WEBHOOK_SECRET` | dev value | Shared secret with the payment provider |
| `ADMIN_EMAIL` | `admin@shop.com` | Registering with this email creates the admin |
| `GROQ_API_KEY` | empty | Enables AI replies |
| `CHAT_RATE_LIMIT` | `10` | Chat messages per user per window |

Run without Docker: install Postgres and Redis, `pip install -r requirements.txt`, copy `.env.example` to `.env`, then `uvicorn app.main:app`.

## Known limitations (what I'd do next)

- Tables are created at startup with `create_all`. A real deployment would use Alembic migrations.
- Refunds and the payment provider are **simulated**. A real build would call the provider's refund API from a background job.
- Chat is stateless per message, with no conversation memory yet.
- No automated test suite in the repo yet. Concurrency (20 buyers / 5 items, duplicate webhooks, double refunds) was verified with parallel-request scripts.
- Login tokens are kept in `localStorage`, which is fine for a demo but not for production.
