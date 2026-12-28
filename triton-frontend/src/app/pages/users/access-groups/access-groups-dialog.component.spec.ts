import { HttpErrorResponse } from "@angular/common/http";
import { TestBed } from "@angular/core/testing";
import { By } from "@angular/platform-browser";
import { MAT_DIALOG_DATA, MatDialogRef } from "@angular/material/dialog";
import { of, throwError } from "rxjs";
import { ModelImportService } from "../../../api/generated";
import { AccessGroupsApiService } from "./access-groups-api.service";
import { AccessGroupsDialogComponent } from "./access-groups-dialog.component";

describe("AccessGroupsDialogComponent", () => {
  const group = { id: "vision", name: "Vision", revision: 2, user_ids: [1], instance_ids: [3] };
  let api: jasmine.SpyObj<AccessGroupsApiService>;
  let dialog: jasmine.SpyObj<MatDialogRef<AccessGroupsDialogComponent>>;

  beforeEach(() => {
    api = jasmine.createSpyObj<AccessGroupsApiService>("AccessGroupsApiService", [
      "list",
      "instances",
      "save",
    ]);
    api.list.and.returnValue(of([group]));
    api.instances.and.returnValue(of([{ id: 3, name: "Triton" }]));
    dialog = jasmine.createSpyObj("MatDialogRef", ["close"]);
    TestBed.configureTestingModule({
      imports: [AccessGroupsDialogComponent],
      providers: [
        { provide: AccessGroupsApiService, useValue: api },
        { provide: MAT_DIALOG_DATA, useValue: { users: [], groupId: group.id } },
        { provide: MatDialogRef, useValue: dialog },
      ],
    });
  });

  async function useCase(editing = false, catalog?: string) {
    const existing = {
      ...group,
      user_ids: [1, 2],
      instance_ids: [],
      use_case: "vision",
      endpoints: { iris: "review" as const },
    };
    api.list.and.returnValue(of(editing ? [existing] : []));
    api.save.and.returnValue(of(existing));
    TestBed.overrideProvider(MAT_DIALOG_DATA, {
      useValue: {
        users: [],
        useCase: true,
        catalog,
        groupId: editing && !catalog ? group.id : undefined,
      },
    });
    TestBed.overrideProvider(ModelImportService, {
      useValue: {
        catalogApiModelsGet: () =>
          of({
            bindings: [],
            targets: [
              { name: "iris", catalog: "vision" },
              { name: "other", catalog: "other" },
              { name: "managed", catalog: "vision", governed: true },
            ],
          }),
      },
    });
    const fixture = TestBed.createComponent(AccessGroupsDialogComponent);
    await fixture.whenStable();
    return { fixture, component: fixture.componentInstance, existing };
  }

  for (const editing of [true, false]) {
    it(
      "scopes the Models dialog to " + (editing ? "an existing" : "a new") + " use case",
      async () => {
        const { fixture, component, existing } = await useCase(editing, "vision");
        fixture.detectChanges();
        await fixture.whenStable();
        expect(component.useCase).toBe("vision");
        expect(component.userIds).toEqual(editing ? [1, 2] : []);
        expect(fixture.nativeElement.querySelector("input").disabled).toBeTrue();
        expect(fixture.nativeElement.textContent).not.toContain("Delete use case");
        expect(component.endpoints.map((t) => t.name)).toEqual(["iris"]);
        component.userIds = [1, 2];
        component.setMode("iris", editing ? "team" : "review");
        await component.save();
        expect(api.save).toHaveBeenCalledWith(
          jasmine.objectContaining({
            use_case: "vision",
            endpoints: { iris: editing ? "team" : "review" },
          }),
          editing ? existing : undefined,
        );
      },
    );
  }

  it("explains how to assign a new endpoint to a use case", async () => {
    // Arrange
    const { fixture, component } = await useCase();
    component.name = "Fraud Detection";

    // Act
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Use case ID · fraud-detection");
    expect(fixture.nativeElement.textContent).toContain("Create an endpoint in Models");
  });

  it("derives the use case key from the display name", async () => {
    // Arrange
    const { component } = await useCase();
    component.name = "  Vision & Quality!! ";

    // Act
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({ use_case: "vision-quality" }),
      undefined,
    );
  });

  it("requires two members when enabling review", async () => {
    // Arrange
    const { component, fixture } = await useCase();
    component.name = "Vision";
    component.userIds = [1];
    component.setMode("iris", "review");

    // Act
    fixture.detectChanges();
    await component.save();

    // Assert
    expect(fixture.nativeElement.textContent).not.toContain("Create an endpoint in Models");
    expect(fixture.nativeElement.textContent).toContain("Select at least two members");
    expect(api.save).not.toHaveBeenCalled();
  });

  it("permits revocation down to one member on an existing review endpoint", async () => {
    // Arrange
    const { component, existing } = await useCase(true);
    component.userIds = [2];

    // Act
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({ user_ids: [2], endpoints: { iris: "review" } }),
      existing,
    );
  });

  for (const mode of ["team", "review"] as const) {
    it("binds the matching Community endpoint in " + mode + " mode", async () => {
      // Arrange
      const { component, fixture } = await useCase();
      component.name = "Vision";
      component.userIds = [1, 2];
      fixture.detectChanges();
      const endpoint = fixture.debugElement.query(By.css("mat-select:not([multiple])"));

      // Act
      endpoint.triggerEventHandler("ngModelChange", mode);
      await component.save();

      // Assert
      expect(component.endpoints.map((t) => t.name)).toEqual(["iris"]);
      expect(api.save).toHaveBeenCalledWith(
        jasmine.objectContaining({ endpoints: { iris: mode } }),
        undefined,
      );
    });
  }

  it("preserves an edited grant when the server rejects a stale revision", async () => {
    // Arrange
    api.save.and.returnValue(
      throwError(
        () =>
          new HttpErrorResponse({
            status: 409,
            error: { detail: "Access group changed. Reload it before editing." },
          }),
      ),
    );
    const fixture = TestBed.createComponent(AccessGroupsDialogComponent);
    await fixture.whenStable();
    const component = fixture.componentInstance;
    component.instanceIds = [];

    // Act
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      { name: "Vision", user_ids: [1], instance_ids: [] },
      group,
    );
    expect(component.instanceIds).toEqual([]);
    expect(component.groups()).toEqual([group]);
    expect(component.error()).toContain("Reload it before editing.");
    expect(dialog.close).not.toHaveBeenCalled();
  });

  it("keeps edits on implicit close and offers a primary save action", async () => {
    // Arrange
    api.save.and.returnValue(of({ ...group, name: "Vision team", revision: 3 }));
    const fixture = TestBed.createComponent(AccessGroupsDialogComponent);
    await fixture.whenStable();
    const component = fixture.componentInstance;
    expect(component.canClose(undefined)).toBeTrue();

    // Act
    component.name = "Vision team";
    fixture.detectChanges();

    // Assert
    const footer = fixture.nativeElement.querySelector("mat-dialog-actions") as HTMLElement;
    expect(footer.textContent).toContain("Discard changes");
    expect(footer.textContent).not.toContain("Done");
    expect(component.canClose(undefined)).toBeFalse();
    expect(component.canClose(false)).toBeTrue();
    const save = [...footer.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "Save changes",
    )!;
    expect(save.disabled).toBeFalse();
    save.click();
    await fixture.whenStable();
    expect(dialog.close).toHaveBeenCalledOnceWith(true);
    expect(api.save).toHaveBeenCalledOnceWith(
      { name: "Vision team", user_ids: [1], instance_ids: [3] },
      group,
    );
  });
});
