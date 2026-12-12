const fs = require("node:fs");
const { createHash } = require("node:crypto");
const https = require("node:https");
const path = require("node:path");
const tls = require("node:tls");
const { planUpload } = require("./s3-files");
const { hashFile } = require("./s3-client");
const { request } = require("./build-client");

function transfer(url, method, ca, headers, body, signal) {
  if (new URL(url).protocol !== "https:") throw new Error("Publish destination must use HTTPS.");
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const req = https.request(url, {method, signal, headers, ca: ca ? [...tls.rootCertificates, ca] : undefined}, res => {
      const chunks = [];
      let size = 0;
      res.on("data", chunk => {
        size += chunk.length;
        if (size <= 64 * 1024) chunks.push(chunk);
        else {
          reject(new Error("Upload response too large."));
          res.destroy();
        }
      });
      res.on("error", reject);
      res.on("end", () => resolve({status: res.statusCode, etag: res.headers.etag,
        text: Buffer.concat(chunks).toString("utf8")}));
    });
    req.on("error", reject);
    req.setTimeout(120000, () => req.destroy(new Error("Upload stalled.")));
    if (body && typeof body.pipe === "function") {
      body.on("error", error => req.destroy(error));
      req.on("close", () => body.destroy());
      body.pipe(req);
    } else req.end(body);
  });
}

function requireSuccess(response) {
  if (response.status < 200 || response.status >= 300) {
    throw new Error("Upload to the publish destination failed (HTTP " + response.status + ").");
  }
}

async function uploadFile(item, file, ca, progress, signal) {
  signal?.throwIfAborted();
  if (!item.multipart) {
    const result = await transfer(item.url, "PUT", ca, {
      "Content-Length": file.size, "If-None-Match": "*",
      "x-amz-checksum-sha256": Buffer.from(item.digest.slice(7), "hex").toString("base64"),
    }, fs.createReadStream(file.file, {signal}), signal);
    if (result.status !== 412) requireSuccess(result);
    return;
  }
  const {part_size, part_urls, complete_url} = item.multipart;
  if (!Number.isSafeInteger(part_size) || part_size <= 0 || part_urls.length !== Math.ceil(file.size / part_size)) {
    throw new Error("Invalid multipart upload plan.");
  }
  const parts = [];
  const checksum = createHash("sha256");
  for (const [index, url] of part_urls.entries()) {
    signal?.throwIfAborted();
    const start = index * part_size;
    const length = Math.min(file.size - start, part_size);
    progress.report({message: item.path + " (" + (index + 1) + "/" + part_urls.length + ")"});
    const stream = fs.createReadStream(file.file, {start, end: start + length - 1, signal});
    stream.on("data", chunk => checksum.update(chunk));
    const result = await transfer(url, "PUT", ca, {"Content-Length": length}, stream, signal);
    requireSuccess(result);
    if (!result.etag) throw new Error("Missing multipart upload ETag.");
    const etag = result.etag.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    parts.push("<Part><PartNumber>" + (index + 1) + "</PartNumber><ETag>" + etag + "</ETag></Part>");
  }
  if ("sha256:" + checksum.digest("hex") !== item.digest) throw new Error("Workspace file changed: " + item.path);
  const body = Buffer.from("<CompleteMultipartUpload>" + parts.join("") + "</CompleteMultipartUpload>");
  const response = await transfer(complete_url, "POST", ca, {
    "Content-Type": "application/xml", "Content-Length": body.length, "If-None-Match": "*",
  }, body, signal);
  if (response.status === 412) return false;
  requireSuccess(response);
  // S3 can send HTTP 200 before the server-side completion has finished.
  if (!/<CompleteMultipartUploadResult(?:\s|>)/.test(response.text)) throw new Error("Multipart completion failed.");
  return true;
}

function cancellationSignal(token) {
  const controller = new AbortController();
  const subscription = token?.onCancellationRequested?.(() => controller.abort());
  if (token?.isCancellationRequested) controller.abort();
  return {signal: controller.signal, dispose: () => subscription?.dispose()};
}

async function indexFolder(resource, signal) {
  const root = resource.fsPath;
  // Existing production objects only need a checksum, regardless of their size.
  const files = await planUpload([root], ["/workspace/conversion"], "", signal, Infinity);
  const wrapper = path.basename(root) + "/";
  const single = files.some(f => f.key === wrapper + "config.pbtxt");
  const indexed = new Map();
  for (const file of files) {
    const relative = single ? file.key : file.key.slice(wrapper.length);
    indexed.set(relative, file);
  }
  return indexed;
}

async function uploadMissing(resource, prepared, progress, indexed, token) {
  const {signal, dispose} = cancellationSignal(token);
  const pending = new Set(prepared.uploads.filter(item => item.multipart));
  try {
    indexed ??= await indexFolder(resource, signal);
    for (const item of prepared.uploads) {
      const file = indexed.get(item.path);
      if (!file || file.size !== item.size) throw new Error("Missing or changed workspace file: " + item.path);
      progress.report({message: item.path});
      if (await uploadFile(item, file, prepared.ca_pem, progress, signal)) pending.delete(item);
    }
  } finally {
    dispose();
    for (const item of pending) {
      // Preserve the original failure when S3 has already discarded the upload.
      await transfer(item.multipart.abort_url, "DELETE", prepared.ca_pem, {}).catch(() => {});
    }
  }
}

async function publishFolder(connection, base, resource, image, revision, progress, resources, token) {
  const body = {image, serving_resources: resources, destination_revision: revision,
    runtime_version: process.env.NVIDIA_TRITON_SERVER_VERSION || process.env.TRITON_SERVER_VERSION};
  const {signal, dispose} = cancellationSignal(token);
  try {
    signal.throwIfAborted();
    await request(connection, base + "/folder-preflight", {method: "POST", body});
    const indexed = await indexFolder(resource, signal);
    let hashed = 0;
    for (const file of indexed.values()) {
      const label = "Hashing " + (++hashed) + "/" + indexed.size + ": " + file.key;
      progress.report({message: label});
      let nextUpdate = Date.now() + 500;
      file.digest = "sha256:" + await hashFile(file.file, signal, bytes => {
        if (Date.now() >= nextUpdate || bytes === file.size) {
          progress.report({message: label + " (" + Math.floor(100 * bytes / file.size) + "%)"});
          nextUpdate = Date.now() + 500;
        }
      });
    }
    signal.throwIfAborted();
    body.files = [...indexed].map(([path, f]) => ({path, size: f.size, digest: f.digest}));
    const prepared = await request(connection, base + "/folder-uploads", {method: "POST", body});
    if (prepared.release_link) return prepared;
    await uploadMissing(resource, prepared, progress, indexed, token);
    signal.throwIfAborted();
    return request(connection, base + "/publish-folder", {method: "POST", body});
  } finally {
    dispose();
  }
}

module.exports = { publishFolder, uploadMissing };
