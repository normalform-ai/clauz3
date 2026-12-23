import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";

class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.value = "";
    this.hidden = true;
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  querySelectorAll() { return []; }
}

test("bundle switches select each service independently and preserve other libraries", async () => {
  const nodes = new Map();
  const document = new Element("document");
  document.getElementById = id => {
    if (!nodes.has(id)) nodes.set(id, new Element("div"));
    return nodes.get(id);
  };
  document.createElement = tag => new Element(tag);
  const gmail = "google_workspace/gmail";
  const sheets = "google_workspace/sheets";
  const requests = [];
  const payload = {
    catalog: [{
      source: "stdlib:google_workspace", title: "Google Workspace",
      domains: [gmail, sheets], dependencies: [], requirements: [],
      manifests: [{ name: gmail, title: "Gmail" }, { name: sheets, title: "Sheets" }],
      description: "Google services", visibility: "bundled", installed: true,
    }],
    installed: [gmail, sheets, "filesystem"], active: [],
    selected: ["filesystem", gmail],
  };
  const context = vm.createContext({
    document,
    fetch: async (url, options) => {
      if (options.method === "POST") {
        assert.equal(url, "/api/workspace/libraries/select");
        const { domains } = JSON.parse(options.body);
        requests.push(domains);
        return { ok: true, json: async () => ({ selected: domains }) };
      }
      return { ok: true, json: async () => payload };
    },
  });
  vm.runInContext(readFileSync(new URL("../../src/clauz3/sessions/web/libraries.js", import.meta.url), "utf8"), context);
  await document.listeners["clauz3:libraries"]();
  const descendants = node => [node, ...node.children.flatMap(descendants)];
  const switches = () => descendants(nodes.get("library-list")).filter(node => node.tagName === "input");
  const find = title => switches().find(node => node.attributes["aria-label"] === `Use ${title} in new conversations`);
  assert.equal(find("Gmail").checked, true);
  assert.equal(find("Sheets").checked, false);
  assert.equal(find("Google Workspace"), undefined); // No all-service switch.
  find("Sheets").checked = true;
  await find("Sheets").listeners.change();
  assert.deepEqual(requests[0], ["filesystem", gmail, sheets]);
  find("Gmail").checked = false;
  await find("Gmail").listeners.change();
  assert.deepEqual(requests[1], ["filesystem", sheets]);
});

test("composer and picker distinguish mock, mixed and unmarked libraries", async () => {
  const nodes = new Map();
  const document = new Element("document");
  document.getElementById = id => {
    if (!nodes.has(id)) nodes.set(id, new Element("div"));
    return nodes.get(id);
  };
  document.createElement = tag => new Element(tag);
  const context = vm.createContext({ document,
    fetch: async () => ({ ok: true, json: async () => ({
      catalog: [], installed: ["email", "mixed", "real"], active: [], selected: [],
      mockDeclarations: {
        email: { kind: "mock", declared_mock: ["send_email"] },
        mixed: { kind: "mixed", declared_mock: ["preview"], unmarked: ["send"] },
        real: { kind: "unmarked", declared_mock: [] },
      },
    }) }),
  });
  vm.runInContext(readFileSync(new URL("../../src/clauz3/sessions/web/libraries.js", import.meta.url), "utf8"), context);
  await new Promise(resolve => setImmediate(resolve));
  document.listeners["clauz3:state"]({ detail: { conversationId: "one", libraries: ["email", "mixed", "real"] } });
  const chips = nodes.get("libraries").children;
  assert.equal(chips[0].children[0].textContent, "🧪 Mock");
  assert.equal(chips[1].children[0].textContent, "🧪 Mixed");
  assert.equal(chips[2].children.length, 0);
  nodes.get("library-menu-toggle").listeners.click();
  const rows = nodes.get("library-menu-list").children;
  assert.equal(rows[0].children[0].children[0].children[0].textContent, "🧪 Mock");
  assert.equal(rows[1].children[0].children[0].children[0].textContent, "🧪 Mixed");
});

