/* The conversation's mailbox: messages sent while the agent is busy. The
   server owns the queue; this only shows it and sends Cancel, Edit and Clear. */
globalThis.clauz3Queue = {
  /* The Stop offer: "Also clear 2 queued messages", or "" with none queued. */
  clearLabel(count) {
    if (!count) return "";
    return `Also clear ${count} queued ${count === 1 ? "message" : "messages"}`;
  },

  /* A held mailbox (restored, or behind a failed turn) waits for this. */
  resumeLabel(count) {
    if (!count) return "";
    return `Send ${count} queued ${count === 1 ? "message" : "messages"}`;
  },

  /* Send queues while a turn or run is active; it never waits for one. */
  sendLabel(busy) {
    return busy ? "Queue ↑" : "Send ↑";
  },

  /* Render `queue` as dimmed bubbles in `container`. A bubble being edited
     keeps its node, so the server's frequent state updates never discard it. */
  render(container, queue, send, document = globalThis.document) {
    const nodes = (container.queued ??= new Map());
    const make = (tag, value, cls) => {
      const node = document.createElement(tag);
      if (value) node.textContent = value;
      if (cls) node.className = cls;
      return node;
    };
    const bubble = (item) => {
      const node = make("div", "", "user-message queued");
      node.dataset.id = item.id;
      node.body = make("div", item.text);
      node.label = make("span", "", "queued-label");
      const actions = make("div", "", "message-actions");
      const edit = make("button", "Edit", "link-button");
      const cancel = make("button", "Cancel", "link-button");
      edit.type = cancel.type = "button";
      cancel.addEventListener("click", () =>
        send("clauz3/queue_cancel", { id: item.id }),
      );
      edit.addEventListener("click", () => {
        node.editing = true;
        const field = make("textarea", "", "queued-edit");
        field.value = node.text;
        field.setAttribute("aria-label", "Edit queued message");
        const save = make("button", "Save", "link-button");
        const discard = make("button", "Discard", "link-button");
        save.type = discard.type = "button";
        const done = () => {
          node.editing = false;
          node.body.replaceChildren(node.text);
          node.replaceChildren(node.body, node.label, actions);
        };
        save.addEventListener("click", () => {
          node.text = field.value;
          send("clauz3/queue_edit", { id: item.id, text: field.value });
          done();
        });
        discard.addEventListener("click", done);
        const editing = make("div", "", "message-actions");
        editing.append(save, discard);
        node.replaceChildren(field, editing);
        field.focus();
      });
      actions.append(edit, cancel);
      node.append(node.body, node.label, actions);
      return node;
    };
    const current = new Set(queue.map((item) => item.id));
    for (const id of [...nodes.keys()])
      if (!current.has(id)) nodes.delete(id);
    const rendered = queue.map((item) => {
      if (!nodes.has(item.id)) nodes.set(item.id, bubble(item));
      const node = nodes.get(item.id);
      if (!node.editing && node.text !== item.text) {
        node.text = item.text;
        node.body.replaceChildren(item.text);
      }
      node.label.textContent = `Queued · ${item.position}`;
      return node;
    });
    // Moving a node drops focus, so only reorder when the set changed.
    const unchanged =
      container.children.length === rendered.length &&
      rendered.every((node, index) => container.children[index] === node);
    if (!unchanged) container.replaceChildren(...rendered);
    container.hidden = rendered.length === 0;
  },
};
