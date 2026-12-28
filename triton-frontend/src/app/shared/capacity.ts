export const DEVELOPMENT_MAX_COPIES = 100;
export const COMMUNITY_MAX_COPIES = 32;

export function validCopies(count: number, max: number): boolean {
  return Number.isInteger(count) && count >= 1 && count <= max;
}

export const cpuPattern = /^(?=.*[1-9])(?:\d+(?:\.\d{1,3})?|\.\d{1,3}|\d+m)$/;

export function copyProgress(
  ready: number | null | undefined,
  desired: number,
  label = "ready",
): string {
  if (ready != null && ready > desired) {
    return `${ready} ready · Target ${desired} ${desired === 1 ? "copy" : "copies"}`;
  }
  return `${ready ?? "—"} / ${desired} ${label}`;
}
