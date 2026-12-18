import { Component, computed, inject, input } from "@angular/core";
import { DatePipe, DecimalPipe } from "@angular/common";
import { rxResource } from "@angular/core/rxjs-interop";
import { catchError, forkJoin, map, of } from "rxjs";
import { InstancesService } from "../../../api/generated";
import type { Instance, PerformancePoint } from "../instances.data";

type SeriesKey = "requests_per_second" | "p95_ms" | "error_percent";

function chart(
  points: PerformancePoint[],
  key: SeriesKey,
  label: string,
  unit: string,
  end: number,
) {
  const start = end - 3600;
  const valid = points.filter((p) => p.timestamp >= start && p.timestamp <= end);
  const max = Math.max(0, ...valid.map((p) => p[key] ?? 0)) || 1;
  const step = Math.pow(10, Math.floor(Math.log10(max)));
  const scale = Math.ceil(max / step) * step;
  const segments: { x: number; y: number }[][] = [];
  let previous = 0;
  for (const p of valid) {
    const value = p[key];
    if (value == null) {
      previous = 0;
      continue;
    }
    if (!previous || p.timestamp - previous > 120) segments.push([]);
    segments[segments.length - 1].push({
      x: (p.timestamp - start) / 12,
      y: 100 - (value / scale) * 98,
    });
    previous = p.timestamp;
  }
  const latest = valid.at(-1);
  return {
    label,
    unit,
    key,
    scale,
    value: latest && end - latest.timestamp <= 120 ? (latest[key] ?? null) : null,
    segments: segments.map((segment) => ({
      line: segment.map(({ x, y }) => x + "," + y).join(" "),
      first: segment[0].x,
      last: segment[segment.length - 1],
    })),
    ticks: [0, 1, 2, 3, 4].map((t) => (start + t * 900) * 1000),
  };
}

@Component({
  selector: "app-instance-overview",
  imports: [DatePipe, DecimalPipe],
  templateUrl: "./instance-overview.component.html",
  styleUrl: "./instance-overview.component.scss",
})
export class InstanceOverviewComponent {
  readonly instance = input.required<Instance>();
  readonly models = computed(() => this.instance().repositoryModels.slice(0, 8));
  private readonly api = inject(InstancesService);
  // Do not fetch configs again on each telemetry refresh.
  private readonly configKeys = computed(() =>
    JSON.stringify(
      this.models()
        .filter((m) => m.version && m.state.toUpperCase() === "READY")
        .map((m) => [this.instance().id, m.name, m.version]),
    ),
  );
  readonly backends = rxResource({
    params: () => this.configKeys(),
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
    const desired = usage?.desired_replicas;
    const ready =
      desired == null ? null : i.podStatuses.filter((p) => p.endsWith("(Ready)")).length;
    const bar = (label: string, value: string, current?: number | null, limit?: number | null) => ({
      label,
      value,
      percent: current == null || !limit ? null : Math.min(100, (100 * current) / limit),
    });
    return [
      bar(
        "Replicas",
        ready == null ? "Unavailable" : ready + " / " + desired + " ready",
        ready,
        desired,
      ),
      bar(
        "CPU",
        i.resourceMetrics?.find((r) => r.label === "CPU")?.value ?? "Unavailable",
        usage?.cpu_millicores,
        usage?.cpu_limit_millicores,
      ),
      bar(
        "Memory",
        i.resourceMetrics?.find((r) => r.label === "RAM")?.value ?? "Unavailable",
        usage?.memory_bytes,
        usage?.memory_limit_bytes,
      ),
    ];
  });
  readonly charts = computed(() => {
    const data = this.instance().performance ?? [];
    const end = Math.floor(Date.now() / 1000);
    return [
      chart(data, "requests_per_second", "Requests/sec", "", end),
      chart(data, "p95_ms", "P95 latency", " ms", end),
      chart(data, "error_percent", "Error rate", "%", end),
    ];
  });
}
