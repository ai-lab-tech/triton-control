import { formatPercent } from "@angular/common";
import { inject, LOCALE_ID, Pipe, PipeTransform } from "@angular/core";

@Pipe({ name: "validationMetric" })
export class ValidationMetricPipe implements PipeTransform {
  private readonly locale = inject(LOCALE_ID);

  transform(value: string, unit: string): string {
    if (unit === "decision" && value === "1") return "Accepted";
    if (unit === "decision" && value === "0") return "Rejected";
    if (unit === "ratio" && Number.isFinite(Number(value))) {
      return formatPercent(Number(value), this.locale, "1.0-10");
    }
    return value + " " + unit;
  }
}
