import { inferenceReady, instanceReady } from "../instances/inference-readiness";
import { Location } from "@angular/common";
import { Component, computed, inject, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { MatPaginatorModule } from "@angular/material/paginator";
import { RouterLink } from "@angular/router";
import { Store } from "@ngrx/store";
import { InstallationService } from "../../shared/installation/installation.service";
import { instancesListPageOpened } from "../../state/instances-list/instances-list.actions";
import {
  selectInstances,
  selectInstancesListLoading,
  selectInstancesLoadFailed,
} from "../../state/instances-list/instances-list.selectors";
import type { Instance } from "../instances/instances.data";

export function modelRows(instances: Instance[]) {
  return instances
    .flatMap((instance) => {
      const names = new Set(instance.repositoryModels.map((m) => m.name));
      const fallback = (instance.modelNames ?? [])
        .filter((n) => !names.has(n))
        .map((name) => ({ name, version: "", state: "", reason: "" }));
      return [...instance.repositoryModels, ...fallback].map((m) => {
        const state = m.state.trim().toUpperCase();
        const ready = inferenceReady(instance, state, m.version);
        const status = !instanceReady(instance)
          ? "Instance not ready"
          : ready
            ? "Ready"
            : !state || state === "READY" || state === "ACTIVE"
              ? "Unknown"
              : state[0] + state.slice(1).toLowerCase();
        return { ...m, ready, status, instance: instance.name, id: instance.id };
      });
    })
    .sort(
      (a, b) =>
        a.name.localeCompare(b.name) ||
        b.version.localeCompare(a.version, undefined, { numeric: true }) ||
        a.instance.localeCompare(b.instance),
    );
}

@Component({
  selector: "app-model-explorer",
  imports: [
    FormsModule,
    MatButtonModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
    MatPaginatorModule,
    RouterLink,
  ],
  templateUrl: "./model-explorer.component.html",
  styleUrl: "./model-explorer.component.scss",
})
export class ModelExplorerComponent {
  readonly installation = inject(InstallationService);
  private store = inject(Store);
  readonly instances = this.store.selectSignal(selectInstances);
  readonly loading = this.store.selectSignal(selectInstancesListLoading);
  readonly failed = this.store.selectSignal(selectInstancesLoadFailed);
  readonly rows = computed(() => modelRows(this.instances()));
  readonly query = signal("");
  readonly status = signal("all");
  private readonly location = inject(Location);
  readonly requestedPage = signal(0);
  readonly page = computed(() =>
    Math.min(this.requestedPage(), Math.max(0, Math.ceil(this.filtered().length / this.size) - 1)),
  );
  readonly size = 20;
  readonly filtered = computed(() => {
    const term = this.query().trim().toLowerCase();
    return this.rows().filter(
      (m) =>
        (this.status() === "all" || m.ready === (this.status() === "ready")) &&
        [m.name + " v" + m.version, m.name + " " + m.version, m.instance].some((value) =>
          value.toLowerCase().includes(term),
        ),
    );
  });
  readonly visible = computed(() =>
    this.filtered().slice(this.page() * this.size, (this.page() + 1) * this.size),
  );
  constructor() {
    const saved = (
      this.location.getState() as {
        modelFilters?: { query: string; status: string; page: number };
      } | null
    )?.modelFilters;
    if (saved) {
      if (typeof saved.query === "string") this.query.set(saved.query);
      if (["all", "ready", "other"].includes(saved.status)) this.status.set(saved.status);
      if (Number.isSafeInteger(saved.page) && saved.page >= 0) this.requestedPage.set(saved.page);
    }
    this.store.dispatch(instancesListPageOpened());
  }
  // Keep the search on this history entry without adding model names to the URL.
  saveFilters(page = 0) {
    this.requestedPage.set(page);
    this.location.replaceState(this.location.path(), "", {
      ...(this.location.getState() as object),
      modelFilters: { query: this.query(), status: this.status(), page },
    });
  }
  refresh() {
    this.saveFilters();
    this.store.dispatch(instancesListPageOpened());
  }
  clear() {
    this.query.set("");
    this.status.set("all");
    this.saveFilters();
  }
}
