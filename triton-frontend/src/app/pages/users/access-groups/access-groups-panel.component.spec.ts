import { TestBed } from "@angular/core/testing";
import { MatDialog } from "@angular/material/dialog";
import { of, Subject } from "rxjs";
import { AccessGroupsApiService } from "./access-groups-api.service";
import { AccessGroupsPanelComponent } from "./access-groups-panel.component";
import { AccessGroupsDialogComponent } from "./access-groups-dialog.component";

describe("AccessGroupsPanelComponent", () => {
  function setup(east = "East", west = "West") {
    const viewer = {
      id: "old",
      name: "Readers",
      user_ids: [1],
      instance_ids: [3],
      revision: 1,
      use_case: null,
    };
    const team = {
      ...viewer,
      id: "new",
      name: "Vision",
      use_case: "vision",
      instance_ids: [3],
      serving_ids: ["instance:west"],
      endpoints: { iris: "team" },
    };
    const api = {
      instances: () =>
        of([
          { id: 3, name: east },
          { id: "instance:west", name: west, catalog: "vision" },
        ]),
      list: jasmine.createSpy().and.returnValues(of([viewer, team]), of([team])),
    };
    const dialog = { open: jasmine.createSpy().and.returnValue({ afterClosed: () => of(true) }) };
    TestBed.configureTestingModule({
      imports: [AccessGroupsPanelComponent],
      providers: [
        { provide: AccessGroupsApiService, useValue: api },
        { provide: MatDialog, useValue: dialog },
      ],
    });
    const fixture = TestBed.createComponent(AccessGroupsPanelComponent);
    fixture.componentRef.setInput("users", [{ id: 1, name: "Kim" }]);
    fixture.detectChanges();
    return { fixture, dialog, api, host: fixture.nativeElement as HTMLElement };
  }

  it("tracks same-name instances by ID when one grant is removed", () => {
    // Arrange
    const { fixture, host } = setup("iris", "iris");
    const panel = fixture.componentInstance;
    const chips = () =>
      Array.from(host.querySelectorAll('table[aria-label="Use case groups"] .instance'));
    const before = chips();

    // Act
    panel.groups.set([{ ...panel.useCases()[0], instance_ids: [] }]);
    fixture.detectChanges();

    // Assert
    expect(before.map((chip) => chip.firstChild?.textContent?.trim())).toEqual([
      "iris · Registered server",
      "iris · Serving instance",
    ]);
    expect(before[0].querySelector("small")?.textContent?.trim()).toBe("View only");
    expect(before[1].querySelector("small")?.textContent?.trim()).toBe("Deploy, scale & stop");
    expect(chips().length).toBe(1);
    expect(chips()[0]).toBe(before[1]);
  });

  it("ignores legacy profile grants when determining deployment access", () => {
    // Arrange
    const panel = setup().fixture.componentInstance;
    const user = { id: 1, role: "member", instances: [] };
    const access = { group_endpoints: { new: ["West"] }, groups: ["ops"] };

    // Act
    const normal = panel.assignments(user, access).rows[0];
    const viaProfile = panel.assignments(user, { ...access, profile_catalogs: ["vision"] }).rows[0];
    const viewer = panel.assignments({ ...user, role: "viewer" }, access).rows[0];

    // Assert
    expect(normal.modes.get("West")).toBe("View only");
    expect(viaProfile.modes.get("West")).toBe("View only");
    expect(viaProfile.sources.has("West")).toBeFalse();
    expect(normal.sources.has("West")).toBeFalse();
    expect(viewer.modes.get("West")).toBeUndefined();
  });

  it("does not infer deployment permission from an unknown direct assignment", () => {
    // Arrange
    const panel = setup().fixture.componentInstance;

    // Act
    const grants = panel.assignments(
      { id: 1, role: "member", instances: [] },
      { direct_endpoints: ["removed"] },
    );

    // Assert
    expect(grants.directModes.get("removed")).toBe("Access unknown");
  });

  it("separates direct, own-group and cross-group permissions for one instance", () => {
    // Arrange
    const panel = setup().fixture.componentInstance;
    const team = panel.useCases()[0];
    panel.groups.set([team, { ...team, id: "ops", name: "Ops", use_case: "ops" }]);

    // Act
    const result = panel.assignments(
      { id: 1, role: "member", instances: [] },
      {
        groups: ["vision", "ops"],
        direct_endpoints: ["West"],
        group_endpoints: { new: ["West"], ops: ["West"] },
      },
    );

    // Assert
    expect(result.directModes.get("West")).toBe("Deploy & scale");
    const own = result.rows.find((row) => row.name === "Vision")!;
    expect(own.modes.get("West")).toBe("Deploy, scale & stop");
    expect(own.sources.has("West")).toBeFalse();
    expect(result.rows.find((row) => row.name === "Ops")!.sources.get("West")).toBe("Group access");
    expect(result.count).toBe(2);
  });

  it("keeps the edit trigger focused and prevents reopening while refreshing", () => {
    // Arrange
    const { fixture, dialog, api, host } = setup();
    const pending = new Subject<never>();
    api.list.and.returnValue(pending);
    const trigger = host.querySelector<HTMLButtonElement>('[aria-label="Edit Vision"]')!;
    trigger.focus();

    // Act
    trigger.click();
    fixture.detectChanges();
    trigger.click();

    // Assert
    expect(document.activeElement).toBe(trigger);
    expect(trigger.getAttribute("aria-disabled")).toBe("true");
    expect(dialog.open).toHaveBeenCalledTimes(1);
  });

  it("opens a legacy group in viewer mode and refreshes after revocation", () => {
    // Arrange
    const { fixture, dialog, host } = setup();
    const changed = jasmine.createSpy();
    fixture.componentInstance.changed.subscribe(changed);

    // Act
    host.querySelector<HTMLButtonElement>('[aria-label="Edit Readers"]')!.click();
    fixture.detectChanges();

    // Assert
    expect(dialog.open).toHaveBeenCalledWith(
      AccessGroupsDialogComponent,
      jasmine.objectContaining({
        data: jasmine.objectContaining({ groupId: "old", useCase: false }),
      }),
    );
    expect(host.textContent).not.toContain("Readers");
    expect(
      Array.from(host.querySelectorAll(".instance"), (el) => el.firstChild?.textContent?.trim()),
    ).toEqual(["East", "West"]);
    expect(host.textContent).not.toContain("iris");
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it("opens a use case in instance management mode", () => {
    // Arrange
    const { dialog, host } = setup();

    // Act
    host.querySelector<HTMLButtonElement>('[aria-label="Edit Vision"]')!.click();

    // Assert
    expect(dialog.open.calls.mostRecent().args[1].data).toEqual(
      jasmine.objectContaining({ groupId: "new", useCase: true }),
    );
  });
});
