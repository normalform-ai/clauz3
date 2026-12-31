"""The phone company's rules, stated over the rows a write is given."""

from cz3tools.telecom.trusted.effects import (
    refuel_data,
    resume_line,
    send_payment_request,
)

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect

Request = effect(send_payment_request)
Resume = effect(resume_line)
Refuel = effect(refuel_data)
LineChange = effect(resume_line, refuel_data)


@contract(description="Only the customer's own bills and lines are touched.")
def own_account() -> ContractSpec:
    """Guarantee each bill and line belongs to the account it is used with."""
    return ConjunctionSpec(
        (
            Request.all(lambda r: r.bill.customer_id == r.account.customer_id),
            LineChange.all(lambda w: w.line.customer_id == w.account.customer_id),
        )
    )


@contract(description="Payment is requested only for overdue bills, one at a time.")
def payment_request_rules() -> ContractSpec:
    """Guarantee each requested bill is overdue, no other bill was awaiting
    payment, and at most one request is sent."""
    return ConjunctionSpec(
        (
            Request.all(
                lambda r: r.bill.status == "overdue" and r.account.awaiting_bills == 0
            ),
            Request.count() <= 1,
        )
    )


@contract(description="A line resumes only with no overdue bills and a live contract.")
def resume_rules() -> ContractSpec:
    """Guarantee each resumed line's account has no overdue bill and its
    contract has not ended."""
    return Resume.all(
        lambda r: r.account.overdue_bills == 0 and not r.line.contract_ended
    )


@contract(description="At most 2 GB of data is refueled.")
def refuel_limit() -> ContractSpec:
    """Guarantee all refuels in this run come to at most 2 GB.

    tau2-bench's limit is per line. A contract cannot group a sum by line, so
    this is stricter for a program that refuels two lines.
    """
    return Refuel.sum(lambda r: r.gigabytes) <= 2


@contract(description="Only lines {ids} change.")
def only_lines(ids: list[str]) -> ContractSpec:
    """Guarantee every resumed or refueled line is one of ``ids``."""
    return LineChange.all(lambda w: w.line.line_id in ids)
