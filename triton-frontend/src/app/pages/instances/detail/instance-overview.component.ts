import { copyProgress } from "../../../shared/capacity";
import { NgTemplateOutlet } from "@angular/common";
import { Component, computed, inject, input, signal, TemplateRef } from "@angular/core";
import { rxResource } from "@angular/core/rxjs-interop";
import { catchError, forkJoin, map, of } from "rxjs";
import { InstancesService } from "../../../api/generated";
import type { Instance } from "../instances.data";

export interface OverviewData {
  configInstanceId?: string;
  repositoryModels: Instance["repositoryModels"];
  emptyMessage?: string;
  ready?: number;
  desired?: number;
  cpu?: string;
  memory?: string;
  usage?: Instance["usage"];
}

@Component({
  imports: [NgTemplateOutlet],
  selector: "app-instance-overview",
  templateUrl: "./instance-overview.component.html",
  styleUrl: "./instance-overview.component.scss",
})
export class InstanceOverviewComponent {
  readonly instance = input.required<OverviewData>();
  readonly actions = input<TemplateRef<{ $implicit: Instance["repositoryModels"][number] }> | null>(
    null,
  );
  readonly expanded = signal(false);
  readonly models = computed(() =>
    this.expanded()
      ? this.instance().repositoryModels
      : this.instance().repositoryModels.slice(0, 8),
  );
  private readonly api = inject(InstancesService);
  // Do not fetch configs again on each telemetry refresh.
  private readonly configKeys = computed(() =>
    JSON.stringify(
      this.models()
        .filter((m) => m.version && m.state.toUpperCase() === "READY")
        .map((m) => [this.instance().configInstanceId, m.name, m.version]),
    ),
  );
  readonly backends = rxResource({
    params: () => (this.instance().configInstanceId ? this.configKeys() : undefined),
    stream: ({ params }) => {
      const keys = JSON.parse(params) as string[][];
      if (!keys.length) return of<Record<string, string>>({});
      return forkJoin(
        keys.map(([id, name, version]) => {
          const config =
            this.api.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet(
              id,
              name,
              version,
            );
          return config.pipe(
            map((data) => {
              const value = data as { backend?: string; platform?: string } | null;
              return [name + "|" + version, value?.backend || value?.platform || ""];
            }),
            catchError(() => of([name + "|" + version, ""])),
          );
        }),
      ).pipe(map((entries) => Object.fromEntries(entries) as Record<string, string>));
    },
  });
  readonly resources = computed(() => {
    const i = this.instance(),
      usage = i.usage;
    const { desired, ready } = i;
    const bar = (label: string, value: string, current?: number | null, limit?: number | null) => ({
      label,
      value,
      percent: current == null || !limit ? null : Math.min(100, (100 * current) / limit),
    });
    return [
      bar(
        "Copies",
        ready == null || desired == null ? "Unavailable" : copyProgress(ready, desired),
        ready,
        desired,
      ),
      bar("CPU", i.cpu ?? "Unavailable", usage?.cpu_millicores, usage?.cpu_limit_millicores),
      bar("Memory", i.memory ?? "Unavailable", usage?.memory_bytes, usage?.memory_limit_bytes),
    ];
  });
}
