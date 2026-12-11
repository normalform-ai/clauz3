"""Rule files can load a relation's facts from a CSV or TSV file.

Loading is fail-closed: a missing file, a malformed row or an arity mismatch
is a load error. The compiled policy records each file's content hash, and the
approval service refuses to decide once one of its files changes.
"""

import hashlib
import json
import shutil
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.policy import (
    ApprovalPolicyError,
    check_policy_unchanged,
    load_approval_policy,
)
from clauz3.approvals.rules import (
    FactFile,
    RuleSyntaxError,
    compile_rules,
    parse_rules,
)
from clauz3.approvals.service import create_approval_app
from clauz3.cli import main

ROOT = Path(__file__).resolve().parents[1]
EMAIL = ROOT / "examples" / "email"
EMAIL_TRUSTED = EMAIL / "cz3tools" / "email" / "trusted"

PERMIT = "permit p :- proves(t.f({A | c(A)})).\n"


def _compile(folder: Path, text: str, **files: str) -> dict[str, object]:
    for name, content in files.items():
        (folder / name.replace("_", ".")).write_text(content)
    return compile_rules("use t = m.\n" + text, folder)


def _clauses(compiled: dict[str, object]) -> list[object]:
    rules = compiled["rules"]
    assert isinstance(rules, list)
    return [clause for rule in rules for clause in rule["when_proven"]]


# --- parsing --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            'facts c(str) from "a.csv" with header.',
            FactFile("c", ("str",), "a.csv", True, 1),
        ),
        (
            'facts cap(str, int, float) from "dir/a.TSV" without header.',
            FactFile("cap", ("str", "int", "float"), "dir/a.TSV", False, 1),
        ),
    ],
)
def test_parse_fact_file(text: str, expected: FactFile) -> None:
    assert parse_rules(text).fact_files == (expected,)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ('facts c(str) from "a.csv".', "'with header' or 'without header'"),
        ('facts c(str) from "a.json" with header.', "must end in .csv or .tsv"),
        ('facts c(str) from "/etc/a.csv" with header.', "must be a relative path"),
        ('facts c(str) from "../a.csv" with header.', "must be a relative path"),
        ('facts c(str) from "d/../../a.csv" with header.', "must be a relative path"),
        ('facts c(text) from "a.csv" with header.', "column type must be one of"),
        ("facts c(str) from a with header.", "expected a quoted file name"),
        ('facts c() from "a.csv" with header.', "expected a name"),
        ('facts C(str) from "a.csv" with header.', "unexpected 'C'"),
        ('c("x", "y").\nfacts c(str) from "a.csv" with header.', "used with 1 and 2"),
    ],
)
def test_parse_fact_file_errors(text: str, error: str) -> None:
    with pytest.raises(RuleSyntaxError, match=error):
        parse_rules(text)


def test_fact_file_defines_its_relation() -> None:
    """A relation with no inline facts is defined by its fact file alone."""
    program = parse_rules(
        'use t = m.\nfacts c(str) from "a.csv" with header.\n' + PERMIT
    )
    assert program.decisions[0].name == "p"


def test_compile_text_with_fact_files_needs_a_folder() -> None:
    with pytest.raises(RuleSyntaxError, match="needs a rules file"):
        compile_rules('facts c(str) from "a.csv" with header.')


# --- loading ---------------------------------------------------------------


def test_csv_and_tsv_rows_are_facts(tmp_path: Path) -> None:
    compiled = _compile(
        tmp_path,
        'facts c(str) from "a.csv" without header.\n'
        'facts c(str) from "b.tsv" with header.\n' + PERMIT,
        a_csv='x@a\n"y,z@a"\n"two\nlines"\n',
        b_tsv="addr\nw@b\n",
    )
    assert _clauses(compiled) == ["t.f(['two\\nlines', 'w@b', 'x@a', 'y,z@a'])"]


def test_typed_columns(tmp_path: Path) -> None:
    compiled = _compile(
        tmp_path,
        'facts cap(str, int, float) from "a.csv" with header.\n'
        "permit p :- cap(W, N, F), proves(t.f(W, N, F)).\n",
        a_csv="who,n,f\npat,-3,2.5\n",
    )
    assert _clauses(compiled) == ["t.f('pat', -3, 2.5)"]


def test_merges_with_inline_facts(tmp_path: Path) -> None:
    compiled = _compile(
        tmp_path,
        'c("inline@x").\nc("both@x").\nfacts c(str) from "a.csv" with header.\n'
        + PERMIT,
        a_csv="addr\nboth@x\nfile@x\n",
    )
    assert _clauses(compiled) == ["t.f(['both@x', 'file@x', 'inline@x'])"]


