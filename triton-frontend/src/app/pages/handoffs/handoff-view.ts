import type { HandoffReceipt } from "./handoffs-api.service";

export function verifiedInputs(item: HandoffReceipt) {
  const sources =
    "files" in item.source
      ? item.source.files.map((file) => ({ label: `Model · ${file.file.path}`, value: file }))
      : [{ label: "Model", value: item.source }];
  return [
    ...sources,
    { label: "Evaluation dataset", value: item.dataset },
    { label: "Baseline", value: item.baseline },
  ];
}

export function hasBlockingInputs(item: HandoffReceipt): boolean {
  return item.task.blocked_reasons.some((reason) => reason.startsWith("missing_input:"));
}

export function hasUnversionedInputs(receipt: HandoffReceipt): boolean {
  const source = "files" in receipt.source ? receipt.source.files : [receipt.source];
  return [...source, receipt.dataset, receipt.baseline].some((input) => input?.version_id === null);
}

export function taskStateLabel(state: string): string {
  return (
    (
      {
        queued: "Queued",
        claimed: "Assigned",
        awaiting_information: "Awaiting information",
      } as Record<string, string>
    )[state] ?? state.charAt(0).toUpperCase() + state.slice(1).replaceAll("_", " ")
  );
}

export function inputLabel(name: string) {
  return (
    (
      {
        evaluation_dataset: "Evaluation dataset",
        baseline: "Baseline",
        expected_behavior: "Expected behavior",
        acceptance_criteria: "Acceptance criteria",
      } as Record<string, string>
    )[name] ?? name
  );
}
