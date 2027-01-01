import { TestBed } from "@angular/core/testing";
import type { ValidationAttempt } from "./preparation-api.service";
import { ValidationRunsComponent } from "./validation-runs.component";

const accuracy = { metric: "accuracy", operator: "gte", threshold: "0.95", unit: "ratio" };
const latency = { metric: "p95_latency", operator: "lte", threshold: "40", unit: "ms" };

function attempt(id: string, created_at: string, manifestDigest = "inputs"): ValidationAttempt {
  return {
    id,
    kind: "candidate.validation",
    target: "task-1",
    cancel_requested: false,
    created_at,
    state: "failed",
    message: "Accuracy below threshold",
    result: {
      manifestDigest,
      report: {
        status: "failed",
        metrics: [
          { criterion: accuracy, value: id === "latest" ? "0.91" : "0.89", passed: false },
          { criterion: latency, value: "30", passed: true },
        ],
      },
    },
  };
}

describe("Validation run evidence", () => {
  function setup(attempts: ValidationAttempt[], identity = "inputs") {
    const fixture = TestBed.createComponent(ValidationRunsComponent);
    fixture.componentRef.setInput("attempts", attempts);
    fixture.componentRef.setInput("selectedIdentity", identity);
    fixture.detectChanges();
    return fixture;
  }

  it("shows saved verdicts and reasons alongside their original answers", () => {
    // Arrange
    const run = attempt("review", "2026-01-03T10:00:00Z");
    run.result.reviewExamples = [
      { input: { prompt: ["Capital of France?"] }, answer: { text: "Paris" } },
      { input: { prompt: ["Capital of Italy?"] }, answer: { text: "Madrid" } },
    ];
    run.result.answerDecisions = [
      { passed: true, comment: "" },
      { passed: false, comment: "Wrong city" },
    ];
    const fixture = setup([run]);
    const host = fixture.nativeElement as HTMLElement;

    // Act
    host.querySelector<HTMLDetailsElement>(".attempt-disclosure")!.open = true;
    const cases = host.querySelectorAll(".feedback li");

    // Assert
    expect(cases[0].textContent).toContain("Accepted");
    expect(cases[1].textContent).toContain("Rejected");
    expect(cases[1].textContent).toContain("Wrong city");
    expect(cases[1].textContent).toContain("Madrid");
  });

  it("shows the latest selected result and compares two metrics with the previous matching run", () => {
    // Arrange
    const newest = attempt("latest", "2026-01-03T10:00:00Z");
    const prior = attempt("prior", "2026-01-01T10:00:00Z");
    const different = attempt("different", "2026-01-04T10:00:00Z", "changed");
    const fixture = setup([prior, different, newest]);
    const host = fixture.nativeElement as HTMLElement;

    // Act
    host.querySelector<HTMLDetailsElement>(".run-comparison")!.open = true;

    // Assert
    expect(host.querySelector(".latest-run")?.textContent).toContain("91%");
    expect(host.querySelector(".latest-run")?.textContent).toContain("95%");
    expect(host.querySelector(".run-comparison")?.textContent).toContain("89%");
    expect(host.querySelector(".run-comparison")?.textContent).toContain("+2 percentage points");
    expect(host.querySelector(".run-comparison")?.textContent).toContain("30 ms");
    expect(host.querySelector(".run-comparison")?.textContent).toContain("No change");
    expect(host.querySelectorAll(".run-comparison tbody tr").length).toBe(2);
  });

  it("reports a one-point decline and a latency increase in their own units", () => {
    // Arrange
    const latest = attempt("latest", "2026-01-03T10:00:00Z");
    const prior = attempt("prior", "2026-01-01T10:00:00Z");
    prior.result.report!.metrics![0].value = "0.92";
    prior.result.report!.metrics![1].value = "27.5";

    // Act
    const fixture = setup([latest, prior]);
    const changes = (fixture.nativeElement as HTMLElement).querySelectorAll(
      ".run-comparison td:last-child",
    );

    // Assert
    expect(changes[0].textContent).toContain("−1 percentage point");
    expect(changes[1].textContent).toContain("+2.5 ms");
  });

  it("hides the empty details trigger while a validation run is still queued or running", () => {
    // Arrange
    const running: ValidationAttempt = {
      ...attempt("running-1", "2026-01-04T10:00:00Z"),
      state: "running",
      message: "",
      result: { manifestDigest: "inputs" },
    };

    // Act
    const fixture = setup([running]);
    const host = fixture.nativeElement as HTMLElement;

    // Assert
    expect(host.querySelector(".latest-run")?.textContent).toContain("Running");
    expect(host.querySelector(".latest-run button")).toBeNull();
  });

  it("excludes comparisons and selected-result claims when a test has different inputs", () => {
    // Arrange
    const fixture = setup([
      attempt("latest", "2026-01-03T10:00:00Z"),
      attempt("different", "2026-01-02T10:00:00Z", "changed"),
    ]);
    const host = fixture.nativeElement as HTMLElement;
    expect(host.querySelector(".run-comparison")).toBeNull();

    // Act
    fixture.componentRef.setInput("selectedIdentity", "untested");
    fixture.detectChanges();

    // Assert
    expect(host.querySelector(".latest-run")).toBeNull();
    expect(host.querySelector(".history-note")?.textContent).toContain(
      "No runs for the selected test",
    );
    expect(host.querySelectorAll(".attempt-disclosure").length).toBe(2);
  });

  it("opens and focuses failed run diagnostics and only links credential-free HTTPS artifacts", () => {
    // Arrange
    const latest = attempt("latest", "2026-01-03T10:00:00Z");
    latest.result.report!.errors = [
      { code: "missing-metric", diagnostic: { uri: "https://artifacts.example.test/failure" } },
      { code: "runner-failure", diagnostic: { uri: "s3://artifacts/failure" } },
      { code: "timeout", diagnostic: { uri: "https://artifacts.example.test/failure?download=1" } },
    ];
    const fixture = setup([latest]);
    const host = fixture.nativeElement as HTMLElement;
    const run = host.querySelector<HTMLDetailsElement>(".attempt-disclosure")!;

    // Act
    host.querySelector<HTMLButtonElement>(".latest-run button")!.click();

    // Assert
    expect(run.open).toBeTrue();
    expect(document.activeElement).toBe(run.querySelector("summary"));
    expect(host.querySelector(".diagnostics")?.textContent).toContain("Runner Failure");
    expect(
      Array.from(host.querySelectorAll<HTMLAnchorElement>(".diagnostics a"), (a) => a.href),
    ).toEqual(["https://artifacts.example.test/failure"]);
  });
});
