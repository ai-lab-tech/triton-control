import { trainingMetricLabel } from "../../shared/training-metric";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { CopyValueComponent } from "../../shared/copy-value.component";
import { MatCardModule } from "@angular/material/card";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { HttpErrorResponse } from "@angular/common/http";
import { NgTemplateOutlet, DecimalPipe } from "@angular/common";
import {
  Component,
  inject,
  signal,
  OnInit,
  DestroyRef,
  NgZone,
  ViewChild,
  ElementRef,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ServingPanelComponent, accepts, actionFor, changeNotes } from "./serving-panel.component";
export type { CatalogEntry as Entry } from "../../api/generated";
import {
  ModelImportService,
  TargetStatus,
  CatalogEntry as Entry,
  ImportCheck as Check,
  RolloutResult as Review,
  ModelCatalog,
  DeploymentStatus,
} from "../../api/generated";

import { mapApiErrorMessage } from "../../shared/api-error-message";

import { ImportProfileEditorComponent } from "./import-profile-editor.component";
import {
  Profile,
  Purpose,
  imageLocation,
  matchingMetadata,
  modelLocation,
  newProfile,
  normalizeLink,
  releaseLocation,
} from "./import-profiles";

type Catalog = Omit<ModelCatalog, "namespace" | "targets" | "bindings" | "entries" | "live"> & {
  namespace?: string;
  targets?: TargetStatus[];
  bindings: Profile[];
  entries: Entry[];
  live: Record<string, DeploymentStatus>;
};

function values(entry: Entry) {
  const spec = entry.release.spec;
  const r = spec.resourcesPerReplica;
  return {
    Image: spec.image,
    Models: spec.models
      .map(
        (model: { name: string; versions: string[] }) =>
          model.name + " · " + model.versions.join(", "),
      )
      .join("; "),
    "CPU request / limit": r ? [r.requests.cpu, r.limits.cpu].join(" / ") : "—",
    "RAM request / limit": r ? [r.requests.memory, r.limits.memory].join(" / ") : "—",
    GPUs: r ? String(r.gpuCount) : "—",
    Validation:
      entry.validation === "not_tested"
        ? "Not tested"
        : entry.validation === "passed"
          ? "Passed"
          : entry.validation,
  };
}

import { SharedModelsComponent } from "./shared-models.component";

@Component({
  selector: "app-models",
  imports: [
    CopyValueComponent,
    MatCardModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
    RouterLink,
    ServingPanelComponent,
    SharedModelsComponent,
    NgTemplateOutlet,
    DecimalPipe,
    FormsModule,
    MatButtonModule,
    ImportProfileEditorComponent,
  ],
  templateUrl: "./models.component.html",
  styleUrl: "./models.component.scss",
})
export class ModelsComponent implements OnInit {
  readonly trainingMetricLabel = trainingMetricLabel;
  private api = inject(ModelImportService);
  catalog: Catalog = { role: "", bindings: [], entries: [], live: {} };
  busy = signal(false);
  error = "";
  notice = "";
  importing = false;
  @ViewChild("importHeading")
  set importHeading(heading: ElementRef<HTMLElement> | undefined) {
    if (!heading) return;
    heading.nativeElement.focus({ preventScroll: true });
    heading.nativeElement.scrollIntoView({ block: "start" });
  }
  target = "";
  metadata = "";
  link = "";
  links: string[] = [];
  check?: Check;
  editor?: Profile;
  purpose: Purpose = "metadata";
  serving?: Entry;
  readonly deployments = signal<TargetStatus[]>([]);
  private readonly destroy = inject(DestroyRef);
  private readonly zone = inject(NgZone);
  private polling = false;
  readonly refreshError = signal("");
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  selectedInstance = "";
  groupFilter = this.route.snapshot.queryParamMap.get("target") ?? "";
  query = "";
  filter = "all";
  clearFilters() {
    this.query = "";
    this.filter = "all";
    this.groupFilter = "";
    this.selectedInstance = "";
    this.serving = undefined;
    this.syncFilters();
  }

