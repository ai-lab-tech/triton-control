const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");
const http = require("node:http");
const { snapshot } = require("../build-snapshot");
const { request, workspaceConnection, buildState, exactImage } = require("../build-client");
const { keyFor } = require("../serving-build");
async function fixture(t) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "build-context-"));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  await fs.writeFile(path.join(root, "Dockerfile"), "FROM scratch\nCOPY model /model\n");
  await fs.writeFile(path.join(root, "model"), "model bytes");
  return root;
}
test("snapshot is frozen, deterministic and excludes credential files", async t => {
  // Arrange
  const root = await fixture(t);
  await fs.writeFile(path.join(root, ".env"), "sensitive");
  // Act
  const first = await snapshot(root, "Dockerfile", 10000);
  const second = await snapshot(root, "Dockerfile", 10000);
  await fs.writeFile(path.join(root, "model"), "changed");
  // Assert
  assert.deepEqual(first.archive, second.archive);
  assert.equal(first.request.archive_digest, "sha256:" + crypto.createHash("sha256").update(first.archive).digest("hex"));
  assert.equal(first.archive.includes(Buffer.from("sensitive")), false);
  assert.equal(first.archive.includes(Buffer.from("model bytes")), true);
});
for (const modelPath of [".", "iris"]) {
  test("publication excludes version weights but keeps build dependencies for " + modelPath, async t => {
    const root = await fixture(t);
    const model = path.join(root, modelPath);
    await fs.mkdir(path.join(model, "1"), {recursive: true});
    await fs.writeFile(path.join(model, "config.pbtxt"), "config");
    const weights = path.join(model, "1", "model.safetensors");
    await fs.writeFile(weights, "");
    await fs.truncate(weights, 65 * 1024 ** 2);
    await fs.mkdir(path.join(root, "dependencies", "2"), {recursive: true});
    await fs.writeFile(path.join(root, "dependencies", "2", "requirements.txt"), "numpy");
    const frozen = await snapshot(root, "Dockerfile", 64 * 1024 ** 2, [], [], false, {excludeModelVersions: true});
    assert.ok(frozen.archive.includes(Buffer.from("dependencies/2/requirements.txt")));
    assert.ok(!frozen.archive.includes(Buffer.from("model.safetensors")));
    await assert.rejects(snapshot(root, "Dockerfile", 64 * 1024 ** 2), /limit/);
  });
}
test("snapshot refuses symlinks outside the selected context", async t => {
  // Arrange
  const root = await fixture(t);
  await fs.symlink("/etc/passwd", path.join(root, "escape"));
  // Act
  const result = snapshot(root, "Dockerfile", 10000);
  // Assert
  await assert.rejects(result, /symlinks/);
});
test("snapshot refuses oversized contexts before upload", async t => {
  // Arrange
  const root = await fixture(t);
  // Act
  const result = snapshot(root, "Dockerfile", 1024);
  // Assert
  await assert.rejects(result, /limit/);
});
test("snapshot detects private-key material without echoing its contents", async t => {
  // Arrange
  const root = await fixture(t);
  await fs.writeFile(path.join(root, "model"), "-----BEGIN PRIVATE KEY-----\nsecret");
  // Act
  const result = snapshot(root, "Dockerfile", 10000);
  // Assert
  await assert.rejects(result, error => /Credential material/.test(error.message) && !error.message.includes("secret"));
});
test("snapshot rejects a Dockerfile outside the context", async t => {
  // Arrange
  const root = await fixture(t);
  // Act
  const result = snapshot(root, "../Dockerfile", 10000);
  // Assert
  await assert.rejects(result, /relative/);
});
test("workspace connection uses the managed endpoint and workload identity", () => {
  // Arrange
  const env = { TRITON_CONTROL_PROFILE_URL: "https://control.test/base/api/development/workspace-s3-profiles/dev/code-1", TRITON_CONTROL_PROFILE_TOKEN: "fixture" };
  // Act
  const connection = workspaceConnection(env);
  // Assert
  assert.deepEqual(connection, { endpoint: "https://control.test/base", workload: "dev/code-1", token: "fixture" });
});
for (const status of [401, 403]) {
  test(`HTTP ${status} does not leak server credentials or follow redirects`, async t => {
    // Arrange
    const server = http.createServer((req, res) => { res.writeHead(status); res.end("sensitive token"); });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => new Promise(resolve => server.close(resolve)));
    const connection = { endpoint: `http://127.0.0.1:${server.address().port}`, workload: "dev/code", token: "fixture" };
    // Act
    const result = request(connection, "/api/builds");
    // Assert
    await assert.rejects(result, error => error.status === status && !error.message.includes("sensitive"));
  });
}
test("missing staging policy identifies the administrator action", async t => {
  // Arrange
  const server = http.createServer((req, res) => {
    res.writeHead(403);
    res.end(JSON.stringify({ detail: "Build context staging has not been configured" }));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const connection = { endpoint: `http://127.0.0.1:${server.address().port}`, workload: "dev/code", token: "fixture" };
  // Act
  const result = request(connection, "/api/builds/options");
  // Assert
  await assert.rejects(result, /administrator to configure.*build policy/);
});
test("failed attempts cannot expose a candidate digest", () => {
  // Arrange
  const build = { attempts: [{ number: 1, state: "failed", destination: "registry:5000/model:attempt", final_digest: "sha256:" + "a".repeat(64) }] };
  // Act
  const image = exactImage(build, 1);
  // Assert
  assert.equal(image, null);
});
test("successful attempt exposes exact image without resolving its mutable tag", () => {
  // Arrange
  const digest = "sha256:" + "a".repeat(64);
  const build = { attempts: [{ number: 2, state: "succeeded", destination: "registry:5000/model:attempt-2", final_digest: digest }] };
  // Act
  const image = exactImage(build, 2);
  // Assert
  assert.equal(image, "registry:5000/model@" + digest);
});
for (const [phase, label] of [["building", "Building"], ["pushing", "Pushing"]]) {
  test(`progress displays backend ${phase} state`, () => {
    // Arrange
    const build = { operation: { state: "pending", result: { phase } }, attempts: [{ number: 1, state: "running" }] };
    // Act
    const result = buildState(build);
    // Assert
    assert.equal(result, label);
  });
}
test("idempotency distinguishes task and Dockerfile selection", () => {
  // Arrange
  const original = { task_id: "one", dockerfile: "Dockerfile", archive_digest: "same" };
  // Act
  const replay = keyFor({ ...original });
  const otherTask = keyFor({ ...original, task_id: "two" });
  const otherDockerfile = keyFor({ ...original, dockerfile: "alternative" });
  // Assert
  assert.equal(replay, keyFor(original));
  assert.notEqual(replay, otherTask);
  assert.notEqual(replay, otherDockerfile);
});

for (const status of [401, 403]) {
  test(`extension action stops before folder selection when access returns ${status}`, async t => {
    // Arrange
    const { registerServingBuild } = require("../serving-build");
    const server = http.createServer((req, res) => { res.writeHead(status); res.end("denied"); });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => new Promise(resolve => server.close(resolve)));
    const previousUrl = process.env.TRITON_CONTROL_PROFILE_URL;
    const previousToken = process.env.TRITON_CONTROL_PROFILE_TOKEN;
    process.env.TRITON_CONTROL_PROFILE_URL = `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/code-one`;
    process.env.TRITON_CONTROL_PROFILE_TOKEN = "fixture";
    t.after(() => {
      if (previousUrl === undefined) delete process.env.TRITON_CONTROL_PROFILE_URL; else process.env.TRITON_CONTROL_PROFILE_URL = previousUrl;
      if (previousToken === undefined) delete process.env.TRITON_CONTROL_PROFILE_TOKEN; else process.env.TRITON_CONTROL_PROFILE_TOKEN = previousToken;
    });
    t.mock.method(fs, "readFile", async () => JSON.stringify({ task_id: "a".repeat(8) + "-aaaa-aaaa-aaaa-" + "a".repeat(12) }));
    const commands = new Map(), errors = [];
    let selected = false;
    const vscode = { window: {
      createOutputChannel: () => ({ dispose() {}, appendLine() {}, show() {} }),
      showOpenDialog: async () => { selected = true; },
      showErrorMessage: async message => errors.push(message),
    }, commands: { registerCommand: (name, handler) => { commands.set(name, handler); return { dispose() {} }; } } };
    const context = { subscriptions: [], workspaceState: { get: () => undefined, update: async () => {} } };
    registerServingBuild(context, vscode);
    t.after(() => context.subscriptions.forEach(item => item.dispose()));
    // Act
    await commands.get("tritonControl.buildServingImage")();
    // Assert
    assert.equal(selected, false);
    assert.equal(errors.length, 1);
    assert.match(errors[0], status === 401 ? /expired/ : /denied/);
  });
}

test("build command submits a frozen task-bound context and displays the exact candidate", { timeout: 5000 }, async t => {
  // Arrange
  const { registerServingBuild } = require("../serving-build");
  const root = await fixture(t), calls = [], commands = new Map(), outputLines = [];
  const taskId = "11111111-1111-1111-1111-111111111111", contextId = "b".repeat(32), buildId = "a".repeat(32);
  const digest = "sha256:" + "c".repeat(64);
  const completed = { id: buildId, task_id: taskId, operation: { state: "succeeded" }, attempts: [{ number: 1, state: "succeeded", destination: "registry/model:attempt", final_digest: digest }] };
  let shown;
  const displayed = new Promise(resolve => { shown = resolve; });
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => {
      calls.push({ method: req.method, url: req.url, headers: req.headers, body: Buffer.concat(chunks) });
      res.setHeader("content-type", "application/json");
      let body;
      if (req.url.startsWith("/api/builds/options")) body = { repositories: ["registry/model"], max_context_bytes: 10000 };
      else if (req.url === "/api/build-contexts") body = { id: contextId, ready: false, operation: { state: "pending" } };
      else if (req.url.endsWith("/archive")) body = { id: contextId, ready: true, operation: { state: "succeeded" } };
      else body = completed;
      res.end(JSON.stringify(body));
    });
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const previousUrl = process.env.TRITON_CONTROL_PROFILE_URL, previousToken = process.env.TRITON_CONTROL_PROFILE_TOKEN;
  process.env.TRITON_CONTROL_PROFILE_URL = `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/code`;
  process.env.TRITON_CONTROL_PROFILE_TOKEN = "fixture";
  t.after(() => {
    if (previousUrl === undefined) delete process.env.TRITON_CONTROL_PROFILE_URL; else process.env.TRITON_CONTROL_PROFILE_URL = previousUrl;
    if (previousToken === undefined) delete process.env.TRITON_CONTROL_PROFILE_TOKEN; else process.env.TRITON_CONTROL_PROFILE_TOKEN = previousToken;
  });
  const readFile = fs.readFile;
  t.mock.method(fs, "readFile", (...args) => args[0] === "/inputs/verified/task.json" ? Promise.resolve(JSON.stringify({ task_id: taskId })) : readFile(...args));
  await fs.rename(path.join(root, "Dockerfile"), path.join(root, "dockerfile"));
  await fs.writeFile(path.join(root, "dockerfile"), "FROM scratch\n");
  await fs.writeFile(path.join(root, "weights.bin"), Buffer.alloc(20000));
  const inputs = ["registry/model:v2"];
  const vscode = { ProgressLocation: { Notification: 1 }, window: {
    createOutputChannel: () => ({ dispose() {}, show() {}, appendLine(line) { outputLines.push(line); if (line.startsWith("Candidate runtime:")) shown(); } }),
    showInputBox: async () => inputs.shift(), showQuickPick: async () => "registry/model",
    showWarningMessage: async () => "Build serving image", showErrorMessage: async message => { throw new Error(message); },
    withProgress: async (options, run) => run({ report() {} }, { isCancellationRequested: false }),
  }, commands: { registerCommand: (name, handler) => { commands.set(name, handler); return { dispose() {} }; } } };
  const context = { subscriptions: [], workspaceState: { get: () => undefined, update: async () => {} } };
  registerServingBuild(context, vscode);
  t.after(() => context.subscriptions.forEach(item => item.dispose()));
  // Act
  await commands.get("tritonControl.buildServingImage")({ fsPath: path.join(root, "dockerfile") });
  await displayed;
  // Assert
  const admission = calls.find(call => call.url === "/api/build-contexts");
  const upload = calls.find(call => call.url.endsWith("/archive"));
  const build = calls.find(call => call.url === "/api/builds" && call.method === "POST");
  assert.equal(JSON.parse(admission.body).dockerfile_only, true);
  assert.equal(JSON.parse(admission.body).staging_profile, undefined);
  assert.equal(JSON.parse(admission.body).dockerfile, "dockerfile");
  assert.ok(!JSON.parse(admission.body).allowed_paths.includes("weights.bin"));
  assert.equal(JSON.parse(admission.body).task_id, taskId);
  assert.equal(JSON.parse(admission.body).archive_digest, "sha256:" + crypto.createHash("sha256").update(upload.body).digest("hex"));
  assert.deepEqual(JSON.parse(build.body), { task_id: taskId, context_id: contextId, repository: "registry/model", tag: "v2" });
  assert.equal(build.headers["x-triton-build-workspace"], "dev/code");
  assert.ok(build.headers["idempotency-key"]);
  assert.ok(outputLines.some(line => line.includes("registry/model@" + digest)));
  assert.ok(outputLines.some(line => line.includes("not production readiness")));
});


