/* Workspace edit: the per-conversation mode control and its badge. */
(() => {
  const DOCS = "https://normalform-ai.github.io/clauz3/reference/cli/#workspace-edit";
  const EDITORS = {
    claude: "Read/Edit/Write",
    pi: "read_file/write_file/edit_file",
  };

  // What the control and badge show for a conversation state.
  globalThis.clauz3WorkspaceEdit = (state) => {
    const providers = state.providers || [];
    const agent = state.agent || "claude";
    const provider = providers.find((p) => p.id === agent);
    const support = provider?.workspaceEdit || {
      available: false,
      reason: "Workspace edit is not offered for this agent.",
      docs: DOCS,
    };
    const on = Boolean(state.workspaceEdit);
    const started = Boolean(state.turn);
    const label = provider?.label || agent;
    return {
      visible: providers.length > 0,
      checked: on,
      // The mode is chosen before the first message, like the agent.
      disabled: !support.available || started,
      unavailable: !support.available,
      title: !support.available
        ? `${label}: ${support.reason}`
        : started
          ? "Start a new conversation to change the mode."
          : "Let the agent edit files inside the project with its own editor. "
            + "Protected paths stay blocked; every other effect still needs a proof.",
      why: support.available ? "" : `Why not for ${label}?`,
      docs: support.docs || DOCS,
      badge: on
        ? `Workspace edit · ${EDITORS[agent] || "its editor"} inside the project; protected paths blocked`
        : "",
    };
  };

  // The switch after a server notice: the live conversation's tier, since a
  // refused New changes nothing.
  globalThis.clauz3WorkspaceEditAfterNotice = (state) => Boolean(state.workspaceEdit);

  // The tier New asks for: the current one, where it is still offered, so a
  // conversation stranded in an unavailable tier can always be replaced.
  globalThis.clauz3WorkspaceEditForNew = (state) =>
    Boolean(state.workspaceEdit)
    && Boolean((state.providers || []).find((p) => p.id === (state.agent || "claude"))
      ?.workspaceEdit?.available);

  // Whether a new conversation with ``agent`` may keep workspace edit on.
  globalThis.clauz3WorkspaceEditAllowed = (state, agent) =>
    Boolean((state.providers || []).find((p) => p.id === agent)?.workspaceEdit?.available);
})();
