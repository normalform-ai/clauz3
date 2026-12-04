import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const load = (name) => {
  const context = {};
  context.globalThis = context;
  context.URLSearchParams = URLSearchParams;
  vm.runInNewContext(
    readFileSync(new URL(`../../src/clauz3/sessions/web/${name}`, import.meta.url), "utf8"),
    context,
  );
  return context;
};

test("the key is read from the fragment only", () => {
  const { clauz3RemoteLogin: login } = load("remote-login.js");
  assert.equal(login.keyFrom("#key=abc_-1"), "abc_-1");
  assert.equal(login.keyFrom("#other=1&key=xyz"), "xyz");
  assert.equal(login.keyFrom(""), null);
  assert.equal(login.keyFrom("#key="), null);
});

function phone(hash, status) {
  const calls = { replaced: [], posted: [], history: [] };
  const note = { textContent: "" };
  const win = {
    location: {
      hash,
      pathname: "/",
      search: "",
      replace: (url) => calls.replaced.push(url),
    },
    history: {
      replaceState: (_s, _t, url) => {
        calls.history.push(url);
        win.location.hash = "";
      },
    },
    document: { getElementById: (id) => (id === "remote-sign-in" ? note : null) },
    fetch: async (url, options) => {
      // The fragment is gone from the address bar before the key is sent.
      assert.equal(win.location.hash, "");
      calls.posted.push([url, JSON.parse(options.body)]);
      return { ok: status === 200, status };
    },
  };
  return { win, calls, note };
}

test("bootstrap strips the fragment, posts the key once, then opens /ui", async () => {
  const { clauz3RemoteLogin: login } = load("remote-login.js");
  const { win, calls } = phone("#key=secret", 200);
  assert.equal(await login.run(win), "signed-in");
  assert.deepEqual(calls.history, ["/"]);
  assert.deepEqual(calls.posted, [["/ui/remote/session", { key: "secret" }]]);
  assert.deepEqual(calls.replaced, ["/ui"]);
});

test("a refused key explains what to do and leaves no key behind", async () => {
  const { clauz3RemoteLogin: login } = load("remote-login.js");
  for (const [status, text] of [
    [401, "no longer valid"],
    [429, "Too many failed"],
  ]) {
    const { win, calls, note } = phone("#key=old", status);
    assert.equal(await login.run(win), "refused");
    assert.equal(win.location.hash, "");
    assert.deepEqual(calls.replaced, []);
    assert.match(note.textContent, new RegExp(text));
  }
});

test("without a fragment nothing is sent", async () => {
  const { clauz3RemoteLogin: login } = load("remote-login.js");
  const { win, calls } = phone("", 200);
  assert.equal(await login.run(win), "none");
  assert.deepEqual(calls.posted, []);
});

test("the sheet's view of each state", () => {
  const { clauz3Remote: remote } = load("remote.js");
  const off = remote.view({ state: "stopped", manage: true, failed_attempts: 0 });
  assert.equal(off.badge, "Off");
  assert.equal(off.next, "start");
  assert.equal(off.showQr, false);
  const on = remote.view({
    state: "running",
    manage: true,
    origin: "http://192.168.1.5:8765",
    qr: "data:image/svg+xml;base64,x",
    failed_attempts: 2,
    last_failure_from: "192.168.1.40",
  });
  assert.equal(on.badge, "On");
  assert.equal(on.next, "stop");
  assert.equal(on.showQr, true);
  assert.match(on.status, /192\.168\.1\.5:8765/);
  assert.match(on.failures, /2 failed sign-in attempts.*192\.168\.1\.40/);
  const failed = remote.view({ state: "failed", error: "tailscale serve failed: busy", manage: true });
  assert.match(failed.status, /did not start: tailscale serve failed/);
  const onPhone = remote.view({ state: "running", manage: false, origin: "x", qr: null });
  assert.equal(onPhone.managed, true);
  assert.equal(onPhone.showQr, false);
  assert.match(onPhone.status, /This device is signed in/);
});

test("signed-out wording follows the server's remote-device flag", () => {
  const { clauz3SignedOut: signedOut } = load("signed-out.js");
  const page = (flag) => ({ documentElement: { dataset: flag ? { remoteDevice: flag } : {} } });
  assert.equal(signedOut.remoteDevice(page("true")), true);
  assert.equal(signedOut.remoteDevice(page("false")), false);
  assert.equal(signedOut.remoteDevice(page(null)), false);
});

test("failures name the action that failed", () => {
  const { clauz3Remote: remote } = load("remote.js");
  assert.equal(remote.failure("stop", "busy"), "Remote control did not stop: busy");
  assert.equal(remote.failure("start", "x"), "Remote control did not start: x");
});

const LBL = {
  lan: {
    ok: false,
    address: null,
    reason:
      "This Mac's network address is public (198.128.28.29), so remote control can't listen safely here.",
  },
  tailscale: { ok: false, installed: false, name: null, reason: "Tailscale isn't installed on this computer.", commands: [] },
};
const TAILNET = {
  ok: true,
  installed: true,
  name: "mac.tail1234.ts.net",
  reason: null,
  commands: ["tailscale serve --bg 8765", "clauz3 ui --port 8765 --allowed-host mac.tail1234.ts.net"],
};

