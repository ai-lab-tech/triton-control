import { ServingTargets } from "./serving-targets";
import { InstallationService } from "../../shared/installation/installation.service";
import { Component, computed, DestroyRef, inject, OnInit, signal } from "@angular/core";
import { takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { filter, interval } from "rxjs";

import { FormsModule } from "@angular/forms";
import { NavigationEnd, Router, RouterLink } from "@angular/router";
import { MatCardModule } from "@angular/material/card";
import { MatButtonModule } from "@angular/material/button";
import { MatDialog, MatDialogModule } from "@angular/material/dialog";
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
    RouterLink,
    MatCardModule,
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
          [t.name, t.namespace, t.catalog, t.endpoint, t.phase]
            .join(" ")
            .toLowerCase()
            .includes(q) &&
          (this.status === "all" || this.status === this.health(t.phase, t.ready)),
      );
  });

  readonly filteredInstances = computed(() => {
    const q = this._query().trim().toLowerCase();
    const status = this._status();
    return this.instances().filter((instance) => {
      const matchesQuery =
        !q || instance.name.toLowerCase().includes(q) || instance.region.toLowerCase().includes(q);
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
    const confirmed = window.confirm(
      isSelfDeployed
        ? `Delete self-deployed Triton instance "${instanceName}"? This also runs Kubernetes cleanup.`
        : `Delete Triton instance "${instanceName}"? This removes it from Triton Control.`,
    );
    if (!confirmed) {
      return;
    }
    this.store.dispatch(deleteInstanceRequested({ instanceId, instanceName, isSelfDeployed }));
  }
}
