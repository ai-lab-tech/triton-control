import { ActivatedRoute } from "@angular/router";
import { Component, ElementRef, inject, input, output, signal, viewChild } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatIconModule } from "@angular/material/icon";
import { MatTooltipModule } from "@angular/material/tooltip";
import { firstValueFrom } from "rxjs";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { RegistrySettingsService } from "../../shared/registry-settings.service";
import { registryName } from "./registry-display";

type Mode = "add" | "edit" | "remove" | "recover";
@Component({
  selector: "app-registry-settings",
  imports: [FormsModule, MatButtonModule, MatTooltipModule, MatIconModule],
  styleUrl: "./registry-settings.component.scss",
  templateUrl: "./registry-settings.component.html",
})
export class RegistrySettingsComponent {
  private readonly api = inject(RegistrySettingsService);
  readonly added = output<string>();
  readonly usedBy = input<string[]>([]);
  readonly dialog = viewChild.required<ElementRef<HTMLDialogElement>>("panel");
  readonly configured = signal<boolean | null>(null);
  readonly registryAddresses = signal<string[]>([]);
  readonly busy = signal(false);
  readonly message = signal("");
  readonly checks = signal(new Map<string, { status: string; time: string }>());
  readonly name = registryName;
  readonly titles = {
    add: "Add registry",
    edit: "Edit credentials",
    remove: "Remove registry",
    recover: "Replace all credentials",
  };
  mode: Mode = "add";
  host = "";
  user = "";
  token = "";
  draft = "";
  imported = false;
  reveal = false;
  constructor() {
    const add =
      inject(ActivatedRoute, { optional: true })?.snapshot?.queryParamMap?.get("add") === "true";
    void this.load().then(() => {
      if (add && this.configured() !== null && this.dialog()?.nativeElement.isConnected)
        this.open("add");
    });
  }
  async load() {
    this.busy.set(true);
    this.message.set("");
    try {
      const result = await firstValueFrom(this.api.getStatus());
      this.configured.set(result.configured);
      this.registryAddresses.set(result.registry_addresses ?? []);
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Failed to load registry settings."));
    } finally {
      this.busy.set(false);
    }
  }
  open(mode: Mode, host = "") {
    this.mode = mode;
    this.host = host;
    this.imported = mode === "recover";
    this.reveal = false;
    this.clear();
    this.dialog().nativeElement.showModal();
  }
  clear() {
    this.user = this.token = this.draft = "";
    this.message.set("");
  }
  close() {
    this.dialog().nativeElement.close();
    this.clear();
  }
  async test(host: string) {
    this.busy.set(true);
    this.message.set("Testing " + host + "…");
    try {
      const result = await firstValueFrom(this.api.test(host));
      const labels = {
        connected: "Connected",
        reachable: "Reachable",
        denied: "Needs attention",
        unknown: "Unverified",
      };
      this.checks.update((m) =>
        new Map(m).set(host, { status: labels[result], time: new Date().toLocaleString() }),
      );
      this.message.set(
        {
          connected: "Registry login succeeded. Repository permissions were not tested.",
          reachable: "Registry reachable. Login could not be verified.",
          denied: "Registry denied access. Check the credentials.",
          unknown: "Unable to verify this registry over public HTTPS.",
        }[result],
      );
    } catch (error) {
      this.checks.update((m) => {
        const next = new Map(m);
        next.delete(host);
        return next;
      });
      this.message.set(mapApiErrorMessage(error, "Connection test failed."));
    } finally {
      this.busy.set(false);
    }
  }
  async save(remove = false) {
    if (this.busy()) return;
    const host = this.host.trim().toLowerCase();
    let value = this.draft.trim();
    if (!remove && !this.imported) {
      if (!host || !this.user.trim() || !this.token) {
        this.message.set("Enter an address, username and access token.");
        return;
      }
      const bytes = new TextEncoder().encode(this.user.trim() + ":" + this.token);
      const auth = btoa(Array.from(bytes, (b) => String.fromCharCode(b)).join(""));
      value = JSON.stringify({ auths: { [host]: { auth } } });
    }
    if (!remove && !value) {
      this.message.set("Enter Docker config JSON.");
      return;
    }
    this.busy.set(true);
    try {
      const request =
        this.mode === "recover"
          ? this.api.update(remove ? "" : value)
          : this.api.change(remove ? "" : value, this.mode === "add" ? undefined : host);
      const result = await firstValueFrom(request);
      const added = result.registry_addresses?.find(
        (address) => !this.registryAddresses().includes(address),
      );
      this.configured.set(result.configured);
      this.registryAddresses.set(result.registry_addresses ?? []);
      this.checks.update((m) => {
        const next = new Map(m);
        next.delete(host);
        return next;
      });
      this.close();
      if (this.mode === "add" && added) this.added.emit(added);
      this.message.set(remove ? "Registry removed." : "Credentials saved.");
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Failed to save registry settings."));
    } finally {
      this.busy.set(false);
    }
  }
}