  private activeTargets(entry: Entry) {
    return this.deployments().filter(
      (target) =>
        target.catalog === entry.target &&
        (target.active === entry.digest ||
          target.active_models?.some((model: { digest: string }) => model.digest === entry.digest)),
    );
  }
  // A deployment can still own the release during a failed or pending rollout.
  deploymentStatus(e: Entry): string {
    if (this.refreshError()) return "unavailable";
    const current = this.catalog.live[e.target];
    const targets = this.activeTargets(e);
    if (targets.some((t) => t.phase === "Ready")) return "ready";
    if (targets.length) return targets.length === 1 ? targets[0].phase.toLowerCase() : "not ready";
    return current?.digest === e.digest ? current.status : "not ready";
  }
  isReady(e: Entry) {
    return this.deploymentStatus(e) === "ready";
  }
  isActive(e: Entry) {
    return this.catalog.live[e.target]?.digest === e.digest || this.activeTargets(e).length > 0;
  }
  get groupNames() {
    return [...new Set<string>(this.catalog.entries.map((e) => e.target))].sort();
  }
  instancesFor(entry: Entry) {
    return this.deployments().filter(
      (t) =>
        t.catalog === entry.target &&
        (t.active === entry.digest ||
          t.requested === entry.digest ||
          [...(t.active_models ?? []), ...(t.requested_models ?? [])].some(
            (m) => m.digest === entry.digest,
          )),
    );
  }
  get groups() {
    const term = this.query.trim().toLowerCase();
    return this.groupNames
      .filter((name) => !this.groupFilter || this.groupFilter === name)
      .map((name) => {
        const entries = this.catalog.entries.filter((e) => e.target === name);
        const governed = this.catalog.review_targets?.includes(name) || !!this.catalog.live[name];
        const active = entries.filter((e) => this.isActive(e));
        const firstLive = entries.findIndex((e) => this.isActive(e));
        const candidates = entries.slice(0, firstLive < 0 ? 1 : firstLive);
        const matchesGroup = this.groupName(name).toLowerCase().includes(term);
        const matches = (e: Entry) =>
          matchesGroup ||
          [
            e.release.metadata.name,
            e.release.metadata.release,
            e.digest,
            ...this.instancesFor(e).map((t) => t.name),
            ...e.release.spec.models.flatMap((m: { name: string; versions: string[] }) => [
              m.name,
              ...m.versions.map((v) => m.name + " v" + v),
              ...m.versions,
            ]),
          ]
            .join(" ")
            .toLowerCase()
            .includes(term);
        const pending = governed ? candidates : [];
        const primary = [...active, ...candidates].filter(
          (e) =>
            matches(e) &&
            (this.filter === "all" ||
              (this.filter === "live" ? this.isReady(e) : pending.includes(e))),
        );
        const history =
          this.filter === "all"
            ? entries.filter((e) => !active.includes(e) && !candidates.includes(e) && matches(e))
            : [];
        return {
          name,
          primary,
          history,
          governed,
          pending,
        };
      })
      .filter((g) => g.primary.length || g.history.length);
  }
  linkLabel(url: string) {
    return (url.split("?")[0].split("/").pop() || url)
      .replace(/^release-/, "")
      .replace(/\.json$/, "")
      .replace(/\.(r-?[^.]+)$/, " · $1");
  }
  requiresReview(entry: Entry) {
    return (
      !!this.catalog.live[entry.target] || !!this.catalog.review_targets?.includes(entry.target)
    );
  }
  reviewNotes(change: Review, entry: Entry) {
    const path: string[] = change.path ?? [];
    return changeNotes(
      this.catalog.entries,
      entry,
      change.action === "update" ? [...path].reverse() : path,
    );
  }
  previousVersion(entry: Entry) {
    const prior = entry.lineage?.replaces_release;
    if (!prior) return "";
    const versions = this.catalog.entries.filter(
      (item) =>
        item.target === entry.target &&
        item.lineage?.origin?.installation_id === prior.installation_id &&
        item.lineage?.origin?.record_id === prior.record_id,
    );
    return versions.length === 1 ? versions[0].release.metadata.name : "";
  }

