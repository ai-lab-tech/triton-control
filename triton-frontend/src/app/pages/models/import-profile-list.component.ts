import { MatCardModule } from "@angular/material/card";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatDialog } from "@angular/material/dialog";
import { MatSelectModule } from "@angular/material/select";
import { ProductionConfirmComponent } from "./production-confirm.component";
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
  imports: [
    FormsModule,
    MatCardModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
    MatButtonModule,
    ImportProfileEditorComponent,
  ],
  styleUrl: "./models.component.scss",
  template: `
    <header class="models-header">
      <div>
        <h1 class="page-title">{{ label }} Profiles</h1>
        <p class="page-subtitle">
          {{
            provider() === "git"
              ? "Read published releases from Git."
              : "Read release metadata and model files from S3."
          }}
        </p>
      </div>
      @if (targets.length && !editor) {
        <button mat-flat-button [disabled]="busy()" (click)="add()">Add {{ label }} profile</button>
      }
    </header>
    @if (!loading() && !error() && !targets.length) {
      <p role="status">
        {{
          admin
            ? "Create a use case group in User Management to add profiles."
            : "No group profiles are available to your account."
        }}
      </p>
    }
    @if (error()) {
      <p role="alert" class="problem">{{ error() }}</p>
    }
    @if (loading()) {
      <p role="status">Loading profiles…</p>
    } @else {
      <div class="profile-layout">
        <mat-card class="panel">
          <mat-form-field appearance="outline"
            ><mat-label>Search profiles</mat-label>
            <input
              matInput
              type="search"
              [(ngModel)]="query"
              placeholder="Name, group or location"
            />
          </mat-form-field>
          @for (p of filtered; track p.target + ":" + p.name) {
            <button
              type="button"
              class="profile-item"
              [attr.aria-pressed]="current === p"
              [disabled]="!!editor || busy()"
              (click)="select(p)"
            >
              <strong>{{ p.name }}</strong
              ><span>{{ groupName(p.target) }} · Revision {{ p.revision }}</span>
            </button>
          } @empty {
            <p>{{ query ? "No matching profiles." : "No saved profiles." }}</p>
          }
        </mat-card>
        @if (editor; as draft) {
          <mat-card class="panel">
            @if (!draft.revision && targets.length > 1) {
              <mat-form-field appearance="outline"
                ><mat-label>Use case group</mat-label
                ><mat-select [(ngModel)]="draft.target">
                  @for (t of targets; track t) {
                    <mat-option [value]="t">{{ groupName(t) }}</mat-option>
                  }
                </mat-select></mat-form-field
              >
            } @else {
              <p>
                Group · <strong>{{ groupName(draft.target) }}</strong>
              </p>
            }
            <app-import-profile-editor
              [profile]="draft"
              [groupName]="groupName(draft.target)"
              [testAfterSave]="true"
              [admin]="admin"
              (saved)="saved($event)"
              (cancelled)="editor = undefined"
            />
          </mat-card>
        } @else if (current; as profile) {
          <mat-card class="panel"
            ><article>
              <h2>
                {{ profile.name }} <span class="chip">Revision {{ profile.revision }}</span>
              </h2>
              <p>
                {{ profile.storage_only ? "Model files" : "Release metadata" }} ·
                {{ profile.in_use ? "In use" : "Unused" }}
              </p>
              <dl>
                <dt>Use case group</dt>
                <dd>{{ groupName(profile.target) }}</dd>
                <dt>{{ profile.bucket ? "S3 endpoint" : "Repository" }}</dt>
                <dd>{{ profile.endpoint }}</dd>
                @if (profile.bucket) {
                  <dt>Location</dt>
                  <dd>s3://{{ profile.bucket }}/{{ profile.prefix || "" }}</dd>
                }
                <dt>Access</dt>
                <dd>{{ profile.share_target ? "Shared with group" : "Restricted" }}</dd>
              </dl>
              <div class="row profile-actions">
                <button mat-stroked-button [disabled]="busy()" (click)="action(profile, false)">
                  Test connection
                </button>
                @if (profile.editable) {
                  <button mat-stroked-button [disabled]="busy()" (click)="edit(profile)">
                    Edit profile
                  </button>
                  @if (!profile.in_use) {
                    <button
                      mat-stroked-button
                      color="warn"
                      [disabled]="busy()"
                      (click)="action(profile, true)"
                    >
                      Delete unused profile
                    </button>
                  }
                }
              </div>
              @if (notice()) {
                <p role="status">{{ notice() }}</p>
              }
            </article></mat-card
          >
        }
      </div>
    }
  `,
})
export class ImportProfileListComponent implements OnInit {
  readonly provider = input<"git" | "s3">("git");
  get label() {
    return this.provider() === "git" ? "Git" : "S3";
  }
  readonly profiles = signal<Profile[]>([]);
  readonly error = signal("");
  private readonly api = inject(ModelImportService);
  readonly loading = signal(true);
  query = "";
  get filtered() {
    const term = this.query.trim().toLowerCase();
    return this.profiles().filter((p) =>
      [p.name, this.groupName(p.target), p.endpoint, p.bucket, p.prefix]
        .join(" ")
        .toLowerCase()
        .includes(term),
    );
  }
  private readonly dialog = inject(MatDialog);
  readonly busy = signal(false);
  readonly notice = signal("");
  selected?: Profile;
  get current() {
    return (
      this.filtered.find(
        (p) => p.name === this.selected?.name && p.target === this.selected?.target,
      ) ?? this.filtered[0]
    );
  }
  select(p: Profile) {
    this.selected = p;
    this.notice.set("");
    this.error.set("");
  }
  async saved(p: Profile) {
    this.editor = undefined;
    this.query = "";
    this.select(p);
    await this.load();
    const saved = this.profiles().find((item) => item.name === p.name && item.target === p.target);
    if (saved) await this.action(saved, false);
  }
  async action(p: Profile, remove: boolean) {
    if (this.busy()) return;
    this.busy.set(true);
    this.select(p);
    const data = { target: p.target, metadata: p.name, revision: p.revision };
    try {
      if (remove) {
        const confirmed = await firstValueFrom(
          this.dialog
            .open(ProductionConfirmComponent, {
              data: {
                action: "Delete profile",
                name: p.name,
                message:
                  "Remove saved credentials from " +
                  this.groupName(p.target) +
                  "? Files will stay in storage.",
              },
            })
            .afterClosed(),
        );
        if (!confirmed) return;
        await firstValueFrom(this.api.deleteUnusedProfile(data));
        await this.load();
      } else {
        const result = await firstValueFrom(this.api.testReadProfile(data));
        this.notice.set(result.message);
      }
    } catch (e) {
      this.error.set(
        mapApiErrorMessage(e, remove ? "Could not delete this profile." : "Connection failed."),
      );
    } finally {
      this.busy.set(false);
    }
  }
  admin = false;
  private groupNames: Record<string, string> = {};
  groupName(key: string) {
    return this.groupNames[key] ?? key;
  }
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
      this.groupNames = catalog.group_names ?? {};
      this.admin = catalog.role === "admin";
      this.targets =
        catalog.role === "viewer"
          ? []
          : [
              ...new Set<string>([
                ...profiles.map((p) => p.target),
                ...(catalog.use_cases ?? []),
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
    this.select(p);
    this.editor = { ...p, users: [...(p.users ?? [])] };
  }
  add() {
    this.editor = newProfile(
      this.targets.length === 1 ? this.targets[0] : "",
      "metadata",
      { provider: this.provider(), endpoint: "", bucket: "", prefix: "" },
      this.profiles(),
    );
  }
}
