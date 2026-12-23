import { appendFileSync } from "node:fs";
import type { Reporter, TestCase, TestResult, TestStep } from "@playwright/test/reporter";

export default class TimingReporter implements Reporter {
  private rows: string[] = [];

  private record(test: TestCase, name: string, milliseconds: number) {
    const project = test.parent.project()?.name;
    if (project === "status") return;
    this.rows.push(`| ${project} | ${name} | ${(milliseconds / 1000).toFixed(1)} |`);
  }

  onStepEnd(test: TestCase, _result: TestResult, step: TestStep) {
    if (step.category === "hook" && step.title === "Before Hooks" && step.duration >= 1000)
      this.record(test, "Before hooks", step.duration);
  }

  onTestEnd(test: TestCase, result: TestResult) {
    this.record(test, `${test.title} (${result.status})`, result.duration);
  }

  onEnd() {
    if (!this.rows.length) return;
    const report = [
      `### Playwright · ${process.env.PLUGIN_SMOKE_PHASE || "baseline"} (parallel times overlap)`,
      "",
      "| Workspace | Test | Seconds |",
      "| --- | --- | ---: |",
      ...this.rows,
      "",
      "",
    ].join("\n");
    console.log(report);
    if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, report);
  }
}
