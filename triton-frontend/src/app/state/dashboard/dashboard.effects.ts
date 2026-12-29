import { InstallationService } from "../../shared/installation/installation.service";
import { ModelImportService, TargetStatus } from "../../api/generated";
import { Injectable, Injector, inject } from "@angular/core";
import { forkJoin, of } from "rxjs";
import { catchError, map, switchMap } from "rxjs/operators";
import { Actions, createEffect, ofType } from "@ngrx/effects";

import { DashboardService, InstancesService, TritonInstanceDTO } from "../../api/generated/index";
import { type AlertItem, type InstanceRow, type StatCard } from "./dashboard.reducer";
import {
  dashboardDataLoadFailed,
  dashboardDataLoaded,
  dashboardPageOpened,
  dashboardRefreshRequested,
} from "./dashboard.actions";

@Injectable()
export class DashboardEffects {
  private readonly installation = inject(InstallationService);
  private readonly injector = inject(Injector);
  private readonly actions$ = inject(Actions);
  private readonly instancesApi = inject(InstancesService);
  private readonly dashboardApi = inject(DashboardService);

  readonly loadData$ = createEffect(() =>
    this.actions$.pipe(
      ofType(dashboardPageOpened, dashboardRefreshRequested),
      switchMap(() =>
        forkJoin([
          this.instancesApi.listInstancesApiInstancesGet(),
          this.dashboardApi.listDashboardAlertsApiDashboardAlertsGet(),
          this.installation.snapshot()?.mode === "production" &&
          this.installation.allows("serving_read")
            ? this.injector.get(ModelImportService).listServingTargets()
            : of([]),
        ]).pipe(
          map(([rows, alertsRaw, serving]) => {
            const safeRows = (rows as TritonInstanceDTO[]) ?? [];
            const instances: InstanceRow[] = safeRows.map((row) => ({
              id: String(row.id ?? ""),
              name: row.name ?? "",
              url: row.url ?? "",
              models: (row.model_names ?? []).length,
              modelNames: row.model_names ?? [],
              phase:
                row.health_live === false
                  ? "Offline"
                  : row.health_ready === false
                    ? "Not ready"
                    : row.health_live && row.health_ready
                      ? "Ready"
                      : "Unknown",
              createdAt: row.created_at ? new Date(row.created_at).toLocaleString() : "",
            }));

            const targets: TargetStatus[] = serving ?? [];
            for (const t of targets) {
              instances.push({
                id: t.name,
                serving: true,
                name: t.name,
                url: t.endpoint || t.detail || t.namespace,
                models: t.models?.length ?? 0,
                modelNames: t.models ?? [],
                release: t.release_id,
                createdAt: t.created_at ? new Date(t.created_at).toLocaleString() : "Not deployed",
                phase: t.phase,
              });
            }
            const configuredCount = instances.length;
            const healthyCount =
              safeRows.filter((r) => !!r.health_live && !!r.health_ready).length +
              targets.filter((t) => t.phase === "Ready").length;
            const downCount =
              safeRows.filter((r) => r.health_live === false).length +
              targets.filter((t) => ["Failed", "Degraded"].includes(t.phase)).length;

            const stats: StatCard[] = [
              {
                icon: "dns",
                label: "Configured Instances",
                value: configuredCount,
                trend: "",
                tone: "teal",
              },
              {
                icon: "verified",
                label: "Healthy Instances",
                value: healthyCount,
                trend: "live and ready Tritons",
                tone: "sky",
              },
              {
                icon: "shield",
                label: "Offline or degraded",
                value: downCount,
                trend: "Instances and serving targets",
                tone: "rose",
              },
            ];

            const rotated = targets.filter((t) => t.rotations?.length).length;
            if (rotated)
              stats.push({
                icon: "key",
                label: "Access review",
                value: rotated,
                trend: "Endpoints with changed credentials",
                tone: "amber",
              });
            const alerts: AlertItem[] = Array.isArray(alertsRaw) ? alertsRaw : [];

            return dashboardDataLoaded({ instances, alerts, stats });
          }),
          catchError(() => of(dashboardDataLoadFailed())),
        ),
      ),
    ),
  );
}
