const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const tls = require("node:tls");
const { Readable, Transform } = require("node:stream");
const { pipeline } = require("node:stream/promises");

const encode = (value) =>
  encodeURIComponent(value).replace(
    /[!\x27()*]/g,
    (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
  );
const hash = (value) => crypto.createHash("sha256").update(value).digest("hex");
const hmac = (key, value) =>
  crypto.createHmac("sha256", key).update(value).digest();

function signedRequest(
  profile,
  method,
  key,
  query = {},
  headers = {},
  payloadHash = hash(""),
  now = new Date(),
  service = false,
) {
  const endpoint = new URL(profile.endpoint);
  if (
    !["https:", "http:"].includes(endpoint.protocol) ||
    endpoint.username ||
    endpoint.password ||
    !["", "/"].includes(endpoint.pathname) ||
    endpoint.search ||
    endpoint.hash
  ) {
    throw new Error(
      "The S3 profile endpoint must be an HTTP(S) host without a path or credentials.",
    );
  }
  if ((!service && !profile.bucket) || !profile.access_key || !profile.secret_key)
    throw new Error("The S3 profile is incomplete.");
  const virtual = !service && profile.force_path_style === false;
  if (virtual) endpoint.hostname = `${profile.bucket}.${endpoint.hostname}`;
  const pathname = service ? "/" : `${virtual ? "" : `/${encode(profile.bucket)}`}/${key.split("/").map(encode).join("/")}`;
  const search = Object.entries(query)
    .map(([k, v]) => [encode(k), encode(v)])
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([k, v]) => `${k}=${v}`)
    .join("&");
  const date = now.toISOString().replace(/[:-]|\.\d{3}/g, "");
  headers = {
    ...headers,
    host: endpoint.host,
    "x-amz-date": date,
    "x-amz-content-sha256": payloadHash,
  };
  const names = Object.keys(headers).sort();
  const canonical = [
    method,
    pathname,
    search,
    names.map((n) => `${n}:${String(headers[n]).trim()}\n`).join(""),
    names.join(";"),
    payloadHash,
  ].join("\n");
  const scope = `${date.slice(0, 8)}/${profile.region || "us-east-1"}/s3/aws4_request`;
  const signingKey = hmac(
    hmac(
      hmac(
        hmac(`AWS4${profile.secret_key}`, date.slice(0, 8)),
        profile.region || "us-east-1",
      ),
      "s3",
    ),
    "aws4_request",
  );
  const signature = hmac(
    signingKey,
    `AWS4-HMAC-SHA256\n${date}\n${scope}\n${hash(canonical)}`,
  ).toString("hex");
  headers.authorization = `AWS4-HMAC-SHA256 Credential=${profile.access_key}/${scope}, SignedHeaders=${names.join(";")}, Signature=${signature}`;
  return {
    protocol: endpoint.protocol,
    hostname: endpoint.hostname.replace(/^\[|\]$/g, ""),
    port: endpoint.port || undefined,
    method,
    path: pathname + (search ? `?${search}` : ""),
    headers,
    rejectUnauthorized: true,
    agent: false,
    ...(profile.ca_certificate
      ? { ca: [...tls.rootCertificates, profile.ca_certificate] }
      : {}),
  };
}

function request(
  profile,
  method,
  key,
  { query, headers, payloadHash, stream, signal, onBytes, service = false } = {},
) {
  return new Promise((resolve, reject) => {
    const options = signedRequest(
      profile,
      method,
      key,
      query,
      headers,
      payloadHash,
      undefined,
      service,
    );
    const req = (options.protocol === "https:" ? https : http).request(
      { ...options, signal },
      (res) => {
        const chunks = [];
        let size = 0;
        res.on("data", (chunk) => {
          size += chunk.length;
          if (size > 4 * 1024 * 1024)
            req.destroy(new Error("S3 response exceeds 4 MiB."));
          else chunks.push(chunk);
        });
        res.on("error", reject);
        res.on("end", () =>
          resolve({
            status: res.statusCode,
            headers: res.headers,
            body: Buffer.concat(chunks).toString("utf8"),
          }),
        );
      },
    );
    req.setTimeout(60000, () =>
      req.destroy(new Error("S3 request timed out.")),
    );
    req.on("error", reject);
    req.on("close", () => stream?.destroy());
    if (stream) {
      stream.on("error", (error) => req.destroy(error));
      stream.on("data", (chunk) => onBytes?.(chunk.length));
      stream.pipe(req);
    } else req.end();
  });
}

