import { provideMockStore } from "@ngrx/store/testing";
import { provideMockActions } from "@ngrx/effects/testing";
import { provideNoopAnimations } from "@angular/platform-browser/animations";
import { EMPTY, of, throwError, Subject } from "rxjs";
import { selectDetailInstance } from "../../state/instances-detail/instances-detail.selectors";
import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { ActivatedRoute, convertToParamMap, provideRouter } from "@angular/router";

import { AuthStore } from "../../shared/auth/auth.store";
import { ModelImportService, TargetStatus, UsersService } from "../../api/generated";
import { InstallationService } from "../../shared/installation/installation.service";
import { InstanceDetailPageComponent } from "./detail/instance-detail-page.component";

describe("Serving target details", () => {
  const base = "/api/models/targets/iris/";
  const governed = {
    name: "iris",
    phase: "Ready",
    governed: true,
    revision: 0,
    applied: 0,
    ready: 2,
    replicas: 2,
    endpoint: null,
    models: ["iris v1"],
    release_id: "iris-release",
  };
  const manage = jasmine.createSpy("manageServingTarget");
  const list = jasmine.createSpy("listServingTargets");
  const enable = () =>
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { serving_read: true },
      explanation: "",
    });
  beforeEach(() => {
    list.calls.reset();
    manage.calls.reset();
    TestBed.configureTestingModule({
      imports: [InstanceDetailPageComponent],
      providers: [
        provideHttpClient(),
        provideNoopAnimations(),
        provideMockStore({
          initialState: { instancesDetail: {} },
          selectors: [{ selector: selectDetailInstance, value: null }],
        }),
        provideMockActions(() => EMPTY),
        provideHttpClientTesting(),
        provideRouter([]),
        { provide: UsersService, useValue: { listUsersApiAuthUsersGet: () => of([]) } },
        {
          provide: ActivatedRoute,
          useValue: {
            snapshot: {
              data: { productionOnly: true },
              paramMap: convertToParamMap({ name: "iris" }),
              queryParamMap: convertToParamMap({}),
            },
            paramMap: of(convertToParamMap({ name: "iris" })),
          },
        },
        {
          provide: ModelImportService,
          useValue: {
            catalogApiModelsGet: () =>
              of({
                entries: [
                  {
                    target: "production",
                    digest: "new",
                    release: { spec: { models: [{ name: "iris", versions: ["2"] }] } },
                  },
                ],
              }),
            listServingTargets: list,
            manageServingTarget: manage,
          },
        },
      ],
    });
    enable();
  });

  it("waits for capabilities and a successful response before reporting a missing target", () => {
    TestBed.inject(InstallationService).snapshot.set(null);
    const response = new Subject<TargetStatus[]>();
    list.and.returnValue(response);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    expect(list).not.toHaveBeenCalled();
    expect(fixture.nativeElement.textContent).toContain("Loading instance");
    enable();
    fixture.detectChanges();
    expect(list).toHaveBeenCalledTimes(1);
    expect(fixture.componentInstance.showNotFound()).toBeFalse();
    response.next([]);
    response.complete();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Instance not found");
  });

  it("distinguishes ready copies from the lower target during scale-down", () => {
    list.and.returnValue(of([{ ...governed, phase: "Scaling", ready: 3, replicas: 1 }]));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const overview = fixture.nativeElement.querySelector("app-instance-overview");
    expect(overview.textContent).toContain("3 ready · Target 1 copy");
    expect(overview.textContent).not.toContain("3 / 1");
  });

  it("shows governed release and Service information while monitoring revision zero", async () => {
    list.and.returnValue(of([governed]));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(base + "0/pods").flush({ managed: true, pods: [] });
    await Promise.resolve();
    fixture.detectChanges();
    const page = fixture.nativeElement;
    expect(page.querySelector("app-instance-overview")).toBeTruthy();
    expect(page.querySelector("app-instance-overview").textContent).toContain("2 / 2 ready");
    expect(
      Array.from(page.querySelectorAll('[role="tab"]'), (tab) =>
        (tab as HTMLElement).textContent.trim(),
      ),
    ).toEqual(["Overview", "Pods and Logs", "Metrics", "Settings"]);
    expect(page.querySelector(".model-actions")).toBeNull();
    expect(fixture.nativeElement.querySelector(".detail-stats")).toBeNull();
    fixture.componentInstance.selectedDetailTabIndex.set(fixture.componentInstance.tabs.metrics);
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    http.expectOne(base + "0/pods").flush({ managed: true, pods: [] });
    await Promise.resolve();
    fixture.detectChanges();
    expect(page.textContent).toContain("2 / 2");
    expect(page.textContent).toContain("Kubernetes Service");
    expect(page.textContent).not.toMatch(
      /No active revision|Unavailable|No active serving endpoint|Latest revision/,
    );
    fixture.componentInstance.selectedDetailTabIndex.set(fixture.componentInstance.settingsIndex());
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    expect(page.textContent).toContain("Deployment details");
    expect(page.textContent).toContain("iris-release");
    expect(page.textContent).not.toContain("Revision 0");
    http.verify();
  });

  it("tracks replica readiness instead of treating revision zero as healthy", () => {
    list.and.returnValue(of([{ ...governed, ready: 0, replicas: 1, phase: "Progressing" }]));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const overview: HTMLElement = fixture.nativeElement.querySelector("app-instance-overview");
    const status = () => overview.querySelector("tbody td:last-child")!;
    expect(overview.textContent).toContain("0 / 1 ready");
    expect(status().textContent).toContain("Not ready");
    expect(status().querySelector(".dot.ready")).toBeNull();

    const serving = fixture.componentInstance.production!.serving;
    for (const [ready, phase, label] of [
      [0, "Ready", "Not ready"],
      [1, "Ready", "Degraded"],
      [2, "Ready", "Ready"],
      [0, "Failed", "Failed"],
      [0, "Stopped", "Stopped"],
      [2, "Unknown", "Unknown"],
    ] as const) {
      serving.items.update(([target]) => [
        {
          ...target,
          ready,
          replicas: 2,
          phase,
          active_models: [{ name: "iris", versions: ["1"] }],
        },
      ]);
      fixture.detectChanges();
      expect(status().textContent?.trim()).toBe(label);
      expect(!!status().querySelector(".dot.ready")).toBe(label === "Ready");
    }
  });

  it("shows grouped versions without calling development model APIs or exposing controls", async () => {
    list.and.returnValue(of([{ ...governed, models: ["iris v1, 2", "other v7"] }]));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(base + "0/pods").flush({
      managed: true,
      pods: [],
      resource_usage: {
        cpu_millicores: 0,
        memory_bytes: 1048576,
        cpu_limit_millicores: 500,
        memory_limit_bytes: 1073741824,
      },
    });
    await Promise.resolve();
    fixture.detectChanges();
    const overview = fixture.nativeElement.querySelector("app-instance-overview");
    expect(overview.querySelectorAll("tbody tr").length).toBe(3);
    expect(
      Array.from<Element>(overview.querySelectorAll("thead th")).map((cell) =>
        cell.textContent?.trim(),
      ),
    ).toEqual(["Model", "Version", "Backend", "Status"]);
    expect(overview.querySelectorAll(".dot.ready").length).toBe(3);
    expect(overview.textContent).toContain("v2");
    expect(overview.textContent).toContain("0 mCPU / 500 mCPU");
    expect(overview.textContent).toContain("1 MiB / 1 GiB");
    expect(overview.textContent).not.toMatch(/Reload|Unload|Perf Analyzer|Test inference/);
    fixture.componentInstance.selectedDetailTabIndex.set(fixture.componentInstance.settingsIndex());
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    const settings = fixture.nativeElement.querySelector(".settings-stack");
    expect(settings.textContent).toContain("independent approval");
    expect(settings.textContent).not.toMatch(/Manage instance|Edit endpoint|S3 connection/);
    http.verify();
  });

  it("lets a group member stop a failed instance without exposing admin actions", () => {
    // Arrange
    list.and.returnValue(
      of([
        {
          ...governed,
          governed: false,
          writable: true,
          can_stop: true,
          phase: "Failed",
          revision: 1,
          applied: 0,
          token: "observed",
          catalog: "production",
        },
      ]),
    );
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Member", role: "member" });
    const directory = spyOn(TestBed.inject(UsersService), "listUsersApiAuthUsersGet");
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const page: HTMLElement = fixture.nativeElement;

    // Act
    Array.from(page.querySelectorAll("button"))
      .find((b) => b.textContent?.includes("Manage instance"))!
      .click();
    fixture.detectChanges();

    // Assert
    const panel = page.querySelector("app-target-admin")!;
    expect(panel.textContent).toContain("Stop serving");
    expect(panel.textContent).not.toMatch(/Access|Delete instance|individual grants|Apply changes/);
    expect(directory).not.toHaveBeenCalled();
  });

  it("lets a granted member scale one to three without exposing endpoint settings", async () => {
    // Arrange
    const target = {
      ...governed,
      governed: false,
      writable: true,
      revision: 1,
      applied: 1,
      ready: 1,
      replicas: 1,
      cpu_request: "500m",
      memory_request: "2Gi",
      gpu_request: 1,
      token: "observed",
      active: "new",
      catalog: "production",
    };
    list.and.returnValue(of([target]));
    manage.and.returnValue(of({ ...target, phase: "Scaling", replicas: 3, token: null }));
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Member", role: "member" });
    const directory = spyOn(TestBed.inject(UsersService), "listUsersApiAuthUsersGet");
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const page: HTMLElement = fixture.nativeElement;
    const button = (label: string) =>
      Array.from(page.querySelectorAll("button")).find((item) =>
        item.textContent?.includes(label),
      )!;

    // Act
    button("Change copies").click();
    fixture.detectChanges();
    const panel = page.querySelector("app-target-admin")!;
    const input = panel.querySelector("input")!;
    const enter = (value: string) => {
      input.value = value;
      input.dispatchEvent(new Event("input"));
      fixture.detectChanges();
    };
    const apply = button("Apply changes");
    const blocked = ["", "0", "1", "1.5", "33"].map((value) => {
      enter(value);
      return apply.disabled;
    });
    enter("3");
    expect(panel.textContent).toContain("Total for 3 copies");
    expect(panel.textContent).toContain("6 GiB");
    apply.click();
    await Promise.resolve();
    fixture.detectChanges();

    // Assert
    expect(blocked.every(Boolean)).toBeTrue();
    expect(directory).not.toHaveBeenCalled();
    expect(panel.textContent).not.toMatch(/Stop serving|Access|Delete instance/);
    expect(manage).toHaveBeenCalledOnceWith({
      name: "iris",
      revision: 1,
      action: "scale",
      replicas: 3,
      token: "observed",
    });
    expect(page.textContent).toContain("1 / 3");
    expect(page.textContent).toContain("Scaling");
  });

  it("scales the active revision after a failed candidate and explains fractional counts", async () => {
    // Arrange
    const target = {
      ...governed,
      governed: false,
      writable: true,
      phase: "Failed",
      revision: 2,
      applied: 1,
      token: "current",
      active: "live",
      requested: "new",
      catalog: "production",
      limits: "2 CPU · 4Gi RAM",
      memory_floor: "1Gi",
    };
    list.and.returnValue(of([target]));
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Member", role: "member" });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const page: HTMLElement = fixture.nativeElement;
    const scale = Array.from(page.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Change copies"),
    )!;

    // Act
    scale.click();
    fixture.detectChanges();
    await Promise.resolve();
    const panel = page.querySelector("app-target-admin")!;
    const input = panel.querySelector("input")!;
    input.value = "1.5";
    input.dispatchEvent(new Event("input"));
    input.dispatchEvent(new Event("blur"));
    fixture.detectChanges();

    // Assert
    expect(panel.textContent).toContain("Revision 1 stays active");
    expect(panel.textContent).toContain("minimum 1Gi RAM");
    expect(panel.querySelector("mat-error")?.textContent).toContain("Enter a whole number");
    expect(panel.querySelector("button")?.disabled).toBeTrue();
    expect(manage).not.toHaveBeenCalled();
  });

  it("hides scaling from viewers even with a cached member response", () => {
    // Arrange
    list.and.returnValue(
      of([
        { ...governed, governed: false, writable: true, applied: 1, revision: 1, token: "cached" },
      ]),
    );
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Viewer", role: "viewer" });
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);

    // Act
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).not.toMatch(/Change copies|Manage instance/);
  });

  it("keeps endpoint controls admin-only and shows active inference URLs", async () => {
    const t = {
      ...governed,
      governed: false,
      revision: 1,
      applied: 1,
      endpoint: "http://iris.svc:8000",
      catalog: "production",
      active: "new",
      token: "current",
      users: [],
    };
    list.and.returnValue(of([t]));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const page: HTMLElement = fixture.nativeElement;
    fixture.detectChanges();
    TestBed.inject(HttpTestingController)
      .expectOne(base + "1/pods")
      .flush({ managed: true, pods: [] });
    await Promise.resolve();
    fixture.detectChanges();
    expect(page.querySelector(".endpoint-badge")?.textContent).toContain("Cluster only");
    expect(page.textContent).toContain("http://iris.svc:8000/v2/models/iris/versions/2/infer");
    expect(page.textContent).not.toContain("Manage instance");
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Admin", role: "admin" });
    fixture.detectChanges();
    Array.from(page.querySelectorAll("button"))
      .find((b) => b.textContent?.includes("Manage instance"))!
      .click();
    fixture.detectChanges();
    expect(page.querySelector("app-target-admin")?.textContent).toContain("Stop serving");
    expect(page.querySelector("app-target-admin")?.textContent).toContain("Apply changes");
    expect(page.querySelector("app-target-admin")?.textContent).not.toContain("Save access");
    expect(page.querySelector("app-target-admin input[type=checkbox]")).toBeNull();
  });

  it("isolates failed candidate logs from the active deployment and displays resource samples", async () => {
    list.and.returnValue(
      of([
        {
          name: "iris",
          phase: "Failed",
          detail: "triton repeatedly failed. Check its startup logs.",
          catalog: "production",
          requested: "new",
          models: ["iris v1"],
          revision: 2,
          applied: 1,
          ready: 1,
          replicas: 1,
          writable: false,
        },
      ]),
    );
    const http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();

    const removed = { managed: true, pods: [], message: "Removed pods and logs unavailable." };
    http.expectOne(base + "2/pods").flush(removed);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain(removed.message);
    expect(fixture.nativeElement.textContent).toContain("triton repeatedly failed.");
    expect(fixture.nativeElement.textContent).not.toContain("Check its startup logs");
    expect(fixture.nativeElement.textContent).toContain("No startup diagnostic was saved");
    expect(fixture.nativeElement.textContent).not.toContain("Manage models");
    expect(fixture.nativeElement.textContent).not.toContain("View releases in Models");
    expect(fixture.nativeElement.querySelector(".detail-hero").textContent).toContain("Failed");
    expect(fixture.nativeElement.querySelector("tbody").textContent).toContain("v2");
    expect(fixture.nativeElement.textContent).not.toContain("S3 Connection");
    fixture.nativeElement.querySelector(".capacity-controls button").click();
    fixture.detectChanges();
    const live = {
      managed: true,
      pods: [
        {
          uid: "live",
          name: "iris",
          ready: true,
          current_revision: true,
          containers: [{ name: "triton", kind: "regular" }],
        },
      ],
      cpu_millicores: 123,
      memory_bytes: 1048576,
    };
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).not.toContain("triton repeatedly failed.");
    expect(fixture.nativeElement.querySelector("tbody").textContent).toContain("v1");
    expect(fixture.nativeElement.querySelector("tbody .dot.ready")).toBeTruthy();
    expect(fixture.nativeElement.textContent).toContain("123 m");
    expect(fixture.nativeElement.querySelector(".detail-stats")).toBeNull();
    fixture.componentInstance.selectedDetailTabIndex.set(fixture.componentInstance.tabs.metrics);
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("123 m");
    expect(fixture.nativeElement.textContent).toContain("1 MiB");

    fixture.componentInstance.openPodLogs("");
    fixture.detectChanges();
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    http
      .expectOne((req) => req.url === base + "1/pod-logs")
      .flush({ streams: [], truncated: false });
    http.verify();
  });

  it("keeps Logs mounted across a failed refresh and returns to Overview when stopping", async () => {
    const target = {
      ...governed,
      governed: false,
      revision: 1,
      applied: 0,
      phase: "Failed",
      detail: "triton exited with code 1 (CrashLoopBackOff).",
    };
    list.and.returnValues(
      of([target]),
      throwError(() => ({ status: 503 })),
      of([{ ...target, phase: "Stopping" }]),
    );
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    const page = fixture.nativeElement;
    const component = fixture.componentInstance;
    const http = TestBed.inject(HttpTestingController);
    fixture.detectChanges();
    const removed = { managed: true, pods: [], message: "Removed" };
    http.expectOne(base + "1/pods").flush(removed);
    component.openPodLogs("selected-pod");
    fixture.detectChanges();
    http.expectOne(base + "1/pods").flush(removed);
    await Promise.resolve();
    fixture.detectChanges();
    const panel = page.querySelector(".infrastructure-layout app-workload-panel");
    expect(panel).toBeTruthy();
    expect(page.querySelector(".infrastructure-layout").textContent).toContain(target.detail);
    component.production!.serving.refresh();
    fixture.detectChanges();
    expect(page.textContent).toContain("Reconnecting");
    expect(page.querySelector(".infrastructure-layout app-workload-panel")).toBe(panel);
    expect(component.selectedPodUid()).toBe("selected-pod");
    component.production!.serving.refresh();
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    expect(page.textContent).not.toContain("Reconnecting");
    expect(component.selectedDetailTabIndex()).toBe(0);
    expect(page.querySelector("app-instance-overview")).toBeTruthy();
    http.verify();
  });
});
