const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs/promises");
const http = require("node:http");
const https = require("node:https");
const path = require("node:path");
const os = require("node:os");
const { execFileSync } = require("node:child_process");
const { publishFolder, uploadMissing } = require("../publish-folder");

async function publicationFixture(t, {existing = false, rejectPreflight = false} = {}) {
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
    res.setHeader("ETag", '"part"');
    res.end(req.method === "POST" ? "<CompleteMultipartUploadResult><ETag>assembled</ETag></CompleteMultipartUploadResult>" : "");
  });
  await new Promise(resolve => s3.listen(0, "127.0.0.1", resolve));
  t.after(() => s3.close());
  const base = "/api/publish-destinations/tasks/" + crypto.randomUUID();
  const control = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks));
    manifests.push({route: req.url, body});
    if (rejectPreflight) res.statusCode = 409;
    res.end(JSON.stringify(req.url.endsWith("/folder-uploads") ? {ca_pem: ca,
      uploads: existing ? [] : body.files.map(file => ({...file, url: `https://127.0.0.1:${s3.address().port}/${file.path}`}))}
      : {release_link: "s3://releases/iris.json"}));
  });
  await new Promise(resolve => control.listen(0, "127.0.0.1", resolve));
  t.after(() => control.close());
  const connection = {endpoint: `http://127.0.0.1:${control.address().port}`, workload: "dev/task", token: "task-token"};

  return {model, conversion, uploaded, manifests, connection, base, ca, origin: "https://127.0.0.1:" + s3.address().port};
}

for (const selection of ["model", "conversion"]) {
  test("publishes the selected " + selection + " over HTTPS", async t => {
    // Arrange
    const f = await publicationFixture(t);
    const progress = {report() {}};

    // Act
    await publishFolder(f.connection, f.base, {fsPath: f[selection]}, "image", "revision", progress);

    // Assert
    assert.deepEqual(f.manifests.map(m => m.route), ["/folder-preflight", "/folder-uploads", "/publish-folder"].map(p => f.base + p));
    assert.deepEqual(f.manifests[1].body, f.manifests[2].body);
    assert.deepEqual(f.manifests[0].body, {image: "image", destination_revision: "revision"});
    assert.deepEqual(f.uploaded.map(file => file.path), ["iris/1/model.onnx", "iris/config.pbtxt"]);
    for (const file of f.uploaded) {
      assert.equal(file.headers.authorization, undefined);
      assert.equal(file.headers["if-none-match"], "*");
      assert.equal(file.headers["x-amz-checksum-sha256"], crypto.createHash("sha256").update(file.content).digest("base64"));
    }
  });
}

test("skips upload of existing destination files", async t => {
  // Arrange
  const f = await publicationFixture(t, {existing: true});

  // Act
  await publishFolder(f.connection, f.base, {fsPath: f.model}, "image", "revision", {report() {}});

  // Assert
  assert.deepEqual(f.uploaded, []);
  assert.equal(f.manifests.at(-1).route, f.base + "/publish-folder");
});

test("rejects a denied publication before accessing the selected directory", async t => {
  // Arrange
  const f = await publicationFixture(t, {rejectPreflight: true});

  // Act
  const error = await publishFolder(f.connection, f.base, {fsPath: "/absent"}, "image", "revision", {report() {}}).catch(e => e);

  // Assert
  assert.equal(error.status, 409);
  assert.deepEqual(f.manifests.map(m => m.route), [f.base + "/folder-preflight"]);
});

test("cancelling while hashing stops before requesting upload URLs", async t => {
  // Arrange
  const f = await publicationFixture(t);
  let cancel;
  const token = {onCancellationRequested(listener) { cancel = listener; return {dispose() {}}; }};
  const progress = {report() { cancel(); }};

  // Act
  const error = await publishFolder(f.connection, f.base, {fsPath: f.model}, "image", "revision",
    progress, undefined, token).catch(e => e);

  // Assert
  assert.equal(error.name, "AbortError");
  assert.deepEqual(f.manifests.map(m => m.route), [f.base + "/folder-preflight"]);
});

test("uploads part ranges and completes with the returned ETags", async t => {
  // Arrange
  const f = await publicationFixture(t);
  const item = {path: "iris/1/model.onnx", size: 7, digest: "sha256:" + crypto.createHash("sha256").update("weights").digest("hex"),
    multipart: {part_size: 4, part_urls: [f.origin + "/one", f.origin + "/two"],
    complete_url: f.origin + "/complete", abort_url: f.origin + "/abort"}};

  // Act
  await uploadMissing({fsPath: f.model}, {ca_pem: f.ca, uploads: [item]}, {report() {}});

  // Assert
  assert.deepEqual(f.uploaded.map(obj => obj.path), ["one", "two", "complete"]);
  assert.deepEqual(f.uploaded.slice(0, 2).map(obj => obj.content.toString()), ["weig", "hts"]);
  assert.equal(f.uploaded[2].headers["if-none-match"], "*");
  assert.match(f.uploaded[2].content.toString(), /<PartNumber>2<\/PartNumber><ETag>"part"<\/ETag>/);
});

test("aborts pending multipart uploads when local selection changed", async t => {
  // Arrange
  const f = await publicationFixture(t);
  const item = {path: "missing", size: 7, multipart: {abort_url: f.origin + "/abort"}};

  // Act
  const error = await uploadMissing({fsPath: f.model}, {ca_pem: f.ca, uploads: [item]}, {report() {}}).catch(e => e);

  // Assert
  assert.match(error.message, /changed workspace file/);
  assert.deepEqual(f.uploaded.map(obj => obj.path), ["abort"]);
});
