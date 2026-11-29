import assert from "node:assert/strict";
import { test } from "node:test";
import "../../src/clauz3/sessions/web/queue.js";

const queue = globalThis.clauz3Queue;

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.listeners = {};
    this.dataset = {};
    this.hidden = false;
    this.value = "";
    this.textContent = "";
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) {
    this.children = children;
    if (children.every((c) => typeof c === "string")) this.textContent = children.join("");
  }
  setAttribute() {}
  focus() {}
}
const document = { createElement: (tag) => new Element(tag) };

function buttons(node, label) {
  const found = [];
  const walk = (n) => {
    if (n instanceof Element) {
      if (n.tag === "button" && n.textContent === label) found.push(n);
      n.children.forEach(walk);
    }
  };
  walk(node);
  return found;
}

function setup() {
  const container = new Element("div");
  const sent = [];
  const send = (method, params) => sent.push({ method, params });
  return { container, sent, send };
}

const items = [
  { id: "a", text: "first", position: 1 },
  { id: "b", text: "second", position: 2 },
];

test("queued messages render as dimmed bubbles in order, hidden when empty", () => {
  const { container, send } = setup();
  queue.render(container, items, send, document);
  assert.equal(container.hidden, false);
  assert.deepEqual(container.children.map((n) => n.body.textContent), ["first", "second"]);
  assert.ok(container.children.every((n) => n.className === "user-message queued"));
  assert.equal(container.children[1].label.textContent, "Queued · 2");
  queue.render(container, [], send, document);
  assert.equal(container.hidden, true);
  assert.equal(container.children.length, 0);
});

test("Cancel sends the message's id; it never reaches the composer", () => {
  const { container, sent, send } = setup();
  queue.render(container, items, send, document);
  buttons(container.children[1], "Cancel")[0].listeners.click();
  assert.deepEqual(sent, [{ method: "clauz3/queue_cancel", params: { id: "b" } }]);
});

test("Edit survives state updates and saves the new text", () => {
  const { container, sent, send } = setup();
  queue.render(container, items, send, document);
  const bubble = container.children[0];
  buttons(bubble, "Edit")[0].listeners.click();
  const field = bubble.children[0];
  assert.equal(field.value, "first");
  field.value = "first, edited";
  // The head moves up a place while it is being edited.
  queue.render(container, [{ ...items[0], position: 1 }], send, document);
  assert.equal(container.children[0], bubble);
  assert.equal(bubble.children[0], field);
  buttons(bubble, "Save")[0].listeners.click();
  assert.deepEqual(sent, [
    { method: "clauz3/queue_edit", params: { id: "a", text: "first, edited" } },
  ]);
  assert.equal(bubble.body.textContent, "first, edited");
});

test("a repeated state update never moves the bubbles, so an edit keeps focus", () => {
  const { container, send } = setup();
  queue.render(container, items, send, document);
  let moves = 0;
  const replace = container.replaceChildren.bind(container);
  container.replaceChildren = (...children) => { moves += 1; replace(...children); };
  queue.render(container, items, send, document);
  queue.render(container, items.map((i) => ({ ...i, text: `${i.text}!` })), send, document);
  assert.equal(moves, 0);
  queue.render(container, [items[1]], send, document);
  assert.equal(moves, 1);
});

test("a bubble whose message was sent or cancelled is dropped", () => {
  const { container, send } = setup();
  queue.render(container, items, send, document);
  const second = container.children[1];
  queue.render(container, [{ ...items[1], position: 1 }], send, document);
  assert.deepEqual(container.children, [second]);
  assert.equal(second.label.textContent, "Queued · 1");
});

test("Stop offers to clear the queue only when something is queued", () => {
  assert.equal(queue.clearLabel(0), "");
  assert.equal(queue.clearLabel(1), "Also clear 1 queued message");
  assert.equal(queue.clearLabel(3), "Also clear 3 queued messages");
});

test("a held mailbox offers to send what is waiting", () => {
  assert.equal(queue.resumeLabel(0), "");
  assert.equal(queue.resumeLabel(1), "Send 1 queued message");
  assert.equal(queue.resumeLabel(2), "Send 2 queued messages");
});

test("the send button queues while the agent is busy", () => {
  assert.equal(queue.sendLabel(true), "Queue ↑");
  assert.equal(queue.sendLabel(false), "Send ↑");
});
