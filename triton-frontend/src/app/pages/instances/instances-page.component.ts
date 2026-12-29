import { copyProgress } from "../../shared/capacity";
import { ServingTargets } from "./serving-targets";
import { InstallationService } from "../../shared/installation/installation.service";
import { Component, computed, DestroyRef, inject, OnInit, signal } from "@angular/core";
import { takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { filter, interval } from "rxjs";

import { FormsModule } from "@angular/forms";
import { NavigationEnd, Router, RouterLink } from "@angular/router";
import { InstanceCardComponent } from "./instance-card.component";
import { ModelImportService, TargetStatus, InstanceResourceUsage } from "../../api/generated";
import { formatResourceMetrics } from "../../state/instances.utils";
import { catchError, from, map, mergeMap, of, switchMap } from "rxjs";
import { toObservable } from "@angular/core/rxjs-interop";
import { Injector } from "@angular/core";
import { MatButtonModule } from "@angular/material/button";
import { MatDialog, MatDialogModule } from "@angular/material/dialog";
import { MatMenuModule } from "@angular/material/menu";
import { MatIconModule } from "@angular/material/icon";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { Store } from "@ngrx/store";

import { environment } from "../../../environments/environment";
import { AuthService } from "../../shared/auth/auth.service";
import { NewInstanceDialogComponent } from "./new-instance-dialog/new-instance-dialog.component";
import { AuthStore } from "../../shared/auth/auth.store";
import {
  deleteInstanceRequested,
  instancesListPageOpened,
  instancesListRefreshRequested,
} from "../../state/instances-list/instances-list.actions";
import {
  selectInstances,
  selectInstancesLoadFailed,
  selectInstancesListLoading,
} from "../../state/instances-list/instances-list.selectors";
import { isSelfDeployedStarting } from "../../state/instances.utils";
import { type Instance } from "./instances.data";

@Component({
  selector: "app-instances-page",
  standalone: true,
  providers: [ServingTargets],
  imports: [
    FormsModule,
    MatMenuModule,
    RouterLink,
    InstanceCardComponent,
    MatButtonModule,
    MatIconModule,
    MatDialogModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
  ],
  styleUrl: "./instances-page.component.scss",
  templateUrl: "./instances-page.component.html",
})
export class InstancesPageComponent implements OnInit {
  readonly installation = inject(InstallationService);
  private readonly store = inject(Store);
  private readonly auth = inject(AuthStore);
  private readonly authService = inject(AuthService);
  private readonly dialog = inject(MatDialog);
  readonly canWriteInstances = computed(
    () => this.auth.canWriteInstances() && this.installation.allows("direct_deployment"),
  );
  readonly kubernetesEnabled = signal(false);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);
  private readonly pollingIntervalMs = environment.instancePollingIntervalMs ?? 10000;

  private readonly _query = signal("");
  private readonly _status = signal("all");

  get query(): string {
    return this._query();
  }
  set query(v: string) {
    this._query.set(v);
  }

  get status(): string {
    return this._status();
  }
  set status(v: string) {
    this._status.set(v);
  }

  readonly instances = toSignal(this.store.select(selectInstances), { initialValue: [] });
  readonly loadFailed = toSignal(this.store.select(selectInstancesLoadFailed));
  readonly loading = toSignal(this.store.select(selectInstancesListLoading), {
    initialValue: false,
  });
  readonly canDeleteInstances = computed(
    () => this.auth.isAdmin() && this.installation.allows("direct_deployment"),
  );

  readonly serving = inject(ServingTargets);
  health(phase: string, ready: number) {
    if (phase === "Ready") return "healthy";
    if (phase === "Failed" && !ready) return "down";
    return "warning";
  }
  readonly filteredTargets = computed(() => {
    const q = this._query().trim().toLowerCase();
    return this.serving
      .items()
      .filter(
        (t) =>
          [t.name, t.namespace, t.catalog, t.endpoint, t.phase, t.models]
            .join(" ")
            .toLowerCase()
            .includes(q) &&
          (this.status === "all" || this.status === this.health(t.phase, t.ready)),
      );
  });

  private readonly injector = inject(Injector);
  private readonly usage = signal(new Map<string, InstanceResourceUsage>());
  private metricKey(t: TargetStatus) {
    return JSON.stringify([t.namespace, t.name, t.applied || t.revision, t.active]);
  }

  constructor() {
    // Limit concurrent pod reads and discard responses from previous list refreshes.
    toObservable(this.serving.items)
      .pipe(
        switchMap((items) => {
          const active = items.filter(
            (t) =>
              t.governed ||
              ((t.applied || t.revision) &&
                !["Stopped", "Stopping", "Externally managed"].includes(t.phase)),
          );
          const keys = new Set(active.map((t) => this.metricKey(t)));
          this.usage.update((old) => new Map([...old].filter(([key]) => keys.has(key))));
          return from(active).pipe(
            mergeMap(
              (t) =>
                this.injector
                  .get(ModelImportService)
                  .servingPods(t.name, t.governed ? 0 : t.applied || t.revision)
                  .pipe(
                    map((snapshot) => snapshot.resource_usage),
                    catchError(() => of(undefined)),
                    map((usage) => ({ key: this.metricKey(t), usage })),
                  ),
              4,
            ),
          );
        }),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe(({ key, usage }) => this.usage.update((old) => new Map(old).set(key, usage)));
  }

  targetMetrics(t: TargetStatus) {
    return formatResourceMetrics({
      is_self_deployed: true,
      resource_usage: this.usage().get(this.metricKey(t)),
    });
  }

  targetSummary(t: TargetStatus) {
    return [
      ...(t.models ?? []),
      copyProgress(t.ready, t.replicas, t.replicas === 1 ? "copy serving" : "copies serving"),
    ].join(" · ");
  }

  private modelLabels(instance: Instance) {
    const rows = instance.repositoryModels ?? [];
    const names = new Set(rows.map((m) => m.name));
    return [
      ...new Set([
        ...rows.map((m) => m.name + (m.version ? " v" + m.version : "")),
        ...(instance.modelNames ?? []).filter((name) => !names.has(name)),
      ]),
    ];
  }
  modelSummary(instance: Instance) {
    const labels = this.modelLabels(instance);
    const q = this.query.trim().toLowerCase();
    const matches = labels.filter((label) => label.toLowerCase().includes(q));
    const visible = matches.length ? matches : labels;
    return visible.slice(0, 3).join(", ") + (visible.length > 3 ? " +" + (visible.length - 3) : "");
  }

  readonly filteredInstances = computed(() => {
    const q = this._query().trim().toLowerCase();
    const status = this._status();
    return this.instances().filter((instance) => {
      const matchesQuery =
        !q ||
        instance.name.toLowerCase().includes(q) ||
        instance.region.toLowerCase().includes(q) ||
        this.modelLabels(instance).some((label) => label.toLowerCase().includes(q));
      const matchesStatus = status === "all" || instance.status === status;
      return matchesQuery && matchesStatus;
    });
  });

  openNewInstanceDialog(): void {
    if (this.canWriteInstances()) {
      this.dialog.open(NewInstanceDialogComponent, {
        width: "32rem",
        maxWidth: "calc(100vw - 2rem)",
        panelClass: "custom-dialog",
      });
    }
  }

  ngOnInit(): void {
    void this.authService
      .getAuthOptions()
      .then((options) => this.kubernetesEnabled.set(options.kubernetesEnabled))
      .catch(() => this.kubernetesEnabled.set(false));
    this.store.dispatch(instancesListPageOpened());
    this.serving.refresh();

    interval(this.pollingIntervalMs)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => {
        this.refresh();
      });

    this.router.events
      .pipe(
        filter((event): event is NavigationEnd => event instanceof NavigationEnd),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe(() => {
        if (this.router.url.startsWith("/instances")) {
          this._query.set("");
          this._status.set("all");
          this.refresh();
        }
      });
  }

  refresh(): void {
    this.serving.refresh();
    this.store.dispatch(instancesListRefreshRequested());
  }

  deploymentStarting(instance: Instance): boolean {
    return isSelfDeployedStarting(instance);
  }

  deleteInstance(instanceId: string, instanceName: string, isSelfDeployed = false): void {
    if (!this.canDeleteInstances()) {
      return;
    }
    const environment = this.installation.snapshot()?.mode ?? "this installation";
    const confirmed = window.confirm(
      isSelfDeployed
        ? `Delete deployment "${instanceName}" in ${environment}? This removes the deployment and cleans up Kubernetes resources.`
        : `Disconnect instance "${instanceName}" in ${environment}? This removes the connection from Triton Control. The external server will keep running.`,
    );
    if (!confirmed) {
      return;
    }
    this.store.dispatch(deleteInstanceRequested({ instanceId, instanceName, isSelfDeployed }));
  }
}
