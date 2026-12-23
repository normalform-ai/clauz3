import assert from "node:assert/strict";
import { test } from "node:test";
import "../../src/clauz3/sessions/web/workspace-edit.js";

const view = globalThis.clauz3WorkspaceEdit;
const allowed = globalThis.clauz3WorkspaceEditAllowed;
const docs = "https://normalform-ai.github.io/clauz3/reference/cli/#workspace-edit";
const providers = [
  { id: "claude", label: "Claude", workspaceEdit: { available: true, reason: "", docs } },
  { id: "pi", label: "Pi", workspaceEdit: { available: true, reason: "", docs } },
  {
    id: "codex",
    label: "Codex",
    workspaceEdit: { available: false, reason: "Codex has no exact tool allowlist yet.", docs },
  },
  {
    id: "agy",
    label: "Antigravity",
    workspaceEdit: { available: false, reason: "Not verified yet.", docs },
  },
];

test("a supported agent offers the control before the first message", () => {
  const result = view({ agent: "claude", providers, turn: 0, workspaceEdit: false });
  assert.equal(result.visible, true);
  assert.equal(result.disabled, false);
  assert.equal(result.unavailable, false);
  assert.equal(result.why, "");
  assert.equal(result.badge, "");
});

test("an unsupported agent shows the control greyed out with a docs link", () => {
  for (const agent of ["codex", "agy"]) {
    const result = view({ agent, providers, turn: 0 });
    assert.equal(result.visible, true, agent);
    assert.equal(result.disabled, true, agent);
    assert.equal(result.unavailable, true, agent);
    assert.match(result.why, /Why not for/);
    assert.equal(result.docs, docs);
    assert.match(result.title, agent === "codex" ? /tool allowlist/ : /Not verified/);
  }
});

test("the mode is fixed once the conversation has started", () => {
  const result = view({ agent: "pi", providers, turn: 2, workspaceEdit: true });
  assert.equal(result.disabled, true);
  assert.equal(result.unavailable, false);
  assert.match(result.title, /new conversation/);
});

test("the badge names the agent's editor and the protected paths", () => {
  assert.equal(
    view({ agent: "claude", providers, workspaceEdit: true }).badge,
    "Workspace edit · Read/Edit/Write inside the project; protected paths blocked",
  );
  assert.match(view({ agent: "pi", providers, workspaceEdit: true }).badge, /read_file\/write_file\/edit_file/);
});

test("without a provider list the control is hidden", () => {
  assert.equal(view({ agent: "claude" }).visible, false);
});

test("switching agents keeps workspace edit only where it is supported", () => {
  assert.equal(allowed({ providers }, "pi"), true);
  assert.equal(allowed({ providers }, "codex"), false);
  assert.equal(allowed({ providers }, "unknown"), false);
});

test("a refused New puts the switch back to the conversation's tier", () => {
  const after = globalThis.clauz3WorkspaceEditAfterNotice;
  assert.equal(after({ workspaceEdit: false }), false);
  assert.equal(after({ workspaceEdit: true }), true);
  assert.equal(after({}), false);
});

test("New leaves an unavailable tier behind instead of dead-ending", () => {
  const forNew = globalThis.clauz3WorkspaceEditForNew;
  assert.equal(forNew({ agent: "claude", providers, workspaceEdit: true }), true);
  assert.equal(forNew({ agent: "claude", providers, workspaceEdit: false }), false);
  // A conversation stranded in the tier where it is not offered: New is plain.
  assert.equal(forNew({ agent: "codex", providers, workspaceEdit: true }), false);
  assert.equal(forNew({ agent: "claude", providers: [], workspaceEdit: true }), false);
});
