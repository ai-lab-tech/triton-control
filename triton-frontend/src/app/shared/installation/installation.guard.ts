import { inject } from "@angular/core";
import { CanActivateChildFn, Router } from "@angular/router";
import { InstallationService } from "./installation.service";

export const installationGuard: CanActivateChildFn = async (route) => {
  const installation = inject(InstallationService);
  const router = inject(Router);
  if (route.routeConfig?.path === "installation-restricted") return true;
  const loaded = await installation.load();
  const required = route.data["capability"] as string | undefined;
  const mode = installation.snapshot()?.mode;
  const restricted = (reason: string) =>
    router.createUrlTree(["/installation-restricted"], { queryParams: { reason } });
  if (!loaded || !mode) return restricted("policy-unavailable");
  if (route.data["productionOnly"] && mode !== "production") return restricted("production-only");
  if (!required || installation.allows(required)) return true;
  if (mode === "production") return restricted("production-policy");
  return restricted(required === "development_jobs" ? "development-jobs" : "development-access");
};
