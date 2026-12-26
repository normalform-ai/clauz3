"""Command line interface for clauz3."""

import argparse
import ast
import json
import os
import secrets
import sys
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from clauz3 import __version__, interp
from clauz3 import decorators as decorators_mod
from clauz3._vendor import deal_solver
from clauz3.approvals.asker import ASKER_KINDS
from clauz3.approvals.authority import ApprovalAuthorizationError, ApprovedLayer
from clauz3.approvals.client import (
    APPROVAL_DECISION_TOKEN_ENV,
    APPROVAL_EXPIRED_EXIT,
    APPROVAL_TOKEN_ENV,
    DEFAULT_APPROVAL_TIMEOUT,
    ApprovalExpiredError,
    ApprovalServiceError,
    load_mock_config,
    serve_mock_approval_service,
)
from clauz3.approvals.decisions import UnknownDecisionError
from clauz3.approvals.policy import (
    ApprovalPolicyError,
    approval_policy_from_dict,
    evaluate_policy,
    load_approval_policy,
)
from clauz3.approvals.receipts import (
    SIGNING_KEY_ENV,
    VERIFY_KEY_ENV,
    ReceiptError,
    generate_keypair,
)
from clauz3.approvals.rules import compile_program, parse_rules, read_fact_files
from clauz3.config import ConfigError, configure_repo
from clauz3.credentials import (
    CredentialError,
    credential_statuses,
    credentials_path,
    delete_credential,
    set_credential,
    validate_credential_name,
)
from clauz3.diagnostics import proof as proof_diagnostics
from clauz3.diagnostics.proof import ProofDeadlineExceeded
from clauz3.libraries.discovery import (
    format_libraries,
    global_library_root,
    installed_domains,
    library_records,
)
from clauz3.libraries.health import library_problems
from clauz3.libraries.install import InstallError, install_library
from clauz3.libraries.layout import TOOLS_PACKAGES, LayoutError, expand_import_roots
from clauz3.libtest import LibTestError, run_lib_tests
from clauz3.lint import LintError, format_violations, lint_paths
from clauz3.prover import ProofResult, ProverConfigError, prove_path
from clauz3.runner import (
    ApprovalDeniedError,
    RunConfigError,
    RunProgramError,
    RunProofError,
    discover_trusted_roots,
    run_source,
)
from clauz3.settings import (
    Setting,
    SettingError,
    clear_setting,
    declared_setting,
    declared_settings,
    library_statuses,
    operator_domains,
    project_setup_problems,
    save_setting,
)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    handler = cast(Callable[[argparse.Namespace], int], args.handler)
    try:
        return handler(args)
    except LayoutError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clauz3",
        description="Static contract proofs for agent-authored Python.",
    )
    parser.add_argument("--version", action="version", version=f"clauz3 {__version__}")

    subparsers = parser.add_subparsers(required=True)
    start = subparsers.add_parser(
        "start", help="start an approval service and a restricted agent session"
    )
    start.add_argument("agent", choices=["claude", "codex", "agy", "opencode", "pi"])
    start.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open the approver UI in a browser",
    )
    _add_approver_key_fd(start)
    start.add_argument(
        "--host",
        default="127.0.0.1",
        help="approval service bind host (default: 127.0.0.1)",
    )
    start.add_argument(
        "--allowed-host",
        dest="allowed_hosts",
        action="append",
        default=[],
        metavar="HOST",
        help=(
            "additional Host/Origin hostname allowed by the approval service "
            "(repeatable)"
        ),
    )
    start.add_argument(
        "--port",
        type=int,
        default=0,
        help="localhost approval port (default: choose a free port)",
    )
    start.add_argument(
        "--embedded",
        action="store_true",
        help=(
            "for embedding hosts that run Claude themselves (e.g. Orca's chat): "
            "start the approval service, write the key and the session's bridge "
            "and Claude options to --approver-key-fd, start no agent, and stop "
            "when standard input (a pipe the host holds) closes; implies "
            "--no-browser and saves no resumable session"
        ),
    )
    start.add_argument(
        "--bridge-outside-agent",
        action="store_true",
        help=(
            "claude in a terminal: serve the MCP bridge (and the workers that run "
            "approved programs) from clauz3 over loopback HTTP instead of as the "
            "agent's own child, so a host can strip the agent's environment or "
            "sandbox it without starving the trusted layers"
        ),
    )
    start.add_argument("--policy", type=Path, help="operator-authored approval policy")
    start.add_argument("--model", help="agent model name")
    start.add_argument("--prompt", help="initial agent prompt")
    start.add_argument(
        "--setup",
        action="store_true",
        help="choose libraries even when the project already has tools",
    )
    start.add_argument(
        "--unrestricted",
        action="store_true",
        help="debug: enable native agent tools with normal permissions",
    )
    start.add_argument(
        "--workspace-edit",
        action="store_true",
        help=(
            "let the agent edit files inside the project with its own editor; "
            "protected paths stay off limits and everything else still needs "
            "a clauz3 proof (claude and pi; with --embedded, claude)"
        ),
    )
    start.add_argument(
        "--skills-dir",
        type=Path,
        action="append",
        default=[],
        help="select inert SKILL.md documents from a folder (repeatable)",
    )
    start.set_defaults(handler=_start)
    ui = subparsers.add_parser(
        "ui", help="open a unified agent conversation and approval workspace"
    )
    ui.add_argument(
        "agent",
        choices=["claude", "codex", "agy", "opencode", "pi"],
        nargs="?",
        default="claude",
    )
    ui.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open the workspace in a browser",
    )
    _add_approver_key_fd(ui)
    ui.add_argument(
        "--host",
        default="127.0.0.1",
        help="workspace service bind host (default: 127.0.0.1)",
    )
    ui.add_argument(
        "--allowed-host",
        dest="allowed_hosts",
        action="append",
        default=[],
        metavar="HOST",
        help=(
            "additional Host/Origin hostname allowed by the workspace service "
            "(repeatable)"
        ),
    )
    ui.add_argument(
        "--browser-url",
        default=None,
        help="live browser view URL (e.g. noVNC/WebRTC) to embed in the workspace",
    )
    ui.add_argument(
        "--port",
        type=int,
        default=0,
        help="local service port (default: choose an available port)",
    )
    ui.add_argument(
        "--tutorial",
        action="store_true",
        help="open the bundled email approvals tutorial",
    )
    ui.add_argument("--policy", type=Path, help="approval policy file")
    ui.add_argument("--model", help="agent model for new conversations")
    ui.add_argument("--prompt", help="start a new conversation with this prompt")
    ui.add_argument(
        "--setup", action="store_true", help="open library setup in the browser"
    )
    ui.add_argument(
        "--skills-dir",
        type=Path,
        action="append",
        default=[],
        help="select inert SKILL.md documents from a folder (repeatable)",
    )
    ui.add_argument(
        "--unrestricted",
        action="store_true",
        help="allow providers whose native tools can bypass Clauz3 approval",
    )
    ui.add_argument(
        "--workspace-edit",
        action="store_true",
        help=(
            "start new conversations in workspace edit (the agent edits project "
            "files with its own editor; protected paths blocked); each "
            "conversation can still choose (claude and pi)"
        ),
    )
    ui.add_argument(
        "--max-sessions",
        type=_positive_int,
        default=None,
        metavar="N",
        help=(
            "most agent sessions (the browser's and chat bridges') running at "
            "once (default: 4)"
        ),
    )
    ui.add_argument(
        "--remote",
        action="store_true",
        help=(
            "start remote control: a second listener on this computer's private "
            "LAN address so a phone can sign in by QR code and approve"
        ),
    )
    ui.add_argument(
        "--tailscale",
        action="store_true",
        help=(
            "start remote control over HTTPS on your tailnet instead, through "
            "one `tailscale serve` entry (implies --remote; Tailscale must be "
            "installed and logged in)"
        ),
    )
    ui.add_argument(
        "--no-qr",
        action="store_true",
        help="with --remote, do not draw the sign-in QR code in this terminal",
    )
    ui.set_defaults(handler=_start, browser_ui=True)
    resume = subparsers.add_parser(
        "resume", help="resume a managed session with a fresh approval service"
    )
    resume.add_argument("session_id")
    resume.add_argument("--no-browser", action="store_true")
    _add_approver_key_fd(resume)
    resume.add_argument("--port", type=int, default=0)
    resume.add_argument("--prompt")
    resume.add_argument(
        "--bridge-outside-agent",
        action="store_true",
        help=("as for start; a session started with it always resumes with it"),
    )
    resume.set_defaults(handler=_resume)
    login_url = subparsers.add_parser(
        "login-url",
        help="open the private sign-in link of a running clauz3 server",
        description=(
            "Open the private approver sign-in link of a running `clauz3 ui`, "
            "`clauz3 start` or `clauz3 approval-service` in a browser. Each "
            "server start changes the link and signs out tabs opened before "
            "it. The link is a password: it is never written anywhere but a "
            "browser, or a terminal with --print."
        ),
    )
    login_url.add_argument(
        "--print",
        action="store_true",
        dest="print_link",
        help=(
            "show the link instead; refused unless standard output is a "
            "terminal. Anyone who can read that terminal can approve programs."
        ),
    )
    login_url.add_argument(
        "--port",
        type=int,
        help="server port (default: the most recently started running server)",
    )
    login_url.set_defaults(handler=_login_url)

    prove = subparsers.add_parser(
        "prove",
        help="prove contracts for a target function",
        description=(
            "Prove contracts for a target function. Each entry file is parsed "
            "and proved on its own; files are never combined into one module."
        ),
    )
    prove.add_argument("entry", type=Path, nargs="+", metavar="ENTRY")
    _add_prove_args(prove)
    prove.set_defaults(handler=_prove)

    run = subparsers.add_parser(
        "run",
        help="prove, approve, and run an agent-authored program",
        description=(
            "Prove, approve, and run an agent-authored program. The approval "
            "service URL is read from CLAUZ3_APPROVAL_SERVICE, "
            "CLAUZ3_APPROVAL_URL, or .clauz3/approval-service.json."
        ),
    )
    run.add_argument(
        "program",
        nargs="?",
        help="program path, or stdin when omitted or '-'",
    )
    _add_prove_args(run)
    run.add_argument(
        "--approval-timeout",
        default=DEFAULT_APPROVAL_TIMEOUT,
        type=float,
        help=(
            f"seconds to wait for user approval (default: {DEFAULT_APPROVAL_TIMEOUT:g})"
        ),
    )
    run.add_argument(
        "--step-budget",
        default=interp.DEFAULT_STEP_BUDGET,
        type=_positive_int,
        help=(
            "maximum nodes the interpreter may evaluate "
            f"(default: {interp.DEFAULT_STEP_BUDGET}). Exhausting it aborts a "
            "proved, approved program mid-run, after some of its effects have "
            "already fired."
        ),
    )
    run.set_defaults(handler=_run)

    tools = subparsers.add_parser(
        "tools",
        help="list trusted tools and contracts",
        description="List trusted tools and contracts visible from this repository.",
    )
    _add_trusted_root_args(tools)
    _add_import_root_args(tools)
    tools.set_defaults(handler=_tools)

    libraries = subparsers.add_parser(
        "libraries", help="list/search bundled, external and user-wide libraries"
    )
    libraries.add_argument("query", nargs="*", help="search names and descriptions")
    libraries.add_argument("--json", action="store_true", help="output JSON metadata")
    libraries.set_defaults(handler=_libraries)

    mock_service = subparsers.add_parser(
        "mock-approval-service",
        help="run a mock approval service for tests",
        description="Run a mock approval service for tests and demos.",
    )
    mock_service.add_argument(
        "--config",
        required=True,
        type=Path,
        help='JSON decision config, e.g. {"decision": "approved_once"}',
    )
    mock_service.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind host (default: 127.0.0.1)",
    )
    mock_service.add_argument(
        "--port",
        default=8765,
        type=int,
        help="bind port (default: 8765)",
    )
    mock_service.set_defaults(handler=_mock_approval_service)

    approval_service = subparsers.add_parser(
        "approval-service",
        help="start a localhost approval service",
        description=(
            "Start a localhost FastAPI approval service. With --policy, "
            "configure authorized trusted/import roots explicitly."
        ),
    )
    approval_service.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind host (default: 127.0.0.1)",
    )
    approval_service.add_argument(
        "--port",
        default=8765,
        type=int,
        help="bind port (default: 8765)",
    )
    approval_service.add_argument(
        "--policy",
        type=Path,
        default=None,
        help="approval policy (JSON or .rules) the policy admin authored",
    )
    _add_trusted_root_args(approval_service)
    _add_import_root_args(approval_service)
    approval_service.add_argument(
        "--no-auth",
        action="store_true",
        help="disable bearer-token auth on state-changing endpoints (insecure)",
    )
    _add_approver_key_fd(approval_service)
    approval_service.set_defaults(handler=_approval_service)

    approval_keygen = subparsers.add_parser(
        "approval-keygen",
        help="generate an Ed25519 approval-signing keypair",
        description=(
            "Generate an Ed25519 keypair for approval receipts. Set the signing "
            "key in the approval service's environment and the verifying key in "
            "the runner's environment; the runner refuses to run without it."
        ),
    )
    approval_keygen.set_defaults(handler=_approval_keygen)

    policy_check = subparsers.add_parser(
        "policy-check",
        help="dry-run an approval policy against a program",
        description=(
            "Report the auto-decision an approval policy would make for a "
            "program (auto_approved, auto_rejected, or ask) without starting a "
            "service or executing the program. Trusted modules are imported."
        ),
    )
    policy_check.add_argument(
        "program",
        nargs="?",
        help="program path, or stdin when omitted or '-'",
    )
    policy_check.add_argument(
        "--policy",
        required=True,
        type=Path,
        help="approval policy to evaluate (JSON, or .rules)",
    )
    _add_trusted_root_args(policy_check)
    _add_import_root_args(policy_check)
    policy_check.add_argument("--target", default="main")
    policy_check.add_argument(
        "--asker",
        choices=ASKER_KINDS,
        default=None,
        help="the host-attested asker kind, for rules that select on 'asker'",
    )
    policy_check.add_argument(
        "--expect",
        choices=["auto_approved", "auto_rejected", "ask"],
        default=None,
        help="exit non-zero unless the decision matches this value",
    )
    policy_check.set_defaults(handler=_policy_check)

    policy_compile = subparsers.add_parser(
        "policy-compile",
        help="check a .rules approval policy and print its ground JSON form",
        description=(
            "Parse a rule-language approval policy, ground its rules against "
            "the facts it states or loads from fact files, and print the JSON "
            "policy it compiles to, with the path and sha256 of each fact file "
            "read. Nothing is proved and no trusted module is imported."
        ),
    )
    policy_compile.add_argument("rules", type=Path, help="the .rules file")
    policy_compile.set_defaults(handler=_policy_compile)

    install = subparsers.add_parser(
        "install",
        help="install a trusted library into a project or the user-wide store",
        description=(
            "Copy a trusted cz3tools/ layer and declared library dependencies into "
            "the project's .clauz3/cz3tools/ (or the user-wide store with --global)."
        ),
    )
    install.add_argument(
        "source",
        help=(
            "a bundled stdlib tool (such as stdlib:filesystem or stdlib:git), "
            "global:<domain>, a git source, a local project containing cz3tools/, "
            "or a cz3tools/ folder"
        ),
    )
    destination = install.add_mutually_exclusive_group()
    destination.add_argument(
        "--into",
        type=Path,
        default=None,
        help="destination project root (defaults to the current directory)",
    )
    destination.add_argument(
        "-g",
        "--global",
        dest="globally",
        action="store_true",
        help="install into the user-wide store for later project selection",
    )
    install.add_argument(
        "--skills",
        action="store_true",
        help="also generate .clauz3/skills/<domain>/SKILL.md for each domain",
    )
    install.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing trusted layer at the destination",
    )
    install.set_defaults(handler=_install)

    test = subparsers.add_parser(
        "test",
        help="run a trusted library's bundled test suite",
        description=(
            "Run a library's tests/Justfile with just. The source is resolved "
            "the same way as install: a bundled stdlib tool (such as "
            "stdlib:filesystem), a local project path containing a tests/ "
            "folder, or a tests/ folder itself."
        ),
    )
    test.add_argument(
        "source",
        help=(
            "a bundled stdlib tool (such as stdlib:filesystem or stdlib:git), "
            "a local project path containing a tests/ folder, or a tests/ folder"
        ),
    )
    test.add_argument(
        "--recipe",
        default="test",
        help="just recipe to run (default: test)",
    )
    test.set_defaults(handler=_test)

    lint = subparsers.add_parser(
        "lint",
        help="check trusted bodies against conditions and effect markers",
        description=(
            "Check trusted modules with deal's linter, including native "
            "@clauz3.requires and @clauz3.ensures conditions. Optional "
            "@deal.has declarations also enable checks for missing effect "
            "markers, such as syscall for a subprocess call. "
            "Exits non-zero on any violation."
        ),
    )
    lint.add_argument(
        "paths",
        nargs="+",
        type=Path,
        help="Python files or directories to check",
    )
    lint.set_defaults(handler=_lint)

    config = subparsers.add_parser(
        "config",
        help="configure a repository for clauz3-mediated agent access",
        description=(
            "Write the default Claude Code permissions for this repository: "
            "read-only inspection plus the clauz3 CLI. Merges into an existing "
            ".claude/settings.json so it is safe to re-run."
        ),
    )
    config.add_argument(
        "--into",
        type=Path,
        default=None,
        help="project root to configure (defaults to the current directory)",
    )
    config.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing .claude/settings.json with the defaults",
    )
    config.set_defaults(handler=_config)

    credentials = subparsers.add_parser(
        "credentials",
        help="manage user-wide credentials for trusted tool libraries",
        description=(
            "Manage API tokens and secrets in the user-wide Clauz3 credential "
            "store (credentials.json under $CLAUZ3_HOME or ~/.local/share/clauz3). "
            "Trusted libraries read these at runtime without exposing values in "
            "the agent environment or shell history."
        ),
    )
    credentials_sub = credentials.add_subparsers(
        dest="credentials_command", required=True
    )
    cred_set = credentials_sub.add_parser(
        "set",
        help="save a credential in the user-wide Clauz3 credential store",
        description=(
            "Save a credential in the user-wide Clauz3 store. Omit VALUE to "
            "enter the secret interactively without recording it in shell history, "
            "or pipe it on standard input."
        ),
    )
    cred_set.add_argument(
        "name",
        help="credential name in uppercase (for example SLACK_BOT_TOKEN)",
    )
    cred_set.add_argument(
        "value",
        nargs="?",
        default=None,
        help="credential value (omit to prompt interactively or read from stdin)",
    )
    cred_set.set_defaults(handler=_credentials_set)

    cred_list = credentials_sub.add_parser(
        "list",
        help=(
            "list credentials and service connections, configured or "
            "library-declared (never shows values)"
        ),
    )
    cred_list.add_argument(
        "--json", action="store_true", help="output JSON status metadata"
    )
    cred_list.set_defaults(handler=_credentials_list)

    cred_unset = credentials_sub.add_parser(
        "unset",
        help="remove a credential from the user-wide Clauz3 credential store",
    )
    cred_unset.add_argument("name", help="credential name to remove")
    cred_unset.set_defaults(handler=_credentials_unset)

    cred_connect = credentials_sub.add_parser(
        "connect",
        help="connect a service a visible library declares, in your browser",
        description=(
            "Grant a service a scope declared in its library's manifest. "
            "Opens the provider's consent page (or Clauz3's token page) and "
            "waits for you; the token is kept in Clauz3's credential store."
        ),
    )
    cred_connect.add_argument("service", help="service name, such as monarch")
    cred_connect.add_argument(
        "--scope", required=True, help="scope name, such as read or write"
    )
    _add_trusted_root_args(cred_connect)
    cred_connect.set_defaults(handler=_credentials_connect)

    cred_revoke = credentials_sub.add_parser(
        "revoke",
        help="revoke a connected service's token and forget the connection",
        description=(
            "Revoke a service connection made with the connect effect or the "
            "Libraries page. The token is revoked at the provider when its "
            "library declares a revocation endpoint, then removed from the "
            "keychain or Clauz3's token file."
        ),
    )
    cred_revoke.add_argument("service", help="service name, such as monarch")
    cred_revoke.set_defaults(handler=_credentials_revoke)
    settings = subparsers.add_parser(
        "settings",
        help="list, set or clear the settings libraries declare",
        description=(
            "Settings are values a library's manifest declares, such as "
            "web_search's CLAUZ3_SEARCH_URL. They are stored by the host in "
            "credentials.json under $CLAUZ3_HOME (or ~/.local/share/clauz3), "
            "never in a project, and read only by trusted library code. An "
            "environment variable of the same name takes precedence over the "
            "stored value, which takes precedence over the manifest default."
        ),
    )
    settings_sub = settings.add_subparsers(dest="settings_command", required=True)
    settings_list = settings_sub.add_parser(
        "list",
        help="show each setting's status (secret values are never shown)",
    )
    settings_list.add_argument(
        "library",
        nargs="?",
        help="library name such as web_search (default: every installed library)",
    )
    settings_list.add_argument("--json", action="store_true", help="output JSON")
    settings_list.set_defaults(handler=_settings_list)
    settings_set = settings_sub.add_parser(
        "set",
        help="save a setting's value, read from a prompt or standard input",
        description=(
            "Save a value for a setting LIBRARY declares. The value is read "
            "from a prompt (hidden for secrets) or from standard input, never "
            "from the command line."
        ),
    )
    settings_set.add_argument("library", help="library name such as web_search")
    settings_set.add_argument("name", help="setting name such as CLAUZ3_SEARCH_URL")
    settings_set.set_defaults(handler=_settings_set)
    settings_unset = settings_sub.add_parser(
        "unset", help="remove a stored value (the environment and default still apply)"
    )
    settings_unset.add_argument("library", help="library name such as web_search")
    settings_unset.add_argument("name", help="setting name such as CLAUZ3_SEARCH_URL")
    settings_unset.set_defaults(handler=_settings_unset)
    return parser


