import { DatePipe } from "@angular/common";
import { Component, inject, signal, input, output } from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { MatButtonModule } from "@angular/material/button";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { RouterLink } from "@angular/router";
import { catchError, of, Subject, switchMap, timer } from "rxjs";
import { PreparationApiService, QueueEntry } from "../preparation/preparation-api.service";

@Component({
  selector: "app-handoff-picker",
  imports: [DatePipe, MatButtonModule, MatFormFieldModule, MatInputModule, RouterLink],
  template: `
    <details #picker (toggle)="picker.open && !started && load('')">
      <summary>
        {{
          linkOnly()
            ? linked()
              ? "Change previous version"
              : "Link a previous version"
            : "Start a revision from an existing handoff"
        }}
      </summary>
      @if (linked()) {
        <button
          type="button"
          mat-button
          (click)="selected.emit({ id: '', title: '' }); picker.open = false"
        >
          Unlink previous version
        </button>
      }
      @if (!linkOnly()) {
        <p>Choose a handoff to replace this draft with a copy. The original stays unchanged.</p>
      }
      <mat-form-field appearance="outline">
        <mat-label>Search by handoff title</mat-label>
        <input
          matInput
          #search
          type="search"
          maxlength="200"
          (input)="load(search.value, 0, 250)"
          (keydown.enter)="$event.preventDefault(); load(search.value)"
        />
      </mat-form-field>
      @if (loading()) {
        <p role="status">Finding handoffs…</p>
      } @else if (failed()) {
        <p role="alert">
          Could not load handoffs.
          <button type="button" mat-button (click)="load(search.value, offset)">Retry</button>
        </p>
      } @else {
        <div class="results">
          @for (item of rows(); track item.task.id) {
            @if (linkOnly()) {
              <button
                type="button"
                class="result"
                (click)="
                  selected.emit({ id: item.source.handoff_id!, title: item.task.title });
                  picker.open = false
                "
              >
                <strong>{{ item.task.title }}</strong>
                <span>{{ item.submitter_name }} · {{ item.task.created_at | date: "medium" }}</span>
              </button>
            } @else {
              <a
                routerLink="/preparation/handoffs/new"
                [queryParams]="{ previous: item.source.handoff_id }"
              >
                <strong>{{ item.task.title }}</strong>
                <span>{{ item.submitter_name }} · {{ item.task.created_at | date: "medium" }}</span>
              </a>
            }
          } @empty {
            <p role="status">{{ offset ? "No more handoffs." : "No matching handoffs." }}</p>
          }
        </div>
        @if (offset) {
          <button mat-button type="button" (click)="load(search.value, offset - 50)">
            Newer handoffs
          </button>
        }
        @if (rows().length === 50) {
          <button mat-button type="button" (click)="load(search.value, offset + 50)">
            Older handoffs
          </button>
        }
      }
    </details>
  `,
  styles: [
    `
      :host {
        display: block;
        margin: 10px 0;
      }
      summary {
        cursor: pointer;
        color: #0f766e;
        font-weight: 600;
      }
      p,
      span {
        color: #475569;
        font-size: 13px;
      }
      mat-form-field {
        width: 100%;
      }
      .results {
        max-height: 16rem;
        overflow: auto;
      }
      mat-form-field,
      .result {
        width: 100%;
      }
      mat-form-field {
        margin-top: 12px;
      }
      .result {
        cursor: pointer;
        background: white;
        text-align: left;
        border: 0;
        font: inherit;
      }
      .result,
      a {
        display: grid;
        gap: 4px;
        padding: 12px;
        color: #0f766e;
        overflow-wrap: anywhere;
        border-bottom: 1px solid #e2e8f0;
        text-decoration: none;
      }
      .result:hover,
      .result:focus-visible,
      a:hover,
      a:focus-visible {
        background: #f0fdfa;
        text-decoration: underline;
      }
    `,
  ],
})
export class HandoffPickerComponent {
  readonly linkOnly = input(false);
  readonly linked = input(false);
  readonly selected = output<{ id: string; title: string }>();
  private readonly api = inject(PreparationApiService);
  private readonly requests = new Subject<{ search: string; offset: number; delay: number }>();
  readonly rows = signal<QueueEntry[]>([]);
  readonly loading = signal(false);
  readonly failed = signal(false);
  started = false;
  offset = 0;

  constructor() {
    this.requests
      .pipe(
        switchMap(({ search, offset, delay }) =>
          (delay ? timer(delay) : of(0)).pipe(
            switchMap(() => this.api.queue(offset, "handoffs", search)),
            catchError(() => of(null)),
          ),
        ),
        takeUntilDestroyed(),
      )
      .subscribe((rows) => {
        this.failed.set(rows === null);
        this.rows.set(rows ?? []);
        this.loading.set(false);
      });
  }

  load(search: string, offset = 0, delay = 0) {
    this.started = true;
    this.offset = offset;
    this.loading.set(true);
    this.requests.next({ search: search.trim(), offset, delay });
  }
}
