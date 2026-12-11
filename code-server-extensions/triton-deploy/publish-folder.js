const fs = require("node:fs");
const https = require("node:https");
const path = require("node:path");
const { planUpload } = require("./s3-files");
const { hashFile } = require("./s3-client");
const { request } = require("./build-client");

async function upload(file, url, ca) {
  if (new URL(url).protocol !== "https:") throw new Error("Publish destination must use HTTPS.");
  await new Promise((resolve, reject) => {
    const input = fs.createReadStream(file.file);
    const req = https.request(url, {method: "PUT", ca: ca || undefined, headers: {
      "Content-Length": file.size, "If-None-Match": "*",
      "x-amz-checksum-sha256": Buffer.from(file.digest.slice(7), "hex").toString("base64"),
    }}, response => {
      response.resume();
      response.on("error", reject);
      response.on("end", () => {
        // A concurrent publication can create the same immutable object. Finalization verifies its bytes.
        if (response.statusCode === 412 || (response.statusCode >= 200 && response.statusCode < 300)) resolve();
        else reject(new Error("Upload to the publish destination failed (HTTP " + response.statusCode + ")."));
      });
    });
    input.on("error", error => req.destroy(error));
    req.on("error", () => reject(new Error("Could not upload the selected file to the publish destination.")));
    req.on("close", () => input.destroy());
    req.setTimeout(120000, () => req.destroy(new Error("Upload stalled.")));
    input.pipe(req);
  });
}

async function indexFolder(resource) {
  const root = resource.fsPath;
  // Existing production objects only need a checksum, regardless of their size.
  const files = await planUpload([root], ["/workspace/conversion"], "", undefined, Infinity);
  const wrapper = path.basename(root) + "/";
  const single = files.some(f => f.key === wrapper + "config.pbtxt");
  const indexed = new Map();
  for (const file of files) {
    const relative = single ? file.key : file.key.slice(wrapper.length);
    indexed.set(relative, file);
  }
  return indexed;
}

async function uploadMissing(resource, prepared, progress, indexed) {
  indexed ??= await indexFolder(resource);
  for (const item of prepared.uploads) {
    const file = indexed.get(item.path);
    if (!file || file.size !== item.size) throw new Error("Missing or changed workspace file: " + item.path);
  }
  for (const item of prepared.uploads) {
    progress.report({message: item.path});
    await upload({...indexed.get(item.path), digest: item.digest}, item.url, prepared.ca_pem);
  }
}

async function publishFolder(connection, base, resource, image, revision, progress, resources) {
  const indexed = await indexFolder(resource);
  for (const file of indexed.values()) file.digest = "sha256:" + await hashFile(file.file);
  const body = {image, serving_resources: resources, destination_revision: revision,
    runtime_version: process.env.NVIDIA_TRITON_SERVER_VERSION || process.env.TRITON_SERVER_VERSION,
    files: [...indexed].map(([path, f]) => ({path, size: f.size, digest: f.digest}))};
  const prepared = await request(connection, base + "/folder-uploads", {method: "POST", body});
  if (prepared.release_link) return prepared;
  await uploadMissing(resource, prepared, progress, indexed);
  return request(connection, base + "/publish-folder", {method: "POST", body});
}

module.exports = { publishFolder, uploadMissing };
