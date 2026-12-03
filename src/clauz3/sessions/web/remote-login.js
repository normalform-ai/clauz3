/* Remote control sign-in on a phone. The share URL carries the remote
 * credential in its fragment (#key=…), which the browser never sends to the
 * server. This script takes it out of the address bar at once, then trades it
 * for an HttpOnly session cookie with one POST, so it is never stored by the
 * page, kept in history, or written to a server log. */
globalThis.clauz3RemoteLogin = (() => {
  const keyFrom = (hash) =>
    new URLSearchParams(String(hash || "").replace(/^#/, "")).get("key") || null;
  const refusal = (status) =>
    status === 429
      ? "Too many failed sign-in attempts from this device. Wait a minute, then scan the QR code again."
      : "This remote-control link is no longer valid. Remote control was stopped or restarted: scan the current QR code in the Remote control sheet on the computer.";
  async function run(win = globalThis) {
    const key = keyFrom(win.location.hash);
    if (!key) return "none";
    win.history.replaceState(null, "", win.location.pathname + win.location.search);
    const response = await win.fetch("/ui/remote/session", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    if (response.ok) {
      win.location.replace("/ui");
      return "signed-in";
    }
    const note = win.document.getElementById("remote-sign-in");
    if (note) note.textContent = refusal(response.status);
    return "refused";
  }
  if (globalThis.document && globalThis.location) run();
  return { keyFrom, refusal, run };
})();
