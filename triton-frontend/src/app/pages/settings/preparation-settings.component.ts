import { Component, ElementRef, inject, signal, viewChild } from "@angular/core";
import { HttpClient } from "@angular/common/http";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatIconModule } from "@angular/material/icon";
import { firstValueFrom } from "rxjs";
import { BASE_PATH } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

type Requirement = boolean | "optional";
interface Limits {
  max_input_gib: number;
  max_workspace_storage_gib: number;
  transfer_timeout_seconds: number;
  require_s3_versioning: Requirement;
  require_model_validation: Requirement;
}
interface Settings {
  limits: Limits;
  defaults: Limits;
  source: "deployment" | "admin";
}
type Mode = "resources" | "requirements" | "restore";

@Component({
  selector: "app-preparation-settings",
  imports: [FormsModule, MatButtonModule, MatIconModule],
  styleUrl: "./preparation-settings.component.scss",
  templateUrl: "./preparation-settings.component.html",
})
export class PreparationSettingsComponent {
  private readonly http = inject(HttpClient);
  private readonly url =
    (inject(BASE_PATH, { optional: true }) ?? "").replace(/\/$/, "") +
    "/api/settings/model-preparation";
  readonly panel = viewChild.required<ElementRef<HTMLDialogElement>>("panel");
  readonly settings = signal<Settings | null>(null);
  readonly busy = signal(false);
  readonly message = signal("");
  readonly titles = {
    resources: "Resource limits",
    requirements: "Requirements",
    restore: "Restore installation defaults?",
  };
  readonly sizes = [
    { key: "max_input_gib", label: "Maximum input size", min: 1, max: 8192 },
    { key: "max_workspace_storage_gib", label: "Workspace storage limit", min: 6, max: 16384 },
  ] as const;
  readonly policies = [
    { key: "require_s3_versioning", label: "S3 input versioning" },
    { key: "require_model_validation", label: "Validation before publishing" },
  ] as const;
  readonly options = [
    { value: true, label: "Required" },
    { value: "optional", label: "Optional" },
    { value: false, label: "Disabled" },
  ] as const;
  readonly units = [
    { factor: 3600, name: "hour" },
    { factor: 60, name: "minute" },
    { factor: 1, name: "second" },
  ];
  readonly rows = [
    ...this.sizes,
    { key: "transfer_timeout_seconds", label: "Transfer timeout" } as const,
    ...this.policies,
  ];
  mode: Mode = "resources";
  draft: Limits | null = null;
  factor = 3600;
  duration: number | null = null;

  constructor() {
    void this.load();
  }
  load() {
    return this.request("GET");
  }
  private unit(seconds: number) {
    return this.units.find((u) => seconds % u.factor === 0) ?? this.units[2];
  }
  display(values: Limits, key: keyof Limits) {
    const value = values[key];
    if (typeof value !== "number") return this.options.find((o) => o.value === value)?.label;
    if (key !== "transfer_timeout_seconds") return value + " GiB";
    const unit = this.unit(value);
    const count = value / unit.factor;
    return count + " " + unit.name + (count === 1 ? "" : "s");
  }
  open(mode: Mode) {
    const current = this.settings();
    if (!current || this.busy()) return;
    this.mode = mode;
    this.draft = { ...current.limits };
    this.factor = this.unit(this.draft.transfer_timeout_seconds).factor;
    this.duration = this.draft.transfer_timeout_seconds / this.factor;
    this.message.set("");
    this.panel().nativeElement.showModal();
  }
  close() {
    this.panel().nativeElement.close();
    this.draft = null;
    this.message.set("");
  }
  recommendation() {
    const size = this.draft?.max_input_gib;
    return size && Number.isInteger(size) && size > 0 && size <= 8192
      ? Math.ceil(size + Math.max(5, size / 2))
      : 0;
  }
  validTimeout() {
    const seconds = (this.duration ?? 0) * this.factor;
    return Number.isInteger(seconds) && seconds >= 60 && seconds <= 604800;
  }
  valid() {
    const d = this.draft;
    return (
      !!d &&
      this.validTimeout() &&
      this.sizes.every((f) => Number.isInteger(d[f.key]) && d[f.key] >= f.min && d[f.key] <= f.max)
    );
  }
  lowerLimits(current: Limits, next: Limits) {
    return this.sizes.some((f) => next[f.key] < current[f.key]);
  }
  save() {
    if (this.mode === "restore") return this.request("DELETE");
    if (!this.draft || !this.valid()) return;
    return this.request("PUT", {
      ...this.draft,
      transfer_timeout_seconds: (this.duration ?? 0) * this.factor,
    });
  }
  private async request(method: "GET" | "PUT" | "DELETE", body?: Limits) {
    if (this.busy()) return;
    this.busy.set(true);
    this.message.set("");
    try {
      const result = await firstValueFrom(this.http.request<Settings>(method, this.url, { body }));
      this.settings.set(result);
      if (method !== "GET") {
        this.close();
        this.message.set(
          method === "DELETE" ? "Installation defaults restored." : "Preparation settings saved.",
        );
      }
    } catch (error) {
      this.message.set(
        mapApiErrorMessage(
          error,
          method === "GET"
            ? "Could not load preparation settings."
            : "Could not update preparation settings.",
        ),
      );
    } finally {
      this.busy.set(false);
    }
  }
}