def _add_prove_args(parser: argparse.ArgumentParser) -> None:
    """Add the options shared by every command that proves an entry file."""
    _add_trusted_root_args(parser)
    _add_import_root_args(parser)
    _add_allow_import_args(parser)
    parser.add_argument("--target", default="main")


def _add_trusted_root_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--trusted-root",
        dest="trusted_roots",
        action="append",
        default=[],
        type=Path,
        help="trusted package root containing effects and contracts",
    )
    parser.add_argument(
        "--trusted-roots",
        dest="trusted_roots",
        action="extend",
        nargs="+",
        type=Path,
        help="one or more trusted package roots containing effects and contracts",
    )


def _add_import_root_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--import-root",
        dest="import_roots",
        action="append",
        default=[],
        type=Path,
        help=(
            "ordered import root; explicit roots replace the default roots; "
            "does not authorize nontrusted library source"
        ),
    )
    parser.add_argument(
        "--import-roots",
        dest="import_roots",
        action="extend",
        nargs="+",
        type=Path,
        help=(
            "ordered import roots; explicit roots replace the default roots; "
            "do not authorize nontrusted library source"
        ),
    )


def _add_allow_import_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allow-import",
        dest="extra_allowed_imports",
        action="append",
        default=[],
        metavar="MODULE",
        help=(
            "extra module (top-level or dotted prefix) the untrusted source "
            "may import; origin and supported-surface checks still apply; "
            "may be repeated"
        ),
    )


