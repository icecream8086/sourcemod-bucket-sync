"""GUI-free backend: order + payment services with two linked FSMs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from gui_recon import (
    action,
    capability,
    component,
    crud,
    entity,
    fsm,
    link,
    transition,
)


@entity("Order", table="orders", description="Customer order aggregate")
@dataclass
class Order:
    order_id: str
    status: str = "created"
    total_cents: int = 0


@crud(entity="Order", op="C")
def create_order(payload: dict[str, Any]) -> Order:
    return Order(order_id=str(payload["order_id"]))


@crud(entity="Order", op="R")
def read_order(order_id: str) -> Order:
    return Order(order_id=order_id)


@crud(entity="Order", op="U")
def update_order(order: Order, **changes: Any) -> Order:
    return Order(
        order_id=order.order_id,
        status=changes.get("status", order.status),
        total_cents=changes.get("total_cents", order.total_cents),
    )


@crud(entity="Order", op="D")
def delete_order(order_id: str) -> None:
    return None


@component("orders", kind="service", title="Order service")
class OrderService:
    """Plain service object: no widgets, no Qt, no GUI vocabulary."""

    @action("orders.create", component="orders", entity="Order", op="C")
    def create(self, payload: dict[str, Any]) -> Order:
        return create_order(payload)

    @action("orders.pay", component="orders", entity="Order", op="U")
    def pay(self, order_id: str) -> Order:
        return read_order(order_id)

    @action("orders.ship", component="orders", entity="Order", op="U")
    def ship(self, order_id: str) -> Order:
        return read_order(order_id)


@fsm(
    "order",
    initial="created",
    states=["created", "paid", "shipped", "delivered", "canceled"],
    terminal=["delivered", "canceled"],
    description="Order lifecycle",
)
class OrderFsm:
    @transition("pay", src="created", dst="paid", action="orders.pay")
    def pay(self) -> None:
        ...

    @transition("ship", src="paid", dst="shipped", action="orders.ship")
    def ship(self) -> None:
        ...

    @transition("deliver", src="shipped", dst="delivered")
    def deliver(self) -> None:
        ...

    @transition("cancel", src="created", dst="canceled")
    def cancel(self) -> None:
        ...


@fsm(
    "payment",
    initial="pending",
    states=["pending", "authorized", "captured", "refunded", "failed"],
    terminal=["refunded", "failed"],
    description="Payment authorization lifecycle",
)
class PaymentFsm:
    @transition("authorize", src="pending", dst="authorized")
    def authorize(self) -> None:
        ...

    @transition("capture", src="authorized", dst="captured")
    def capture(self) -> None:
        ...

    @transition("refund", src="captured", dst="refunded")
    def refund(self) -> None:
        ...

    @transition("decline", src="pending", dst="failed")
    def decline(self) -> None:
        ...


@link(
    src="payment.capture",
    dst="order.ship",
    description="A captured payment lets the order be shipped",
)
def captured_payment_allows_shipping() -> None:
    ...


@capability(
    "order-crud",
    provides=["Order:C", "Order:R", "Order:U", "Order:D"],
    description="Service module owns the full order CRUD surface",
)
def order_crud_capability() -> None:
    ...
