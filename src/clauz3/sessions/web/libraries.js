/* Operator-only library controls; no install capability is exposed to agents.
   The Libraries page installs libraries and sets the default for new
   conversations; the message-box menu changes the current conversation. */
(() => {
  const $ = (id) => document.getElementById(id);
  let catalog = [],
    installed = [],
    selected = [],
    active = [],
    mockDeclarations = {},
    problems = {},
    connections = {},
    focusConnect = null,
    connectPoll = null,
    settings = {},
    setup = {},
    state = {},
    busy = false,
    filter = "all",
    pending = null,
    confirming = false;
  let reviewId = null;
  const modal = $("library-review");
  const text = (tag, value, cls) => {
    const n = document.createElement(tag);
    n.textContent = value;
    if (cls) n.className = cls;
    return n;
  };
  const send = (method, params) =>
    document.dispatchEvent(
      new CustomEvent("clauz3:send", { detail: { method, params } }),
    );
  const sameSet = (a, b) =>
    JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
  const running = () =>
    state.busy ||
    state.stopping ||
    (state.runs || []).some(
      (r) =>
        ![
          "completed",
          "failed",
          "refused",
          "cancelled",
          "approval_expired",
        ].includes(r.phase),
    );
  async function post(action, payload) {
    const response = await fetch(`/api/workspace/libraries/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok)
      throw new Error(
        typeof result.detail === "string"
          ? result.detail
          : "Could not complete this library operation.",
      );
    return result;
  }
  function controls() {
    $("libraries-refresh").disabled = busy;
    $("libraries-view")
      .querySelectorAll(".library-card button, .library-card input")
      .forEach((b) => (b.disabled = busy));
    $("library-menu-toggle").disabled = busy || running();
    $("library-menu-apply").disabled =
      busy ||
      running() ||
      pending === null ||
      (sameSet(pending, state.libraries || []) && !state.librariesChanged);
    $("libraries-continue").hidden = !state.librariesChanged;
    $("libraries-continue").disabled = busy || running();
  }
  // Settings a library's manifest declares (see clauz3.settings). Secrets are
  // write-only: the server never returns their values, so a saved secret can
  // only be replaced or cleared.
  const settingId = (domain, name) =>
    `setting-${domain.replace(/[^\w-]/g, "-")}-${name}`;
  const sourceText = {
    environment: "Set in environment (takes precedence)",
    store: "Saved",
    default: "Using default",
  };
  async function saveSetting(domain, name, payload, done) {
    if (busy) return;
    busy = true;
    controls();
    try {
      await post("setting", { domain, name, ...payload });
      // Reload: the server decides which libraries still need setup.
      await load();
      $("libraries-status").textContent = done;
    } catch (error) {
      $("libraries-status").textContent = error.message;
    } finally {
      busy = false;
      controls();
    }
  }
  const blocking = (s) =>
    ["invalid", "error"].includes(s.state) || (s.required && s.state === "missing");
  function settingRow(domain, status) {
    const { name } = status;
    const row = text("div", "", "library-credential");
    row.id = settingId(domain, name);
    const header = text("div", "", "library-credential-header");
    header.append(text("code", name));
    const label =
      status.state === "set"
        ? sourceText[status.source]
        : status.state === "missing"
          ? "Missing (required)"
          : status.state === "invalid"
            ? "Invalid"
            : status.state === "error"
              ? "Store unreadable"
              : "Not set (optional)";
    header.append(
      text(
        "span",
        label,
        status.state === "set"
          ? "profile-badge"
          : blocking(status)
            ? "library-problem"
            : "library-meta",
      ),
    );
    row.append(header, text("p", status.description, "library-meta"));
    if (status.problem && status.state !== "missing")
      row.append(text("p", status.problem, "library-problem"));
    const controlsRow = text("div", "", "library-credential-controls");
    let input;
    if (status.choices?.length) {
      input = document.createElement("select");
      // An environment value is not echoed; never pre-select something else.
      if (status.source === "environment") {
        const option = text("option", "Set in environment");
        option.value = "";
        input.append(option);
      }
      for (const choice of status.choices) {
        const option = text("option", choice);
        option.value = choice;
        input.append(option);
      }
      input.value =
        status.source === "environment"
          ? ""
          : status.value || status.default || status.choices[0];
    } else {
      input = document.createElement("input");
      input.type = status.secret ? "password" : status.format === "url" ? "url" : "text";
      input.setAttribute("autocomplete", "off");
      if (status.secret)
        input.placeholder =
          status.state === "set" ? "Replace secret value…" : "Paste secret value…";
      else {
        input.placeholder = status.default
          ? `Default: ${status.default}`
          : status.format === "url"
            ? "https://…"
            : "Value…";
        if (status.source === "store") input.value = status.value || "";
      }
    }
    input.setAttribute("aria-label", `Value for ${name}`);
    const save = text("button", status.source === "store" ? "Update" : "Save");
    save.setAttribute("aria-label", `Save ${name}`);
    save.addEventListener("click", () => {
      if (!input.value.trim()) return undefined;
      const saving = saveSetting(domain, name, { value: input.value }, `Saved ${name}.`);
      if (status.secret) input.value = "";
      return saving;
    });
    controlsRow.append(input, save);
    if (status.source === "store") {
      const clear = text("button", "Clear");
      clear.setAttribute("aria-label", `Clear ${name}`);
      clear.addEventListener("click", () =>
        saveSetting(domain, name, { unset: true }, `Cleared ${name}.`),
      );
      controlsRow.append(clear);
    }
    row.append(controlsRow);
    if (status.documentation && /^https?:\/\//.test(status.documentation)) {
      const link = text("a", "How to choose a value ↗");
      link.href = status.documentation;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      row.append(link);
    }
    return row;
  }
  const docsLink = (url, label) => {
    const link = text("a", label, "library-docs-link");
    if (url && /^https?:\/\//.test(url)) {
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    return link;
  };
  // While a consent flow is open in another tab, refresh until it ends.
  function pollConnections() {
    clearTimeout(connectPoll);
    connectPoll = setTimeout(async () => {
      await load();
      if (Object.values(connections).some((c) => c.pending)) pollConnections();
    }, 2000);
  }
  async function startConnect(info, scope, token) {
    if (busy) return;
    busy = true;
    controls();
    try {
      const result = await post("connect", {
        service: info.service,
        scope,
        ...(token === undefined ? {} : { token }),
      });
      if (result.url) {
        // The consent page opens in a new tab; the link stays on the card in
        // case the browser blocked the tab.
        const opened = window.open(result.url, "_blank", "noopener");
        connections[info.service] = { ...info, pending: true, url: result.url, opened: Boolean(opened) };
        $("libraries-status").textContent = `${result.grant}: finish in the consent page.`;
        pollConnections();
      } else {
        $("libraries-status").textContent =
          result.status === "connected"
            ? `Connected ${info.title} (${scope}).`
            : `${info.title} did not accept that token.`;
        await load();
      }
    } catch (error) {
      $("libraries-status").textContent = error.message;
    } finally {
      busy = false;
      controls();
      render();
    }
  }
  function connectionSection(manifest) {
    const service = manifest.auth.service;
    const info = connections[service] || {
      service,
      title: manifest.auth.title,
      kind: manifest.auth.kind,
      scopes: manifest.auth.scopes,
      granted: [],
      connected: false,
      installed: false,
      documentation: manifest.auth.documentation,
    };
    const section = text("section", "", "library-connection");
    section.id = `connect-${service}`;
    const header = text("div", "", "library-credential-header");
    header.append(text("h3", `Connection: ${info.title}`));
    header.append(
      text(
        "span",
        info.connected
          ? `Connected (${info.granted.join(", ")})`
          : info.pending
            ? "Waiting for consent…"
            : "Not connected",
        info.connected ? "profile-badge" : "library-meta",
      ),
    );
    section.append(header);
    const focus = focusConnect?.service === service ? focusConnect : null;
    if (focus)
      section.append(
        text("p", `A program needs ${info.title} ${focus.scope} access.`, "library-problem"),
      );
    if (info.outcome === "denied")
      section.append(text("p", "Access was not granted.", "library-meta"));
    else if (info.outcome === "not_connected")
      section.append(text("p", "The consent page was not finished in time.", "library-meta"));
    else if (info.outcome?.startsWith("error: "))
      section.append(text("p", info.outcome.slice(7), "library-problem"));
    const choices = text("fieldset", "", "library-connect-scopes");
    choices.append(text("legend", "Access to grant"));
    const scopes = info.scopes || [];
    const wanted =
      focus?.scope ||
      scopes.find((s) => !info.granted.includes(s.name))?.name ||
      scopes[0]?.name;
    for (const scope of scopes) {
      const label = text("label", "", "library-connect-scope");
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = `scope-${service}`;
      radio.value = scope.name;
      radio.checked = scope.name === wanted;
      const name = scope.includes?.length
        ? `${scope.name} (includes ${scope.includes.join(", ")})`
        : scope.name;
      label.append(radio, text("strong", ` ${name}`), text("span", ` — ${scope.description}`));
      choices.append(label);
    }
    section.append(choices);
    const row = text("div", "", "library-credential-controls");
    let tokenInput;
    if (info.kind === "token") {
      if (info.instructions) section.append(text("p", info.instructions, "library-setup-instructions"));
      tokenInput = document.createElement("input");
      tokenInput.type = "password";
      tokenInput.placeholder = "Paste access token…";
      tokenInput.setAttribute("aria-label", `Access token for ${info.title}`);
      tokenInput.setAttribute("autocomplete", "off");
      row.append(tokenInput);
    }
    const connect = text("button", info.connected ? "Change access" : "Connect", "primary");
    connect.setAttribute("aria-label", `Connect ${info.title}`);
    // A control that is not allowed stays visible, greyed out, with the reason.
    const allowed = info.installed && !info.pending;
    connect.disabled = busy || !allowed;
    connect.addEventListener("click", () => {
      const scope = choices.querySelector("input:checked")?.value;
      if (!scope) return;
      if (tokenInput && !tokenInput.value.trim()) {
        $("libraries-status").textContent = "Paste the access token first.";
        return;
      }
      startConnect(info, scope, tokenInput ? tokenInput.value : undefined);
    });
    row.append(connect);
    if (info.connected) {
      const disconnect = text("button", "Disconnect");
      disconnect.setAttribute("aria-label", `Disconnect ${info.title}`);
      disconnect.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        controls();
        try {
          const result = await post("disconnect", { service });
          $("libraries-status").textContent = result.providerError
            ? `Disconnected ${info.title} here, but the provider did not confirm revocation (${result.providerError}). Revoke access in its own settings too.`
            : `Disconnected ${info.title}.`;
          await load();
        } catch (error) {
          $("libraries-status").textContent = error.message;
        } finally {
          busy = false;
          controls();
        }
      });
      row.append(disconnect);
    }
    section.append(row);
    if (!info.installed)
      section.append(text("p", "Install this library to connect it.", "library-meta"));
    if (info.pending && info.url) {
      const consent = docsLink(info.url, "Open the consent page ↗");
      section.append(consent);
    }
    section.append(
      docsLink(info.documentation, "What connecting grants ↗"),
      text(
        "p",
        "Clauz3 keeps the token outside the workspace; programs and the agent never see it.",
        "library-meta",
      ),
    );
    if (focus) setTimeout(() => section.scrollIntoView({ block: "center" }), 0);
    return section;
  }
  function settingsSection(library) {
    const domains = library.domains.filter((d) => settings[d]?.length);
    if (!domains.length) return null;
    const section = text("section", "", "library-settings");
    section.append(text("h3", "Settings"));
    section.append(
      text(
        "p",
        "Stored by Clauz3 on this computer, outside the workspace, and read only by this library's trusted code. Agents never see them. An environment variable of the same name takes precedence.",
        "library-meta",
      ),
    );
    for (const domain of domains) {
      if (domains.length > 1 || library.domains.length > 1)
        section.append(
          text("h4", library.manifests?.find((m) => m.name === domain)?.title || domain),
        );
      for (const status of settings[domain]) section.append(settingRow(domain, status));
    }
    return section;
  }
  // A greyed card says why and links to the first setting to fix.
  function setupNotice(library) {
    const domains = library.domains.filter((d) => setup[d]);
    if (!library.installed || !domains.length) return null;
    const notice = text("div", "", "library-setup-needed");
    notice.setAttribute("role", "status");
    notice.append(text("strong", "Needs setup. "));
    notice.append(
      text("span", "Its tools fail until these settings are set, and agents are told it is unavailable. "),
    );
    for (const domain of domains) {
      for (const status of (settings[domain] || []).filter(blocking)) {
        const link = text("a", `Set ${status.name}`);
        link.href = `#${settingId(domain, status.name)}`;
        link.addEventListener("click", (event) => {
          event.preventDefault?.();
          const target = document.getElementById(settingId(domain, status.name));
          target.scrollIntoView?.({ block: "center" });
          target.querySelector?.("input, select")?.focus();
        });
        notice.append(link);
      }
    }
    return notice;
  }
  function requirements(container, values, manifests = []) {
    const structured = manifests.filter(m => m.requirements);
    if (!values.length && !structured.length) return;
    const detail = text("details", "", "library-requirements");
    detail.append(text("summary", "Setup requirements"));
    detail.append(text("p", "These are setup instructions, not a verification that this environment is ready."));
    const step = (title, description, instructions, url, permissions = [], appliesTo = [], creds = []) => {
      const section = text("section", "", "library-setup-step");
      section.append(text("h4", title), text("p", description));
      if (instructions) section.append(text("p", instructions, "library-setup-instructions"));
      if (appliesTo.length) section.append(text("p", `Used by: ${appliesTo.join(", ")}`));
      if (permissions.length) section.append(text("p", `Permissions: ${permissions.join("; ")}`));
      if (creds.length)
        section.append(text("p", `Settings: ${creds.join(", ")}`));
      if (url && /^https?:\/\//.test(url)) {
        const link = text("a", "Setup documentation ↗");
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        section.append(link);
      }
      detail.append(section);
    };
    for (const manifest of structured) {
      const req = manifest.requirements;
      if (req.python?.length) step("Python packages", req.python.join(", "),
        "Install these in the Python environment that runs Clauz3. Library installation does not install Python packages.");
      for (const tool of req.tools || []) step(`External tool: ${tool.name}`, tool.description, tool.instructions, tool.documentation);
      for (const setup of req.setup || []) step(`${setup.kind[0].toUpperCase() + setup.kind.slice(1)}: ${setup.title}`, setup.description, setup.instructions, setup.documentation, setup.permissions, setup.applies_to, setup.credentials || []);
    }
    if (!structured.length) for (const requirement of values) detail.append(text("p", requirement));
    container.append(detail);
  }
  function mockLabel(metadata) {
    if (!metadata?.declared_mock?.length) return "";
    return metadata.kind === "mock" ? "🧪 Mock" : "🧪 Mixed";
  }
  function mockBadge(metadata) {
    const label = mockLabel(metadata);
    if (!label) return null;
    const badge = text("span", label, "profile-badge mock-badge");
    badge.title =
      "The author marks these tools as simulations. This label does not enforce isolation; review the implementation for details.";
    return badge;
  }
  function showMockDeclarations(metadata) {
    const badge = mockBadge(metadata);
    if (!badge && !metadata?.errors?.length) return;
    const panel = text("details", "", "library-mock-declarations");
    panel.append(
      text(
        "summary",
        badge ? mockLabel(metadata) : "Source inspection details",
      ),
    );
    if (badge) {
      panel.append(text("p", badge.title, "library-meta"));
      for (const name of metadata.declared_mock || [])
        panel.append(text("p", name));
    }
    for (const error of metadata.errors || [])
      panel.append(text("p", error, "library-meta"));
    $("library-review-content").append(panel);
  }
  // Domains are what chips and the message-box menu show; the source is
  // listed under the name.
  const libraryName = (library) => library.title || library.domains.join(", ") || library.source;
  function defaultToggle(domain, name) {
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.setAttribute("role", "switch");
    toggle.checked = selected.includes(domain);
    toggle.setAttribute("aria-label", `Use ${name} in new conversations`);
    toggle.title = "Use in new conversations";
    toggle.addEventListener("change", () =>
      saveDefault(
        toggle.checked
          ? [...new Set([...selected, domain])]
          : selected.filter((d) => d !== domain),
      ),
    );
    return toggle;
  }
  function libraryCard(library) {
    const isInstalled = library.installed;
    const needsSetup = isInstalled && library.domains.some((d) => setup[d]);
    const card = text(
      "article",
      "",
      isInstalled
        ? needsSetup
          ? "library-card needs-setup"
          : "library-card"
        : "library-card not-installed",
    );
    const heading = text("div", "", "library-card-heading");
    heading.append(text("h2", libraryName(library)));
    if (isInstalled) {
      if (library.domains.length === 1)
        heading.append(defaultToggle(library.domains[0], libraryName(library)));
    } else {
      const install = text("button", "Install", "primary");
      install.setAttribute("aria-label", `Review install ${library.source}`);
      install.addEventListener("click", () =>
        prepare("install", library.source, ""),
      );
      heading.append(install);
    }
    card.append(heading);
    if (isInstalled && library.domains.length > 1) {
      card.append(text("p", "Services for new conversations", "library-meta"));
      for (const domain of library.domains) {
        const name = library.manifests?.find((m) => m.name === domain)?.title || domain;
        const row = text("label", "", "library-card-heading");
        row.append(text("span", name), defaultToggle(domain, name));
        card.append(row);
      }
    }
    const origin =
      library.visibility === "bundled"
        ? "Bundled"
        : library.visibility === "global"
          ? "User-wide"
          : library.visibility === "project" ? "Project copy" : "Repository";
    card.append(
      text(
        "p",
        [
          library.source,
          origin,
          ...(library.dependencies.length
            ? [`needs ${library.dependencies.join(", ")}`]
            : []),
        ].join(" · "),
        "library-meta",
      ),
      text("p", library.description, "library-description"),
    );
    // The server appends the copy's age when the registry could not be
    // refreshed, so stale accreditation never reads as current.
    if (library.accreditation)
      card.append(text("p", `Registry: ${library.accreditation}`, "library-meta"));
    const tags = text("div", "", "library-tags");
    if (library.domains.some((d) => active.includes(d)))
      tags.append(text("span", "In use", "profile-badge"));
    for (const domain of library.domains) {
      const badge = isInstalled && mockBadge(mockDeclarations[domain]);
      if (badge) tags.append(badge);
    }
    if (needsSetup) tags.append(text("span", "Needs setup", "profile-badge setup-badge"));
    if (tags.children.length) card.append(tags);
    const notice = setupNotice(library);
    if (notice) card.append(notice);
    // A library that cannot be loaded refuses every program while selected.
    for (const message of [
      ...(library.warnings || []),
      ...(isInstalled ? library.domains.map((d) => problems[d]).filter(Boolean) : []),
    ]) {
      const notice = text("p", message, "library-problem");
      notice.setAttribute("role", "alert");
      card.append(notice);
    }
    for (const manifest of library.manifests || []) {
      const overview = text("details", "", "library-overview");
      overview.append(text("summary", library.domains.length > 1 ? `About ${manifest.title}` : "About this library"), text("p", manifest.description, "library-overview-description"));
      card.append(overview);
    }
    for (const manifest of library.manifests || [])
      if (manifest.auth) card.append(connectionSection(manifest));
    const section = settingsSection(library);
    if (section) card.append(section);
    requirements(card, library.requirements, library.manifests);
    const actions = text("div", "", "library-actions");
    if (isInstalled) {
      const inspect = text("button", "Details");
      inspect.setAttribute("aria-label", `Details for ${library.source}`);
      inspect.addEventListener("click", () => inspectLibrary(library));
      const update = text("button", "Review update");
      update.setAttribute("aria-label", `Review update ${library.source}`);
      update.addEventListener("click", () =>
        prepare("update", library.source, ""),
      );
      actions.append(inspect);
      if (!library.source.startsWith("project:")) actions.append(update);
      for (const domain of library.domains) {
        const remove = text(
          "button",
          library.domains.length > 1 ? `Remove ${domain}` : "Remove",
        );
        remove.setAttribute("aria-label", `Remove ${domain}`);
        remove.addEventListener("click", () => prepare("remove", "", domain));
        actions.append(remove);
      }
    }
    if (actions.children.length) card.append(actions);
    return card;
  }
  function render() {
    const query = $("library-search").value.trim().toLowerCase();
    // Installed domains no catalogue entry provides still get a card.
    const provided = new Set(catalog.flatMap((lib) => lib.domains));
    const libraries = [
      ...catalog,
      ...installed
        .filter((d) => !provided.has(d))
        .map((domain) => ({
          source: domain,
          domains: [domain],
          dependencies: [],
          requirements: [],
          description: "Installed in this project.",
          visibility: "project",
          installed: true,
        })),
    ]
      .filter((lib) => filter === "all" || lib.installed)
      .filter(
        (lib) => filter !== "settings" || lib.domains.some((d) => settings[d]?.length),
      )
      .filter((lib) =>
        [lib.source, lib.title, lib.description, ...lib.domains]
          .join(" ")
          .toLowerCase()
          .includes(query),
      )
      .sort(
        (a, b) =>
          Number(b.installed) - Number(a.installed) ||
          (filter === "settings" &&
            Number(b.domains.some((d) => setup[d])) -
              Number(a.domains.some((d) => setup[d]))) ||
          libraryName(a).localeCompare(libraryName(b)),
      );
    const list = $("library-list");
    list.replaceChildren(...libraries.map(libraryCard));
    if (!list.children.length)
      list.append(
        text(
          "p",
          filter === "installed" && !installed.length
            ? "No libraries installed. Show all libraries to install one."
            : filter === "settings"
              ? "No installed library has settings."
              : "No matching libraries.",
          "muted",
        ),
      );
    for (const name of ["all", "installed", "settings"])
      $(`library-filter-${name}`).setAttribute(
        "aria-pressed",
        String(filter === name),
      );
    renderMenu();
    controls();
  }
  function renderChips() {
    $("libraries").replaceChildren(
      ...(state.libraries || []).map((name) => {
        const chip = text("li", name);
        const badge = mockBadge(mockDeclarations[name]);
        if (badge) {
          chip.className = "mock-library";
          chip.append(badge);
        }
        return chip;
      }),
    );
    if (!(state.libraries || []).length)
      $("libraries").append(text("li", "No libraries", "empty"));
  }
  function renderMenu() {
    if (pending === null) return;
    const list = $("library-menu-list");
    list.replaceChildren();
    const current = state.libraries || [];
    for (const domain of [...new Set([...installed, ...current])].sort()) {
      const item = text("li", "");
      const label = text("label", "");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.setAttribute("role", "switch");
      check.checked = pending.includes(domain);
      check.disabled = !installed.includes(domain);
      check.addEventListener("change", () => {
        pending = check.checked
          ? [...new Set([...pending, domain])]
          : pending.filter((d) => d !== domain);
        confirming = false;
        renderMenu();
        controls();
      });
      const was = current.includes(domain);
      const name = text("span", domain);
      const badge = mockBadge(mockDeclarations[domain]);
      if (badge) name.append(badge);
      label.append(name);
      if (!installed.includes(domain))
        label.append(text("span", "not installed", "library-meta"));
      else if (problems[domain])
        label.append(text("span", "cannot be loaded", "library-problem"));
      else if (setup[domain]) {
        // Selectable, but its tools fail until set up: say so, and link there.
        item.className = "needs-setup";
        item.title = setup[domain];
        const link = text("a", "needs setup", "library-problem");
        link.href = "/ui/libraries";
        label.append(link);
      }
      else if (check.checked !== was)
        label.append(
          text("span", check.checked ? "will be added" : "will be removed", "change"),
        );
      label.append(check);
      item.append(label);
      list.append(item);
    }
    if (!list.children.length)
      list.append(text("li", "No libraries installed yet.", "library-meta"));
    $("library-confirm").hidden = !confirming;
    $("library-menu-apply").textContent = confirming ? "Add and continue" : "Apply";
  }
  function openMenu(domains) {
    pending = [...domains];
    confirming = false;
    $("library-menu").hidden = false;
    $("library-menu-toggle").setAttribute("aria-expanded", "true");
    renderMenu();
    controls();
    load();
  }
  function closeMenu() {
    pending = null;
    confirming = false;
    $("library-menu").hidden = true;
    $("library-menu-toggle").setAttribute("aria-expanded", "false");
    controls();
  }
  async function load() {
    try {
      const response = await fetch("/api/workspace/libraries", {
        cache: "no-store",
      });
      const result = await response.json();
      if (!response.ok)
        throw new Error(result.detail || "Could not load libraries.");
      catalog = result.catalog;
      installed = result.installed;
      $("library-count").textContent = installed.length ? String(installed.length) : "";
      active = result.active;
      mockDeclarations = result.mockDeclarations || {};
      problems = result.problems || {};
      connections = result.connections || {};
      settings = result.settings || {};
      setup = result.setup || {};
      selected = result.selected;
      renderChips();
      render();
    } catch (error) {
      $("libraries-status").textContent = error.message;
    }
  }
  function showReview(title) {
    reviewId = null;
    $("library-review-title").textContent = title;
    $("library-review-content").replaceChildren();
    $("library-review-status").textContent = "Loading…";
    $("library-review-apply").hidden = true;
    modal.showModal();
  }
  function showApi(values) {
    const disclosure = text("details", "");
    disclosure.append(text("summary", "Tools and contracts"));
    for (const value of values) disclosure.append(text("pre", value));
    if (!values.length)
      disclosure.append(text("p", "No public API entries found."));
    $("library-review-content").append(disclosure);
  }
  async function inspectLibrary(library) {
    if (busy) return;
    busy = true;
    controls();
    showReview(library.source);
    try {
      const result = await post("inspect", { source: library.source });
      showMockDeclarations(result.mockDeclarations);
      showApi(result.api);
      $("library-review-status").textContent = "Installed copy";
    } catch (error) {
      $("library-review-status").textContent = error.message;
    } finally {
      busy = false;
      controls();
    }
  }
  async function prepare(action, source, domain) {
    if (busy) return;
    busy = true;
    controls();
    showReview(action === "remove" ? `Remove ${domain}` : source);
    $("library-review-status").textContent =
      action === "remove" ? "Preparing removal…" : "Preparing library…";
    try {
      const result = await post("prepare", { action, source, domain });
      reviewId = result.id;
      const content = $("library-review-content");
      showMockDeclarations(result.mockDeclarations);
      content.append(
        text(
          "p",
          action === "remove"
            ? "Remove this library from the project? A backup will be kept."
            : "Installing makes this code trusted in this project. Review it before continuing.",
          "view-intro",
        ),
      );
      for (const change of result.changes) {
        const item = text("div", "", "library-change");
        item.append(
          text("h3", change.domain),
          text(
            "p",
            `${change.added.length} added · ${change.changed.length} changed · ${change.removed.length} removed`,
          ),
        );
        const files = text("details", "");
        files.append(
          text("summary", "Changed files"),
          text(
            "pre",
            [
              ...change.added.map((f) => `+ ${f}`),
              ...change.changed.map((f) => `~ ${f}`),
              ...change.removed.map((f) => `− ${f}`),
            ].join("\n") || "Files already match this source.",
          ),
        );
        item.append(files);
        content.append(item);
      }
      for (const warning of result.warnings || []) {
        content.append(text("p", warning, "view-intro"));
      }
      requirements(content, result.requirements, result.manifests);
      if (action !== "remove") {
        showApi(result.api);
        const code = text("details", "");
        code.append(text("summary", "Implementation source"));
        for (const value of result.sourceCode) code.append(text("pre", value));
        content.append(code);
      }
      const conflict = result.domains.some((d) =>
        active.some(
          (a) => a === d || a.startsWith(d + "/") || d.startsWith(a + "/"),
        ),
      );
      $("library-review-status").textContent = conflict
        ? "Stop the current conversation before applying this change. Then review it again."
        : "";
      $("library-review-apply").textContent =
        action === "remove"
          ? "Remove library"
          : action === "update"
            ? "Update library"
            : "Install library";
      $("library-review-apply").hidden = false;
      $("library-review-apply").disabled = conflict;
    } catch (error) {
      $("library-review-status").textContent = error.message;
    } finally {
      busy = false;
      controls();
    }
  }
  async function close() {
    if (busy) return;
    busy = true;
    controls();
    modal.close();
    reviewId = null;
    try {
      await post("discard", {});
    } catch (error) {
      $("libraries-status").textContent = error.message;
    } finally {
      busy = false;
      controls();
    }
  }
  $("library-review-close").addEventListener("click", close);
  $("library-review-cancel").addEventListener("click", close);
  modal.addEventListener("cancel", (event) => {
    event.preventDefault();
    close();
  });
  $("library-review-apply").addEventListener("click", async () => {
    if (busy || !reviewId) return;
    busy = true;
    controls();
    $("library-review-apply").disabled = true;
    $("library-review-status").textContent = "Applying…";
    try {
      const result = await post("apply", { id: reviewId });
      modal.close();
      reviewId = null;
      $("libraries-status").textContent =
        `${result.domains.join(", ")} ${result.action === "remove" ? "removed" : "installed"}.`;
      $("libraries-status").title = result.backup
        ? `Backup: ${result.backup}`
        : "";
      await load();
    } catch (error) {
      $("library-review-status").textContent = error.message;
    } finally {
      busy = false;
      controls();
    }
  });
  async function saveDefault(domains) {
    if (busy) return;
    busy = true;
    controls();
    try {
      const result = await post("select", { domains });
      selected = result.selected;
      $("libraries-status").textContent = selected.length
        ? `New conversations start with: ${selected.join(", ")}.`
        : "New conversations start with no libraries.";
    } catch (error) {
      $("libraries-status").textContent = error.message;
    } finally {
      busy = false;
      render();
    }
  }
  for (const name of ["all", "installed", "settings"])
    $(`library-filter-${name}`).addEventListener("click", () => {
      filter = name;
      render();
    });
  $("libraries-refresh").addEventListener("click", load);
  $("library-search").addEventListener("input", render);
  $("library-menu-toggle").addEventListener("click", () =>
    pending === null ? openMenu(state.libraries || []) : closeMenu(),
  );
  $("library-menu-cancel").addEventListener("click", closeMenu);
  $("library-menu-apply").addEventListener("click", () => {
    send("clauz3/libraries", { domains: pending, confirm: confirming });
    $("library-menu-apply").disabled = true;
  });
  $("library-confirm-new").addEventListener("click", () => {
    send("clauz3/new", { domains: pending });
    closeMenu();
  });
  $("libraries-continue").addEventListener("click", () =>
    send("clauz3/libraries", { domains: state.libraries || [] }),
  );
  document.addEventListener("clauz3:confirm-libraries", (event) => {
    const { domains, added, updated } = event.detail;
    if (pending === null) openMenu(domains);
    pending = domains;
    confirming = true;
    $("library-confirm-title").textContent = added.length
      ? `Add ${added.join(", ")} to this conversation?`
      : "Continue with the updated library files?";
    if (added.length && updated)
      $("library-confirm-title").textContent += " Some library files also changed.";
    renderMenu();
    controls();
  });
  document.addEventListener("clauz3:libraries", load);
  // A run that failed "not connected (scope)" offers this card, never a command.
  document.addEventListener("clauz3:connect", (event) => {
    focusConnect = event.detail;
    filter = "all";
    document.querySelector('.sidebar nav a[href="/ui/libraries"]')?.click();
    render();
  });
  document.addEventListener("clauz3:state", (event) => {
    const previous = state.conversationId + (state.libraries || []).join();
    state = event.detail;
    // Libraries a running conversation uses cannot be updated or removed.
    active = state.ended ? [] : state.libraries || [];
    renderChips();
    if (
      pending !== null &&
      previous !== state.conversationId + (state.libraries || []).join()
    )
      closeMenu();
    controls();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && pending !== null) closeMenu();
  });
  load();
})();