def _prove(args: argparse.Namespace) -> int:
    # Entries share one process (and its import cost) but are each proved on
    # their own. The exit status is the worst seen: 2 for a configuration
    # error, 1 for an unproved obligation, 0 when every entry proves.
    entries: list[Path] = args.entry
    label = len(entries) > 1
    return max(_prove_entry(entry, args, label=label) for entry in entries)


def _prove_entry(entry: Path, args: argparse.Namespace, *, label: bool) -> int:
    prefix = f"{entry}: " if label else ""
    try:
        results = prove_path(
            entry,
            trusted_roots=args.trusted_roots,
            import_roots=args.import_roots,
            target=args.target,
            extra_allowed_imports=args.extra_allowed_imports,
        )
    except (ProverConfigError, OSError, SyntaxError, UnicodeDecodeError) as exc:
        # An unreadable or unparseable entry is reported like a configuration
        # error, so it cannot cut a multi-entry run short.
        message = str(exc)
        # Most configuration errors already name the entry; don't repeat it.
        if label and not message.startswith(str(entry)):
            message = prefix + message
        print(f"error: {message}", file=sys.stderr)
        return 2
    if not results:
        print(f"{prefix}no theorem found for target {args.target!r}")
        return 1

    failed = False
    for result in results:
        proof = result.proof
        print(f"{prefix}{result.name}: {proof.conclusion.value} {proof}")
        if proof.conclusion != deal_solver.Conclusion.OK:
            failed = True
    return int(failed)


