import { Component, inject, input, output, signal } from "@angular/core";
import { HttpClient } from "@angular/common/http";
import { FormsModule } from "@angular/forms";
import { firstValueFrom } from "rxjs";
import { BASE_PATH } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { Overview } from "./preparation-api.service";

interface Predecessor {
  origin: { installation_id: string; record_id: string };
  digest: string;
  models: { name: string; versions: string[] }[];
  exports: { export_id: string; directory: string }[];
}

@Component({
  selector: "app-version-preparation",
  imports: [FormsModule],
  styles: `
    fieldset,
    label {
      display: grid;
      gap: 0.4rem;
    }
    fieldset {
      gap: 0.8rem;
    }
    textarea {
      width: 100%;
      font-family: monospace;
    }
    button {
      justify-self: start;
    }
  `,
  template: `
    <details (toggle)="onToggle($event)">
      <summary>Prepare serving versions</summary>
      <fieldset [disabled]="busy()">
        <fieldset>
          <legend>Which versions do you want to serve?</legend>
          <label
            ><span
              ><input
                type="radio"
                name="serveMode"
                [value]="false"
                [ngModel]="combined"
                (ngModelChange)="chooseMode($event)"
              />
              New version {{ version }} only</span
            ></label
          >
          <label
            ><span
              ><input
                type="radio"
                name="serveMode"
                [value]="true"
                [ngModel]="combined"
                (ngModelChange)="chooseMode($event)"
                [disabled]="!canReuse"
              />
              New and previous versions together</span
            ></label
          >
          @if (loaded && !canReuse) {
            <small>No saved previous conversion is available.</small>
          }
        </fieldset>
        @if (verified.length > 1) {
          <label
            >New conversion<select [(ngModel)]="current">
              <option value="">Choose a conversion</option>
              @for (entry of verified; track entry.export_id) {
                <option [value]="entry.export_id">
                  {{ entry.directory }} · {{ entry.export_id.slice(0, 8) }}
                </option>
              }
            </select></label
          >
        } @else if (!verified.length) {
          <p>Save a verified conversion for this task before registering.</p>
        }
        @if (canReuse) {
          <label
            ><span
              ><input type="checkbox" [(ngModel)]="reuseConfig" /> Use settings from the previous
              version</span
            ></label
          >
        }
        @if (combined || reuseConfig) {
          @if (options.length > 1) {
            <label
              >Previous model<select [ngModel]="previous" (ngModelChange)="choosePrevious($event)">
                <option [ngValue]="null">Choose a previous model</option>
                @for (candidate of options; track candidate.origin) {
                  <option [ngValue]="candidate">
                    {{ candidateLabel(candidate) }} · {{ candidate.origin.record_id }}
                  </option>
                }
              </select></label
            >
          } @else if (previous) {
            <span>Previous model: {{ candidateLabel(previous) }}</span>
          }
          @if (previous && previous.exports.length > 1) {
            <label
              >Previous conversion<select [(ngModel)]="oldExport">
                <option value="">Choose a conversion</option>
                @for (entry of previous.exports; track entry.export_id) {
                  <option [value]="entry.export_id">
                    {{ entry.directory }} · {{ entry.export_id.slice(0, 8) }}
                  </option>
                }
              </select></label
            >
          }
        }
        @if (capturedModel) {
          <span>New model: {{ model }} · v{{ version }}</span>
        } @else {
          <label>Converted model name <input [(ngModel)]="model" /></label>
          <label>New model version <input [(ngModel)]="version" /></label>
        }
        <label
          >Triton server release <input placeholder="e.g. 26.06" [(ngModel)]="release"
        /></label>
        <details>
          <summary>Configuration details</summary>
          @if (capturedModel) {
            <label>Converted model name <input [(ngModel)]="model" /></label>
          }
          <button type="button" [disabled]="!configReady" (click)="readConfig()">
            View settings
          </button>
          @if (drafts.has(configKey)) {
            <label
              >Edit config.pbtxt<textarea
                rows="9"
                [ngModel]="config"
                (ngModelChange)="drafts.set(configKey, $event)"
              ></textarea>
            </label>
          }
          @if (previous && (combined || reuseConfig)) {
            <small>Previous candidate: {{ previous.digest }}</small>
          }
        </details>
        @if (combined && previous && model && version) {
          <p>Will serve {{ model }}: {{ servingVersions }}.</p>
        }
        <button
          type="button"
          [disabled]="
            !current || !version || !configReady || !release.trim() || (combined && !oldExport)
          "
          (click)="register()"
        >
          Register {{ combined ? "both versions" : "new version" }}
        </button>
      </fieldset>
      @if (error()) {
        <p role="alert">{{ error() }}</p>
      }
    </details>
  `,
})
export class VersionPreparationComponent {
  readonly overview = input.required<Overview>();
  readonly registered = output<string>();
  readonly predecessors = signal<Predecessor[]>([]);
  readonly busy = signal(false);
  readonly error = signal("");
  loaded = false;
  capturedModel = false;
  reuseConfig = false;
  readonly drafts = new Map<string, string>();
  private readonly http = inject(HttpClient);
  private readonly base = (inject(BASE_PATH, { optional: true }) ?? "").replace(/\/$/, "");
  private chosenExport = "";
  get current() {
    const exports = this.verified;
    if (exports.length === 1) return exports[0].export_id;
    return exports.some((entry) => entry.export_id === this.chosenExport) ? this.chosenExport : "";
  }
  set current(value: string) {
    this.chosenExport = value;
  }
  previous: Predecessor | null = null;
  oldExport = "";
  model = "";
  version = "";
  release = "";

