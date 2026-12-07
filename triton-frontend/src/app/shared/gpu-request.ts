export const GPU_REQUEST_HINT =
  "GPUs per pod. Use 0 for CPU only. The pod waits until one eligible node has enough GPUs.";

export function validGpuCount(count: number | null): boolean {
  return count === null || (Number.isSafeInteger(count) && count >= 0);
}
