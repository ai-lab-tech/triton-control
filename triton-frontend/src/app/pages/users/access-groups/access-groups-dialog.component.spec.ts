import { TestbedHarnessEnvironment } from "@angular/cdk/testing/testbed";
import { HttpErrorResponse } from "@angular/common/http";
import { TestBed } from "@angular/core/testing";
import { By } from "@angular/platform-browser";
import { MatAutocompleteHarness } from "@angular/material/autocomplete/testing";
import { MAT_DIALOG_DATA, MatDialogRef } from "@angular/material/dialog";
import { of, throwError } from "rxjs";
import { ModelImportService } from "../../../api/generated";
import { AccessGroupsApiService } from "./access-groups-api.service";
import { AccessGroupsPanelComponent } from "./access-groups-panel.component";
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

  async function useCase(editing = false, taken = false) {
    const existing = {
      ...group,
      user_ids: [1, 2],
      instance_ids: editing ? [3] : [],
      serving_ids: editing ? ["instance:abc"] : [],
      use_case: "vision",
      endpoints: { iris: "team" as const },
    };
    api.list.and.returnValue(of(editing || taken ? [existing] : []));
    api.save.and.returnValue(of(existing));
    TestBed.overrideProvider(MAT_DIALOG_DATA, {
      useValue: {
        users: [],
        useCase: true,
        groupId: editing ? group.id : undefined,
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

  it("explains when a group can only monitor an instance", async () => {
    // Arrange
    const instance = { id: "instance:abc", name: "iris", catalog: "vision" };
    api.instances.and.returnValue(of([instance]));
    const { component } = await useCase();

    // Act
    component.name = "Support";

    // Assert
    expect(component.instanceLabel(instance)).toBe("iris · View only unless models are shared");
  });

  for (const editing of [true, false]) {
    it("uses a single picker for " + (editing ? "existing" : "new") + " groups", async () => {
      // Arrange
      const { fixture, component, existing } = await useCase(editing);
      // Act
      fixture.detectChanges();
      await fixture.whenStable();

      // Assert
      expect(api.instances).toHaveBeenCalledOnceWith(true);
      expect(fixture.nativeElement.querySelectorAll("mat-select[multiple]").length).toBe(2);
      expect(fixture.nativeElement.querySelector("mat-select:not([multiple])")).toBeNull();
      expect(component.instanceIds).toEqual(
        editing ? [...existing.instance_ids, ...existing.serving_ids] : [],
      );
    });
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
    const fixture = TestBed.createComponent(AccessGroupsPanelComponent);

    // Act
    const result = fixture.componentInstance.assignments(
      { id: 1, role: " Member ", instances: ["Local"] },
      { direct_endpoints: ["North"], group_endpoints: { vision: ["West", "blue"] } },
    );

    // Assert
    expect(api.instances).toHaveBeenCalledOnceWith(true);
    expect(result.direct).toEqual(["Local", "North"]);
    expect(result.rows).toEqual([
      {
        name: "Vision",
        instances: ["blue", "East", "West"],
        modes: new Map([
          ["West", "View only"],
          ["blue", "View only"],
        ]),
        sources: new Map(),
      },
    ]);
    expect(result.count).toBe(5);
  });

  it("keeps viewer direct access when there are no group assignments", () => {
    // Arrange
    const fixture = TestBed.createComponent(AccessGroupsPanelComponent);

    // Act
    const result = fixture.componentInstance.assignments(
      { id: 9, role: "Viewer", instances: [] },
      { direct_endpoints: ["North"], group_endpoints: {} },
    );

    // Assert
    expect(result.rows).toEqual([]);
    expect(result.direct).toEqual(["North"]);
    expect(result.count).toBe(1);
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

  it("shows the name and permission of each selected instance before saving", async () => {
    // Arrange
    api.instances.and.returnValue(
      of([
        { id: 3, name: "East" },
        { id: "instance:abc", name: "West", catalog: "vision" },
      ]),
    );
    const { fixture } = await useCase(true);

    // Act
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    // Assert
    expect(host.querySelector("mat-select-trigger")?.textContent).toContain("2 selected");
    expect(
      Array.from(host.querySelectorAll(".selection strong"), (item) => item.textContent?.trim()),
    ).toEqual(["East", "West"]);
    expect(
      Array.from(host.querySelectorAll(".selection small"), (el) => el.textContent?.trim()),
    ).toEqual(["View only", "Deploy, scale & stop"]);
  });

  it("shows instance selection without technical IDs", async () => {
    // Arrange
    const { fixture, component } = await useCase();
    component.name = "Fraud Detection";

    // Act
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).not.toContain("fraud-detection");
    expect(fixture.nativeElement.textContent).not.toContain("endpoint");
    expect(fixture.nativeElement.textContent).toContain("Instances");
  });

  it("saves the selected instances without a separate endpoint policy", async () => {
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
      jasmine.objectContaining({ instance_ids: [3, 4], serving_ids: [] }),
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
      }),
      existing,
    );
  });

  it("keeps distinct catalog keys when selecting an existing use case", async () => {
    const { component, fixture } = await useCase();
    component.existing = ["qa-existing", "qa--existing"];
    const input =
      await TestbedHarnessEnvironment.loader(fixture).getHarness(MatAutocompleteHarness);
    await input.enterText("qa--e");
    await input.selectOption({ text: "qa--existing" });

    expect(fixture.nativeElement.querySelector("p strong").textContent).toBe("qa--existing");
    const legacy = { id: "instance:legacy", name: "legacy", catalog: "qa--existing" };
    component.instanceIds = [legacy.id];
    expect(component.permission(legacy)).toBe("Deploy, scale & stop");
    expect(component.permission({ ...legacy, catalog: "qa-existing" })).toBe(
      "View only unless models are shared",
    );
    await component.save();

    expect(api.save).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({ use_case: "qa--existing", serving_ids: [legacy.id] }),
      undefined,
    );
  });

  it("derives the use case key from the display name", async () => {
    // Arrange
    const { component, fixture } = await useCase();
    component.existing = ["vision-quality"];
    component.name = "  Vision & Quality!! ";
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector("p strong").textContent).toBe("vision-quality");

    // Act
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({ use_case: "vision-quality" }),
      undefined,
    );
  });

  it("marks governed and registered instances as read-only in the picker", async () => {
    // Arrange
    const { component } = await useCase();
    // Act
    component.name = "Vision";
    // Assert
    expect(
      component.instanceLabel({ id: "rollout:vision:prod:blue", name: "blue", catalog: "vision" }),
    ).toBe("blue · Governed · view only");
    expect(component.instanceLabel({ id: 3, name: "East" })).toBe("East · View only");
  });

  it("transliterates group names", async () => {
    // Arrange
    const { component } = await useCase();

    // Act
    component.name = "Ärzte Süd";

    // Assert
    expect(component.useCase).toBe("aerzte-sued");
  });

  it("blocks an invalid group key", async () => {
    // Arrange
    const { component, fixture } = await useCase();
    component.name = "!!!";
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    // Act
    await component.save();
    // Assert
    expect(api.save).not.toHaveBeenCalled();
    expect(fixture.nativeElement.textContent).toContain("Use letters or digits");
    expect(fixture.nativeElement.textContent).toContain("activate a member account");
  });

  it("explains an existing catalog collision before creating the group", async () => {
    // Arrange
    const { component, fixture } = await useCase(false, true);

    // Act
    component.name = "Vísion!";
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    await component.save();

    // Assert
    expect(api.save).not.toHaveBeenCalled();
    expect(fixture.nativeElement.textContent).toContain("This name maps to “Vision”");
    expect(
      fixture.nativeElement.querySelector("mat-dialog-actions button[mat-flat-button]").disabled,
    ).toBeTrue();
  });

  it("does not submit a rename while deletion is awaiting confirmation", async () => {
    // Arrange
    const { component } = await useCase(true);
    component.name = "Updated name";
    component.confirmingDelete = true;

    // Act
    await component.save();

    // Assert
    expect(api.save).not.toHaveBeenCalled();
    expect(dialog.close).not.toHaveBeenCalled();
  });

  it("renames a group without moving it to a new catalog", async () => {
    // Arrange
    const { component, existing } = await useCase(true);
    component.name = "Team Vision";
    // Act
    await component.save();
    // Assert
    expect(api.save).toHaveBeenCalledWith(
      jasmine.objectContaining({ name: "Team Vision", use_case: "vision" }),
      existing,
    );
  });

  it("requires a pair only for a governed use case", async () => {
    // Arrange
    const { component } = await useCase();
    component.name = "Vision";
    component.governed = ["vision"];
    component.userIds = [1];
    // Act
    await component.save();
    // Assert
    expect(api.save).not.toHaveBeenCalled();
  });

  it("assigns an instance to a single member without a second permission step", async () => {
    // Arrange
    const { component } = await useCase();
    component.name = "Vision";
    component.userIds = [1];
    component.instanceIds = ["instance:abc"];

    // Act
    await component.save();

    // Assert
    expect(api.save).toHaveBeenCalledWith(
      {
        name: "Vision",
        use_case: "vision",
        user_ids: [1],
        instance_ids: [],
        serving_ids: ["instance:abc"],
      },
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
