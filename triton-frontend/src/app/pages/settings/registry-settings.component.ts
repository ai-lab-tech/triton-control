import { Component, inject, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { firstValueFrom } from "rxjs";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { RegistrySettingsService } from "../../shared/registry-settings.service";

@Component({
  selector: "app-registry-settings",
  standalone: true,
  imports: [FormsModule, MatButtonModule, MatFormFieldModule, MatInputModule],
  styleUrl: "./settings-form.scss",
  styles: [
    `
      .registry-header,
      .registry-title {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.75rem;
      }

      .registry-header {
        justify-content: space-between;
      }

      .registry-addresses {
        margin: 0.25rem 0 0;
        padding-inline-start: 1.25rem;
        overflow-wrap: anywhere;
      }
    `,
  ],
  template: `
    <div class="registry-header">
      <div class="registry-title">
        <h2 class="card-title">Pull images for workloads</h2>
        <span
          class="chip"
          role="status"
          [attr.data-tone]="
            configured() === true ? 'ok' : configured() === null && !busy() ? 'warn' : null
          "
        >
          @if (configured() === true) {
            <span aria-hidden="true">✓</span> Credentials saved
          } @else if (configured() === false) {
            No credentials saved
          } @else if (busy()) {
            Loading status…
          } @else {
            Status unavailable
          }
        </span>
      </div>
      @if (configured() === null) {
        @if (!busy()) {
          <button mat-stroked-button type="button" (click)="load()">Retry</button>
        }
      } @else if (!editing()) {
        <button mat-stroked-button type="button" (click)="editing.set(true); message.set('')">
          {{ configured() ? "Edit pull credentials" : "Add pull credentials" }}
        </button>
      }
    </div>
    <p>
      New deployments, workspaces, MLflow installations and profiling jobs use these credentials to
      pull private images.
    </p>
    @if (configured()) {
      <div>
        <p><strong>Registry addresses</strong></p>
        @if (registryAddresses().length) {
          <ul class="registry-addresses">
            @for (address of registryAddresses(); track address) {
              <li>
                <code>{{ address }}</code>
              </li>
            }
          </ul>
        } @else {
          <p>Registry addresses unavailable.</p>
        }
      </div>
    }
    @if (editing()) {
      <form (ngSubmit)="save(false)">
        <label for="registry-config">Pull credentials (Docker config JSON)</label>
        <mat-form-field appearance="outline" subscriptSizing="dynamic">
          <textarea
            id="registry-config"
            name="registry-config"
            matInput
            rows="8"
            [(ngModel)]="draft"
            autocomplete="off"
            spellcheck="false"
          ></textarea>
          <mat-hint>Paste a Docker config JSON with read access to the private registry.</mat-hint>
        </mat-form-field>
        <div class="actions form-actions">
          @if (configured()) {
            <button
              mat-stroked-button
              type="button"
              (click)="save(true)"
              [disabled]="busy() || !configured()"
              color="warn"
            >
              Remove pull credentials
            </button>
          }
          <button mat-button type="button" [disabled]="busy()" (click)="closeEditor()">
            Cancel
          </button>
          <button
            mat-flat-button
            type="submit"
            [disabled]="busy() || !draft.trim()"
            color="primary"
          >
            Save pull credentials
          </button>
        </div>
      </form>
    }
    @if (message()) {
      <p role="status">{{ message() }}</p>
    }
  `,
})
export class RegistrySettingsComponent {
  private readonly registrySettings = inject(RegistrySettingsService);
  readonly configured = signal<boolean | null>(null);
  readonly registryAddresses = signal<string[]>([]);
  readonly busy = signal(false);
  readonly editing = signal(false);
  readonly message = signal("");
  draft = "";
  constructor() {
    void this.load();
  }
  async load(): Promise<void> {
    if (this.busy()) return;
    this.busy.set(true);
    this.message.set("");
    try {
      const result = await firstValueFrom(this.registrySettings.getStatus());
      this.configured.set(result.configured);
      this.registryAddresses.set(result.registry_addresses ?? []);
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Failed to load registry settings."));
    } finally {
      this.busy.set(false);
    }
  }
  closeEditor(): void {
    this.draft = "";
    this.editing.set(false);
    this.message.set("");
  }
  async save(remove: boolean): Promise<void> {
    if (this.busy() || (!remove && !this.draft.trim())) return;
    this.busy.set(true);
    try {
      const result = await firstValueFrom(this.registrySettings.update(remove ? "" : this.draft));
      this.configured.set(result.configured);
      this.registryAddresses.set(result.registry_addresses ?? []);
      this.closeEditor();
      this.message.set(remove ? "Pull credentials removed." : "Pull credentials saved.");
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Failed to save registry settings."));
    } finally {
      this.busy.set(false);
    }
  }
}