def _start(args: argparse.Namespace) -> int:
    from clauz3.sessions.launcher import StartError, start_session

    try:
        return start_session(
            agent=args.agent,
            host=getattr(args, "host", "127.0.0.1"),
            allowed_hosts=getattr(args, "allowed_hosts", []),
            browser_url=getattr(args, "browser_url", None),
            port=args.port,
            policy=args.policy,
            open_browser=not args.no_browser,
            model=args.model,
            prompt=args.prompt,
            unrestricted=args.unrestricted,
            setup=args.setup,
            skills_dirs=args.skills_dir,
            browser_ui=getattr(args, "browser_ui", False),
            tutorial=getattr(args, "tutorial", False),
            approver_key_fd=args.approver_key_fd,
            max_sessions=getattr(args, "max_sessions", None),
            remote=(
                "tailscale"
                if getattr(args, "tailscale", False)
                else "lan"
                if getattr(args, "remote", False)
                else None
            ),
            show_qr=not getattr(args, "no_qr", False),
            embedded=getattr(args, "embedded", False),
            workspace_edit=getattr(args, "workspace_edit", False),
            bridge_outside_agent=getattr(args, "bridge_outside_agent", False),
        )
    except (StartError, OSError, ValueError, ApprovalPolicyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _resume(args: argparse.Namespace) -> int:
    from clauz3.sessions.launcher import StartError, resume_session

    try:
        return resume_session(
            args.session_id,
            open_browser=not args.no_browser,
            port=args.port,
            prompt=args.prompt,
            approver_key_fd=args.approver_key_fd,
            bridge_outside_agent=args.bridge_outside_agent,
        )
    except (StartError, OSError, ValueError, ApprovalPolicyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _add_approver_key_fd(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--approver-key-fd",
        type=int,
        metavar="FD",
        help=(
            "for embedding hosts: write the approver key as one JSON line to "
            "this inherited, writable descriptor (not a terminal) instead of "
            "saving it for `clauz3 login-url`"
        ),
    )


def _login_url(args: argparse.Namespace) -> int:
    from clauz3.approvals.login_links import (
        LoginLinkError,
        can_open_browser,
        login_url,
        open_in_browser,
    )

    # Refuse before reading the link: piped or captured output (an agent's
    # shell tool, a log) must never receive it.
    if args.print_link and not sys.stdout.isatty():
        print(
            "error: refusing to print the sign-in link: standard output is not "
            "a terminal. Run `clauz3 login-url` to open it in a browser.",
            file=sys.stderr,
        )
        return 2
    try:
        url = login_url(args.port)
    except LoginLinkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.print_link:
        print(url)
        return 0
    if not can_open_browser():
        print(
            "error: could not open a browser; run `clauz3 login-url --print` "
            "in a terminal nobody else can read",
            file=sys.stderr,
        )
        return 2
    if not open_in_browser(url):
        port = urlsplit(url).port
        print(
            f"error: the clauz3 server on port {port} did not issue a one-time "
            "sign-in ticket, so no browser was opened (the key is never put on "
            "a command line). It may be an older clauz3: restart it with this one.",
            file=sys.stderr,
        )
        return 2
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        return _run_program(args)
    finally:
        _finish_pending_consent()


def _finish_pending_consent() -> None:
    """Hand consent a program stopped waiting for to whoever outlives the run.

    Under the session bridge, the worker gives each unfinished flow to the
    bridge on its private progress channel and exits at once; the bridge
    keeps the callback open and stores the grant if the user finishes. Run
    from a plain terminal, nothing outlives the process, so it says how to
    finish connecting later instead of holding the terminal.
    """
    host = sys.modules.get("clauz3.auth.host")
    if host is None or not host.has_pending():
        return
    consent = sys.modules["clauz3.auth.consent"]
    if consent.inherited_callback() and proof_diagnostics.active():
        handoffs, finished = host.hand_off_pending()
        for handoff in handoffs:
            proof_diagnostics.phase(proof_diagnostics.CONSENT_PENDING, handoff=handoff)
        for service, outcome in finished:
            print(f"clauz3: {service} consent: {outcome}", file=sys.stderr)
        if handoffs:
            print(
                "clauz3: you can still finish consent in the browser; Clauz3 "
                "will save access when you do",
                file=sys.stderr,
            )
        return
    for flow in host.take_pending():
        flow.cancel()
        print(
            f"clauz3: {flow.spec.title} was not connected in time. Connect it on "
            "the Libraries page, or run: clauz3 credentials connect "
            f"{flow.spec.service} --scope {flow.scope}",
            file=sys.stderr,
        )


def _run_program(args: argparse.Namespace) -> int:
    effects: list[interp.Effect] = []
    try:
        source, source_name, import_roots = _read_run_program(
            program=args.program,
            import_roots=args.import_roots,
        )
        trusted_roots = list(args.trusted_roots)
        if not trusted_roots:
            trusted_roots = discover_trusted_roots(import_roots=import_roots)
        # connect and access_token resolve services only from these roots.
        from clauz3.auth.host import trust_roots

        trust_roots(trusted_roots)
        outcome = run_source(
            source,
            source_name=source_name,
            trusted_roots=trusted_roots,
            import_roots=import_roots,
            target=args.target,
            approval_timeout=args.approval_timeout,
            extra_allowed_imports=args.extra_allowed_imports,
            step_budget=args.step_budget,
            effect_log=effects,
        )
    except ProofDeadlineExceeded as exc:
        print(
            f"proof deadline: {exc}. This is a deadline, not a disproof; approval "
            "was not requested and the program did not execute.",
            file=sys.stderr,
        )
        return 2
    except RunProofError as exc:
        _print_proofs(exc.proofs)
        return 1
    except RunProgramError as exc:
        # A proved, approved program that raised at run time. Exit 1, the same
        # code the ``exec`` path produced for an uncaught Python exception --
        # not the exit 2 that means "this source should not have been run".
        # Some effects may already have fired; say which.
        _print_effects(effects)
        print(f"runtime error: {exc}", file=sys.stderr)
        return 1
    except ApprovalDeniedError as exc:
        print(f"approval: {exc.response.decision}", file=sys.stderr)
        if exc.response.feedback:
            print(f"feedback: {exc.response.feedback}", file=sys.stderr)
        return 3
    except ApprovalExpiredError as exc:
        # Its own exit code: the session supervisor reports it as the
        # approval_expired phase rather than as a refusal or a crash.
        print(f"approval expired: {exc}", file=sys.stderr)
        return APPROVAL_EXPIRED_EXIT
    except (
        ApprovalServiceError,
        LayoutError,
        ProverConfigError,
        RunConfigError,
        ReceiptError,
    ) as exc:
        # Usually raised before anything ran; a post-approval subset refusal
        # can follow effects that already fired, and then they are listed.
        if effects:
            _print_effects(effects)
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # A trusted layer raising propagates unchanged, after its own call was
        # recorded -- the effect that partly happened is in the list.
        if effects:
            _print_effects(effects)
        print(f"runtime error: {exc}", file=sys.stderr)
        _print_not_connected(exc)
        return 1

    _print_proofs(outcome.proofs)
    print(
        f"approval: {outcome.approval.decision} receipt={outcome.approval.receipt}",
    )
    print(f"executed: {args.target}")
    _print_effects(outcome.effects)
    return 0


def _print_not_connected(exc: Exception) -> None:
    """Report a missing service grant on the worker's private progress channel.

    The UI offers a Connect card only from the run record this builds, never
    from program output, which an approved program could forge. Only a
    trusted layer that asked :func:`clauz3.auth.access_token` raises this, so
    the module is loaded already whenever it applies.
    """
    host = sys.modules.get("clauz3.auth.host")
    if host is not None and isinstance(exc, host.NotConnectedError):
        proof_diagnostics.phase(
            proof_diagnostics.NOT_CONNECTED, not_connected=exc.to_dict()
        )


def _positive_int(text: str) -> int:
    """``argparse`` type for ``--step-budget``: an integer of at least 1.

    Checked at parse time, before stdin is read or approval requested; the
    same floor is enforced by ``run_source`` and ``interp.execute`` for
    library callers.

    >>> _positive_int("3")
    3
    >>> _positive_int("0")
    Traceback (most recent call last):
    ...
    argparse.ArgumentTypeError: must be at least 1
    """
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _print_effects(effects: Sequence[interp.Effect]) -> None:
    """Show the trusted calls the program actually made, in order.

    Every value here already crossed ``marshal_out``, so it is subset data and
    ``repr`` is safe.

    >>> _print_effects([("m.send", ("bob",), {"retry": False})])
    effects: 1
      m.send('bob', retry=False)
    """
    print(f"effects: {len(effects)}")
    for qualname, args, kwargs in effects:
        rendered = [repr(arg) for arg in args]
        rendered += [f"{key}={value!r}" for key, value in kwargs.items()]
        print(f"  {qualname}({', '.join(rendered)})")


def _tools(args: argparse.Namespace) -> int:
    import_roots = _default_import_roots(args.import_roots)
    trusted_roots = list(args.trusted_roots)
    if not trusted_roots:
        trusted_roots = discover_trusted_roots(import_roots=import_roots)
    if not trusted_roots:
        print("no trusted tools found")
        return 0

    for root in trusted_roots:
        for item in _iter_trusted_items(
            root, base=_listing_base(root, import_roots=import_roots)
        ):
            print(item)
    return 0


def _install(args: argparse.Namespace) -> int:
    into = global_library_root() if args.globally else (args.into or Path.cwd())
    try:
        results = install_library(
            args.source,
            into=into,
            generate_skills=args.skills,
            force=args.force,
            globally=args.globally,
        )
    except (InstallError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for result in results:
        for warning in result.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        for domain in result.domains:
            print(f"installed trusted layer: {result.dest_tools / domain}")
            if args.globally:
                print(f"select in a project: clauz3 install global:{domain}")
        for skill in result.skills:
            print(f"generated skill: {skill}")
    return 0


def _libraries(args: argparse.Namespace) -> int:
    try:
        project = Path.cwd()
        domains = installed_domains(project)
        records = library_records(
            project,
            " ".join(args.query),
            library_problems(project, domains),
            fetch=True,
            setup=project_setup_problems(project, domains),
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(records, indent=2) if args.json else format_libraries(records))
    return 0


def _test(args: argparse.Namespace) -> int:
    try:
        result = run_lib_tests(args.source, recipe=args.recipe)
    except LibTestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return result.returncode


def _config(args: argparse.Namespace) -> int:
    into = args.into or Path.cwd()
    try:
        result = configure_repo(into=into, force=args.force)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if result.created:
        print(f"wrote claude config: {result.path}")
    elif result.added:
        added = ", ".join(result.added)
        print(f"updated claude config: {result.path} (added: {added})")
    else:
        print(f"claude config already up to date: {result.path}")
    return 0


def _read_value(prompt: str, *, hidden: bool = True) -> str:
    """A value from a prompt on a terminal, else all of standard input."""
    if not sys.stdin.isatty():
        return sys.stdin.read()
    if not hidden:
        return input(prompt)
    # Imported lazily: a module-level import would pull getpass and termios
    # into the CLI's cold-start stdlib closure, which must match the
    # prover's (tests/test_layer_engine_bootstrap.py).
    import getpass

    return getpass.getpass(prompt)


def _credentials_set(args: argparse.Namespace) -> int:
    try:
        validate_credential_name(args.name)
        value = args.value
        if value is None:
            value = _read_value(f"Enter value for {args.name}: ")
        path = set_credential(args.name, value)
    except (CredentialError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("\ncancelled", file=sys.stderr)
        return 130
    print(f"saved credential {args.name} in {path}")
    return 0


def _credentials_list(args: argparse.Namespace) -> int:
    # Imported here: the CLI's cold start must not load the auth host.
    from clauz3.auth.host import connections

    try:
        records = library_records(Path.cwd())
        manifests = [m for record in records for m in record.get("manifests", [])]
        declared = [
            setting.name
            for manifest in manifests
            for setting in declared_settings(manifest)
            if setting.secret
        ]
        statuses = credential_statuses(declared)
        services = connections(manifests)
    except (CredentialError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({**statuses, "connections": services}, indent=2))
        return 0
    for service, connection in services.items():
        granted = ", ".join(connection["granted"])
        print(
            f"{service}: connected ({granted}; {connection['backend']})"
            if connection["connected"]
            else f"{service}: not connected"
        )
    if not statuses:
        if not services:
            print(f"no credentials configured ({credentials_path()})")
        return 0
    for name, info in statuses.items():
        if info["configured"]:
            state = f"configured ({info['source']})"
        elif info["source"] == "error":
            state = f"unknown: {info.get('error', 'credential store unreadable')}"
        else:
            state = "not configured"
        print(f"{name}: {state}")
    return 0


def _setting_manifests(project: Path) -> dict[str, dict[str, Any]]:
    """Every known library's manifest by name; an installed copy wins."""
    result: dict[str, dict[str, Any]] = {}
    for record in sorted(library_records(project), key=lambda r: r["installed"]):
        for manifest in record["manifests"]:
            result[manifest["name"]] = manifest
    return result


def _settings_list(args: argparse.Namespace) -> int:
    try:
        project = Path.cwd()
        manifests = _setting_manifests(project)
        installed = operator_domains(project).keys() & manifests.keys()
        if args.library:
            _require_installed(args.library, installed)
            chosen = [args.library]
        else:
            chosen = sorted(installed)
        statuses = library_statuses(
            {name: manifests[name] for name in chosen}, manifests.values()
        )
    except (CredentialError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(statuses, indent=2))
        return 0
    if not statuses:
        print("no installed library declares settings")
        return 0
    for library, entries in statuses.items():
        print(library)
        for status in entries:
            kind = ", ".join(
                [
                    *(["secret"] if status["secret"] else []),
                    "required" if status["required"] else "optional",
                ]
            )
            state: str = status["state"]
            if state == "set":
                shown = f" = {status['value']}" if "value" in status else ""
                state = f"set ({status['source']}){shown}"
            print(f"  {status['name']} [{kind}]: {state}")
            print(f"    {status['description']}")
            if problem := status.get("problem"):
                print(f"    {problem}")
    return 0


def _require_installed(library: str, installed: Collection[str]) -> None:
    if library not in installed:
        raise SettingError(
            f"library {library} is not installed in this project "
            f"(installed: {', '.join(sorted(installed)) or 'none'})"
        )


def _declared_setting(library: str, name: str) -> Setting:
    project = Path.cwd()
    manifests = _setting_manifests(project)
    _require_installed(library, operator_domains(project).keys() & manifests.keys())
    return declared_setting(manifests, library, name)


def _settings_set(args: argparse.Namespace) -> int:
    try:
        setting = _declared_setting(args.library, args.name)
        hint = " (hidden)" if setting.secret else ""
        value = _read_value(f"Value for {setting.name}{hint}: ", hidden=setting.secret)
        save_setting(setting, value)
    except (CredentialError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("\ncancelled", file=sys.stderr)
        return 130
    print(f"saved {args.library} setting {setting.name}")
    if os.environ.get(setting.name, "").strip():
        print(
            f"note: {setting.name} is also set in the environment, which "
            "takes precedence over the saved value"
        )
    return 0


def _settings_unset(args: argparse.Namespace) -> int:
    try:
        setting = _declared_setting(args.library, args.name)
        removed = clear_setting(setting)
    except (CredentialError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(
        f"removed {args.library} setting {setting.name}"
        if removed
        else f"{args.library} setting {setting.name} was not stored"
    )
    return 0


def _credentials_unset(args: argparse.Namespace) -> int:
    try:
        removed = delete_credential(args.name)
    except (CredentialError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if removed:
        print(f"removed credential {args.name}")
    else:
        print(f"credential {args.name} was not stored")
    return 0


def _credentials_connect(args: argparse.Namespace) -> int:
    from clauz3.auth.host import connect
    from clauz3.auth.oauth import OAuthError
    from clauz3.auth.spec import AuthError, installed_specs, specs_for
    from clauz3.auth.store import StoreError

    try:
        # Installed libraries, or the trusted roots named explicitly; never
        # the project's own cz3tools, which the agent can write.
        specs = (
            specs_for(args.trusted_roots)
            if args.trusted_roots
            else installed_specs(Path.cwd())
        )
        if args.service not in specs:
            raise AuthError(
                f"no installed library declares the service {args.service!r}; "
                "install it with clauz3 install, or name its --trusted-root"
            )
        status = connect(specs[args.service], args.scope)
    except (AuthError, OAuthError, StoreError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"{args.service}: {status}")
    return 0 if status == "connected" else 1


def _credentials_revoke(args: argparse.Namespace) -> int:
    from clauz3.auth.host import revoke
    from clauz3.auth.oauth import OAuthError
    from clauz3.auth.store import StoreError

    try:
        result = revoke(args.service)
    except (OAuthError, StoreError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not result.removed:
        print(f"{args.service} was not connected")
        return 0
    print(f"revoked {args.service}")
    if result.provider_error is not None:
        print(
            f"warning: the provider did not confirm revocation "
            f"({result.provider_error}); revoke access in its own settings too",
            file=sys.stderr,
        )
        return 1
    return 0


def _mock_approval_service(args: argparse.Namespace) -> int:
    try:
        config = load_mock_config(args.config)
        serve_mock_approval_service(config, host=args.host, port=args.port)
    except KeyboardInterrupt:
        return 130
    except (ApprovalServiceError, UnknownDecisionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _resolve_approval_token() -> str:
    """Bearer token for the approval service: from env, else freshly generated.

    The same ``CLAUZ3_APPROVAL_TOKEN`` is read client-side by
    ``submit_approval_request`` so an operator can point a runner at an
    auth-enabled service by exporting it in both environments.
    """

    return os.environ.get(APPROVAL_TOKEN_ENV) or secrets.token_urlsafe(32)


def _resolve_decision_token(auth_token: str) -> str:
    """Approver credential, distinct from the runner's submission token.

    Read from ``CLAUZ3_APPROVAL_DECISION_TOKEN`` or freshly generated. Only the
    person (or tool) that decides requests should hold it; ``clauz3 run`` never
    needs it.
    """

    token = os.environ.get(APPROVAL_DECISION_TOKEN_ENV) or secrets.token_urlsafe(32)
    if secrets.compare_digest(token.encode(), auth_token.encode()):
        raise ApprovalServiceError(
            f"{APPROVAL_DECISION_TOKEN_ENV} must differ from {APPROVAL_TOKEN_ENV}"
        )
    return token


def _approval_service(args: argparse.Namespace) -> int:
    try:
        policy = load_approval_policy(args.policy) if args.policy else None
        authorized_layers: tuple[ApprovedLayer, ...] = ()
        if args.trusted_roots or args.import_roots:
            authorized_layers = (
                ApprovedLayer(
                    trusted_roots=tuple(args.trusted_roots),
                    import_roots=tuple(_default_import_roots(args.import_roots)),
                ),
            )
        elif policy is not None:
            raise ApprovalAuthorizationError(
                "--policy requires operator-configured roots: supply "
                "--trusted-root and/or --import-root; the request cannot "
                "authorize its own layer"
            )
        auth_token = None if args.no_auth else _resolve_approval_token()
        decision_token = (
            None if auth_token is None else _resolve_decision_token(auth_token)
        )
        # Imported here: FastAPI is slow to import, and every proof worker
        # imports this module.
        from clauz3.approvals.service import serve_approval_service

        serve_approval_service(
            host=args.host,
            port=args.port,
            policy=policy,
            auth_token=auth_token,
            decision_token=decision_token,
            authorized_layers=authorized_layers,
            approver_key_fd=args.approver_key_fd,
            approver_token_generated=not os.environ.get(APPROVAL_DECISION_TOKEN_ENV),
        )
    except KeyboardInterrupt:
        return 130
    except (
        ApprovalServiceError,
        ApprovalPolicyError,
        ApprovalAuthorizationError,
        OSError,  # The port could not be bound, e.g. it is already in use.
        ValueError,  # An unusable --approver-key-fd.
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _approval_keygen(_args: argparse.Namespace) -> int:
    signing_key, verify_key = generate_keypair()
    # Two copy-pasteable assignments: the private signing key on the service,
    # the public verifying key on the runner. Keep the signing key secret.
    print("# approval service (signs receipts) — keep secret:")
    print(f"{SIGNING_KEY_ENV}={signing_key}")
    print("# runner (verifies receipts):")
    print(f"{VERIFY_KEY_ENV}={verify_key}")
    return 0


def _policy_check(args: argparse.Namespace) -> int:
    try:
        source, _source_name, import_roots = _read_run_program(
            program=args.program,
            import_roots=args.import_roots,
        )
        trusted_roots = list(args.trusted_roots)
        if not trusted_roots:
            trusted_roots = discover_trusted_roots(import_roots=import_roots)
        policy = load_approval_policy(args.policy)
        authorized_layer = ApprovedLayer(
            trusted_roots=tuple(trusted_roots),
            import_roots=tuple(import_roots),
        )
        request = {
            "program": source,
            "target": args.target,
            "trusted_roots": [str(path) for path in trusted_roots],
            "import_roots": [str(path) for path in import_roots],
            **({"asker": {"kind": args.asker}} if args.asker else {}),
        }
        decision = evaluate_policy(
            policy, request, authorized_layers=(authorized_layer,)
        )
    except (ApprovalPolicyError, ApprovalAuthorizationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    label = decision.decision if decision is not None else "ask"
    if decision is not None:
        print(f"{label}: {decision.rule} ({decision.reason or 'no reason'})")
    else:
        print(f"{label}: no rule matched; a human would decide")

    if args.expect is not None and label != args.expect:
        print(f"error: expected {args.expect}, got {label}", file=sys.stderr)
        return 1
    return 0


def _policy_compile(args: argparse.Namespace) -> int:
    if not args.rules.is_file():
        print(f"error: rules not found: {args.rules}", file=sys.stderr)
        return 2
    try:
        program = parse_rules(args.rules.read_text())
        loaded = read_fact_files(program, args.rules.parent)
        compiled = compile_program(program, loaded)
        # Check the output exactly as policy-check and the service would load it.
        policy = approval_policy_from_dict(compiled)
    except ApprovalPolicyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for facts in loaded:
        if not facts.rows:
            print(
                f"warning: facts {facts.source.relation} from "
                f"{facts.source.path!r} has no rows",
                file=sys.stderr,
            )
    for warning in policy.warnings():
        print(f"warning: {warning}", file=sys.stderr)
    kept = {rule.name.split("[")[0] for rule in policy.rules}
    for rule in program.decisions:
        if rule.name not in kept:
            print(
                f"warning: {rule.decision} {rule.name} has no solutions and "
                "compiles to nothing",
                file=sys.stderr,
            )
    print(json.dumps(compiled, indent=2))
    return 0


def _read_run_program(
    *,
    program: str | None,
    import_roots: list[Path],
) -> tuple[str, str, list[Path]]:
    roots = _default_import_roots(import_roots)
    if program is None or program == "-":
        return sys.stdin.read(), "<stdin>", roots

    path = Path(program)
    # Match prove_path: adding a root changes the selected layer's identity.
    # Explicit roots retain their order; only the default includes the entry.
    if not import_roots:
        roots = expand_import_roots([*roots, path.parent])
    return path.read_text(), str(path), roots


def _default_import_roots(import_roots: list[Path]) -> list[Path]:
    """Explicit roots literally, or the working directory with its ``.clauz3``."""
    if import_roots:
        return list(import_roots)
    return expand_import_roots([Path.cwd()])


def _print_proofs(results: list[ProofResult]) -> None:
    for result in results:
        proof = result.proof
        print(f"{result.name}: {proof.conclusion.value} {proof}")


def _lint(args: argparse.Namespace) -> int:
    try:
        violations = lint_paths(args.paths)
    except LintError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if violations:
        print(format_violations(violations))
    return 1 if violations else 0


#: How ``@contract`` may be spelled. Contracts are matched on source text; an
#: effect is decided by :func:`clauz3.decorators.is_trusted_effect`, the same
#: function the prover uses, so what this lists and what the prover treats as a
#: boundary cannot disagree --- a text match omitted an aliased ``@c.trusted``
#: and wrongly listed a bare ``@deal.has()``, which is not a boundary.
_CONTRACT_DECORATORS = frozenset({"contract", "clauz3.spec.contract"})


def _listing_base(root: Path, *, import_roots: list[Path]) -> Path:
    """The directory a ``clauz3 tools`` path is shown relative to.

    For a root under an import root's ``cz3tools/`` (or legacy ``tools/``)
    package that is ``cz3tools/`` itself, so the shown path is the import path:
    ``email/trusted/...`` is ``cz3tools.email.trusted`` and
    ``acme/lims/trusted/...`` is ``cz3tools.acme.lims.trusted``. A root outside
    every import root keeps the flat-layout display, relative to its
    grandparent.
    """
    resolved = root.resolve()
    for import_root in import_roots:
        for pkg in TOOLS_PACKAGES:
            tools = (Path(import_root) / pkg).resolve()
            if resolved.is_relative_to(tools):
                return tools
    return resolved.parent.parent


def _iter_trusted_items(root: Path, *, base: Path) -> list[str]:
    items: list[str] = []
    root = root.resolve()
    for path in sorted(root.rglob("*.py")):
        if path.name == "__init__.py":
            continue
        module = ast.parse(path.read_text(), filename=str(path))
        aliases = decorators_mod.import_aliases(module)
        for node in module.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            decorators = [
                _decorator_name(decorator) for decorator in node.decorator_list
            ]
            signature = _signature(node)
            rel_path = path.relative_to(base).as_posix()
            if decorators_mod.is_trusted_effect(node, aliases):
                items.append(f"effect {rel_path}:{node.name}{signature}")
            if any(name in _CONTRACT_DECORATORS for name in decorators):
                items.append(f"contract {rel_path}:{node.name}{signature}")
    return items


def _signature(node: ast.FunctionDef) -> str:
    args = ", ".join(arg.arg for arg in node.args.args)
    return f"({args})"


def _decorator_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _decorator_name(node.value)
        if base:
            return f"{base}.{node.attr}"
        return node.attr
    return ""
