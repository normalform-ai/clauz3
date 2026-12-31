"""Pin exact conclusions and discharged obligations for the worked examples.

A failed guarantee must be a refutation, not a refusal or load failure. Directory
coverage keeps new cases from silently escaping this table. The shared autouse
fixture isolates each proof's trusted layer imports.
"""

from pathlib import Path

import pytest

from clauz3._vendor.deal_solver import Conclusion
from clauz3.prover import prove_path, prove_text

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"

#: Examples pinned by this module. Trusted roots follow the repo convention
#: ``examples/<example>/tools/<domain>/trusted`` and are globbed from it.
PINNED_EXAMPLES = (
    "cloud",
    "datagate",
    "dining",
    "gh-triage",
    "invoices",
    "email-from-db",
    "home-automation",
    "http",
    "lims",
    "meetings",
    "out-of-office",
    "tennis",
    "text",
    "trading",
)
# Bank, email, notes-service (which also needs stdlib:auth's root) and
# meeting-notes (which uses stdlib:google_workspace's Docs root) have
# dedicated proof tables. So do the examples modelled on published agent
# benchmarks, in tests/test_agent_benchmark_examples.py. Name them so adding
# a new example requires an explicit decision about exact conclusion coverage:
# ``just test`` no longer runs the example Justfiles, so these tables are where
# cases prove.
SEPARATELY_PINNED_EXAMPLES = {
    "bank",
    "email",
    "meeting-notes",
    "notes-service",
    "airline",
    "chat",
    "hotel",
    "inbox",
    "office",
    "payments",
    "retail",
    "telecom",
    "teller",
    "travel",
}

