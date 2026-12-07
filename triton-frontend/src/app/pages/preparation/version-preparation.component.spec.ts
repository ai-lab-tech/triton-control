import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { VersionPreparationComponent } from "./version-preparation.component";

describe("VersionPreparationComponent", () => {
  it("keeps the edited predecessor configuration when registering only the new version", async () => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    const fixture = TestBed.createComponent(VersionPreparationComponent);
    fixture.componentRef.setInput("overview", {
      task: { id: 42, revision: 3 },
      source: { selected_versions: { iris: ["2"] } },
      conversions: [],
    });
    const component = fixture.componentInstance;
    const http = TestBed.inject(HttpTestingController);
    const endpoint = "/api/preparation-tasks/42/version-preparation/";
    const opened = component.onToggle({ target: { open: true } } as unknown as Event);
    http.expectOne(endpoint + "predecessors").flush([]);
    await opened;
    component.previous = {
      origin: { installation_id: "lab", record_id: "first" },
      exports: [],
      models: [],
      digest: "old",
    };
    component.oldExport = "verified-first";
    const read = component.readConfig();
    const configRequest = http.expectOne(endpoint + "configuration");
    expect(configRequest.request.body.current_export).toBeNull();
    configRequest.flush({ config: "original" });
    await read;

    component.config = "edited";
    component.current = "verified-second";
    component.currentChanged();
    component.release = "26.06";
    const registered = component.register();
    const request = http.expectOne(endpoint + "candidates");
    request.flush({});
    await registered;

    expect(request.request.body).toEqual(
      jasmine.objectContaining({
        current_export: "verified-second",
        predecessor_export: "verified-first",
        version: "2",
        model: "iris",
        config: "edited",
        include_previous: false,
        expected_revision: 3,
      }),
    );
    http.verify();
  });
});
