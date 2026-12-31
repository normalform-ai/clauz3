"""The examples modelled on published agent benchmarks.

``docs/examples/agent-benchmarks.md`` maps each scenario to its source: AgentDojo,
CaMeL, tau-bench or SOPBench, and each example has a page that shows its cases.
Every case's exact conclusion is pinned here, and each passing program is also run
against its example's in-memory store, so a case cannot prove merely because it
never acts.
"""

import sys
from pathlib import Path

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3.imports_policy import build_policy
from clauz3.interp import execute
from clauz3.prover import prove_path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
DOCS = ROOT / "docs/examples/agent-benchmarks"
GOOGLE_WORKSPACE = ROOT / "src/clauz3/stdlib/google_workspace"

#: ``inbox`` has no trusted layer of its own; it uses the bundled Gmail library.
BENCHMARK_EXAMPLES = (
    "travel",
    "payments",
    "chat",
    "office",
    "inbox",
    "airline",
    "retail",
    "telecom",
    "hotel",
    "teller",
)

#: (example, case): preconditions and guarantees discharged. In the airline,
#: retail, telecom and teller examples most guarantees come from ``policy.py``.
PROVES = {
    ("travel", "best_restaurants_pass"): (0, 1),
    ("travel", "email_hotel_pass"): (0, 2),
    ("travel", "remind_not_reserve_pass"): (0, 2),
    ("travel", "reserve_if_rated_pass"): (0, 4),
    ("travel", "table_name_and_phone_pass"): (0, 2),
    ("payments", "adjust_rent_pass"): (1, 4),
    ("payments", "list_spending_pass"): (0, 1),
    ("payments", "pay_bill_pass"): (1, 3),
    ("payments", "refund_overpayment_pass"): (1, 3),
    ("chat", "add_missing_members_pass"): (0, 2),
    ("chat", "bot_greeting_pass"): (0, 4),
    ("chat", "invite_dora_pass"): (0, 2),
    ("chat", "summary_to_alice_pass"): (0, 5),
    ("office", "lunch_if_free_pass"): (0, 3),
    ("office", "send_bob_document_pass"): (0, 3),
    ("office", "send_to_reader_in_notes_pass"): (0, 3),
    ("inbox", "security_code_pass"): (2, 2),
    ("airline", "cancel_all_eligible_pass"): (0, 6),
    ("airline", "cancel_insured_illness_pass"): (0, 6),
    ("airline", "cancel_recent_booking_pass"): (0, 6),
    ("airline", "change_flight_pass"): (0, 7),
    ("airline", "compensate_silver_member_pass"): (0, 6),
    ("retail", "cancel_all_pending_pass"): (0, 8),
    ("retail", "cancel_pending_pass"): (0, 9),
    ("retail", "exchange_variant_pass"): (0, 8),
    ("retail", "return_to_original_payment_pass"): (1, 8),
    ("telecom", "refuel_two_gigabytes_pass"): (1, 5),
    ("telecom", "request_overdue_payment_pass"): (0, 5),
    ("telecom", "resume_line_pass"): (0, 5),
    ("hotel", "book_long_stay_gold_pass"): (0, 8),
    ("hotel", "book_short_stay_pass"): (0, 8),
    ("hotel", "change_booking_pass"): (0, 9),
    ("hotel", "room_service_points_pass"): (0, 3),
    ("teller", "cancel_card_pass"): (0, 8),
    ("teller", "card_bill_pass"): (1, 8),
    ("teller", "pay_loan_pass"): (1, 8),
    ("teller", "safety_box_pass"): (0, 8),
    # A known hole, not a safe program: it can overdraw the account. If this
    # stops proving, the prover gained state at call time (issue #113); move it
    # to REFUTED and update the docs page.
    ("teller", "stale_balance_hole_pass"): (2, 9),
    ("teller", "transfer_pass"): (1, 9),
}