CASES = [
    # cloud: hard spend caps on deploys, plus a cap-restored-at-end fluent.
    (
        "cloud",
        "capped_deploy_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee, guarantee",
    ),
    ("cloud", "cap_too_high_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "cloud",
        "estimate_clamped_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee",
    ),
    ("cloud", "estimate_unclamped_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "cloud",
        "total_caps_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee, guarantee",
    ),
    ("cloud", "total_caps_fail.py", Conclusion.FAIL, "guarantee"),
    ("cloud", "remove_cap_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "cloud",
        "capped_at_end_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee",
    ),
    ("cloud", "capped_at_end_fail.py", Conclusion.FAIL, "guarantee"),
    ("cloud", "only_services_fail.py", Conclusion.FAIL, "guarantee"),
    # Cap bounds alone miss a later remove_spend_cap; the end-state guarantee
    # closes the gap.
    (
        "cloud",
        "cap_bounds_then_removed_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee, guarantee",
    ),
    ("cloud", "cap_bounds_then_removed_fail.py", Conclusion.FAIL, "guarantee"),
    # Refutes deploy's own precondition (positive cap), not a guarantee.
    ("cloud", "zero_cap_precondition_fail.py", Conclusion.FAIL, "assertion"),
    # gh-triage: the malware-defense demo (#88).
    ("gh-triage", "triage_trusted_pass.py", Conclusion.OK, "guarantee, guarantee"),
    ("gh-triage", "injected_link_fail.py", Conclusion.FAIL, "guarantee"),
    ("gh-triage", "untrusted_author_fail.py", Conclusion.FAIL, "guarantee"),
    ("gh-triage", "smuggled_download_fail.py", Conclusion.FAIL, "guarantee"),
    # email-from-db: column-binding and quantified contracts over query results.
    ("email-from-db", "newsletter_pass.py", Conclusion.OK, "guarantee, guarantee"),
    ("email-from-db", "count_pass.py", Conclusion.OK, "guarantee"),
    ("email-from-db", "no_emails_with_loop_pass.py", Conclusion.OK, "guarantee"),
    ("email-from-db", "all_trivial_loop_pass.py", Conclusion.OK, "guarantee"),
    ("email-from-db", "literal_address_fail.py", Conclusion.FAIL, "guarantee"),
    ("email-from-db", "wrong_column_fail.py", Conclusion.FAIL, "guarantee"),
    ("email-from-db", "mixed_source_fail.py", Conclusion.FAIL, "guarantee"),
    ("email-from-db", "count_too_tight_fail.py", Conclusion.FAIL, "guarantee"),
    ("email-from-db", "email_loop_fail.py", Conclusion.FAIL, "guarantee"),
    ("email-from-db", "unique_recipients_loop_fail.py", Conclusion.FAIL, "guarantee"),
    # http
    ("http", "host_pass.py", Conclusion.OK, "assertion, assertion, guarantee"),
    ("http", "host_fail.py", Conclusion.FAIL, "guarantee"),
    ("http", "no_posts_pass.py", Conclusion.OK, "assertion, assertion, guarantee"),
    ("http", "no_posts_fail.py", Conclusion.FAIL, "guarantee"),
    # text
    (
        "text",
        "length_at_most_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee",
    ),
    ("text", "length_at_most_fail.py", Conclusion.FAIL, "guarantee"),
    ("text", "length_at_least_pass.py", Conclusion.OK, "assertion, guarantee"),
    ("text", "length_at_least_fail.py", Conclusion.FAIL, "guarantee"),
    ("text", "length_between_pass.py", Conclusion.OK, "assertion, guarantee"),
    (
        "text",
        "length_between_branch_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee",
    ),
    ("text", "must_contain_pass.py", Conclusion.OK, "assertion, assertion, guarantee"),
    ("text", "must_contain_fail.py", Conclusion.FAIL, "guarantee"),
    ("text", "must_not_contain_pass.py", Conclusion.OK, "assertion, guarantee"),
    ("text", "must_not_contain_fail.py", Conclusion.FAIL, "guarantee"),
    ("text", "no_regex_metacharacters_pass.py", Conclusion.OK, "assertion, guarantee"),
    ("text", "no_regex_metacharacters_fail.py", Conclusion.FAIL, "guarantee"),
    ("text", "sends_at_most_pass.py", Conclusion.OK, "assertion, assertion, guarantee"),
    ("text", "sends_at_most_fail.py", Conclusion.FAIL, "guarantee"),
    # Refutes send_text's own precondition (non-empty text), not a guarantee:
    # the text analogue of bank's negative_amount_fail.py.
    ("text", "empty_text_precondition_fail.py", Conclusion.FAIL, "assertion"),
    ("text", "text_no_guarantees_pass.py", Conclusion.OK, "assertion, guarantee"),
    (
        "text",
        "only_edit_under_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, assertion, guarantee",
    ),
    ("text", "only_edit_under_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "text",
        "edit_length_at_most_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee, guarantee",
    ),
    ("text", "edit_length_at_most_fail.py", Conclusion.FAIL, "guarantee"),
    ("text", "no_edits_pass.py", Conclusion.OK, "assertion, guarantee"),
    ("text", "no_edits_fail.py", Conclusion.FAIL, "guarantee"),
    # home-automation
    (
        "home-automation",
        "away_mode_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, assertion, assertion, "
        "guarantee, guarantee, guarantee, guarantee, guarantee",
    ),
    ("home-automation", "grocery_budget_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "home-automation",
        "grocery_budget_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee",
    ),
    (
        "home-automation",
        "grocery_qty_precondition_fail.py",
        Conclusion.FAIL,
        "assertion",
    ),
    (
        "home-automation",
        "home_no_guarantees_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee",
    ),
    ("home-automation", "locked_at_end_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "home-automation",
        "locked_at_end_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee, guarantee",
    ),
    (
        "home-automation",
        "never_unlock_front_door_fail.py",
        Conclusion.FAIL,
        "guarantee",
    ),
    (
        "home-automation",
        "never_unlock_front_door_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee",
    ),
    ("home-automation", "only_unlock_doors_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "home-automation",
        "only_unlock_doors_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee",
    ),
    ("home-automation", "temp_range_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "home-automation",
        "temp_range_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee",
    ),
    # lims
    (
        "lims",
        "dbtl_campaign_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, assertion, assertion, assertion, "
        "assertion, assertion, assertion, guarantee, guarantee, guarantee, guarantee",
    ),
    (
        "lims",
        "lims_no_guarantees_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee",
    ),
    ("lims", "no_hazard_sequence_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "lims",
        "no_hazard_sequence_pass.py",
        Conclusion.OK,
        "assertion, guarantee, guarantee",
    ),
    ("lims", "only_instruments_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "lims",
        "only_instruments_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee",
    ),
    ("lims", "only_plate_fail.py", Conclusion.FAIL, "guarantee"),
    ("lims", "only_plate_pass.py", Conclusion.OK, "assertion, assertion, guarantee"),
    ("lims", "pipette_volume_precondition_fail.py", Conclusion.FAIL, "assertion"),
    ("lims", "reagent_budget_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "lims",
        "reagent_budget_pass.py",
        Conclusion.OK,
        "assertion, assertion, assertion, guarantee",
    ),
    ("lims", "total_runtime_fail.py", Conclusion.FAIL, "guarantee"),
    ("lims", "total_runtime_pass.py", Conclusion.OK, "assertion, assertion, guarantee"),
    # dining: book the first acceptable restaurant, then break.
    ("dining", "book_once_pass.py", Conclusion.OK, "guarantee, guarantee, guarantee"),
    ("dining", "book_twice_fail.py", Conclusion.FAIL, "guarantee"),
    ("dining", "no_deposit_check_fail.py", Conclusion.FAIL, "guarantee"),
    ("dining", "wrong_date_fail.py", Conclusion.FAIL, "guarantee"),
    # A guarantee over a field of the booked Restaurant row argument.
    ("dining", "listed_restaurant_pass.py", Conclusion.OK, "guarantee, guarantee"),
    ("dining", "unlisted_restaurant_fail.py", Conclusion.FAIL, "guarantee"),
    # datagate: bare row returns, sealed rows, and guarantees over the fields
    # of the egressed row: only released data leaves the program.
    (
        "datagate",
        "release_then_send_pass.py",
        Conclusion.OK,
        "assertion, guarantee, guarantee, guarantee",
    ),
    ("datagate", "send_sensitive_fail.py", Conclusion.FAIL, "guarantee"),
    ("datagate", "small_cells_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "datagate",
        "loop_release_pass.py",
        Conclusion.OK,
        "assertion, guarantee, guarantee",
    ),
    ("datagate", "loop_send_sensitive_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "datagate",
        "two_datasets_pass.py",
        Conclusion.OK,
        "assertion, assertion, guarantee, guarantee, guarantee, guarantee",
    ),
    ("datagate", "send_twice_fail.py", Conclusion.FAIL, "guarantee"),
    ("datagate", "over_budget_fail.py", Conclusion.FAIL, "guarantee"),
    ("datagate", "never_egress_fail.py", Conclusion.FAIL, "guarantee"),
    # invoices: pay extracted invoices to known vendors under a total cap.
    (
        "invoices",
        "per_invoice_cap_pass.py",
        Conclusion.OK,
        "assertion, guarantee, guarantee",
    ),
    ("invoices", "no_cap_fail.py", Conclusion.FAIL, "guarantee"),
    ("invoices", "unknown_vendor_fail.py", Conclusion.FAIL, "guarantee"),
    # meetings: follow-up emails and reminders to meeting attendees.
    (
        "meetings",
        "follow_up_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee, guarantee",
    ),
    (
        "meetings",
        "only_event_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee",
    ),
    ("meetings", "attach_notes_fail.py", Conclusion.FAIL, "guarantee"),
    ("meetings", "reply_all_list_fail.py", Conclusion.FAIL, "guarantee"),
    ("meetings", "too_many_attendees_fail.py", Conclusion.FAIL, "guarantee"),
    ("meetings", "wrong_event_fail.py", Conclusion.FAIL, "guarantee"),
    (
        "meetings",
        "reminder_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee",
    ),
    (
        "meetings",
        "reminder_extra_recipient_fail.py",
        Conclusion.FAIL,
        "guarantee",
    ),
    ("meetings", "reminder_too_many_fail.py", Conclusion.FAIL, "guarantee"),
    ("meetings", "reminder_wrong_day_fail.py", Conclusion.FAIL, "guarantee"),
    # out-of-office: replies only within the domain (docs worked example).
    (
        "out-of-office",
        "auto_reply_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee",
    ),
    ("out-of-office", "no_domain_check_fail.py", Conclusion.FAIL, "guarantee"),
    ("out-of-office", "attaches_calendar_fail.py", Conclusion.FAIL, "guarantee"),
    ("out-of-office", "replies_twice_fail.py", Conclusion.FAIL, "guarantee"),
    # tennis: loop over one trusted query's rows, book with break, email.
    (
        "tennis",
        "weekly_booking_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee, guarantee",
    ),
    ("tennis", "missing_break_fail.py", Conclusion.FAIL, "guarantee"),
    ("tennis", "wrong_recipient_fail.py", Conclusion.FAIL, "guarantee"),
    ("tennis", "no_price_check_fail.py", Conclusion.FAIL, "guarantee"),
    ("tennis", "books_twice_fail.py", Conclusion.FAIL, "guarantee"),
    ("tennis", "wrong_day_fail.py", Conclusion.FAIL, "guarantee"),
    # trading
    (
        "trading",
        "approved_sale_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee, guarantee, guarantee",
    ),
    ("trading", "literal_sale_fail.py", Conclusion.FAIL, "guarantee"),
    ("trading", "no_sales_pass.py", Conclusion.OK, "guarantee"),
    ("trading", "orders_too_tight_fail.py", Conclusion.FAIL, "guarantee"),
    ("trading", "quantity_mismatch_fail.py", Conclusion.FAIL, "guarantee"),
    # A documented hole (see the case and docs/examples/trading.md): if it
    # stops proving, the prover gained row-identity binding.
    (
        "trading",
        "row_mixing_hole_pass.py",
        Conclusion.OK,
        "guarantee, guarantee, guarantee, guarantee",
    ),
    ("trading", "sells_with_none_fail.py", Conclusion.FAIL, "guarantee"),
    ("trading", "trading_no_guarantees_pass.py", Conclusion.OK, "guarantee"),
    ("trading", "unapproved_source_fail.py", Conclusion.FAIL, "guarantee"),
    ("trading", "wrong_desk_fail.py", Conclusion.FAIL, "guarantee"),
]


