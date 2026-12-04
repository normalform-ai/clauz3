/* Separate the run lifecycle from the last individual proof obligation. */
globalThis.clauz3RunStatus = (run) => {
  const messages = {
    checking: "Checking the program before requesting approval.",
    proving: "Checking every declared guarantee.",
    submitting_approval: "Checks passed. Preparing the approval request.",
    awaiting_approval: "Checks passed. Waiting for your decision.",
    executing: "Checks passed. Running the approved action.",
    completed: "Checks passed. The approved action completed successfully.",
    refused: "The action did not run.",
    approval_expired: "Approval wasn't given in time. Nothing ran.",
    failed: "The action failed. Review the diagnostics below.",
    cancelled: "The run was stopped. Review diagnostics for execution details.",
  };
  return {
    summary: messages[run.phase] || "Run status unavailable.",
    reason: run.reason || "",
    diagnostics: [
      run.description ? `Last check: ${run.description}` : "",
      run.predicate ? `Expression: ${run.predicate}` : "",
      run.conclusion ? `Proof conclusion: ${run.conclusion}` : "",
      run.result ? `Internal result: ${run.result}` : "",
      run.deadline === "cpu"
        ? `Deadline: the ${run.proof_timeout_seconds}s CPU budget ran out (not a disproof)`
        : "",
      run.deadline === "wall"
        ? `Deadline: the ${run.proof_wall_timeout_seconds}s wall-clock backstop ran out (not a disproof)`
        : "",
      run.cpu_seconds !== undefined ? `CPU time: ${run.cpu_seconds}s` : "",
      run.approval_wait_seconds !== undefined
        ? `Waited for approval: ${Math.round(run.approval_wait_seconds)}s`
        : "",
      run.exit_code !== undefined ? `Exit code: ${run.exit_code}` : "",
    ].filter(Boolean).join("\n"),
  };
};
