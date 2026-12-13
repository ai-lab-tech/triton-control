import { MatButtonModule } from "@angular/material/button";
import { Component, DestroyRef, inject, signal } from "@angular/core";
import { DatePipe } from "@angular/common";
import { ActivatedRoute, RouterLink } from "@angular/router";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { firstValueFrom } from "rxjs";
import {
  BuildsApiService,
  BuildOptions,
  TaskBuild,
  BuildLogs,
  buildLabel,
  imageReference,
} from "./builds-api.service";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Component({
  selector: "app-task-builds-page",
  standalone: true,
  imports: [DatePipe, MatButtonModule, RouterLink],
  templateUrl: "./task-builds-page.component.html",
  styles: [
    `
      :host {
        display: block;
      }
      .builds-page {
        display: flex;
        flex-direction: column;
        gap: var(--page-gap);
      }
      .header-actions,
      .build-actions,
      .pagination-bar {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.65rem;
      }
      .builds-header .page-subtitle {
        max-width: 760px;
      }
      .notice {
        margin: 0;
        padding: 0.85rem 1rem;
        border: 1px solid #e8d7a5;
        border-radius: 10px;
        background: #fffbeb;
        color: #78350f;
      }
      .alert-banner {
        margin: 0;
        padding: 0.8rem 1rem;
        border-inline-start: 4px solid #b42318;
        border-radius: 0.4rem;
        background: #fff1ef;
        color: #78251e;
      }
      .build-card,
      .log-panel,
      .empty {
        padding: var(--card-padding);
        border: 1px solid #dbe4ed;
      }
      .build-heading,
      .attempt-head {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 0.75rem 1rem;
      }
      .build-heading h2 {
        margin: 0;
        font-size: 1.125rem;
        overflow-wrap: anywhere;
      }
      .build-id,
      .attempt-meta,
      .muted-note {
        margin: 0.25rem 0 0;
        color: var(--ink-500);
        font-size: 0.875rem;
      }
      .build-message {
        margin: 0.75rem 0;
        color: var(--ink-700);
      }
      .build-state {
        display: inline-flex;
        align-items: center;
        padding: 0.25rem 0.65rem;
        border-radius: 999px;
        font-size: 0.78rem;
        font-weight: 600;
        background: var(--mist-100);
        color: var(--ink-700);
      }
      .build-state[data-state="succeeded"] {
        background: #ccfbf1;
        color: #115e59;
      }
      .build-state[data-state="failed"] {
        background: #fee2e2;
        color: #991b1b;
      }
      .attempts-list {
        display: grid;
        gap: 0.75rem;
        margin-top: 1rem;
      }
      .attempt-item {
        padding: 0.9rem 1rem;
        border: 1px solid var(--mist-200);
        border-radius: 10px;
        background: #f8fafc;
      }
      .attempt-item h3 {
        margin: 0;
        font-size: 0.95rem;
      }
      .candidate-image {
        margin: 0.6rem 0 0;
        font-size: 0.9rem;
      }
      .empty {
        text-align: center;
        color: var(--ink-500);
      }
      .empty p {
        margin: 0;
      }
      .log-panel h2 {
        margin: 0 0 0.75rem;
        font-size: 1.1rem;
      }
      code {
        overflow-wrap: anywhere;
      }
      pre {
        margin: 0.5rem 0 0;
        padding: 0.9rem 1rem;
        border-radius: 10px;
        background: #0f172a;
        color: #e2e8f0;
        font-size: 0.82rem;
        white-space: pre-wrap;
        max-height: 400px;
        overflow: auto;
      }
    `,
  ],
})
export class TaskBuildsPageComponent {
  private readonly api = inject(BuildsApiService);
  readonly taskId = signal("");
  readonly builds = signal<TaskBuild[]>([]);
  readonly options = signal<BuildOptions | null>(null);
  readonly error = signal("");
  readonly accessMessage = signal("");
  readonly busy = signal(false);
  readonly log = signal<BuildLogs | null>(null);
  readonly logTitle = signal("");
  readonly offset = signal(0);
  readonly label = buildLabel;
  readonly image = imageReference;
  private generation = 0;
  private logVersion = 0;
  private refreshVersion = 0;
  private timer?: ReturnType<typeof setTimeout>;

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.generation++;
      clearTimeout(this.timer);
    });
    inject(ActivatedRoute)
      .paramMap.pipe(takeUntilDestroyed())
      .subscribe((params) => {
        this.generation++;
        clearTimeout(this.timer);
        this.taskId.set(params.get("taskId") ?? "");
        this.builds.set([]);
        this.options.set(null);
        this.log.set(null);
        this.offset.set(0);
        this.busy.set(false);
        this.error.set("");
        this.accessMessage.set("");
        void this.loadOptions();
        void this.refresh();
      });
  }
  private async loadOptions() {
    const generation = this.generation;
    try {
      const options = await firstValueFrom(this.api.options(this.taskId()));
      if (generation !== this.generation) return;
      this.options.set(options);
    } catch (error) {
      if (generation === this.generation)
        this.accessMessage.set(
          mapApiErrorMessage(
            error,
            "Builds require development mode, an eligible engineer and a qualified build environment.",
          ),
        );
    }
  }
  async refresh() {
    const version = ++this.refreshVersion;
    clearTimeout(this.timer);
    const generation = this.generation;
    try {
      const rows = await firstValueFrom(this.api.list(this.taskId(), this.offset()));
      if (generation !== this.generation || version !== this.refreshVersion) return;
      this.builds.set(rows);
      this.error.set("");
      if (rows.some((row) => !["succeeded", "failed", "cancelled"].includes(row.operation.state)))
        this.timer = setTimeout(() => void this.refresh(), 5000);
    } catch (error) {
      if (generation !== this.generation || version !== this.refreshVersion) return;
      this.builds.set([]);
      this.logVersion++;
      this.log.set(null);
      this.options.set(null);
      this.error.set(
        mapApiErrorMessage(error, "Could not read builds. Your task access may have changed."),
      );
    }
  }
  async page(delta: number) {
    this.generation++;
    clearTimeout(this.timer);
    this.log.set(null);
    this.offset.set(Math.max(0, this.offset() + delta));
    await this.refresh();
  }
  async action(build: TaskBuild, action: "cancel" | "retry") {
    if (this.busy() || build.task_id !== this.taskId()) return;
    await this.mutate(() => firstValueFrom(this.api.action(build.id, action)));
  }
  private async mutate(action: () => Promise<TaskBuild>) {
    const generation = this.generation;
    this.busy.set(true);
    this.error.set("");
    try {
      await action();
      if (generation === this.generation) {
        this.offset.set(0);
        await this.refresh();
      }
    } catch (error) {
      if (generation === this.generation)
        this.error.set(mapApiErrorMessage(error, "Build request failed. Refresh before retrying."));
    } finally {
      if (generation === this.generation) this.busy.set(false);
    }
  }
  async showLogs(build: TaskBuild, attempt: number) {
    const generation = this.generation;
    const version = ++this.logVersion;
    this.log.set(null);
    this.logTitle.set(`${build.id} · attempt ${attempt}`);
    try {
      const log = await firstValueFrom(this.api.logs(build.id, attempt));
      if (generation === this.generation && version === this.logVersion) this.log.set(log);
    } catch (error) {
      if (generation === this.generation && version === this.logVersion)
        this.error.set(mapApiErrorMessage(error, "Logs unavailable or access expired."));
    }
  }
}
