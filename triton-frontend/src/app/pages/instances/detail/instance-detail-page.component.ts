import { inferenceReady, instanceReady } from "../inference-readiness";
import { DEVELOPMENT_MAX_COPIES, validCopies, copyProgress } from "../../../shared/capacity";
import { ResourceSummaryComponent } from "../../../shared/resource-summary.component";
import { MatMenuModule } from "@angular/material/menu";
import { InstanceModelInferPageComponent } from "../infer/instance-model-infer-page.component";
import { InstanceModelProfilePageComponent } from "../profile/instance-model-profile-page.component";
import { InstanceOverviewComponent, type OverviewData } from "./instance-overview.component";
import { TargetAdminComponent } from "../../models/target-admin.component";
import { CopyValueComponent } from "../../../shared/copy-value.component";
import { ServingDetail } from "../serving-detail";
import { ServingTargets } from "../serving-targets";
import { ExperimentPreparationComponent } from "../../preparation/experiment-preparation.component";
import { InstallationService } from "../../../shared/installation/installation.service";
import { DeploymentOperationComponent } from "../../../shared/deployment-operation.component";
import { S3ProfileLabelComponent } from "../../../shared/s3-profile-label.component";
import type { InstancePods } from "./workload.types";
import { HttpClient } from "@angular/common/http";
import { MatSelectModule } from "@angular/material/select";
import { BASE_PATH, ModelState, PodsService } from "../../../api/generated";
import {
  Component,
  computed,
  DestroyRef,
  effect,
  inject,
  linkedSignal,
  OnInit,
  signal,
  viewChild,
} from "@angular/core";
import { rxResource, takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { distinctUntilChanged, firstValueFrom, interval, map } from "rxjs";

import { NgTemplateOutlet } from "@angular/common";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { FormsModule } from "@angular/forms";
import { MatCardModule } from "@angular/material/card";
import { MatButtonModule } from "@angular/material/button";
import { MatIconModule } from "@angular/material/icon";
import { MatChipsModule } from "@angular/material/chips";
import { MatTabsModule } from "@angular/material/tabs";
import { MatDividerModule } from "@angular/material/divider";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatTooltipModule } from "@angular/material/tooltip";
import { MatTabChangeEvent } from "@angular/material/tabs";
import { Store } from "@ngrx/store";
import { Actions, ofType } from "@ngrx/effects";

import { WorkloadPanelComponent } from "./workload-panel.component";

import { DeploymentAccessComponent } from "./deployment-access.component";

import { type Instance } from "../instances.data";
import {
  DeploymentsService,
  InstancesService,
  UpdateInstanceS3Request,
  UpdateTritonInstanceRequest,
} from "../../../api/generated/index";
import { mapApiErrorMessage } from "../../../shared/api-error-message";
import { AuthStore } from "../../../shared/auth/auth.store";
import { environment } from "../../../../environments/environment";
import {
  instanceDetailPageOpened,
  instanceDetailRefreshRequested,
  s3ConfigDisableRequested,
  s3ConfigSaveRequested,
  s3ConfigSaveSucceeded,
  s3ConfigDisableSucceeded,
  tritonConnectionSaveRequested,
  tritonConnectionSaveSucceeded,
} from "../../../state/instances-detail/instances-detail.actions";
import {
  selectDetailInstance,
  selectDetailLoading,
  selectDetailError,
  selectDetailErrorStatus,
  selectDetailS3Saving,
  selectDetailTritonSaving,
} from "../../../state/instances-detail/instances-detail.selectors";
import { formatResourceMetrics, isSelfDeployedStarting } from "../../../state/instances.utils";

interface RepositoryProfile {
  id: number;
  name: string;
  used_by_mlflow?: boolean;
  endpoint?: string;
  bucket?: string;
  region?: string;
  prefix?: string;
  access_key?: string;
}

