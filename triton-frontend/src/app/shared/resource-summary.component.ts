import { Component, computed, input } from "@angular/core";

import { DEVELOPMENT_MAX_COPIES, validCopies } from "./capacity";

// Multiply decimal digits before restoring the point so large byte counts stay exact.
function multiply(value: string, copies: number, extraPlaces = 0): string {
  const [whole, fraction = ""] = value.split(".");
  const places = fraction.length + extraPlaces;
  const digits = String(BigInt(whole + fraction) * BigInt(copies)).padStart(places + 1, "0");
  if (!places) return digits;
  const tail = digits.slice(-places).replace(/0+$/, "");
  return digits.slice(0, -places) + (tail ? "." + tail : "");
}

function cpuCores(value: string | null | undefined, copies: number): string {
  const match = /^(\d+(?:\.\d{1,3})?|\.\d{1,3}|\d+m)$/.exec(value?.trim() ?? "");
  if (!match) return "—";
  return match[1].endsWith("m")
    ? multiply(match[1].slice(0, -1), copies, 3)
    : multiply(match[1], copies);
}

function memorySize(value: string | null | undefined, copies: number): string {
  const match = /^(\d+(?:\.\d+)?|\.\d+)([KMGTPE]i|[kMGTPE])?$/.exec(value?.trim() ?? "");
  if (!match) return "—";
  return multiply(match[1], copies) + " " + (match[2] ?? "") + "B";
}

@Component({
  selector: "app-resource-summary",
  template: `
    @if (rows().length) {
      <table aria-live="polite">
        <caption>
          Resources requested
        </caption>
        <thead>
          <tr>
            <th scope="col">Resource</th>
            <th scope="col">Per copy</th>
            @if (copies() > 1) {
              <th scope="col">Total for {{ copies() }} copies</th>
            }
          </tr>
        </thead>
        <tbody>
          @for (row of rows(); track row.label) {
            <tr>
              <th scope="row">{{ row.label }}</th>
              <td>{{ row.each }}</td>
              @if (copies() > 1) {
                <td>{{ row.total }}</td>
              }
            </tr>
          }
        </tbody>
      </table>
    }
  `,
  styles: [
    `
      :host {
        display: block;
        min-width: 0;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.875rem;
        font-variant-numeric: tabular-nums;
      }
      caption {
        text-align: left;
        font-weight: 600;
        padding: 0.75rem 0 0.45rem;
      }
      th,
      td {
        padding: 0.45rem 0.6rem;
        text-align: right;
        overflow-wrap: anywhere;
      }
      th:first-child {
        text-align: left;
      }
      tbody th {
        font-weight: 400;
      }
      thead,
      tbody tr:nth-child(even) {
        background: color-mix(in srgb, currentColor 5%, transparent);
      }
      td:last-child {
        font-weight: 600;
      }
    `,
  ],
})
export class ResourceSummaryComponent {
  readonly copies = input.required<number>();
  readonly cpu = input<string | null>();
  readonly memory = input<string | null>();
  readonly gpuUnit = input<string | null>();
  readonly gpu = input<number | null>();

  readonly rows = computed(() => {
    const n = this.copies();
    if (!validCopies(n, DEVELOPMENT_MAX_COPIES)) return [];
    const gpu = this.gpu();
    const gpuCount = (count: number) =>
      gpu != null && Number.isFinite(gpu) && gpu >= 0
        ? String(Number((gpu * count).toPrecision(15)))
        : "—";
    return [
      { label: "CPU cores", each: cpuCores(this.cpu(), 1), total: cpuCores(this.cpu(), n) },
      { label: "Memory", each: memorySize(this.memory(), 1), total: memorySize(this.memory(), n) },
      { label: this.gpuUnit() ?? "GPUs", each: gpuCount(1), total: gpuCount(n) },
    ];
  });
}
