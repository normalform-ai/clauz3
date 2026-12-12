import assert from "node:assert/strict";
import { test } from "node:test";
import "../../src/clauz3/approvals/web/approval-wait.js";

const { waitText, tick } = globalThis.clauz3ApprovalWait;

test("the remaining wait reads like the server-rendered card", () => {
  assert.equal(waitText(299.2), "Waiting for a decision: 5 min left");
  assert.equal(waitText(61), "Waiting for a decision: 2 min left");
  assert.equal(waitText(59.5), "Waiting for a decision: 60 s left");
  assert.equal(waitText(0.4), "Waiting for a decision: 1 s left");
  assert.equal(waitText(0), "Approval time has run out.");
});

test("tick updates every card that carries an expiry", () => {
  const node = { dataset: { expiresAt: "1000" }, textContent: "" };
  tick({ querySelectorAll: () => [node] }, 880);
  assert.equal(node.textContent, "Waiting for a decision: 2 min left");
  tick({ querySelectorAll: () => [node] }, 1001);
  assert.equal(node.textContent, "Approval time has run out.");
});
