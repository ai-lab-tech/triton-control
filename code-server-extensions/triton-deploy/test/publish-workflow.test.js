const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const http = require("node:http");
const {publishModel} = require("../publish-workflow");
const folderPublication = require("../publish-folder");

const runtime = "runtime";
const resources = {requests: {cpu: "250m", memory: "512Mi"}, limits: {cpu: "1", memory: "1Gi"}, gpuCount: 0};
const models = [{name: "iris", versions: ["7"]}];
const validation = {choices: [{identity: "manifest", candidateDigest: "current", label: "CPU", passingAttempt: "report",
  manifest: {image: runtime, startup: {resourcesPerReplica: resources, models}}}],
  attempts: [{id: "report", state: "succeeded", result: {envelope: {validUntil: "2099-01-01T00:00:00Z"}}}]};
const untested = {validationRequired: false, choices: [], attempts: [], untestedChoices: [
  {identity: "candidate", image: runtime, label: "Not tested", models, candidateDigest: "current"},
]};
const folder = {path: "/workspace/conversion/iris", fsPath: "/workspace/conversion/iris"};
const release = {release_link: "s3://releases/iris.json?versionId=v7"};

async function setup(t) {
  const calls = [], prompts = [], dialogs = [], copies = [], commands = [], messages = [], folderCalls = [];
  const taskId = crypto.randomUUID(), destination = crypto.randomUUID(), state = new Map();
  const selected = {id: destination, name: "Production", serving_resources: resources};
  const responses = {
    "GET images": [[{image: runtime, label: "Runtime"}, {image: "workspace", label: "Workspace"}]],
    "GET choices": [{selected: destination, destinations: [selected]}],
    ["GET " + destination]: [{destination_revision: "revision", model_location: "s3://models/iris"}],
    "PUT selection": [{}], "GET workspace-validation": [validation], "POST publish": [release],
  };
  const server = http.createServer(async (req, res) => {
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const route = req.method + " " + req.url.split("/").pop();
    calls.push({route, body: raw && JSON.parse(raw)});
    const queue = responses[route];
    if (!queue?.length) { res.writeHead(500).end(); return; }
    res.end(JSON.stringify(queue.length === 1 ? queue[0] : queue.shift()));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const ui = {context: {workspaceState: {get: k => state.get(k), update: async (k, v) => state.set(k, v)}},
    isDisposed: () => false, output: {appendLine() {}}, vscode: {
      Uri: {file: path => ({path})}, workspace: {isTrusted: true}, ProgressLocation: {Notification: 1},
      env: {clipboard: {writeText: async value => copies.push(value)}},
      commands: {executeCommand: async (...args) => { commands.push(args); return "current"; }},
      window: {
        showQuickPick: async choices => choices[0],
        showOpenDialog: async options => { dialogs.push(options); return [folder]; },
        showInputBox: async options => { prompts.push(options); return options.value; },
        showInformationMessage: async (message, action) => { messages.push(message); return action; },
        withProgress: async (_, run) => run({report() {}}, {isCancellationRequested: false}),
      },
    }};
  t.mock.method(folderPublication, "publishFolder", async (...args) => { folderCalls.push(args); return release; });
  const scope = {taskId, connection: {endpoint: `http://127.0.0.1:${server.address().port}`, workload: "dev/task", token: "fixture"}};
  return {run: resource => publishModel(ui, scope, resource), ui, taskId, destination, responses, calls, state,
    commands, dialogs, copies, prompts, messages, folderCalls, published: () => calls.find(c => c.route === "POST publish")?.body};
}

test("command palette publishes the saved candidate without binding a workspace folder", async t => {
  // Arrange
  const fixture = await setup(t);
  // Act
  await fixture.run();
  // Assert
  assert.deepEqual(fixture.published(), {identity: "manifest", attempt: "report", serving_resources: resources,
    destination_revision: "revision", transfer_from_candidate: true});
  assert.deepEqual(fixture.commands, []);
  assert.deepEqual(fixture.dialogs, []);
  assert.deepEqual(fixture.copies, [release.release_link]);
  assert.ok(!fixture.calls.some(call => call.route === "PUT selection"));
});

test("imported untested candidate publishes using its saved S3 source", async t => {
  // Arrange
  const fixture = await setup(t);
  fixture.responses["GET workspace-validation"] = [untested];
  // Act
  await fixture.run();
  // Assert
  assert.deepEqual(fixture.published(), {identity: "candidate", attempt: null, destination_revision: "revision",
    serving_resources: resources, transfer_from_candidate: true});
  assert.deepEqual(fixture.dialogs, []);
  assert.match(fixture.messages[0], /iris v7.*Not tested/);
});

test("selected local folder uses direct folder publication when validation is optional", async t => {
  // Arrange
  const fixture = await setup(t);
  fixture.responses["GET workspace-validation"] = [untested];
  // Act
  await fixture.run(folder);
  // Assert
  assert.equal(fixture.folderCalls.length, 1);
  assert.deepEqual(fixture.folderCalls[0].slice(2, 5), [folder, runtime, "revision"]);
  assert.deepEqual(fixture.folderCalls[0][6], resources);
  assert.deepEqual(fixture.copies, [release.release_link]);
});

test("request-only quota changes update validation before publication", async t => {
  // Arrange
  const fixture = await setup(t);
  const updated = structuredClone(validation);
  updated.choices[0].identity = "revised";
  fixture.responses["GET workspace-validation"] = [validation, updated];
  fixture.responses["PUT workspace-validation"] = [{identity: "revised"}];
  fixture.ui.vscode.window.showInputBox = async options => options.prompt === "RAM request" ? "700Mi" : options.value;
  // Act
  await fixture.run();
  // Assert
  const expected = {...resources, requests: {...resources.requests, memory: "700Mi"}};
  assert.deepEqual(fixture.calls.find(c => c.route === "PUT workspace-validation").body, {identity: "manifest", resources: expected});
  assert.equal(fixture.published().identity, "revised");
  assert.deepEqual(fixture.published().serving_resources, expected);
});

test("increasing a limit preserves the previous request", async t => {
  // Arrange
  const fixture = await setup(t);
  fixture.responses["GET workspace-validation"] = [untested];
  fixture.ui.vscode.window.showInputBox = async options => options.prompt === "RAM limit" ? "8Gi" : options.value;
  // Act
  await fixture.run();
  // Assert
  assert.equal(fixture.published().serving_resources.limits.memory, "8Gi");
  assert.equal(fixture.published().serving_resources.requests.memory, "512Mi");
});

test("validated local folder matches its captured candidate", async t => {
  // Arrange
  const fixture = await setup(t);
  // Act
  await fixture.run(folder);
  // Assert
  assert.deepEqual(fixture.commands, [["tritonControl.saveConvertedModel", folder, true]]);
  assert.equal(fixture.published().identity, "manifest");
  assert.equal(fixture.published().transfer_from_candidate, undefined);
});

test("unmatched captured candidate leaves the release unpublished", async t => {
  // Arrange
  const fixture = await setup(t);
  fixture.ui.vscode.commands.executeCommand = async () => "another";
  // Act
  await fixture.run(folder);
  // Assert
  assert.equal(fixture.published(), undefined);
  assert.match(fixture.messages[0], /No saved model candidate for "iris"/);
});

test("choosing a different destination saves that selection", async t => {
  // Arrange
  const fixture = await setup(t);
  const other = crypto.randomUUID();
  fixture.responses["GET choices"] = [{destinations: [{id: other, name: "Other", serving_resources: resources}]}];
  fixture.responses["GET " + other] = [{destination_revision: "other", model_location: "s3://other/models"}];
  // Act
  await fixture.run();
  // Assert
  assert.deepEqual(fixture.calls.find(c => c.route === "PUT selection").body, {destination_id: other});
  assert.equal(fixture.published().destination_revision, "other");
});

test("cancelling resource entry stops publication", async t => {
  // Arrange
  const fixture = await setup(t);
  fixture.ui.vscode.window.showInputBox = async () => undefined;
  // Act
  await fixture.run();
  // Assert
  assert.equal(fixture.published(), undefined);
  assert.deepEqual(fixture.copies, []);
});

test("cancelling image selection stops before destination lookup", async t => {
  // Arrange
  const fixture = await setup(t);
  fixture.ui.vscode.window.showQuickPick = async () => undefined;
  // Act
  await fixture.run();
  // Assert
  assert.deepEqual(fixture.calls.map(call => call.route), ["GET images"]);
});

test("workspace image selects its own tested candidate", async t => {
  // Arrange
  const fixture = await setup(t);
  const work = structuredClone(validation);
  work.choices[0].identity = "workspace-model";
  work.choices[0].manifest.image = "workspace";
  fixture.responses["GET workspace-validation"] = [work];
  fixture.ui.vscode.window.showQuickPick = async choices => choices.find(option => option.image === "workspace") || choices[0];
  // Act
  await fixture.run();
  // Assert
  assert.equal(fixture.published().identity, "workspace-model");
});

test("a missing report queues validation before publication", async t => {
  // Arrange
  const fixture = await setup(t);
  const pending = structuredClone(validation);
  pending.choices[0].passingAttempt = null;
  pending.attempts = [];
  fixture.responses["GET workspace-validation"] = [pending, validation];
  fixture.responses["POST workspace-validation"] = [{id: "report"}];
  // Act
  await fixture.run();
  // Assert
  assert.deepEqual(fixture.calls.find(c => c.route === "POST workspace-validation").body, {identity: "manifest"});
  assert.equal(fixture.published().attempt, "report");
});

test("expired evidence starts a new validation", async t => {
  // Arrange
  const fixture = await setup(t);
  const expired = structuredClone(validation);
  expired.attempts[0].result.envelope.validUntil = "2001-01-01T00:00:00Z";
  fixture.responses["GET workspace-validation"] = [expired, validation];
  fixture.responses["POST workspace-validation"] = [{id: "report"}];
  // Act
  await fixture.run();
  // Assert
  assert.equal(fixture.calls.filter(c => c.route === "POST workspace-validation").length, 1);
});

test("resuming a pending validation avoids duplicate submission", async t => {
  // Arrange
  const fixture = await setup(t);
  const pending = structuredClone(validation);
  pending.choices[0].passingAttempt = null;
  fixture.responses["GET workspace-validation"] = [pending, validation];
  fixture.state.set("publish.validation." + fixture.taskId + ".manifest", {runId: "report"});
  // Act
  await fixture.run();
  // Assert
  assert.ok(!fixture.calls.some(c => c.route === "POST workspace-validation"));
  assert.equal(fixture.published().attempt, "report");
});
