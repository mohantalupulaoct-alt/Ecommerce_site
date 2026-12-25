"""Payment webhook: POST /webhooks/payment

Defences, in the order they run:
  1. HMAC-SHA256 signature over "<timestamp>.<raw body>" with a shared secret. Without the secret an
     attacker cannot forge a valid signature. Compared in constant time (no timing leaks).
  2. Replay protection: the timestamp is part of the signed text (so it can't be changed) and must be
     within 5 minutes of now. A captured request replayed later is rejected.
  3. Dedupe table: event id is UNIQUE. Providers deliver "at least once", so the same event can arrive
     twice (even at the same instant). It is applied exactly once.
  4. Return 2xx as soon as the event is handled (or recognised as a duplicate), so the provider stops
     retrying. Return 5xx only if we really failed, so the provider retries.

Header format (Stripe-style):  X-Signature: t=<unix seconds>,v1=<hex hmac>
"""
import hashlib
import hmac
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Order, OrderStatus, WebhookEvent
from app.routers.checkout import create_refund, release_stock

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])

MAX_BODY_BYTES = 64 * 1024


# ---------- Signing helpers (the simulator imports these too) ----------
def compute_signature(secret: str, timestamp: int, body: bytes) -> str:
    signed_payload = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()


def _parse_signature_header(header: str | None) -> tuple[int, str]:
    try:
        parts = dict(p.split("=", 1) for p in (header or "").split(","))
        return int(parts["t"]), parts["v1"]
    except (KeyError, ValueError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed signature header")


# ---------- Payload ----------
class PaymentData(BaseModel):
    payment_ref: str
    amount_paise: int


class PaymentEvent(BaseModel):
    id: str
    type: str  # payment.succeeded | payment.failed
    data: PaymentData


# ---------- Verification dependency ----------
async def verified_event(request: Request) -> PaymentEvent:
    """Runs before the handler. Needs the RAW bytes: re-serialising parsed JSON would change them."""
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Payload too large")

    timestamp, received_sig = _parse_signature_header(request.headers.get("X-Signature"))

    expected = compute_signature(settings.webhook_secret, timestamp, body)
    if not hmac.compare_digest(expected, received_sig):
        log.warning("webhook rejected: bad signature")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")

    if abs(time.time() - timestamp) > settings.webhook_tolerance_seconds:
        log.warning("webhook rejected: timestamp outside tolerance")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Timestamp outside tolerance window")

    try:
        return PaymentEvent.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid payload")


# ---------- Business logic ----------
def _apply_event(db: Session, event: PaymentEvent) -> tuple[Order | None, str]:
    """Returns (order, outcome). Caller commits."""
    # Lock the order row so two different events for the same order are applied one at a time.
    order = db.scalar(
        select(Order)
        .where(Order.payment_ref == event.data.payment_ref)         #so by locking that parrticular order row based on ref ,no other with same ref can come
        .with_for_update()                                          #so we are enabling no 2 req for booking same order
        .execution_options(populate_existing=True)      
    )
    if order is None:
        return None, "ignored_unknown_order"

    if event.type == "payment.succeeded":
        if order.status == OrderStatus.paid:
            return order, "ignored_already_paid"
        if order.status == OrderStatus.cancelled:
            # Customer cancelled, but the payment still went through: return the money.
            create_refund(db, order, event.data.amount_paise)
            order.status = OrderStatus.refunded
            return order, "refunded_late_payment"
        if order.status != OrderStatus.pending_payment:
            # e.g. the order was already failed and its stock released: needs a manual refund.
            log.error("payment succeeded for %s order %s: manual refund needed", order.status, order.id)
            return order, "ignored_order_not_pending"
        if event.data.amount_paise != order.total_paise:
            log.error("amount mismatch on order %s: paid %s, expected %s",
                    order.id, event.data.amount_paise, order.total_paise)
            return order, "ignored_amount_mismatch"
        order.status = OrderStatus.paid
        return order, "order_paid"

    if event.type == "payment.failed":
        if order.status != OrderStatus.pending_payment:
            return order, "ignored_order_not_pending"  # e.g. a late 'failed' after 'succeeded'
        order.status = OrderStatus.failed
        # Give the reserved stock back. Lock in id order (same as checkout) to avoid deadlocks.
        release_stock(db, order)
        return order, "order_failed"

    return order, "ignored_unknown_type"


# ---------- Endpoint ----------
@router.post("/payment")
def payment_webhook(event: PaymentEvent = Depends(verified_event), db: Session = Depends(get_db)):
    try:
        # Claim the event id. A concurrent duplicate blocks here until we commit, then fails below.
        record = WebhookEvent(event_id=event.id, event_type=event.type, outcome="processing")
        db.add(record)
        db.flush()

        order, outcome = _apply_event(db, event)
        record.order_id = order.id if order else None
        record.outcome = outcome
        db.commit()  # dedupe row + order update + stock restore all land together
        return {"status": "ok", "outcome": outcome}

    except IntegrityError:
        db.rollback()
        if db.scalar(select(WebhookEvent.id).where(WebhookEvent.event_id == event.id)):
            return {"status": "ok", "outcome": "duplicate"}  # 2xx so the provider stops retrying
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Processing error")  # provider retries
    except Exception:
        db.rollback()  # nothing was recorded, so the provider's retry will be processed normally
        raise
