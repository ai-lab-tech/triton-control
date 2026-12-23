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
