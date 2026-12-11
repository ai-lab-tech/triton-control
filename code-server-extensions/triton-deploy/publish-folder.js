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

async function publishFolder(connection, base, resource, image, revision, progress) {
  const root = resource.fsPath;
  const files = await planUpload([root], ["/workspace/conversion"], "");
  const wrapper = path.basename(root) + "/";
  const single = files.some(f => f.key === wrapper + "config.pbtxt");
  const indexed = new Map();
  for (const file of files) {
    const relative = single ? file.key : file.key.slice(wrapper.length);
    indexed.set(relative, {...file, digest: "sha256:" + await hashFile(file.file)});
  }
  const body = {image, destination_revision: revision,
    runtime_version: process.env.NVIDIA_TRITON_SERVER_VERSION || process.env.TRITON_SERVER_VERSION,
    files: [...indexed].map(([path, f]) => ({path, size: f.size, digest: f.digest}))};
  const prepared = await request(connection, base + "/folder-uploads", {method: "POST", body});
  if (prepared.release_link) return prepared;
  for (const item of prepared.uploads) {
    const file = indexed.get(item.path);
    if (!file) throw new Error("The publish destination requested an unknown file.");
    progress.report({message: item.path});
    await upload(file, item.url, prepared.ca_pem);
  }
  return request(connection, base + "/publish-folder", {method: "POST", body});
}

module.exports = { publishFolder };
