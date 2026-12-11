// VS Code interaction only; transport and filesystem snapshotting are separate modules.
const fs = require("node:fs/promises");
const path = require("node:path");
const crypto = require("node:crypto");
const { isTritonRepositoryFolder } = require("./workspace-repositories");
const folderPublication = require("./publish-folder");
const { snapshot } = require("./build-snapshot");
const { workspaceConnection, request, buildState, exactImage } = require("./build-client");
const keyFor = value => crypto.createHash("sha256").update(JSON.stringify(value)).digest("hex");

async function scope() {
  const connection = workspaceConnection();
  let document;
  try { document = JSON.parse(await fs.readFile("/inputs/verified/task.json", "utf8")); }
  catch { throw new Error("Open an assigned task workspace from Triton Control first."); }
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(document.task_id || "")) throw new Error("Task manifest is unavailable. Reopen the task workspace.");
  return { connection, taskId: document.task_id };
}

async function setValidationContext(vscode) {
  let assigned = false;
  try {
    await scope();
    assigned = true;
  } catch {
    // Standalone workspaces have no verified task manifest.
  }
  await vscode.commands.executeCommand("setContext", "tritonControl.taskWorkspace", assigned);
  return assigned;
}

function registerServingBuild(context, vscode) {
  const output = vscode.window.createOutputChannel("Triton Control Builds");
  let disposed = false;
  let publishing = false;
  const monitors = new Map();
  function monitor(connection, id) {
    if (monitors.has(id) || disposed) return;
    let lastStatus, interrupted = false;
    async function refresh() {
      try {
        const build = await request(connection, `/api/builds/${id}`);
        if (disposed) return;
        const status = `${id} · ${buildState(build)} · attempt ${build.attempts.at(-1)?.number ?? "pending"}`;
        if (interrupted || status !== lastStatus) output.appendLine(status);
        lastStatus = status;
        interrupted = false;
        if (["succeeded", "failed", "cancelled"].includes(build.operation.state)) {
          if (build.operation.result?.archive) output.appendLine(`Local image archive (namespace/claim/file): ${build.operation.result.archive}`);
          const image = exactImage(build, build.attempts.at(-1)?.number);
          if (image) output.appendLine(`Candidate runtime: ${image}\nBuild success is not production readiness. Validate this exact digest with the model.`);
          monitors.delete(id); return;
        }
        monitors.set(id, setTimeout(refresh, 3000));
      } catch (error) {
        if (disposed) return;
        if (error.retryable || error.status === 429 || error.status >= 500) {
          if (!interrupted) output.appendLine(`${id} · Status unavailable. Reconnecting…`);
          interrupted = true;
          monitors.set(id, setTimeout(refresh, 10000));
          return;
        }
        output.appendLine(error.message); monitors.delete(id);
      }
    }
    monitors.set(id, null); void refresh();
  }
  async function start(resource) {
    const { connection, taskId } = await scope();
    const options = await request(connection, `/api/builds/options?task_id=${encodeURIComponent(taskId)}`);
    const selected = resource ? [resource] : await vscode.window.showOpenDialog({ canSelectFolders: false, canSelectFiles: true, canSelectMany: false, title: "Select Dockerfile", openLabel: "Select Dockerfile" });
    if (!selected?.length) return;
    const selectedPath = selected[0].fsPath;
    const fromFile = (await fs.lstat(selectedPath)).isFile();
    const folder = fromFile ? path.dirname(selectedPath) : selectedPath;
    const dockerfile = fromFile ? path.basename(selectedPath) : "Dockerfile";
    const defaultName = options.local_archive ? "serving" : options.repositories[0];
    const parseImage = value => {
      const match = /^([^@\s]+):([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})$/.exec(value.trim());
      if (!match || !/^(?:[a-z0-9.-]+:[0-9]+\/)?[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:\/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*$/.test(match[1])) return;
      if (!options.local_archive && !options.repositories.includes(match[1])) return;
      return { repository: match[1], tag: match[2] };
    };
    const name = await vscode.window.showInputBox({
      title: "Image name and tag", value: defaultName + ":latest",
      validateInput: value => parseImage(value) ? undefined : options.local_archive
        ? "Enter an image name and tag, for example opt-125m:v1."
        : "Enter a tag for one of these repositories: " + options.repositories.join(", "),
    });
    if (!name) return;
    const image = parseImage(name);
    if (!image) throw new Error("Invalid image name or tag.");
    const profiles = fromFile ? [] : options.staging_profiles || [];
    const profile = profiles.length > 1
      ? await vscode.window.showQuickPick(profiles, { title: "Storage for this build context" })
      : profiles[0];
    if (profiles.length && !profile) return;
    const frozen = await snapshot(folder, dockerfile, options.max_context_bytes, [], [], fromFile);
    if (fromFile) frozen.request.dockerfile_only = true;
    if (profile) frozen.request.staging_profile = profile;
    const build = await queueBuild(connection, taskId, frozen, image);
    if (build) monitor(connection, build.id);
  }
  async function queueBuild(connection, taskId, frozen, image) {
    frozen.request.task_id = taskId;
    output.show(true);
    return vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: "Preparing serving image build", cancellable: true }, async (progress, cancellation) => {
      const fingerprint = keyFor(frozen.request);
      const stateKey = `build.contextKey.${fingerprint}`;
      let contextKey = context.workspaceState.get(stateKey) || fingerprint;
      let staged = await request(connection, "/api/build-contexts", { method: "POST", body: frozen.request, key: contextKey });
      if (!staged.ready && (["succeeded", "failed", "cancelled"].includes(staged.operation.state) || Date.parse(staged.expires_at) <= Date.now())) {
        // An explicit new submission can replace an unusable context. Persist the
        // new key BEFORE admission so a lost response/editor restart replays it.
        contextKey = crypto.randomUUID();
        await context.workspaceState.update(stateKey, contextKey);
        staged = await request(connection, "/api/build-contexts", { method: "POST", body: frozen.request, key: contextKey });
      }
      await context.workspaceState.update(`build.context.${taskId}`, staged.id);
      if (!staged.ready && !["succeeded", "failed", "cancelled"].includes(staged.operation.state)) {
        try { staged = await request(connection, `/api/build-contexts/${staged.id}/archive`, { method: "PUT", body: frozen.archive }); }
        catch (error) { if (error.status !== 409) throw error; }
      }
      for (let count = 0; !staged.ready && count < 90; count++) {
        if (disposed || cancellation.isCancellationRequested) return;
        if (["failed", "cancelled"].includes(staged.operation.state)) throw new Error("Context verification failed. Check Dockerfile digests and selected inputs; capture a corrected context.");
        if (staged.operation.state === "succeeded" || Date.parse(staged.expires_at) <= Date.now()) throw new Error("Context expired. Repeat Build serving image to upload a new snapshot.");
        progress.report({ message: "Verifying immutable context…" });
        await new Promise(resolve => setTimeout(resolve, 2000));
        staged = await request(connection, `/api/build-contexts/${staged.id}`);
      }
      if (!staged.ready) throw new Error("Context verification is still pending. Repeat the action with unchanged files to resume.");
      if (disposed || cancellation.isCancellationRequested) return;
      output.appendLine(`Verified context: ${staged.id}`);
      const body = { task_id: taskId, context_id: staged.id, ...image };
      const build = await request(connection, "/api/builds", { method: "POST", body, key: keyFor(body) });
      output.appendLine(`Task ${taskId}: build ${build.id} queued. Use “Inspect serving builds” for logs, cancellation and retry.`);
      return build;
    });
  }
  async function inspect() {
    const { connection, taskId } = await scope();
    const builds = await request(connection, `/api/builds?task_id=${encodeURIComponent(taskId)}`);
    if (!builds.length) {
      await vscode.window.showInformationMessage("No serving builds for this task yet.");
      return;
    }
    const chosen = await vscode.window.showQuickPick(builds.map(build => ({ label: `${buildState(build)} · ${build.id}`, description: `${build.attempts.length} attempts`, build })), { title: "Task serving builds (latest 50)" });
    if (!chosen) return;
    const build = chosen.build;
    const actions = ["Refresh / monitor", ...build.attempts.map(a => `Logs: attempt ${a.number}`)];
    if (!["succeeded", "failed", "cancelled"].includes(build.operation.state)) actions.push("Cancel build");
    if (build.operation.state === "failed" && build.attempts.at(-1)?.cleaned) actions.push("Retry as new attempt");
    if (exactImage(build, build.attempts.at(-1)?.number)) actions.push("Copy exact candidate image");
    const action = await vscode.window.showQuickPick(actions, { title: `Build ${build.id}` });
    if (!action) return;
    output.show(true);
    if (action.startsWith("Logs:")) {
      const logs = await request(connection, `/api/builds/${build.id}/logs?attempt=${Number(action.split(" ").at(-1))}`);
      output.clear(); output.appendLine(`Build ${build.id} · ${action}${logs.expired ? " · logs expired" : ""}${logs.truncated ? " · truncated" : ""}`); output.appendLine(logs.output);
    } else if (action === "Copy exact candidate image") {
      await vscode.env.clipboard.writeText(exactImage(build, build.attempts.at(-1).number));
      await vscode.window.showInformationMessage("Exact candidate image copied. Validation and release approval are still required.");
    } else {
      if (action === "Cancel build" || action === "Retry as new attempt") {
        await request(connection, `/api/builds/${build.id}/${action === "Cancel build" ? "cancel" : "retry"}`, { method: "POST" });
      }
      monitor(connection, build.id);
    }
  }
  async function chooseDestination() {
    const { connection, taskId } = await scope();
    const base = `/api/publish-destinations/tasks/${taskId}`;
    const state = await request(connection, base + "/choices");
    if (!state.destinations.length) {
      await vscode.window.showInformationMessage("Ask a Control administrator to add a destination for your task team in Settings → Publish destinations.");
      return;
    }
    const selected = await vscode.window.showQuickPick(state.destinations.map(d => ({
      label: d.name, id: d.id, description: d.id === state.selected ? "Selected" : "",
    })), {title: "Choose publish destination"});
    if (!selected) return;
    const plan = await request(connection, base + "/selection", {method:"PUT", body:{destination_id:selected.id}});
    output.show(true);
    output.appendLine([plan.model_location, plan.metadata_location, plan.ref, ...plan.startup_args].filter(Boolean).join("\n"));
  }
  async function workspaceModelFolder() {
    const root = "/workspace/conversion";
    let entries;
    try { entries = await fs.readdir(root, {withFileTypes: true}); }
    catch (error) { if (error.code === "ENOENT") return; throw error; }
    const models = [];
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      const folder = path.join(root, entry.name);
      const config = await fs.lstat(path.join(folder, "config.pbtxt")).catch(error => {
        if (error.code !== "ENOENT") throw error;
      });
      if (config?.isFile() || isTritonRepositoryFolder(folder)) models.push({label: entry.name, uri: vscode.Uri.file(folder)});
    }
    if (models.length === 1) return models[0].uri;
    if (models.length > 1) return (await vscode.window.showQuickPick(models, {title: "Model to publish"}))?.uri ?? null;
  }
  async function productionResources(defaults) {
    const limits = defaults?.limits || {cpu: "1", memory: "1Gi"};
    const ask = (label, value, validateInput) => vscode.window.showInputBox({
      title: "Production resources per replica", prompt: label, value, validateInput, ignoreFocusOut: true,
    });
    const cpu = await ask("CPU limit in cores (for example 2 or 500m)", limits.cpu, value =>
      value.length <= 20 && /^((0|[1-9][0-9]*)(\.[0-9]{1,3})?|[1-9][0-9]*m)$/.test(value) && parseFloat(value) > 0
        ? undefined : "Enter a positive CPU quantity.");
    if (cpu === undefined) return;
    const memory = await ask("RAM limit (for example 4Gi)", limits.memory, value =>
      value.length <= 24 && /^[1-9][0-9]*(Ki|Mi|Gi|Ti|k|M|G|T)?$/.test(value) ? undefined : "Enter a positive memory quantity.");
    if (memory === undefined) return;
    const gpu = await ask("Number of GPUs (0 for CPU only)", String(defaults?.gpuCount ?? 0), value =>
      /^(0|[1-9][0-9]*)$/.test(value) && Number(value) <= 1000000 ? undefined : "Enter a whole number between 0 and 1000000.");
    if (gpu === undefined) return;
    return {requests: {
      cpu: cpu === limits.cpu ? defaults?.requests.cpu ?? cpu : cpu,
      memory: memory === limits.memory ? defaults?.requests.memory ?? memory : memory,
    }, limits: {cpu, memory}, gpuCount: Number(gpu)};
  }
  async function publishModel(resource) {
    const { connection, taskId } = await scope();
    const base = `/api/publish-destinations/tasks/${taskId}`;
    const route = `/api/preparation-tasks/${taskId}/workspace-validation`;
    const images = await request(connection, base + "/images");
    if (!images.length) {
      await vscode.window.showInformationMessage("No production image is available. Open the running task workspace or build a serving image for this task.");
      return;
    }
    const selected = await vscode.window.showQuickPick(images.map(item => ({
      label: item.label, description: item.source, detail: item.image, image: item.image,
    })), {title: "Which image should run in production?"});
    if (!selected) return;
    const state = await request(connection, base + "/choices");
    const destinations = state.destinations.map(d => ({label: d.name, id: d.id,
      description: d.models ? ["s3://" + d.models.bucket, d.models.prefix, "models"].filter(Boolean).join("/") : undefined}));
    if (!destinations.length) {
      await vscode.window.showInformationMessage("Ask your administrator to add a publish destination for this team.");
      return;
    }
    const destination = destinations.find(d => d.id === state.selected)
      || await vscode.window.showQuickPick(destinations, {title: "Choose publish destination"});
    if (!destination) return;
    if (destination.id !== state.selected) await request(connection, base + "/selection", {method: "PUT", body: {destination_id: destination.id}});
    const preview = await request(connection, base + "/preview/" + destination.id);
    if (!resource?.path) {
      resource = await workspaceModelFolder();
      if (resource === null) return;
    }
    let folder = resource?.path ? path.posix.basename(resource.path) : undefined;
    let validation = await request(connection, route);
    if (!folder && (validation.validationRequired === false || validation.nextAction === "select_model")) {
      const selection = await vscode.window.showOpenDialog({canSelectFolders: true, canSelectFiles: false, canSelectMany: false,
        defaultUri: vscode.Uri.file("/workspace/conversion"), openLabel: "Publish this model"});
      if (!selection?.length) return;
      resource = selection[0];
      folder = path.posix.basename(resource.path);
    }
    if (validation.validationRequired === false) {
      const resources = await productionResources(state.destinations.find(d => d.id === destination.id)?.serving_resources);
      if (!resources) return;
      if (!vscode.workspace.isTrusted) throw new Error("Trust the assigned task workspace before publishing.");
      const result = await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification, title: "Publishing " + folder + " to " + destination.label,
      }, progress => folderPublication.publishFolder(connection, base, resource, selected.image, preview.destination_revision, progress, resources));
      await showPublished(folder, destination, result, true, preview.model_location);
      return;
    }
    let captured;
    if (folder) {
      captured = await vscode.commands.executeCommand("tritonControl.saveConvertedModel", resource, true);
      if (!captured) return;
      validation = await request(connection, route);
    }
    const available = validation.choices;
    const matching = captured
      ? available.filter(choice => choice.candidateDigest === captured)
      : available;
    const choices = matching.filter(choice => choice.manifest.image === selected.image);
    if (folder && available.length && !matching.length) {
      await vscode.window.showInformationMessage(`No saved model candidate for "${folder}" in this task.`);
      return;
    }
    const models = choices.map(choice => ({
      label: choice.manifest.startup.models.map(m => m.name + " v" + m.versions.join(", ")).join(" · "),
      description: choice.label, detail: choice.manifest.image, choice,
    }));
    if (!models.length) {
      await vscode.window.showInformationMessage(validation.missing?.join(" ") || "This model has no publication option for the selected image. Check the task’s validation settings.");
      return;
    }
    const model = models.length === 1 ? models[0] : await vscode.window.showQuickPick(models, {title: "Publish model"});
    if (!model) return;
    const original = model.choice.manifest.startup.resourcesPerReplica;
    const resources = await productionResources(original);
    if (!resources) return;
    if (original && (resources.limits.cpu !== original.limits.cpu || resources.limits.memory !== original.limits.memory ||
        resources.gpuCount !== original.gpuCount)) {
      const updated = await request(connection, route, {method: "PUT", body: {identity: model.choice.identity, resources}});
      validation = await request(connection, route);
      model.choice = validation.choices.find(choice => choice.identity === updated.identity);
      if (!model.choice) throw new Error("The validation profile changed. Select the model again.");
    }
    if (model.choice.reviewAttempt) {
      await vscode.window.showInformationMessage("Open this task in Triton Control and review the model answer before publishing.");
      return;
    }
    const evidence = validation.attempts?.find(attempt => attempt.id === model.choice.passingAttempt)?.result;
    if (!model.choice.passingAttempt || (evidence && !(Date.parse(evidence.envelope?.validUntil) > Date.now()))) {
      const verified = await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification, title: "Waiting for validation of " + model.label + " (Cancel stops waiting)", cancellable: true,
      }, async (_, cancellation) => {
        const stateKey = "publish.validation." + taskId + "." + model.choice.identity;
        const pending = context.workspaceState.get(stateKey);
        let runId = pending?.runId;
        if (!runId) {
          const key = typeof pending === "string" ? pending : crypto.randomUUID();
          await context.workspaceState.update(stateKey, key);
          const run = await request(connection, route, {method: "POST", body: {identity: model.choice.identity}, key});
          runId = run.id;
          await context.workspaceState.update(stateKey, {runId});
        }
        while (!disposed && !cancellation.isCancellationRequested) {
          const latest = await request(connection, route);
          const choice = latest.choices.find(c => c.identity === model.choice.identity);
          const attempt = latest.attempts.find(a => a.id === runId);
          if (!choice || !attempt || ["succeeded", "failed", "cancelled"].includes(attempt.state)) {
            await context.workspaceState.update(stateKey, undefined);
            if (choice?.reviewAttempt === runId) {
              await vscode.window.showInformationMessage("Review the model answer in the task before publishing.");
              return;
            }
            if (choice?.passingAttempt === runId && attempt?.result.envelope) return choice;
            throw new Error("Publication stopped. Inspect the validation result and the installation's validation signing key.");
          }
          await new Promise(resolve => setTimeout(resolve, 3000));
        }
      });
      if (!verified) return;
      model.choice = verified;
    }
    if (model.choice.passingAttempt) await context.workspaceState.update("publish.validation." + taskId + "." + model.choice.identity, undefined);
    const result = await vscode.window.withProgress({
      location: vscode.ProgressLocation.Notification, title: "Publishing " + model.label + " to " + destination.label,
    }, async progress => {
      const body = {identity: model.choice.identity, attempt: model.choice.passingAttempt ?? null,
        destination_revision: preview.destination_revision, serving_resources: resources};
      const submit = () => request(connection, base + "/publish", {method: "POST", body});
      const prepared = await submit();
      if (!prepared.uploads?.length) return prepared;
      if (!vscode.workspace.isTrusted) throw new Error("Trust the assigned task workspace before publishing.");
      if (!resource) {
        const picked = await vscode.window.showOpenDialog({canSelectFolders: true, canSelectFiles: false, canSelectMany: false,
          defaultUri: vscode.Uri.file("/workspace/conversion"), openLabel: "Upload missing model files"});
        if (!picked?.length) return;
        resource = picked[0];
      }
      await folderPublication.uploadMissing(resource, prepared, progress);
      const finished = await submit();
      if (!finished.release_link) throw new Error("Production files are still missing. Retry publication.");
      return finished;
    });
    if (!result) return;
    await showPublished(model.label, destination, result, false, preview.model_location);
  }
  async function showPublished(label, destination, result, untested, modelLocation) {
    output.appendLine(`Published ${label} to ${destination.label} (${modelLocation}). Release: ${result.release_link}`);
    if (await vscode.window.showInformationMessage(`Published ${label} to ${destination.label}.${untested ? " Not tested." : ""}`, "Copy release link")) {
      await vscode.env.clipboard.writeText(result.release_link);
    }
  }
  async function validateModel(resource) {
    const { connection, taskId } = await scope();
    const route = `/api/preparation-tasks/${taskId}/workspace-validation`;
    const captured = resource?.path ? await vscode.commands.executeCommand("tritonControl.saveConvertedModel", resource, true) : undefined;
    if (resource?.path && !captured) return;
    let state = await request(connection, route);
    if (state.validationRequired === false) state = await request(connection, route + "?manual_test=true");
    const choices = captured ? state.choices.filter(choice => choice.candidateDigest === captured) : state.choices;
    const options = choices.map(({ label, manifest, identity, passingAttempt }) => ({
      label, identity, description: (passingAttempt ? "Passed · " : "") + manifest.startup.models.map(m => m.name + " v" + m.versions.join(", ")).join(" · "),
      detail: [manifest.image, manifest.dataset.uri, manifest.expectedOutputs.uri,
        ...manifest.criteria.map(c => [c.metric, c.operator, c.threshold, c.unit].join(" "))].join(" · "),
    }));
    for (const run of captured ? [] : state.attempts) {
      const passing = state.choices.find(choice => choice.passingAttempt === run.id);
      const changed = run.result.manifestDigest && !state.choices.some(choice => choice.identity === run.result.manifestDigest);
      const status = run.result.outcome === "awaiting_review" ? "Awaiting review" : run.state;
      options.push({label: status + " · " + run.id, description: passing ? "Passing report · " + passing.label : changed ? "Previous inputs" : "", run});
    }
    if (state.missing.length) await vscode.window.showInformationMessage(state.missing.join(" "));
    if (!options.length) {
      if (!state.missing.length) await vscode.window.showInformationMessage("No evaluation is configured for this model.");
      return;
    }
    const chosen = await vscode.window.showQuickPick(options, {title: "Validate a model or inspect an attempt"});
    if (!chosen) return;
    output.show(true);
    if (chosen.run) {
      output.appendLine(JSON.stringify({id: chosen.run.id, state: chosen.run.state,
        message: chosen.run.message, report: chosen.run.result.report, reviewExamples: chosen.run.result.reviewExamples}, null, 2));
      return;
    }
    const stateKey = "validation.request." + taskId + "." + chosen.identity;
    const key = context.workspaceState.get(stateKey) || crypto.randomUUID();
    await context.workspaceState.update(stateKey, key);
    const run = await request(connection, route, {method: "POST", body: {identity: chosen.identity}, key});
    await context.workspaceState.update(stateKey, undefined);
    output.appendLine(`Validation ${run.id}: ${run.state}. Open the task in Triton Control to see the result and review open answers.`);
  }
  const guard = fn => async (...args) => { try { await fn(...args); } catch (error) { await vscode.window.showErrorMessage(error.message); } };
  context.subscriptions.push(output,
    vscode.commands.registerCommand("tritonControl.buildServingImage", guard(start)),
    vscode.commands.registerCommand("tritonControl.publishModel", guard(async resource => {
      if (publishing) return;
      publishing = true;
      try { await publishModel(resource); } finally { publishing = false; }
    })),
    vscode.commands.registerCommand("tritonControl.choosePublishDestination", guard(chooseDestination)),
    vscode.commands.registerCommand("tritonControl.validateModel", guard(validateModel)),
    vscode.commands.registerCommand("tritonControl.inspectServingBuilds", guard(inspect)),
    { dispose() { disposed = true; for (const timer of monitors.values()) clearTimeout(timer); monitors.clear(); } });
}
module.exports = { registerServingBuild, setValidationContext, keyFor };
