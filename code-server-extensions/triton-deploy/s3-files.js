const fs = require("node:fs/promises");
const path = require("node:path");

const { hashFile } = require("./s3-client");

function within(root, file) {
  const relative = path.relative(root, file);
  return (
    relative === "" ||
    (relative !== ".." &&
      !relative.startsWith(`..${path.sep}`) &&
      !path.isAbsolute(relative))
  );
}
async function planUpload(sources, roots, prefix, signal, maxFileBytes = 5 * 1024 ** 3) {
  const realRoots = await Promise.all(roots.map((root) => fs.realpath(root)));
  const result = [];
  const keys = new Set();
  async function walk(file, key) {
    signal?.throwIfAborted();
    const stat = await fs.lstat(file);
    if (stat.isSymbolicLink())
      throw new Error(
        "Symbolic links are not uploaded. Select regular workspace files or folders.",
      );
    const real = await fs.realpath(file);
    if (!realRoots.some((root) => within(root, real)))
      throw new Error("Only files inside the open workspace can be uploaded.");
    if (stat.isDirectory()) {
      const names = await fs.readdir(file);
      for (const name of names)
        await walk(path.join(file, name), `${key}/${name}`);
    } else if (stat.isFile()) {
      if (stat.size > maxFileBytes)
        throw new Error("Files over 5 GiB require multipart upload.");
      if (keys.has(key))
        throw new Error(
          `Multiple selected files have the same destination: ${key}`,
        );
      keys.add(key);
      result.push({ file: real, key, size: stat.size });
      if (result.length > 10000)
        throw new Error("Select at most 10,000 files per upload.");
    } else throw new Error("Only regular files and folders can be uploaded.");
  }
  const selected = [...new Set(sources.map((file) => path.resolve(file)))];
  for (const file of selected.filter(
    (file) =>
      !selected.some((parent) => parent !== file && within(parent, file)),
  )) {
    await walk(file, `${prefix}${path.basename(file)}`);
  }
  return result;
}
async function matchesReceipt(files, prefix, receipt) {
  if (files.length !== receipt.objects.length) return false;
  const objects = new Map(receipt.objects.map(obj => [obj.key, obj]));
  for (const file of files) {
    const obj = objects.get(receipt.prefix + "/" + file.key.slice(prefix.length));
    if (!obj || obj.size !== file.size || obj.sha256 !== await hashFile(file.file)) return false;
  }
  return true;
}

module.exports = { planUpload, within, matchesReceipt };
