import { Component, computed, input } from "@angular/core";
import { RouterLink } from "@angular/router";
import { MatCardModule } from "@angular/material/card";
import type { Instance } from "./instances.data";

@Component({
  selector: "app-instance-card",
  standalone: true,
  imports: [RouterLink, MatCardModule],
  templateUrl: "./instance-card.component.html",
  styleUrl: "./instance-card.component.scss",
})
export class InstanceCardComponent {
  readonly name = input.required<string>();
  readonly badge = input("");
  readonly url = input<string | null>();
  readonly region = input("");
  readonly status = input.required<string>();
  readonly health = input.required<string>();
  readonly starting = input(false);
  readonly message = input("");
  readonly subtitle = input("");
  readonly models = input.required<number | string>();
  readonly metrics = input<Instance["resourceMetrics"]>();
  readonly metricsUnavailable = computed(() => {
    const metrics = this.metrics();
    return (
      !!metrics?.length &&
      metrics.every((metric) => metric.value === "Unavailable" && !metric.coverage)
    );
  });
  readonly link = input.required<string[]>();
}
