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
  const list = jasmine.createSpy("listServingTargets");
  const enable = () =>
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { serving_read: true },
      explanation: "",
    });
  beforeEach(() => {
    list.calls.reset();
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

  it("shows governed release and Service information while monitoring revision zero", async () => {
    list.and.returnValue(of([governed]));
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(base + "0/pods").flush({ managed: true, pods: [] });
    await Promise.resolve();
    fixture.detectChanges();
    const page = fixture.nativeElement;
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
    fixture.componentInstance.selectedDetailTabIndex.set(1);
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    expect(page.textContent).toContain("Release models · iris-release");
    expect(page.textContent).not.toContain("Revision 0");
    http.verify();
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
    expect(page.textContent).toContain("http://iris.svc:8000/v2/models/iris/versions/2/infer");
    expect(page.textContent).not.toContain("Manage endpoint");
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Admin", role: "admin" });
    fixture.detectChanges();
    Array.from(page.querySelectorAll("button"))
      .find((b) => b.textContent?.includes("Manage endpoint"))!
      .click();
    fixture.detectChanges();
    expect(page.querySelector("app-target-admin")?.textContent).toContain("Stop serving");
    expect(page.querySelector("app-target-admin")?.textContent).toContain("Apply replicas");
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
    expect(fixture.nativeElement.textContent).not.toContain("Manage release in Models");
    expect(fixture.nativeElement.querySelector(".detail-hero").textContent).toContain("Failed");
    expect(fixture.nativeElement.textContent).toContain("iris v2");
    expect(fixture.nativeElement.textContent).not.toContain("S3 Connection");
    fixture.nativeElement.querySelector(".capacity-controls button").click();
    fixture.detectChanges();
    const live = { managed: true, pods: [], cpu_millicores: 123, memory_bytes: 1048576 };
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).not.toContain("triton repeatedly failed.");
    expect(fixture.nativeElement.textContent).toContain("iris v1");
    expect(fixture.nativeElement.textContent).not.toContain("123 m");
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
    const panel = page.querySelector(".logs-panel app-workload-panel");
    expect(panel).toBeTruthy();
    expect(page.querySelector(".logs-panel").textContent).toContain(target.detail);
    component.production!.serving.refresh();
    fixture.detectChanges();
    expect(page.textContent).toContain("Last known state");
    expect(page.querySelector(".logs-panel app-workload-panel")).toBe(panel);
    expect(component.selectedPodUid()).toBe("selected-pod");
    component.production!.serving.refresh();
    fixture.detectChanges();
    await Promise.resolve();
    fixture.detectChanges();
    expect(page.textContent).not.toContain("Last known state");
    expect(component.selectedDetailTabIndex()).toBe(0);
    expect(page.querySelector(".logs-panel")).toBeNull();
    http.verify();
  });
});
