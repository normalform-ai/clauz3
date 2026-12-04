/* Sign-in from a link fragment, on the sign-in page.
 *
 * Two links carry a key in their fragment, which the browser never sends to
 * the server: remote control's share URL (#key=…, a phone's credential) and
 * the page clauz3 opens on this computer at start (#approver=…, the local
 * approver key, so neither argv nor the terminal ever holds it). This script
 * takes the key out of the address bar at once, then trades it for an
 * HttpOnly session cookie with one same-origin POST, so it is never stored
 * by the page or written to a server log. The final navigation to /ui starts
 * from this page, so the browser sends the SameSite=Strict cookie with it. */
globalThis.clauz3RemoteLogin = (() => {
  const credentialFrom = (hash) => {
    const params = new URLSearchParams(String(hash || "").replace(/^#/, ""));
    const approver = params.get("approver");
    if (approver) return { key: approver, endpoint: "/ui/login", remote: false };
    const key = params.get("key");
    return key ? { key, endpoint: "/ui/remote/session", remote: true } : null;
  };
  const keyFrom = (hash) => credentialFrom(hash)?.key || null;
  const refusal = (status, remote = true) =>
    !remote
      ? "This sign-in link is out of date, usually because clauz3 restarted. Run `clauz3 login-url` to sign in again."
      : status === 429
        ? "Too many failed sign-in attempts from this device. Wait a minute, then scan the QR code again."
        : "This remote-control link is no longer valid. Remote control was stopped or restarted: scan the current QR code in the Remote control sheet on the computer.";
  async function run(win = globalThis) {
    const credential = credentialFrom(win.location.hash);
    if (!credential) return "none";
    win.history.replaceState(null, "", win.location.pathname + win.location.search);
    const response = await win.fetch(credential.endpoint, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: credential.key }),
    });
    if (response.ok) {
      win.location.replace("/ui");
      return "signed-in";
    }
    const note = win.document.getElementById("remote-sign-in");
    if (note) note.textContent = refusal(response.status, credential.remote);
    return "refused";
  }
  if (globalThis.document && globalThis.location) run();
  return { credentialFrom, keyFrom, refusal, run };
})();
