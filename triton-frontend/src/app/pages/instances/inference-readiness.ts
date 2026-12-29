import type { Instance } from "./instances.data";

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
