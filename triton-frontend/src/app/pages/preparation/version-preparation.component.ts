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
        <label
          >New verified conversion
          <select [(ngModel)]="current" (ngModelChange)="currentChanged()">
            <option value="">Select a saved export</option>
            @for (entry of overview().conversions; track entry.export_id) {
              @if (entry.status === "verified") {
                <option [value]="entry.export_id">
                  {{ entry.directory }} · {{ entry.export_id }}
                </option>
              }
            }
          </select>
        </label>
        <label
          >Converted model name <input [(ngModel)]="model" (ngModelChange)="resetConfig()"
        /></label>
        <label>New Triton model version <input [(ngModel)]="version" /></label>
        <label>Triton server release <input placeholder="26.06" [(ngModel)]="release" /></label>
        <label
          >Previous serving candidate
          <select
            [(ngModel)]="previous"
            (ngModelChange)="oldExport = ''; combined = false; resetConfig()"
          >
            <option [ngValue]="null">None selected</option>
            @for (candidate of predecessors(); track candidate.digest) {
              <option [ngValue]="candidate">
                {{ candidate.origin.record_id }} · {{ candidate.digest }}
              </option>
            }
          </select>
        </label>
        @if (previous) {
          <label
            >Saved predecessor conversion
            <select [(ngModel)]="oldExport" (ngModelChange)="combined = false; resetConfig()">
              <option value="">Use the new conversion only</option>
              @for (entry of previous.exports; track entry.export_id) {
                <option [value]="entry.export_id">
                  {{ entry.directory }} · {{ entry.export_id }}
                </option>
              }
            </select>
          </label>
          @if (oldExport) {
            <label
              ><input type="checkbox" [(ngModel)]="combined" /> Also serve the predecessor
              versions</label
            >
          }
        }
        <button
          type="button"
          [disabled]="(!current && !oldExport) || !model"
          (click)="readConfig()"
        >
          {{ oldExport ? "Load verified predecessor configuration" : "Load new configuration" }}
        </button>
        <label
          >Reviewed config.pbtxt
          <textarea rows="9" [(ngModel)]="config"></textarea>
        </label>
        <p>
          Review the backend, runtime, batching, instance groups and version policy for the selected
          versions.
        </p>
        <button
          type="button"
          [disabled]="!current || !version || !model || !release || !config.trim()"
          (click)="register()"
        >
          Register {{ combined ? "combined candidate" : "new version only" }}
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
  readonly registered = output<void>();
  readonly predecessors = signal<Predecessor[]>([]);
  readonly busy = signal(false);
  readonly error = signal("");
  private loaded = false;
  private readonly http = inject(HttpClient);
  private readonly base = (inject(BASE_PATH, { optional: true }) ?? "").replace(/\/$/, "");
  current = "";
  previous: Predecessor | null = null;
  oldExport = "";
  model = "";
  version = "";
  release = "";
  config = "";
  combined = false;

  private url(action: string) {
    return (
      this.base +
      "/api/preparation-tasks/" +
      this.overview().task.id +
      "/version-preparation/" +
      action
    );
  }

  currentChanged() {
    if (!this.oldExport) this.resetConfig();
  }

  resetConfig() {
    this.config = "";
    this.error.set("");
  }

  async onToggle(event: Event) {
    if (!(event.target as HTMLDetailsElement).open || this.loaded || this.busy()) return;
    const selected = Object.entries(this.overview().source.selected_versions ?? {});
    if (selected.length === 1 && selected[0][1].length === 1) {
      this.model = selected[0][0];
      this.version = selected[0][1][0];
    }
    await this.perform(async () => {
      this.predecessors.set(
        await firstValueFrom(this.http.get<Predecessor[]>(this.url("predecessors"))),
      );
      this.loaded = true;
    });
  }

  private selection() {
    return {
      current_export: this.current || null,
      model: this.model,
      predecessor: this.previous?.origin,
      predecessor_export: this.oldExport || null,
    };
  }

  async readConfig() {
    await this.perform(async () => {
      this.config = (
        await firstValueFrom(
          this.http.post<{ config: string }>(this.url("configuration"), this.selection()),
        )
      ).config;
    });
  }

  async register() {
    await this.perform(async () => {
      await firstValueFrom(
        this.http.post(this.url("candidates"), {
          ...this.selection(),
          expected_revision: this.overview().task.revision,
          version: this.version,
          triton_release: this.release,
          config: this.config,
          include_previous: this.combined,
        }),
      );
      this.registered.emit();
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
