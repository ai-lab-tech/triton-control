import { Component, inject, input, OnInit, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { ImportProfileEditorComponent } from "./import-profile-editor.component";
import { Profile, newProfile } from "./import-profiles";

@Component({
  selector: "app-import-profile-list",
  imports: [FormsModule, MatButtonModule, ImportProfileEditorComponent],
  styleUrl: "./models.component.scss",
  template: `
    <header>
      <h1 class="page-title">{{ label + " Profiles" }}</h1>
      @if ((admin || targets.length) && !editor) {
        <button mat-stroked-button (click)="add()">Add {{ label }} profile</button>
      }
    </header>
    @if (loading()) {
      <p role="status">Loading profiles…</p>
    }
    @if (profiles().length) {
      <label
        >Search profiles<input
          type="search"
          [(ngModel)]="query"
          placeholder="Name, target or location"
      /></label>
    }
    @if (error()) {
      <p role="alert" class="problem">{{ error() }}</p>
    }
    @if (editor; as draft) {
      @if (!draft.revision && admin) {
        <label>Target name<input list="import-targets" [(ngModel)]="draft.target" /></label>
        <datalist id="import-targets">
          @for (target of targets; track target) {
            <option [value]="target"></option>
          }
        </datalist>
      } @else if (!draft.revision && targets.length > 1) {
        <label
          >Target<select [(ngModel)]="draft.target">
            @for (target of targets; track target) {
              <option>{{ target }}</option>
            }
          </select></label
        >
      }
      <app-import-profile-editor
        [profile]="draft"
        [admin]="admin"
        (saved)="editor = undefined; load()"
        (cancelled)="editor = undefined"
      />
    }
    @for (profile of filtered; track profile.target + ":" + profile.name) {
      <article>
        <h3>
          {{
            profile.bucket
              ? "s3://" + profile.bucket + "/" + (profile.prefix || "")
              : profile.endpoint
          }}
        </h3>
        <p>
          {{ profile.target }} ·
          {{
            profile.provider === "registry"
              ? profile.prefix
              : profile.storage_only
                ? "Model files"
                : "Release metadata"
          }}
          ·
          {{ profile.share_target ? "Shared with target" : "Restricted access" }}
        </p>
        @if (profile.bucket) {
          <p>{{ profile.endpoint }}</p>
        }
        @if (profile.editable) {
          <button mat-button [disabled]="!!editor" (click)="edit(profile)">Edit profile</button>
        }
      </article>
    } @empty {
      @if (!editor && !loading() && !error()) {
        <p>{{ query ? "No matching profiles." : "No saved profiles." }}</p>
      }
    }
  `,
})
export class ImportProfileListComponent implements OnInit {
  readonly provider = input<"git" | "s3" | "registry">("git");
  get label() {
    return this.provider() === "registry" ? "Registry" : this.provider() === "git" ? "Git" : "S3";
  }
  readonly profiles = signal<Profile[]>([]);
  readonly error = signal("");
  private readonly api = inject(ModelImportService);
  readonly loading = signal(true);
  query = "";
  get filtered() {
    const term = this.query.trim().toLowerCase();
    return this.profiles().filter((p) =>
      [p.name, p.target, p.endpoint, p.bucket, p.prefix].join(" ").toLowerCase().includes(term),
    );
  }
  admin = false;
  targets: string[] = [];
  editor?: Profile;
  ngOnInit() {
    void this.load();
  }
  async load() {
    this.loading.set(true);
    this.error.set("");
    this.profiles.set([]);
    this.targets = [];
    this.admin = false;
    try {
      const catalog = await firstValueFrom(this.api.catalogApiModelsGet());
      const profiles: Profile[] = catalog.bindings;
      this.admin = catalog.role === "admin";
      this.targets =
        catalog.role === "viewer"
          ? []
          : [
              ...new Set<string>([
                ...profiles.map((p) => p.target),
                ...(this.admin ? (catalog.review_targets ?? []) : []),
              ]),
            ];
      this.profiles.set(profiles.filter((p) => p.provider === this.provider()));
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not load import profiles."));
    } finally {
      this.loading.set(false);
    }
  }
  edit(p: Profile) {
    this.editor = { ...p };
  }
  add() {
    this.editor = newProfile(
      this.targets[0] || "production",
      this.provider() === "registry" ? "registry" : "metadata",
      { provider: this.provider(), endpoint: "", bucket: "", prefix: "" },
      this.profiles(),
    );
  }
}

@Component({
  imports: [ImportProfileListComponent],
  template: '<app-import-profile-list provider="registry" />',
})
export class RegistryProfilesComponent {}