function settingsPage(payload, onPost) {
  const nodes = new Map();
  const document = new Element("document");
  document.getElementById = id => {
    if (!nodes.has(id)) nodes.set(id, new Element("div"));
    return nodes.get(id);
  };
  document.createElement = tag => new Element(tag);
  let loads = 0;
  const context = vm.createContext({
    document,
    fetch: async (url, options) => {
      if (options?.method === "POST") {
        assert.equal(url, "/api/workspace/libraries/setting");
        onPost(JSON.parse(options.body));
        return { ok: true, json: async () => ({}) };
      }
      loads += 1;
      return { ok: true, json: async () => payload };
    },
  });
  vm.runInContext(readFileSync(new URL("../../src/clauz3/sessions/web/libraries.js", import.meta.url), "utf8"), context);
  const descendants = node => [node, ...node.children.flatMap(descendants)];
  const all = () => descendants(nodes.get("library-list"));
  return {
    nodes, document, all, loads: () => loads,
    byLabel: label => all().find(n => n.attributes?.["aria-label"] === label),
  };
}

const searchStatus = (overrides = {}) => ({
  library: "web_search", name: "CLAUZ3_SEARCH_URL", description: "Search endpoint",
  documentation: "https://example.org/docs", secret: false, required: true,
  format: "url", choices: [], state: "missing", source: "none",
  problem: "CLAUZ3_SEARCH_URL is not set. Set it on the Libraries page.", ...overrides,
});
const keyStatus = (overrides = {}) => ({
  library: "web_search", name: "CLAUZ3_SEARCH_API_KEY", description: "API key",
  documentation: "", secret: true, required: false, format: "text", choices: [],
  state: "unset", source: "none", ...overrides,
});
const searchLibrary = {
  source: "stdlib:web_search", title: "Web search", domains: ["web_search"],
  dependencies: [], requirements: [], manifests: [{ name: "web_search", title: "Web search", description: "d" }],
  description: "Search the web", visibility: "bundled", installed: true,
};

test("a library missing a required setting is greyed, explains why and links to the setting", async () => {
  const page = settingsPage({
    catalog: [searchLibrary], installed: ["web_search"], active: [], selected: [],
    settings: { web_search: [searchStatus(), keyStatus()] },
    setup: { web_search: "CLAUZ3_SEARCH_URL is not set." },
  }, () => {});
  await page.document.listeners["clauz3:libraries"]();
  const card = page.nodes.get("library-list").children[0];
  assert.equal(card.className, "library-card needs-setup");
  const notice = page.all().find(n => n.className === "library-setup-needed");
  assert.equal(notice.attributes.role, "status");
  const link = notice.children.find(n => n.tagName === "a");
  assert.equal(link.textContent, "Set CLAUZ3_SEARCH_URL");
  assert.equal(link.href, "#setting-web_search-CLAUZ3_SEARCH_URL");
  assert.ok(page.all().find(n => n.id === "setting-web_search-CLAUZ3_SEARCH_URL"));
  assert.ok(page.all().find(n => n.textContent === "Missing (required)"));
  assert.equal(page.byLabel("Value for CLAUZ3_SEARCH_URL").type, "url");

  page.nodes.get("library-menu-toggle").listeners.click();
  const row = page.nodes.get("library-menu-list").children[0];
  assert.equal(row.className, "needs-setup");
  const menuLink = row.children[0].children.find(n => n.tagName === "a");
  assert.equal(menuLink.href, "/ui/libraries");
});

