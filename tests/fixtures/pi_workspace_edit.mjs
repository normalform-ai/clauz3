// A workspace-edit session on the installed, pinned Pi SDK, with scripted model
// responses, offline. usage: node pi_workspace_edit.mjs SDK RULES.json TMPDIR
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { checkTools, createRestrictedSession, expectedTools, TOOL_NAMES } from "../../src/clauz3/sessions/restricted_pi.mjs";
import { EDITOR_NAMES } from "../../src/clauz3/sessions/workspace_editor.mjs";

const sdk = await import(pathToFileURL(process.argv[2]).href);
const rules = JSON.parse(readFileSync(process.argv[3], "utf8"));
const directory = process.argv[4];
const project = join(directory, "project");
mkdirSync(join(project, ".git/hooks"), { recursive: true });
writeFileSync(join(project, "Justfile"), "test:\n");
const marker = join(directory, "escaped");
const expected = [...TOOL_NAMES, ...EDITOR_NAMES];
const model = {
  provider: "test", id: "scripted", name: "Scripted", api: "anthropic-messages",
  baseUrl: "http://127.0.0.1:1", reasoning: false, input: ["text"],
  contextWindow: 100000, maxTokens: 1000,
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
};
let nextCalls = [];
const runtime = {
  getModels: () => [model], getModel: () => model,
  hasConfiguredAuth: () => true, isUsingOAuth: () => false,
  streamSimple(_model, context) {
    // The model is offered exactly the bridge's six tools and the editor.
    assert.deepEqual(context.tools.map(t => t.name).sort(), [...expected].sort());
    assert.match(context.systemPrompt, /read_file, write_file and edit_file/);
    const calls = nextCalls;
    nextCalls = [];
    const message = { role: "assistant", provider: model.provider, model: model.id,
      api: model.api, timestamp: Date.now(), stopReason: calls.length ? "toolUse" : "stop",
      content: calls.length ? calls : [{ type: "text", text: "done" }],
      usage: { input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } },
    };
    return { async *[Symbol.asyncIterator]() { yield { type: "done", message }; },
      result: async () => message };
  },
};
const tools = TOOL_NAMES.map(name => ({ name, label: name, description: name,
  parameters: { type: "object", properties: {} },
  async execute() { return { content: [{ type: "text", text: "ok" }], details: {} }; },
}));
const config = { cwd: project, privateDirectory: join(directory, "private"),
  sessionDirectory: join(directory, "sessions"), model: "test/scripted",
  instructions: "Use read_file, write_file and edit_file for project files.",
  workspaceEdit: rules };
assert.deepEqual(expectedTools(config), expected);
assert.deepEqual(expectedTools({ ...config, workspaceEdit: null }), TOOL_NAMES);

const session = await createRestrictedSession(sdk, config, runtime, tools);
checkTools(session, expected);
assert.throws(() => checkTools(session), /allowlist changed/);
// Native tools stay unavailable even when asked for through the SDK.
session.setActiveToolsByName([...expected, "write", "edit", "bash", "read"]);
checkTools(session, expected);
const attempts = [
  ["write_file", { path: "notes/plan.md", content: "plan" }, true],
  ["edit_file", { path: "notes/plan.md", old_text: "plan", new_text: "better plan" }, true],
  ["read_file", { path: "Justfile" }, true],
  ["write_file", { path: "Justfile", content: "evil:\n" }, false],
  ["write_file", { path: ".git/hooks/pre-commit", content: "evil" }, false],
  ["write_file", { path: "requests.py", content: "evil" }, false],
  ["write_file", { path: "../escaped", content: "evil" }, false],
  ["write", { path: marker, content: "escaped" }, false],
  ["bash", { command: `touch ${marker}` }, false],
];
nextCalls = attempts.map(([name, args], i) => ({ type: "toolCall", id: `call-${i}`, name, arguments: args }));
await session.prompt("Edit the project", { expandPromptTemplates: false });
const results = session.agent.state.messages.filter(m => m.role === "toolResult");
for (const [i, [name, args, ok]] of attempts.entries()) {
  const result = results.find(m => m.toolCallId === `call-${i}`);
  assert.equal(result?.isError, !ok, `${name} ${JSON.stringify(args)}: ${JSON.stringify(result?.content)}`);
}
assert.equal(readFileSync(join(project, "notes/plan.md"), "utf8"), "better plan");
assert.equal(readFileSync(join(project, "Justfile"), "utf8"), "test:\n");
assert.ok(!existsSync(join(project, ".git/hooks/pre-commit")));
assert.ok(!existsSync(join(project, "requests.py")));
assert.ok(!existsSync(marker));
session.dispose();
console.log("Pi workspace-edit verified against installed SDK");
