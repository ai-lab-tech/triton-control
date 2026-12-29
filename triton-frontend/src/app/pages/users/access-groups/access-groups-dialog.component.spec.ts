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
      instance_ids: editing ? [3] : [],
      serving_ids: editing ? ["instance:abc"] : [],
      use_case: "vision",
      endpoints: { iris: "team" as const },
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
        // Arrange
        const { fixture, component, existing } = await useCase(editing, "vision");
        fixture.detectChanges();
        await fixture.whenStable();
        expect(api.instances).not.toHaveBeenCalled();
        expect(fixture.nativeElement.textContent).not.toContain("Instances");
        expect(fixture.nativeElement.textContent).not.toContain("No instances available");
        expect(component.useCase).toBe("vision");
        expect(component.userIds).toEqual(editing ? [1, 2] : []);
        expect(fixture.nativeElement.querySelector("input").disabled).toBeTrue();
        expect(fixture.nativeElement.textContent).not.toContain("Delete use case");
        expect(component.endpoints.map((t) => t.name)).toEqual(["iris"]);
        // Act
        component.userIds = [1, 2];
        component.setMode("iris", editing ? "" : "team");
        await component.save();

        // Assert
        expect(api.save).toHaveBeenCalledWith(
          jasmine.objectContaining({
            use_case: "vision",
            instance_ids: existing.instance_ids,
            serving_ids: existing.serving_ids,
            endpoints: editing ? {} : { iris: "team" },
          }),
          editing ? existing : undefined,
        );
      },
    );
  }

  it("shows registered, monitored and team instances for a mixed-case member", async () => {
    // Arrange
    api.list.and.returnValue(
      of([
        {
          ...group,
          use_case: "vision",
          serving_ids: ["instance:west"],
          endpoints: { blue: "team" },
        },
      ]),
    );
    api.instances.and.returnValue(
      of([
        { id: 3, name: "East" },
        { id: "instance:west", name: "West" },
        { id: "instance:blue", name: "blue" },
      ]),
    );
    TestBed.overrideProvider(MAT_DIALOG_DATA, {
      useValue: {
        users: [],
        account: { id: 1, role: " Member ", name: "Kim", instances: ["Local"] },
        access: { direct_endpoints: ["North"], group_endpoints: { vision: ["West", "blue"] } },
      },
    });

    // Act
    const fixture = TestBed.createComponent(AccessGroupsDialogComponent);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    expect(api.instances).toHaveBeenCalledOnceWith(true);
    expect(host.textContent).toContain("Local, North");
    expect(Array.from(host.querySelectorAll("li"), (li) => li.textContent?.trim())).toEqual([
      "East via Vision",
      "West via Vision",
      "blue via Vision",
    ]);
  });

  it("shows None when a viewer has no group assignments", async () => {
    // Arrange
    TestBed.overrideProvider(MAT_DIALOG_DATA, {
      useValue: {
        users: [],
        account: { id: 9, role: "Viewer", name: "Lee", instances: [] },
        access: { direct_endpoints: ["North"], group_endpoints: {} },
      },
    });

    // Act
    const fixture = TestBed.createComponent(AccessGroupsDialogComponent);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    expect(api.instances).toHaveBeenCalledOnceWith(false);
    expect(host.querySelector("ul")).toBeNull();
    expect(host.querySelector("p:last-child")?.textContent).toContain("None");
    expect(host.textContent).toContain("North");
  });

  it("distinguishes servers and serving instances with the same name in the picker", async () => {
    // Arrange
    api.instances.and.returnValue(
      of([
        { id: 3, name: "iris" },
        { id: "instance:abc", name: "iris" },
      ]),
    );
    const { fixture } = await useCase(true);

    // Act
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    expect(host.textContent).toContain("iris · Registered server");
    expect(host.textContent).toContain("iris · Serving instance");
  });

  it("shows the group ID and instance selection without endpoint instructions", async () => {
    // Arrange
    const { fixture, component } = await useCase();
    component.name = "Fraud Detection";

    // Act
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Use case ID · fraud-detection");
    expect(fixture.nativeElement.textContent).not.toContain("endpoint");
    expect(fixture.nativeElement.textContent).toContain("Instances");
  });

  it("saves multiple instances without changing deployment permissions", async () => {
    // Arrange
    api.instances.and.returnValue(
      of([
        { id: 3, name: "East" },
        { id: 4, name: "West" },
      ]),
    );
    const { fixture, component, existing } = await useCase(true);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).not.toContain("iris");
    const selects = fixture.debugElement.queryAll(By.css("mat-select[multiple]"));
    // Act
    selects[1].triggerEventHandler("ngModelChange", [3, 4]);
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({ instance_ids: [3, 4], endpoints: { iris: "team" } }),
      existing,
    );
  });

  it("selects production instances even with no registered servers", async () => {
    // Arrange
    const ids = ["instance:abc", "rollout:vision:prod:blue"];
    api.instances.and.returnValue(
      of([
        { id: ids[0], name: "East" },
        { id: ids[1], name: "Blue" },
      ]),
    );
    const { fixture, component, existing } = await useCase(true);
    fixture.detectChanges();
    expect(api.instances).toHaveBeenCalledWith(true);
    const select = fixture.debugElement.queryAll(By.css("mat-select[multiple]"))[1];
    // Act
    select.triggerEventHandler("ngModelChange", ids);
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({
        instance_ids: [],
        serving_ids: ids,
        endpoints: existing.endpoints,
      }),
      existing,
    );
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

  it("requires a pair only for a governed use case", async () => {
    const { component } = await useCase();
    component.name = "Vision";
    component.governed = ["vision"];
    component.userIds = [1];
    await component.save();
    expect(api.save).not.toHaveBeenCalled();
  });

  it("allows one member to deploy to a Community endpoint", async () => {
    // Arrange
    const { component, fixture } = await useCase(false, "vision");
    component.name = "Vision";
    component.userIds = [1];
    fixture.detectChanges();
    const endpoint = fixture.debugElement.query(By.css("mat-select:not([multiple])"));

    // Act
    endpoint.triggerEventHandler("ngModelChange", "team");
    await component.save();

    // Assert
    expect(component.endpoints.map((t) => t.name)).toEqual(["iris"]);
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({ endpoints: { iris: "team" } }),
      undefined,
    );
  });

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