  combined = false;
  chooseMode(combined: boolean) {
    this.combined = combined;
    if (combined) this.reuseConfig = true;
  }
  get servingVersions() {
    const old = this.previous?.models.find((entry) => entry.name === this.model)?.versions ?? [];
    return [...old, this.version].map((value) => "v" + value).join(", ");
  }

  private url(action: string) {
    return (
      this.base +
      "/api/preparation-tasks/" +
      this.overview().task.id +
      "/version-preparation/" +
      action
    );
  }

  get verified() {
    return (this.overview().conversions ?? []).filter((entry) => entry.status === "verified");
  }
  get options() {
    return this.predecessors().filter((candidate) => candidate.exports.length);
  }
  get canReuse() {
    return this.options.length > 0;
  }
  get configReady() {
    return !!(this.model && (this.reuseConfig ? this.oldExport : this.current));
  }
  get configKey() {
    return JSON.stringify([this.model, this.reuseConfig ? this.oldExport : this.current]);
  }
  get config() {
    return this.drafts.get(this.configKey);
  }

  candidateLabel(candidate: Predecessor) {
    return candidate.models
      .map((model) => model.name + " " + model.versions.map((v) => "v" + v).join(", "))
      .join(" · ");
  }

  choosePrevious(candidate: Predecessor | null) {
    this.previous = candidate;
    this.oldExport = candidate?.exports.length === 1 ? candidate.exports[0].export_id : "";
  }

  async onToggle(event: Event) {
    if (!(event.target as HTMLDetailsElement).open || this.loaded || this.busy()) return;
    const selected = Object.entries(this.overview().source.selected_versions ?? {});
    if (selected.length === 1 && selected[0][1].length === 1) {
      this.capturedModel = true;
      this.model = selected[0][0];
      this.version = selected[0][1][0];
    }
    await this.perform(async () => {
      this.predecessors.set(
        await firstValueFrom(this.http.get<Predecessor[]>(this.url("predecessors"))),
      );
      if (this.options.length === 1) this.choosePrevious(this.options[0]);
      this.loaded = true;
    });
  }

  private selection() {
    return {
      current_export: this.current || null,
      model: this.model,
      predecessor: this.combined || this.reuseConfig ? this.previous?.origin : undefined,
      predecessor_export: this.oldExport || null,
    };
  }

  async readConfig() {
    await this.perform(() => this.ensureConfig());
  }

  private async ensureConfig() {
    if (this.drafts.has(this.configKey)) return;
    const selection = this.selection();
    const key = this.configKey;
    const result = await firstValueFrom(
      this.http.post<{ config: string }>(this.url("configuration"), {
        ...selection,
        predecessor: this.reuseConfig ? selection.predecessor : undefined,
        predecessor_export: this.reuseConfig ? selection.predecessor_export : null,
      }),
    );
    this.drafts.set(key, result.config);
  }

  async register() {
    await this.perform(async () => {
      await this.ensureConfig();
      await firstValueFrom(
        this.http.post(this.url("candidates"), {
          ...this.selection(),
          predecessor_export: this.combined || this.reuseConfig ? this.oldExport : null,
          expected_revision: this.overview().task.revision,
          version: this.version,
          triton_release: this.release,
          config: this.config,
          include_previous: this.combined,
        }),
      );
      this.registered.emit(
        "Registered " +
          this.model +
          " (" +
          (this.combined ? this.servingVersions : "v" + this.version) +
          "). Ready to validate.",
      );
    });
  }

  private async perform(action: () => Promise<void>) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    try {
      await action();
    } catch (error) {
      this.error.set(mapApiErrorMessage(error, "Could not prepare this candidate."));
    } finally {
      this.busy.set(false);
    }
  }
}