@Component({
  selector: "app-instance-detail-page",
  standalone: true,
  providers: [ServingTargets, ServingDetail],
  imports: [
    ResourceSummaryComponent,
    InstanceOverviewComponent,
    MatMenuModule,
    InstanceModelInferPageComponent,
    InstanceModelProfilePageComponent,
    TargetAdminComponent,
    CopyValueComponent,
    ExperimentPreparationComponent,
    DeploymentOperationComponent,
    S3ProfileLabelComponent,
    DeploymentAccessComponent,
    WorkloadPanelComponent,
    MatSelectModule,
    NgTemplateOutlet,
    FormsModule,
    RouterLink,
    MatCardModule,
    MatButtonModule,
    MatIconModule,
    MatChipsModule,
    MatTabsModule,
    MatDividerModule,
    MatFormFieldModule,
    MatInputModule,
    MatTooltipModule,
  ],
  styleUrl: "./instance-detail-page.component.scss",
  templateUrl: "./instance-detail-page.component.html",
})
export class InstanceDetailPageComponent implements OnInit {
  readonly copyProgress = copyProgress;
  readonly installation = inject(InstallationService);
  private readonly http = inject(HttpClient);
  private readonly apiBase = `${inject(BASE_PATH, { optional: true }) ?? ""}`.replace(/\/$/, "");
  readonly s3Profiles = signal<RepositoryProfile[]>([]);
  readonly s3ProfilesError = signal("");
  selectedS3ProfileId = "";
  private async loadS3Profiles(): Promise<void> {
    this.s3ProfilesError.set("");
    try {
      this.s3Profiles.set(
        await firstValueFrom(this.http.get<RepositoryProfile[]>(`${this.apiBase}/api/s3-profiles`)),
      );
    } catch {
      this.s3ProfilesError.set("Unable to load S3 profiles.");
    }
  }
  private readonly instancesApi = inject(InstancesService);
  private readonly podsApi = inject(PodsService);
  private readonly deploymentsApi = inject(DeploymentsService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly store = inject(Store);
  private readonly auth = inject(AuthStore);
  private readonly route = inject(ActivatedRoute);
  readonly production = this.route.snapshot.data?.["productionOnly"] ? inject(ServingDetail) : null;
  private readonly router = inject(Router);
  private readonly actions$ = inject(Actions);
  private readonly pollingIntervalMs = environment.instancePollingIntervalMs ?? 10000;

  s3Prefix = "";
  tritonEndpoint = "";
  metricsEndpoint = "";
  tritonVerifySsl = false;
  tritonCaCertificate = "";
  copyBaseUrlMessage = "";
  readonly overviewCopy = signal<{ field: "endpoint" | "image"; message: string } | null>(null);
  readonly showRawMetadata = signal(false);
  readonly showS3Dialog = signal(false);
  readonly showTritonDialog = signal(false);
  readonly openModelConfigs = signal<Record<string, boolean>>({});
  readonly modelConfigLoading = signal<Record<string, boolean>>({});
  readonly modelConfigJson = signal<Record<string, string>>({});
  readonly modelConfigError = signal<Record<string, string>>({});
  readonly modelActionLoading = signal<Record<string, boolean>>({});
  readonly modelActionMessage = signal<Record<string, string>>({});
  readonly modelActionError = signal<Record<string, string>>({});
  private readonly tabIndices = computed(() => {
    const infrastructure = this.production ? 1 : this.showPerf() ? 3 : 2;
    return {
      overview: 0,
      inference: 1,
      perf: 2,
      infrastructure,
      metrics: infrastructure + 1,
      logs: infrastructure,
    } as const;
  });
  get tabs() {
    return this.tabIndices();
  }
  readonly selectedDetailTabIndex = signal(0);
  readonly selectedPodUid = signal("");
  readonly selectedLogContainer = signal("");
  readonly selectedPreviousRun = signal(false);
  readonly podLogSelectionRevision = signal(0);

  openPodLogs(uid: string, container = "", previous = false): void {
    this.selectedPreviousRun.set(previous);
    this.selectedLogContainer.set(container);
    this.selectedPodUid.set(uid);
    this.podLogSelectionRevision.update((value) => value + 1);
    this.selectedDetailTabIndex.set(this.tabs.logs);
  }
  private dialogPointerStartedOnBackdrop = false;
  private openLogsOnce = false;

  readonly instanceId = signal(this.route.snapshot.paramMap.get("id"));
  readonly legacyCapture = this.route.snapshot.queryParamMap.get("snapshotCapture");
  readonly canPrepare = computed(
    () =>
      !this.loadError() &&
      this.auth.canWriteInstances() &&
      this.installation.allows("development_jobs"),
  );
  canPrepareInstance(instance: Instance): boolean {
    return !!(
      instance.s3.enabled &&
      instance.s3.bucket &&
      instance.s3.endpoint &&
      instance.s3.secretConfigured &&
      instance.repositoryModels.some(
        (model) => model.state.toUpperCase() === "READY" && model.version,
      )
    );
  }

  readonly instance = this.production
    ? signal<Instance | null>(null)
    : toSignal(this.store.select(selectDetailInstance), { initialValue: null });
  readonly overviewPods = rxResource({
    params: () => {
      const serving = this.production;
      const target = serving?.target();
      if (!target || !serving?.monitor() || this.selectedDetailTabIndex() !== this.tabs.overview)
        return undefined;
      return `${this.apiBase}/api/models/targets/${encodeURIComponent(target.name)}/${serving.revision()}/pods`;
    },
    stream: ({ params }) => this.http.get<InstancePods>(params),
  });
  readonly overviewData = computed<OverviewData | null>(() => {
    const instance = this.instance();
    if (instance)
      return {
        configInstanceId: instance.id,
        repositoryModels: instance.repositoryModels,
        usage: instance.usage,
        desired: instance.usage?.desired_replicas,
        ready: instance.podStatuses.filter((p) => p.endsWith("(Ready)")).length,
        cpu: instance.resourceMetrics?.find((r) => r.label === "CPU")?.value,
        memory: instance.resourceMetrics?.find((r) => r.label === "RAM")?.value,
      };
    const serving = this.production;
    const target = serving?.target();
    if (!serving || !target) return null;
    const sample = this.overviewPods.error() ? undefined : this.overviewPods.value();
    const usage = sample?.resource_usage ?? {
      cpu_millicores: sample?.cpu_millicores,
      memory_bytes: sample?.memory_bytes,
    };
    const metrics = formatResourceMetrics({ resource_usage: usage, is_self_deployed: true });
    return {
      repositoryModels: serving.modelRows(),
      emptyMessage: serving.message(),
      desired: target.replicas,
      ready: serving.isActive() ? target.ready : target.preparing,
      usage,
      cpu: metrics.find((r) => r.label === "CPU")?.value,
      memory: metrics.find((r) => r.label === "RAM")?.value,
    };
  });
  readonly overviewInferenceUrls = computed(() => {
    const models = this.production
      ? this.production.inferenceModels()
      : (this.instance()?.repositoryModels ?? [])
          .filter((model) => model.version && model.state.toUpperCase() === "READY")
          .map((model) => ({ name: model.name, versions: [model.version] }));
    return models.flatMap((model) =>
      model.versions.map(
        (version) => `/v2/models/${encodeURIComponent(model.name)}/versions/${version}/infer`,
      ),
    );
  });
  readonly settingsIndex = computed(() => this.tabs.metrics + 1);
  readonly endpointResource = rxResource({
    params: () => {
      const instance = this.instance();
      return instance?.isSelfDeployed && instance.id === this.instanceId()
        ? instance.id
        : undefined;
    },
    stream: ({ params }) =>
      this.deploymentsApi.getDeploymentAccessApiDeploymentsInstanceIdAccessGet(params),
  });
  readonly endpointAccess = computed(() =>
    this.endpointResource.error() ? null : this.endpointResource.value(),
  );
  readonly modelCounts = computed(() => {
    const instance = this.instance();
    const names = new Set<string>();
    const ready = new Set<string>();
    const versions = instance?.repositoryModels ?? [];
    let allReady = versions.length > 0;
    for (const model of versions) {
      names.add(model.name);
      if (this.isReadyModel(model.state)) ready.add(model.name);
      else allReady = false;
    }
    return { allReady, ready: ready.size, total: names.size || instance?.models || 0 };
  });
  readonly showPerf = computed(
    () =>
      !this.production &&
      this.auth.canWriteInstances() &&
      this.installation.allows("direct_deployment") &&
      this.installation.allows("development_jobs"),
  );
  readonly profileModels = computed(() => this.modelVersions("perf"));
  readonly inferenceModels = computed(() => this.modelVersions("inference"));

  private modelVersions(mode: "perf" | "inference") {
    const models = new Map<string, string[]>();
    const instance = this.instance();
    if (instance?.id !== this.instanceId()) return models;
    for (const model of instance?.repositoryModels ?? []) {
      const allowed =
        mode === "perf"
          ? this.canOpenProfile(model.name, model.state, model.version)
          : this.canInferModel(model.state, model.version);
      if (!allowed) continue;
      const versions = models.get(model.name) ?? [];
      if (!versions.includes(model.version)) versions.push(model.version);
      models.set(model.name, versions);
    }
    return models;
  }
  readonly repositoryPath = computed(() => {
    const s3 = this.instance()?.s3;
    if (!s3?.bucket) return "";
    const path = s3.prefix?.replace(/^\/+|\/+$/g, "");
    return "s3://" + s3.bucket + "/" + (path ? path + "/" : "");
  });

  // Instance settings are a snapshot. Only suggest a unique matching profile.
  readonly matchingS3Profile = computed(() => {
    const s3 = this.instance()?.s3;
    if (!this.canEditInstanceS3() || !s3?.accessKey || !s3.bucket || !s3.endpoint) return null;
    const matches = this.s3Profiles().filter((profile) => {
      const prefix = profile.prefix?.replace(/^\/+|\/+$/g, "");
      return (
        profile.bucket === s3.bucket &&
        profile.endpoint === s3.endpoint &&
        profile.region === s3.region &&
        profile.access_key === s3.accessKey &&
        (!prefix || s3.prefix === prefix || s3.prefix?.startsWith(prefix + "/"))
      );
    });
    return matches.length === 1 ? matches[0] : null;
  });
  readonly profileSelection = this.modelSelection(this.profileModels);
  readonly inferenceSelection = this.modelSelection(this.inferenceModels);
  private modelSelection(choices: () => Map<string, string[]>) {
    return linkedSignal({
      source: () => ({ id: this.instanceId(), models: choices() }),
      computation: ({ id, models }, previous): { name: string; version: string } | null => {
        const prior = previous?.source.id === id ? previous?.value : null;
        const name = prior && models.has(prior.name) ? prior.name : models.keys().next().value;
        if (!name) return null;
        const versions = models.get(name)!;
        if (prior?.name === name && versions.includes(prior.version)) return prior;
        return { name, version: versions[0] };
      },
    });
  }
  selectTarget(mode: "perf" | "inference", name: string, version?: string): void {
    const versions = (mode === "perf" ? this.profileModels() : this.inferenceModels()).get(name);
    const selected = version ?? versions?.[0];
    if (!selected || !versions?.includes(selected)) return;
    const selection = mode === "perf" ? this.profileSelection : this.inferenceSelection;
    selection.set({ name, version: selected });
    this.selectedDetailTabIndex.set(this.tabs[mode]);
  }

  readonly workloadPanel = viewChild<WorkloadPanelComponent>("workload");
  readonly currentPodStates = computed(() =>
    this.podStateSummary().filter((state) => !/^(Failed|Succeeded)(?:\s|$)/.test(state.label)),
  );
  readonly podStateSummary = computed(() => {
    const counts = new Map<string, number>();
    for (const status of this.instance()?.podStatuses ?? []) {
      const separator = status.indexOf(": ");
      const label = separator >= 0 ? status.slice(separator + 2).trim() : status.trim();
      const state = label || "Unknown";
      counts.set(state, (counts.get(state) ?? 0) + 1);
    }
    return [...counts].map(([label, count]) => ({ label, count }));
  });

  readonly loading = toSignal(this.store.select(selectDetailLoading), { initialValue: false });
  readonly loadError = this.production
    ? this.production.serving.error
    : toSignal(this.store.select(selectDetailError), { initialValue: null });
  readonly loadErrorStatus = toSignal(this.store.select(selectDetailErrorStatus));
  readonly loadRequested = signal(false);
  readonly hasValidInstanceId = computed(() => {
    const id = (this.instanceId() ?? "").trim();
    return !!id && /^[0-9]+$/.test(id);
  });
  readonly showInitialLoading = computed(() =>
    this.production
      ? !this.production.serving.loaded() && !this.loadError()
      : this.hasValidInstanceId() && !this.instance() && (!this.loadRequested() || this.loading()),
  );
  readonly showNotFound = computed(() =>
    this.production
      ? this.production.serving.loaded() && !this.production.target() && !this.loadError()
      : !this.hasValidInstanceId() || this.loadErrorStatus() === 404,
  );
  readonly s3Saving = toSignal(this.store.select(selectDetailS3Saving), { initialValue: false });
  readonly tritonSaving = toSignal(this.store.select(selectDetailTritonSaving), {
    initialValue: false,
  });
  readonly canWriteInstances = computed(
    () =>
      this.auth.canWriteInstances() &&
      this.installation.allows("direct_deployment") &&
      !this.loadError(),
  );
  readonly canRotateInstanceS3 = computed(
    () =>
      this.auth.isAdmin() &&
      this.installation.allows("credential_admin") &&
      !this.canWriteInstances() &&
      !this.loadError(),
  );
  readonly canEditInstanceS3 = computed(
    () =>
      this.canWriteInstances() ||
      (this.canRotateInstanceS3() && !!this.instance() && this.hasS3Connection(this.instance()!)),
  );

  readonly managedModelState = computed(() => {
    const instance = this.instance();
    return (
      instance?.id === this.instanceId() &&
      instance?.isSelfDeployed &&
      instance.deploymentRuntime === "kubernetes"
    );
  });
  readonly deploymentModelState = signal<ModelState | null>(null);
  readonly modelStateError = signal("");
  readonly modelStateReadError = signal("");
  readonly modelStateSaving = signal(false);
  readonly canControlModels = computed(
    () =>
      this.canWriteInstances() &&
      !!this.managedModelState() &&
      !!this.deploymentModelState()?.interactive_allowed &&
      !this.modelStateSaving(),
  );
  desiredReplicas: number | null = null;
  private pendingModelReadRevision: number | null = null;
  private modelStateRevision = 0;

  private async refreshModelState(): Promise<void> {
    const instanceId = this.instanceId();
    if (
      !this.managedModelState() ||
      !instanceId ||
      this.pendingModelReadRevision === this.modelStateRevision
    )
      return;

    const revision = this.modelStateRevision;
    this.pendingModelReadRevision = revision;
    try {
      const state = await firstValueFrom(
        this.podsApi.instanceModelStateApiInstancesInstanceIdModelStateGet(instanceId),
      );
      if (revision === this.modelStateRevision) {
        if (this.deploymentModelState()?.generation !== state.generation)
          this.desiredReplicas = null;
        this.deploymentModelState.set(state);
        if (state.replicas === this.desiredReplicas) this.desiredReplicas = null;
        this.modelStateReadError.set("");
      }
    } catch (error) {
      if (revision === this.modelStateRevision) {
        this.deploymentModelState.set(null);
        this.modelStateReadError.set(
          mapApiErrorMessage(error, "Unable to read deployment model state."),
        );
      }
    } finally {
      if (this.pendingModelReadRevision === revision) this.pendingModelReadRevision = null;
    }
  }

  maxCopies(state: ModelState): number {
    return state.can_scale_above_one ? DEVELOPMENT_MAX_COPIES : state.replicas;
  }

  validReplicaChange(state: ModelState): boolean {
    const replicas = this.desiredReplicas;
    return (
      replicas !== null &&
      !state.pending_replicas &&
      replicas !== state.replicas &&
      validCopies(replicas, this.maxCopies(state))
    );
  }

  effectiveReplicaInput(state: ModelState): number {
    return this.desiredReplicas ?? state.replicas;
  }

  stepReplicas(delta: number, state: ModelState): void {
    const max = this.maxCopies(state);
    const current = this.desiredReplicas ?? state.replicas;
    const next = Math.min(
      max,
      Math.max(1, (Number.isFinite(current) ? Math.trunc(current) : state.replicas) + delta),
    );
    this.desiredReplicas = next === state.replicas ? null : next;
  }

  private copyTimer?: ReturnType<typeof setTimeout>;

  async copyOverviewText(value: string, field: "endpoint" | "image"): Promise<void> {
    if (!value) return;
    const feedback = { field, message: await this.copyText(value) };
    if (this.destroyRef.destroyed) return;
    clearTimeout(this.copyTimer);
    this.overviewCopy.set(feedback);
    this.copyTimer = setTimeout(() => {
      this.overviewCopy.set(null);
    }, 2000);
  }

  async updateModelState(action: "interactive" | "replicas" | "restart"): Promise<void> {
    const instanceId = this.instanceId();
    const current = this.deploymentModelState();
    if (
      !instanceId ||
      !this.managedModelState() ||
      this.modelStateSaving() ||
      !this.canWriteInstances() ||
      current?.capacity_owner !== "manual"
    ) {
      return;
    }

    const request = this.modelStateRequest(action, instanceId, current);
    if (!request) return;

    this.modelStateError.set("");
    const revision = ++this.modelStateRevision;
    this.modelStateSaving.set(true);
    try {
      const state = await firstValueFrom(request);
      if (revision !== this.modelStateRevision) return;
      this.deploymentModelState.set(state);
      this.modelStateReadError.set("");
      this.desiredReplicas = null;
      this.refreshAfterAccessChange();
    } catch (error) {
      if (revision !== this.modelStateRevision) return;
      this.deploymentModelState.set(null);
      this.modelStateError.set(
        mapApiErrorMessage(error, "Unable to update deployment model state."),
      );
    } finally {
      if (revision === this.modelStateRevision) {
        this.modelStateSaving.set(false);
        void this.refreshModelState();
      }
    }
  }

  private modelStateRequest(
    action: "interactive" | "replicas" | "restart",
    instanceId: string,
    state: ModelState,
  ) {
    switch (action) {
      case "restart":
        if (
          !state.rollout_complete ||
          state.pending_replicas ||
          !window.confirm(
            "Restart this Triton deployment? Inference may be interrupted and manually loaded models may change.",
          )
        )
          return;
        return this.podsApi.restartInstanceModelStateApiInstancesInstanceIdModelStateRestartPost(
          instanceId,
        );
      case "interactive":
        if (!state.can_restore) return;
        return this.podsApi.restoreInstanceModelStateApiInstancesInstanceIdModelStateInteractivePost(
          instanceId,
        );
      case "replicas":
        if (!this.validReplicaChange(state)) return;
        return this.podsApi.scaleInstanceModelStateApiInstancesInstanceIdModelStateReplicasPut(
          { replicas: this.desiredReplicas, expected_generation: state.generation },
          instanceId,
        );
    }
  }

  readonly metadataJson = computed(() => {
    const metadata = this.instance()?.serverMetadata;
    if (!metadata) {
      return "{}";
    }
    return JSON.stringify(metadata, null, 2);
  });
  readonly metadataSummary = computed(() => {
    const metadata = this.instance()?.serverMetadata ?? {};
    const serverName = this.readMetadataString(metadata, "name");
    const version = this.readMetadataString(metadata, "version");
    const extensions = this.readMetadataStringArray(metadata, "extensions");

    return {
      serverName: serverName || "Unavailable",
      version: version || "Unavailable",
      extensions,
    };
  });
  readonly runtimeEnvironmentLabel = computed(() => {
    const instance = this.instance();
    if (!instance) {
      return "";
    }
    if (instance.isSelfDeployed) {
      return `Kubernetes self-deployed (${instance.deploymentNamespace || "namespace pending"})`;
    }
    return this.resolveRuntimeEnvironment(instance.url, instance.serverMetadata);
  });
  readonly deploymentInProgress = computed(() => {
    const instance = this.instance();
    return !!instance && isSelfDeployedStarting(instance);
  });

  readonly canScaleEndpoint = computed(() => {
    const target = this.production?.target();
    return (
      !!target?.token &&
      target.writable &&
      !target.governed &&
      (!!target.applied || !!target.can_stop) &&
      ["Ready", "Degraded", "Failed"].includes(target.phase) &&
      this.auth.canWriteInstances() &&
      !this.loadError()
    );
  });
  readonly canManageEndpoint = computed(() => {
    const target = this.production?.target();
    return !!target?.token && !target.governed && this.auth.isAdmin() && !this.loadError();
  });
  readonly header = computed(() => {
    const t = this.production?.target();
    if (t)
      return {
        name: t.name,
        status: t.phase,
        tone: t.phase === "Ready" ? "ok" : t.phase === "Failed" ? "down" : "warn",
      };
    const i = this.instance();
    return (
      i && {
        name: i.name,
        status: i.status,
        tone: i.status === "healthy" ? "ok" : i.status === "warning" ? "warn" : "down",
      }
    );
  });
  constructor() {
    this.destroyRef.onDestroy(() => clearTimeout(this.copyTimer));
    if (this.production) {
      const production = this.production;
      interval(this.pollingIntervalMs)
        .pipe(takeUntilDestroyed())
        .subscribe(() => {
          if (
            !document.hidden &&
            this.selectedDetailTabIndex() === this.tabs.overview &&
            production.monitor()
          )
            this.overviewPods.reload();
        });
      effect(() => {
        if (
          production.target() &&
          !production.monitor() &&
          this.selectedDetailTabIndex() === this.tabs.logs
        ) {
          this.selectedDetailTabIndex.set(this.tabs.overview);
        }
      });
      return;
    }
    effect(() => {
      if (this.managedModelState()) void this.refreshModelState();
    });
    effect(() => {
      if (this.selectedDetailTabIndex() === this.settingsIndex() && this.canEditInstanceS3()) {
        void this.loadS3Profiles();
      }
    });
    this.openLogsOnce =
      !!this.router.getCurrentNavigation()?.extras.state?.["openLogsOnce"] ||
      !!window.history.state?.["openLogsOnce"];
    if (this.openLogsOnce) {
      this.clearOpenLogsOnceState();
    }

    this.actions$
      .pipe(ofType(s3ConfigSaveSucceeded, s3ConfigDisableSucceeded), takeUntilDestroyed())
      .subscribe(() => {
        this.showS3Dialog.set(false);
        this.s3Prefix = "";
      });
    this.actions$
      .pipe(ofType(tritonConnectionSaveSucceeded), takeUntilDestroyed())
      .subscribe(() => {
        this.showTritonDialog.set(false);
        this.tritonEndpoint = "";
        this.tritonVerifySsl = false;
        this.tritonCaCertificate = "";
      });
  }

  private tabKeys() {
    const keys = ["overview"];
    if (!this.production) {
      keys.push("inference");
      if (this.showPerf()) keys.push("perf");
    }
    return [...keys, "logs", "metrics", "settings"];
  }

  ngOnInit(): void {
    const requested = this.route.snapshot.queryParamMap.get("tab");
    if (
      requested &&
      (requested !== "inference" || this.installation.allows("interactive_inference"))
    ) {
      this.selectedDetailTabIndex.set(Math.max(0, this.tabKeys().indexOf(requested)));
    }
    if (this.production) return;
    this.route.paramMap
      .pipe(
        map((params) => params.get("id")),
        distinctUntilChanged(),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe((id) => {
        if (id !== this.instanceId()) {
          this.instanceId.set(id);
          this.desiredReplicas = null;
          this.deploymentModelState.set(null);
          this.modelStateRevision++;
          this.modelStateSaving.set(false);
          this.modelStateError.set("");
          this.modelStateReadError.set("");
        }
        if (!id || !/^[0-9]+$/.test(id)) return;
        this.loadRequested.set(true);
        this.store.dispatch(instanceDetailPageOpened({ instanceId: id }));
        if (this.openLogsOnce || this.route.snapshot.queryParamMap.get("tab") === "logs") {
          this.openPodLogs("");
          this.openLogsOnce = false;
        }
      });
    this.startRuntimePolling();
  }

  refreshAfterAccessChange(): void {
    const instance = this.instance();
    if (instance) this.store.dispatch(instanceDetailRefreshRequested({ instanceId: instance.id }));
  }

  saveS3Config(): void {
    const instance = this.instance();
    if (!instance || !this.canEditInstanceS3() || !this.canSaveS3Config()) {
      return;
    }

    const payload: UpdateInstanceS3Request = this.canWriteInstances()
      ? {
          enabled: true,
          s3_profile_id: Number(this.selectedS3ProfileId),
          prefix: this.s3Prefix.trim(),
        }
      : {
          enabled: true,
          s3_profile_id: Number(this.selectedS3ProfileId),
        };

    this.store.dispatch(s3ConfigSaveRequested({ instanceId: instance.id, payload }));
  }

  openS3Dialog(): void {
    const instance = this.instance();
    if (!instance || !this.canEditInstanceS3()) {
      return;
    }
    this.s3Prefix = instance.s3.prefix;
    this.selectedS3ProfileId = "";
    void this.loadS3Profiles();
    this.showS3Dialog.set(true);
  }

  closeS3Dialog(): void {
    this.showS3Dialog.set(false);
  }

  onDialogBackdropPointerDown(event: PointerEvent): void {
    this.dialogPointerStartedOnBackdrop = event.target === event.currentTarget;
  }

  closeS3DialogFromBackdrop(event: MouseEvent): void {
    if (this.shouldCloseFromBackdrop(event)) {
      this.closeS3Dialog();
    }
  }

  openTritonDialog(): void {
    const instance = this.instance();
    if (!instance || instance.isSelfDeployed || !this.canWriteInstances()) {
      return;
    }
    this.tritonEndpoint = instance.url;
    this.metricsEndpoint = instance.metricsUrl;
    this.tritonVerifySsl = instance.tritonVerifySsl;
    this.tritonCaCertificate = instance.tritonCaCertificate;
    this.showTritonDialog.set(true);
  }

  closeTritonDialog(): void {
    this.showTritonDialog.set(false);
  }

  closeTritonDialogFromBackdrop(event: MouseEvent): void {
    if (this.shouldCloseFromBackdrop(event)) {
      this.closeTritonDialog();
    }
  }

  saveTritonConnection(): void {
    const instance = this.instance();
    if (!instance || instance.isSelfDeployed || !this.canWriteInstances()) {
      return;
    }

    const payload: UpdateTritonInstanceRequest = {
      url: this.tritonEndpoint.trim(),
      verify_ssl: this.tritonVerifySsl,
      ca_certificate: this.tritonVerifySsl ? this.tritonCaCertificate.trim() : "",
      metrics_url: this.metricsEndpoint.trim() || undefined,
    };

    this.store.dispatch(tritonConnectionSaveRequested({ instanceId: instance.id, payload }));
  }

  onTritonCertificateFileSelected(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = () => {
      this.tritonCaCertificate = `${reader.result ?? ""}`;
      input.value = "";
    };
    reader.readAsText(file);
  }

  disableS3Config(): void {
    const instance = this.instance();
    if (!instance || !this.canWriteInstances()) {
      return;
    }
    if (!window.confirm("Remove this instance’s S3 connection? Files in the bucket will be kept."))
      return;
    this.store.dispatch(
      s3ConfigDisableRequested({ instanceId: instance.id, currentS3: instance.s3 }),
    );
  }

  onDetailTabChanged(event: MatTabChangeEvent): void {
    this.selectedDetailTabIndex.set(event.index);
    const tab = event.index ? this.tabKeys()[event.index] : null;
    if (tab !== this.route.snapshot.queryParamMap.get("tab")) {
      void this.router.navigate([], {
        queryParams: { tab },
        queryParamsHandling: "merge",
        replaceUrl: true,
      });
    }
  }

  toggleMetadataView(): void {
    this.showRawMetadata.update((value) => !value);
  }

  async copyBaseUrl(url: string): Promise<void> {
    if (!url) {
      return;
    }

    this.copyBaseUrlMessage = await this.copyText(url);
  }

  private async copyText(value: string): Promise<string> {
    try {
      await navigator.clipboard.writeText(value);
      return "Copied";
    } catch {
      return "Copy failed";
    }
  }

  async toggleModelConfig(modelName: string, version: string): Promise<void> {
    const key = this.getModelConfigKey(modelName, version);
    const isOpen = !!this.openModelConfigs()[key];

    if (isOpen) {
      this.openModelConfigs.update((state) => ({ ...state, [key]: false }));
      return;
    }

    this.openModelConfigs.update((state) => ({ ...state, [key]: true }));

    if (this.modelConfigJson()[key] || this.modelConfigLoading()[key]) {
      return;
    }

    if (!version.trim()) {
      this.modelConfigError.update((state) => ({
        ...state,
        [key]: "No version available for this model.",
      }));
      return;
    }

    this.modelConfigLoading.update((state) => ({ ...state, [key]: true }));
    this.modelConfigError.update((state) => ({ ...state, [key]: "" }));

    try {
      const config = await firstValueFrom(
        this.instancesApi.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet(
          this.instanceId(),
          modelName,
          version,
        ),
      );
      this.modelConfigJson.update((state) => ({
        ...state,
        [key]: JSON.stringify(config, null, 2),
      }));
    } catch {
      this.modelConfigError.update((state) => ({
        ...state,
        [key]: "Failed to load model config.",
      }));
    } finally {
      this.modelConfigLoading.update((state) => ({ ...state, [key]: false }));
    }
  }

  isModelConfigOpen(modelName: string, version: string): boolean {
    return !!this.openModelConfigs()[this.getModelConfigKey(modelName, version)];
  }

  getModelConfigContent(modelName: string, version: string): string {
    return this.modelConfigJson()[this.getModelConfigKey(modelName, version)] ?? "";
  }

  getModelConfigError(modelName: string, version: string): string {
    return this.modelConfigError()[this.getModelConfigKey(modelName, version)] ?? "";
  }

  isModelConfigLoading(modelName: string, version: string): boolean {
    return !!this.modelConfigLoading()[this.getModelConfigKey(modelName, version)];
  }

  async loadModel(modelName: string, version: string): Promise<void> {
    await this.runModelAction("load", modelName, version);
  }

  async unloadModel(modelName: string, version: string): Promise<void> {
    await this.runModelAction("unload", modelName, version);
  }

  isModelActionLoading(modelName: string, version: string, action: "load" | "unload"): boolean {
    return !!this.modelActionLoading()[this.getModelActionKey(modelName, version, action)];
  }

  loadModelLabel(modelName: string, version: string, state: string): string {
    return this.isModelActionLoading(modelName, version, "load")
      ? "Loading..."
      : this.isReadyModel(state)
        ? "Reload"
        : "Load";
  }

  unloadModelLabel(modelName: string, version: string): string {
    return this.isModelActionLoading(modelName, version, "unload") ? "Unloading..." : "Unload";
  }

  getModelActionMessage(modelName: string, version: string): string {
    return this.modelActionMessage()[this.getModelConfigKey(modelName, version)] ?? "";
  }

  getModelActionError(modelName: string, version: string): string {
    return this.modelActionError()[this.getModelConfigKey(modelName, version)] ?? "";
  }

  hasS3Connection(instance: Instance): boolean {
    return Boolean(
      instance.s3.enabled ||
      (instance.s3.endpoint ?? "").trim() ||
      (instance.s3.bucket ?? "").trim() ||
      (instance.s3.accessKey ?? "").trim() ||
      instance.s3.secretConfigured,
    );
  }

  canSaveS3Config(): boolean {
    return this.s3Profiles().some((p) => String(p.id) === this.selectedS3ProfileId);
  }

  private getModelConfigKey(modelName: string, version: string): string {
    return `${modelName}|${version}`;
  }

  private shouldCloseFromBackdrop(event: MouseEvent): boolean {
    const shouldClose = this.dialogPointerStartedOnBackdrop && event.target === event.currentTarget;
    this.dialogPointerStartedOnBackdrop = false;
    return shouldClose;
  }

  private clearOpenLogsOnceState(): void {
    const state = { ...window.history.state };
    delete state["openLogsOnce"];
    window.history.replaceState(state, document.title, window.location.href);
  }

  private getModelActionKey(modelName: string, version: string, action: "load" | "unload"): string {
    return `${this.getModelConfigKey(modelName, version)}|${action}`;
  }

  private startRuntimePolling(): void {
    interval(this.pollingIntervalMs)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => {
        const instanceId = this.instanceId();
        const tab = this.selectedDetailTabIndex();
        if (!this.hasValidInstanceId() || !instanceId || document.hidden) return;
        if (this.loadError()) {
          const status = this.loadErrorStatus();
          if (status && status < 500 && status !== 408 && status !== 429) return;
          if (!this.instance()) {
            this.store.dispatch(instanceDetailPageOpened({ instanceId }));
            return;
          }
        } else if (tab !== this.tabs.overview && tab !== this.tabs.infrastructure) return;
        this.store.dispatch(instanceDetailRefreshRequested({ instanceId }));
        if (this.endpointResource.status() === "error") this.endpointResource.reload();
        if (!this.modelStateSaving()) void this.refreshModelState();
      });
  }

  private async runModelAction(
    action: "load" | "unload",
    modelName: string,
    version: string,
  ): Promise<void> {
    const instanceId = this.instanceId();
    if (!instanceId || !this.canControlModels()) {
      return;
    }

    const actionKey = this.getModelActionKey(modelName, version, action);
    const modelKey = this.getModelConfigKey(modelName, version);

    this.modelActionLoading.update((state) => ({ ...state, [actionKey]: true }));
    this.modelActionMessage.update((state) => ({ ...state, [modelKey]: "" }));
    this.modelActionError.update((state) => ({ ...state, [modelKey]: "" }));

    try {
      if (action === "load") {
        await firstValueFrom(
          this.instancesApi.loadInstanceModelApiInstancesInstanceIdModelsModelNameLoadPost(
            instanceId,
            modelName,
          ),
        );
        this.modelActionMessage.update((state) => ({
          ...state,
          [modelKey]: "Model load requested.",
        }));
      } else {
        await firstValueFrom(
          this.instancesApi.unloadInstanceModelApiInstancesInstanceIdModelsModelNameUnloadPost(
            instanceId,
            modelName,
          ),
        );
        this.modelActionMessage.update((state) => ({
          ...state,
          [modelKey]: "Model unload requested.",
        }));
      }

      this.store.dispatch(instanceDetailRefreshRequested({ instanceId }));
    } catch (error) {
      this.modelActionError.update((state) => ({
        ...state,
        [modelKey]: this.buildModelActionErrorMessage(error),
      }));
    } finally {
      this.modelActionLoading.update((state) => ({ ...state, [actionKey]: false }));
    }
  }

  private buildModelActionErrorMessage(error: unknown): string {
    const detail = mapApiErrorMessage(error, "Failed to update model state.");
    const explicitModeError = "explicit model load / unload is not allowed if polling is enabled";
    if (detail.toLowerCase().includes(explicitModeError)) {
      return `${detail} This is only available if models are loaded in explicit mode in Triton.`;
    }
    return detail;
  }

  modelStateTone(state: string): "ok" | "warn" | "down" | "neutral" {
    const value = (state ?? "").trim().toUpperCase();
    if (value === "READY") {
      return "ok";
    }
    if (value === "LOADING" || value === "UNLOADING") {
      return "warn";
    }
    if (value === "UNAVAILABLE" || value === "FAILED") {
      return "down";
    }
    return "neutral";
  }

  modelStateLabel(state: string): string {
    const value = (state ?? "").trim().toUpperCase();
    if (!value) {
      return "Unknown";
    }
    return value.charAt(0) + value.slice(1).toLowerCase();
  }

  readonly readyForRequests = computed(() => instanceReady(this.instance()));

  canInferModel(state: string, version: string): boolean {
    if (!this.installation.allows("interactive_inference")) return false;
    return inferenceReady(this.instance(), state, version);
  }

  private isReadyModel(state: string): boolean {
    const normalizedState = (state ?? "").trim().toUpperCase();
    return normalizedState === "READY" || normalizedState === "ACTIVE";
  }

  canOpenProfile(_modelName: string, _state: string, version: string): boolean {
    if (!this.installation.allows("development_jobs")) return false;
    return !!version.trim();
  }

  canUnloadModel(state: string): boolean {
    const normalizedState = (state ?? "").trim().toUpperCase();
    return normalizedState !== "UNAVAILABLE";
  }

  canShowModelConfig(state: string): boolean {
    const normalizedState = (state ?? "").trim().toUpperCase();
    return normalizedState !== "UNAVAILABLE";
  }

  private readMetadataString(metadata: Record<string, unknown>, key: string): string {
    const value = metadata[key];
    return typeof value === "string" ? value : "";
  }

  private readMetadataStringArray(metadata: Record<string, unknown>, key: string): string[] {
    const value = metadata[key];
    if (!Array.isArray(value)) {
      return [];
    }
    return value.filter(
      (entry): entry is string => typeof entry === "string" && entry.trim().length > 0,
    );
  }

  private resolveRuntimeEnvironment(url: string, metadata: Record<string, unknown> | null): string {
    const platform = this.readMetadataString(metadata ?? {}, "platform");
    if (platform) {
      return platform;
    }

    try {
      const parsed = new URL(url);
      const host = parsed.hostname.toLowerCase();
      if (host === "localhost" || host === "127.0.0.1") {
        return "Local runtime";
      }
      return `Runtime on ${parsed.hostname}`;
    } catch {
      return "Connected runtime";
    }
  }
}