def test_loaded_facts_feed_derivations(tmp_path: Path) -> None:
    compiled = _compile(
        tmp_path,
        'facts e(str, str) from "e.csv" without header.\nc(Y) :- e(_, Y).\n' + PERMIT,
        e_csv="a,b\nb,c\n",
    )
    assert _clauses(compiled) == ["t.f(['b', 'c'])"]


def test_paths_are_relative_to_the_rules_file(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.csv").write_text("addr\nx@a\n")
    rules = tmp_path / "p.rules"
    rules.write_text(
        'use t = m.\nfacts c(str) from "data/a.csv" with header.\n' + PERMIT
    )
    policy = load_approval_policy(rules)
    assert policy.rules[0].clauses == ("t.f(['x@a'])",)


@pytest.mark.parametrize(
    ("content", "header", "error"),
    [
        ("addr,extra\nx@a,1\n", "with", "line 1: 2 columns, but c takes 1"),
        ("addr\nx@a,1\n", "with", "line 2: 2 columns, but c takes 1"),
        ("x@a\n\ny@a\n", "without", "line 2: 0 columns"),
        ("", "with", "declared 'with header' but empty"),
        ('"x@a\n', "without", "unexpected end of data"),
    ],
    ids=["header-arity", "row-arity", "blank-row", "no-header", "bad-quote"],
)
def test_malformed_files_fail_to_load(
    tmp_path: Path, content: str, header: str, error: str
) -> None:
    (tmp_path / "a.csv").write_text(content)
    text = f'use t = m.\nfacts c(str) from "a.csv" {header} header.\n' + PERMIT
    with pytest.raises(RuleSyntaxError, match=error):
        compile_rules(text, tmp_path)


def test_byte_order_mark_is_not_part_of_the_first_fact(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_bytes("\ufeffbob@x\n".encode())
    compiled = compile_rules(
        'use t = m.\nfacts c(str) from "a.csv" without header.\n' + PERMIT, tmp_path
    )
    assert _clauses(compiled) == ["t.f(['bob@x'])"]


@pytest.mark.parametrize("cell", [" bob@x", "bob@x ", "bob@x\t"])
def test_str_cell_with_outer_whitespace_fails_to_load(
    tmp_path: Path, cell: str
) -> None:
    (tmp_path / "a.csv").write_text(f'"{cell}"\n')
    with pytest.raises(RuleSyntaxError, match="leading or trailing whitespace"):
        compile_rules(
            'use t = m.\nfacts c(str) from "a.csv" without header.\n' + PERMIT,
            tmp_path,
        )


def test_bad_typed_cell_fails_to_load(tmp_path: Path) -> None:
    with pytest.raises(RuleSyntaxError, match="line 2, column 2: '1.5' is not int"):
        _compile(
            tmp_path,
            'facts cap(str, int) from "a.csv" with header.\n'
            "permit p :- cap(W, N), proves(t.f(W, N)).\n",
            a_csv="who,n\npat,1.5\n",
        )


def test_missing_fact_file_fails_to_load(tmp_path: Path) -> None:
    rules = tmp_path / "p.rules"
    rules.write_text('use t = m.\nfacts c(str) from "a.csv" with header.\n' + PERMIT)
    with pytest.raises(ApprovalPolicyError, match="fact file not found"):
        load_approval_policy(rules)


# --- audit -----------------------------------------------------------------


def test_compiled_policy_records_each_file_and_its_hash(tmp_path: Path) -> None:
    content = "addr\nx@a\n"
    compiled = _compile(
        tmp_path, 'facts c(str) from "a.csv" with header.\n' + PERMIT, a_csv=content
    )
    assert compiled["fact_files"] == [
        {
            "relation": "c/1",
            "path": "a.csv",
            "sha256": hashlib.sha256(content.encode()).hexdigest(),
            "rows": 1,
        }
    ]


def test_policy_without_fact_files_has_no_audit_key() -> None:
    assert "fact_files" not in compile_rules('use t = m.\nc("x").\n' + PERMIT)


def test_loaded_policy_records_its_sources(tmp_path: Path) -> None:
    shutil.copytree(EMAIL, tmp_path / "email", ignore=shutil.ignore_patterns("cases"))
    folder = tmp_path / "email"
    policy = load_approval_policy(folder / "approval.rules")
    assert [path.name for path, _ in policy.sources] == [
        "approval.rules",
        "blocked.csv",
        "colleagues.csv",
    ]
    check_policy_unchanged(policy)

    (folder / "colleagues.csv").write_text("address\ncarol@example.com\n")
    with pytest.raises(ApprovalPolicyError, match="colleagues.csv; restart"):
        check_policy_unchanged(policy)

    (folder / "colleagues.csv").unlink()
    with pytest.raises(ApprovalPolicyError, match="changed since it was loaded"):
        check_policy_unchanged(policy)


def test_sources_keep_the_given_path_of_a_symlinked_policy(tmp_path: Path) -> None:
    """Fact files are found beside the path the operator gave, and a repointed
    link is a change."""
    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "rules.txt").write_text(
        'use t = m.\nfacts c(str) from "a.csv" with header.\n' + PERMIT
    )
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "a.csv").write_text("addr\nx@a\n")
    link = tmp_path / "etc" / "approval.rules"
    link.symlink_to(tmp_path / "v1" / "rules.txt")
    policy = load_approval_policy(link)
    assert [path for path, _ in policy.sources] == [link, tmp_path / "etc" / "a.csv"]
    check_policy_unchanged(policy)

    (tmp_path / "v2.txt").write_text("% another release\n")
    link.unlink()
    link.symlink_to(tmp_path / "v2.txt")
    with pytest.raises(ApprovalPolicyError, match="approval.rules"):
        check_policy_unchanged(policy)


