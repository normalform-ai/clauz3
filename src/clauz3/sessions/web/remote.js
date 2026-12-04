/* The Remote control sheet: start or stop the remote listener (on the LAN or
 * through Tailscale), show its QR code, and say plainly who can decide. Only
 * a page on this computer can start or stop it; a phone sees its state only.
 * The server says up front whether each route can start, by the same rules
 * Start uses, so a Start that cannot work is greyed out with the reason. */
globalThis.clauz3Remote = (() => {
  const view = (snapshot) => {
    const running = snapshot.state === "running";
    const failures = snapshot.failed_attempts || 0;
    const lan = snapshot.availability?.lan;
    const tailscale = snapshot.availability?.tailscale;
    // No availability (a phone, or an older server): leave Start enabled.
    const canStart = running || lan?.ok !== false;
    const tailscaleOk = Boolean(!running && tailscale?.ok);
    const viaTailscale = snapshot.via === "tailscale";
    return {
      badge: running
        ? "On"
        : lan?.ok === false && !tailscaleOk
          ? "Unavailable"
          : "Off",
      status: running
        ? snapshot.manage
          ? viaTailscale
            ? `On at ${snapshot.origin} through Tailscale. Scan the code with a phone on your tailnet.`
            : `On at ${snapshot.origin}${snapshot.interface ? ` (${snapshot.interface})` : ""}. Scan the code with your phone's camera.`
          : "On. This device is signed in through remote control."
        : snapshot.state === "failed" && snapshot.error !== lan?.reason
          ? `Remote control did not start: ${snapshot.error}`
          : "Off. Only this computer can reach the workspace.",
      unavailable: canStart ? "" : lan.reason,
      canStart,
      tailscaleOk,
      tailscaleName: tailscale?.name || "",
      commands: tailscale?.commands || [],
      tailscaleNote: running || tailscaleOk || !tailscale
        ? ""
        : tailscale.installed
          ? tailscale.reason
          : "Tailscale isn't installed on this computer.",
      httpRisk: !viaTailscale,
      // Through Tailscale a program here can't be told from a phone, so the
      // link is not put on the clipboard, where other programs read it.
      copyLink: !viaTailscale,
      showHelp: !running && Boolean(snapshot.manage),
      action: running ? "Stop remote control" : "Start remote control",
      next: running ? "stop" : "start",
      showQr: Boolean(running && snapshot.qr),
      managed: !snapshot.manage,
      failures: failures
        ? `${failures} failed sign-in attempt${failures === 1 ? "" : "s"} since it started, last from ${snapshot.last_failure_from}.`
        : "",
    };
  };
  const running = (snapshot) => snapshot.state === "running";
  const failure = (action, detail) =>
    `Remote control did not ${action === "start" ? "start" : "stop"}: ${detail}`;
  function install(doc = globalThis.document) {
    const sheet = doc.getElementById("remote-sheet");
    const toggle = doc.getElementById("remote-toggle");
    if (!sheet || !toggle) return;
    const $ = (id) => doc.getElementById(id);
    let snapshot = null;
    let timer = null;
    let helpOpened = false;
    function render() {
      const v = view(snapshot);
      $("remote-state").textContent = v.badge;
      toggle.dataset.state = snapshot.state;
      toggle.dataset.available = String(v.badge !== "Unavailable");
      toggle.title = v.unavailable || "Approve from your phone";
      $("remote-status").textContent = v.status;
      $("remote-unavailable").hidden = !v.unavailable;
      $("remote-unavailable").textContent = v.unavailable;
      // Open the help once when Start can't work: it says what will.
      if (v.unavailable && sheet.open && !helpOpened) {
        $("remote-help").open = true;
        helpOpened = true;
      }
      $("remote-tailscale").hidden = !v.tailscaleOk || v.managed;
      $("remote-tailscale-commands").hidden = !v.commands.length;
      $("remote-commands").textContent = v.commands.join("\n");
      $("remote-tailscale-note").hidden = !v.tailscaleNote;
      $("remote-tailscale-note").textContent = v.tailscaleNote;
      $("remote-risk-http").hidden = !v.httpRisk;
      $("remote-risk-tailscale").hidden = v.httpRisk || !running(snapshot);
      $("remote-copy").hidden = !v.copyLink;
      $("remote-help").hidden = !v.showHelp;
      $("remote-running").hidden = !v.showQr;
      if (v.showQr) {
        $("remote-qr").src = snapshot.qr;
        $("remote-origin").textContent = snapshot.origin;
      }
      $("remote-failures").hidden = !v.failures;
      $("remote-failures").textContent = v.failures;
      $("remote-action").textContent = v.action;
      $("remote-action").hidden = v.managed;
      $("remote-action").disabled = !v.canStart;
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
    // Availability is re-checked when the sheet opens, every 5 s while it
    // is open, and when the browser sees the network come or go.
    toggle.addEventListener("click", async () => {
      helpOpened = false;
      if (!(await refresh())) return;
      sheet.showModal();
      render();
      timer = setInterval(() => refresh(), 5000);
    });
    for (const event of ["online", "offline"])
      globalThis.addEventListener?.(event, () => refresh(sheet.open));
    sheet.addEventListener("close", () => clearInterval(timer));
    $("remote-close").addEventListener("click", () => sheet.close());
    async function act(button, next, query = "") {
      button.disabled = true;
      $("remote-status").textContent = next === "start" ? "Starting…" : "Stopping…";
      const response = await fetch(`/api/remote/${next}${query}`, {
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
    }
    $("remote-action").addEventListener("click", () =>
      act($("remote-action"), view(snapshot).next),
    );
    $("remote-tailscale").addEventListener("click", () =>
      act($("remote-tailscale"), "start", "?via=tailscale"),
    );
    $("remote-copy-commands").addEventListener("click", async () => {
      await navigator.clipboard.writeText(view(snapshot).commands.join("\n"));
      $("remote-copy-commands").textContent = "Copied";
      setTimeout(() => ($("remote-copy-commands").textContent = "Copy commands"), 1500);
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