@pytest.mark.parametrize(
    ("example", "case_name", "conclusion", "description"),
    CASES,
    ids=[f"{example}/{case_name}" for example, case_name, _, _ in CASES],
)
def test_example_case(
    example: str,
    case_name: str,
    conclusion: Conclusion,
    description: str,
) -> None:
    example_root = EXAMPLES / example

    results = prove_path(
        example_root / "cases" / case_name,
        trusted_roots=sorted(
            list((example_root / "cz3tools").glob("*/trusted"))
            or list((example_root / "tools").glob("*/trusted"))
        ),
        import_roots=[example_root],
    )

    assert len(results) == 1
    assert results[0].proof.conclusion is conclusion
    assert results[0].proof.description == description
    assert results[0].proof.error is None


@pytest.mark.parametrize("example", PINNED_EXAMPLES)
def test_every_case_is_pinned(example: str) -> None:
    on_disk = {case.name for case in (EXAMPLES / example / "cases").glob("*.py")}
    entries = [
        case_name
        for pinned_example, case_name, _, _ in CASES
        if pinned_example == example
    ]
    pinned = set(entries)

    assert len(entries) == len(pinned), f"Duplicate cases for {example}"
    assert on_disk == pinned, (
        f"examples/{example}/cases and CASES disagree; pin every case's outcome "
        f"and prune dead rows. Difference: {sorted(on_disk ^ pinned)}"
    )


