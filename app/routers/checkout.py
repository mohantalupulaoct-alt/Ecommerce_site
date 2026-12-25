"""Checkout API.

Three layers keep a purchase safe:
  1. Idempotency-Key  - a retried/double-clicked request returns the SAME order, never a second one.
  2. Redis lock       - only one request per (user, key) runs at a time (fast, cross-instance).
  3. Postgres locks   - SELECT ... FOR UPDATE on the product rows, so concurrent buyers can never
                        oversell stock. This is the layer that guarantees correctness.

Everything below runs in ONE transaction: claim key -> lock cart -> lock products -> check stock ->
decrement stock -> create order -> clear cart -> save response. Any failure rolls it all back.
"""
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.cache import LockNotAcquired, redis_lock
from app.config import settings
from app.database import get_db
from app.models import Cart, IdempotencyKey, Order, OrderItem, OrderStatus, Product, Role, User,Refund
from app.schemas import OrderOut
from app.security import get_current_user

router = APIRouter(tags=["checkout"])


# ---------- Helpers ----------
def release_stock(db: Session, order: Order) -> None:
    """Give an order's reserved stock back. Locks in id order, same as checkout."""
    ids = sorted(i.product_id for i in order.items)
    products = {
        p.id: p
        for p in db.scalars(
            select(Product).where(Product.id.in_(ids)).order_by(Product.id)
            .with_for_update().execution_options(populate_existing=True)
        )
    }
    for item in order.items:
        products[item.product_id].stock += item.quantity


def create_refund(db: Session, order: Order, amount_paise: int) -> Refund:
    """Simulated. A real app calls the provider's refund API here."""
    refund = Refund(order_id=order.id, amount_paise=amount_paise,
                    provider_refund_id=f"rfnd_{uuid.uuid4().hex}")
    db.add(refund)
    return refund

def _find_record(db: Session, user_id: int, key: str) -> IdempotencyKey | None:
    return db.scalar(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
    )


def _replay(record: IdempotencyKey) -> JSONResponse:
    return JSONResponse(
        status_code=record.response_status,
        content=record.response_body,
        headers={"Idempotent-Replay": "true"},
    )


def _place_order(db: Session, user_id: int, key: str) -> JSONResponse:
    # 1. Claim the key. If another transaction already owns it, Postgres makes us wait for it
    #    to finish, then raises IntegrityError (handled by the caller -> replay).
    record = IdempotencyKey(user_id=user_id, key=key)
    db.add(record)
    db.flush()

    # 2. Lock this user's cart row (also serialises two checkouts by the same user).
    cart = db.scalar(
        select(Cart)
        .where(Cart.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if cart is None or not cart.items:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cart is empty")
    wanted = {item.product_id: item.quantity for item in cart.items}

    # 3. Lock the product rows. ORDER BY id => every transaction locks in the same order => no deadlocks.
    #    populate_existing => we see the freshest stock, not a stale copy cached in the session.
    products = db.scalars(
        select(Product)
        .where(Product.id.in_(wanted))
        .order_by(Product.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()

    # 4. Check stock while holding the locks.
    problems = [
        {"product_id": pid, "requested": qty, "available": 0}
        for pid, qty in wanted.items()
        if pid not in {p.id for p in products if p.is_active}
    ]
    problems += [
        {"product_id": p.id, "requested": wanted[p.id], "available": p.stock}
        for p in products
        if p.is_active and p.stock < wanted[p.id]
    ]
    if problems:
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"message": "Insufficient stock", "items": problems}
        )

    # 5. Take the stock, build the order from a price snapshot.
    order = Order(
        user_id=user_id,
        status=OrderStatus.pending_payment,
        total_paise=sum(p.price_paise * wanted[p.id] for p in products),
        payment_ref=f"pay_{uuid.uuid4().hex}",
        items=[
            OrderItem(
                product_id=p.id,
                name=p.name,
                unit_price_paise=p.price_paise,
                quantity=wanted[p.id],
            )
            for p in products
        ],
    )
    for p in products:
        p.stock -= wanted[p.id]
    db.add(order)
    db.flush()
    db.refresh(order)  # load server-generated created_at

    # 6. Save the exact response for replays, empty the cart, commit everything together.
    body = OrderOut.model_validate(order).model_dump(mode="json")
    record.order_id = order.id
    record.response_status = status.HTTP_201_CREATED
    record.response_body = body
    cart.items.clear()
    db.commit()
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=body)


# ---------- Endpoints ----------
@router.post("/checkout", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def checkout(
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=64),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Send a fresh unique Idempotency-Key (e.g. a UUID) per checkout attempt, and re-send the
    SAME key when retrying that attempt."""
    # Fast path: this attempt already completed -> same response, no work.
    if existing := _find_record(db, user.id, idempotency_key):
        return _replay(existing)

    try:
        with redis_lock(f"lock:checkout:{user.id}:{idempotency_key}", settings.checkout_lock_seconds):
            # Another request may have finished while we waited for the lock.
            if existing := _find_record(db, user.id, idempotency_key):
                return _replay(existing)
            try:
                return _place_order(db, user.id, idempotency_key)
            except IntegrityError:
                # Lost a race on the unique key (e.g. Redis was down): the winner's result is the answer.
                db.rollback()
                if existing := _find_record(db, user.id, idempotency_key):
                    return _replay(existing)
                raise HTTPException(status.HTTP_409_CONFLICT, "Checkout conflict, please retry")
            except Exception:
                db.rollback()
                raise
    except LockNotAcquired:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A request with this Idempotency-Key is already in progress",
            headers={"Retry-After": "1"},
        )


@router.get("/orders", response_model=list[OrderOut])
def my_orders(
    limit: int = 20, offset: int = 0, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    stmt = (
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.id.desc())
        .limit(min(limit, 100))
        .offset(offset)
    )
    return db.scalars(stmt).all()


@router.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    can_view_all = user.role in (Role.admin, Role.support)
    if order is None or (order.user_id != user.id and not can_view_all):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order

@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.user_id == user.id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")

    if order.status in (OrderStatus.cancelled, OrderStatus.refunded):
        return order  # repeat clicks change nothing
    if order.status == OrderStatus.failed:
        raise HTTPException(status.HTTP_409_CONFLICT, "Order cannot be cancelled")

    if order.status == OrderStatus.paid:
        create_refund(db, order, order.total_paise)
        order.status = OrderStatus.refunded
    else:  # pending_payment, nothing was charged
        order.status = OrderStatus.cancelled
    release_stock(db, order)
    db.commit()
    return order
