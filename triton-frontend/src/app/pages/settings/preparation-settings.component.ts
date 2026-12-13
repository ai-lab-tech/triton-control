import { Component, inject, signal } from "@angular/core";
import { HttpClient } from "@angular/common/http";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatSelectModule } from "@angular/material/select";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { firstValueFrom } from "rxjs";
import { BASE_PATH } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

interface NumericLimits {
  max_input_gib: number;
  max_workspace_storage_gib: number;
  transfer_timeout_seconds: number;
}

interface Limits extends NumericLimits {
  require_s3_versioning: boolean | "optional";
  require_model_validation: boolean | "optional";
}

interface Settings {
  limits: Limits;
  defaults: Limits;
  source: "deployment" | "admin";
}

@Component({
  selector: "app-preparation-settings",
  standalone: true,
  imports: [FormsModule, MatButtonModule, MatSelectModule, MatFormFieldModule, MatInputModule],
  styleUrl: "./settings-form.scss",
  template: `
    <h2 class="card-title">Model preparation</h2>
    @if (draft; as values) {
      <form #form="ngForm" (ngSubmit)="save()">
        <div class="limits-grid">
          @for (field of fields; track field.key) {
            <div>
              <label [for]="field.key">{{ field.label }}</label
              ><mat-form-field appearance="outline" subscriptSizing="dynamic">
                <input
                  [id]="field.key"
                  matInput
                  type="number"
                  step="1"
                  required
                  [min]="field.min"
                  [max]="field.max"
                  [name]="field.key"
                  [(ngModel)]="values[field.key]"
                  [disabled]="busy()"
                />
              </mat-form-field>
            </div>
          }
        </div>
        <div class="limits-grid">
          @for (policy of policies; track policy.key) {
            <div>
              <label [for]="policy.key">{{ policy.label }}</label>
              <mat-form-field appearance="outline" subscriptSizing="dynamic">
                <mat-select
                  [id]="policy.key"
                  [name]="policy.key"
                  [attr.aria-label]="policy.label"
                  [(ngModel)]="values[policy.key]"
                  [disabled]="busy()"
                >
                  <mat-option [value]="true">Required</mat-option>
                  <mat-option value="optional">Optional</mat-option>
                  <mat-option [value]="false">Disabled</mat-option>
                </mat-select>
              </mat-form-field>
            </div>
          }
        </div>
        <p>Changes apply to new handoffs. Existing handoffs keep their requirements.</p>
        @if (
          values.require_s3_versioning === "optional" ||
          values.require_model_validation === "optional"
        ) {
          <p>For optional requirements, the submitter chooses per handoff.</p>
        }
        @if (!values.require_s3_versioning) {
          <p>Engineers can receive unversioned files. Keep those files available and unchanged.</p>
        }
        @if (!values.require_model_validation) {
          <p>
            Engineers can still run tests. Releases published without validation are marked “Not
            tested”.
          </p>
        }
        <details open>
          <summary class="app-disclosure">How preparation limits apply</summary>
          <p>
            {{
              source() === "admin" ? "Using saved admin settings." : "Using deployment defaults."
            }}
          </p>
          <p>For publishing, set “Require bucket versioning” on the publish destination.</p>
          <p>
            Writable workspace storage is calculated from actual task inputs plus the larger of the
            minimum extra space or percentage allowance, rounded up to GiB. The storage maximum is a
            cap, not space allocated to every task.
          </p>
          <p>
            The total input limit covers the model, evaluation dataset and baseline together. The
            transfer timeout applies to capture/verification and each file download.
          </p>
          <p>
            Allow sufficient backend temporary disk, Kubernetes node disk and writable workspace
            storage for these sizes. Increasing a limit does not add physical disk capacity.
            Lowering limits can block access to larger existing inputs.
          </p>
        </details>
        <div class="actions form-actions">
          <button
            mat-stroked-button
            type="button"
            (click)="reset()"
            [disabled]="busy() || source() !== 'admin'"
          >
            Reset to deployment defaults
          </button>
          <button
            mat-flat-button
            type="submit"
            [disabled]="busy() || form.invalid || !valid()"
            color="primary"
          >
            Save settings
          </button>
        </div>
      </form>
    } @else if (busy()) {
      <p role="status">Loading settings…</p>
    }
    @if (message()) {
      <p role="status">{{ message() }}</p>
    }
  `,
})
export class PreparationSettingsComponent {
  private readonly http = inject(HttpClient);
  private readonly url =
    `${inject(BASE_PATH, { optional: true }) ?? ""}`.replace(/\/$/, "") +
    "/api/settings/model-preparation";
  readonly busy = signal(false);
  readonly message = signal("");
  readonly source = signal<"deployment" | "admin">("deployment");
  draft: Limits | null = null;
  readonly policies = [
    { key: "require_s3_versioning", label: "S3 input versioning" },
    { key: "require_model_validation", label: "Validation before publishing" },
  ] as const;
  readonly fields: { key: keyof NumericLimits; label: string; min: number; max: number }[] = [
    { key: "max_input_gib", label: "Maximum total task inputs (GiB)", min: 1, max: 8192 },
    {
      key: "max_workspace_storage_gib",
      label: "Maximum writable workspace storage (GiB)",
      min: 6,
      max: 16384,
    },
    {
      key: "transfer_timeout_seconds",
      label: "Transfer time limit (seconds)",
      min: 60,
      max: 604800,
    },
  ];
  constructor() {
    void this.load();
  }
  valid(): boolean {
    const d = this.draft;
    return (
      !!d &&
      this.fields.every((f) => Number.isInteger(d[f.key]) && d[f.key] >= f.min && d[f.key] <= f.max)
    );
  }
  private accept(settings: Settings): void {
    this.draft = { ...settings.limits };
    this.source.set(settings.source);
  }
  async load(): Promise<void> {
    this.busy.set(true);
    try {
      this.accept(await firstValueFrom(this.http.get<Settings>(this.url)));
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Could not load preparation settings."));
    } finally {
      this.busy.set(false);
    }
  }
  async save(): Promise<void> {
    if (this.busy() || !this.valid()) return;
    this.busy.set(true);
    try {
      this.accept(await firstValueFrom(this.http.put<Settings>(this.url, this.draft)));
      this.message.set("Preparation settings saved.");
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Could not save preparation settings."));
    } finally {
      this.busy.set(false);
    }
  }
  async reset(): Promise<void> {
    if (this.busy()) return;
    this.busy.set(true);
    try {
      this.accept(await firstValueFrom(this.http.delete<Settings>(this.url)));
      this.message.set("Using deployment defaults.");
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Could not reset preparation settings."));
    } finally {
      this.busy.set(false);
    }
  }
}
