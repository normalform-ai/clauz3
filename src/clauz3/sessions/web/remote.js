/* The Remote control sheet: start or stop the LAN listener, show its QR
 * code, and say plainly who can decide. Only a page on this computer can
 * start or stop it; a phone sees its state only. */
globalThis.clauz3Remote = (() => {
  const view = (snapshot) => {
    const running = snapshot.state === "running";
    const failures = snapshot.failed_attempts || 0;
    return {
      badge: running ? "On" : "Off",
      status: running
        ? snapshot.manage
          ? `On at ${snapshot.origin}. Scan the code with your phone's camera.`
          : "On. This device is signed in through remote control."
        : snapshot.state === "failed"
          ? `Remote control did not start: ${snapshot.error}`
          : "Off. Only this computer can reach the workspace.",
      action: running ? "Stop remote control" : "Start remote control",
      next: running ? "stop" : "start",
      showQr: Boolean(running && snapshot.qr),
      managed: !snapshot.manage,
      failures: failures
        ? `${failures} failed sign-in attempt${failures === 1 ? "" : "s"} since it started, last from ${snapshot.last_failure_from}.`
        : "",
    };
  };
  const failure = (action, detail) =>
    `Remote control did not ${action === "start" ? "start" : "stop"}: ${detail}`;
  function install(doc = globalThis.document) {
    const sheet = doc.getElementById("remote-sheet");
    const toggle = doc.getElementById("remote-toggle");
    if (!sheet || !toggle) return;
    const $ = (id) => doc.getElementById(id);
    let snapshot = null;
    let timer = null;
    function render() {
      const v = view(snapshot);
      $("remote-state").textContent = v.badge;
      toggle.dataset.state = snapshot.state;
      $("remote-status").textContent = v.status;
      $("remote-running").hidden = !v.showQr;
      if (v.showQr) {
        $("remote-qr").src = snapshot.qr;
        $("remote-origin").textContent = snapshot.origin;
      }
      $("remote-failures").hidden = !v.failures;
      $("remote-failures").textContent = v.failures;
      $("remote-action").textContent = v.action;
      $("remote-action").hidden = v.managed;
      $("remote-managed").hidden = !v.managed;
    }
    // The badge needs only the state; the open sheet asks for the code too.
    async function refresh(details = true) {
      const query = details ? "?details=1" : "";
      const response = await fetch(`/api/remote${query}`, { cache: "no-store" });
      if (!response.ok) return false;
      snapshot = await response.json();
      // The server knows whether this page came through remote control; the
      // signed-out page words its advice from this, not from the hostname.
      doc.documentElement.dataset.remoteDevice = String(!snapshot.manage);
      render();
      return true;
    }
    // A signed-in phone that opens the share URL again: drop the key.
    if (/[#&]key=/.test(globalThis.location?.hash || ""))
      history.replaceState(null, "", location.pathname + location.search);
    toggle.addEventListener("click", async () => {
      if (!(await refresh())) return;
      sheet.showModal();
      timer = setInterval(() => refresh(), 5000);
    });
    sheet.addEventListener("close", () => clearInterval(timer));
    $("remote-close").addEventListener("click", () => sheet.close());
    $("remote-action").addEventListener("click", async () => {
      const button = $("remote-action");
      const next = view(snapshot).next;
      button.disabled = true;
      $("remote-status").textContent = next === "start" ? "Starting…" : "Stopping…";
      const response = await fetch(`/api/remote/${next}`, {
        method: "POST",
        credentials: "same-origin",
      });
      button.disabled = false;
      if (!response.ok) {
        const detail = response.headers.get("content-type")?.includes("json")
          ? (await response.json()).detail
          : `HTTP ${response.status}`;
        await refresh();
        $("remote-status").textContent = failure(next, detail);
        return;
      }
      snapshot = await response.json();
      render();
    });
    $("remote-copy").addEventListener("click", async () => {
      await navigator.clipboard.writeText(snapshot.share_url);
      $("remote-copy").textContent = "Copied";
      setTimeout(() => ($("remote-copy").textContent = "Copy link"), 1500);
    });
    refresh(false);
  }
  if (globalThis.document) install();
  return { view, failure, install };
})();
