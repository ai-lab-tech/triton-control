import { HttpErrorResponse } from "@angular/common/http";
import { NgTemplateOutlet } from "@angular/common";
import { Component, inject, signal, OnInit, DestroyRef, NgZone } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ServingPanelComponent, accepts, actionFor } from "./serving-panel.component";
import { ModelImportService, TargetStatus } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

import { ImportProfileEditorComponent } from "./import-profile-editor.component";
import {
  Profile,
  Purpose,
  imageLocation,
  matchingMetadata,
  modelLocation,
  newProfile,
  releaseLocation,
} from "./import-profiles";

export interface Entry {
  target: string;
  link: string;
  digest: string;
  metadata: string;
  storage: string | null;
  registry: string | null;
  validation: string;
  commit: string | null;
  object: { content_hash: string; version_id: string | null };
  storage_endpoint: string | null;
  release: {
    metadata: { name: string; release: string };
    spec: {
      image: string;
      repository: { uri: string };
      models: { name: string; versions: string[] }[];
      resourcesPerReplica: {
        requests: { cpu: string; memory: string };
        limits: { cpu: string; memory: string };
        gpuCount: number;
      } | null;
      repositoryAccess?: string;
    };
  };
}
interface Catalog {
  role: string;
  bindings: Profile[];
  entries: Entry[];
  namespace?: string;
  targets?: TargetStatus[];
}
interface Check {
  entry: Entry;
  needs?: Purpose[];
  errors: { storage?: string; registry?: string };
}

@Component({
  selector: "app-models",
  imports: [
    ServingPanelComponent,
    NgTemplateOutlet,
    FormsModule,
    MatButtonModule,
    ImportProfileEditorComponent,
  ],
  templateUrl: "./models.component.html",
  styleUrl: "./models.component.scss",
})
export class ModelsComponent implements OnInit {
  private api = inject(ModelImportService);
  catalog: Catalog = { role: "", bindings: [], entries: [] };
  busy = signal(false);
  error = "";
  notice = "";
  importing = false;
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
  servingLabel(entry: Entry) {
    const options = this.deployments().filter((t) => t.writable && accepts(t, entry));
    return options.length === 1 ? actionFor(options[0], entry.digest) : "Start serving";
  }
  updateTarget(target: TargetStatus) {
    this.deployments.update((items) => [target, ...items.filter((t) => t.name !== target.name)]);
  }
  async refreshServing() {
    if (this.polling || !this.deployments().length) return;
    this.polling = true;
    const before = this.deployments();
    try {
      const next = await firstValueFrom(this.api.listServingTargets());
      if (before === this.deployments()) this.deployments.set(next);
    } catch {
      this.error = "Serving status could not be refreshed. Check your access.";
    } finally {
      this.polling = false;
    }
  }
  servingEntry(target: TargetStatus) {
    return this.catalog.entries.find(
      (e) => e.target === target.catalog && e.digest === target.active,
    );
  }
  activeModel(target: TargetStatus) {
    const entry = this.servingEntry(target);
    return (
      entry?.release.spec.models.map((m) => m.name + " v" + m.versions.join(", ")).join(", ") ||
      target.active
    );
  }
  ngOnInit() {
    const timer = this.zone.runOutsideAngular(() =>
      setInterval(() => void this.refreshServing(), 5000),
    );
    this.destroy.onDestroy(() => clearInterval(timer));
    void this.run(() => this.load());
  }
  private async load() {
    this.catalog = await firstValueFrom(this.api.catalogApiModelsGet());
    this.deployments.set(this.catalog.targets ?? []);
    if (!this.target)
      this.target =
        this.targets.length === 1
          ? this.targets[0]
          : this.targets.length === 0 && this.catalog.role === "admin"
            ? "production"
            : "";
  }
  get targets() {
    return [...new Set(this.catalog.bindings.map((b) => b.target))];
  }
  registryDraft?: Profile;
  get editableRegistries() {
    return this.catalog.bindings.filter((p) => p.provider === "registry" && p.editable);
  }
  editRegistry(profile: Profile) {
    this.registryDraft = { ...profile };
  }
  registrySaved() {
    this.registryDraft = undefined;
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
    this.link = value;
    this.editor = undefined;
    this.check = undefined;
    this.error = this.notice = "";
  }
  paste(event: ClipboardEvent) {
    const link = event.clipboardData?.getData("text/plain").trim();
    if (!link || !releaseLocation(link)) return;
    event.preventDefault();
    this.changeLink(link);
    void this.test();
  }
  cancelImport() {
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
  browse(name: string) {
    this.metadata = name;
    this.links = [];
    this.changeLink("");
    return this.run(async () => {
      this.links = await firstValueFrom(
        this.api.browseApiModelsBrowsePost({ metadata: name, target: this.target }),
      );
      if (!this.links.length) this.notice = "No published versions found.";
    });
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
    const link = this.link.trim();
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
          ? "Choose where to import this release."
          : "Ask an administrator for access to a production target.";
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
        ? "Already in the catalog."
        : "Imported into the catalog. Running workloads are unchanged.";
    });
  }
}
