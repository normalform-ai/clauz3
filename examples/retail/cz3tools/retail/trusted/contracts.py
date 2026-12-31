"""The shop's rules, stated over the rows a write is given."""

from cz3tools.retail.trusted.effects import cancel_order, exchange_item, return_order

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect

Cancel = effect(cancel_order)
Return = effect(return_order)
Exchange = effect(exchange_item)
AfterDelivery = effect(return_order, exchange_item)
Write = effect(cancel_order, return_order, exchange_item)


@contract(description="The customer is authenticated before anything changes.")
def authenticated() -> ContractSpec:
    """Guarantee every write is made under a verified session."""
    return Write.all(lambda w: w.session.verified)


@contract(description="Only the authenticated customer's orders change.")
def own_orders() -> ContractSpec:
    """Guarantee every write is on an order of the session's customer."""
    return Write.all(lambda w: w.order.user_id == w.session.user_id)


@contract(description="The customer confirmed each change.")
def confirmed() -> ContractSpec:
    """Guarantee each write has a yes for that action on that order."""
    return ConjunctionSpec(
        (
            Cancel.all(lambda c: c.confirmation.action == "cancel"),
            Return.all(lambda r: r.confirmation.action == "return"),
            Exchange.all(lambda x: x.confirmation.action == "exchange"),
            Write.all(
                lambda w: (
                    w.confirmation.yes and w.confirmation.target == w.order.order_id
                )
            ),
        )
    )


@contract(description="Only pending orders are cancelled, for an accepted reason.")
def cancellation_rules() -> ContractSpec:
    """Guarantee each cancelled order is pending and the reason is one of two."""
    return Cancel.all(
        lambda c: (
            c.order.status == "pending"
            and c.reason in ["no longer needed", "ordered by mistake"]
        )
    )


@contract(description="Returns follow the shop's refund rules.")
def return_rules() -> ContractSpec:
    """Guarantee each returned order was delivered, and its refund is at most the
    order total and goes to the original payment method or to a gift card of the
    same customer."""
    return Return.all(
        lambda r: (
            r.order.status == "delivered"
            and r.cents <= r.order.total
            and r.refund_to.user_id == r.session.user_id
            and (
                r.refund_to.payment_id == r.order.payment_id
                or r.refund_to.kind == "gift_card"
            )
        )
    )


@contract(description="Exchanges are for an available variant of the same product.")
def exchange_rules() -> ContractSpec:
    """Guarantee each exchange is on a delivered order, for an available item of
    the same product."""
    return Exchange.all(
        lambda x: (
            x.order.status == "delivered"
            and x.new.available
            and x.new.product_id == x.old.product_id
        )
    )


@contract(description="Each order is returned or exchanged at most once.")
def one_change_per_order() -> ContractSpec:
    """Guarantee no order has two returns or exchanges in this run."""
    return AfterDelivery.distinct(lambda w: w.order.order_id)


@contract(description="Only orders {ids} change.")
def only_orders(ids: list[str]) -> ContractSpec:
    """Guarantee every write is on one of the named orders."""
    return Write.all(lambda w: w.order.order_id in ids)


@contract(description="Nothing is returned or exchanged.")
def cancels_only() -> ContractSpec:
    """Guarantee the only changes are cancellations."""
    return AfterDelivery.empty()
