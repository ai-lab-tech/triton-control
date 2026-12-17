import { CopyValueComponent } from "../../shared/copy-value.component";
import { Component, computed, inject, signal } from "@angular/core";
import { takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { ActivatedRoute, RouterLink } from "@angular/router";
import { MatButtonModule } from "@angular/material/button";
import { interval } from "rxjs";
import { WorkloadPanelComponent } from "./detail/workload-panel.component";
import { ServingTargets } from "./serving-targets";

@Component({
  imports: [CopyValueComponent, RouterLink, MatButtonModule, WorkloadPanelComponent],
  providers: [ServingTargets],
  styleUrl: "./instances-page.component.scss",
  template: ` <div class="instances">
    <div class="header-row">
      <a routerLink="/instances">← Instances</a>
      <button mat-stroked-button (click)="serving.refresh()">Refresh health</button>
    </div>
    @if (target(); as t) {
      <div class="header-row">
        <div>
          <h1 class="page-title">{{ t.name }} · {{ t.phase }}</h1>
          <p>
            {{ t.namespace }} · {{ t.ready }} / {{ t.replicas }} replicas serving
            @if (t.applied) {
              · Active revision {{ t.applied }}
            }
          </p>
          @if (t.endpoint) {
            <app-copy-value [value]="t.endpoint" label="endpoint" />
          }
        </div>
        <a mat-stroked-button routerLink="/models" [queryParams]="{ target: t.catalog }">{{
          t.writable ? "Manage release in Models" : "View releases in Models"
        }}</a>
      </div>
      @if (t.release_id) {
        <div>
          <strong>{{ t.models?.join(", ") }}</strong> · {{ t.release_id }}
          @if (t.limits) {
            <p>Limits per replica · {{ t.limits }}</p>
          }
        </div>
      }
      @if (t.detail) {
        <p role="status">{{ t.detail }}</p>
      }
      @if (t.governed) {
        <p>Deployment changes require independent approval in Models.</p>
      }
      @if (
        t.governed ||
        (t.revision && !["Stopped", "Stopping", "Externally managed"].includes(t.phase))
      ) {
        @if (t.applied !== t.revision) {
          <p>Revision {{ t.revision }} · {{ t.preparing }} / {{ t.replicas }} new replicas ready</p>
        }
        <div class="header-actions">
          @if (t.applied && t.applied !== t.revision) {
            <button
              mat-stroked-button
              [disabled]="revision() === t.applied"
              (click)="select(t.applied)"
            >
              Active · {{ t.applied }}
            </button>
            <button
              mat-stroked-button
              [disabled]="revision() === t.revision"
              (click)="select(t.revision)"
            >
              Latest · {{ t.revision }}
            </button>
          }
          <button mat-stroked-button [disabled]="!logs()" (click)="logs.set(null)">
            Pods & metrics
          </button>
          <button mat-stroked-button [disabled]="!!logs()" (click)="logs.set({ uid: '' })">
            Logs
          </button>
        </div>
        @if (logs(); as selection) {
          <app-workload-panel
            [instanceId]="t.name"
            [servingRevision]="revision()"
            view="logs"
            [initialPodUid]="selection.uid"
            [initialContainer]="selection.container || ''"
            [initialPrevious]="!!selection.previous"
          />
        } @else {
          <app-workload-panel
            [instanceId]="t.name"
            [servingRevision]="revision()"
            [embedded]="true"
            (viewLogs)="logs.set({ uid: $event })"
            (viewContainerLogs)="logs.set($event)"
          />
        }
      } @else if (!t.revision) {
        <p>No deployment yet.</p>
      }
    } @else if (serving.error()) {
      <p role="alert">{{ serving.error() }}</p>
    } @else {
      <p role="status">
        {{ serving.loading() ? "Loading instance…" : "Serving target unavailable." }}
      </p>
    }
  </div>`,
})
export class ServingDetailComponent {
  readonly serving = inject(ServingTargets);
  private readonly params = toSignal(inject(ActivatedRoute).paramMap);
  readonly target = computed(() =>
    this.serving.items().find((t) => t.name === this.params()?.get("name")),
  );
  readonly logs = signal<{ uid: string; container?: string; previous?: boolean } | null>(null);
  private readonly selected = signal<{ name: string; revision: number } | null>(null);
  readonly revision = computed(() => {
    const t = this.target();
    const selected = this.selected();
    return t && selected && selected.name === t.name && selected.revision === t.applied
      ? t.applied
      : t?.revision;
  });
  select(revision: number) {
    this.selected.set({ name: this.target()?.name, revision });
    this.logs.set(null);
  }
  constructor() {
    this.serving.refresh();
    interval(10000)
      .pipe(takeUntilDestroyed())
      .subscribe(() => this.serving.refresh());
  }
}
