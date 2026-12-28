import { Component } from "@angular/core";
import { RouterLink } from "@angular/router";
import { RegistrySettingsComponent } from "../settings/registry-settings.component";
import { BuildSettingsComponent } from "../settings/build-settings.component";

@Component({
  imports: [RegistrySettingsComponent, BuildSettingsComponent, RouterLink],
  template: `
    <a routerLink="/connections">← Connections</a>
    <app-registry-settings
      #registries
      (added)="builds.registryAdded($event)"
      [usedBy]="builds.usedRegistries()"
    />
    <app-build-settings
      #builds
      [addresses]="registries.registryAddresses()"
      (addRegistry)="registries.open('add')"
    />
  `,
  styles: [
    ":host{display:grid;gap:var(--page-gap)} a{justify-self:start} app-build-settings{margin-top:12px}",
  ],
})
export class RegistriesComponent {}