test("secret settings are write-only: masked, never prefilled, replaceable and clearable", async () => {
  const requests = [];
  const payload = {
    catalog: [searchLibrary], installed: ["web_search"], active: [], selected: [],
    settings: { web_search: [
      searchStatus({ state: "set", source: "store", value: "https://s.example/search" }),
      keyStatus(),
    ] },
    setup: {},
  };
  const page = settingsPage(payload, body => requests.push(body));
  await page.document.listeners["clauz3:libraries"]();
  assert.equal(page.nodes.get("library-list").children[0].className, "library-card");
  assert.equal(page.all().find(n => n.className === "library-setup-needed"), undefined);
  // A non-secret value is shown so it can be edited.
  assert.equal(page.byLabel("Value for CLAUZ3_SEARCH_URL").value, "https://s.example/search");
  const key = page.byLabel("Value for CLAUZ3_SEARCH_API_KEY");
  assert.equal(key.type, "password");
  assert.equal(key.value, "");
  assert.equal(page.byLabel("Clear CLAUZ3_SEARCH_API_KEY"), undefined);
  key.value = "sk-secret";
  payload.settings.web_search[1] = keyStatus({ state: "set", source: "store" });
  const before = page.loads();
  await page.byLabel("Save CLAUZ3_SEARCH_API_KEY").listeners.click();
  assert.deepEqual(requests[0], { domain: "web_search", name: "CLAUZ3_SEARCH_API_KEY", value: "sk-secret" });
  assert.equal(page.loads(), before + 1); // Reloaded: the server decides what needs setup.
  const replaced = page.byLabel("Value for CLAUZ3_SEARCH_API_KEY");
  assert.equal(replaced.value, "");
  assert.equal(replaced.placeholder, "Replace secret value…");
  assert.ok(page.all().every(n => n.textContent !== "sk-secret" && n.value !== "sk-secret"));
  await page.byLabel("Clear CLAUZ3_SEARCH_API_KEY").listeners.click();
  assert.deepEqual(requests[1], { domain: "web_search", name: "CLAUZ3_SEARCH_API_KEY", unset: true });
});

test("settings with choices render a select defaulting to the manifest default", async () => {
  const page = settingsPage({
    catalog: [searchLibrary], installed: ["web_search"], active: [], selected: [],
    settings: { web_search: [searchStatus({
      name: "CLAUZ3_SEARCH_BACKEND", required: false, format: "text",
      choices: ["adapter", "searxng"], default: "adapter", state: "set", source: "default",
      value: "adapter",
    })] },
    setup: {},
  }, () => {});
  await page.document.listeners["clauz3:libraries"]();
  const select = page.byLabel("Value for CLAUZ3_SEARCH_BACKEND");
  assert.equal(select.tagName, "select");
  assert.equal(select.value, "adapter");
  assert.ok(page.all().find(n => n.textContent === "Using default"));
});

test("a choice set in the environment is not replaced by the default on screen", async () => {
  const page = settingsPage({
    catalog: [searchLibrary], installed: ["web_search"], active: [], selected: [],
    settings: { web_search: [searchStatus({
      name: "CLAUZ3_SEARCH_BACKEND", required: false, format: "text",
      choices: ["adapter", "searxng"], default: "adapter", state: "set", source: "environment",
    })] },
    setup: {},
  }, () => assert.fail("nothing to save"));
  await page.document.listeners["clauz3:libraries"]();
  const select = page.byLabel("Value for CLAUZ3_SEARCH_BACKEND");
  assert.equal(select.value, "");
  assert.equal(select.children[0].textContent, "Set in environment");
  assert.equal(await page.byLabel("Save CLAUZ3_SEARCH_BACKEND").listeners.click(), undefined);
});

test("a library card shows its registry accreditation, staleness included", async () => {
  const nodes = new Map();
  const document = new Element("document");
  document.getElementById = id => {
    if (!nodes.has(id)) nodes.set(id, new Element("div"));
    return nodes.get(id);
  };
  document.createElement = tag => new Element(tag);
  const accreditation =
    "accredited against clauz3 0.3.1 on 2026-12-10 (from a cached registry copy " +
    "19 hours old; refreshing it failed, so this may be out of date)";
  const context = vm.createContext({
    document,
    fetch: async () => ({ ok: true, json: async () => ({
      catalog: [{
        source: "gh:o/web", title: "Web", domains: [], dependencies: [],
        requirements: [], manifests: [], description: "Browse",
        visibility: "repository", installed: false, accreditation,
      }, {
        source: "stdlib:git", title: "Git", domains: [], dependencies: [],
        requirements: [], manifests: [], description: "Git",
        visibility: "bundled", installed: false, accreditation: "",
      }],
      installed: [], active: [], selected: [],
    }) }),
  });
  vm.runInContext(readFileSync(new URL("../../src/clauz3/sessions/web/libraries.js", import.meta.url), "utf8"), context);
  await document.listeners["clauz3:libraries"]();
  const descendants = node => [node, ...node.children.flatMap(descendants)];
  const lines = descendants(nodes.get("library-list"))
    .map(node => node.textContent)
    .filter(line => typeof line === "string" && line.startsWith("Registry: "));
  assert.deepEqual(lines, [`Registry: ${accreditation}`]);
});