function check(response, allowed = []) {
  if (
    (response.status >= 200 && response.status < 300) ||
    allowed.includes(response.status)
  )
    return response;
  // Do not include response bodies: providers may echo sensitive request values.
  const error = new Error(
    response.status === 412
      ? "The S3 object changed during upload. Refresh and try again."
      : `S3 request failed (HTTP ${response.status}). Check profile permissions, endpoint, and bucket.`,
  );
  error.status = response.status;
  throw error;
}
const xmlDecode = (value) =>
  value.replace(/&(#x[\da-f]+|#\d+|amp|lt|gt|quot|apos);/gi, (_, code) => {
    if (code.startsWith("#"))
      return String.fromCodePoint(
        code[1].toLowerCase() === "x"
          ? parseInt(code.slice(2), 16)
          : Number(code.slice(1)),
      );
    return { amp: "&", lt: "<", gt: ">", quot: '"', apos: "\x27" }[code];
  });
const tag = (xml, name) =>
  xmlDecode(
    xml.match(new RegExp(`<${name}>([\\s\\S]*?)</${name}>`))?.[1] || "",
  );
function parseList(xml) {
  const decodeKey = (value) =>
    tag(xml, "EncodingType") === "url"
      ? decodeURIComponent(value.replace(/\+/g, " "))
      : value;
  return {
    folders: [
      ...xml.matchAll(/<CommonPrefixes>([\s\S]*?)<\/CommonPrefixes>/g),
    ].map((m) => decodeKey(tag(m[1], "Prefix"))),
    files: [...xml.matchAll(/<Contents>([\s\S]*?)<\/Contents>/g)].map((m) => ({
      key: decodeKey(tag(m[1], "Key")),
      size: Number(tag(m[1], "Size")),
    })),
    next: tag(xml, "NextContinuationToken"),
  };
}
async function list(profile, prefix, continuation, signal, recursive = false) {
  const query = {
    "list-type": "2",
    ...(recursive ? {} : { delimiter: "/" }),
    prefix,
    "encoding-type": "url",
    "max-keys": "500",
  };
  if (continuation) query["continuation-token"] = continuation;
  return parseList(
    check(await request(profile, "GET", "", { query, signal })).body,
  );
}
async function stat(profile, key, signal) {
  const response = check(
    await request(profile, "HEAD", key, { signal }),
    [404],
  );
  return response.status === 404 ? null : {
    etag: response.headers.etag,
    size: Number(response.headers["content-length"] || 0),
    metadata: Object.fromEntries(Object.entries(response.headers).filter(([name]) =>
      name.startsWith("x-amz-meta-") || ["content-type", "content-encoding", "content-language", "content-disposition", "cache-control", "expires"].includes(name))),
  };
}
async function head(profile, key, signal) {
  return (await stat(profile, key, signal))?.etag || null;
}
async function download(profile, key, filename, { signal, etag, onBytes, versionId, expected } = {}) {
  signal?.throwIfAborted();
  const options = signedRequest(profile, "GET", key, versionId ? { versionId } : {}, etag ? { "if-match": etag } : {});
  const response = await new Promise((resolve, reject) => {
    const req = (options.protocol === "https:" ? https : http).request({ ...options, signal }, resolve);
    req.setTimeout(60000, () => req.destroy(new Error("S3 download timed out.")));
    req.on("error", reject);
    req.end();
  });
  let file;
  let complete = false;
  try {
    check({ status: response.statusCode });
    if (versionId && response.headers["x-amz-version-id"] !== versionId) throw new Error("S3 object version differs.");
    const digest = expected && crypto.createHash("sha256");
    file = await fs.promises.open(filename, "wx", 0o600);
    let bytes = 0;
    const limit = new Transform({ transform(chunk, encoding, callback) {
      bytes += chunk.length;
      digest?.update(chunk);
      if (bytes > 5 * 1024 ** 3) return callback(new Error("Files over 5 GiB are not supported."));
      onBytes?.(chunk.length);
      callback(null, chunk);
    } });
    // The explicit descriptor lets us remove only the file we created on failure.
    await pipeline(response, limit, file.createWriteStream(), { signal });
    if (expected && (bytes !== expected.size || digest.digest("hex") !== expected.sha256))
      throw new Error("Saved model checksum differs.");
    complete = true;
  } finally {
    response.destroy();
    if (file) {
      await file.close();
      if (!complete) await fs.promises.unlink(filename).catch(() => {});
    }
  }
}
async function hashFile(file, signal, onBytes) {
  const digest = crypto.createHash("sha256");
  let size = 0;
  for await (const chunk of fs.createReadStream(file, { signal })) {
    digest.update(chunk);
    size += chunk.length;
    onBytes?.(size);
  }
  return digest.digest("hex");
}
async function upload(profile, key, file, { signal, onBytes, etag, metadata = {}, versionReceipt = false, inventoryReceipt = false, overwrite = false } = {}) {
  signal?.throwIfAborted();
  const stat = await fs.promises.stat(file);
  if (stat.size > 5 * 1024 ** 3)
    throw new Error(
      "Files over 5 GiB require multipart upload, which is not supported yet.",
    );
  const sha256 = await hashFile(file, signal);
  signal?.throwIfAborted();
  const headers = {
    ...metadata,
    ...(versionReceipt ? {"x-amz-checksum-sha256": Buffer.from(sha256, "hex").toString("base64")} : {}),
    "content-length": String(stat.size),
    ...(etag ? { "if-match": etag } : overwrite ? {} : { "if-none-match": "*" }),
  };
  const response = check(
    await request(profile, "PUT", key, {
      headers,
      payloadHash: sha256,
      stream: fs.createReadStream(file, { signal }),
      signal,
      onBytes,
    }),
  );
  if (versionReceipt) {
    const version = response.headers["x-amz-version-id"];
    if (!version || version === "null") throw new Error("Select an S3 bucket with versioning enabled.");
    return { key, version_id: version, size: stat.size, sha256 };
  }
  if (inventoryReceipt) return { digest: "sha256:" + sha256, size: stat.size };
  return response.headers.etag;
}
async function remove(profile, key, signal, etag) {
  if (!key) throw new Error("Select an S3 object to delete.");
  check(await request(profile, "DELETE", key, { signal, headers: etag ? { "if-match": etag } : {} }));
}
function validateBucketName(name) {
  if (typeof name !== "string" || !/^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/.test(name) ||
      name.includes("..") || /^\d+\.\d+\.\d+\.\d+$/.test(name) ||
      /^(xn--|sthree-|amzn-s3-demo-)/.test(name) || /(-s3alias|--ol-s3|\.mrap|--x-s3|--table-s3)$/.test(name))
    return "Use a valid bucket name: 3–63 lowercase letters, numbers, dots or hyphens; start and end with a letter or number.";
}
async function requireVersioning(profile) {
  const result = check(await request(profile, "GET", "", { query: { versioning: "" } }));
  if (tag(result.body, "Status") !== "Enabled") throw new Error("Select an S3 bucket with versioning enabled.");
}
async function listBuckets(profile, signal) {
  const buckets = new Map(), seen = new Set();
  let next;
  do {
    const response = check(await request(profile, "GET", "", { service: true, signal,
      query: { "max-buckets": "1000", ...(next ? { "continuation-token": next } : {}) } }));
    if (!/<ListAllMyBucketsResult[\s>]/.test(response.body)) throw new Error("Invalid S3 bucket listing.");
    for (const match of response.body.matchAll(/<Bucket>([\s\S]*?)<\/Bucket>/g)) {
      const name = tag(match[1], "Name");
      if (validateBucketName(name)) throw new Error("S3 returned an unsupported bucket name.");
      buckets.set(name, { name, region: tag(match[1], "BucketRegion") });
      if (buckets.size > 10000) throw new Error("The endpoint has more than 10,000 buckets.");
    }
    next = tag(response.body, "ContinuationToken");
    if (next && seen.has(next)) throw new Error("Repeated S3 bucket listing page.");
    seen.add(next);
  } while (next);
  return [...buckets.values()].sort((a, b) => a.name.localeCompare(b.name));
}
async function bucketExists(profile, signal) {
  return check(await request(profile, "HEAD", "", { signal }), [404]).status !== 404;
}
async function createBucket(profile, bucket, signal) {
  const invalid = validateBucketName(bucket);
  if (invalid) throw new Error(invalid);
  // Avoid reissuing CreateBucket for an owned bucket (AWS us-east-1 can
  // otherwise reset that bucket's ACL instead of returning a conflict).
  if (await bucketExists({ ...profile, bucket }, signal)) throw new Error("This bucket already exists. Choose another name.");
  const region = profile.region || "us-east-1";
  const escape = (value) => value.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" })[c]);
  const body = region === "us-east-1" ? "" :
    `<CreateBucketConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><LocationConstraint>${escape(region)}</LocationConstraint></CreateBucketConfiguration>`;
  // The AWS global endpoint requires us-east-1 for the signature, even when
  // LocationConstraint selects another region. Redirects are never followed.
  const signingProfile = new URL(profile.endpoint).hostname === "s3.amazonaws.com" ? { ...profile, region: "us-east-1" } : profile;
  check(await request({ ...signingProfile, bucket }, "PUT", "", { signal,
    headers: { "content-length": String(Buffer.byteLength(body)), ...(body ? { "content-type": "application/xml" } : {}) },
    payloadHash: hash(body), stream: Readable.from([body]) }));
}
module.exports = { hashFile, requireVersioning, listBuckets, createBucket, bucketExists, validateBucketName, signedRequest, parseList, list, stat, head, download, upload, remove };
