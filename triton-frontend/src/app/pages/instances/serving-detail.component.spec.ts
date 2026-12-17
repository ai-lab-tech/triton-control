import { provideMockStore } from "@ngrx/store/testing";
import { provideMockActions } from "@ngrx/effects/testing";
import { provideNoopAnimations } from "@angular/platform-browser/animations";
import { EMPTY, of } from "rxjs";
import { selectDetailInstance } from "../../state/instances-detail/instances-detail.selectors";
import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { ActivatedRoute, convertToParamMap, provideRouter } from "@angular/router";

import { ModelImportService } from "../../api/generated";
import { InstallationService } from "../../shared/installation/installation.service";
import { InstanceDetailPageComponent } from "./detail/instance-detail-page.component";

describe("Serving target details", () => {
  it("isolates failed candidate logs from the active deployment and displays resource samples", async () => {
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
            listServingTargets: () =>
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
          },
        },
      ],
    });
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { serving_read: true },
      explanation: "",
    });
    const http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(InstanceDetailPageComponent);
    fixture.detectChanges();
    const base = "/api/models/targets/iris/";
    const removed = { managed: true, pods: [], message: "Removed pods and logs unavailable." };
    http.expectOne(base + "2/pods").flush(removed);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain(removed.message);
    expect(fixture.nativeElement.textContent).toContain("triton repeatedly failed.");
    expect(fixture.nativeElement.textContent).not.toContain("Check its startup logs");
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
    expect(fixture.nativeElement.textContent).toContain("123 m");
    expect(fixture.nativeElement.textContent).toContain("1 MiB");
    expect(fixture.nativeElement.textContent).toContain("iris v1");
    fixture.componentInstance.openPodLogs("");
    fixture.detectChanges();
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    http
      .expectOne((req) => req.url === base + "1/pod-logs")
      .flush({ streams: [], truncated: false });
    http.verify();
  });
});
