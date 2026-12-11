import { ComponentFixture, TestBed } from "@angular/core/testing";
import { of, throwError } from "rxjs";
import { LocalBindingsService, ReleaseSourcesService } from "../../api/generated";
import { InstallationService } from "../../shared/installation/installation.service";
import { ReleaseSourceSettingsComponent } from "./release-source-settings.component";

describe("ReleaseSourceSettingsComponent", () => {
  const source = {
    apiVersion: "serving.triton-control/v1alpha1",
    kind: "MetadataSource",
    metadata: { name: "catalog" },
    spec: {
      location: { type: "s3" as const, bucket: "metadata-bucket", key: "targets/model.json" },
      readCredential: "read-metadata",
      allowedTargets: ["model"],
      intervalSeconds: 86400,
      approval: { mode: "manual" as const },
      enabled: false,
    },
  };
  const configured = { source, provenance: "file", revision: 2, editable: false };
  const database = { source, provenance: "database", revision: 2, editable: true };
  let fixture: ComponentFixture<ReleaseSourceSettingsComponent>;
  let api: {
    listReleaseSourcesApiReleaseSourcesGet: jasmine.Spy;
    updateReleaseSourceApiReleaseSourcesNamePut: jasmine.Spy;
    deleteReleaseSourceApiReleaseSourcesNameDelete: jasmine.Spy;
  };
  let installation: InstallationService;

  beforeEach(() => {
    api = jasmine.createSpyObj("release sources", [
      "listReleaseSourcesApiReleaseSourcesGet",
      "updateReleaseSourceApiReleaseSourcesNamePut",
      "deleteReleaseSourceApiReleaseSourcesNameDelete",
    ]);
    TestBed.configureTestingModule({
      imports: [ReleaseSourceSettingsComponent],
      providers: [
        { provide: ReleaseSourcesService, useValue: api },
        {
          provide: LocalBindingsService,
          useValue: {
            getPolicyApiLocalBindingsPolicyGet: () =>
              of({
                policy: {
                  sources: {
                    catalog: { location: source.spec.location, read_binding: "read-metadata" },
                  },
                  targets: {
                    live: { source_ids: ["catalog"] },
                    other: { source_ids: ["another"] },
                  },
                },
              }),
          },
        },
      ],
    });
    installation = TestBed.inject(InstallationService);
    installation.snapshot.set({
      mode: "development",
      capabilities: { trust_admin: true },
      explanation: "Development",
    });
  });

  async function load(registrations: unknown[]): Promise<void> {
    api.listReleaseSourcesApiReleaseSourcesGet.and.returnValue(of(registrations));
    fixture = TestBed.createComponent(ReleaseSourceSettingsComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
  }

  it("shows the release file, deployments and check frequency without mutation controls", async () => {
    // Arrange
    await load([configured]);

    // Act
    const section = (fixture.nativeElement as HTMLElement).querySelector("section");

    // Assert
    expect(section?.textContent).toContain("Mounted configuration file");
    expect(section?.textContent).toContain("Disabled");
    expect(section?.textContent).toContain("Can update these deployments: model");
    expect(section?.textContent).toContain("Check daily");
    expect(section?.querySelector("button")).toBeNull();
  });

  it("blocks creation after a failed load until reload succeeds", async () => {
    // Arrange
    api.listReleaseSourcesApiReleaseSourcesGet.and.returnValues(
      throwError(() => new Error("unavailable")),
      of([configured]),
    );
    fixture = TestBed.createComponent(ReleaseSourceSettingsComponent);
    await fixture.whenStable();
    fixture.detectChanges();
    const add = Array.from((fixture.nativeElement as HTMLElement).querySelectorAll("button")).find(
      (button) => button.textContent.trim() === "Add source",
    )!;

    // Act
    fixture.componentInstance.edit();

    // Assert
    expect(add.disabled).toBeTrue();
    expect(fixture.componentInstance.draft()).toBeNull();
    await fixture.componentInstance.load();
    fixture.detectChanges();
    expect(add.disabled).toBeFalse();
    expect(fixture.componentInstance.sources()?.length).toBe(1);
  });

  it("uses the chosen file's saved access and lists the deployments it may update", async () => {
    await load([]);
    const component = fixture.componentInstance;
    await component.edit();
    const draft = component.draft()!;
    component.selectSource(draft, "catalog");
    expect(component.targetOptions(draft)).toEqual(["live"]);
    draft.targets = ["live"];
    expect(draft.document().spec).toEqual({ ...source.spec, allowedTargets: ["live"] });
  });

  it("sends the original revision when disabling and removing a source", async () => {
    // Arrange
    await load([database]);
    const component = fixture.componentInstance;
    const original = component.sources()![0];
    api.updateReleaseSourceApiReleaseSourcesNamePut.and.returnValue(
      of({ ...database, revision: 3 }),
    );
    api.deleteReleaseSourceApiReleaseSourcesNameDelete.and.returnValue(of(undefined));
    await component.edit(original);
    const draft = component.draft()!;
    expect(component.targetOptions(draft)).toEqual(["live", "model"]);
    draft.enabled = false;

    // Act
    await component.save(draft);
    const saved = component.sources()![0];
    component.requestRemoval(saved);
    await component.remove(saved);

    // Assert
    expect(api.updateReleaseSourceApiReleaseSourcesNamePut).toHaveBeenCalledOnceWith(
      { source, expected_revision: 2 },
      "catalog",
    );
    expect(api.deleteReleaseSourceApiReleaseSourcesNameDelete).toHaveBeenCalledOnceWith(
      "catalog",
      3,
    );
    expect(component.sources()).toEqual([]);
  });

  it("keeps database sources read-only in production", async () => {
    // Arrange
    installation.snapshot.set({
      mode: "production",
      capabilities: { credential_admin: true },
      explanation: "Production",
    });
    await load([{ ...database, editable: false }]);

    // Act
    const page = fixture.nativeElement as HTMLElement;
    fixture.componentInstance.edit();

    // Assert
    expect(page.textContent).toContain("independent review");
    expect(page.textContent).not.toContain("Add source");
    expect(fixture.componentInstance.draft()).toBeNull();
  });
});