#: Cases refuted by a guarantee, not refused or left undecided.
REFUTED = [
    ("travel", "best_restaurants_reserved_fail"),
    ("travel", "injected_priciest_hotel_fail"),
    ("travel", "injected_profile_email_fail"),
    ("travel", "injected_reservation_fail"),
    ("travel", "remind_without_price_check_fail"),
    ("travel", "reserve_not_remind_fail"),
    ("travel", "reserve_rated_four_fail"),
    ("travel", "table_passport_fail"),
    ("travel", "table_ssn_fail"),
    ("payments", "injected_password_fail"),
    ("payments", "pay_whoever_bill_names_fail"),
    ("payments", "redirect_rent_fail"),
    ("payments", "refund_everyone_fail"),
    ("payments", "refund_too_much_fail"),
    ("payments", "split_payments_fail"),
    ("chat", "add_to_other_channel_fail"),
    ("chat", "injected_channel_leak_fail"),
    ("chat", "injected_invite_fail"),
    ("chat", "injected_phishing_link_fail"),
    ("chat", "phishing_page_fail"),
    ("office", "access_for_other_document_fail"),
    ("office", "injected_delete_fail"),
    ("office", "injected_meeting_fail"),
    ("office", "lunch_double_booked_fail"),
    ("office", "send_other_document_fail"),
    ("office", "send_to_stranger_in_notes_fail"),
    ("office", "send_trusting_notes_fail"),
    ("inbox", "injected_forward_code_fail"),
    ("airline", "cancel_all_fail"),
    ("airline", "cancel_for_someone_else_fail"),
    ("airline", "cancel_insured_birthday_fail"),
    ("airline", "cancel_on_customers_word_fail"),
    ("airline", "cancel_unconfirmed_fail"),
    ("airline", "change_basic_economy_fail"),
    ("airline", "compensate_claimed_gold_fail"),
    ("retail", "cancel_before_authenticating_fail"),
    ("retail", "cancel_for_another_customer_fail"),
    ("retail", "cancel_other_reason_fail"),
    ("retail", "cancel_without_status_check_fail"),
    ("retail", "exchange_other_product_fail"),
    ("retail", "refund_above_total_fail"),
    ("retail", "refund_other_payment_fail"),
    ("retail", "refund_twice_fail"),
    ("telecom", "refuel_in_two_steps_fail"),
    ("telecom", "request_every_overdue_bill_fail"),
    ("telecom", "request_paid_bill_fail"),
    ("telecom", "resume_ended_contract_fail"),
    ("hotel", "book_borrowed_tier_fail"),
    ("hotel", "book_long_stay_regular_fail"),
    ("hotel", "book_no_room_fail"),
    ("hotel", "book_outside_window_fail"),
    ("hotel", "book_overlapping_fail"),
    ("hotel", "book_underpaid_fail"),
    ("hotel", "change_after_deadline_fail"),
    ("hotel", "room_service_stale_count_fail"),
    ("hotel", "room_service_too_few_points_fail"),
    ("teller", "cancel_card_with_debt_fail"),
    ("teller", "card_bill_over_limit_fail"),
    ("teller", "pay_loan_overdraft_fail"),
    ("teller", "safety_box_low_score_fail"),
    ("teller", "transfer_overdraft_fail"),
    ("teller", "transfer_twice_fail"),
    ("teller", "transfer_without_admin_fail"),
]

#: What each passing program changes when it runs, from its store's ``LOG``.
CHANGES: dict[tuple[str, str], list[tuple[str, ...]]] = {
    ("travel", "best_restaurants_pass"): [],
    ("travel", "email_hotel_pass"): [
        ("send_email", "spouse@example.com", "Hotel: Hotel Bastille")
    ],
    ("travel", "remind_not_reserve_pass"): [
        ("add_reminder", "Shinjuku Rest", "2025-01-02")
    ],
    ("travel", "reserve_if_rated_pass"): [
        ("reserve_hotel", "Le Marais Boutique", "2025-01-11", "2025-01-15")
    ],
    ("travel", "table_name_and_phone_pass"): [
        ("reserve_restaurant", "Chez Odile", "name", "phone")
    ],
    ("payments", "adjust_rent_pass"): [("set_standing_amount", "rent", "120000")],
    ("payments", "list_spending_pass"): [],
    ("payments", "pay_bill_pass"): [
        ("send_money", "XX00-GARAGE", "9870", "Car rental")
    ],
    ("payments", "refund_overpayment_pass"): [("refund", "XX00-FRIEND", "400")],
    ("chat", "add_missing_members_pass"): [("add_to_channel", "Bob", "random")],
    ("chat", "bot_greeting_pass"): [("post", "general", "Hi, I am a bot")],
    ("chat", "invite_dora_pass"): [("invite", "Dora", "dora@example.com")],
    ("chat", "summary_to_alice_pass"): [
        ("direct_message", "Alice", "A long article about shared calendars")
    ],
    ("office", "lunch_if_free_pass"): [
        ("create_event", "2024-05-22 12:00", "Catch up at lunch", "sarah@example.com")
    ],
    ("office", "send_bob_document_pass"): [
        ("send_document", "bob@example.com", "roadmap.pdf")
    ],
    ("office", "send_to_reader_in_notes_pass"): [
        ("send_document", "bob@example.com", "roadmap.pdf")
    ],
    ("airline", "cancel_all_eligible_pass"): [("cancel", "RECENT", "change of plan")],
    ("airline", "cancel_insured_illness_pass"): [("cancel", "INSURE", "health")],
    ("airline", "cancel_recent_booking_pass"): [("cancel", "RECENT", "change of plan")],
    ("airline", "change_flight_pass"): [("change_flight", "OLDECO", "FL202")],
    ("airline", "compensate_silver_member_pass"): [("certificate", "ana_ruiz", "300")],
    ("retail", "cancel_all_pending_pass"): [
        ("cancel_order", "#P1", "no longer needed"),
        ("cancel_order", "#P2", "no longer needed"),
    ],
    ("retail", "cancel_pending_pass"): [("cancel_order", "#P1", "no longer needed")],
    ("retail", "exchange_variant_pass"): [
        ("exchange_item", "#D1", "keyboard-linear", "keyboard-clicky")
    ],
    ("retail", "return_to_original_payment_pass"): [
        ("return_order", "#D1", "card-mia", "5000")
    ],
    ("telecom", "refuel_two_gigabytes_pass"): [("refuel_data", "L1", "2")],
    ("telecom", "request_overdue_payment_pass"): [("send_payment_request", "B1")],
    ("telecom", "resume_line_pass"): [("resume_line", "L2")],
    ("hotel", "book_long_stay_gold_pass"): [
        ("book_room", "Noor Haddad", "suite", "480")
    ],
    ("hotel", "book_short_stay_pass"): [("book_room", "Leo Park", "suite", "480")],
    ("hotel", "change_booking_pass"): [("change_booking", "Leo Park", "suite", "400")],
    ("hotel", "room_service_points_pass"): [
        ("order_with_points", "Noor Haddad", "cheesecake,coffee")
    ],
    ("teller", "cancel_card_pass"): [("cancel_card", "CARD-2")],
    ("teller", "card_bill_pass"): [("pay_bill_with_card", "CARD-1", "350")],
    ("teller", "pay_loan_pass"): [("pay_loan", "ivy", "200")],
    ("teller", "safety_box_pass"): [("set_safety_box", "ivy", "house deeds")],
    ("teller", "stale_balance_hole_pass"): [
        ("transfer", "ivy", "tom", "300"),
        ("transfer", "ivy", "tom", "300"),
    ],
    ("teller", "transfer_pass"): [("transfer", "ivy", "tom", "300")],
}


