import {
  Component,
  Input,
  computed,
  effect,
  untracked,
  inject,
  input,
  output,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { RouterLink } from "@angular/router";
import { firstValueFrom } from "rxjs";
import {
  CatalogEntry,
  ModelChange,
  ModelImportService,
  ModelPin,
  ModelPreview,
  RevisionModels,
  TargetStatus,
} from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Component({
  selector: "app-shared-models",
  imports: [FormsModule, MatButtonModule, RouterLink],
  templateUrl: "./shared-models.component.html",
  styleUrl: "./shared-models.component.scss",
})
export class SharedModelsComponent {
  readonly enabledCatalogs = input<string[]>();
  readonly targets = input.required<TargetStatus[]>();
  readonly entries = input.required<CatalogEntry[]>();
  readonly instanceChange = output<string>();
  readonly changed = output<TargetStatus>();
  readonly refresh = output<void>();
  private readonly api = inject(ModelImportService);
  readonly options = computed(() =>
    this.targets().filter((t) => t.writable && !t.governed && t.phase !== "Externally managed"),
  );
  readonly instance = signal("");
  @Input() set selectedInstance(name: string) {
    this.select(name);
  }
  readonly target = computed(
    () =>
      this.options().find((t) => t.name === this.instance()) ??
      (this.options().length === 1 && !this.instance() ? this.options()[0] : undefined),
  );
  readonly active = computed<ModelPin[]>(() => this.target()?.active_models ?? []);
  private lastInstance?: string;
  constructor() {
    effect(() => {
      const current = this.target();
      untracked(() => {
        if (this.lastInstance !== current?.name) {
          this.lastInstance = current?.name;
          this.reset();
        } else if (this.pause && (current?.replicas !== 1 || !current.applied)) {
          this.pause = false;
          this.edit();
        }
      });
    });
  }
  readonly groups = computed(() => {
    const groups = new Map<string, ModelPin[]>();
    for (const model of this.active()) {
      const group = groups.get(model.digest) ?? [];
      group.push(model);
      groups.set(model.digest, group);
    }
    return [...groups.values()];
  });
  readonly history = computed<RevisionModels[]>(() => this.target()?.retained ?? []);
  readonly candidates = computed(() => {
    const t = this.target();
    return this.entries().filter(
      (e) =>
        t &&
        e.target === t.catalog &&
        e.storage === t.storage &&
        e.release.spec.repositoryAccess === "direct-s3" &&
        e.metadata === t.source &&
        e.registry === t.registry &&
        e.release.spec.image.split("@")[0] === t.repository &&
        !e.release.spec.security &&
        e.validation === "passed" &&
        this.groups().every((group) => {
          const covered = group.filter((a) =>
            e.release.spec.models.some((m: ModelPin) => a.name === m.name),
          );
          return !covered.length || covered.length === group.length;
        }) &&
        !e.release.spec.models.every((m: ModelPin) =>
          this.active().some((a) => a.name === m.name && a.digest === e.digest),
        ),
    );
  });
  readonly additions = computed(() =>
    this.candidates().filter((e) =>
      e.release.spec.models.some((m: ModelPin) => !this.active().some((a) => a.name === m.name)),
    ),
  );
  coversActive(entry: CatalogEntry) {
    return this.active().every((a) =>
      entry.release.spec.models.some((m: ModelPin) => m.name === a.name),
    );
  }
  readonly addHint = computed(() => {
    const target = this.target();
    if (!target) return "";
    const entries = this.entries().filter((e) => e.target === target.catalog);
    const untested = entries.filter((e) => e.validation !== "passed");
    if (this.additions().some((e) => this.coversActive(e))) return "";
    const required = this.active().filter((m) => untested.some((e) => e.digest === m.digest));
    if (required.length)
      return (
        "Validate and republish " +
        required.map((m) => m.name).join(", ") +
        " in Development before adding another model."
      );
    if (this.additions().length) return "";
    if (untested.length && untested.length === entries.length) {
      return "No models in this catalog have passed validation. Test each model in Development as part of one release, then import the link here.";
    }
    const names = new Set(this.active().map((m) => m.name));
    if (
      names.size &&
      entries.length &&
      entries.every((e) => e.release.spec.models.every((m: ModelPin) => names.has(m.name)))
    ) {
      return "Import a model with a different name. Another version of the same model is an update.";
    }
    if (entries.length)
      return "No other model matches this instance. Use a tested release with the same storage, source and Triton image.";
    return "Publish a tested model in Development, then import its release link here.";
  });
  readonly busy = signal(false);
  readonly error = signal("");
  readonly review = signal<ModelPreview | null>(null);
  readonly request = signal<ModelChange | null>(null);
  readonly stale = computed(
    () =>
      !!this.request() &&
      (this.request()?.revision !== this.target()?.revision ||
        this.request()?.name !== this.target()?.name),
  );
  choices: Record<string, string> = Object.create(null);
  added: string[] = [];
  removals: string[] = [];
  restore?: number;
  pause = false;
  removeConfirmed = false;
  interruptConfirmed = false;
  breakingConfirmed = false;
  versions(m: ModelPin) {
    return m.versions.map((v: string) => "v" + v).join(", ");
  }
  label(models: ModelPin[]) {
    return models.map((m) => m.name + " " + this.versions(m)).join(" · ");
  }
  updates(m: ModelPin) {
    return this.candidates().filter(
      (e) =>
        e.release.spec.models.some((n: ModelPin) => n.name === m.name) &&
        e.digest !== m.digest &&
        !this.additions().includes(e),
    );
  }
  previouslyServed(digest: string) {
    return this.history().some((r) => r.models.some((m: ModelPin) => m.digest === digest));
  }
  select(name: string) {
    this.instance.set(name);
    this.reset();
  }
  reset() {
    this.choices = Object.create(null);
    this.added = [];
    this.removals = [];
    this.restore = undefined;
    this.pause = false;
    this.edit();
  }
  edit() {
    this.error.set("");
    this.review.set(null);
    this.request.set(null);
    this.removeConfirmed = this.interruptConfirmed = this.breakingConfirmed = false;
  }
  toggle(name: string) {
    this.removals = this.removals.includes(name)
      ? this.removals.filter((n) => n !== name)
      : [...this.removals, name];
    delete this.choices[name];
  }
  toggleGroup(group: ModelPin[]) {
    for (const model of group) this.toggle(model.name);
  }
  add(select: HTMLSelectElement) {
    if (select.value) this.added = [...this.added, select.value];
    select.value = "";
  }
  undoAdd(key: string) {
    this.added = this.added.filter((value) => value !== key);
    if (!this.added.length && this.removals.length === this.active().length) this.removals = [];
    if (!this.pending) this.pause = false;
  }
  get releases() {
    return [...new Set([...Object.values(this.choices).filter(Boolean), ...this.added])];
  }
  get pending() {
    return this.restore !== undefined || this.releases.length > 0 || this.removals.length > 0;
  }
  get restoreRemovals() {
    const revision = this.history().find((r) => r.revision === this.restore);
    return revision
      ? this.active().filter((m) => !revision.models.some((n: ModelPin) => n.name === m.name))
      : [];
  }
  get allowed() {
    return (
      !this.stale() &&
      !!this.review() &&
      (!this.removals.length || this.removeConfirmed) &&
      (!this.pause || this.interruptConfirmed) &&
      (!this.review()?.breaking || this.breakingConfirmed)
    );
  }
  async preview() {
    const t = this.target();
    if (!t || this.busy() || !this.pending) return;
    this.edit();
    const request: ModelChange = {
      name: t.name,
      revision: t.revision,
      releases: this.releases,
      remove: [...this.removals],
      restore: this.restore,
      strategy: this.pause && t.replicas === 1 && t.applied ? "pause" : "keep",
    };
    this.request.set(request);
    this.busy.set(true);
    try {
      const result = await firstValueFrom(this.api.previewTargetModels(request));
      if (this.request() === request) this.review.set(result);
    } catch (error) {
      if (this.request() !== request) return;
      this.error.set(
        mapApiErrorMessage(
          error,
          "Could not check these models. Refresh the instance and try again.",
        ),
      );
      this.refresh.emit();
    } finally {
      this.busy.set(false);
    }
  }
  async apply() {
    const preview = this.review(),
      change = this.request();
    if (!preview || !change || this.busy() || !this.allowed) return;
    this.busy.set(true);
    try {
      const result = await firstValueFrom(
        this.api.applyTargetModels({
          change,
          token: preview.token,
          confirm_removal: this.removeConfirmed,
          accept_interruption: this.interruptConfirmed,
          accept_breaking_change: this.breakingConfirmed,
        }),
      );
      this.reset();
      this.changed.emit(result);
    } catch (error) {
      this.reset();
      this.error.set(mapApiErrorMessage(error, "Refresh and review the models again."));
      this.refresh.emit();
    } finally {
      this.busy.set(false);
    }
  }
}
