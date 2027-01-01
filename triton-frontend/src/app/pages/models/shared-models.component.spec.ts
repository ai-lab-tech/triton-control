import { TestBed } from "@angular/core/testing";
import { provideRouter } from "@angular/router";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { SharedModelsComponent } from "./shared-models.component";

describe("Managing models on an instance", () => {
  const target = {
    name: "primary",
    catalog: "prod",
    source: "source",
    repository: "repo",
    writable: true,
    phase: "Ready",
    ready: 1,
    replicas: 1,
    applied: 1,
    revision: 1,
    active_models: [
      { name: "fraud", versions: ["1"], digest: "old" },
      { name: "churn", versions: ["3"], digest: "retained" },
    ],
  };
  function setup() {
    const previewTargetModels = jasmine.createSpy().and.returnValue(
      of({
        token: "review",
        changes: [],
        continuing: 1,
        warnings: [],
      }),
    );
    const applyTargetModels = jasmine.createSpy().and.returnValue(of(target));
    TestBed.configureTestingModule({
      imports: [SharedModelsComponent],
      providers: [
        provideRouter([]),
        { provide: ModelImportService, useValue: { previewTargetModels, applyTargetModels } },
      ],
    });
    const fixture = TestBed.createComponent(SharedModelsComponent);
    fixture.componentRef.setInput("targets", [target]);
    fixture.componentRef.setInput("entries", [
      {
        target: "prod",
        metadata: "source",
        validation: "passed",
        digest: "new",
        release: {
          metadata: { release: "new" },
          spec: {
            repositoryAccess: "direct-s3",
            image: "repo@digest",
            models: [{ name: "fraud", versions: ["2"] }],
          },
        },
      },
    ]);
    fixture.detectChanges();
    return { fixture, ui: fixture.componentInstance, previewTargetModels, applyTargetModels };
  }

  it("clears pause when the instance scales up", async () => {
    // Arrange
    const { fixture, ui, previewTargetModels } = setup();
    ui.pause = true;
    ui.choices["fraud"] = "new";
    // Act
    fixture.componentRef.setInput("targets", [{ ...target, replicas: 2 }]);
    fixture.detectChanges();
    await ui.preview();
    // Assert
    expect(ui.pause).toBeFalse();
    expect(previewTargetModels.calls.mostRecent().args[0].strategy).toBe("keep");
  });

  it("undoing the only addition keeps the last model", () => {
    // Arrange
    const { fixture, ui } = setup();
    fixture.componentRef.setInput("targets", [
      { ...target, active_models: target.active_models.slice(0, 1) },
    ]);
    fixture.detectChanges();
    ui.added = ["second"];
    ui.toggle("fraud");
    // Act
    ui.undoAdd("second");
    // Assert
    expect(ui.pending).toBeFalse();
  });

  it("clears drafts when the catalog changes the implicit instance", () => {
    // Arrange
    const { fixture, ui } = setup();
    ui.toggle("fraud");
    // Act
    fixture.componentRef.setInput("targets", [{ ...target, name: "other" }]);
    fixture.detectChanges();
    // Assert
    expect(ui.pending).toBeFalse();
  });

  it("keeps models from a single release together", () => {
    // Arrange
    const { fixture, ui } = setup();
    // Act
    fixture.componentRef.setInput("targets", [
      { ...target, active_models: target.active_models.map((m) => ({ ...m, digest: "pair" })) },
    ]);
    fixture.detectChanges();
    // Assert
    expect(ui.groups().length).toBe(1);
    expect(ui.candidates()).toEqual([]);
    expect(fixture.nativeElement.querySelector(".remove")).toBeNull();
  });

  it("requires selecting models absent from a restored revision", async () => {
    // Arrange
    const { fixture, ui, previewTargetModels } = setup();
    fixture.componentRef.setInput("targets", [
      { ...target, retained: [{ revision: 1, models: target.active_models.slice(0, 1) }] },
    ]);
    ui.restore = 1;
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    const review = Array.from(root.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Review changes"),
    )!;
    expect(review.disabled).toBeTrue();
    // Act
    root.querySelector<HTMLInputElement>("input[type=checkbox]")!.click();
    fixture.detectChanges();
    await ui.preview();
    // Assert
    expect(review.disabled).toBeFalse();
    expect(previewTargetModels.calls.mostRecent().args[0].remove).toEqual(["churn"]);
    expect(ui.allowed).toBeFalse();
  });

  it("shows the selected instance without a second import flow when sharing is off", () => {
    const { fixture } = setup();
    fixture.componentRef.setInput("enabledCatalogs", []);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.textContent).toContain("Select a release below");
    expect(root.textContent).not.toContain("Ask your administrator");
    expect(root.querySelector('a[href*="import=true"]')).toBeNull();
  });

  it("explains missing validation for a stopped instance", () => {
    const { fixture, ui } = setup();
    fixture.componentRef.setInput("targets", [{ ...target, phase: "Stopped", active_models: [] }]);
    fixture.componentRef.setInput("entries", [{ ...ui.entries()[0], validation: "not_tested" }]);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Test each model in Development");
  });

  it("offers a tested pair once when it includes the current model", () => {
    const { fixture, ui } = setup();
    const [first, second] = target.active_models;
    const entry = ui.entries()[0];
    fixture.componentRef.setInput("targets", [{ ...target, active_models: [first] }]);
    fixture.componentRef.setInput("entries", [
      { ...entry, digest: first.digest, validation: "not_tested" },
      {
        ...entry,
        release: { ...entry.release, spec: { ...entry.release.spec, models: [first, second] } },
      },
    ]);
    fixture.detectChanges();
    const host: HTMLElement = fixture.nativeElement;
    expect(host.querySelector('select[aria-label="Add a model"]')?.textContent).toContain(
      "Tested together",
    );
    expect(host.textContent).not.toContain("Update fraud");
  });

  it("adds a different model to the selected instance without removing the first", async () => {
    const { fixture, ui, previewTargetModels } = setup();
    fixture.componentRef.setInput("targets", [
      { ...target, name: "other" },
      { ...target, active_models: target.active_models.slice(0, 1) },
    ]);
    fixture.componentRef.setInput("selectedInstance", "primary");
    const entry = ui.entries()[0];
    fixture.componentRef.setInput("entries", [
      entry,
      {
        ...entry,
        digest: "second",
        release: {
          ...entry.release,
          spec: { ...entry.release.spec, models: [target.active_models[1]] },
        },
      },
    ]);
    fixture.detectChanges();
    const picker: HTMLSelectElement = fixture.nativeElement.querySelector(
      'select[aria-label="Add a model"]',
    );
    expect(picker.options.length).toBe(2);
    picker.value = "second";
    picker.dispatchEvent(new Event("change"));
    await ui.preview();
    expect(previewTargetModels).toHaveBeenCalledWith(
      jasmine.objectContaining({
        name: "primary",
        releases: ["second"],
        remove: [],
        strategy: "keep",
      }),
    );
  });

  it("excludes releases that cannot load directly from the instance storage", () => {
    const { fixture, ui } = setup();
    const [entry] = ui.entries();
    fixture.componentRef.setInput("entries", [
      { ...entry, storage: "another-profile" },
      {
        ...entry,
        release: { ...entry.release, spec: { ...entry.release.spec, repositoryAccess: "local" } },
      },
    ]);
    fixture.detectChanges();
    expect(ui.candidates()).toEqual([]);
  });

  it("only sends the selected update and blocks a stale confirmation", async () => {
    const { fixture, ui, previewTargetModels, applyTargetModels } = setup();
    const root: HTMLElement = fixture.nativeElement;
    const update = Array.from(root.querySelectorAll("button")).find(
      (b) => b.textContent.trim() === "Update fraud",
    );
    update!.click();
    await ui.preview();
    expect(previewTargetModels).toHaveBeenCalledWith(
      jasmine.objectContaining({ releases: ["new"], remove: [], strategy: "keep" }),
    );
    fixture.componentRef.setInput("targets", [{ ...target, revision: 2 }]);
    fixture.detectChanges();
    expect(root.textContent).toContain("This instance changed");
    await ui.apply();
    expect(applyTargetModels).not.toHaveBeenCalled();
  });

  it("requires separate consent for removal and interruption", async () => {
    const { ui, applyTargetModels } = setup();
    ui.toggle("churn");
    ui.pause = true;
    await ui.preview();
    expect(ui.allowed).toBeFalse();
    ui.removeConfirmed = true;
    expect(ui.allowed).toBeFalse();
    ui.interruptConfirmed = true;
    await ui.apply();
    expect(applyTargetModels).toHaveBeenCalledWith(
      jasmine.objectContaining({
        token: "review",
        confirm_removal: true,
        accept_interruption: true,
      }),
    );
  });
});