  get hasGovernedTargets() {
    return !!this.catalog.review_targets?.length || Object.keys(this.catalog.live).length > 0;
  }

  get importParams() {
    const instance = this.editableInstances.find(
      (t) => t.writable && t.name === this.selectedInstance,
    );
    return {
      import: true,
      target: instance?.catalog || this.groupFilter || null,
      instance: instance?.name,
    };
  }
  get editableInstances() {
    return this.deployments().filter(
      (t) =>
        !this.catalog.review_targets?.includes(t.catalog) &&
        !this.catalog.live[t.catalog] &&
        (!this.groupFilter || this.groupFilter === t.catalog),
    );
  }
  hasSharedInstance(entry: Entry) {
    return this.editableInstances.some(
      (t) =>
        t.writable &&
        t.catalog === entry.target &&
        t.shared &&
        t.storage === entry.storage &&
        t.registry === entry.registry &&
        t.source === entry.metadata &&
        t.repository === entry.release.spec.image.split("@")[0],
    );
  }
  canServe(entry: Entry) {
    return (
      this.catalog.role === "admin" ||
      this.deployments().some((t) => t.writable && accepts(t, entry))
    );
  }
  get monitoringCatalogs() {
    return [...new Set(this.readOnlyInstances().map((t) => t.catalog))];
  }
  readOnlyInstances(catalog = this.groupFilter) {
    return this.deployments().filter(
      (t) => !t.writable && !t.can_view_releases && (!catalog || t.catalog === catalog),
    );
  }
  servingLabel(entry: Entry) {
    const options = this.deployments().filter((t) => t.writable && accepts(t, entry));
    const selected = options.find((t) => t.name === this.selectedInstance);
    if (selected) return actionFor(selected, entry.digest);
    return options.length === 1 ? actionFor(options[0], entry.digest) : "Start serving";
  }
  updateTarget(target: TargetStatus) {
    this.notice =
      (target.phase === "Idle" ? "Instance created · " : "Deployment requested for ") + target.name;
    this.deployments.update((items) =>
      items.some((t) => t.name === target.name)
        ? items.map((t) => (t.name === target.name ? target : t))
        : [...items, target].sort((a, b) => a.name.localeCompare(b.name)),
    );
  }
  async reloadCatalog() {
    await this.run(async () => {
      await this.load();
      this.refreshError.set("");
      this.notice = "Catalog refreshed.";
    });
  }
  async refreshServing() {
    if (this.polling || this.importing || !this.deployments().length) return;
    this.polling = true;
    const before = this.deployments();
    try {
      const next = await firstValueFrom(this.api.listServingTargets());
      if (!this.importing && before === this.deployments()) {
        this.deployments.set(next);
        for (const t of next as TargetStatus[]) {
          if (t.shared && this.notice === "Deployment requested for " + t.name) {
            if (t.phase === "Ready") this.notice = t.name + " is serving the updated models.";
            if (t.phase === "Failed")
              this.notice = "The update failed. Check the models on " + t.name + ".";
          }
        }
        for (const t of next as TargetStatus[])
          if (t.governed && t.active)
            this.catalog.live[t.catalog] = { digest: t.active, status: t.phase.toLowerCase() };
        this.refreshError.set("");
      }
    } catch {
      this.refreshError.set("Serving status could not be refreshed. Check your access.");
    } finally {
      this.polling = false;
    }
  }
  review?: Review;
  acknowledge = false;
  currentRelease(change: Review) {
    return this.catalog.entries.find(
      (e) => e.target === change.target && e.digest === change.current,
    );
  }
  differences(current: Entry, entry: Entry) {
    const before = values(current);
    const after = values(entry);
    return (Object.keys(before) as (keyof typeof before)[]).map((field) => ({
      field,
      before: before[field],
      after: after[field],
      changed: before[field] !== after[field],
    }));
  }
  reviewRelease(entry: Entry) {
    return this.run(async () => {
      this.review = undefined;
      this.acknowledge = false;
      const result = await firstValueFrom(
        this.api.reviewRollout({ target: entry.target, digest: entry.digest }),
      );
      if (result.action === "current") {
        this.catalog.live[entry.target] = { digest: result.current, status: result.status };
        this.notice = "Current deployment · " + result.status;
      } else {
        if (!this.currentRelease(result)) {
          await this.load();
          this.notice = "The running release changed. Review the updated releases.";
          return;
        }
        this.review = result;
      }
    });
  }
  approve(change: Review) {
    if (change !== this.review || (change.breaking && !this.acknowledge)) return;
    return this.run(async () => {
      this.review = undefined;
      const result = await firstValueFrom(
        this.api.approveRollout({
          target: change.target,
          digest: change.next,
          review: change.review,
          approve: true,
          accept_breaking_change: this.acknowledge,
        }),
      );
      this.catalog.live[change.target] = { digest: change.next, status: result.status };
      this.notice = "Deployment " + result.status + ". Check the status on this release.";
    });
  }
  ngOnInit() {
    const timer = this.zone.runOutsideAngular(() =>
      setInterval(() => void this.refreshServing(), 5000),
    );
    this.destroy.onDestroy(() => clearInterval(timer));
    void this.run(async () => {
      await this.load();
      this.route.queryParamMap.pipe(takeUntilDestroyed(this.destroy)).subscribe((params) => {
        this.query = params.get("q") ?? "";
        const status = params.get("status");
        this.filter =
          status === "live" || (status === "approval" && this.hasGovernedTargets) ? status : "all";
        const requested = params.get("target") ?? "";
        this.groupFilter = this.groupNames.includes(requested) ? requested : "";
        this.selectedInstance = params.get("instance") ?? "";
        this.serving = undefined;
        if (params.get("import") === "true" && ["admin", "member"].includes(this.catalog.role)) {
          this.notice = "";
          this.imageDraft = undefined;
          if (requested && this.targets.includes(requested)) {
            this.target = requested;
            this.switchTarget();
            this.metadata =
              this.deployments().find(
                (t) => t.name === this.selectedInstance && t.catalog === this.target,
              )?.source ?? "";
          }
          this.importing = true;
        } else if (this.importing) {
          this.resetImport();
        }
      });
    });
  }
  private async load() {
    const catalog = await firstValueFrom(this.api.catalogApiModelsGet());
    this.catalog = { ...catalog, live: catalog.live ?? {} };
    this.deployments.set(this.catalog.targets ?? []);
    if (!this.target) this.target = this.targets.length === 1 ? this.targets[0] : "";
  }
  groupName(key: string): string {
    return this.catalog.group_names?.[key] ?? key;
  }
  get targets() {
    const existing = [
      ...this.catalog.bindings.map((b) => b.target),
      ...(this.catalog.use_cases ?? []),
    ];
    return [
      ...new Set<string>(
        this.catalog.role === "admin"
          ? [...existing, ...(this.catalog.review_targets ?? []), ...this.groupNames]
          : existing,
      ),
    ].sort();
  }
  imageDraft?: Profile;
  get imageCredentials() {
    return this.catalog.bindings.filter((p) => p.provider === "registry" && p.editable);
  }
  editImageAccess(profile: Profile) {
    this.imageDraft = { ...profile };
  }
  imageAccessSaved() {
    this.imageDraft = undefined;
    return this.run(() => this.load());
  }
  get sources() {
    return this.catalog.bindings.filter(
      (p) => p.target === this.target && !p.storage_only && p.provider !== "registry",
    );
  }
  switchTarget() {
    this.metadata = "";
    this.links = [];
    this.changeLink(this.link);
  }
  changeLink(value: string) {
    this.link = normalizeLink(value);
    this.editor = undefined;
    this.check = undefined;
    this.error = this.notice = "";
  }
  syncFilters() {
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: {
        q: this.query || null,
        target: this.groupFilter || null,
        status: this.filter === "all" ? null : this.filter,
        instance: this.selectedInstance || null,
      },
      queryParamsHandling: "merge",
      replaceUrl: true,
    });
  }
  cancelImport() {
    this.resetImport();
    if (this.route.snapshot.queryParamMap.has("import")) {
      void this.router.navigate([], {
        relativeTo: this.route,
        queryParams: { import: null },
        queryParamsHandling: "merge",
        replaceUrl: true,
      });
    }
  }
  private resetImport() {
    this.importing = false;
    this.links = [];
    this.changeLink("");
  }
  async run(action: () => Promise<void>) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error = this.notice = "";
    try {
      await action();
    } catch (error) {
      this.error = mapApiErrorMessage(error, "Could not complete the request.");
    } finally {
      this.busy.set(false);
    }
  }
  readonly browsing = signal("");
  browse(name: string) {
    if (this.busy()) return;
    this.browsing.set(name);
    this.metadata = name;
    this.links = [];
    this.changeLink("");
    return this.run(async () => {
      this.links = await firstValueFrom(
        this.api.browseApiModelsBrowsePost({ metadata: name, target: this.target }),
      );
      if (!this.links.length) this.notice = "No published versions found.";
    }).finally(() => this.browsing.set(""));
  }
  addProfile(purpose: Purpose) {
    const spec = this.check?.entry.release.spec;
    const location =
      purpose === "metadata"
        ? releaseLocation(this.link.trim())
        : spec &&
          (purpose === "storage" ? modelLocation(spec.repository.uri) : imageLocation(spec.image));
    if (!location || !this.target) return;
    this.purpose = purpose;
    this.editor = newProfile(this.target, purpose, location, this.catalog.bindings);
  }
  async profileSaved(profile: Profile) {
    this.editor = undefined;
    await this.run(async () => {
      await this.load();
      if (this.purpose === "metadata") this.metadata = profile.name;
      await this.preview(profile);
    });
  }
  test() {
    return this.run(() => this.preview());
  }
  private async preview(saved?: Profile) {
    this.check = undefined;
    this.editor = undefined;
    const link = normalizeLink(this.link);
    this.target = this.target.trim();
    const location = releaseLocation(link);
    if (!location) {
      this.error =
        "Paste an S3 release link or a GitHub or GitLab release file link pinned to a commit.";
      return;
    }
    const matches = matchingMetadata(this.catalog.bindings, location);
    if (!this.target) {
      const targets = [...new Set(matches.map((p) => p.target))];
      if (targets.length === 1) this.target = targets[0];
      else {
        this.error = this.targets.length
          ? "Choose a use case group."
          : "No use case group is available for import.";
        return;
      }
    }
    const sources = matches.filter((p) => p.target === this.target);
    const preferred = sources.find((p) => p.name === this.metadata);
    if (preferred) sources.unshift(...sources.splice(sources.indexOf(preferred), 1));
    for (const source of sources) {
      try {
        const result: Check = await firstValueFrom(
          this.api.testImportApiModelsTestPost(
            {
              target: this.target,
              metadata: source.name,
              link,
              storage: saved && this.purpose === "storage" ? saved.name : null,
              registry: saved && this.purpose === "registry" ? saved.name : null,
            },
            true,
          ),
        );
        this.metadata = source.name;
        this.link = result.entry.link;
        this.check = result;
        if (result.needs?.length) this.addProfile(result.needs[0]);
        return;
      } catch (error) {
        if (!(error instanceof HttpErrorResponse) || ![403, 502].includes(error.status))
          throw error;
      }
    }
    this.notice = sources.length
      ? "The saved profiles could not read this release. Check the endpoint and credentials."
      : "Add a profile to read this release.";
    this.addProfile("metadata");
  }
  submit() {
    const preview = this.check;
    if (!preview || preview.errors.storage || preview.errors.registry || this.editor) return;
    const { target, metadata, storage, registry, link, object } = preview.entry;
    return this.run(async () => {
      const result = await firstValueFrom(
        this.api.importReleaseApiModelsImportPost({
          target,
          metadata,
          storage,
          registry,
          link,
          expected_hash: object.content_hash,
        }),
      );
      await this.load();
      this.cancelImport();
      this.notice = result.reused
        ? "This release has already been imported."
        : "Release imported. Running workloads are unchanged.";
    });
  }
}
