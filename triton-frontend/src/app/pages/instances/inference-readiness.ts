import type { Instance, InstanceRepositoryModel } from "./instances.data";

export function instanceReady(
  instance: Pick<Instance, "healthLive" | "healthReady"> | null | undefined,
) {
  return !!(instance?.healthLive && instance.healthReady);
}

export function versionReady(state: string, version: string) {
  return !!version?.trim() && ["READY", "ACTIVE"].includes(state?.trim().toUpperCase());
}

export function inferenceReady(
  instance: Instance | null | undefined,
  state: string,
  version: string,
) {
  return instanceReady(instance) && versionReady(state, version);
}

export function inferenceIssue(
  instance: Instance,
  model: InstanceRepositoryModel | undefined,
): string {
  if (!instanceReady(instance)) return "Instance not ready. Check health in Metrics.";
  if (!model) return "This version is missing from the instance’s model list.";
  return versionReady(model.state, model.version) ? "" : "This model version is not ready.";
}
