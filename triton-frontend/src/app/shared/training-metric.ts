export function trainingMetricLabel(metric?: string | null): string {
  switch (metric) {
    case "holdout_accuracy":
      return "Holdout accuracy";
    case "test_accuracy":
      return "Test accuracy";
    case "val_accuracy":
      return "Validation accuracy";
    default:
      return "Accuracy";
  }
}