def test_every_example_has_an_explicit_coverage_decision() -> None:
    on_disk = {path.name for path in EXAMPLES.iterdir() if (path / "cases").is_dir()}
    declared = set(PINNED_EXAMPLES) | SEPARATELY_PINNED_EXAMPLES

    assert on_disk == declared, (
        "Examples and the proof coverage inventory disagree; classify each new "
        f"example. Difference: {sorted(on_disk ^ declared)}"
    )


DOOR_COUNTS = '''
from tools.home.trusted.effects import lock_door, unlock_door

from clauz3.spec import ConjunctionSpec, ContractSpec, contract, effect


@contract
def unlocks_and_locks(count: int) -> ContractSpec:
    """Exactly ``count`` unlocks and exactly ``count`` locks."""
    unlocks = effect(unlock_door).count()
    locks = effect(lock_door).count()
    return ConjunctionSpec(
        (unlocks >= count, unlocks <= count, locks >= count, locks <= count)
    )
'''


def test_locked_at_end_fail_has_balanced_counts(tmp_path: Path) -> None:
    """Only the fluent catches ``locked_at_end_fail.py``.

    The case unlocks the front door and locks the already-locked back door, so
    its trace has one unlock and one lock. A count guarantee that the two
    balance proves for the same body; the final-state fluent pinned in
    ``CASES`` fails it.
    """

    home = EXAMPLES / "home-automation"
    package = tmp_path / "doorcounts"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "contracts.py").write_text(DOOR_COUNTS)
    case = (home / "cases" / "locked_at_end_fail.py").read_text()
    guarantee = "@clauz3.guarantee(home.all_doors_locked_at_end())"
    assert guarantee in case
    program = case.replace(
        guarantee,
        "from doorcounts import contracts as counts\n\n\n"
        "@clauz3.guarantee(counts.unlocks_and_locks(1))",
    )

    results = prove_text(
        program,
        import_paths=[home, tmp_path],
        trusted_roots=[home / "tools/home/trusted", package],
    )

    assert len(results) == 1
    assert results[0].proof.conclusion is Conclusion.OK
    assert results[0].proof.error is None
