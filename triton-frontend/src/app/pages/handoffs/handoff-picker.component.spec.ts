import { TestBed, fakeAsync, tick } from "@angular/core/testing";
import { provideRouter } from "@angular/router";
import { of, throwError } from "rxjs";
import { PreparationApiService } from "../preparation/preparation-api.service";
import { HandoffPickerComponent } from "./handoff-picker.component";

describe("Handoff picker", () => {
  function setup() {
    const queue = jasmine.createSpy("queue").and.returnValue(of([]));
    TestBed.configureTestingModule({
      imports: [HandoffPickerComponent],
      providers: [provideRouter([]), { provide: PreparationApiService, useValue: { queue } }],
    });
    const fixture = TestBed.createComponent(HandoffPickerComponent);
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const click = (label: string) =>
      Array.from(host.querySelectorAll("button"))
        .find((b) => b.textContent?.includes(label))!
        .click();
    return { fixture, page: fixture.componentInstance, queue, click };
  }

  it("debounces searches and cancels superseded queries", fakeAsync(() => {
    // Arrange
    const { page, queue } = setup();
    page.load("ir", 0, 250);
    tick(200);

    // Act
    page.load(" iris ", 0, 250);
    tick(250);

    // Assert
    expect(queue).toHaveBeenCalledOnceWith(0, "handoffs", "iris");
  }));

  for (const [label, offset, expected] of [
    ["Older", 0, 50],
    ["Newer", 50, 0],
  ] as const) {
    it("loads the " + label + " page", () => {
      // Arrange
      const { fixture, page, queue, click } = setup();
      queue.and.returnValue(
        of(
          Array.from({ length: 50 }, (_, id) => ({
            task: { id },
            source: { handoff_id: String(id) },
          })),
        ),
      );
      page.load("", offset);
      fixture.detectChanges();

      // Act
      click(label);

      // Assert
      expect(queue.calls.mostRecent().args).toEqual([expected, "handoffs", ""]);
    });
  }

  it("retries the same page after an error", () => {
    // Arrange
    const { fixture, page, queue, click } = setup();
    queue.and.returnValues(
      throwError(() => new Error("offline")),
      of([]),
    );
    page.load("", 50);
    fixture.detectChanges();

    // Act
    click("Retry");

    // Assert
    expect(queue.calls.mostRecent().args).toEqual([50, "handoffs", ""]);
    expect(page.failed()).toBeFalse();
  });

  it("links an instance draft without navigating away", () => {
    // Arrange
    const { fixture, page, queue, click } = setup();
    fixture.componentRef.setInput("linkOnly", true);
    queue.and.returnValue(of([{ task: { id: 42, title: "Iris" }, source: { handoff_id: "old" } }]));
    const emit = spyOn(page.selected, "emit");
    page.load("");
    fixture.detectChanges();

    // Act
    click("Iris");

    // Assert
    expect(emit).toHaveBeenCalledOnceWith({ id: "old", title: "Iris" });
  });
});