for (const command of ["buildServingImage", "inspectServingBuilds"]) {
  test(`${command} explains how to leave a personal workspace before reading build data`, async t => {
    // Arrange
    const { registerServingBuild } = require("../serving-build");
    workspaceEnvironment(t, "http://control.test/api/development/workspace-s3-profiles/dev/personal");
    t.mock.method(fs, "readFile", async () => { throw Object.assign(new Error("ENOENT: private path"), { code: "ENOENT" }); });
    const commands = new Map(), errors = [];
    const context = { subscriptions: [] };
    const vscode = { window: {
      createOutputChannel: () => ({ dispose() {} }),
      showErrorMessage: async message => errors.push(message),
    }, commands: { registerCommand: (name, handler) => { commands.set(name, handler); return { dispose() {} }; } } };
    registerServingBuild(context, vscode);
    t.after(() => context.subscriptions.forEach(item => item.dispose()));
    // Act
    await commands.get(`tritonControl.${command}`)();
    // Assert
    assert.deepEqual(errors, ["Open an assigned task workspace from Triton Control first."]);
  });
}

test("inspect explains empty task history without showing an empty picker", async t => {
  // Arrange
  const { registerServingBuild } = require("../serving-build");
  const calls = [], messages = [], commands = new Map();
  const taskId = "11111111-1111-1111-1111-111111111111";
  const server = http.createServer((req, res) => {
    calls.push(req.url);
    res.setHeader("content-type", "application/json");
    res.end("[]");
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  workspaceEnvironment(t, `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/task`);
  t.mock.method(fs, "readFile", async () => JSON.stringify({ task_id: taskId }));
  let picked = false;
  const context = { subscriptions: [] };
  const vscode = { window: {
    createOutputChannel: () => ({ dispose() {} }),
    showQuickPick: async () => { picked = true; },
    showInformationMessage: async message => messages.push(message),
    showErrorMessage: async message => { throw new Error(message); },
  }, commands: { registerCommand: (name, handler) => { commands.set(name, handler); return { dispose() {} }; } } };
  registerServingBuild(context, vscode);
  t.after(() => context.subscriptions.forEach(item => item.dispose()));
  // Act
  await commands.get("tritonControl.inspectServingBuilds")();
  // Assert
  assert.deepEqual(calls, [`/api/builds?task_id=${taskId}`]);
  assert.deepEqual(messages, ["No serving builds for this task yet."]);
  assert.equal(picked, false);
});

function workspaceEnvironment(t, url) {
  for (const [name, value] of Object.entries({ TRITON_CONTROL_PROFILE_URL: url, TRITON_CONTROL_PROFILE_TOKEN: "fixture" })) {
    const previous = process.env[name];
    process.env[name] = value;
    t.after(() => { if (previous === undefined) delete process.env[name]; else process.env[name] = previous; });
  }
}

async function recoveryFixture(t, initial, loseResponse = false) {
  const root = await fixture(t), calls = [], errors = [], commands = new Map(), state = new Map();
  const taskId = "11111111-1111-1111-1111-111111111111";
  const oldId = "b".repeat(32), newId = "c".repeat(32);
  let originalKey, ready = false;
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => {
      const key = req.headers["idempotency-key"];
      calls.push({ route: req.url, method: req.method, key, body: Buffer.concat(chunks) });
      res.setHeader("content-type", "application/json");
      let result;
      if (req.url.startsWith("/api/builds/options")) result = { repositories: ["registry/model"], max_context_bytes: 10000 };
      else if (req.url === "/api/build-contexts") {
        originalKey ??= key;
        if (key === originalKey) result = { id: oldId, ...initial };
        else {
          if (loseResponse) { loseResponse = false; req.socket.destroy(); return; }
          result = { id: newId, ready, operation: { state: ready ? "succeeded" : "pending" } };
        }
      } else if (req.url.endsWith("/archive")) {
        ready = true;
        result = { id: req.url.split("/")[3], ready, operation: { state: "succeeded" } };
      } else result = { id: "a".repeat(32), operation: { state: "succeeded" }, attempts: [] };
      res.end(JSON.stringify(result));
    });
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  workspaceEnvironment(t, `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/task`);
  const readFile = fs.readFile;
  t.mock.method(fs, "readFile", (...args) => args[0] === "/inputs/verified/task.json" ? Promise.resolve(JSON.stringify({ task_id: taskId })) : readFile(...args));
  const context = { subscriptions: [], workspaceState: {
    get: key => state.get(key), update: async (key, value) => { state.set(key, value); },
  } };
  const vscode = { ProgressLocation: { Notification: 1 }, window: {
    createOutputChannel: () => ({ dispose() {}, show() {}, appendLine() {} }),
    showInputBox: async options => options.value, showQuickPick: async () => "registry/model",
    showWarningMessage: async () => "Build serving image", showErrorMessage: async error => errors.push(error),
    withProgress: async (_, run) => run({ report() {} }, { isCancellationRequested: false }),
  }, commands: { registerCommand: (name, handler) => { commands.set(name, handler); return { dispose() {} }; } } };
  const register = () => require("../serving-build").registerServingBuild(context, vscode);
  register();
  t.after(() => context.subscriptions.forEach(item => item.dispose()));
  return { calls, errors, oldId, newId,
    run: () => commands.get("tritonControl.buildServingImage")({ fsPath: root }),
    restart: () => { context.subscriptions.forEach(item => item.dispose()); context.subscriptions = []; register(); },
  };
}

for (const state of ["succeeded", "failed", "cancelled"]) {
  test(`new submission replaces an unusable ${state} context without changing files`, async t => {
    // Arrange
    const fixture = await recoveryFixture(t, { ready: false, operation: { state }, expires_at: state === "succeeded" ? "2000-01-01T00:00:00Z" : "2100-01-01T00:00:00Z" });
    // Act
    await fixture.run();
    // Assert
    const admissions = fixture.calls.filter(call => call.route === "/api/build-contexts");
    assert.equal(admissions.length, 2);
    assert.notEqual(admissions[0].key, admissions[1].key);
    assert.deepEqual(admissions[0].body, admissions[1].body);
    assert.ok(fixture.calls.some(call => call.route === `/api/build-contexts/${fixture.newId}/archive`));
    assert.equal(JSON.parse(fixture.calls.find(call => call.route === "/api/builds").body).context_id, fixture.newId);
    assert.deepEqual(fixture.errors, []);
  });
}

test("replacement admission with a lost response reuses its key after editor restart", async t => {
  // Arrange
  const fixture = await recoveryFixture(t, { ready: false, operation: { state: "succeeded" } }, true);
  // Act
  await fixture.run();
  fixture.restart();
  await fixture.run();
  // Assert
  const admissions = fixture.calls.filter(call => call.route === "/api/build-contexts");
  assert.equal(admissions.length, 3);
  assert.notEqual(admissions[0].key, admissions[1].key);
  assert.equal(admissions[1].key, admissions[2].key);
  assert.equal(fixture.calls.filter(call => call.route === "/api/builds").length, 1);
  assert.equal(fixture.errors.length, 1);
});

test("pending context is resumed without replacing its idempotency key", async t => {
  // Arrange
  const fixture = await recoveryFixture(t, { ready: false, operation: { state: "pending" } });
  // Act
  await fixture.run();
  // Assert
  assert.equal(fixture.calls.filter(call => call.route === "/api/build-contexts").length, 1);
  assert.ok(fixture.calls.some(call => call.route === `/api/build-contexts/${fixture.oldId}/archive`));
  assert.deepEqual(fixture.errors, []);
});

test("Dockerfile menus match the workspace filename regardless of case", () => {
  const menus = require("../package.json").contributes.menus;
  for (const location of ["explorer/context", "editor/context"]) {
    const rule = menus[location].find(item => item.command === "tritonControl.buildServingImage").when;
    const [, expression, flags] = rule.match(/resourceFilename =~ \/(.+?)\/(i?)/);
    const matches = new RegExp(expression, flags);
    for (const name of ["dockerfile", "Dockerfile", "Dockerfile.gpu"]) assert.ok(matches.test(name));
    assert.ok(!matches.test("requirements.txt"));
  }
});

for (const optional of [false, true]) test("Validate Model submits the chosen task inputs (optional: " + optional + ")", async t => {
  const task = crypto.randomUUID();
  const identity = "sha256:" + "a".repeat(64);
  const calls = [];
  const server = http.createServer(async (req, res) => {
    const manual = optional && calls.length === 1;
    assert.equal(req.url, `/api/preparation-tasks/${task}/workspace-validation` + (manual ? "?manual_test=true" : ""));
    assert.equal(req.headers["x-triton-build-workspace"], "dev/task");
    calls.push(req.method);
    if (optional && calls.length === 1) return res.end(JSON.stringify({validationRequired: false}));
    if (req.method === "GET") {
      const manifest = { startup: { models: [{ name: "iris", versions: ["7"] }] },
        image: "image@" + identity, dataset: {uri: "data"}, expectedOutputs: {uri: "expected"}, criteria: [] };
      res.end(JSON.stringify({choices: [{label: "Old folder", candidateDigest: "old", identity: "old", manifest}, {label: "CPU inference", candidateDigest: "current", identity, manifest}], attempts: [], missing: []}));
    } else {
      let body = "";
      for await (const chunk of req) body += chunk;
      assert.deepEqual(JSON.parse(body), {identity});
      assert.ok(req.headers["idempotency-key"]);
      res.end(JSON.stringify({id: "attempt-7", state: "pending"}));
    }
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  workspaceEnvironment(t, `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/task`);
  t.mock.method(fs, "readFile", async () => JSON.stringify({task_id: task}));
  const commands = new Map(), lines = [];
  const context = {subscriptions: [], workspaceState: {get: () => undefined, update: async () => {}}};
  const folder = {path: "/workspace/conversion/iris"};
  const vscode = {commands: {executeCommand: async (name, resource, capture) => {
    assert.equal(name, "tritonControl.saveConvertedModel"); assert.equal(resource, folder); assert.equal(capture, true); return "current";
  }, registerCommand(name, fn) { commands.set(name, fn); return {dispose() {}}; }},
    window: {createOutputChannel: () => ({show() {}, dispose() {}, appendLine: text => lines.push(text)}),
      showQuickPick: async options => { assert.equal(options.length, 1); assert.match(options[0].description, /iris v7/); return options[0]; },
      showErrorMessage: message => assert.fail(message)}};
  require("../serving-build").registerServingBuild(context, vscode);
  t.after(() => context.subscriptions.forEach(item => item.dispose()));
  await commands.get("tritonControl.validateModel")(folder);
  assert.deepEqual(calls, optional ? ["GET", "GET", "POST"] : ["GET", "POST"]);
  assert.match(lines[0], /attempt-7: pending/);
});


test("validation visibility follows the verified task in both code-server menus", async t => {
  workspaceEnvironment(t, "http://localhost/api/development/workspace-s3-profiles/dev/workspace");
  const calls = [];
  const vscode = { commands: { executeCommand: async (...args) => calls.push(args) } };
  const { setValidationContext } = require("../serving-build");
  const read = t.mock.method(fs, "readFile", async () => { throw new Error("ENOENT"); });
  await setValidationContext(vscode);
  read.mock.mockImplementation(async () => JSON.stringify({ task_id: "-".repeat(36) }));
  await setValidationContext(vscode);
  read.mock.mockImplementation(async file => {
    assert.equal(file, "/inputs/verified/task.json");
    return JSON.stringify({ task_id: crypto.randomUUID() });
  });
  await setValidationContext(vscode);
  const key = "tritonControl.taskWorkspace";
  assert.deepEqual(calls, [false, false, true].map(value => ["setContext", key, value]));
  const menus = require("../package.json").contributes.menus;
  const visibility = menu => menus[menu].find(item => item.command === "tritonControl.validateModel").when;
  assert.equal(visibility("commandPalette"), key);
  assert.equal(visibility("view/title"), "view == tritonControl.workspaceActions && " + key);
});

test("task workspace selects an authorized destination without requesting writer connections", async t => {
  // Arrange
  const task = crypto.randomUUID(), destination = crypto.randomUUID();
  const calls = [], output = [], errors = [];
  const server = http.createServer(async (req, res) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    calls.push({ method: req.method, route: req.url, body });
    res.end(JSON.stringify(req.method === "GET"
      ? { destinations: [{ id: destination, name: "Production" }] }
      : { model_location: "s3://models/verified", metadata_location: "s3://plans/task.json", startup_args: ["--model-control-mode=none"] }));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  workspaceEnvironment(t, `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/task`);
  t.mock.method(fs, "readFile", async () => JSON.stringify({ task_id: task }));
  const commands = new Map(), context = { subscriptions: [] };
  const vscode = {
    commands: { registerCommand(name, fn) { commands.set(name, fn); return { dispose() {} }; } },
    window: { createOutputChannel: () => ({ show() {}, dispose() {}, appendLine(line) { output.push(line); } }),
      showQuickPick: async choices => choices[0], showErrorMessage: async message => errors.push(message) },
  };
  require("../serving-build").registerServingBuild(context, vscode);
  t.after(() => context.subscriptions.forEach(item => item.dispose()));
  // Act
  await commands.get("tritonControl.choosePublishDestination")();
  // Assert
  assert.deepEqual(errors, []);
  assert.deepEqual(calls, [
    {method:"GET", route:`/api/publish-destinations/tasks/${task}/choices`, body:""},
    {method:"PUT", route:`/api/publish-destinations/tasks/${task}/selection`, body:JSON.stringify({destination_id:destination})},
  ]);
  assert.match(output[0], /model-control-mode=none/);
});

for (const outcome of ["succeeded", "failed", "cancelled"]) {
  test("Publish runs the missing registry build inline: " + outcome, async t => {
    const commands = new Map(), executed = [], calls = [], errors = [];
    const digest = "sha256:" + "2".repeat(64), image = "registry/model@" + digest;
    const task = crypto.randomUUID(), destination = crypto.randomUUID();
    let reads = 0;
    const server = http.createServer(async (req, res) => {
      let raw = "";
      for await (const chunk of req) raw += chunk;
      calls.push(req.url);
      let body;
      if (req.url.endsWith("/workspace-validation")) {
        const nextAction = ["select_model", "build_image", null][reads++];
        body = {validationRequired: false, nextAction, attempts: [], choices: [], missing: [],
          untestedChoices: nextAction ? [] : ["registry/other@" + digest, image].map(runtime =>
            ({identity: runtime, image: runtime, models: [{name: "iris", versions: ["1"]}], candidateDigest: "captured"}))};
      } else if (req.url.startsWith("/api/builds/options")) {
        body = {repositories: ["registry/model"], max_context_bytes: 4096, workspace_image: "registry/triton:26.06"};
      } else if (req.url === "/api/build-contexts") {
        assert.equal(JSON.parse(raw).dockerfile_only, true);
        body = {id: "context", ready: false, operation: {state: "pending"}};
      } else if (req.url.endsWith("/archive")) {
        assert.ok(raw.includes("FROM registry/triton:26.06\n"));
        body = {id: "context", ready: true};
      } else if (req.url === "/api/builds") {
        assert.equal(JSON.parse(raw).task_id, task);
        body = {id: "build"};
      } else if (req.url === "/api/builds/build") {
        body = {operation: {state: outcome}, attempts: [{number: 1, state: outcome, destination: "registry/model:tag", final_digest: digest}]};
      } else if (req.url.endsWith("/choices")) body = {selected: destination, destinations: [{id: destination, name: "Team"}]};
      else if (req.url.includes("/preview/")) body = {destination_revision: "revision"};
      else if (req.url.endsWith("/publish")) {
        assert.deepEqual(JSON.parse(raw), {identity: image, attempt: null, destination_revision: "revision"});
        body = {release_link: "s3://bucket/release.json"};
      } else assert.fail(req.url);
      res.end(JSON.stringify(body));
    });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => new Promise(resolve => server.close(resolve)));
    workspaceEnvironment(t, `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/task`);
    t.mock.method(fs, "readFile", async () => JSON.stringify({task_id: task}));
    const folder = {path: "/workspace/conversion/iris", fsPath: "/workspace/conversion/iris"};
    t.mock.method(fs, "readdir", async dir => dir === "/workspace/conversion" ? [] : ["config.pbtxt", "1"]);
    const context = {subscriptions: [], workspaceState: {get() {}, async update() {}}};
    const vscode = { Uri: {file: path => ({path})}, ProgressLocation: {Notification: 1},
      commands: {
        registerCommand(name, fn) { commands.set(name, fn); return {dispose() {}}; },
        async executeCommand(...args) { executed.push(args); return "captured"; },
      },
      window: {
        createOutputChannel: () => ({dispose() {}, show() {}, appendLine() {}}),
        showOpenDialog: async () => [folder], showErrorMessage: async message => errors.push(message),
        showInformationMessage: async message => { assert.match(message, /^Published iris/); },
        withProgress: (_, fn) => fn({report() {}}, {isCancellationRequested: false}),
      },
    };
    require("../serving-build").registerServingBuild(context, vscode);
    t.after(() => context.subscriptions.forEach(item => item.dispose()));
    await commands.get("tritonControl.publishModel")();
    assert.deepEqual(executed, [["tritonControl.saveConvertedModel", folder, true]]);
    assert.equal(calls.filter(route => route.endsWith("/publish")).length, outcome === "succeeded" ? 1 : 0);
    if (outcome === "succeeded") assert.deepEqual(errors, []);
    else assert.match(errors[0], new RegExp("build " + outcome));
  });
}

for (const action of ["Saved destination", "Change destination", "Validate first", "Resume validation", "Untested", "Publish", "Other folder", undefined]) {
  test("Publish model " + (action || "cancel"), async t => {
    const task = crypto.randomUUID(), destination = crypto.randomUUID();
    const calls = [], copied = [], commands = new Map(), subscriptions = [];
    const otherDestination = crypto.randomUUID();
    const release = "s3://releases/iris.json?versionId=v7";
    const server = http.createServer(async (req, res) => {
      let body = "";
      for await (const chunk of req) body += chunk;
      const route = req.url.split("/").pop();
      calls.push({route, body: body && JSON.parse(body)});
      const needsValidation = ["Validate first", "Resume validation"].includes(action) && calls.length === 1;
      const responses = {
        "workspace-validation": req.method === "POST" ? {id: "report"} : {
          attempts: needsValidation ? [] : [{id: "report", state: "succeeded", result: {envelope: {validUntil: "2099-01-01T00:00:00Z"}}}], choices: [{identity: "manifest", candidateDigest: "current", passingAttempt: needsValidation ? null : "report", label: "Iris",
          manifest: {image: "runtime", startup: {models: [{name: "iris", versions: ["7"]}]}}}]},
        choices: {selected: ["Saved destination", "Validate first"].includes(action) ? destination : null, destinations: [{id: destination, name: "Production"}]},
        [destination]: {destination_revision: "revision", model_location: "s3://models/iris", metadata_location: "s3://releases"},
        selection: {}, publish: {release_link: release},
      };
      if (action === "Change destination") {
        responses.choices.selected = null;
        responses.choices.destinations.push({id: otherDestination, name: "Other"});
        responses[otherDestination] = responses[destination];
      }
      if (action === "Untested") {
        responses["workspace-validation"] = {validationRequired: false, missing: [], attempts: [], choices: [],
          untestedChoices: [{identity: "manifest", image: "runtime", label: "Not tested", models: [{name: "iris", versions: ["7"]}]}]};
        responses.choices.selected = destination;
      }
      res.end(JSON.stringify(responses[route]));
    });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => new Promise(resolve => server.close(resolve)));
    workspaceEnvironment(t, `http://127.0.0.1:${server.address().port}/api/development/workspace-s3-profiles/dev/task`);
    t.mock.method(fs, "readFile", async () => JSON.stringify({task_id: task}));
    const vscode = {commands: {async executeCommand(command) { assert.equal(command, "tritonControl.saveConvertedModel"); return action === "Other folder" ? "other-candidate" : "current"; }, registerCommand(name, fn) { commands.set(name, fn); return {dispose() {}}; }},
      ProgressLocation: {Notification: 1}, env: {clipboard: {writeText: text => copied.push(text)}},
      window: {createOutputChannel: () => ({dispose() {}, appendLine() {}}), showErrorMessage: assert.fail,
        showQuickPick: async choices => !action ? undefined : choices.find(choice => choice.id === otherDestination) || choices[0],
        withProgress: (_, fn) => fn({}, {isCancellationRequested: false}), showInformationMessage: async (message, option) => {
          if (action === "Other folder") { assert.match(message, /No saved model candidate for "other"/); return; }
          assert.match(message, /Published iris v7/);
          if (action === "Untested") assert.match(message, /Not tested/);
          assert.equal(option, "Copy release link");
          return option;
        }}};
    require("../serving-build").registerServingBuild({subscriptions, workspaceState: {get() { return action === "Resume validation" ? {runId: "report"} : undefined; }, async update() {}}}, vscode);
    t.after(() => subscriptions.forEach(item => item.dispose()));

    const resource = action === "Publish" ? {path: "/workspace/conversion/iris"}
      : action === "Other folder" ? {path: "/workspace/conversion/other"} : undefined;
    await commands.get("tritonControl.publishModel")(resource);
    if (action === "Other folder") {
      assert.deepEqual(calls.map(call => call.route), ["workspace-validation"]);
      return;
    }

    if (action === "Resume validation") assert.equal(calls.filter(c => c.route === "workspace-validation" && c.body).length, 0);
    if (action === "Change destination") assert.deepEqual(calls.find(c => c.route === "selection").body, {destination_id: otherDestination});
    assert.deepEqual(copied, action ? [release] : []);
    assert.deepEqual(calls.filter(c => c.route === "publish").map(c => c.body), action
      ? [{identity: "manifest", attempt: action === "Untested" ? null : "report", destination_revision: "revision"}] : []);
  });
}
