import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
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

  async function load(values = limits, source = "deployment") {
    const fixture = TestBed.createComponent(PreparationSettingsComponent);
    fixture.autoDetectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.textContent).toContain("Loading settings");
    http.expectOne(url).flush({ limits: values, defaults: limits, source });
    await fixture.whenStable();
    const component = fixture.componentInstance;
    async function open(mode: "resources" | "requirements" | "restore") {
      component.open(mode);
      fixture.detectChanges();
      await fixture.whenStable();
    }
    async function save() {
      const pending = component.save();
      const req = http.expectOne({ method: "PUT", url });
      req.flush({ limits: req.request.body, defaults: limits, source: "admin" });
      await pending;
      return req.request.body;
    }
    return { fixture, component, root, open, save };
  }
  it("shows two summaries with installation units and no open editor", async () => {
    const { root } = await load();
    expect(root.querySelectorAll("section").length).toBe(2);
    expect(root.querySelector("form")).toBeNull();
    expect(root.textContent).toContain("1 hour");
    expect(root.textContent).toContain("Using installation defaults");
    expect(root.textContent).not.toContain("Restore defaults");
  });
  it("calculates the workspace minimum and applies it only on request", async () => {
    const { component, fixture, root, open, save } = await load();
    await open("resources");
    expect(component.recommendation()).toBe(23);
    component.draft!.max_input_gib = 4;
    expect(component.recommendation()).toBe(9);
    component.draft!.max_input_gib = 100;
    fixture.detectChanges();
    expect(component.valid()).toBeTrue();
    expect(component.draft!.max_workspace_storage_gib).toBe(50);
    root.querySelector<HTMLButtonElement>(".warning button")!.click();
    component.duration = 2;
    expect(await save()).toEqual({
      ...limits,
      max_input_gib: 100,
      max_workspace_storage_gib: 150,
      transfer_timeout_seconds: 7200,
    });
    expect(component.settings()?.source).toBe("admin");
    expect(component.message()).toContain("saved");
  });
  for (const [key, option, value, notice] of [
    ["require_s3_versioning", 2, false, "Engineers can receive unversioned files"],
    ["require_s3_versioning", 1, "optional", "submitter decides"],
    ["require_model_validation", 2, false, "Not tested"],
  ] as const) {
    it("saves " + key + " as " + value + " without changing the other fields", async () => {
      const { root, open, save, fixture } = await load({
        ...limits,
        transfer_timeout_seconds: 3601,
      });
      await open("requirements");
      root.querySelectorAll<HTMLInputElement>("#" + key + " input")[option].click();
      await fixture.whenStable();
      fixture.detectChanges();
      expect(root.textContent).toContain(notice);
      expect(await save()).toEqual({ ...limits, transfer_timeout_seconds: 3601, [key]: value });
    });
  }
  it("rejects fractional sizes and invalid durations before sending requests", async () => {
    const { component, open } = await load();
    await open("resources");
    component.draft!.max_input_gib = 20.5;
    expect(component.valid()).toBeFalse();
    await component.save();
    component.draft!.max_input_gib = 20;
    component.factor = 1;
    for (const duration of [59, 60.1, 604801]) {
      component.duration = duration;
      expect(component.valid()).toBeFalse();
      await component.save();
    }
    component.factor = 60;
    component.duration = 90;
    expect(component.valid()).toBeTrue();
    http.expectNone(url);
  });
  it("discards unsaved edits and restores defaults only after confirmation", async () => {
    const { component, open, root } = await load(
      { ...limits, transfer_timeout_seconds: 7200, max_input_gib: 100 },
      "admin",
    );
    await open("resources");
    component.draft!.max_input_gib = 42;
    component.close();
    await open("restore");
    expect(root.querySelector("table")?.textContent).toContain("100 GiB");
    expect(root.querySelector("table")?.textContent).toContain("1 hour");
    expect(root.textContent).toContain("Lower limits");
    http.expectNone(url);
    const pending = component.save();
    http
      .expectOne({ method: "DELETE", url })
      .flush({ limits, defaults: limits, source: "deployment" });
    await pending;
    expect(component.settings()?.source).toBe("deployment");
    expect(component.settings()?.limits).toEqual(limits);
  });
  it("preserves the draft when saving fails", async () => {
    const { component, open } = await load();
    await open("resources");
    component.draft!.max_input_gib = 30;
    const pending = component.save();
    http
      .expectOne(url)
      .flush({ detail: "Invalid settings" }, { status: 400, statusText: "Invalid" });
    await pending;
    expect(component.draft?.max_input_gib).toBe(30);
    expect(component.settings()?.limits.max_input_gib).toBe(15);
    expect(component.message()).toContain("Invalid settings");
  });
});
