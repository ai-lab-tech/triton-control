import { selectInferRequestLatencyMs } from "../../../state/instances-infer/instances-infer.selectors";
import { InstallationService } from "../../../shared/installation/installation.service";
/* eslint-disable @typescript-eslint/no-explicit-any */
import { HttpClient, HttpErrorResponse } from "@angular/common/http";
import { provideHttpClientTesting } from "@angular/common/http/testing";
import { fakeAsync, flushMicrotasks, TestBed, tick } from "@angular/core/testing";
import { ActivatedRoute, convertToParamMap } from "@angular/router";
import { of, throwError, EMPTY, Subject, BehaviorSubject } from "rxjs";
import { MockStore, provideMockStore } from "@ngrx/store/testing";
import { provideMockActions } from "@ngrx/effects/testing";
import { AuthStore } from "../../../shared/auth/auth.store";
import {
  DeploymentAccessResponse,
  DeploymentsService,
  InstancesService,
  ModelState,
  PerfAnalyzersService,
  PodsService,
  UsersService,
} from "../../../api/generated/index";
import type { Instance } from "../instances.data";
import { InstanceDetailPageComponent } from "./instance-detail-page.component";
import {
  selectDetailInstance,
  selectDetailLoading,
  selectDetailError,
  selectDetailErrorStatus,
} from "../../../state/instances-detail/instances-detail.selectors";
import {
  instanceDetailPageOpened,
  instanceDetailRefreshRequested,
  s3ConfigSaveRequested,
  s3ConfigDisableRequested,
} from "../../../state/instances-detail/instances-detail.actions";

const MOCK_INSTANCE: Instance = {
  id: "7",
  name: "node-7",
  url: "http://localhost:8000",
  status: "healthy" as const,
  version: "1.0.0",
  region: "Unknown",
  models: 1,
  healthLive: true,
  healthReady: true,
  healthLastCheckedAt: "",
  healthError: "",
  tritonVerifySsl: true,
  tritonCaCertificate: "",
  metricsUrl: "",
  metricsLastCheckedAt: "",
  metricsError: "",
  deploymentRuntime: "",
  deploymentNamespace: "",
  deploymentName: "",
  deploymentServiceName: "",
  deploymentSecretName: "",
  deploymentImage: "",
  deploymentRepository: "",
  deploymentBackend: "",
  deploymentLog: "",
  isSelfDeployed: false,
  podStatuses: [],
  serverMetadata: { version: "1.0.0", platform: "linux" },
  qps: 0,
  assignedUsers: [],
  s3: {
    enabled: true,
    endpoint: "e",
    bucket: "b",
    region: "r",
    prefix: "p",
    accessKey: "ak",
    secretConfigured: true,
    useHttps: true,
    verifySsl: true,
    caCertificate: "",
  },
  modelFiles: [],
  repositoryModels: [],
};

const DECLARED_STATE: ModelState = {
  mode: "declared",
  capacity_owner: "manual",
  generation: 4,
  replicas: 1,
  release_digest: "sha256:" + "a".repeat(64),
  rollout_complete: true,
  interactive_allowed: false,
  can_declare: false,
  can_restore: true,
  can_scale_above_one: true,
};

