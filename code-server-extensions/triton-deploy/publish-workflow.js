const path = require("node:path");
const { request } = require("./build-client");
const folderPublication = require("./publish-folder");
const { productionResources, sameResources } = require("./resource-prompt");
const { passingChoice } = require("./validation-poller");

async function selectDestination(vscode, connection, base) {
  const state = await request(connection, base + "/choices");
  const destinations = state.destinations.map(d => ({label: d.name, id: d.id, resources: d.serving_resources,
    description: d.models ? ["s3://" + d.models.bucket, d.models.prefix, "models"].filter(Boolean).join("/") : undefined}));
  if (!destinations.length) {
    await vscode.window.showInformationMessage("Ask your administrator to add a publish destination for this team.");
    return;
  }
  const destination = destinations.find(d => d.id === state.selected)
    || await vscode.window.showQuickPick(destinations, {title: "Choose publish destination"});
  if (!destination) return;
  if (destination.id !== state.selected) {
    await request(connection, base + "/selection", {method: "PUT", body: {destination_id: destination.id}});
  }
  const preview = await request(connection, base + "/preview/" + destination.id);
  return {...destination, revision: preview.destination_revision, location: preview.model_location};
}

function candidateOptions(validation, image) {
  const untested = validation.validationRequired === false;
  const source = untested ? validation.untestedChoices : validation.choices;
  return (source || []).filter(choice => (untested ? choice.image : choice.manifest.image) === image).map(choice => ({
    label: (untested ? choice.models : choice.manifest.startup.models).map(m => m.name + " v" + m.versions.join(", ")).join(" · "),
    description: choice.label, detail: choice.candidateDigest, choice,
  }));
}

async function selectModel(vscode, connection, route, validation, image, resource) {
  const untested = validation.validationRequired === false;
  if (!resource?.path) {
    const choices = candidateOptions(validation, image);
    const browse = {label: "Choose a workspace folder…"};
    const selected = choices.length ? await vscode.window.showQuickPick([...choices, browse], {title: "Model to publish"}) : browse;
    if (!selected) return;
    if (selected.choice) return {...selected, validation};
    const folders = await vscode.window.showOpenDialog({canSelectFolders: true, canSelectFiles: false, canSelectMany: false,
      defaultUri: vscode.Uri.file("/workspace/conversion"), openLabel: "Publish this model"});
    if (!folders?.length) return;
    resource = folders[0];
  }
  const folder = path.posix.basename(resource.path);
  if (untested) return {resource, label: folder, validation};
  const captured = await vscode.commands.executeCommand("tritonControl.saveConvertedModel", resource, true);
  if (!captured) return;
  validation = await request(connection, route);
  const choices = candidateOptions(validation, image).filter(option => option.choice.candidateDigest === captured);
  if (!choices.length) {
    await vscode.window.showInformationMessage(`No saved model candidate for "${folder}" with the selected image.`);
    return;
  }
  const selected = choices.length === 1 ? choices[0] : await vscode.window.showQuickPick(choices, {title: "Publish model"});
  if (selected) return {...selected, resource, validation};
}

async function publishCandidate(connection, base, candidate, body, progress, cancellation) {
  const submit = () => request(connection, base + "/publish", {method: "POST", body});
  const result = await submit();
  if (!result.uploads?.length) return result;
  if (!candidate.resource) throw new Error("The selected candidate could not be transferred. Check its source S3 connection.");
  await folderPublication.uploadMissing(candidate.resource, result, progress, undefined, cancellation);
  const finished = await submit();
  if (!finished.release_link) throw new Error("Production files are still missing. Retry publication.");
  return finished;
}

async function publishModel(ui, {connection, taskId}, resource) {
  const {vscode, output} = ui;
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
  const destination = await selectDestination(vscode, connection, base);
  if (!destination) return;
  const model = await selectModel(vscode, connection, route, await request(connection, route), selected.image, resource);
  if (!model) return;
  if (model.resource && !vscode.workspace.isTrusted) throw new Error("Trust the assigned task workspace before publishing.");
  let {choice, validation} = model;
  const untested = validation.validationRequired === false;
  const original = untested ? destination.resources : choice.manifest.startup.resourcesPerReplica;
  const resources = await productionResources(vscode.window, original);
  if (!resources) return;
  if (!untested) {
    if (!original || !sameResources(resources, original)) {
      const updated = await request(connection, route, {method: "PUT", body: {identity: choice.identity, resources}});
      validation = await request(connection, route);
      choice = validation.choices.find(option => option.identity === updated.identity);
      if (!choice) throw new Error("The validation profile changed. Select the model again.");
    }
    choice = await passingChoice(ui, connection, taskId, choice, validation);
    if (!choice) return;
  }
  const result = await vscode.window.withProgress({
    location: vscode.ProgressLocation.Notification, title: "Publishing " + model.label + " to " + destination.label,
    cancellable: Boolean(model.resource),
  }, (progress, cancellation) => {
    if (!choice) {
      return folderPublication.publishFolder(connection, base, model.resource, selected.image, destination.revision,
        progress, resources, cancellation);
    }
    return publishCandidate(connection, base, model, {identity: choice.identity, attempt: choice.passingAttempt ?? null,
      destination_revision: destination.revision, serving_resources: resources,
      ...(!model.resource && {transfer_from_candidate: true})}, progress, cancellation);
  });
  output.appendLine(`Published ${model.label} to ${destination.label} (${destination.location}). Release: ${result.release_link}`);
  if (await vscode.window.showInformationMessage(`Published ${model.label} to ${destination.label}.${untested ? " Not tested." : ""}`, "Copy release link")) {
    await vscode.env.clipboard.writeText(result.release_link);
  }
}

module.exports = { publishModel };
