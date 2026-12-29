import { TestBed } from "@angular/core/testing";
import { of, Subject, throwError } from "rxjs";
import { ErrorLogEvent, ErrorLogReporterService } from "../../shared/error-log-reporter.service";
import { ErrorLogsPageComponent } from "./error-logs-page.component";

describe("Production error logs", () => {
  it("supports a native details button and never shows stale or empty results on failure", () => {
    const row: ErrorLogEvent = {
      id: 1,
      source: "frontend",
      message: "Lost connection",
      level: "error",
      created_at: "2026-01-02",
    };
    const pending = new Subject<ErrorLogEvent[]>();
    const list = jasmine.createSpy().and.returnValues(
      of([row]),
      pending,
      throwError(() => new Error()),
    );
    TestBed.configureTestingModule({
      imports: [ErrorLogsPageComponent],
      providers: [{ provide: ErrorLogReporterService, useValue: { list } }],
    });
    const fixture = TestBed.createComponent(ErrorLogsPageComponent);
    fixture.detectChanges();
    fixture.nativeElement.querySelector("button.open-event").click();
    expect(fixture.componentInstance.selected()).toBe(row);
    fixture.componentInstance.refresh();
    fixture.componentInstance.selectSource("backend");
    pending.next([row]);
    fixture.detectChanges();
    expect(fixture.componentInstance.selected()).toBeNull();
    expect(fixture.nativeElement.textContent).not.toContain("Lost connection");
    expect(fixture.nativeElement.textContent).not.toContain("No captured errors.");
    expect(fixture.nativeElement.querySelector("[role=alert]").textContent).toContain("Refresh");
  });
});
