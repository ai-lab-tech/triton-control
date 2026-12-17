import { Component, inject, signal } from "@angular/core";
import { DatePipe } from "@angular/common";
import { RouterLink } from "@angular/router";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { PreparationApiService, QueueEntry, missingTestInputs } from "./preparation-api.service";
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
        <h1 class="page-title">Engineering queue</h1>
        <div class="header-actions">
          <button mat-stroked-button type="button" (click)="load(true)" [disabled]="busy()">
            <span class="material-icons queue-action-icon" aria-hidden="true">refresh</span>
            Refresh
          </button>
          @if (canSubmit()) {
            <a mat-flat-button routerLink="/preparation/handoffs/new" color="primary">
              Submit model
            </a>
          }
        </div>
      </header>

      <dialog
        #deleteDialog
        class="delete-dialog"
        aria-labelledby="delete-title"
        (close)="deleting.set(null)"
      >
        <h2 id="delete-title">Delete from queue?</h2>
        <p>
          This cancels <strong>{{ deleting()?.task?.title }}</strong
          >. Task history, workspace files and published releases are kept.
        </p>
        <div class="delete-actions">
          <button type="button" mat-stroked-button autofocus (click)="deleteDialog.close()">
            Keep task
          </button>
          <button
            type="button"
            mat-flat-button
            class="confirm-delete"
            [disabled]="busy()"
            (click)="deleteFromQueue(); deleteDialog.close()"
          >
            Delete from queue
          </button>
        </div>
      </dialog>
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
              <span>Assigned to you · {{ entry.task.title }}</span>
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
                  <th scope="col">Submission</th>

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
                          <a class="previous" [routerLink]="['/preparation/handoffs', previous]"
                            >Previous version ·
                            {{ entry.source.previous_label || "View submission" }}</a
                          >
                        </small>
                      }
                      @if (entry.source.breaking_api_change) {
                        <small class="missing">Breaking API change</small>
                      }
                      @if (entry.source.models.length) {
                        <div class="model-tags">
                          @for (model of entry.source.models; track model) {
                            <span class="model-tag">{{ model }}</span>
                          }
                        </div>
                      }
                    </th>
                    <td class="state-cell">
                      <span class="status" [attr.data-state]="entry.task.state">{{
                        status(entry)
                      }}</span>
                      @if (entry.test_data_needed) {
                        <small class="missing">Test data needed before publishing</small>
                      }
                      @if (missingDetails(entry); as missing) {
                        <small class="missing">Missing · {{ missing }}</small>
                      }
                      @if (entry.last_published_at) {
                        <small
                          >Last published {{ entry.last_published_at | date: "mediumDate" }}</small
                        >
                      }
                    </td>
                    <td class="owner">
                      @if (entry.assignee_name || entry.task.assignee_user_id !== null) {
                        <span class="mobile-label">Assigned to </span>{{ assignee(entry) }}
                      } @else {
                        <span class="unassigned">Unassigned</span>
                      }
                      <small>Team · {{ entry.team_name }}</small>
                    </td>
                    <td class="row-action">
                      @if (
                        entry.actions.add_test_data &&
                        entry.source.handoff_id &&
                        (!entry.actions.claim || view() === "submitted")
                      ) {
                        <a
                          mat-flat-button
                          color="primary"
                          routerLink="/preparation/handoffs/new"
                          [queryParams]="{ previous: entry.source.handoff_id, evaluation: 1 }"
                          [attr.aria-label]="'Add test data for ' + entry.task.title"
                          >Add test data</a
                        >
                      } @else if (entry.actions.claim) {
                        <button
                          mat-stroked-button
                          type="button"
                          (click)="claim(entry)"
                          [disabled]="busy()"
                          [attr.aria-label]="'Assign to me: ' + entry.task.title"
                        >
                          Assign to me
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
                      @if (isAdmin()) {
                        <button
                          mat-icon-button
                          type="button"
                          class="delete-task"
                          [attr.aria-label]="'Delete from queue: ' + entry.task.title"
                          title="Delete from queue"
                          [disabled]="busy()"
                          (click)="deleting.set(entry); deleteDialog.showModal()"
                        >
                          <span class="material-icons" aria-hidden="true">delete_outline</span>
                        </button>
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
  readonly canSubmit = this.auth.canWriteInstances;
  readonly isAdmin = this.auth.isAdmin;
  readonly deleting = signal<QueueEntry | null>(null);
  readonly views = [
    { value: "all", label: "All active" },
    { value: "submitted", label: "My submissions" },
    { value: "unassigned", label: "Unassigned" },
    { value: "mine", label: "Assigned to me" },
  ] as const;
  readonly view = signal<(typeof this.views)[number]["value"]>("all");
  readonly emptyMessages = {
    all: "No active preparation tasks.",
    submitted: "You have no active submissions.",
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
    this.claimed.set(null);
    this.view.set(view);
    this.entries.set([]);
    this.hasMore.set(false);
    void this.load(true);
  }
  applySearch(value: string, event: Event) {
    event.preventDefault();
    if (this.busy()) return;
    this.claimed.set(null);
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
    if (entry.task.blocked_reasons.includes("no_eligible_engineers"))
      return "No engineer available";
    if (entry.task.blocked_reasons.includes("assignee_ineligible")) return "Needs reassignment";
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
  missingDetails(entry: QueueEntry) {
    const testInputs = entry.source.handoff_id ? missingTestInputs(entry.task) : [];
    return entry.task.missing_inputs
      .filter((name) => !testInputs.includes(name))
      .map(this.inputLabel)
      .join(", ");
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
  async deleteFromQueue() {
    const entry = this.deleting();
    if (!entry || !this.isAdmin() || this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    try {
      await firstValueFrom(
        this.api.action(entry.task, "cancel", {
          reason: "Deleted from the engineering queue by an administrator",
        }),
      );
      this.entries.update((rows) => rows.filter((row) => row.task.id !== entry.task.id));
      if (this.claimed()?.task.id === entry.task.id) this.claimed.set(null);
    } catch (error) {
      this.error.set(
        mapApiErrorMessage(error, "Could not delete the task. Refresh and try again."),
      );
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
