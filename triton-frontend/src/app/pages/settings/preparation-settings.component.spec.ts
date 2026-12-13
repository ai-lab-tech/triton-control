import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestbedHarnessEnvironment } from "@angular/cdk/testing/testbed";
import { TestBed } from "@angular/core/testing";
import { MatSelectHarness } from "@angular/material/select/testing";
import { PreparationSettingsComponent } from "./preparation-settings.component";

const url = "/api/settings/model-preparation";
const limits = {
  max_input_gib: 15,
  max_workspace_storage_gib: 50,
  transfer_timeout_seconds: 3600,
  require_s3_versioning: true,
  require_model_validation: true,
};

describe("PreparationSettingsComponent", () => {
  let http: HttpTestingController;
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [PreparationSettingsComponent],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });
  afterEach(() => http.verify());

  it("shows the expanded settings as soon as the first request finishes", async () => {
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    fixture.autoDetectChanges();
    expect(fixture.nativeElement.textContent).toContain("Loading settings");
    http.expectOne(url).flush({ limits, defaults: limits, source: "deployment" });
    await Promise.resolve();
    await fixture.whenStable();
    const details = fixture.nativeElement.querySelector("details") as HTMLDetailsElement;
    expect(details.open).toBeTrue();
    details.querySelector("summary")!.click();
    expect(details.open).toBeFalse();
  });

  it("loads deployment defaults and saves administrator overrides", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    http.expectOne(url).flush({ limits, defaults: limits, source: "deployment" });
    await fixture.whenStable();
    const component = fixture.componentInstance;
    component.draft = {
      ...limits,
      max_input_gib: 40,
      max_workspace_storage_gib: 100,
      transfer_timeout_seconds: 7200,
    };
    // Act
    const pending = component.save();
    const put = http.expectOne({ method: "PUT", url });
    const body = put.request.body;
    put.flush({ limits: body, defaults: limits, source: "admin" });
    await pending;
    // Assert
    expect(body).toEqual({
      max_input_gib: 40,
      max_workspace_storage_gib: 100,
      transfer_timeout_seconds: 7200,
      require_s3_versioning: true,
      require_model_validation: true,
    });
    expect(component.source()).toBe("admin");
    expect(component.message()).toContain("saved");
  });

  it("disables the versioning requirement and displays the warning", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    http.expectOne(url).flush({ limits, defaults: limits, source: "deployment" });
    await fixture.whenStable();
    fixture.detectChanges();
    const loader = TestbedHarnessEnvironment.loader(fixture);
    const select = await loader.getHarness(MatSelectHarness);

    // Act
    await select.clickOptions({ text: "Disabled" });
    const pending = fixture.componentInstance.save();
    const put = http.expectOne({ method: "PUT", url });
    put.flush({ limits: put.request.body, defaults: limits, source: "admin" });
    await pending;
    fixture.detectChanges();

    // Assert
    expect(put.request.body.require_s3_versioning).toBeFalse();
    expect(fixture.nativeElement.textContent).toContain("Engineers can receive unversioned files");
  });

  it("saves optional versioning independently from required validation", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    http.expectOne(url).flush({ limits, defaults: limits, source: "deployment" });
    await fixture.whenStable();
    const select = await TestbedHarnessEnvironment.loader(fixture).getHarness(MatSelectHarness);
    // Act
    await select.clickOptions({ text: "Optional" });
    const save = fixture.componentInstance.save();
    const put = http.expectOne({ method: "PUT", url });
    put.flush({ limits: put.request.body, defaults: limits, source: "admin" });
    await save;
    // Assert
    expect(put.request.body.require_s3_versioning).toBe("optional");
    expect(put.request.body.require_model_validation).toBeTrue();
  });

  it("lets an admin turn off the publication test requirement", async () => {
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    http.expectOne(url).flush({ limits, defaults: limits, source: "deployment" });
    await fixture.whenStable();
    const loader = TestbedHarnessEnvironment.loader(fixture);
    const select = await loader.getHarness(
      MatSelectHarness.with({ selector: "#require_model_validation" }),
    );
    expect(await select.getValueText()).toBe("Required");
    await select.clickOptions({ text: "Disabled" });
    const save = fixture.componentInstance.save();
    const put = http.expectOne({ method: "PUT", url });
    expect(put.request.body.require_model_validation).toBeFalse();
    put.flush({ limits: put.request.body, defaults: limits, source: "admin" });
    await save;
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Not tested");
  });

  it("rejects inconsistent or fractional sizes before sending requests", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    http.expectOne(url).flush({ limits, defaults: limits, source: "deployment" });
    await fixture.whenStable();
    const component = fixture.componentInstance;
    component.draft = { ...limits, max_input_gib: 20.5 };
    // Act
    await component.save();
    // Assert
    expect(component.valid()).toBeFalse();
    http.expectNone(url);
  });

  it("reset removes the database override and displays deployment values", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    http.expectOne(url).flush({
      limits: { ...limits, transfer_timeout_seconds: 7200 },
      defaults: limits,
      source: "admin",
    });
    await fixture.whenStable();
    // Act
    const pending = fixture.componentInstance.reset();
    http
      .expectOne({ method: "DELETE", url })
      .flush({ limits, defaults: limits, source: "deployment" });
    await pending;
    // Assert
    expect(fixture.componentInstance.source()).toBe("deployment");
    expect(fixture.componentInstance.draft?.transfer_timeout_seconds).toBe(3600);
  });
});
