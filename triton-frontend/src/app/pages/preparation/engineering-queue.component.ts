import { Component, computed, DestroyRef, inject, signal } from "@angular/core";
import { MatMenuModule } from "@angular/material/menu";
import { DatePipe } from "@angular/common";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { PreparationApiService, QueueEntry, missingTestInputs } from "./preparation-api.service";
import { AuthStore } from "../../shared/auth/auth.store";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Component({
  selector: "app-engineering-queue",
  standalone: true,
  imports: [MatMenuModule, DatePipe, RouterLink, MatButtonModule],
  styleUrl: "./engineering-queue.component.scss",
  template: `
    <div class="queue-page">
      <header class="page-heading">
        <div>
          <h1 class="page-title">Engineering queue</h1>
          <p class="page-subtitle">
            Track model submissions from preparation through validation and publishing.
          </p>
        </div>
        <div class="page-actions">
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
                {{ option.label }} ({{ counts()[option.value] }})
              </button>
            }
          </div>
          <div class="search-form">
            <div class="search-field">
              <span class="material-icons search-icon" aria-hidden="true">search</span>
              <input
                #taskSearch
                type="search"
                name="taskSearch"
                autocomplete="off"
                maxlength="200"
                [value]="searchInput()"
                aria-label="Search model, version, title, source or owner"
                placeholder="Search tasks…"
                (input)="filter($any($event.target).value)"
              />
            </div>
            <select
              aria-label="Source"
              (change)="source.set($any($event.target).value); syncQueryParams()"
            >
              <option value="" [selected]="!source()">All sources</option>
              @for (kind of kinds(); track kind) {
                <option [selected]="source() === kind">{{ kind }}</option>
              }
            </select>
            <label
              ><input
                type="checkbox"
                [checked]="breaking()"
                (change)="breaking.set($any($event.target).checked); syncQueryParams()"
              />
              Breaking API</label
            >
          </div>
        </div>

        <div role="status">
          @if (claimed(); as entry) {
            <div class="status-banner claimed-banner">
              <span>Assigned to you · {{ entry.task.title }}</span>
              <a
                class="task-link"
                [routerLink]="['/preparation/tasks', entry.task.id]"
                [queryParams]="queueFilters()"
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

        @if (loadError()) {
          <div class="status-banner">
            <p role="alert">{{ loadError() }}</p>
            @if (entries().length) {
              <p>Showing previously loaded tasks.</p>
            }
            <button mat-stroked-button type="button" (click)="load(true)" [disabled]="busy()">
              Reload queue
            </button>
          </div>
        }

        @if (visible().length) {
          <div class="table-scroll" role="region" aria-label="Preparation tasks" tabindex="0">
            <table>
              <thead>
                <tr>
                  <th scope="col">Model &amp; source</th>

                  <th scope="col">Stage</th>
                  <th scope="col">Validation</th>
                  <th scope="col">Owner</th>
                  <th scope="col"><span class="visually-hidden">Action</span></th>
                </tr>
              </thead>
              <tbody>
                @for (entry of visible(); track entry.task.id) {
                  <tr>
                    <th scope="row">
                      <a
                        class="task-title-link"
                        [routerLink]="['/preparation/tasks', entry.task.id]"
                        [queryParams]="queueFilters()"
                        >{{ entry.source.models.join(", ") || entry.task.title }}
                        @if (entry.source.model_version) {
                          · v{{ entry.source.model_version }}
                        }
                      </a>
                      @if (
                        entry.source.models.length &&
                        entry.task.title !== entry.source.models.join(", ")
                      ) {
                        <small class="task-meta">{{ entry.task.title }}</small>
                      }
                      <small class="task-meta source-links">
                        @if (entry.source.mlflow_model; as model) {
                          <a
                            class="source-link"
                            routerLink="/mlflow"
                            [queryParams]="{ model }"
                            target="_blank"
                            rel="noopener"
                            >MLflow ↗</a
                          >
                        } @else if (entry.source.model_page; as url) {
                          <a
                            class="source-link"
                            [href]="url"
                            target="_blank"
                            rel="noopener noreferrer"
                            >Original model ↗</a
                          >
                        } @else {
                          {{ kind(entry) }} {{ entry.source.location }}
                        }
                        @if (entry.source.previous_handoff_id; as previous) {
                          <a class="previous" [routerLink]="['/preparation/handoffs', previous]"
                            >Previous version
                            @if (entry.source.previous_label) {
                              · {{ entry.source.previous_label }}
                            }
                          </a>
                        }
                      </small>
                      @if (entry.source.breaking_api_change) {
                        <small class="missing">Apps need an update</small>
                      }
                    </th>
                    <td class="state-cell">
                      <span class="status" [attr.data-state]="status(entry)">{{
                        status(entry)
                      }}</span>
                      @if (missingDetails(entry); as missing) {
                        <small class="missing">Missing · {{ missing }}</small>
                      }
                      @if (entry.last_published_at) {
                        <small
                          >Last published {{ entry.last_published_at | date: "mediumDate" }}</small
                        >
                      }
                    </td>
                    <td>
                      <strong class="criterion">{{ method(entry.validation_method) }}</strong
                      ><small [class.missing]="entry.test_data_needed">{{
                        entry.validation_status ||
                          (entry.test_data_needed ? "Test data needed before publishing" : "—")
                      }}</small>
                    </td>
                    <td class="owner">
                      @if (entry.assignee_name || entry.task.assignee_user_id !== null) {
                        <span class="mobile-label">Assigned to </span>{{ assignee(entry) }}
                      } @else {
                        <span class="unassigned">Unassigned</span>
                      }
                      <small
                        >By {{ entry.submitter_name }} ·
                        {{ entry.task.created_at | date: "mediumDate" }}</small
                      >
                    </td>
                    <td class="row-action">
                      @if (
                        !entry.current_release_link &&
                        entry.actions.add_test_data &&
                        entry.source.handoff_id &&
                        (!entry.actions.claim || view() === "submitted" || view() === "waiting")
                      ) {
                        <a
                          mat-flat-button
                          color="primary"
                          [routerLink]="['/preparation/tasks', entry.task.id]"
                          [queryParams]="{ ...queueFilters(), evaluation: 1 }"
                          [attr.aria-label]="'Add test data for ' + entry.task.title"
                          >Add test data</a
                        >
                      } @else if (!entry.current_release_link && entry.actions.claim) {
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
                          [queryParams]="queueFilters()"
                          [attr.aria-label]="'Open task: ' + entry.task.title"
                        >
                          Open task
                          <span class="material-icons task-chevron" aria-hidden="true"
                            >chevron_right</span
                          >
                        </a>
                      }
                      @if (entry.current_release_link) {
                        <button mat-button (click)="copy(entry)">
                          {{ copied() === entry.task.id ? "Copied" : "Copy release link" }}
                        </button>
                      }
                      @if (isAdmin()) {
                        <button
                          mat-icon-button
                          [matMenuTriggerFor]="menu"
                          [attr.aria-label]="'More actions for ' + entry.task.title"
                        >
                          <span class="material-icons" aria-hidden="true">more_horiz</span>
                        </button>
                        <mat-menu #menu="matMenu"
                          ><button
                            mat-menu-item
                            class="delete-task"
                            [disabled]="busy()"
                            (click)="deleting.set(entry); deleteDialog.showModal()"
                          >
                            Delete from queue
                          </button></mat-menu
                        >
                      }
                    </td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        } @else if (!busy() && !error() && !loadError()) {
          <div class="empty">
            <span class="material-icons empty-icon" aria-hidden="true">assignment_turned_in</span>
            <p>
              {{
                search() || source() || breaking()
                  ? "No loaded tasks match these filters."
                  : emptyMessages[view()]
              }}
            </p>
            @if (search() || source() || breaking()) {
              <button mat-stroked-button type="button" (click)="clearFilters(); taskSearch.focus()">
                Clear filters
              </button>
            } @else if (view() === "all" && canSubmit()) {
              <p>
                Submit a model to start preparation or open Published to find completed releases.
              </p>
            }
          </div>
        }

        @if (hasMore()) {
          <div class="queue-footer">
            <small>Counts and filters cover the {{ entries().length }} loaded tasks.</small>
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
  private readonly route = inject(ActivatedRoute, { optional: true });
  private readonly router = inject(Router, { optional: true });
  readonly canSubmit = this.auth.canWriteInstances;
  readonly isAdmin = this.auth.isAdmin;
  readonly deleting = signal<QueueEntry | null>(null);
  readonly views = [
    { value: "all", label: "All active" },
    { value: "unassigned", label: "Needs triage" },
    { value: "mine", label: "Assigned to me" },
    { value: "waiting", label: "Waiting on data" },
    { value: "submitted", label: "My submissions" },
    { value: "published", label: "Published" },
  ] as const;
  readonly view = signal<(typeof this.views)[number]["value"]>("all");
  readonly emptyMessages = {
    published: "No current releases.",
    waiting: "No tasks waiting on data.",
    all: "No active preparation tasks.",
    submitted: "You have no active submissions.",
    mine: "No tasks are assigned to you.",
    unassigned: "No unassigned preparation tasks.",
  };
  readonly claimed = signal<QueueEntry | null>(null);
  readonly entries = signal<QueueEntry[]>([]);
  readonly busy = signal(false);
  readonly error = signal("");
  readonly loadError = signal("");
  readonly copied = signal("");
  readonly hasMore = signal(false);
  private offset = 0;
  readonly searchInput = signal("");
  readonly search = signal("");
  readonly source = signal("");
  readonly breaking = signal(false);
  private readonly explicitView = signal(false);
  readonly queueFilters = computed(() => ({
    view: this.explicitView() ? this.view() : null,
    q: this.searchInput().trim() || null,
    source: this.source() || null,
    breaking: this.breaking() ? "1" : null,
  }));
  private timer?: ReturnType<typeof setTimeout>;
  private readonly destroyRef = inject(DestroyRef);
  constructor() {
    this.destroyRef.onDestroy(() => clearTimeout(this.timer));
    const params = this.route?.snapshot?.queryParamMap;
    const requestedView = params?.get("view");
    if (requestedView && this.views.some((option) => option.value === requestedView)) {
      this.view.set(requestedView as (typeof this.views)[number]["value"]);
      this.explicitView.set(true);
    }
    const q = params?.get("q")?.trim() ?? "";
    if (q) {
      this.searchInput.set(q);
      this.search.set(q.toLowerCase());
    }
    const src = params?.get("source")?.trim() ?? "";
    if (src) this.source.set(src);
    if (params?.get("breaking") === "1" || params?.get("breaking") === "true") {
      this.breaking.set(true);
    }
    void this.load(true);
  }
  selectView(v: (typeof this.views)[number]["value"]) {
    this.claimed.set(null);
    this.explicitView.set(true);
    this.view.set(v);
    this.syncQueryParams();
  }
  syncQueryParams() {
    if (!this.router || !this.route?.snapshot) return;
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: this.queueFilters(),
      queryParamsHandling: "merge",
      replaceUrl: true,
    });
  }
  method(rule?: string) {
    const match = /^Automatic · accuracy >= (0(?:\.\d+)?|1(?:\.0+)?)$/.exec(rule || "");
    return match ? "Automatic ≥ " + Number((Number(match[1]) * 100).toFixed(2)) + "%" : rule;
  }
  kind(e: QueueEntry) {
    return e.source.instance_id || e.source.kind === "instance"
      ? "Instance"
      : e.source.mlflow_model
        ? "MLflow"
        : e.source.kind === "s3_repository"
          ? "S3 repository"
          : e.source.kind === "s3"
            ? "S3 file"
            : this.inputLabel(e.source.kind);
  }
  readonly kinds = computed(() => {
    const kinds = new Set(this.entries().map((e) => this.kind(e)));
    // A linked source can be absent until the next page loads.
    if (this.source()) kinds.add(this.source());
    return [...kinds];
  });
  clearFilters() {
    clearTimeout(this.timer);
    this.searchInput.set("");
    this.search.set("");
    this.source.set("");
    this.breaking.set(false);
    this.syncQueryParams();
  }
  filter(q: string) {
    this.searchInput.set(q);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.search.set(q.trim().toLowerCase());
      this.syncQueryParams();
    }, 220);
  }
  readonly groups = computed(() => {
    const rows = this.entries().filter(
      (e) =>
        (!this.breaking() || e.source.breaking_api_change) &&
        (!this.source() || this.kind(e) === this.source()) &&
        [
          e.task.title,
          ...e.source.models,
          e.submitter_name,
          e.source.location,
          e.source.mlflow_model,
          e.assignee_name || "Unassigned",
          e.source.model_version ? "v" + e.source.model_version : "",
          e.source.previous_label,
          this.kind(e),
          this.status(e),
          this.method(e.validation_method),
          e.validation_status,
        ]
          .join(" ")
          .toLowerCase()
          .includes(this.search()),
    );
    const all = rows.filter((e) => !e.current_release_link);
    return {
      all,
      unassigned: all.filter((e) => e.task.assignee_user_id === null),
      mine: all.filter((e) => e.assigned_to_me),
      waiting: all.filter(
        (e) =>
          e.test_data_needed ||
          e.task.state === "awaiting_information" ||
          e.task.missing_inputs.includes("test_data"),
      ),
      submitted: all.filter((e) => e.submitted_by_me).reverse(),
      published: rows
        .filter((e) => e.current_release_link)
        .sort((a, b) => (b.last_published_at || "").localeCompare(a.last_published_at || "")),
    };
  });
  readonly counts = computed(() =>
    Object.fromEntries(Object.entries(this.groups()).map(([k, v]) => [k, v.length])),
  );
  readonly visible = computed(() => this.groups()[this.view()]);
  async copy(e: QueueEntry) {
    try {
      await navigator.clipboard.writeText(e.current_release_link!);
      this.copied.set(e.task.id);
    } catch {
      this.error.set("Clipboard unavailable. Open the task to copy the link.");
    }
  }
  assignee(entry: QueueEntry) {
    return (
      entry.assignee_name ||
      (entry.task.assignee_user_id === null ? "Unassigned" : "User " + entry.task.assignee_user_id)
    );
  }
  status(entry: QueueEntry) {
    if (entry.current_release_link) return "Published";
    if (entry.task.blocked_reasons.includes("no_eligible_engineers"))
      return "No engineer available";
    if (entry.task.blocked_reasons.includes("assignee_ineligible")) return "Needs reassignment";
    return (
      entry.stage ||
      ((
        {
          queued: "Queued",
          claimed: "Assigned",
          awaiting_information: "Awaiting information",
        } as Record<string, string>
      )[entry.task.state] ??
        this.inputLabel(entry.task.state))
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
    this.loadError.set("");
    try {
      const offset = reset ? 0 : this.offset;
      const rows = await firstValueFrom(this.api.queue(offset));
      if (this.destroyRef.destroyed) return;
      this.offset = offset + rows.length;
      this.hasMore.set(rows.length === 50);
      const entries = reset ? rows : [...this.entries(), ...rows];
      if (
        !this.entries().length &&
        reset &&
        entries.length &&
        this.view() === "all" &&
        !this.explicitView()
      ) {
        this.view.set(
          entries.every((e) => e.current_release_link)
            ? "published"
            : entries.every((e) => e.engineer === false) && this.canSubmit() && !this.isAdmin()
              ? "submitted"
              : entries.some((e) => e.assigned_to_me && !e.current_release_link)
                ? "mine"
                : entries.some((e) => e.actions.claim && !e.current_release_link)
                  ? "unassigned"
                  : "all",
        );
      }
      this.entries.set(Array.from(new Map(entries.map((e) => [e.task.id, e])).values()));
    } catch (error) {
      this.loadError.set(mapApiErrorMessage(error, "Could not load engineering tasks."));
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
      this.offset = Math.max(0, this.offset - 1);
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
