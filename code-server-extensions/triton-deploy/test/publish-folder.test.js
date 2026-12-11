const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs/promises");
const http = require("node:http");
const https = require("node:https");
const path = require("node:path");
const os = require("node:os");
const { execFileSync } = require("node:child_process");
const { publishFolder } = require("../publish-folder");

test("workspace publishes a single model or a repository directly over HTTPS", async t => {
  // Arrange
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "publish-folder-"));
  t.after(() => fs.rm(root, {recursive: true, force: true}));
  const conversion = path.join(root, "conversion"), model = path.join(conversion, "iris");
  await fs.mkdir(path.join(model, "1"), {recursive: true});
  await fs.writeFile(path.join(model, "config.pbtxt"), "config");
  await fs.writeFile(path.join(model, "1", "model.onnx"), "weights");
  const realpath = fs.realpath.bind(fs);
  t.mock.method(fs, "realpath", pathname => realpath(pathname === "/workspace/conversion" ? conversion : pathname));
  const key = path.join(root, "key"), cert = path.join(root, "cert");
  execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert], {stdio: "ignore"});
  const ca = await fs.readFile(cert, "utf8"), uploaded = [], manifests = [];
  const s3 = https.createServer({key: await fs.readFile(key), cert: ca}, async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    uploaded.push({path: req.url.slice(1), content: Buffer.concat(chunks), headers: req.headers});
    res.end();
  });
  await new Promise(resolve => s3.listen(0, "127.0.0.1", resolve));
  t.after(() => s3.close());
  const base = "/api/publish-destinations/tasks/" + crypto.randomUUID();
  const control = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks));
    manifests.push({route: req.url, body});
    res.end(JSON.stringify(req.url.endsWith("/folder-uploads") ? {ca_pem: ca,
      uploads: body.files.map(file => ({path: file.path, url: `https://127.0.0.1:${s3.address().port}/${file.path}`}))}
      : {release_link: "s3://releases/iris.json"}));
  });
  await new Promise(resolve => control.listen(0, "127.0.0.1", resolve));
  t.after(() => control.close());
  const connection = {endpoint: `http://127.0.0.1:${control.address().port}`, workload: "dev/task", token: "task-token"};

  // Act
  for (const fsPath of [model, conversion]) {
    await publishFolder(connection, base, {fsPath}, "selected-image", "selected-revision", {report() {}});
  }

  // Assert
  assert.deepEqual(manifests.map(m => m.route), [base + "/folder-uploads", base + "/publish-folder",
    base + "/folder-uploads", base + "/publish-folder"]);
  assert.deepEqual(manifests[0].body, manifests[1].body);
  assert.deepEqual(manifests[0].body, manifests[2].body);
  assert.equal(manifests[0].body.image, "selected-image");
  assert.equal(manifests[0].body.destination_revision, "selected-revision");
  assert.deepEqual(uploaded.map(f => f.path), ["iris/1/model.onnx", "iris/config.pbtxt", "iris/1/model.onnx", "iris/config.pbtxt"]);
  for (const file of uploaded) {
    assert.equal(file.headers.authorization, undefined);
    assert.equal(file.headers["if-none-match"], "*");
    assert.equal(file.headers["x-amz-checksum-sha256"], crypto.createHash("sha256").update(file.content).digest("base64"));
  }
});
