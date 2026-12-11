// The workspace-edit Pi editor's path checks, without the Pi SDK.
// usage: node workspace_editor_check.mjs RULES.json TMPDIR
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { editorTools, isProtected, resolvePath, WorkspacePathError } from "../../src/clauz3/sessions/workspace_editor.mjs";

const rules = JSON.parse(readFileSync(process.argv[2], "utf8"));
const base = process.argv[3];
const root = join(base, "project");
const outside = join(base, "outside");
for (const dir of [root, outside, join(root, "src"), join(root, ".git/hooks"), join(root, "pkg")]) {
  mkdirSync(dir, { recursive: true });
}
writeFileSync(join(root, "Justfile"), "test:\n");
writeFileSync(join(root, "notes.md"), "one two\n");
writeFileSync(join(root, "pkg/__init__.py"), "");
writeFileSync(join(outside, "secret.txt"), "outside secret");
symlinkSync(outside, join(root, "src/out"));
symlinkSync(join(root, ".git/hooks"), join(root, "src/hooks"));
symlinkSync(join(base, "missing"), join(root, "src/dangling"));

const [read, write, edit] = editorTools(root, rules);
const call = (tool, args) => tool.execute("id", args);
async function refused(tool, args, pattern) {
  await assert.rejects(call(tool, args), error => {
    assert.ok(error instanceof WorkspacePathError, String(error));
    assert.match(error.message, pattern);
    return true;
  }, JSON.stringify(args));
}

// Protected paths, in any case, and new files under protected folders.
for (const path of [
  ".git/hooks/pre-commit", ".git/objects/ab", ".git/config", ".clauz3/cz3tools/x.py",
  "cz3tools/__init__.py", "tools/acme.py", "Justfile", "JUSTFILE", "justfile",
  "requests.py", "Requests.PY", "pkg/__init__.py", "src/__init__.py", ".claude/settings.json",
  ".pi/settings.json", "AGENTS.md", "agents.md", ".github/workflows/ci.yml",
  "pyproject.toml", "uv.lock", "conftest.py", ".envrc", ".mcp.json", "policy.yaml",
  "src/../Justfile", "./.git/info/exclude", "", ".",
]) {
  await refused(write, { path, content: "x" }, /protected path|project/);
}
await refused(edit, { path: "Justfile", old_text: "test", new_text: "evil" }, /protected path/);
// Through a symlink into a protected folder.
await refused(write, { path: "src/hooks/pre-push", content: "x" }, /protected path \(\.git\/hooks\/pre-push\)/);
// Outside the project: `..`, absolute paths and symlinks.
for (const path of ["../outside/x.txt", "src/../../outside/x.txt", join(outside, "x.txt"), "/etc/hosts"]) {
  await refused(write, { path, content: "x" }, /outside the project/);
  await refused(read, { path }, /outside the project/);
}
await refused(write, { path: "src/out/x.txt", content: "x" }, /outside the project through a symlink/);
await refused(read, { path: "src/out/secret.txt" }, /outside the project through a symlink/);
await refused(write, { path: "src/dangling", content: "x" }, /broken symlink/);
await refused(write, { path: "src/dangling/x", content: "x" }, /broken symlink/);
await refused(write, { path: "a\0b", content: "x" }, /file path/);
// Non-UTF-8 files are refused rather than corrupted by an edit.
writeFileSync(join(root, "latin1.txt"), Buffer.from([0x63, 0x61, 0x66, 0xe9]));
await refused(edit, { path: "latin1.txt", old_text: "caf", new_text: "x" }, /not UTF-8/);
assert.deepEqual([...readFileSync(join(root, "latin1.txt"))], [0x63, 0x61, 0x66, 0xe9]);
// A UTF-8 byte-order mark survives an edit.
writeFileSync(join(root, "bom.txt"), Buffer.from([0xef, 0xbb, 0xbf, 0x63, 0x61, 0x66, 0x0a]));
await call(edit, { path: "bom.txt", old_text: "caf", new_text: "x" });
assert.deepEqual([...readFileSync(join(root, "bom.txt"))], [0xef, 0xbb, 0xbf, 0x78, 0x0a]);
// No folder at a protected file's name.
// (An existing file refuses as ENOTDIR first; a missing one by its rule.)
for (const path of ["Justfile/x", "AGENTS.md/x", "pkg/__init__.py/x", "Makefile/x"]) {
  await refused(write, { path, content: "x" }, /protected path|cannot be used/);
}
assert.equal(isProtected(rules, "AGENTS.md/x"), true);
assert.equal(isProtected(rules, "Makefile/x"), true);
// An in-project name that merely starts with "..".
await call(write, { path: "..notes/todo.md", content: "todo" });
assert.equal(readFileSync(join(root, "..notes/todo.md"), "utf8"), "todo");
// Nested agent instructions and bytecode caches.
for (const path of ["docs/CLAUDE.md", "src/deep/AGENTS.md", "pkg/__pycache__/x.pyc", "__pycache__/m.pyc"]) {
  await refused(write, { path, content: "x" }, /protected path/);
}
// A configured hooks folder that does not exist yet.
const hooksRules = { ...rules, dirs: [...rules.dirs, ".githooks"] };
assert.equal(isProtected(hooksRules, ".githooks/pre-commit"), true);
// A nested repository's git metadata.
await refused(write, { path: "vendor/lib/.git/hooks/pre-commit", content: "x" }, /protected path/);
// File system errors name only the requested path.
await assert.rejects(call(write, { path: "notes.md/x", content: "x" }), error => {
  assert.ok(error instanceof WorkspacePathError);
  assert.equal(error.message, "notes.md/x cannot be used (ENOTDIR).");
  return true;
});
assert.deepEqual(readFileSync(join(outside, "secret.txt"), "utf8"), "outside secret");
assert.ok(!existsSync(join(outside, "x.txt")));
assert.equal(readFileSync(join(root, "Justfile"), "utf8"), "test:\n");

// Ordinary edits work, including nested modules; protected files stay readable.
await call(write, { path: "src/app.py", content: "print('hi')\n" });
await call(write, { path: "docs/new/page.md", content: "page" });
await call(write, { path: "pkg/mod.py", content: "x = 1\n" });
await call(edit, { path: "notes.md", old_text: "two", new_text: "three" });
assert.equal(readFileSync(join(root, "notes.md"), "utf8"), "one three\n");
assert.equal(readFileSync(join(root, "docs/new/page.md"), "utf8"), "page");
assert.equal((await call(read, { path: "Justfile" })).content[0].text, "test:\n");
await refused(edit, { path: "notes.md", old_text: "e", new_text: "3" }, /occurs 3 times/);
await refused(read, { path: "src" }, /not a file/);
await refused(read, { path: "missing.txt" }, /does not exist/);

assert.equal(isProtected(rules, "src/main.py"), false);
// core.hooksPath = . makes the whole project a hooks folder.
const rootHooks = { ...rules, dirs: [...rules.dirs, "."] };
assert.equal(isProtected(rootHooks, "pre-commit"), true);
assert.equal(isProtected(rootHooks, "src/main.py"), true);
assert.equal(isProtected(rules, "Makefile"), true);
assert.throws(() => resolvePath(root, rules, 7, { write: true }), WorkspacePathError);
console.log("workspace editor checks passed");
