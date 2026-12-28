import { Injectable, computed, effect, inject, signal, untracked } from "@angular/core";
import { rxResource, takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { ActivatedRoute, Router } from "@angular/router";
import { interval, map } from "rxjs";
import {
  CatalogEntry,
  DeploymentAccessRequest,
  ModelImportService,
  TargetStatus,
} from "../../api/generated";
import { ServingTargets } from "./serving-targets";

@Injectable()
export class ServingDetail {
  private readonly api = inject(ModelImportService);
  readonly serving = inject(ServingTargets);
  private readonly router = inject(Router);
  readonly managing = signal("");
  managed(name: string, result: TargetStatus | null) {
    this.managing.set("");
    this.serving.items.update((items) =>
      result
        ? items.map((t) => (t.name === name ? result : t))
        : items.filter((t) => t.name !== name),
    );
    if (!result && this.params()?.get("name") === name) void this.router.navigate(["/instances"]);
  }
  private readonly params = toSignal(inject(ActivatedRoute).paramMap);
  readonly target = computed(() =>
    this.serving.items().find((t) => t.name === this.params()?.get("name")),
  );
  readonly access = rxResource({
    params: () => {
      const t = this.target();
      return t?.endpoint && !t.governed ? t.name : undefined;
    },
    stream: ({ params }) => this.api.getServingAccess(params),
  });
  readonly updateAccess = (body: DeploymentAccessRequest, name: string) =>
    this.api.updateServingAccess(body, name);

  private readonly selected = signal<{ name: string; revision: number } | null>(null);
  readonly revision = computed(() => {
    const t = this.target();
    const selected = this.selected();
    return t && selected && selected.name === t.name && selected.revision === t.applied
      ? t.applied
      : t?.revision;
  });
  select(revision: number) {
    this.selected.set({ name: this.target()?.name, revision });
  }
  readonly detail = computed(() => {
    const t = this.target();
    if (!t || this.revision() !== t.revision) return "";
    // The pod panel reports whether logs are still available after cleanup.
    return t.detail?.replace(
      / Check its startup logs\.$/,
      " No startup diagnostic was saved for this revision.",
    );
  });
  readonly monitor = computed(() => {
    const t = this.target();
    return (
      !!t &&
      (t.governed ||
        (!!t.revision && !["Stopped", "Stopping", "Externally managed"].includes(t.phase)))
    );
  });
  readonly isActive = computed(() => this.revision() === this.target()?.applied);
  // Match model versions to the selected revision, including a failed rollout.
  private readonly requested = computed(
    () => {
      const t = this.target();
      if (t?.shared) return undefined;
      const digest = this.isActive() ? t?.endpoint && t.active : t?.requested;
      return digest ? { catalog: t?.catalog, digest } : undefined;
    },
    { equal: (a, b) => a?.catalog === b?.catalog && a?.digest === b?.digest },
  );
  private readonly release = rxResource({
    params: this.requested,
    stream: ({ params }) =>
      this.api
        .catalogApiModelsGet()
        .pipe(
          map(
            (c) =>
              (c.entries as CatalogEntry[]).find(
                (e) => e.target === params.catalog && e.digest === params.digest,
              )?.release.spec ?? null,
          ),
        ),
  });
  readonly selectedModels = computed<{ name: string; versions: string[] }[]>(() => {
    const target = this.target();
    const pins = this.isActive() ? target?.active_models : target?.requested_models;
    if (pins?.length) return pins;
    return !this.release.error() ? (this.release.value()?.models ?? []) : [];
  });
  readonly inferenceModels = computed(() => (this.isActive() ? this.selectedModels() : []));
  readonly models = computed<string[]>(() => {
    if (this.target()?.shared)
      return this.selectedModels().map((m) => m.name + " v" + m.versions.join(", "));
    if (this.isActive()) return this.target()?.models ?? [];
    if (this.release.error()) return [];
    return (
      this.release
        .value()
        ?.models.map(
          (m: { name: string; versions: string[] }) => m.name + " v" + m.versions.join(", "),
        ) ?? []
    );
  });
  // The applied revision can still have no serving replicas. During an update,
  // the latest phase describes the candidate, not the previously applied revision.
  private readonly modelState = computed(() => {
    const target = this.target();
    if (!target || this.serving.error()) return "Unknown";
    const phase = target.phase;
    if (!this.isActive()) return phase || "Requested";
    const latest = target.revision === target.applied;
    if (
      latest &&
      ["Stopped", "Stopping", "Failed", "Unknown", "Externally managed"].includes(phase)
    )
      return phase;
    const { ready, replicas } = target;
    if (!Number.isInteger(ready) || !Number.isInteger(replicas) || ready < 0 || replicas < 1)
      return "Unknown";
    if (ready === 0) return "Not ready";
    if (ready < replicas) return "Degraded";
    return latest ? phase || "Unknown" : "Ready";
  });

  // TargetStatus groups versions as "name v1, 2". Keep each version in its own row.
  readonly modelRows = computed(() => {
    const structured = this.selectedModels();
    if (
      structured.length &&
      (this.target()?.shared || !this.isActive() || this.target()?.active_models?.length)
    ) {
      return structured.flatMap((m) =>
        m.versions.map((version) => ({
          name: m.name,
          version,
          state: this.modelState(),
          reason: "",
        })),
      );
    }
    return this.models().flatMap((label) => {
      const match = /^(.+) v([0-9]+(?:, *[0-9]+)*)$/.exec(label);
      const versions = match ? match[2].split(/, */) : [""];
      return versions.map((version) => ({
        name: match?.[1] ?? label,
        version,
        state: this.modelState(),
        reason: "",
      }));
    });
  });
  readonly limits = computed(() => {
    if (this.isActive()) return this.target()?.limits;
    const r = !this.release.error() && this.release.value()?.resourcesPerReplica;
    return r ? r.limits.cpu + " CPU · " + r.limits.memory + " RAM · " + r.gpuCount + " GPU" : null;
  });
  readonly message = computed(() =>
    this.release.isLoading()
      ? "Loading release…"
      : this.release.error()
        ? "Could not read release details."
        : "No model information available.",
  );
  refresh() {
    this.serving.refresh();
    this.release.reload();
    this.access.reload();
  }
  constructor() {
    effect(() => {
      if (this.serving.enabled()) untracked(() => this.serving.refresh());
    });
    interval(10000)
      .pipe(takeUntilDestroyed())
      .subscribe(() => this.serving.refresh());
  }
}
