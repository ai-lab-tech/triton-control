import { inferenceReady, instanceReady } from "../instances/inference-readiness";
import type { Instance } from "../instances/instances.data";

function modelStatus(state: string, healthy: boolean, ready: boolean): string {
  if (!healthy) return "Instance not ready";
  if (ready) return "Ready";
  if (!state || state === "READY" || state === "ACTIVE") return "Unknown";
  return state[0] + state.slice(1).toLowerCase();
}

export function modelRows(instances: Instance[]) {
  return instances
    .flatMap((instance) => {
      const names = new Set(instance.repositoryModels.map((m) => m.name));
      const fallback = [...new Set(instance.modelNames)]
        .filter((n) => !names.has(n))
        .map((name) => ({ name, version: "", state: "", reason: "" }));
      return [...instance.repositoryModels, ...fallback].map((m) => {
        const state = m.state.trim().toUpperCase();
        const ready = inferenceReady(instance, state, m.version);
        const status = modelStatus(state, instanceReady(instance), ready);
        return { ...m, ready, status, instance: instance.name, id: instance.id };
      });
    })
    .sort(
      (a, b) =>
        a.name.localeCompare(b.name) ||
        b.version.localeCompare(a.version, undefined, { numeric: true }) ||
        a.instance.localeCompare(b.instance),
    );
}
