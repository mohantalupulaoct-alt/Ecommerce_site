"""All database models live here. Add Order, OrderItem, IdempotencyKey,
WebhookEvent, SupportTicket, etc. in the later steps."""
import enum
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Role(str, enum.Enum):
    customer = "customer"
    support = "support"  # human reviewer for refunds / escalations (used in step 4)
    admin = "admin"


class OrderStatus(str, enum.Enum):
    pending_payment = "pending_payment"  # stock reserved, waiting for the payment webhook (step 3)
    paid = "paid"
    failed = "failed"
    cancelled = "cancelled"  # customer cancelled before paying
    refunded = "refunded"    # money was taken, then returned


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.customer)
    is_active: Mapped[bool] = mapped_column(default=True)

    cart: Mapped["Cart"] = relationship(back_populates="user", uselist=False)


class Product(TimestampMixin, Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    price_paise: Mapped[int]  # money as integer paise, never float
    stock: Mapped[int] = mapped_column(default=0)
    is_active: Mapped[bool] = mapped_column(default=True)


class Cart(TimestampMixin, Base):
    __tablename__ = "carts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)

    user: Mapped[User] = relationship(back_populates="cart")
    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", lazy="selectin"
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (UniqueConstraint("cart_id", "product_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int]

    cart: Mapped[Cart] = relationship(back_populates="items")
    product: Mapped[Product] = relationship(lazy="joined")


# ---------- Checkout ----------
class Order(TimestampMixin, Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[OrderStatus] = mapped_column(Enum(OrderStatus), default=OrderStatus.pending_payment)
    total_paise: Mapped[int]
    payment_ref: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # webhook looks orders up by this

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )


class OrderItem(Base):
    """Snapshot of what was bought, so later price/name changes never alter old orders."""

    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    name: Mapped[str] = mapped_column(String(200))
    unit_price_paise: Mapped[int]
    quantity: Mapped[int]

    order: Mapped[Order] = relationship(back_populates="items")


class IdempotencyKey(TimestampMixin, Base):
    """One row per (user, Idempotency-Key). Written in the SAME transaction as the order,
    so a row exists only if the order exists. It stores the exact response to replay."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("user_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    key: Mapped[str] = mapped_column(String(64))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    response_status: Mapped[int | None]
    response_body: Mapped[dict | None] = mapped_column(JSON)


# ---------- Payment webhook ----------
class WebhookEvent(TimestampMixin, Base):
    """Dedupe table. The provider's event id is UNIQUE, and the row is written in the SAME
    transaction as the order update, so an event is either fully processed or not at all."""

    __tablename__ = "webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(50))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    outcome: Mapped[str] = mapped_column(String(50))  # e.g. order_paid, order_failed, ignored_*


class Refund(TimestampMixin, Base):
    """UNIQUE order_id => an order can be refunded at most once, even if cancel is clicked twice."""

    __tablename__ = "refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), unique=True)
    amount_paise: Mapped[int]
    status: Mapped[str] = mapped_column(String(20), default="processed")
    provider_refund_id: Mapped[str] = mapped_column(String(64))


# ---------- AI support ----------
class SupportTicket(TimestampMixin, Base):
    """The human-in-the-loop queue. The agent (or a crash handler) opens a ticket; a support
    user resolves it."""

    __tablename__ = "support_tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    source: Mapped[str] = mapped_column(String(30))  # agent_requested | refund_policy | tool_error | agent_error
    reason: Mapped[str] = mapped_column(String(600))  # contains customer text: untrusted, show as plain text
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | resolved
    resolution: Mapped[str | None] = mapped_column(String(600))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentAuditLog(TimestampMixin, Base):
    """Append-only record of everything the agent saw and did. Never updated or deleted by the app."""

    __tablename__ = "agent_audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    event: Mapped[str] = mapped_column(String(30), index=True)
    # user_message | tool_call | refund_approved | escalated | agent_error | reply | ticket_resolved
    detail: Mapped[dict] = mapped_column(JSON)
