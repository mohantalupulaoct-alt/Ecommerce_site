from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import audit, refund_order, run_chat
from app.cache import hit_rate_limit
from app.config import settings
from app.database import get_db
from app.models import Order, OrderStatus, Role, SupportTicket, User
from app.schemas import ChatIn, ChatOut, TicketOut, TicketResolve
from app.security import get_current_user, require_roles

router = APIRouter(prefix="/support", tags=["support"])

staff_only = require_roles(Role.support)  # admin always passes too


@router.post("/chat", response_model=ChatOut)
def chat(body: ChatIn, user: User = Depends(get_current_user)):
    # Rate limit first, so spam never reaches the (paid) LLM.
    retry_after = hit_rate_limit(f"rl:chat:{user.id}", settings.chat_rate_limit, settings.chat_rate_window_seconds)
    if retry_after:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many messages. Please wait {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )
    return run_chat(user.id, body.message)


# ---------- Human-in-the-loop queue ----------
@router.get("/tickets", response_model=list[TicketOut], dependencies=[Depends(staff_only)])
def list_tickets(status_filter: str = "open", limit: int = 50, db: Session = Depends(get_db)):
    stmt = (
        select(SupportTicket).where(SupportTicket.status == status_filter)
        .order_by(SupportTicket.id).limit(min(limit, 100))
    )
    return db.scalars(stmt).all()


@router.post("/tickets/{ticket_id}/resolve", response_model=TicketOut)
def resolve_ticket(
    ticket_id: int, body: TicketResolve, staff: User = Depends(staff_only), db: Session = Depends(get_db)
):
    ticket = db.scalar(
        select(SupportTicket).where(SupportTicket.id == ticket_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if ticket is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket not found")
    if ticket.status != "open":
        raise HTTPException(status.HTTP_409_CONFLICT, "Ticket already resolved")

    if body.approve_refund:
        order = db.scalar(
            select(Order).where(Order.id == ticket.order_id)
            .with_for_update().execution_options(populate_existing=True)
        ) if ticket.order_id else None
        if order is None or order.status != OrderStatus.paid:
            raise HTTPException(status.HTTP_409_CONFLICT, "Ticket has no paid order to refund")
        refund_order(db, order)

    ticket.status = "resolved"
    ticket.resolution = (("Refund approved. " if body.approve_refund else "Closed without refund. ") + body.note)[:600]
    ticket.resolved_by = staff.id
    ticket.resolved_at = datetime.now(timezone.utc)
    db.commit()
    audit(ticket.user_id, "ticket_resolved",
          {"ticket_id": ticket.id, "staff_id": staff.id, "refunded": body.approve_refund, "note": body.note[:300]})
    return ticket