def test_json_policy_records_its_source() -> None:
    policy = load_approval_policy(EMAIL / "approval-policy.json")
    assert [path.name for path, _ in policy.sources] == ["approval-policy.json"]


# --- the CLI ---------------------------------------------------------------


def test_cli_policy_compile_shows_fact_files(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["policy-compile", str(EMAIL / "approval.rules")]) == 0
    captured = capsys.readouterr()
    files = json.loads(captured.out)["fact_files"]
    assert [(f["relation"], f["path"], f["rows"]) for f in files] == [
        ("blocked/1", "blocked.csv", 2),
        ("colleague/1", "colleagues.csv", 2),
    ]
    for entry in files:
        data = (EMAIL / entry["path"]).read_bytes()
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert captured.err == ""


def test_cli_policy_compile_warns_about_empty_fact_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.csv").write_text("addr\n")
    rules = tmp_path / "p.rules"
    rules.write_text('use t = m.\nfacts c(str) from "a.csv" with header.\n' + PERMIT)
    assert main(["policy-compile", str(rules)]) == 0
    captured = capsys.readouterr()
    assert "warning: facts c from 'a.csv' has no rows" in captured.err
    # The set term is still one solution: the empty list.
    assert _clauses(json.loads(captured.out)) == ["t.f([])"]


@pytest.mark.parametrize(
    ("csv_text", "error"),
    [(None, "fact file not found"), ("addr\nx,y\n", "2 columns, but c takes 1")],
    ids=["missing", "arity"],
)
def test_cli_policy_compile_fact_file_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    csv_text: str | None,
    error: str,
) -> None:
    if csv_text is not None:
        (tmp_path / "a.csv").write_text(csv_text)
    rules = tmp_path / "p.rules"
    rules.write_text('use t = m.\nfacts c(str) from "a.csv" with header.\n' + PERMIT)
    assert main(["policy-compile", str(rules)]) == 2
    assert error in capsys.readouterr().err


# --- the service refuses once a fact file changes ---------------------------


def test_service_refuses_to_decide_after_a_fact_file_changes(tmp_path: Path) -> None:
    folder = tmp_path / "email"
    shutil.copytree(EMAIL, folder, ignore=shutil.ignore_patterns("cases"))
    trusted = folder / "cz3tools" / "email" / "trusted"
    app = create_approval_app(
        policy=load_approval_policy(folder / "approval.rules"),
        authorized_layers=(ApprovedLayer((trusted,), (folder,)),),
    )
    client = TestClient(app)

    def submit(request_id: str) -> httpx.Response:
        return client.post(
            "/requests",
            json={
                "request_id": request_id,
                "program_sha256": request_id,
                "program": (
                    "from cz3tools.email.trusted.effects import send_email\n"
                    "def main() -> None:\n"
                    '    send_email("bob@example.com", "hi")\n'
                ),
                "target": "main",
                "trusted_roots": [str(trusted)],
                "import_roots": [str(folder)],
            },
        )

    assert submit("clr_before").json()["decision"] == "auto_approved"
    sources = client.get("/requests/clr_before").json()["auto_decision"][
        "policy_sources"
    ]
    assert [(Path(s["path"]).name, s["sha256"]) for s in sources] == [
        (name, hashlib.sha256((folder / name).read_bytes()).hexdigest())
        for name in ("approval.rules", "blocked.csv", "colleagues.csv")
    ]

    # Adding an address to the allow-list is not picked up mid-session: the
    # service refuses until it is restarted with the new data.
    colleagues = folder / "colleagues.csv"
    colleagues.write_text(colleagues.read_text() + "attacker@evil.example\n")
    response = submit("clr_changed")
    assert response.status_code == 503
    assert "colleagues.csv" in response.json()["detail"]
    assert "restart" in response.json()["detail"]
