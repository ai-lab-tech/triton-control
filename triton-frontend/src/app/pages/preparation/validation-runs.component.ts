import { DatePipe, formatNumber, JsonPipe, TitleCasePipe } from "@angular/common";
import {
  Component,
  computed,
  ElementRef,
  inject,
  input,
  LOCALE_ID,
  viewChild,
  viewChildren,
} from "@angular/core";
import { MatButtonModule } from "@angular/material/button";
import type { ValidationAttempt } from "./preparation-api.service";
import { ReviewTextPipe } from "./answer-review.component";
import { ValidationMetricPipe } from "./validation-metric.pipe";

const operators: Record<string, string> = { gte: "≥", lte: "≤", eq: "=" };
export function criterionOperator(operator: string): string {
  return operators[operator] ?? operator;
}

@Component({
  selector: "app-validation-runs",
  imports: [
    ReviewTextPipe,
    DatePipe,
    JsonPipe,
    TitleCasePipe,
    MatButtonModule,
    ValidationMetricPipe,
  ],
  templateUrl: "./validation-runs.component.html",
  styleUrl: "./validation-runs.component.scss",
})
export class ValidationRunsComponent {
  readonly attempts = input.required<ValidationAttempt[]>();
  readonly reviewing = input(false);
  private readonly history = viewChild.required<ElementRef<HTMLDetailsElement>>("history");
  readonly selectedIdentity = input("");
  readonly passingAttempt = input<string | null>(null);
  readonly criterionOperator = criterionOperator;
  private readonly locale = inject(LOCALE_ID);
  private readonly runDetails = viewChildren<ElementRef<HTMLDetailsElement>>("attempt");

  readonly ordered = computed(() =>
    [...this.attempts()].sort(
      (left, right) =>
        (Date.parse(right.created_at ?? "") || 0) - (Date.parse(left.created_at ?? "") || 0),
    ),
  );
  private readonly matching = computed(() =>
    this.ordered().filter((run) => run.result.manifestDigest === this.selectedIdentity()),
  );
  readonly latest = computed(() =>
    this.selectedIdentity() ? this.matching()[0] : this.ordered()[0],
  );
  readonly comparison = computed(() => {
    const latest = this.latest();
    const previous = this.matching()[1];
    if (!this.selectedIdentity() || !latest || !previous) return null;
    const latestMetrics = latest.result.report?.metrics ?? [];
    const previousMetrics = previous.result.report?.metrics ?? [];
    const metrics = latestMetrics.flatMap((metric) => {
      const match = previousMetrics.find(
        ({ criterion }) =>
          criterion.metric === metric.criterion.metric &&
          criterion.unit === metric.criterion.unit &&
          criterion.operator === metric.criterion.operator &&
          criterion.threshold === metric.criterion.threshold,
      );
      return match
        ? [
            {
              latest: metric,
              previous: match,
              delta: this.formatDelta(metric.value, match.value, metric.criterion.unit),
            },
          ]
        : [];
    });
    return metrics.length ? { latest, previous, metrics } : null;
  });

  hasInspectableDetails(run: ValidationAttempt): boolean {
    return !["pending", "running"].includes(run.state) || !!run.result.report;
  }

  private formatDelta(latestValue: string, previousValue: string, unit: string): string {
    if (unit === "decision") return "";
    const latestNum = Number(latestValue);
    const previousNum = Number(previousValue);
    if (!Number.isFinite(latestNum) || !Number.isFinite(previousNum)) return "";
    const diff = Number((latestNum - previousNum).toPrecision(12));
    if (diff === 0) return "No change";
    const sign = diff > 0 ? "+" : "−";
    const magnitude = Math.abs(diff) * (unit === "ratio" ? 100 : 1);
    const label =
      unit === "ratio" ? (magnitude === 1 ? "percentage point" : "percentage points") : unit;
    return `${sign}${formatNumber(magnitude, this.locale, "1.0-12")} ${label}`;
  }

  status(run: ValidationAttempt): string {
    if (run.state === "pending") return "Queued";
    if (run.state === "running") return "Running";
    if (run.state === "cancelled") return "Cancelled";
    const status = run.result.report?.status ?? run.result.outcome;
    if (status === "awaiting_review") return "Awaiting review";
    if (status === "unsupported") return "Unsupported";
    if (status === "error") return "Error";
    if (status === "failed" || run.state === "failed") return "Failed";
    if (status === "passed" && run.state === "succeeded") return "Passed";
    return run.state.charAt(0).toUpperCase() + run.state.slice(1);
  }

  message(run: ValidationAttempt): string {
    return run.message?.trim().toLowerCase() === this.status(run).toLowerCase() ? "" : run.message;
  }

  diagnosticLink(uri?: string): string | null {
    if (!uri) return null;
    try {
      const url = new URL(uri);
      return url.protocol === "https:" && !url.username && !url.password && !url.search && !url.hash
        ? url.href
        : null;
    } catch {
      return null;
    }
  }

  openRun(run: ValidationAttempt): void {
    const details = this.runDetails().find(
      (reference) => reference.nativeElement.dataset["runId"] === run.id,
    )?.nativeElement;
    if (!details) return;
    this.history().nativeElement.open = true;
    details.open = true;
    details.querySelector("summary")?.focus();
  }
}
