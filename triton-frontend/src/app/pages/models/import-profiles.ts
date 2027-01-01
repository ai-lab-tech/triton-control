export type Purpose = "metadata" | "storage" | "registry";
export type Provider = "git" | "s3" | "registry";
export interface Profile {
  name: string;
  target: string;
  provider: Provider;
  endpoint: string;
  bucket: string;
  storage_only: boolean;
  prefix: string | null;
  ca?: string;
  path_style: boolean;
  region: string;
  revision: number;
  users?: number[];
  share_target?: boolean;
  editable?: boolean;
  in_use?: boolean;
}
export interface Location {
  provider: Provider;
  endpoint: string;
  bucket: string;
  prefix: string;
}
export function normalizeLink(raw: string) {
  const link = raw.trim();
  if (!link.startsWith("https://")) return link;
  return link
    .replace(/(?:\?plain=1)?#L\d+(?:-L?\d+)?$|\?plain=1$/, "")
    .replace(/\/blob\/([a-f0-9]{40}|[a-f0-9]{64})\//i, (part) => part.toLowerCase());
}
export function gitReleaseLink(link: string) {
  const match =
    /^(https:\/\/[\w.:-]+\/[\w./-]+?)\/(?:-\/)?blob\/(?:[a-f0-9]{40}|[a-f0-9]{64})\/([\w./-]+\.json)$/.exec(
      normalizeLink(link),
    );
  return match ? { endpoint: match[1], path: match[2] } : undefined;
}
export function gitRepository(endpoint: string) {
  return endpoint.replace(/\/+$/, "").replace(/\.git$/, "");
}
export function releaseLocation(link: string): Location | undefined {
  link = link.trim();
  const git = gitReleaseLink(link);
  if (git) return { provider: "git", endpoint: git.endpoint, bucket: "", prefix: "" };
  const s3 = /^s3:\/\/([a-z0-9.-]+)\/([\w./-]+\.json)(?:\?versionId=[^\s&#]+)?$/.exec(link);
  if (!s3) return undefined;
  return {
    provider: "s3",
    bucket: s3[1],
    prefix: s3[2].split("/").slice(0, -1).join("/"),
    endpoint: "",
  };
}
export function modelLocation(uri: string): Location | undefined {
  const model = /^s3:\/\/([a-z0-9.-]+)\/([\w./-]*)$/.exec(uri);
  return model
    ? { provider: "s3", bucket: model[1], prefix: model[2].replace(/\/$/, ""), endpoint: "" }
    : undefined;
}
export function imageLocation(image: string): Location {
  const [host, ...path] = image.split("@")[0].split("/");
  return { provider: "registry", bucket: "", endpoint: "https://" + host, prefix: path.join("/") };
}
export function matchingMetadata(profiles: Profile[], location: Location) {
  return profiles
    .filter((p) => {
      if (p.storage_only || p.provider !== location.provider) return false;
      if (p.provider === "git") return gitRepository(p.endpoint) === location.endpoint;
      return (
        p.bucket === location.bucket &&
        (!p.prefix || p.prefix === location.prefix || location.prefix.startsWith(p.prefix + "/"))
      );
    })
    .sort((a, b) => (b.prefix?.length ?? 0) - (a.prefix?.length ?? 0));
}
export function newProfile(
  target: string,
  purpose: Purpose,
  location: Location,
  profiles: Profile[],
): Profile {
  const base =
    (location.bucket || location.endpoint.split("/").pop() || location.provider)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .slice(0, 45)
      .replace(/^-|-$/g, "") || location.provider;
  const stem =
    base + "-" + (purpose === "storage" ? "models" : purpose === "registry" ? "pull" : "releases");
  // Restricted profiles may already use the same name without appearing in this catalog.
  const name = stem + "-" + crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
  const sameBucket = profiles.find(
    (p) => p.target === target && p.provider === "s3" && p.bucket === location.bucket,
  );
  return {
    ...location,
    target,
    name,
    storage_only: purpose === "storage",
    prefix: location.prefix || null,
    endpoint: location.endpoint || sameBucket?.endpoint || "",
    region: sameBucket?.region || "us-east-1",
    ca: sameBucket?.ca ?? "",
    path_style: sameBucket?.path_style ?? true,
    revision: 0,
    users: [],
    share_target: true,
  };
}
