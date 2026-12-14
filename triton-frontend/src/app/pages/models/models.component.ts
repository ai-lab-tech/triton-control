import { NgTemplateOutlet } from "@angular/common";
import { Component, inject, signal, OnInit } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

type Purpose = "metadata" | "storage" | "registry";
type Provider = "git" | "s3" | "registry";
interface Connection {
  name: string;
  target: string;
  provider: Provider;
  endpoint: string;
  bucket: string;
  storage_only: boolean;
  prefix: string | null;
  ca: string;
  path_style: boolean;
  region: string;
  revision: number;
  users: number[];
}
interface Entry {
  target: string;
  link: string;
  digest: string;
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
  bindings: Connection[];
  entries: Entry[];
}
interface Check {
  entry: Entry;
  errors: { storage?: string; registry?: string };
}

@Component({
  selector: "app-models",
  imports: [NgTemplateOutlet, FormsModule, MatButtonModule],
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
  storage = "";
  registry = "";
  link = "";
  links: string[] = [];
  check?: Check;
  editor?: Connection;
  purpose: Purpose = "metadata";
  users = "";
  username = "";
  password = "";
  ngOnInit() {
    void this.run(() => this.load());
  }
  private async load() {
    this.catalog = await firstValueFrom(this.api.catalogApiModelsGet());
    if (!this.target && this.catalog.bindings.length) {
      this.target = this.catalog.bindings[0].target;
      this.switchTarget();
    }
  }
  get targets() {
    return [...new Set(this.catalog.bindings.map((b) => b.target))];
  }
  options(purpose: Purpose) {
    return this.catalog.bindings.filter(
      (b) =>
        b.target === this.target &&
        (purpose === "metadata"
          ? b.provider !== "registry" && !b.storage_only
          : b.provider === (purpose === "storage" ? "s3" : "registry")),
    );
  }
  switchTarget() {
    this.closeEditor();
    this.metadata = this.options("metadata")[0]?.name || "";
    this.storage = this.registry = "";
    this.resetSource();
  }
  resetSource() {
    this.links = [];
    this.link = "";
    this.check = undefined;
  }
  cancelImport() {
    this.importing = false;
    this.closeEditor();
    this.resetSource();
    this.error = this.notice = "";
  }
  edit(purpose: Purpose, existing?: Connection) {
    this.purpose = purpose;
    this.editor = existing
      ? { ...existing }
      : {
          name: "",
          target: this.target,
          provider: purpose === "metadata" ? "git" : purpose === "registry" ? "registry" : "s3",
          endpoint: "",
          bucket: "",
          storage_only: purpose === "storage",
          prefix: null,
          region: "us-east-1",
          path_style: true,
          ca: "",
          revision: 0,
          users: [],
        };
    this.users = this.editor.users.join(", ");
    this.username = this.password = "";
  }
  selected(purpose: Purpose) {
    return this.options(purpose).find((b) => b.name === this[purpose]);
  }
  async run(action: () => Promise<void>) {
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
  save() {
    const draft = this.editor;
    if (!draft) return;
    return this.run(async () => {
      const ids = this.users.trim() ? this.users.trim().split(/[,\s]+/) : [];
      if (ids.some((id) => !/^[1-9]\d*$/.test(id) || !Number.isSafeInteger(Number(id)))) {
        this.error = "Enter positive user IDs separated by commas or spaces.";
        return;
      }
      const users = [...new Set(ids.map(Number))];
      await firstValueFrom(
        this.api.saveBindingApiModelsBindingsPut({
          ...draft,
          users,
          prefix: draft.prefix || null,
          username: this.username || null,
          password: this.password || null,
        }),
      );
      this.closeEditor();
      if (this.target !== draft.target) {
        const link = this.target ? "" : this.link;
        this.target = draft.target;
        this.switchTarget();
        this.link = link;
      }
      await this.load();
      if (this.purpose === "metadata") this.links = [];
      this[this.purpose] = draft.name;
      this.check = undefined;
      this.notice = "Connection saved. Test access to continue.";
    });
  }
  closeEditor() {
    this.editor = undefined;
    this.username = this.password = "";
  }
  browse() {
    this.links = [];
    this.check = undefined;
    return this.run(async () => {
      this.links = await firstValueFrom(
        this.api.browseApiModelsBrowsePost({ metadata: this.metadata, target: this.target }),
      );
      this.notice = this.links.length
        ? "Select a published version."
        : "Connected. No published versions found.";
    });
  }
  private selection() {
    return {
      target: this.target,
      metadata: this.metadata,
      storage: this.storage || null,
      registry: this.registry || null,
      link: this.link.trim(),
    };
  }
  test() {
    this.check = undefined;
    return this.run(async () => {
      const result: Check = await firstValueFrom(
        this.api.testImportApiModelsTestPost(this.selection()),
      );
      this.check = result;
      if (this.links.includes(this.link))
        this.links = this.links.map((url) => (url === this.link ? result.entry.link : url));
      this.link = result.entry.link;
    });
  }
  submit() {
    const preview = this.check;
    if (!preview || preview.errors.storage || preview.errors.registry) return;
    return this.run(async () => {
      const result = await firstValueFrom(
        this.api.importReleaseApiModelsImportPost({
          ...this.selection(),
          expected_hash: preview.entry.object.content_hash,
        }),
      );
      await this.load();
      this.notice = result.reused
        ? "Already in the catalog."
        : "Imported into the catalog. Running workloads are unchanged.";
      this.importing = false;
      this.resetSource();
    });
  }
}