test("Start is greyed out with the reason when no route can work", () => {
  const { clauz3Remote: remote } = load("remote.js");
  const v = remote.view({ state: "stopped", manage: true, availability: LBL });
  assert.equal(v.canStart, false);
  assert.equal(v.badge, "Unavailable");
  assert.match(v.unavailable, /public \(198\.128\.28\.29\), so remote control can't listen safely here/);
  assert.equal(v.tailscaleOk, false);
  assert.match(v.tailscaleNote, /isn't installed/);
  // A failed start with the same reason is not said twice.
  const failed = remote.view({ state: "failed", error: LBL.lan.reason, manage: true, availability: LBL });
  assert.match(failed.status, /^Off\./);
});

test("Tailscale offers its own Start and the filled-in commands", () => {
  const { clauz3Remote: remote } = load("remote.js");
  const v = remote.view({ state: "stopped", manage: true, availability: { ...LBL, tailscale: TAILNET } });
  assert.equal(v.canStart, false);
  assert.equal(v.tailscaleOk, true);
  assert.equal(v.badge, "Off");
  assert.equal(v.commands[1], "clauz3 ui --port 8765 --allowed-host mac.tail1234.ts.net");
  assert.equal(v.tailscaleNote, "");
  const on = remote.view({
    state: "running",
    via: "tailscale",
    manage: true,
    origin: "https://mac.tail1234.ts.net:8765",
    qr: "data:x",
  });
  assert.match(on.status, /through Tailscale/);
  assert.equal(on.showHelp, false);
  assert.equal(on.httpRisk, false);
  assert.equal(on.copyLink, false);
  assert.equal(on.canStart, true);
});

test("without availability (a phone) Start stays as it was", () => {
  const { clauz3Remote: remote } = load("remote.js");
  assert.equal(remote.view({ state: "stopped", manage: true }).canStart, true);
});

function fakeDocument(snapshot) {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id))
      elements.set(id, {
        id,
        hidden: false,
        disabled: false,
        open: false,
        textContent: "",
        title: "",
        dataset: {},
        listeners: {},
        addEventListener(type, fn) {
          this.listeners[type] = fn;
        },
        showModal() {
          this.open = true;
        },
        close() {
          this.open = false;
        },
      });
    return elements.get(id);
  };
  const context = {};
  context.globalThis = context;
  context.URLSearchParams = URLSearchParams;
  context.setInterval = () => 1;
  context.clearInterval = () => {};
  context.fetch = async () => ({ ok: true, json: async () => snapshot });
  context.document = { getElementById: element, documentElement: { dataset: {} } };
  vm.runInNewContext(
    readFileSync(new URL("../../src/clauz3/sessions/web/remote.js", import.meta.url), "utf8"),
    context,
  );
  return element;
}

test("the sheet renders a disabled Start with the reason, and opens the help", async () => {
  const $ = fakeDocument({ state: "stopped", manage: true, failed_attempts: 0, availability: LBL });
  await $("remote-toggle").listeners.click();
  assert.equal($("remote-sheet").open, true);
  assert.equal($("remote-action").disabled, true);
  assert.equal($("remote-unavailable").hidden, false);
  assert.match($("remote-unavailable").textContent, /network address is public \(198\.128\.28\.29\)/);
  assert.equal($("remote-help").open, true);
  assert.equal($("remote-help").hidden, false);
  assert.equal($("remote-tailscale").hidden, true);
  assert.equal($("remote-state").textContent, "Unavailable");
  assert.match($("remote-toggle").title, /public/);
});

test("the sheet offers Tailscale with the real commands when it is logged in", async () => {
  const $ = fakeDocument({
    state: "stopped",
    manage: true,
    failed_attempts: 0,
    availability: { lan: { ok: true, address: "192.168.1.5", reason: null }, tailscale: TAILNET },
  });
  await $("remote-toggle").listeners.click();
  assert.equal($("remote-action").disabled, false);
  assert.equal($("remote-unavailable").hidden, true);
  assert.equal($("remote-help").open, false);
  assert.equal($("remote-tailscale").hidden, false);
  assert.equal($("remote-tailscale-commands").hidden, false);
  assert.match($("remote-commands").textContent, /--allowed-host mac\.tail1234\.ts\.net/);
});

test("through Tailscale the sheet hides Copy link and says why", async () => {
  const $ = fakeDocument({
    state: "running",
    via: "tailscale",
    manage: true,
    origin: "https://mac.tail1234.ts.net:8765",
    qr: "data:x",
    share_url: "https://mac.tail1234.ts.net:8765/#key=k",
    failed_attempts: 0,
  });
  await $("remote-toggle").listeners.click();
  assert.equal($("remote-copy").hidden, true);
  assert.equal($("remote-risk-tailscale").hidden, false);
  assert.equal($("remote-risk-http").hidden, true);
  assert.equal($("remote-help").hidden, true);
});

test("on the LAN the sheet keeps Copy link", async () => {
  const $ = fakeDocument({
    state: "running",
    via: "lan",
    manage: true,
    origin: "http://192.168.1.5:8765",
    qr: "data:x",
    failed_attempts: 0,
  });
  await $("remote-toggle").listeners.click();
  assert.equal($("remote-copy").hidden, false);
  assert.equal($("remote-risk-tailscale").hidden, true);
});
