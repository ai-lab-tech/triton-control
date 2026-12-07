import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { VersionPreparationComponent } from "./version-preparation.component";

describe("VersionPreparationComponent", () => {
  it("keeps the edited predecessor configuration when registering only the new version", async () => {
    // Arrange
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
    component.reuseConfig = true;
    const read = component.readConfig();
    const configRequest = http.expectOne(endpoint + "configuration");
    expect(configRequest.request.body.current_export).toBeNull();
    configRequest.flush({ config: "original" });
    await read;

    // Act
    component.drafts.set(component.configKey, "edited");
    fixture.componentRef.setInput("overview", {
      ...component.overview(),
      conversions: [{ export_id: "verified-second", status: "verified" }],
    });

    component.release = "26.06";
    const registered = component.register();
    await Promise.resolve();
    const request = http.expectOne(endpoint + "candidates");
    request.flush({});
    await registered;

    // Assert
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
  it("registers both versions with the previous settings when both exports are unambiguous", async () => {
    // Arrange
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    const fixture = TestBed.createComponent(VersionPreparationComponent);
    fixture.componentRef.setInput("overview", {
      task: { id: 42, revision: 3 },
      source: { selected_versions: { iris: ["2"] } },
      conversions: [{ export_id: "new", status: "verified" }],
    });
    const component = fixture.componentInstance;
    const http = TestBed.inject(HttpTestingController);
    const endpoint = "/api/preparation-tasks/42/version-preparation/";
    const opened = component.onToggle({ target: { open: true } } as unknown as Event);
    http.expectOne(endpoint + "predecessors").flush([
      {
        origin: { installation_id: "lab", record_id: "first" },
        exports: [{ export_id: "old" }],
        models: [{ name: "iris", versions: ["1"] }],
        digest: "abc",
      },
    ]);
    await opened;

    // Act
    fixture.detectChanges();
    await fixture.whenStable();
    const options: HTMLDetailsElement = fixture.nativeElement.querySelector(".previous-options");
    expect(options.open).toBeFalse();
    expect(component.combined).toBeFalse();
    expect(component.reuseConfig).toBeFalse();
    options.querySelector("summary")!.click();
    options.querySelector("input")!.click();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Will serve iris: v1, v2");

    component.release = "26.06";
    const registered = component.register();
    const settings = http.expectOne(endpoint + "configuration");
    expect(settings.request.body.predecessor_export).toBe("old");
    settings.flush({ config: "previous settings" });
    await Promise.resolve();
    await Promise.resolve();
    const request = http.expectOne(endpoint + "candidates");
    request.flush({});
    await registered;

    // Assert
    expect(request.request.body).toEqual(
      jasmine.objectContaining({
        include_previous: true,
        predecessor_export: "old",
        current_export: "new",
        config: "previous settings",
      }),
    );
    http.verify();
  });
});
