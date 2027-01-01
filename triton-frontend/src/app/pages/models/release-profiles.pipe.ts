import { Pipe, PipeTransform } from "@angular/core";
import type { Profile } from "./import-profiles";

@Pipe({ name: "releaseProfiles" })
export class ReleaseProfilesPipe implements PipeTransform {
  transform(bindings: Profile[], target: string): Profile[] {
    if (!target) return [];
    return bindings.filter(
      (p) => p.target === target && !p.storage_only && p.provider !== "registry",
    );
  }
}
