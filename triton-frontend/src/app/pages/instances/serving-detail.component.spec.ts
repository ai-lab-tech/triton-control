import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { ActivatedRoute, convertToParamMap, provideRouter } from "@angular/router";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { InstallationService } from "../../shared/installation/installation.service";
import { ServingDetailComponent } from "./serving-detail.component";

describe("Serving target details", () => {
  it("isolates failed candidate logs from the active deployment and displays resource samples", async () => {
    TestBed.configureTestingModule({
      imports: [ServingDetailComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: ActivatedRoute,
          useValue: { paramMap: of(convertToParamMap({ name: "iris" })) },
        },
        {
          provide: ModelImportService,
          useValue: {
            listServingTargets: () =>
              of([
                {
                  name: "iris",
                  phase: "Failed",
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
    const fixture = TestBed.createComponent(ServingDetailComponent);
    fixture.detectChanges();
    const base = "/api/models/targets/iris/";
    const removed = { managed: true, pods: [], message: "Removed pods and logs unavailable." };
    http.expectOne(base + "2/pods").flush(removed);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain(removed.message);
    expect(fixture.nativeElement.textContent).not.toContain("Manage in Models");
    fixture.componentInstance.select(1);
    fixture.detectChanges();
    const live = { managed: true, pods: [], cpu_millicores: 123, memory_bytes: 1048576 };
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("123 m");
    expect(fixture.nativeElement.textContent).toContain("1 MiB");
    fixture.componentInstance.logs.set({ uid: "" });
    fixture.detectChanges();
    http.expectOne(base + "1/pods").flush(live);
    await Promise.resolve();
    http
      .expectOne((req) => req.url === base + "1/pod-logs")
      .flush({ streams: [], truncated: false });
    http.verify();
  });
});
