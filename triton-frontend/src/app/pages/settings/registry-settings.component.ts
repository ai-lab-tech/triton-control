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
  styleUrls: ["./settings-form.scss", "./registry-settings.component.scss"],
  templateUrl: "./registry-settings.component.html",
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
