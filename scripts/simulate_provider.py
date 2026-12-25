"""Fake payment provider: sends one signed webhook for an existing order.

    python scripts/simulate_provider.py pay  <payment_ref> <amount_paise>
    python scripts/simulate_provider.py fail <payment_ref> <amount_paise>

Options:
    --event-id ID   reuse an id to test duplicates (send the same command twice)
    --age SECONDS   backdate the timestamp to test replay rejection (e.g. --age 400)

Env: BASE_URL (default http://localhost:8000), WEBHOOK_SECRET (must match the API's .env).
"""
import argparse
import hashlib
import hmac
import json
import os
import time
import uuid

import httpx

BASE_URL = os.getenv("BASE_URL", "http://localhost:8000")
SECRET = os.getenv("WEBHOOK_SECRET", "whsec_change-me")

p = argparse.ArgumentParser()
p.add_argument("action", choices=["pay", "fail"])
p.add_argument("payment_ref")
p.add_argument("amount_paise", type=int)
p.add_argument("--event-id", default=f"evt_{uuid.uuid4().hex}")
p.add_argument("--age", type=int, default=0)
a = p.parse_args()

body = json.dumps({
    "id": a.event_id,
    "type": "payment.succeeded" if a.action == "pay" else "payment.failed",
    "data": {"payment_ref": a.payment_ref, "amount_paise": a.amount_paise},
}).encode()

ts = int(time.time()) - a.age
sig = hmac.new(SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()

r = httpx.post(
    f"{BASE_URL}/webhooks/payment",
    content=body,
    headers={"X-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"},
)
print(r.status_code, r.text)