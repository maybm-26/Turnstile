# Turnstile
> **Live Control Plane Dashboard:** [https://turnstile-zn1i.onrender.com](https://turnstile-zn1i.onrender.com)

**Execution locks and monotonic fencing tokens for high-stakes AI agent write & mutation tools.**

Read-only agent tools don't need locks—but when parallel AI agents trigger real-world mutations across external third-party APIs without native idempotency keys (like issuing refunds, sending customer emails, or updating CRM records), race conditions cause duplicate side effects. Turnstile stops collisions in 1–3 lines of Python or Node.js without requiring Redis, ZooKeeper, or Temporal.

<img width="953" height="442" alt="image" src="https://github.com/user-attachments/assets/2bb9eabb-acf3-4773-84a2-5925f06a010f" />

https://github.com/maybm-26/Turnstile/raw/main/Screen%20Recording%202026-11-19%20184806.mp4

---

## Why Turnstile?
* **Zero External Infrastructure Required:** Runs locally on Python's standard library with SQLite (`BEGIN IMMEDIATE`), or connects to PostgreSQL (`DATABASE_URL` with `SELECT ... FOR UPDATE` row locks) for multi-instance cloud deployments.
* **Crash-Safe Leases:** Every lock has a time-to-live (TTL). If an AI agent hangs or crashes, the lock automatically expires so your system never deadlocks.
* **Fencing Token Protection:** Every lease issues a strictly increasing fencing token, rejecting late writes from frozen or zombie workers.

---

## 60-Second Quickstart

### Install the Python SDK
```bash
pip install turnstile-sdk
```

### 1. Start the Turnstile Server
```bash
python server.py
```

### 2. Run the AI Agent Double-Refund Demo
In a second terminal:
```bash
python ai_agent_demo.py
```

---

### 3. Protect Any LangGraph, CrewAI, or MCP Tool in 1 Line

```python
from turnstile_sdk import TurnstileClient

turnstile = TurnstileClient("https://turnstile-zn1i.onrender.com")

@turnstile.guard(resource="stripe:refund:{customer_id}", owner="billing-agent", ttl=15)
def issue_refund(customer_id: str, amount: int):
    # Guaranteed single execution even if parallel agents collide
    return f"Refunded ${amount} to {customer_id}"
```

---

## Usage (3-Line Python SDK)

```python
from turnstile_sdk import TurnstileClient, TurnstileBusy

client = TurnstileClient("http://127.0.0.1:8765")

try:
    with client.lock("stripe:refund:customer_9821", owner="support-agent-1", ttl=10) as lease:
        # Only one agent can execute this block at a time
        client.demo_write("stripe:refund:customer_9821", "support-agent-1", lease["token"], "refunded_$500")
except TurnstileBusy:
    print("Another AI agent is already processing this customer!")
```

---

## Use With CrewAI (Prevent Parallel Agent Tool Collisions)

Wrap any CrewAI `@tool` with Turnstile so parallel agents never double-execute critical actions:

```python
from crewai.tools import tool
from turnstile_sdk import TurnstileClient, TurnstileBusy

turnstile = TurnstileClient("http://127.0.0.1:8765")

@tool("Issue Customer Refund")
def issue_refund(customer_id: str, amount: float) -> str:
    """Safely issues a one-time refund using a Turnstile execution lock."""
    try:
        with turnstile.lock(f"stripe:refund:{customer_id}", owner="crewai-worker", ttl=15) as lease:
            token = lease["token"]
            turnstile.demo_write(f"stripe:refund:{customer_id}", "crewai-worker", token, f"refunded_\${amount}")
            return f"Success: Refunded \${amount} to {customer_id} (token #{token})."
    except TurnstileBusy:
        return f"Blocked: Another agent is already processing a refund for {customer_id}."
```

---

## Project Structure
* `engine.py` — Atomic SQLite & PostgreSQL lease and monotonic fencing token engine.
* `server.py` — Lightweight HTTP JSON API (`/acquire`, `/release`, `/demo-write`, `/events`, `/health`) + live Control Plane UI.
* `turnstile_sdk.py` — Zero-dependency Python client with `@client.guard(...)` decorator and `with client.lock(...)` context manager.
* `ai_agent_demo.py` — Live simulation showing duplicate refund prevention and stale-token rejection.
