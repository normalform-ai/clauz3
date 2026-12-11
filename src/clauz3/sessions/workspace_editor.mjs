// Clauz3-owned file editor for workspace-edit Pi sessions.
//
// Pi's native read/edit/write tools do not confine paths, so a workspace-edit
// Pi session gets these instead. Every path is resolved against the real
// project folder; a path outside it (by `..`, an absolute path or a symlink)
// or on a protected path is refused before anything is read or written. The
// rules come from clauz3.sessions.protected.editor_rules; the bridge's
// snapshot check is the backstop that does not rely on this file.
import {
  existsSync, lstatSync, mkdirSync, readFileSync, realpathSync, statSync, writeFileSync,
} from "node:fs";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

export const EDITOR_NAMES = ["read_file", "write_file", "edit_file"];
const MAX_BYTES = 1024 * 1024;

export class WorkspacePathError extends Error {}

function inside(root, path) {
  const rel = relative(root, path);
  return rel === "" || (rel !== ".." && !rel.startsWith(".." + sep) && !isAbsolute(rel));
}

// Whether a project-relative path (any case) is protected for writing: the
// path itself, or any folder on the way to it (no folder may be created at
// a protected file's name).
export function isProtected(rules, rel) {
  const parts = rel.split(sep).join("/").split("/");
  for (let n = 1; n <= parts.length; n++) {
    if (isProtectedPath(rules, parts.slice(0, n).join("/"))) return true;
  }
  return false;
}

function isProtectedPath(rules, rel) {
  const path = rel.split(sep).join("/").toLowerCase();
  if (path === "") return true;
  const parts = path.split("/");
  // A rule for the project root itself (core.hooksPath = .) covers everything.
  if (rules.dirs.some(d => d === "." || d === "")) return true;
  // Git metadata anywhere, a nested repository's included.
  if (parts.includes(".git")) return true;
  // Agent instruction files at any depth.
  const name = parts[parts.length - 1];
  if ((rules.instructionFiles || []).some(f => name === f.toLowerCase())) return true;
  // Bytecode caches of top-level modules and packages.
  if (parts[0] === "__pycache__" || parts[1] === "__pycache__") return true;
  if (rules.dirs.some(d => path === d.toLowerCase() || path.startsWith(d.toLowerCase() + "/"))) {
    return true;
  }
  if (rules.files.some(f => path === f.toLowerCase())) return true;
  if (parts.length === 1 && rules.moduleSuffixes.some(s => path.endsWith(s.toLowerCase()))) {
    return true;
  }
  return parts.length === 2 && parts[1].split(".")[0] === "__init__";
}

// The real path for `requested`, or a WorkspacePathError saying why not.
export function resolvePath(root, rules, requested, { write }) {
  if (typeof requested !== "string" || requested === "" || requested.includes("\0")) {
    throw new WorkspacePathError("Give a file path inside the project.");
  }
  const project = realpathSync(root);
  const lexical = resolve(project, requested);
  if (!inside(project, lexical)) {
    throw new WorkspacePathError(`${requested} is outside the project.`);
  }
  // Resolve symlinks in the part of the path that exists. A file system
  // error is reported by the requested path only, never a host path.
  let existing = lexical;
  const missing = [];
  while (!fsQuietly(() => lstatSync(existing, { throwIfNoEntry: false }), requested)) {
    missing.unshift(basename(existing));
    existing = dirname(existing);
  }
  // Only the deepest entry that exists can be a dangling symlink.
  if (!existsSync(existing)) {
    throw new WorkspacePathError(`${requested} goes through a broken symlink.`);
  }
  const real = join(fsQuietly(() => realpathSync(existing), requested), ...missing);
  if (!inside(project, real)) {
    throw new WorkspacePathError(`${requested} leads outside the project through a symlink.`);
  }
  if (write) {
    for (const path of [lexical, real]) {
      if (isProtected(rules, relative(project, path))) {
        throw new WorkspacePathError(
          `${requested} is a protected path (${relative(project, path) || "."}); `
          + "workspace-edit sessions cannot change it. See "
          + "https://normalform-ai.github.io/clauz3/reference/cli/#workspace-edit");
      }
    }
  }
  return real;
}

function fsQuietly(operation, requested) {
  try {
    return operation();
  } catch (error) {
    throw new WorkspacePathError(`${requested} cannot be used (${error.code ?? "error"}).`);
  }
}

function readText(path, requested) {
  if (!existsSync(path)) throw new WorkspacePathError(`${requested} does not exist.`);
  const info = fsQuietly(() => statSync(path), requested);
  if (!info.isFile()) throw new WorkspacePathError(`${requested} is not a file.`);
  if (info.size > MAX_BYTES) throw new WorkspacePathError(`${requested} is larger than 1 MiB.`);
  const bytes = fsQuietly(() => readFileSync(path), requested);
  // Refuse rather than replace bytes that are not UTF-8: an edit writes the
  // whole text back and would corrupt them.
  try {
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    throw new WorkspacePathError(`${requested} is not UTF-8 text.`);
  }
}

function text(value) {
  return { content: [{ type: "text", text: value }], details: {} };
}

export function editorTools(root, rules) {
  const string = description => ({ type: "string", description });
  return [
    {
      name: "read_file", label: "Read file",
      description: "Read a UTF-8 text file inside the project (up to 1 MiB).",
      parameters: { type: "object", properties: { path: string("Project-relative path") },
        required: ["path"], additionalProperties: false },
      async execute(_id, { path }) {
        return text(readText(resolvePath(root, rules, path, { write: false }), path));
      },
    },
    {
      name: "write_file", label: "Write file",
      description: "Create or replace a text file inside the project. Protected "
        + "paths (Clauz3, git, agent and build configuration, top-level modules) are refused.",
      parameters: { type: "object", properties: {
        path: string("Project-relative path"), content: string("The whole new file"),
      }, required: ["path", "content"], additionalProperties: false },
      async execute(_id, { path, content }) {
        if (typeof content !== "string") throw new WorkspacePathError("content must be text.");
        const real = resolvePath(root, rules, path, { write: true });
        if (existsSync(real) && !fsQuietly(() => statSync(real), path).isFile()) {
          throw new WorkspacePathError(`${path} is not a file.`);
        }
        fsQuietly(() => mkdirSync(dirname(real), { recursive: true }), path);
        fsQuietly(() => writeFileSync(real, content), path);
        return text(`Wrote ${path}.`);
      },
    },
    {
      name: "edit_file", label: "Edit file",
      description: "Replace one exact, unique occurrence of old_text with new_text "
        + "in a text file inside the project. Protected paths are refused.",
      parameters: { type: "object", properties: {
        path: string("Project-relative path"),
        old_text: string("Text that occurs exactly once in the file"),
        new_text: string("Replacement text"),
      }, required: ["path", "old_text", "new_text"], additionalProperties: false },
      async execute(_id, { path, old_text: oldText, new_text: newText }) {
        if (typeof oldText !== "string" || typeof newText !== "string" || oldText === "") {
          throw new WorkspacePathError("old_text and new_text must be text; old_text not empty.");
        }
        const real = resolvePath(root, rules, path, { write: true });
        const current = readText(real, path);
        const count = current.split(oldText).length - 1;
        if (count !== 1) {
          throw new WorkspacePathError(`old_text occurs ${count} times in ${path}; it must occur once.`);
        }
        fsQuietly(() => writeFileSync(real, current.replace(oldText, () => newText)), path);
        return text(`Edited ${path}.`);
      },
    },
  ];
}
