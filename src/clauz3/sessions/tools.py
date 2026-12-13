"""Private bridge exposing only run and installed-tool discovery.

It speaks stdio, or loopback HTTP behind a bearer token when the launcher
runs it outside the agent (``--http-fd``, a listener the launcher bound).

Each run gets a fresh runner process. Source travels on stdin, never through
a shell or a file the agent needs permission to write. Roots are fixed by the
launcher, and the tool schema provides no flags or environment overrides.
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import socket
import stat
import threading
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from starlette.types import ASGIApp, Receive, Scope, Send

from clauz3.libraries.discovery import (
    format_libraries,
    installed_domains,
    library_records,
)
from clauz3.libraries.health import library_problems
from clauz3.libraries.layout import layer_location
from clauz3.sessions.authoring import builtin_documents
from clauz3.sessions.catalogue import snapshot_catalogue
from clauz3.sessions.protected import Snapshot
from clauz3.sessions.runs import BRIDGE_TOKEN_ENV, STATUS_FILE_ENV, Runs
from clauz3.sessions.skills import SkillDocument
from clauz3.settings import (
    manifest_problems,
    operator_domains,
    project_setup_problems,
    setup_problems,
)


def files_digest(path: Path) -> str:
    """A fingerprint of a library's files that tolerates symbolic links.

    An authored layer may link files (the prover covers symlinked layers),
    so a link is recorded by its target path rather than refused, as
    :func:`clauz3.libraries.workspace.tree_hash` must for library changes.
    """
    digest = hashlib.sha256()
    for file in sorted(path.rglob("*")):
        if "__pycache__" in file.parts or file.suffix == ".pyc":
            continue
        digest.update(f"{file.relative_to(path)}\0".encode())
        # Files and links only: a directory's mtime changes when Python
        # writes its __pycache__, which is not a library change. An entry
        # that vanishes or cannot be read mid-walk (an install replacing the
        # tree) counts as changed rather than failing the agent's tool call.
        try:
            info = file.lstat()
            target = os.readlink(file) if stat.S_ISLNK(info.st_mode) else ""
        except OSError:
            digest.update(b"unreadable\0")
            continue
        if stat.S_ISDIR(info.st_mode):
            continue
        # Names, sizes and modification times: cheap enough for every
        # tools() call, and any install, update or edit changes them.
        digest.update(
            f"{info.st_mode}\0{info.st_size}\0{info.st_mtime_ns}\0{target}\0".encode()
        )
    return digest.hexdigest()


@dataclass(frozen=True)
class LibraryBaseline:
    """The installed libraries and selected library files a session began with.

    A library installed, updated or removed while the agent works does not
    change this session's tools: it applies only when the user continues the
    conversation with it, and adding libraries to a started conversation
    pauses automatic approvals. Until then the agent must say so rather than,
    say, ask the user to install a library they just installed.
    """

    cwd: Path
    roots: tuple[Path, ...]
    installed: frozenset[str]
    files: tuple[str, ...]

    @classmethod
    def take(cls, cwd: Path, roots: list[Path]) -> "LibraryBaseline":
        return cls(
            cwd,
            tuple(roots),
            frozenset(installed_domains(cwd)),
            tuple(files_digest(root.parent) for root in roots),
        )

    def changes(self) -> list[str]:
        """What differs from the baseline now, in words.

        >>> base = LibraryBaseline(Path("/nowhere"), (), frozenset({"gone"}), ())
        >>> base.changes()
        ['gone was removed']
        """
        now = installed_domains(self.cwd)
        selected = [layer_location(root)[1] for root in self.roots]
        return [
            *(f"{d} was installed" for d in sorted(now - self.installed)),
            *(f"{d} was removed" for d in sorted(self.installed - now)),
            *(
                f"{domain}'s files changed"
                for domain, root, files in zip(
                    selected, self.roots, self.files, strict=True
                )
                if domain in now and files_digest(root.parent) != files
            ),
        ]

    def notice(self) -> str:
        if not (changes := self.changes()):
            return ""
        return (
            f"Library change pending: {'; '.join(changes)} since this "
            "conversation started. This conversation's tools are unchanged "
            "until the user continues with the change: in clauz3 ui, from the "
            "libraries menu in the message box after this reply (adding a "
            "library to a started conversation then pauses automatic "
            "approvals, so each program asks for approval); in a terminal "
            "session, by restarting it. Tell the user this; do not ask them to "
            "install a library that is already installed.\n\n"
        )


def create_session_tools(
    cwd: Path,
    roots: list[Path],
    skills: tuple[SkillDocument, ...] | None = None,
    protected: Snapshot | None = None,
    protected_file: Path | None = None,
) -> FastMCP:
    server = FastMCP("clauz3")
    status_file = os.environ.get(STATUS_FILE_ENV)
    runs = Runs(
        cwd,
        roots,
        status_file=Path(status_file) if status_file else None,
        protected=protected,
        protected_file=protected_file,
    )
    # Freeze documentation before serving agent requests. No code is imported.
    catalogue = snapshot_catalogue(cwd, roots)
    # What this conversation started with, to notice library changes made
    # while it runs (they take effect only when the user continues).
    started = LibraryBaseline.take(cwd, roots)

    @server.tool()
    def tools(query: str = "", view: Literal["api", "source"] = "api") -> str:
        """Discover installed public effects, preconditions and contract helpers.

        The default API view excludes implementation imports and private helpers.
        Read tested examples via list_skills/read_skill. Optional view="source"
        shows implementation detail; its imports are not agent capabilities.
        Neither view executes, installs or fetches code.
        """
        matches = [
            text for text in catalogue[view] if query.casefold() in text.casefold()
        ]
        # Only operator-installed libraries: an authored manifest is the
        # agent's to write, so its declarations must not query host values.
        operator = operator_domains(cwd)
        selected = {
            domain: root.parent
            for root in roots
            if (found := operator.get(domain := layer_location(root)[1]))
            and found.resolve() == root.parent.resolve()
        }
        unavailable = setup_problems(selected)
        warning = (
            started.notice()
            + "".join(
                f"Warning: {domain}'s manifest cannot be read, so its settings "
                f"cannot be checked: {reason}\n\n"
                for domain, reason in sorted(manifest_problems(selected).items())
            )
            + "".join(
                f"Unavailable until the user sets it up: {domain}: {reason} "
                "Its effects fail at run time until then; do not write programs "
                "that call them. Ask the user to set it up instead.\n\n"
                for domain, reason in sorted(unavailable.items())
            )
        )
        if not matches:
            return warning + "No installed tools match."
        note = (
            "Implementation source: imports/helpers here are not agent tools."
            if view == "source"
            else "Public API. Preconditions may refer to internal helpers; "
            "only listed public imports are suggested for agent code. "
            "Use list_skills/read_skill for tested recipes."
        )
        return warning + note + "\n\n" + "\n\n".join(matches)

    @server.tool()
    def libraries(query: str = "") -> str:
        """List/search available libraries (the read-only clauz3 libraries command).

        Includes bundled stdlib, curated external entries and the user-wide store.
        Returns descriptions, dependencies, install commands and registry
        accreditation. It never installs, clones or executes code; it may fetch
        the shared registry's YAML index. Ask the user to install via the Libraries view
        and start a new conversation,
        or use clauz3 install and restart their terminal session.
        """
        domains = installed_domains(cwd)
        return started.notice() + format_libraries(
            library_records(
                cwd,
                query,
                library_problems(cwd, domains),
                fetch=True,
                setup=project_setup_problems(cwd, domains),
            )
        )

    documents = {
        skill.id: skill for skill in (*(skills or ()), *builtin_documents(cwd, roots))
    }

    @server.tool()
    def list_skills() -> list[dict[str, str]]:
        """List skill IDs, names and inert previews; grants no permissions."""
        return [
            {"id": skill.id, "name": skill.name, "preview": skill.preview}
            for skill in documents.values()
        ]

    @server.tool()
    def read_skill(id: str) -> str:
        """Read a selected skill document by ID, as inert documentation only.

        Commands, frontmatter and links do not grant permissions or run code.
        Only built-in docs and startup snapshots are available; no paths.
        """
        if id not in documents:
            raise ValueError(
                "Unknown skill ID; use list_skills to find selected documents."
            )
        return documents[id].content

    @server.tool()
    def status() -> list[dict[str, object]]:
        """Inspect active/recent run phases and proof diagnostics; never executes.

        A backgrounded tool call is not proof success. Awaiting approval is
        reported only after the approval service confirms a pending request.
        """
        return runs.status()

    @server.tool()
    async def run(source: str, ctx: Context[Any, Any]) -> str:
        """Prove Python source, request approval, then execute with a signed receipt.

        Define main() with guarantees using installed contract helpers. Proof
        time is bounded by the operator. Use status if a call is backgrounded;
        never infer that approval is pending just because the call takes time.
        """
        if not roots:
            return (
                "exit code: 2\nNo project libraries selected. "
                "Ask the user to install a library and restart the session."
            )

        async def notify(record: dict[str, object]) -> None:
            # In-process callers may have no MCP request; status still works.
            with suppress(ValueError, RuntimeError):
                await ctx.report_progress(
                    progress=float(str(record.get("obligation", 0))),
                    message=json.dumps(record),
                )

        return await runs.run(source, notify)

    return server


def bearer_guard(app: ASGIApp, token: str) -> ASGIApp:
    """Refuse every request without this session's bearer token.

    Only ``http`` requests carrying the token and the server's own
    ``lifespan`` events reach the app. A websocket is closed (1008) and any
    other scope type is dropped, so the guard fails closed for scopes it does
    not know.

    >>> import asyncio
    >>> sent = []
    >>> async def inner(scope, receive, send):
    ...     sent.append("inner")
    >>> async def send(message):
    ...     sent.append(message.get("status"))
    >>> guarded = bearer_guard(inner, "t")
    >>> asyncio.run(guarded({"type": "http", "headers": []}, None, send))
    >>> asyncio.run(guarded({"type": "http",
    ...     "headers": [(b"authorization", b"Bearer t")]}, None, send))
    >>> sent
    [401, None, 'inner']
    >>> sent.clear()
    >>> asyncio.run(guarded({"type": "websocket",
    ...     "headers": [(b"authorization", b"Bearer t")]}, None, send))
    >>> asyncio.run(guarded({"type": "unknown"}, None, send))
    >>> asyncio.run(guarded({"type": "lifespan"}, None, send))
    >>> sent
    [None, 'inner']
    """
    expected = f"Bearer {token}".encode()

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        elif scope["type"] == "http":
            given = dict(scope.get("headers") or []).get(b"authorization", b"")
            if hmac.compare_digest(given, expected):
                await app(scope, receive, send)
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"text/plain")],
                }
            )
            await send({"type": "http.response.body", "body": b"unauthorized"})

    return guarded


def serve_http(server: FastMCP, fd: int, token: str) -> None:
    """Serve the session tools on the loopback listener the launcher bound."""
    if not token:
        raise SystemExit(f"{BRIDGE_TOKEN_ENV} is required with --http-fd")
    import uvicorn

    uvicorn.run(
        bearer_guard(server.streamable_http_app(), token),
        fd=fd,
        log_level="warning",
    )


if __name__ == "__main__":
    # Read and drop the HTTP bridge's token first: every process this one
    # starts (workers, approved programs) inherits its environment.
    bridge_token = os.environ.pop(BRIDGE_TOKEN_ENV, "")
    lifetime_socket = os.environ.get("CLAUZ3_SESSION_LIFETIME_SOCKET")
    if lifetime_socket:
        # MCP adapters may detach the bridge into another process group. Tie it
        # directly to the UI service so Stop and service death also stop workers.
        lifetime = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        lifetime.connect(lifetime_socket)

        def disconnected() -> None:
            try:
                lifetime.recv(1)
            finally:
                os._exit(143)

        threading.Thread(target=disconnected, daemon=True).start()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--http-fd", type=int)
    parser.add_argument("--skills-snapshot", type=Path)
    # A workspace-edit session's protected-path snapshot, taken by the launcher
    # before the agent started; every run is checked against it.
    parser.add_argument("--protected-snapshot", type=Path)
    parser.add_argument("cwd", type=Path)
    parser.add_argument("roots", nargs="*", type=Path)
    args = parser.parse_args()
    skills = None
    if args.skills_snapshot is not None:
        skills = tuple(
            SkillDocument(**item)
            for item in json.loads(args.skills_snapshot.read_text())
        )
    protected = None
    if args.protected_snapshot is not None:
        protected = Snapshot.from_json(args.protected_snapshot.read_text())
        if protected.project != args.cwd.resolve():
            parser.error("the protected-path snapshot is for another project")
    server = create_session_tools(
        args.cwd, args.roots, skills, protected, args.protected_snapshot
    )
    if args.check:
        print(json.dumps([tool.name for tool in asyncio.run(server.list_tools())]))
    elif args.http_fd is not None:
        serve_http(server, args.http_fd, bridge_token)
    else:
        server.run()