describe("InstanceDetailPageComponent", () => {
  let routeParams: BehaviorSubject<ReturnType<typeof convertToParamMap>>;
  let instancesApiMock: jasmine.SpyObj<InstancesService>;
  let podsApiMock: jasmine.SpyObj<PodsService>;
  let deploymentsApiMock: jasmine.SpyObj<DeploymentsService>;
  let perfAnalyzersApiMock: jasmine.SpyObj<PerfAnalyzersService>;
  let usersApiMock: jasmine.SpyObj<UsersService>;
  let mockStore: MockStore;
  let authState: InstanceType<typeof AuthStore>;

  beforeEach(async () => {
    routeParams = new BehaviorSubject(convertToParamMap({ id: "7" }));
    instancesApiMock = jasmine.createSpyObj<InstancesService>("InstancesService", [
      "getInstanceApiInstancesInstanceIdGet",
      "getInstanceS3ApiInstancesInstanceIdS3Get",
      "updateInstanceS3ApiInstancesInstanceIdS3Put",
      "getInstanceModelsApiInstancesInstanceIdModelsGet",
      "getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet",
      "loadInstanceModelApiInstancesInstanceIdModelsModelNameLoadPost",
      "unloadInstanceModelApiInstancesInstanceIdModelsModelNameUnloadPost",
    ]);
    podsApiMock = jasmine.createSpyObj<PodsService>("PodsService", [
      "instanceModelStateApiInstancesInstanceIdModelStateGet",
      "scaleInstanceModelStateApiInstancesInstanceIdModelStateReplicasPut",
      "restartInstanceModelStateApiInstancesInstanceIdModelStateRestartPost",
    ]);
    podsApiMock.instanceModelStateApiInstancesInstanceIdModelStateGet.and.returnValue(
      of(DECLARED_STATE) as any,
    );
    usersApiMock = jasmine.createSpyObj<UsersService>("UsersService", ["listUsersApiAuthUsersGet"]);
    deploymentsApiMock = jasmine.createSpyObj<DeploymentsService>("DeploymentsService", [
      "getDeploymentAccessApiDeploymentsInstanceIdAccessGet",
      "getDeploymentLogsApiDeploymentsInstanceIdLogsGet",
      "deleteDeploymentApiDeploymentsInstanceIdDelete",
    ]);
    perfAnalyzersApiMock = jasmine.createSpyObj<PerfAnalyzersService>("PerfAnalyzersService", [
      "getModelPerfStatus",
    ]);

    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ backend: "onnxruntime" }) as any,
    );
    instancesApiMock.getInstanceModelsApiInstancesInstanceIdModelsGet.and.returnValue(
      of([] as any),
    );
    perfAnalyzersApiMock.getModelPerfStatus.and.returnValue(of({ installed: false } as any));
    usersApiMock.listUsersApiAuthUsersGet.and.returnValue(of([] as any));

    spyOn(navigator.clipboard, "writeText").and.resolveTo();

    await TestBed.configureTestingModule({
      imports: [InstanceDetailPageComponent],
      providers: [
        provideMockStore(),
        provideHttpClientTesting(),
        provideMockActions(() => EMPTY),
        {
          provide: ActivatedRoute,
          useValue: {
            paramMap: routeParams,
            snapshot: { paramMap: { get: () => "7" }, queryParamMap: { get: () => null } },
          },
        },
        { provide: InstancesService, useValue: instancesApiMock },
        { provide: PodsService, useValue: podsApiMock },
        { provide: DeploymentsService, useValue: deploymentsApiMock },
        { provide: PerfAnalyzersService, useValue: perfAnalyzersApiMock },
        { provide: UsersService, useValue: usersApiMock },
      ],
    }).compileComponents();
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: {
        serving_read: true,
        artifact_read: true,
        interactive_inference: true,
        development_tools: true,
        development_jobs: true,
        direct_deployment: true,
        model_write: true,
        artifact_write: true,
        trust_admin: true,
        credential_admin: true,
        identity_admin: true,
      },
    });

    mockStore = TestBed.inject(MockStore);
    authState = TestBed.inject(AuthStore);
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });
  });

  afterEach(() => {
    mockStore?.resetSelectors();
  });

  it("CreateComponent_TestBedInitialized_CreatesComponentInstance", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);

    // Act
    const component = fixture.componentInstance;

    // Assert
    expect(component).toBeTruthy();
  });

  it("renders serving details and preparation on the first render", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      repositoryModels: [
        { name: "iris", version: "2", state: "READY", reason: "" },
        { name: "iris", version: "1", state: "READY", reason: "" },
        { name: "other", version: "1", state: "UNAVAILABLE", reason: "" },
      ],
    } as any);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);

    // Act
    fixture.detectChanges();

    // Assert
    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector(".page-title")?.textContent).toContain("node-7");
    expect(page.querySelector(".detail-stats")).toBeNull();
    expect(page.querySelector('[role="tablist"]')?.textContent).toContain("Metrics");
    expect(page.querySelectorAll(".model-actions .infer-btn").length).toBe(3);
    expect(page.querySelector(".model-actions .infer-btn")?.textContent).toContain(
      "Test inference",
    );
    const inference = page.querySelector<HTMLButtonElement>(".model-actions .infer-btn");
    inference!.click();
    expect(fixture.componentInstance.inferenceSelection()).toEqual({ name: "iris", version: "2" });
    expect(fixture.componentInstance.selectedDetailTabIndex()).toBe(1);
    const shortcut = Array.from(page.querySelectorAll("a")).find((link) =>
      link.textContent.includes("Prepare for production"),
    );
    expect(shortcut?.getAttribute("href")).toBe("/preparation/handoffs/new?instance=7");
    expect(page.querySelector("app-experiment-preparation")).toBeNull();
    expect(page.querySelector('[role="tablist"]')?.textContent).toContain("Overview");
  });

  function renderStepper(replicas: number, pending: number | null, canScale = true) {
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    });
    podsApiMock.instanceModelStateApiInstancesInstanceIdModelStateGet.and.returnValue(
      of({
        ...DECLARED_STATE,
        replicas,
        cpu_request: "500m",
        memory_request: "2Gi",
        gpu_request: 0,
        can_scale_above_one: canScale,
      }) as any,
    );
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    flushMicrotasks();
    fixture.componentInstance.selectedDetailTabIndex.set(
      fixture.componentInstance.tabs.infrastructure,
    );
    fixture.detectChanges();
    tick(600);
    fixture.componentInstance.desiredReplicas = pending;
    fixture.detectChanges();
    return fixture;
  }

  it("previews resource totals before changing the number of copies", fakeAsync(() => {
    // Arrange
    const fixture = renderStepper(2, null);
    // Act
    fixture.componentInstance.desiredReplicas = 3;
    fixture.detectChanges();
    // Assert
    const summary = fixture.nativeElement.querySelector("app-resource-summary");
    expect(summary.textContent).toContain("Total for 3 copies");
    expect(summary.textContent).toContain("1.5");
    expect(summary.textContent).toContain("6 GiB");
    fixture.destroy();
  }));

  it("shows the pending count even when an earlier edit exists", fakeAsync(() => {
    // Arrange
    const fixture = renderStepper(1, 2);
    const component = fixture.componentInstance;
    // Act
    component.deploymentModelState.update((state) => ({ ...state!, pending_replicas: 3 }));
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelector("app-resource-summary").textContent).toContain(
      "Total for 3 copies",
    );
    fixture.destroy();
  }));

  it("steps from four to three and permits two when only two are ready", fakeAsync(() => {
    // Arrange
    const fixture = renderStepper(4, null, false);
    const component = fixture.componentInstance;
    const state = component.deploymentModelState()!;
    // Act
    fixture.nativeElement.querySelector('button[aria-label="Decrease number of copies"]').click();
    const first = component.desiredReplicas;
    component.stepReplicas(-1, state);
    // Assert
    expect(first).toBe(3);
    expect(component.desiredReplicas).toBe(2);
    expect(component.validReplicaChange(state)).toBeTrue();
    fixture.destroy();
  }));

  for (const [replicas, pending, canScale, direction] of [
    [1, null, true, "Decrease"],
    [1, 100, true, "Increase"],
    [2, null, false, "Increase"],
  ] as const) {
    it(`disables ${direction} at ${pending ?? replicas} with scaling ${canScale}`, fakeAsync(() => {
      // Arrange
      const fixture = renderStepper(replicas, pending, canScale);
      // Act
      const button = fixture.nativeElement.querySelector(
        `button[aria-label="${direction} number of copies"]`,
      );
      // Assert
      expect(button.disabled).toBeTrue();
      fixture.destroy();
    }));
  }

  for (const [replicas, pending, direction, expected, disabled] of [
    [99, null, "Increase", 100, true],
    [1, 2, "Decrease", null, true],
    [1, 1.5, "Increase", 2, false],
  ] as const) {
    it(`${direction} from ${pending ?? replicas} yields ${expected}`, fakeAsync(() => {
      // Arrange
      const fixture = renderStepper(replicas, pending);
      const button = fixture.nativeElement.querySelector(
        `button[aria-label="${direction} number of copies"]`,
      );
      // Act
      button.click();
      fixture.detectChanges();
      // Assert
      expect(fixture.componentInstance.desiredReplicas).toBe(expected);
      expect(button.disabled).toBe(disabled);
      fixture.destroy();
    }));
  }

  it("pauses model state polling while viewing settings", fakeAsync(() => {
    const fixture = renderStepper(1, 3);
    const component = fixture.componentInstance;
    component.selectedDetailTabIndex.set(component.settingsIndex());
    const read = podsApiMock.instanceModelStateApiInstancesInstanceIdModelStateGet;
    read.calls.reset();
    tick(10000);
    expect(read).not.toHaveBeenCalled();
    component.selectedDetailTabIndex.set(component.tabs.overview);
    tick(10000);
    expect(read).toHaveBeenCalledTimes(1);
    fixture.destroy();
  }));

  it("clears the replica edit when polling confirms its value", fakeAsync(() => {
    // Arrange
    const fixture = renderStepper(1, 3);
    podsApiMock.instanceModelStateApiInstancesInstanceIdModelStateGet.and.returnValue(
      of({ ...DECLARED_STATE, replicas: 3 }) as any,
    );
    // Act
    tick(10000);
    // Assert
    expect(fixture.componentInstance.desiredReplicas).toBeNull();
    fixture.destroy();
  }));

  const ingress = {
    access_mode: "ingress",
    url: "https://iris.example",
  } as DeploymentAccessResponse;
  for (const [label, result, summary, endpoint] of [
    ["pending", new Subject<DeploymentAccessResponse>(), "Loading…", "Loading endpoint settings"],
    [
      "failure",
      throwError(() => new Error("Unavailable")),
      "Unavailable",
      "Endpoint settings unavailable",
    ],
    ["ingress", of(ingress), "External", ingress.url],
  ] as const) {
    it(`shows ${label} endpoint access on initial overview`, fakeAsync(() => {
      // Arrange
      mockStore.overrideSelector(selectDetailInstance, { ...MOCK_INSTANCE, isSelfDeployed: true });
      deploymentsApiMock.getDeploymentAccessApiDeploymentsInstanceIdAccessGet.and.returnValue(
        result as any,
      );
      const fixture = TestBed.createComponent(InstanceDetailPageComponent);
      // Act
      fixture.detectChanges();
      flushMicrotasks();
      fixture.detectChanges();
      // Assert
      expect(fixture.nativeElement.querySelector(".endpoint-summary").textContent).toContain(
        endpoint,
      );
      fixture.componentInstance.selectedDetailTabIndex.set(fixture.componentInstance.tabs.metrics);
      fixture.detectChanges();
      tick(600);
      fixture.detectChanges();
      expect(fixture.nativeElement.querySelector(".detail-stats").textContent).toContain(summary);
      fixture.destroy();
    }));
  }

  it("recovers endpoint access on the overview after a failed request", fakeAsync(() => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, { ...MOCK_INSTANCE, isSelfDeployed: true });
    deploymentsApiMock.getDeploymentAccessApiDeploymentsInstanceIdAccessGet.and.returnValues(
      throwError(() => new Error("Unavailable")),
      of(ingress) as any,
    );
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    flushMicrotasks();
    // Act
    tick(10000);
    fixture.detectChanges();
    flushMicrotasks();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelector(".endpoint-summary").textContent).toContain(
      ingress.url,
    );
    expect(fixture.componentInstance.selectedDetailTabIndex()).toBe(0);
    fixture.destroy();
  }));

  it("shows replica readiness and model backend and routes endpoint changes to Settings", fakeAsync(() => {
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      usage: { desired_replicas: 2, cpu_millicores: 16, cpu_limit_millicores: 2000 },
      podStatuses: ["pod-a: Running (Ready)", "pod-b: Running (Not Ready)"],
      repositoryModels: [{ name: "iris", version: "1", state: "READY", reason: "" }],
    });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    flushMicrotasks();
    fixture.detectChanges();
    const overview = fixture.nativeElement.querySelector("app-instance-overview");
    expect(overview.textContent).toContain("1 / 2 ready");
    expect(overview.textContent).toContain("onnxruntime");
    expect(overview.textContent).not.toContain("Performance");
    overview.querySelector(".compact-card-btn").click();
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".networking-card")).toBeTruthy();
    expect(fixture.nativeElement.textContent).toContain("Model repository");
    expect(fixture.nativeElement.querySelector(".networking-card").textContent).toContain(
      "Edit connection",
    );
    expect(fixture.nativeElement.querySelector(".advanced-settings").open).toBeFalse();
    fixture.destroy();
  }));
  it("summarizes resources and models on Overview and keeps full statistics in Metrics", fakeAsync(() => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      resourceMetrics: [{ label: "CPU", value: "23 mCPU", description: "CPU usage" }],
      repositoryModels: [
        { name: "iris", version: "1", state: "READY", reason: "" },
        { name: "iris", version: "2", state: "UNAVAILABLE", reason: "" },
      ],
    });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    // Act
    fixture.detectChanges();
    const overview = fixture.nativeElement.querySelector("app-instance-overview");
    expect(overview.textContent).toContain("23 mCPU");
    expect(overview.querySelectorAll("tbody tr").length).toBe(2);
    expect(fixture.nativeElement.querySelector(".detail-stats")).toBeNull();
    const tabs = Array.from(
      fixture.nativeElement.querySelectorAll('[role="tab"]'),
    ) as HTMLElement[];
    expect(tabs.slice(0, 5).map((tab) => tab.textContent.trim())).toEqual([
      "Overview",
      "Inference",
      "Perf Analyzer",
      "Pods and Logs",
      "Metrics",
    ]);
    tabs.find((tab) => tab.textContent.trim() === "Metrics")!.click();
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();
    const summary = fixture.nativeElement.querySelector(".detail-stats").textContent;
    expect(summary).toContain("23 mCPU");
    expect(summary).toContain("1 / 1");
    expect(summary).not.toContain("All ready");
    expect(fixture.nativeElement.textContent).toContain("Inference");
    fixture.destroy();
  }));
  it("loads the current route's access and discards the previous endpoint request", fakeAsync(() => {
    // Arrange
    const selector = mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
    });
    const old = new Subject<DeploymentAccessResponse>();
    deploymentsApiMock.getDeploymentAccessApiDeploymentsInstanceIdAccessGet.and.returnValues(
      old as any,
      of(ingress) as any,
    );
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    flushMicrotasks();
    // Act
    routeParams.next(convertToParamMap({ id: "8" }));
    selector.setResult({ ...MOCK_INSTANCE, id: "8", isSelfDeployed: true });
    mockStore.refreshState();
    fixture.detectChanges();
    flushMicrotasks();
    old.next({ ...ingress, url: "https://old.example" });
    fixture.detectChanges();
    // Assert
    expect(
      deploymentsApiMock.getDeploymentAccessApiDeploymentsInstanceIdAccessGet.calls.allArgs(),
    ).toEqual([["7"], ["8"]]);
    expect(fixture.nativeElement.querySelector(".endpoint-summary").textContent).toContain(
      ingress.url,
    );
    fixture.destroy();
  }));

  it("disables inference for unavailable rows and shows the empty state", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      repositoryModels: [{ name: "iris", version: "1", state: "UNAVAILABLE", reason: "" }],
    });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    // Act
    expect(fixture.nativeElement.querySelector(".model-action-btn").disabled).toBeTrue();
    expect(fixture.componentInstance.inferenceSelection()).toBeNull();
  });

  it("omits the model shortcut when only a summary count is available", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      models: 2,
      repositoryModels: [],
    });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    // Act
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelector(".hero-actions").textContent).not.toContain(
      "View models",
    );
  });

  it("shows image-copy confirmation only beside the image", fakeAsync(() => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentImage: "example:latest",
    });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    // Act
    fixture.componentInstance.selectedDetailTabIndex.set(
      fixture.componentInstance.tabs.infrastructure,
    );
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();
    fixture.nativeElement.querySelector('[aria-label="Copy deployment image"]').click();
    flushMicrotasks();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelector(".spec-list [role=status]").textContent).toContain(
      "Copied",
    );
    expect(fixture.componentInstance.overviewCopy()?.field).toBe("image");
    fixture.destroy();
  }));

  it("removes endpoint copy confirmation after two seconds", fakeAsync(() => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const card = fixture.nativeElement.querySelector(".endpoint-summary");
    card.querySelector(".inline-copy-btn").click();
    flushMicrotasks();
    fixture.detectChanges();
    expect(card.querySelector("[role=status]").textContent).toContain("Copied");
    // Act
    tick(2000);
    fixture.detectChanges();
    // Assert
    expect(card.querySelector("[role=status]")).toBeNull();
    fixture.destroy();
  }));
  it("reports a failed URL copy beside the overview button", fakeAsync(() => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    (navigator.clipboard.writeText as jasmine.Spy).and.rejectWith(new Error("Denied"));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const card = fixture.nativeElement.querySelector(".endpoint-summary");

    // Act
    card.querySelector(".inline-copy-btn").click();
    flushMicrotasks();
    fixture.detectChanges();

    // Assert
    expect(card.querySelector('[role="status"]')?.textContent).toContain("Copy failed");
    expect(fixture.componentInstance.copyBaseUrlMessage).toBe("");
    tick(2000);
    fixture.destroy();
  }));

  it("keeps the managed connection read-only and links to S3 even with a ready model", fakeAsync(() => {
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
      repositoryModels: [{ name: "iris", version: "1", state: "READY", reason: "" }],
    });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    fixture.detectChanges();
    component.selectedDetailTabIndex.set(component.settingsIndex());
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();

    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector("app-deployment-access")).not.toBeNull();
    expect(page.querySelector(".networking-card")).toBeNull();
    expect(page.querySelector(".advanced-settings")?.textContent).toContain("Cluster URL");
    expect(page.querySelector(".repository-settings a")?.getAttribute("href")).toContain(
      "/instances/7/s3",
    );
    expect(page.querySelector(".repository-settings")?.textContent).toContain("s3://b/p/");
    expect(page.querySelector(".s3-tree")).toBeNull();
    component.openTritonDialog();
    expect(component.showTritonDialog()).toBeFalse();
    fixture.destroy();
  }));

  it("shows a matching profile only for an unambiguous repository", () => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    const profile = {
      id: 1,
      name: "test",
      access_key: "ak",
      bucket: "b",
      endpoint: "e",
      region: "r",
    };
    component.s3Profiles.set([profile]);
    expect(component.matchingS3Profile()?.name).toBe("test");
    component.s3Profiles.set([profile, { ...profile, id: 2 }]);
    expect(component.matchingS3Profile()).toBeNull();
  });

  it("summarizes repeated pod states without losing readiness information", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      podStatuses: [
        "pod-a: Failed (Not Ready)",
        "pod-b: Running (Ready)",
        "pod-c: Failed (Not Ready)",
        "pod-d: Running (Not Ready)",
      ],
    } as any);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);

    // Act
    const summary = fixture.componentInstance.podStateSummary();

    // Assert
    expect(fixture.componentInstance.currentPodStates()).toEqual([
      { label: "Running (Ready)", count: 1 },
      { label: "Running (Not Ready)", count: 1 },
    ]);
    expect(summary).toEqual([
      { label: "Failed (Not Ready)", count: 2 },
      { label: "Running (Ready)", count: 1 },
      { label: "Running (Not Ready)", count: 1 },
    ]);
  });

  it("preserves unfamiliar pod states and handles missing status data", () => {
    // Arrange
    const selector = mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      podStatuses: ["Unknown", "pod-a: Pending: scheduling"],
    } as any);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);

    // Act
    const summary = fixture.componentInstance.podStateSummary();
    selector.setResult(MOCK_INSTANCE as any);
    mockStore.refreshState();

    // Assert
    expect(summary).toEqual([
      { label: "Unknown", count: 1 },
      { label: "Pending: scheduling", count: 1 },
    ]);
    expect(fixture.componentInstance.podStateSummary()).toEqual([]);
  });

  it("opens the selected version from Overview and switches inference targets independently", fakeAsync(() => {
    mockStore.overrideSelector(selectInferRequestLatencyMs, null);
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      repositoryModels: [
        { name: "iris", version: "1", state: "READY", reason: "" },
        { name: "iris", version: "2", state: "READY", reason: "" },
        { name: "other", version: "3", state: "READY", reason: "" },
      ],
    });
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(of(MOCK_INSTANCE as any));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    const render = () => {
      fixture.detectChanges();
      tick(600);
      fixture.detectChanges();
      flushMicrotasks();
      fixture.detectChanges();
    };
    render();
    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('[role="tablist"]')?.textContent).not.toContain("Models");
    page
      .querySelectorAll<HTMLButtonElement>("tbody tr")[1]
      .querySelector<HTMLButtonElement>(".model-action-btn")!
      .click();
    render();
    expect(component.inferenceSelection()).toEqual({ name: "iris", version: "2" });
    expect(page.querySelectorAll(".model-selectors mat-select").length).toBe(2);
    expect(
      page.querySelector("app-instance-model-infer-page .endpoint-url")?.textContent,
    ).toContain("/iris/versions/2/infer");
    component.selectTarget("inference", "other");
    render();
    expect(
      page.querySelector("app-instance-model-infer-page .endpoint-url")?.textContent,
    ).toContain("/other/versions/3/infer");
    expect(component.profileSelection()).toEqual({ name: "iris", version: "1" });
    fixture.destroy();
  }));

  it("keeps the inference result listener mounted while inspecting another tab", fakeAsync(() => {
    mockStore.overrideSelector(selectInferRequestLatencyMs, null);
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      repositoryModels: [{ name: "iris", version: "1", state: "READY", reason: "" }],
    });
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(of(MOCK_INSTANCE as any));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    fixture.detectChanges();
    component.selectTarget("inference", "iris", "1");
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();
    const inference = fixture.nativeElement.querySelector("app-instance-model-infer-page");

    component.selectedDetailTabIndex.set(component.tabs.overview);
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();

    expect(inference).toBeTruthy();
    expect(fixture.nativeElement.querySelector("app-instance-model-infer-page")).toBe(inference);
    fixture.destroy();
  }));

  it("opens Perf Analyzer from the selected model and keeps its version across refreshes", fakeAsync(() => {
    const models = [
      { name: "iris", version: "1", state: "READY", reason: "" },
      { name: "other", version: "2", state: "READY", reason: "" },
      { name: "other", version: "3", state: "READY", reason: "" },
    ];
    const selector = mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      repositoryModels: models,
    });
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(of(MOCK_INSTANCE as any));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    const render = () => {
      fixture.detectChanges();
      tick(600);
      fixture.detectChanges();
      flushMicrotasks();
    };
    render();
    expect(component.profileSelection()).toEqual({ name: "iris", version: "1" });
    expect(perfAnalyzersApiMock.getModelPerfStatus).not.toHaveBeenCalled();

    const buttons = Array.from(
      fixture.nativeElement.querySelectorAll(".model-action-btn"),
    ) as HTMLButtonElement[];
    buttons.filter((b) => b.textContent.includes("Perf Analyzer"))[2].click();
    render();
    expect(perfAnalyzersApiMock.getModelPerfStatus).toHaveBeenCalledWith(7, "other", "3");
    expect(fixture.nativeElement.querySelectorAll(".model-selectors mat-select").length).toBe(2);
    selector.setResult({ ...MOCK_INSTANCE, repositoryModels: [...models] });
    mockStore.refreshState();
    render();
    expect(component.profileSelection()).toEqual({ name: "other", version: "3" });
    expect(perfAnalyzersApiMock.getModelPerfStatus).toHaveBeenCalledTimes(1);
    component.selectTarget("perf", "other", "2");
    render();
    expect(perfAnalyzersApiMock.getModelPerfStatus).toHaveBeenCalledWith(7, "other", "2");
    component.selectTarget("perf", "iris");
    render();
    expect(perfAnalyzersApiMock.getModelPerfStatus).toHaveBeenCalledWith(7, "iris", "1");
    fixture.destroy();
  }));

  it("shows a hint with no model versions and hides Perf Analyzer for viewers", fakeAsync(() => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const tabs = Array.from(
      fixture.nativeElement.querySelectorAll('[role="tab"]'),
    ) as HTMLElement[];
    tabs.find((tab) => tab.textContent.trim() === "Perf Analyzer")!.click();
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("No model versions available");
    expect(perfAnalyzersApiMock.getModelPerfStatus).not.toHaveBeenCalled();
    authState.setAuthenticatedUser({ name: "Viewer", role: "viewer", accessAllowed: true });
    fixture.detectChanges();
    tick(600);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).not.toContain("Perf Analyzer");
    expect(fixture.componentInstance.settingsIndex()).toBe(4);
    fixture.destroy();
  }));

  it("opens runtime logs for the exact selected pod UID", () => {
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.componentInstance.openPodLogs("pod-uid-123");
    expect(fixture.componentInstance.selectedPodUid()).toBe("pod-uid-123");
    expect(fixture.componentInstance.selectedDetailTabIndex()).toBe(3);
    expect(
      deploymentsApiMock.getDeploymentLogsApiDeploymentsInstanceIdLogsGet,
    ).not.toHaveBeenCalled();
  });

  it("NgOnInit_OpenLogsOnceNavigation_SelectsRuntimeLogs", fakeAsync(() => {
    // Arrange
    window.history.replaceState({ openLogsOnce: true }, "", window.location.href);
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentNamespace: "triton-minio",
      deploymentLog: "",
    } as any);
    mockStore.refreshState();
    deploymentsApiMock.getDeploymentLogsApiDeploymentsInstanceIdLogsGet.and.returnValue(
      of({ logs: "deployment output" } as any),
    );
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    component.ngOnInit();
    tick();

    // Assert
    expect(component.selectedDetailTabIndex()).toBe(3);
    expect(window.history.state.openLogsOnce).toBeUndefined();
    expect(
      deploymentsApiMock.getDeploymentLogsApiDeploymentsInstanceIdLogsGet,
    ).not.toHaveBeenCalled();

    window.history.replaceState({}, "", window.location.href);
  }));

  it("NgOnInit_ValidInstanceIdProvided_DispatchesPageOpenedAction", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");

    // Act
    component.ngOnInit();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(instanceDetailPageOpened({ instanceId: "7" }));
  });

  it("InitialRouteOpen_InstanceNotLoadedYet_ShowsLoadingInsteadOfNotFound", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, null);
    mockStore.overrideSelector(selectDetailLoading, false);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act + Assert
    expect(component.showInitialLoading()).toBeTrue();
    expect(component.showNotFound()).toBeFalse();
  });

  it("DeploymentInProgress_SelfDeployedPodStillPending_ReturnsTrue", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      status: "down",
      healthLive: false,
      healthReady: false,
      healthError: "Waiting for pod to become ready...",
      isSelfDeployed: true,
    } as any);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act + Assert
    expect(component.deploymentInProgress()).toBeTrue();
  });

  it("does not offer inference on ready versions while the instance is unhealthy", () => {
    const page = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    for (const health of [{ healthReady: false }, { healthLive: false }]) {
      mockStore.overrideSelector(selectDetailInstance, { ...MOCK_INSTANCE, ...health });
      mockStore.refreshState();
      expect(page.canInferModel("READY", "18")).toBeFalse();
      expect(page.inferenceModels().size).toBe(0);
    }
  });

  it("StatusAndModelHelpers_DifferentInputsProvided_ReturnExpectedValues", () => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act + Assert
    expect(component.canInferModel("READY", "1")).toBeTrue();
    expect(component.canUnloadModel("READY")).toBeTrue();
    expect(component.canShowModelConfig("READY")).toBeTrue();
    expect(component.canInferModel("READY", "")).toBeFalse();
    expect(component.canUnloadModel("UNAVAILABLE")).toBeFalse();
    expect(component.canShowModelConfig("UNAVAILABLE")).toBeFalse();
  });

  it("CopyBaseUrl_ClipboardAvailable_CopiesAndSetsMessage", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.copyBaseUrl("http://localhost:8000");

    // Assert
    expect(component.copyBaseUrlMessage).toBe("Copied");
  });

  it("ModelActionError_HttpDetailContainsExplicitMode_AddsGuidanceSuffix", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance as any;
    const error = new HttpErrorResponse({
      status: 400,
      error: { detail: "explicit model load / unload is not allowed if polling is enabled" },
    });

    // Act
    const detail = component.buildModelActionErrorMessage(error);

    // Assert
    expect(detail).toContain("explicit mode");
  });

  it("LoadRepositoryModels_InstanceIdValid_CallsModelsApi", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    instancesApiMock.getInstanceModelsApiInstancesInstanceIdModelsGet.and.returnValue(
      of([] as any),
    );

    // Act
    await component.toggleModelConfig("resnet", "1");

    // Assert
    expect(component.isModelConfigOpen("resnet", "1")).toBeTrue();
  });

  it("NgOnInit_InvalidInstanceId_DoesNotDispatch", async () => {
    // Arrange
    TestBed.resetTestingModule();
    await TestBed.configureTestingModule({
      imports: [InstanceDetailPageComponent],
      providers: [
        provideMockStore(),
        provideHttpClientTesting(),
        provideMockActions(() => EMPTY),
        {
          provide: ActivatedRoute,
          useValue: {
            paramMap: of(convertToParamMap({ id: "abc" })),
            snapshot: { paramMap: { get: () => "abc" }, queryParamMap: { get: () => null } },
          },
        },
        { provide: InstancesService, useValue: instancesApiMock },
        { provide: DeploymentsService, useValue: deploymentsApiMock },
        { provide: PerfAnalyzersService, useValue: perfAnalyzersApiMock },
        { provide: UsersService, useValue: usersApiMock },
      ],
    }).compileComponents();
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: {
        serving_read: true,
        artifact_read: true,
        interactive_inference: true,
        development_tools: true,
        development_jobs: true,
        direct_deployment: true,
        model_write: true,
        artifact_write: true,
        trust_admin: true,
        credential_admin: true,
        identity_admin: true,
      },
    });

    const localStore = TestBed.inject(MockStore);
    localStore.resetSelectors();
    spyOn(localStore, "dispatch");
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    component.ngOnInit();

    // Assert
    expect(localStore.dispatch).not.toHaveBeenCalled();
  });

  it("SaveS3Config_InstanceLoaded_DispatchesSaveAction", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE as any);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    component.s3Profiles.set([{ id: 3, name: "Admin profile" }]);
    component.selectedS3ProfileId = "3";
    spyOn(mockStore, "dispatch");

    // Act
    component.saveS3Config();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      jasmine.objectContaining({
        type: s3ConfigSaveRequested.type,
        payload: jasmine.objectContaining({ s3_profile_id: 3 }),
      }),
    );
  });

  it("OpenS3Dialog_ExistingConnection_PreservesRepositoryPrefix", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE as any);
    mockStore.refreshState();
    spyOn(TestBed.inject(HttpClient), "get").and.returnValue(of([]));
    const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    // Act
    component.openS3Dialog();
    // Assert
    expect(component.s3Prefix).toBe(MOCK_INSTANCE.s3.prefix);
    expect(component.showS3Dialog()).toBeTrue();
  });

  it("OpenS3Dialog_RequiresANewProfileSelection", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE as any);
    mockStore.refreshState();
    spyOn(TestBed.inject(HttpClient), "get").and.returnValue(of([]));
    const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    component.selectedS3ProfileId = "3";
    component.s3Profiles.set([{ id: 3, name: "old" }]);
    // Act
    component.openS3Dialog();
    // Assert
    expect(component.selectedS3ProfileId).toBe("");
    expect(component.canSaveS3Config()).toBeFalse();
  });

  it("SaveS3Config_BlankNewConnection_DoesNotDispatchSaveAction", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      s3: {
        enabled: false,
        endpoint: "",
        bucket: "",
        region: "",
        prefix: "",
        accessKey: "",
        secretConfigured: false,
      },
    } as any);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");

    // Act
    component.saveS3Config();

    // Assert
    expect(mockStore.dispatch).not.toHaveBeenCalled();
    expect(component.canSaveS3Config()).toBeFalse();
  });

  it("DialogBackdropClick_PointerStartedInsideDialog_DoesNotCloseS3Dialog", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    const backdrop = document.createElement("div");
    const dialog = document.createElement("div");
    component.showS3Dialog.set(true);

    // Act
    component.onDialogBackdropPointerDown({
      target: dialog,
      currentTarget: backdrop,
    } as unknown as PointerEvent);
    component.closeS3DialogFromBackdrop({
      target: backdrop,
      currentTarget: backdrop,
    } as unknown as MouseEvent);

    // Assert
    expect(component.showS3Dialog()).toBeTrue();
  });

  it("DialogBackdropClick_PointerStartedOnBackdrop_ClosesTritonDialog", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    const backdrop = document.createElement("div");
    component.showTritonDialog.set(true);

    // Act
    component.onDialogBackdropPointerDown({
      target: backdrop,
      currentTarget: backdrop,
    } as unknown as PointerEvent);
    component.closeTritonDialogFromBackdrop({
      target: backdrop,
      currentTarget: backdrop,
    } as unknown as MouseEvent);

    // Assert
    expect(component.showTritonDialog()).toBeFalse();
  });

  it("DisableS3Config_InstanceLoaded_DispatchesDisableAction", () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE as any);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");

    // Act
    spyOn(window, "confirm").and.returnValues(false, true);
    component.disableS3Config();
    expect(mockStore.dispatch).not.toHaveBeenCalled();
    component.disableS3Config();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      jasmine.objectContaining({ type: s3ConfigDisableRequested.type }),
    );
  });

  it("ToggleMetadataView_InvokedTwice_TogglesRawMetadataState", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    component.toggleMetadataView();
    component.toggleMetadataView();

    // Assert
    expect(component.showRawMetadata()).toBeFalse();
  });

  it("ToggleModelConfig_VersionMissing_SetsModelConfigError", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.toggleModelConfig("resnet", "");

    // Assert
    expect(component.getModelConfigError("resnet", "")).toContain("No version");
  });

  it("ToggleModelConfig_ApiSuccess_LoadsAndCachesConfigJson", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ max_batch_size: 8 } as any),
    );

    // Act
    await component.toggleModelConfig("resnet", "1");

    // Assert
    expect(component.isModelConfigOpen("resnet", "1")).toBeTrue();
    expect(component.getModelConfigContent("resnet", "1")).toContain("max_batch_size");
    expect(component.isModelConfigLoading("resnet", "1")).toBeFalse();
  });

  it("ToggleModelConfig_ApiFails_SetsModelConfigError", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      throwError(() => new Error("down")),
    );

    // Act
    await component.toggleModelConfig("resnet", "1");

    // Assert
    expect(component.getModelConfigError("resnet", "1")).toBe("Failed to load model config.");
  });

  it("LoadModel_ApiSucceeds_SetsSuccessActionMessage", async () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    } as any);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    component.deploymentModelState.set({
      ...DECLARED_STATE,
      mode: "interactive",
      interactive_allowed: true,
    });
    instancesApiMock.loadInstanceModelApiInstancesInstanceIdModelsModelNameLoadPost.and.returnValue(
      of({} as any),
    );

    // Act
    await component.loadModel("resnet", "1");

    // Assert
    expect(component.getModelActionMessage("resnet", "1")).toContain("load requested");
  });

  it("keeps the Settings tab selected during a transient polling failure", fakeAsync(() => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    const error = mockStore.overrideSelector(selectDetailError, "");
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    fixture.detectChanges();
    const settings = component.settingsIndex();
    component.selectedDetailTabIndex.set(settings);
    fixture.detectChanges();
    tick();

    error.setResult("Backend unavailable");
    mockStore.refreshState();
    fixture.detectChanges();
    tick();
    fixture.detectChanges();

    expect(component.settingsIndex()).toBe(settings);
    expect(component.selectedDetailTabIndex()).toBe(settings);
    expect(
      fixture.nativeElement.querySelector('[role="tab"][aria-selected="true"]').textContent,
    ).toContain("Settings");
    expect(component.canWriteInstances()).toBeFalse();
    fixture.destroy();
  }));

  it("shows the Triton endpoint even when S3 is configured", () => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    fixture.componentInstance.showTritonDialog.set(true);
    fixture.detectChanges();
    const summary = fixture.nativeElement.querySelector(".triton-dialog .connection-summary");
    expect(summary.querySelector("code").textContent).toBe(MOCK_INSTANCE.url);
    expect(summary.textContent).toContain("HTTP");
  });

  it("reconnects from Settings without replacing the last known instance", fakeAsync(() => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    mockStore.overrideSelector(selectDetailError, "Backend unavailable");
    mockStore.overrideSelector(selectDetailErrorStatus, 503);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const dispatch = spyOn(mockStore, "dispatch");
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.selectedDetailTabIndex.set(component.settingsIndex());
    expect(fixture.nativeElement.querySelector(".connection-notice")).toBeTruthy();
    expect(fixture.nativeElement.textContent).not.toContain("Back to list");
    tick(10000);
    expect(dispatch).toHaveBeenCalledWith(instanceDetailRefreshRequested({ instanceId: "7" }));
    fixture.destroy();
  }));

  it("blocks model commands on a managed deployment in declared mode", async () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    } as any);
    const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    component.deploymentModelState.set(DECLARED_STATE);

    // Act
    await component.loadModel("resnet", "1");

    // Assert
    expect(
      instancesApiMock.loadInstanceModelApiInstancesInstanceIdModelsModelNameLoadPost,
    ).not.toHaveBeenCalled();
    expect(component.canControlModels()).toBeFalse();
  });

  it("only requests a restart after confirmation", async () => {
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    } as any);
    const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    const restart =
      podsApiMock.restartInstanceModelStateApiInstancesInstanceIdModelStateRestartPost;
    restart.and.returnValue(of(DECLARED_STATE) as any);
    component.deploymentModelState.set(DECLARED_STATE);
    spyOn(window, "confirm").and.returnValues(false, true);

    await component.updateModelState("restart");
    expect(restart).not.toHaveBeenCalled();
    await component.updateModelState("restart");
    expect(restart).toHaveBeenCalledOnceWith("7");
  });

  it("sends the requested count through the generated replica endpoint", async () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    } as any);
    const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
    const accepted = { ...DECLARED_STATE, replicas: 3, rollout_complete: false };
    const scale = podsApiMock.scaleInstanceModelStateApiInstancesInstanceIdModelStateReplicasPut;
    scale.and.returnValue(of(accepted) as any);
    podsApiMock.instanceModelStateApiInstancesInstanceIdModelStateGet.and.returnValue(
      of(accepted) as any,
    );
    component.deploymentModelState.set(DECLARED_STATE);
    component.desiredReplicas = 3;

    // Act
    await component.updateModelState("replicas");

    // Assert
    expect(scale).toHaveBeenCalledOnceWith({ replicas: 3, expected_generation: 4 }, "7");
    expect(component.deploymentModelState()).toEqual(accepted);
    expect(component.desiredReplicas).toBeNull();
  });

  it("UnloadModel_ApiFails_SetsMappedActionError", async () => {
    // Arrange
    mockStore.overrideSelector(selectDetailInstance, {
      ...MOCK_INSTANCE,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    } as any);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    component.deploymentModelState.set({
      ...DECLARED_STATE,
      mode: "interactive",
      interactive_allowed: true,
    });
    instancesApiMock.unloadInstanceModelApiInstancesInstanceIdModelsModelNameUnloadPost.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 400, error: { detail: "cannot unload" } })),
    );

    // Act
    await component.unloadModel("resnet", "1");

    // Assert
    expect(component.getModelActionError("resnet", "1")).toBe("cannot unload");
  });

  it("S3Connection_InstanceWithoutS3Fields_ReturnsFalse", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    const instance = {
      s3: {
        enabled: false,
        endpoint: "",
        bucket: "",
        region: "",
        prefix: "",
        accessKey: "",
        secretConfigured: false,
      },
    } as any;

    // Act
    const hasConnection = component.hasS3Connection(instance);

    // Assert
    expect(hasConnection).toBeFalse();
  });

  it("S3Connection_InstanceWithOnlyDefaultRegion_ReturnsFalse", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    const instance = {
      s3: {
        enabled: false,
        endpoint: "",
        bucket: "",
        region: "us-east-1",
        prefix: "",
        accessKey: "",
        secretConfigured: false,
        caCertificate: "",
      },
    } as any;

    // Act
    const hasConnection = component.hasS3Connection(instance);

    // Assert
    expect(hasConnection).toBeFalse();
  });

  it("ModelStateHelpers_VariousStates_ReturnExpectedLabelsAndTones", () => {
    mockStore.overrideSelector(selectDetailInstance, MOCK_INSTANCE);
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    const readyTone = component.modelStateTone("READY");
    const loadingTone = component.modelStateTone("LOADING");
    const failedTone = component.modelStateTone("FAILED");
    const unknownLabel = component.modelStateLabel("");
    const activeInfer = component.canInferModel("ACTIVE", "1");
    const noVersionInfer = component.canInferModel("READY", "");
    const unloadUnavailable = component.canUnloadModel("UNAVAILABLE");
    const showUnavailable = component.canShowModelConfig("UNAVAILABLE");

    // Assert
    expect(readyTone).toBe("ok");
    expect(loadingTone).toBe("warn");
    expect(failedTone).toBe("down");
    expect(unknownLabel).toBe("Unknown");
    expect(activeInfer).toBeTrue();
    expect(noVersionInfer).toBeFalse();
    expect(unloadUnavailable).toBeFalse();
    expect(showUnavailable).toBeFalse();
  });

  it("ResolveRuntimeEnvironment_DifferentInputs_ReturnsExpectedRuntimeLabels", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance as any;

    // Act
    const fromPlatform = component.resolveRuntimeEnvironment("http://x:8000", { platform: "k8s" });
    const local = component.resolveRuntimeEnvironment("http://localhost:8000", null);
    const remote = component.resolveRuntimeEnvironment("https://triton.example.com", null);
    const invalid = component.resolveRuntimeEnvironment("not-a-url", null);

    // Assert
    expect(fromPlatform).toBe("k8s");
    expect(local).toBe("Local runtime");
    expect(remote).toContain("Runtime on");
    expect(invalid).toBe("Connected runtime");
  });

  it("CopyBaseUrl_EmptyUrlProvided_DoesNotChangeMessage", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    component.copyBaseUrlMessage = "unchanged";

    // Act
    await component.copyBaseUrl("");

    // Assert
    expect(component.copyBaseUrlMessage).toBe("unchanged");
  });

  it("CopyBaseUrl_ClipboardWriteFails_SetsCopyFailedMessage", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    (navigator.clipboard.writeText as jasmine.Spy).and.rejectWith(new Error("blocked"));

    // Act
    await component.copyBaseUrl("http://localhost:8000");

    // Assert
    expect(component.copyBaseUrlMessage).toBe("Copy failed");
  });

  it("OpenAndDisableS3_NoLoadedInstance_ReturnsWithoutMutating", () => {
    // Arrange
    mockStore.resetSelectors();
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    component.openS3Dialog();
    component.disableS3Config();

    // Assert
    expect(component.showS3Dialog()).toBeFalse();
  });

  it("SaveS3Config_NoLoadedInstance_ReturnsWithoutCallingApi", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.saveS3Config();

    // Assert
    expect(instancesApiMock.updateInstanceS3ApiInstancesInstanceIdS3Put).not.toHaveBeenCalled();
  });

  it("ToggleModelConfig_AlreadyOpen_TogglesClosedWithoutApiCall", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance;
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ name: "resnet" } as any),
    );
    await component.toggleModelConfig("resnet", "1");
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.calls.reset();

    // Act
    await component.toggleModelConfig("resnet", "1");

    // Assert
    expect(component.isModelConfigOpen("resnet", "1")).toBeFalse();
    expect(
      instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet,
    ).not.toHaveBeenCalled();
  });

  it("RunModelAction_NoInstanceIdConfigured_DoesNotCallApi", async () => {
    // Arrange
    TestBed.resetTestingModule();
    await TestBed.configureTestingModule({
      imports: [InstanceDetailPageComponent],
      providers: [
        provideMockStore(),
        provideHttpClientTesting(),
        provideMockActions(() => EMPTY),
        {
          provide: ActivatedRoute,
          useValue: {
            paramMap: of(convertToParamMap({})),
            snapshot: { paramMap: { get: () => null }, queryParamMap: { get: () => null } },
          },
        },
        { provide: InstancesService, useValue: instancesApiMock },
        { provide: DeploymentsService, useValue: deploymentsApiMock },
        { provide: UsersService, useValue: usersApiMock },
      ],
    }).compileComponents();
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: {
        serving_read: true,
        artifact_read: true,
        interactive_inference: true,
        development_tools: true,
        development_jobs: true,
        direct_deployment: true,
        model_write: true,
        artifact_write: true,
        trust_admin: true,
        credential_admin: true,
        identity_admin: true,
      },
    });

    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const component = fixture.componentInstance as any;

    // Act
    await component.runModelAction("load", "model-x", "1");

    // Assert
    expect(
      instancesApiMock.loadInstanceModelApiInstancesInstanceIdModelsModelNameLoadPost,
    ).not.toHaveBeenCalled();
  });
  for (const [status, notFound] of [
    [502, false],
    [404, true],
  ] as const) {
    it(`sets not-found to ${notFound} for status ${status}`, () => {
      // Arrange
      mockStore.overrideSelector(selectDetailInstance, null);
      mockStore.overrideSelector(selectDetailLoading, false);
      mockStore.overrideSelector(selectDetailError, "Backend request failed.");
      mockStore.overrideSelector(selectDetailErrorStatus, status);
      const component = TestBed.createComponent(InstanceDetailPageComponent).componentInstance;
      // Act
      component.loadRequested.set(true);
      // Assert
      expect(component.showNotFound()).toBe(notFound);
      expect(component.canWriteInstances()).toBeFalse();
    });
  }
});
