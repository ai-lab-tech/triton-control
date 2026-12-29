import { Injectable, inject, signal } from "@angular/core";
import { CanActivateFn, Router } from "@angular/router";
import { AuthStore } from "../../shared/auth/auth.store";
import { InstallationService } from "../../shared/installation/installation.service";

export type Kind = "s3" | "git";
export function connectionLinks(policy: InstallationService, auth: InstanceType<typeof AuthStore>) {
  if (policy.snapshot()?.mode === "production") {
    if (!policy.allows("artifact_read") || !auth.canWriteInstances()) return [];
    return [
      { label: "S3 Profiles", icon: "storage", path: "/s3-profiles" },
      { label: "Git Profiles", icon: "source", path: "/git-profiles" },
      { label: "Container Registries", icon: "inventory_2", path: "/connections/registries" },
    ];
  }
  if (policy.snapshot()?.mode !== "development" || !auth.isAdmin()) return [];
  const items = [];
  if (policy.allows("credential_admin"))
    items.push({ label: "S3 Profiles", icon: "storage", path: "/s3-profiles" });
  if (policy.allows("development_jobs"))
    items.push({ label: "Git Profiles", icon: "source", path: "/git-profiles" });
  if (policy.allows("trust_admin"))
    items.push({
      label: "Container Registries",
      icon: "inventory_2",
      path: "/connections/registries",
    });
  if (policy.allows("credential_admin") && policy.allows("development_jobs"))
    items.push({
      label: "Publish Destinations",
      icon: "rocket_launch",
      path: "/connections/destinations",
    });
  return items;
}

// The parent guards load the session and installation policy before activation.
export const connectionGuard: CanActivateFn = (route) => {
  const policy = inject(InstallationService);
  const links = connectionLinks(policy, inject(AuthStore));
  const mode = policy.snapshot()?.mode;
  if (
    (route.data["developmentOnly"] && mode !== "development") ||
    (route.data["productionOnly"] && mode !== "production")
  )
    return inject(Router).createUrlTree(["/dashboard"]);
  const path = route.data["publishing"]
    ? "/connections/destinations"
    : "/" + route.routeConfig?.path;
  return links.some((link) => link.path === path) || inject(Router).createUrlTree(["/dashboard"]);
};

// Browser-session observations only. Never store credentials or infer access from a save.
@Injectable({ providedIn: "root" })
export class ConnectionChecks {
  private readonly results = signal(new Map<string, { ok: boolean; at: string }>());
  result(kind: Kind, id: string | number) {
    return this.results().get(kind + ":" + id);
  }
  record(kind: Kind, id: string | number, ok: boolean) {
    this.results.update((m) =>
      new Map(m).set(kind + ":" + id, { ok, at: new Date().toLocaleTimeString() }),
    );
  }
  clear(kind: Kind, id: string | number) {
    this.results.update((m) => {
      const next = new Map(m);
      next.delete(kind + ":" + id);
      return next;
    });
  }
}
