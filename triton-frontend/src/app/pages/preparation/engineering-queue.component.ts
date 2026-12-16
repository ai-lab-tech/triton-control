import { Component, inject, signal } from "@angular/core";
import { DatePipe } from "@angular/common";
import { RouterLink } from "@angular/router";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { PreparationApiService, QueueEntry, waitingForTestData } from "./preparation-api.service";
import { AuthStore } from "../../shared/auth/auth.store";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Component({
  selector: "app-engineering-queue",
  standalone: true,
  imports: [DatePipe, RouterLink, MatButtonModule],
  styleUrl: "./engineering-queue.component.scss",
  template: `
    <div class="queue-page">
      <header class="header-row">
        <div>
          <h1 class="page-title">Engineering queue</h1>
          <p class="page-subtitle">
            Claim model handoffs, prepare verified workspaces, and validate candidates for release.
          </p>
        </div>
        <div class="header-actions">
          <button mat-stroked-button type="button" (click)="load(true)" [disabled]="busy()">
            <span class="material-icons queue-action-icon" aria-hidden="true">refresh</span>
            Refresh
          </button>
          <a mat-flat-button routerLink="/preparation/handoffs/new" color="primary">
            Submit model
          </a>
        </div>
      </header>

      <div class="queue-surface card">
        <div class="toolbar">
          <div class="view-tabs" role="group" aria-label="Queue view">
            @for (option of views; track option.value) {
              <button
                type="button"
                class="view-tab"
                [attr.aria-pressed]="view() === option.value"
                [disabled]="busy()"
                (click)="selectView(option.value)"
              >
                {{ option.label }}
              </button>
            }
          </div>
          <form class="search-form" (submit)="applySearch(searchInput.value, $event)">
            <div class="search-field">
              <span class="material-icons search-icon" aria-hidden="true">search</span>
              <input
                #searchInput
                type="search"
                maxlength="200"
                [value]="search"
                aria-label="Search task titles"
                placeholder="Search task titles"
              />
            </div>
            <button mat-stroked-button type="submit" [disabled]="busy()">Search</button>
            @if (search) {
              <button
                mat-button
                type="button"
                [disabled]="busy()"
                (click)="searchInput.value = ''; applySearch('', $event)"
              >
                Clear
              </button>
            }
          </form>
        </div>

        <div role="status">
          @if (claimed(); as entry) {
            <div class="status-banner claimed-banner">
              <span>Assigned to you ({{ assignee(entry) }}).</span>
              <a
                class="task-link"
                [routerLink]="['/preparation/tasks', entry.task.id]"
                [attr.aria-label]="'Open task: ' + entry.task.title"
              >
                Open task
                <span class="material-icons task-chevron" aria-hidden="true">chevron_right</span>
              </a>
            </div>
          }
          @if (busy()) {
            <p class="status-banner loading-banner">Loading tasks…</p>
          }
        </div>

        @if (error()) {
          <p class="alert-banner" role="alert">{{ error() }}</p>
        }

        @if (entries().length) {
          <div class="table-scroll" role="region" aria-label="Preparation tasks" tabindex="0">
            <table>
              <thead>
                <tr>
                  <th scope="col">Task</th>
                  <th scope="col">Team</th>
                  <th scope="col">Status</th>
                  <th scope="col">Assigned to</th>
                  <th scope="col"><span class="visually-hidden">Action</span></th>
                </tr>
              </thead>
              <tbody>
                @for (entry of entries(); track entry.task.id) {
                  <tr>
                    <th scope="row">
                      <a
                        class="task-title-link"
                        [routerLink]="['/preparation/tasks', entry.task.id]"
                        >{{ entry.task.title }}</a
                      >
                      <small class="task-meta">
                        Submitted by {{ entry.submitter_name }} ·
                        {{ entry.task.created_at | date: "mediumDate" }}
                      </small>
                      @if (entry.source.previous_handoff_id; as previous) {
                        <small class="task-meta">
                          @if (entry.source.breaking_api_change) {
                            Breaking API change ·
                          }
                          <a [routerLink]="['/preparation/handoffs', previous]">Previous handoff</a>
                        </small>
                      }
                      @if (entry.source.models.length) {
                        <div class="model-tags">
                          @for (model of entry.source.models; track model) {
                            <span class="model-tag">{{ model }}</span>
                          }
                        </div>
                      }
                    </th>
                    <td class="team-cell">
                      <span class="mobile-label">Team </span>{{ entry.team_name }}
                    </td>
                    <td>
                      <span class="status" [attr.data-state]="entry.task.state">{{
                        status(entry)
                      }}</span>
                      @if (entry.task.missing_inputs.length) {
                        <small class="missing">
                          Missing: {{ entry.task.missing_inputs.map(inputLabel).join(", ") }}
                        </small>
                      }
                    </td>
                    <td class="owner">
                      <span class="mobile-label">Assigned to </span>
                      <span [class.unassigned]="entry.task.assignee_user_id === null">{{
                        assignee(entry)
                      }}</span>
                    </td>
                    <td class="row-action">
                      @if (entry.actions.claim) {
                        <button
                          mat-stroked-button
                          type="button"
                          (click)="claim(entry)"
                          [disabled]="busy()"
                          [attr.aria-label]="'Claim task: ' + entry.task.title"
                        >
                          Claim task
                        </button>
                      } @else {
                        <a
                          class="task-link"
                          [routerLink]="['/preparation/tasks', entry.task.id]"
                          [attr.aria-label]="'Open task: ' + entry.task.title"
                        >
                          Open task
                          <span class="material-icons task-chevron" aria-hidden="true"
                            >chevron_right</span
                          >
                        </a>
                      }
                    </td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        } @else if (!busy() && !error()) {
          <div class="empty">
            <span class="material-icons empty-icon" aria-hidden="true">assignment_turned_in</span>
            <p>{{ search ? "No tasks match your search." : emptyMessages[view()] }}</p>
          </div>
        }

        @if (hasMore()) {
          <div class="queue-footer">
            <button mat-stroked-button type="button" (click)="load()" [disabled]="busy()">
              Load more tasks
            </button>
          </div>
        }
      </div>
    </div>
  `,
})
export class EngineeringQueueComponent {
  private readonly api = inject(PreparationApiService);
  private readonly auth = inject(AuthStore);
  readonly views = [
    { value: "all", label: "All active" },
    { value: "unassigned", label: "Unassigned" },
    { value: "mine", label: "My tasks" },
  ] as const;
  readonly view = signal<(typeof this.views)[number]["value"]>("all");
  readonly emptyMessages = {
    all: "No active preparation tasks.",
    mine: "No tasks are assigned to you.",
    unassigned: "No unassigned preparation tasks.",
  };
  readonly claimed = signal<QueueEntry | null>(null);
  search = "";
  readonly entries = signal<QueueEntry[]>([]);
  readonly busy = signal(false);
  readonly error = signal("");
  readonly hasMore = signal(false);
  constructor() {
    void this.load(true);
  }
  selectView(view: (typeof this.views)[number]["value"]) {
    if (this.busy() || view === this.view()) return;
    this.view.set(view);
    this.entries.set([]);
    this.hasMore.set(false);
    void this.load(true);
  }
  applySearch(value: string, event: Event) {
    event.preventDefault();
    if (this.busy()) return;
    this.search = value.trim();
    this.entries.set([]);
    this.hasMore.set(false);
    void this.load(true);
  }
  assignee(entry: QueueEntry) {
    return (
      entry.assignee_name ||
      (entry.task.assignee_user_id === null ? "Unassigned" : "User " + entry.task.assignee_user_id)
    );
  }
  status(entry: QueueEntry) {
    if (entry.source.handoff_id && waitingForTestData(entry.task)) return "Waiting for test data";
    return (
      (
        {
          queued: "Queued",
          claimed: "Assigned",
          awaiting_information: "Awaiting information",
        } as Record<string, string>
      )[entry.task.state] ?? this.inputLabel(entry.task.state)
    );
  }
  inputLabel(value: string) {
    const label = value.replaceAll("_", " ");
    return label.charAt(0).toUpperCase() + label.slice(1);
  }
  async load(reset = false) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    try {
      const rows = await firstValueFrom(
        this.api.queue(reset ? 0 : this.entries().length, this.view(), this.search),
      );
      this.entries.set(reset ? rows : [...this.entries(), ...rows]);
      this.hasMore.set(rows.length === 50);
    } catch (error) {
      this.error.set(mapApiErrorMessage(error, "Could not load engineering tasks."));
    } finally {
      this.busy.set(false);
    }
  }
  async claim(entry: QueueEntry) {
    if (this.busy() || !entry.actions.claim) return;
    this.busy.set(true);
    this.error.set("");
    this.claimed.set(null);
    let message = "";
    try {
      const task = await firstValueFrom(this.api.action(entry.task, "claim"));
      const updated = {
        ...entry,
        task,
        assignee_name: this.auth.userName(),
        actions: { ...entry.actions, claim: false },
      };
      this.claimed.set(updated);
      this.entries.update((rows) =>
        this.view() === "unassigned"
          ? rows.filter((row) => row.task.id !== task.id)
          : rows.map((row) => (row.task.id === task.id ? updated : row)),
      );
    } catch (error) {
      message = mapApiErrorMessage(error, "Could not claim task. Reload its current assignment.");
    } finally {
      this.busy.set(false);
    }
    await this.load(true);
    if (message) this.error.set(message);
  }
}
