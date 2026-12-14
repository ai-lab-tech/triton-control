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
      <h2>{{ provider() === "git" ? "Git Profiles" : "S3 import profiles" }}</h2>
      @if ((admin || targets.length) && !editor) {
        <button mat-stroked-button (click)="add()">
          Add {{ provider() === "git" ? "Git" : "S3" }} profile
        </button>
      }
    </header>
    <p>These profiles give read access to published models.</p>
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
    @for (profile of profiles(); track profile.target + ":" + profile.name) {
      <article>
        <h3>{{ profile.bucket || profile.endpoint }} {{ profile.prefix || "" }}</h3>
        <p>
          {{ profile.target }} · {{ profile.storage_only ? "Model files" : "Release metadata" }} ·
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
      @if (!editor) {
        <p>No saved import profiles.</p>
      }
    }
  `,
})
export class ImportProfileListComponent implements OnInit {
  readonly provider = input<"git" | "s3">("git");
  readonly profiles = signal<Profile[]>([]);
  readonly error = signal("");
  private readonly api = inject(ModelImportService);
  admin = false;
  targets: string[] = [];
  editor?: Profile;
  ngOnInit() {
    void this.load();
  }
  async load() {
    try {
      const catalog = await firstValueFrom(this.api.catalogApiModelsGet());
      const profiles: Profile[] = catalog.bindings;
      this.admin = catalog.role === "admin";
      this.targets = [...new Set(profiles.map((p) => p.target))];
      this.profiles.set(profiles.filter((p) => p.provider === this.provider()));
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not load import profiles."));
    }
  }
  edit(p: Profile) {
    this.editor = { ...p };
  }
  add() {
    this.editor = newProfile(
      this.targets[0] || "production",
      "metadata",
      { provider: this.provider(), endpoint: "", bucket: "", prefix: "" },
      this.profiles(),
    );
  }
}
