"""Cart API. `get_or_create_cart` and `build_cart_out` are reused by checkout in step 2."""
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Cart, CartItem, Product, User
from app.schemas import CartItemAdd, CartItemOut, CartItemUpdate, CartOut
from app.security import get_current_user

router = APIRouter(prefix="/cart", tags=["cart"])


# ---------- Helpers (reusable by other routers) ----------
def get_or_create_cart(db: Session, user_id: int) -> Cart:
    cart = db.scalar(select(Cart).where(Cart.user_id == user_id))
    if cart is None:
        cart = Cart(user_id=user_id)
        db.add(cart)
        db.flush()
    return cart


def build_cart_out(cart: Cart) -> CartOut:
    items = [
        CartItemOut(
            product_id=i.product_id,
            name=i.product.name,
            unit_price_paise=i.product.price_paise,
            quantity=i.quantity,
            line_total_paise=i.product.price_paise * i.quantity,
        )
        for i in cart.items
    ]
    return CartOut(items=items, total_paise=sum(i.line_total_paise for i in items))


def _active_product(db: Session, product_id: int) -> Product:
    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    return product


def _find_item(cart: Cart, product_id: int) -> CartItem | None:
    return next((i for i in cart.items if i.product_id == product_id), None)


def _ensure_stock(product: Product, quantity: int) -> None:
    # Soft check only. The real, race-proof stock check happens at checkout (step 2).
    if quantity > product.stock:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Only {product.stock} in stock")


def _save_and_return(db: Session, cart: Cart) -> CartOut:
    db.commit()
    db.refresh(cart)
    return build_cart_out(cart)


# ---------- Endpoints (all need a logged-in user; each user only sees their own cart) ----------
@router.get("", response_model=CartOut)
def view_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = get_or_create_cart(db, user.id)
    return _save_and_return(db, cart)


@router.post("/items", response_model=CartOut, status_code=status.HTTP_201_CREATED)
def add_item(body: CartItemAdd, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = get_or_create_cart(db, user.id)
    product = _active_product(db, body.product_id)
    item = _find_item(cart, body.product_id)

    new_quantity = body.quantity + (item.quantity if item else 0)
    _ensure_stock(product, new_quantity)

    if item:
        item.quantity = new_quantity
    else:
        cart.items.append(CartItem(product_id=body.product_id, quantity=new_quantity))
    return _save_and_return(db, cart)


@router.patch("/items/{product_id}", response_model=CartOut)
def set_quantity(
    product_id: int,
    body: CartItemUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cart = get_or_create_cart(db, user.id)
    item = _find_item(cart, product_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not in cart")
    _ensure_stock(item.product, body.quantity)
    item.quantity = body.quantity
    return _save_and_return(db, cart)


@router.delete("/items/{product_id}", response_model=CartOut)
def remove_item(product_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = get_or_create_cart(db, user.id)
    item = _find_item(cart, product_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not in cart")
    cart.items.remove(item)  # delete-orphan cascade deletes the row
    return _save_and_return(db, cart)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def clear_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = get_or_create_cart(db, user.id)
    cart.items.clear()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
