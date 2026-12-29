import { TestBed } from "@angular/core/testing";
import { MatDialog } from "@angular/material/dialog";
import { of } from "rxjs";
import { AccessGroupsApiService } from "./access-groups-api.service";
import { AccessGroupsPanelComponent } from "./access-groups-panel.component";
import { AccessGroupsDialogComponent } from "./access-groups-dialog.component";

describe("AccessGroupsPanelComponent", () => {
  function setup() {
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
          { id: 3, name: "East" },
          { id: "instance:west", name: "West" },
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
    return { fixture, dialog, host: fixture.nativeElement as HTMLElement };
  }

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
    expect(Array.from(host.querySelectorAll(".instance"), (el) => el.textContent?.trim())).toEqual([
      "East",
      "West",
    ]);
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
