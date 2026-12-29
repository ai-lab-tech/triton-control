import { InstallationService } from "../../shared/installation/installation.service";
/* eslint-disable @typescript-eslint/no-explicit-any */
import { MatDialog } from "@angular/material/dialog";
import { TestBed } from "@angular/core/testing";
import { ActivatedRoute, NavigationEnd, Router } from "@angular/router";
import { of, Subject, throwError } from "rxjs";
import { MockStore, provideMockStore } from "@ngrx/store/testing";
import { InstancesPageComponent } from "./instances-page.component";
import { InstancesService, ModelImportService } from "../../api/generated/index";
import { AuthStore } from "../../shared/auth/auth.store";
import { selectInstances } from "../../state/instances-list/instances-list.selectors";
import {
  deleteInstanceRequested,
  instancesListRefreshRequested,
} from "../../state/instances-list/instances-list.actions";
import { dtoToInstance } from "../../state/instances.utils";

describe("InstancesPageComponent", () => {
  const events$ = new Subject<any>();
  const routerMock = {
    url: "/instances",
    events: events$.asObservable(),
    createUrlTree: () => null,
    serializeUrl: () => "/instances",
  };
  const instancesApiMock = jasmine.createSpyObj<InstancesService>("InstancesService", [
    "listInstancesApiInstancesGet",
    "createInstanceApiInstancesPost",
  ]);
  const targets = jasmine.createSpy("listServingTargets");
  let mockStore: MockStore;
  let authState: InstanceType<typeof AuthStore>;

  const pods = jasmine.createSpy("servingPods");

  it("refreshes governed container samples and clears stale metrics on failure", () => {
    const installation = TestBed.inject(InstallationService);
    const current = installation.snapshot()!;
    installation.snapshot.set({
      ...current,
      mode: "production",
      capabilities: { ...current.capabilities, direct_deployment: false },
    });
    const target = {
      name: "iris",
      namespace: "prod",
      governed: true,
      phase: "Ready",
      models: ["iris v1"],
      ready: 1,
      replicas: 1,
    };
    targets.and.callFake(() => of([target]));
    pods.and.returnValues(
      of({
        resource_usage: {
          cpu_millicores: 12,
          cpu_limit_millicores: 1000,
          memory_bytes: 1048576,
          gpu_allocated: false,
        },
      }),
      throwError(() => new Error("unavailable")),
    );
    mockStore.overrideSelector(selectInstances, []);
    const fixture = TestBed.createComponent(InstancesPageComponent);
    fixture.detectChanges();
    fixture.detectChanges();
    const card = fixture.nativeElement.querySelector("app-instance-card");
    expect(pods).toHaveBeenCalledWith("iris", 0);
    expect(card.textContent).toContain("12 mCPU / 1000 mCPU");
    expect(card.textContent).toContain("1 MiB");
    expect(card.textContent).toContain("No GPU allocated");
    expect(card.textContent).not.toContain("Delete");
    fixture.componentInstance.refresh();
    fixture.detectChanges();
    fixture.detectChanges();
    expect(card.textContent).not.toContain("12 mCPU");
    expect(card.textContent.match(/Unavailable/g)?.length).toBe(1);
  });

  it("shows failed serving targets even without a registered instance", () => {
    const installation = TestBed.inject(InstallationService);
    const current = installation.snapshot()!;
    installation.snapshot.set({
      ...current,
      mode: "production",
      capabilities: { ...current.capabilities, direct_deployment: false },
    });
    targets.and.returnValue(
      of([
        {
          name: "opt-125m-v1",
          namespace: "serve",
          ready: 0,
          replicas: 1,
          phase: "Failed",
          detail: "Triton failed to start.",
        },
      ]),
    );
    mockStore.overrideSelector(selectInstances, []);
    const fixture = TestBed.createComponent(InstancesPageComponent);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("opt-125m-v1");
    expect(fixture.nativeElement.textContent).toContain("Triton failed to start.");
    expect(fixture.nativeElement.textContent).not.toContain("Connect existing instance");
    const page = fixture.componentInstance;
    page.status = "down";
    expect(page.filteredTargets().length).toBe(1);
    page.query = "other";
    expect(page.filteredTargets()).toEqual([]);
  });

  beforeEach(async () => {
    instancesApiMock.listInstancesApiInstancesGet.and.returnValue(of([]) as any);
    instancesApiMock.createInstanceApiInstancesPost.and.returnValue(of({ id: 1 } as any) as any);
    await TestBed.configureTestingModule({
      imports: [InstancesPageComponent],
      providers: [
        provideMockStore(),
        {
          provide: ModelImportService,
          useValue: { listServingTargets: targets, servingPods: pods },
        },
        { provide: InstancesService, useValue: instancesApiMock },
        { provide: Router, useValue: routerMock },
        { provide: ActivatedRoute, useValue: {} },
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
  });

  it("CreateComponent_TestBedInitialized_CreatesComponentInstance", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);

    // Act
    const instance = fixture.componentInstance;

    // Assert
    expect(instance).toBeTruthy();
  });

  it("opens the connection dialog for members", () => {
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const open = spyOn(fixture.debugElement.injector.get(MatDialog), "open");
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });

    fixture.componentInstance.openNewInstanceDialog();

    expect(open).toHaveBeenCalled();
  });

  it("does not open the connection dialog for viewers", () => {
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const open = spyOn(fixture.debugElement.injector.get(MatDialog), "open");
    authState.setAuthenticatedUser({ name: "Viewer", role: "viewer", accessAllowed: true });

    fixture.componentInstance.openNewInstanceDialog();

    expect(open).not.toHaveBeenCalled();
  });

  it("keeps metric labels aligned and coverage inside a narrow card", () => {
    const row = dtoToInstance({
      id: 1,
      name: "iris",
      url: "http://iris",
      model_names: [],
      created_at: "",
      resource_usage: {
        cpu_millicores: 25,
        desired_replicas: 2,
        running_triton_containers: 1,
        cpu_samples: 1,
      },
    });
    mockStore.overrideSelector(selectInstances, [row]);
    const fixture = TestBed.createComponent(InstancesPageComponent);
    fixture.detectChanges();
    const grid: HTMLElement = fixture.nativeElement.querySelector(".instance-metrics");
    grid.style.width = "310px";
    const labels = grid.querySelectorAll(".metric-label");
    expect(labels[1].getBoundingClientRect().top).toBe(labels[0].getBoundingClientRect().top);
    const coverage = grid.querySelector(".metric-coverage")!;
    expect(coverage.getBoundingClientRect().top).toBeGreaterThanOrEqual(
      labels[1].getBoundingClientRect().bottom,
    );
    expect(grid.scrollWidth).toBeLessThanOrEqual(grid.clientWidth);
    fixture.destroy();
  });

  it("FilteredInstances_QueryAndStatusSet_ReturnsMatchingRows", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const component = fixture.componentInstance;

    mockStore.overrideSelector(selectInstances, [
      {
        id: "1",
        name: "Triton EU",
        url: "https://example.local",
        status: "healthy",
        version: "",
        region: "Europe",
        models: 2,
        healthLive: true,
        healthReady: true,
        healthLastCheckedAt: "",
        healthError: "",
        serverMetadata: null,
        qps: 0,
        assignedUsers: [],
        s3: {
          enabled: false,
          bucket: "",
          region: "",
          endpoint: "",
          prefix: "",
          accessKey: "",
          secretConfigured: false,
        },
        modelFiles: [],
        repositoryModels: [],
      },
      {
        id: "2",
        name: "Node US",
        url: "https://us.local",
        status: "down",
        version: "",
        region: "US",
        models: 1,
        healthLive: false,
        healthReady: false,
        healthLastCheckedAt: "",
        healthError: "",
        serverMetadata: null,
        qps: 0,
        assignedUsers: [],
        s3: {
          enabled: false,
          bucket: "",
          region: "",
          endpoint: "",
          prefix: "",
          accessKey: "",
          secretConfigured: false,
        },
        modelFiles: [],
        repositoryModels: [],
      },
    ] as any);
    mockStore.refreshState();

    component.query = "eu";
    component.status = "healthy";

    // Act
    const filtered = component.filteredInstances();

    // Assert
    expect(filtered.length).toBe(1);
    expect(filtered[0].id).toBe("1");
  });

  it("finds repository versions and registered model names without knowing the instance", () => {
    mockStore.overrideSelector(selectInstances, [
      dtoToInstance({
        id: "1",
        name: "node",
        model_names: ["encoder"],
        repository_models: [{ name: "iris", version: "17" }],
      } as any),
    ]);
    const page = TestBed.createComponent(InstancesPageComponent).componentInstance;
    for (const term of ["IRIS v17", "encoder"]) {
      page.query = term;
      expect(page.filteredInstances().length).toBe(1);
    }
    page.query = "iris v9";
    expect(page.filteredInstances()).toEqual([]);
  });
  it("DtoToInstance_ReadyLiveButNotReadyHealth_MapsWarningAndMetadataVersion", () => {
    // Act
    const mapped = dtoToInstance({
      id: 11,
      name: "node-11",
      url: "http://node11",
      model_names: ["m1"],
      health_live: true,
      health_ready: false,
      server_metadata: { version: "3.1.0" },
      s3: {
        enabled: true,
        bucket: "b",
        region: "r",
        endpoint: "e",
        prefix: "p",
        accessKey: "ak",
        secretConfigured: true,
      },
    } as any);

    // Assert
    expect(mapped.status).toBe("warning");
    expect(mapped.version).toBe("3.1.0");
    expect(mapped.models).toBe(1);
    expect(mapped.s3.enabled).toBeTrue();
  });

  it("DeploymentStarting_SelfDeployedPodStillPending_ReturnsTrue", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const component = fixture.componentInstance;

    // Act
    const starting = component.deploymentStarting({
      id: "3",
      name: "self-deployed",
      url: "http://self-deployed",
      status: "down",
      version: "",
      region: "Unknown",
      models: 0,
      healthLive: false,
      healthReady: false,
      healthLastCheckedAt: "",
      healthError: "Waiting for pod to become ready...",
      isSelfDeployed: true,
    } as any);

    // Assert
    expect(starting).toBeTrue();
  });

  it("Refresh_Called_DispatchesRefreshRequestedAction", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch").and.callThrough();

    // Act
    component.refresh();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(instancesListRefreshRequested());
  });

  it("DeleteInstance_AdminConfirms_DispatchesDeleteRequestedAction", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });
    spyOn(window, "confirm").and.returnValue(true);
    spyOn(mockStore, "dispatch");

    // Act
    component.deleteInstance("7", "node-7");

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      deleteInstanceRequested({ instanceId: "7", instanceName: "node-7", isSelfDeployed: false }),
    );
  });

  it("distinguishes removing a connection from deleting a deployment before confirmation", () => {
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });
    const page = TestBed.createComponent(InstancesPageComponent).componentInstance;
    const prompt = spyOn(window, "confirm").and.returnValue(false);
    const dispatch = spyOn(mockStore, "dispatch");
    page.deleteInstance("1", "east", false);
    expect(prompt.calls.mostRecent().args[0]).toContain('Disconnect instance "east"');
    page.deleteInstance("2", "west", true);
    expect(prompt.calls.mostRecent().args[0]).toContain('Delete deployment "west"');
    expect(dispatch).not.toHaveBeenCalled();
  });
  it("DeleteInstance_MemberRole_DoesNotDispatch", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });
    spyOn(window, "confirm");
    spyOn(mockStore, "dispatch");

    // Act
    component.deleteInstance("7", "node-7");

    // Assert
    expect(window.confirm).not.toHaveBeenCalled();
    expect(mockStore.dispatch).not.toHaveBeenCalled();
  });

  it("NgOnInit_NavigationEndOnInstancesRoute_ResetsQueryAndStatus", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstancesPageComponent);
    const component = fixture.componentInstance as any;
    spyOn(component, "refresh").and.callThrough();
    component.query = "x";
    component.status = "down";

    // Act
    await component.ngOnInit();
    events$.next(new NavigationEnd(1, "/instances", "/instances"));
    await Promise.resolve();

    // Assert
    expect(component.query).toBe("");
    expect(component.status).toBe("all");
  });
});
