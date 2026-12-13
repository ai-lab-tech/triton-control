const crypto = require("node:crypto");
const { request } = require("./build-client");

async function passingChoice({vscode, context, isDisposed}, connection, taskId, choice, validation) {
  if (choice.reviewAttempt) {
    await vscode.window.showInformationMessage("Open this task in Triton Control and review the model answer before publishing.");
    return;
  }
  const stateKey = "publish.validation." + taskId + "." + choice.identity;
  const evidence = validation.attempts?.find(attempt => attempt.id === choice.passingAttempt)?.result;
  if (choice.passingAttempt && (!evidence || Date.parse(evidence.envelope?.validUntil) > Date.now())) {
    await context.workspaceState.update(stateKey, undefined);
    return choice;
  }
  const route = "/api/preparation-tasks/" + taskId + "/workspace-validation";
  return vscode.window.withProgress({
    location: vscode.ProgressLocation.Notification, title: "Waiting for model validation (Cancel stops waiting)", cancellable: true,
  }, async (_, cancellation) => {
    const pending = context.workspaceState.get(stateKey);
    let runId = pending?.runId;
    if (!runId) {
      const key = typeof pending === "string" ? pending : crypto.randomUUID();
      await context.workspaceState.update(stateKey, key);
      const run = await request(connection, route, {method: "POST", body: {identity: choice.identity}, key});
      runId = run.id;
      await context.workspaceState.update(stateKey, {runId});
    }
    while (!isDisposed() && !cancellation.isCancellationRequested) {
      const latest = await request(connection, route);
      const current = latest.choices.find(c => c.identity === choice.identity);
      const attempt = latest.attempts.find(a => a.id === runId);
      if (!current || !attempt || ["succeeded", "failed", "cancelled"].includes(attempt.state)) {
        await context.workspaceState.update(stateKey, undefined);
        if (current?.reviewAttempt === runId) {
          await vscode.window.showInformationMessage("Review the model answer in the task before publishing.");
          return;
        }
        if (current?.passingAttempt === runId && attempt?.result.envelope) return current;
        throw new Error("Publication stopped. Inspect the validation result and the installation's validation signing key.");
      }
      await new Promise(resolve => setTimeout(resolve, 3000));
    }
  });
}

module.exports = { passingChoice };
