"""Optional coding-agent runtimes. No provider SDK is imported by Clauz3."""

import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

PI_VERSION = "0.82.1"


def pi_sdk(executable: str) -> Path:
    """Inspect the installed package without executing its startup configuration."""
    entry = Path(executable).resolve()
    root = entry.parent.parent
    try:
        package = json.loads((root / "package.json").read_text())
        valid = (
            package.get("name") == "@earendil-works/pi-coding-agent"
            and package.get("version") == PI_VERSION
            and entry == root / "dist/cli.js"
            and (root / "dist/index.js").is_file()
            and shutil.which("node") is not None
        )
    except (OSError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise ValueError(
            "Restricted Pi requires the npm runtime "
            f"@earendil-works/pi-coding-agent@{PI_VERSION} "
            "and Node.js. Install that version or explicitly use --unrestricted."
        )
    return root / "dist/index.js"


def check_runtime(name: str, command: list[str], unrestricted: bool) -> None:
    if name == "pi" and not unrestricted:
        pi_sdk(command[-1])


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    executable: str
    args: tuple[str, ...]
    install: str
    restricted: bool = False


PROVIDERS = {
    p.name: p
    for p in (
        Provider(
            "claude",
            "Claude",
            "claude-agent-acp",
            (),
            "npm install -g @agentclientprotocol/claude-agent-acp@0.89.1",
            True,
        ),
        Provider(
            "codex",
            "Codex",
            "codex-acp",
            (),
            "npm install -g @agentclientprotocol/codex-acp@2.2.2",
        ),
        Provider(
            "agy",
            "Antigravity",
            "agy",
            (),
            "install Antigravity CLI from https://antigravity.google/download",
        ),
        Provider(
            "opencode", "OpenCode", "opencode", ("acp",), "npm install -g opencode-ai"
        ),
        Provider(
            "pi",
            "Pi",
            "pi",
            (),
            f"npm install -g @earendil-works/pi-coding-agent@{PI_VERSION}",
            True,
        ),
    )
}


def provider(name: str) -> Provider:
    try:
        return PROVIDERS[name]
    except (KeyError, TypeError):
        raise ValueError(
            f"unsupported agent: {name}; choose {', '.join(PROVIDERS)}"
        ) from None


def check_mode(name: str, unrestricted: bool, *, browser_ui: bool = False) -> None:
    if name == "claude" and unrestricted and browser_ui:
        raise ValueError(
            "Claude browser sessions do not support --unrestricted. "
            "Restart without that flag, or use clauz3 start claude --unrestricted "
            "for native terminal tools."
        )
    if not provider(name).restricted and not unrestricted:
        raise ValueError(
            f"{provider(name).label} confinement is not yet verified. "
            "Use --unrestricted to opt into native tools that can bypass "
            "Clauz3 proofs and approval, or choose claude or pi for restricted mode."
        )


def command(name: str) -> list[str]:
    selected = provider(name)
    executable = shutil.which(selected.executable)
    if executable is None:
        raise ValueError(f"{selected.executable} is not on PATH; {selected.install}")
    if name in {"agy", "pi"}:
        return [
            sys.executable,
            "-P",
            "-m",
            "clauz3.sessions.native_adapter",
            name,
            executable,
        ]
    return [executable, *selected.args]


# Agents whose workspace-edit tier is implemented; anything else is refused,
# so a new provider is never offered the tier by omission.
WORKSPACE_EDIT_AGENTS = ("claude", "pi")
WORKSPACE_EDIT_DOCS = (
    "https://normalform-ai.github.io/clauz3/reference/cli/#workspace-edit"
)
# Why an agent has no workspace-edit tier yet (docs/todos/workspace-edit.md).
WORKSPACE_EDIT_UNSUPPORTED = {
    "codex": "Codex has no exact tool allowlist or tool attestation yet, so its "
    "editor cannot be confined to the project.",
    "agy": "Antigravity's confinement has not been verified yet (it needs a "
    "signed-in check of its tool list and deny rules).",
    "opencode": "OpenCode's tool surface has not been confined.",
}


def workspace_edit_support(
    name: str, unrestricted: bool, *, server: bool = True
) -> dict[str, object]:
    """Whether a new conversation with ``name`` may use workspace edit, and why not.

    >>> workspace_edit_support("claude", False)["available"]
    True
    >>> workspace_edit_support("codex", False)["reason"][:5]
    'Codex'
    >>> workspace_edit_support("pi", True)["available"]
    False
    >>> workspace_edit_support("future-agent", False)["available"]
    False
    """
    reason = (
        ""
        if name in WORKSPACE_EDIT_AGENTS
        else WORKSPACE_EDIT_UNSUPPORTED.get(
            name, "Workspace edit is not implemented for this agent."
        )
    )
    if not reason and unrestricted:
        reason = (
            "This workspace runs with --unrestricted; workspace edit is a "
            "confined tier. Restart without --unrestricted to use it."
        )
    if not reason and not server:
        reason = (
            "This workspace was not started with workspace edit. Restart it "
            "with `clauz3 ui --workspace-edit` in this project, so every "
            "conversation's runs are checked against protected paths."
        )
    return {"available": not reason, "reason": reason, "docs": WORKSPACE_EDIT_DOCS}


def check_workspace_edit(name: str, unrestricted: bool, *, server: bool = True) -> None:
    support = workspace_edit_support(name, unrestricted, server=server)
    if not support["available"]:
        raise ValueError(f"Workspace edit is unavailable: {support['reason']}")


def inventory(unrestricted: bool, *, server: bool = True) -> list[dict[str, object]]:
    return [
        {
            "id": p.name,
            "label": p.label,
            "available": shutil.which(p.executable) is not None,
            "enabled": (unrestricted or p.restricted)
            and not (p.name == "claude" and unrestricted),
            "modeHint": "restart without --unrestricted"
            if p.name == "claude" and unrestricted
            else "requires --unrestricted"
            if not p.restricted and not unrestricted
            else "",
            "install": p.install,
            "workspaceEdit": workspace_edit_support(
                p.name, unrestricted, server=server
            ),
        }
        for p in PROVIDERS.values()
    ]