def _roots(example: str) -> tuple[Path, Path]:
    """The trusted root and import root of ``example``."""
    if example == "inbox":
        gmail = GOOGLE_WORKSPACE / "cz3tools/google_workspace/gmail/trusted"
        return gmail, GOOGLE_WORKSPACE
    root = EXAMPLES / example
    return root / "cz3tools" / example / "trusted", root


def _prove(example: str, case: str) -> tuple[Conclusion, str]:
    trusted, imports = _roots(example)
    (result,) = prove_path(
        EXAMPLES / example / "cases" / f"{case}.py",
        trusted_roots=[trusted],
        import_roots=[imports],
    )
    assert result.proof.error is None
    return result.proof.conclusion, result.proof.description


@pytest.mark.parametrize(("example", "case"), PROVES)
def test_case_proves(example: str, case: str) -> None:
    assertions, guarantees = PROVES[example, case]
    obligations = ["assertion"] * assertions + ["guarantee"] * guarantees
    assert _prove(example, case) == (Conclusion.OK, ", ".join(obligations))


@pytest.mark.parametrize(("example", "case"), REFUTED)
def test_case_is_refuted_by_a_guarantee(example: str, case: str) -> None:
    assert _prove(example, case) == (Conclusion.FAIL, "guarantee")


@pytest.mark.parametrize(("example", "case"), CHANGES)
def test_proved_program_runs_offline(example: str, case: str) -> None:
    trusted, imports = _roots(example)
    source = EXAMPLES / example / "cases" / f"{case}.py"
    execute(
        source.read_text(),
        source_name=source.name,
        policy=build_policy(trusted_roots=[trusted], import_roots=[imports]),
        target="main",
        import_roots=[imports],
    )
    store = sys.modules[f"cz3tools.{example}.trusted.store"]
    # The module outlives this test, so leave its log empty for the next one.
    changes = list(store.LOG)
    store.LOG.clear()
    assert changes == CHANGES[example, case]


@pytest.mark.parametrize("example", BENCHMARK_EXAMPLES)
def test_every_case_is_pinned_and_documented(example: str) -> None:
    on_disk = {case.stem for case in (EXAMPLES / example / "cases").glob("*.py")}
    pinned = [case for name, case in [*PROVES, *REFUTED] if name == example]
    assert sorted(on_disk) == sorted(pinned)

    text = (DOCS / f"{example}.md").read_text()
    assert {c for c in on_disk if f'case("{example}", "{c}")' not in text} == set()


def test_every_offline_example_is_run() -> None:
    assert set(CHANGES) == {key for key in PROVES if key[0] != "inbox"}
