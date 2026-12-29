import { TestBed } from "@angular/core/testing";
import { Subject } from "rxjs";
import { ErrorLogEvent, ErrorLogReporterService } from "../../shared/error-log-reporter.service";
import { ErrorLogsPageComponent } from "./error-logs-page.component";

describe("Error logs", () => {
  const entry: ErrorLogEvent = {
    id: 1,
    source: "backend",
    message: "Timeout",
    level: "error",
    created_at: "2026-01-01",
  };
  function setup() {
    const first = new Subject<ErrorLogEvent[]>(),
      second = new Subject<ErrorLogEvent[]>();
    const list = jasmine.createSpy().and.returnValues(first, second);
    TestBed.configureTestingModule({
      imports: [ErrorLogsPageComponent],
      providers: [{ provide: ErrorLogReporterService, useValue: { list } }],
    });
    const fixture = TestBed.createComponent(ErrorLogsPageComponent);
    fixture.detectChanges();
    return { fixture, page: fixture.componentInstance, first, second };
  }
  it("keeps the active source when the earlier request finishes last", () => {
    const { page, first, second } = setup();
    page.selectSource("frontend");
    second.next([]);
    first.next([entry]);
    expect(page.events()).toEqual([]);
  });
  it("shows a load failure without an empty result message", () => {
    const { fixture, first } = setup();
    first.error(new Error("offline"));
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector("[role=alert]").textContent).toContain("Refresh");
    expect(fixture.nativeElement.textContent).not.toContain("No captured errors");
  });
  it("opens details via a native button and clears them on filter change", () => {
    const { fixture, page, first } = setup();
    first.next([entry]);
    first.complete();
    fixture.detectChanges();
    fixture.nativeElement.querySelector("button.inspect").click();
    expect(page.selected()).toEqual(entry);
    page.selectSource("frontend");
    expect(page.selected()).toBeNull();
    expect(page.events()).toEqual([]);
  });
});
