/* Keep an approval card's remaining wait current between polls. The service
   renders <p data-expires-at="epoch seconds"> with the same wording
   (clauz3.approvals.service._time_left). */
(() => {
  const left = (seconds) =>
    seconds > 60
      ? `${Math.ceil(seconds / 60)} min`
      : `${Math.max(1, Math.ceil(seconds))} s`;
  const waitText = (seconds) =>
    seconds > 0
      ? `Waiting for a decision: ${left(seconds)} left`
      : "Approval time has run out.";
  const tick = (root, now = Date.now() / 1000) => {
    for (const node of root.querySelectorAll("[data-expires-at]"))
      node.textContent = waitText(Number(node.dataset.expiresAt) - now);
  };
  globalThis.clauz3ApprovalWait = { waitText, tick };
  if (globalThis.document?.querySelectorAll)
    setInterval(() => tick(document), 1000);
})();
