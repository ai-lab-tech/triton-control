import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { ModelsComponent } from "./models.component";

describe("Production model imports", () => {
  const binding = { target: "prod", provider: "s3", name: "saved", users: [], revision: 1 };
  const entry = {
    target: "prod",
    release: {
      metadata: { name: "iris", release: "r1" },
      spec: {
        models: [],
        repository: { uri: "s3://model-bucket/models/" },
        image: "image@sha256:abc",
      },
    },
    validation: "not_tested",
    link: "s3://model-bucket/release-iris.r1.json?versionId=v1",
    object: { content_hash: "hash" },
  };
  async function setup(role: string) {
    const service = jasmine.createSpyObj("ModelImportService", [
      "catalogApiModelsGet",
      "testImportApiModelsTestPost",
      "importReleaseApiModelsImportPost",
      "saveBindingApiModelsBindingsPut",
    ]);
    service.catalogApiModelsGet.and.returnValue(
      of({ role, entries: [entry], bindings: [binding] }),
    );
    TestBed.configureTestingModule({
      imports: [ModelsComponent],
      providers: [{ provide: ModelImportService, useValue: service }],
    });
    const fixture = TestBed.createComponent(ModelsComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    return { fixture, service, page: fixture.componentInstance };
  }
  it("shows catalog details without import controls for viewers", async () => {
    const { fixture } = await setup("viewer");
    expect(fixture.nativeElement.textContent).toContain("not_tested");
    expect(fixture.nativeElement.textContent).not.toContain("Import model");
  });
  it("blocks import when the registry check fails", async () => {
    // Arrange
    const { fixture, service, page } = await setup("member");
    fixture.nativeElement.querySelector("button").click();
    page.link = "s3://model-bucket/release-iris.r1.json";
    service.testImportApiModelsTestPost.and.returnValue(
      of({ entry, errors: { registry: "Pull denied" } }),
    );
    await page.test();
    fixture.detectChanges();

    // Act
    await page.submit();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Pull denied");
    expect(fixture.nativeElement.textContent).not.toContain("Add connection");
    expect(service.importReleaseApiModelsImportPost).not.toHaveBeenCalled();
  });

  it("submits only the verified pin after a retry", async () => {
    // Arrange
    const { service, page } = await setup("member");
    page.link = "s3://model-bucket/release-iris.r1.json";
    service.testImportApiModelsTestPost.and.returnValues(
      of({ entry, errors: { registry: "Pull denied" } }),
      of({ entry, errors: {} }),
    );
    await page.test();
    await page.test();
    service.importReleaseApiModelsImportPost.and.returnValue(of({ reused: true }));

    // Act
    await page.submit();

    // Assert
    expect(service.importReleaseApiModelsImportPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        target: "prod",
        metadata: "saved",
        expected_hash: "hash",
        link: entry.link,
      }),
    );
    expect(page.notice).toContain("Already");
  });

  it("requires a fresh preview after cancelling an import", async () => {
    // Arrange
    const { service, page } = await setup("member");
    page.importing = true;
    service.testImportApiModelsTestPost.and.returnValue(of({ entry, errors: {} }));
    await page.test();

    // Act
    page.cancelImport();

    // Assert
    expect(page.check).toBeUndefined();
    expect(page.link).toBe("");
    expect(page.importing).toBeFalse();
  });

  it("discards the previous target's credential draft on target change", async () => {
    // Arrange
    const { page } = await setup("admin");
    page.edit("metadata");
    page.password = "fixture";
    page.target = "another";

    // Act
    page.switchTarget();

    // Assert
    expect(page.editor).toBeUndefined();
    expect(page.password).toBe("");
  });

  for (const id of ["1e2", "0x10", "9007199254740993"]) {
    it(`rejects ambiguous user ID ${id} before saving grants`, async () => {
      // Arrange
      const { page, service } = await setup("admin");
      page.edit("metadata", page.selected("metadata"));
      page.users = id;

      // Act
      await page.save();

      // Assert
      expect(service.saveBindingApiModelsBindingsPut).not.toHaveBeenCalled();
      expect(page.error).toContain("user IDs");
    });
  }

  it("clears credentials after an administrator rotates one binding", async () => {
    const { service, page } = await setup("admin");
    page.edit("metadata", page.selected("metadata"));
    page.username = "reader";
    page.password = "fixture";
    service.saveBindingApiModelsBindingsPut.and.returnValue(of({ revision: 2 }));
    await page.save();
    expect(page.password).toBe("");
    expect(page.username).toBe("");
    expect(page.metadata).toBe("saved");
  });
});
