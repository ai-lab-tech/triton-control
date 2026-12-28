import { COMMUNITY_MAX_COPIES, validCopies, copyProgress } from "../../shared/capacity";
import { ResourceSummaryComponent } from "../../shared/resource-summary.component";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatDialog } from "@angular/material/dialog";
import { ProductionConfirmComponent } from "./production-confirm.component";
import { Component, inject, input, output, signal, OnInit } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService, UsersService, UserDTO, TargetStatus } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Component({
  selector: "app-target-admin",
  imports: [
    ResourceSummaryComponent,
    MatFormFieldModule,
    MatInputModule,
    FormsModule,
    MatButtonModule,
  ],
  styleUrl: "./models.component.scss",
  styles: [":host{padding:0} .replica-controls{align-items:center}"],
  template: ` @let t = target();
    <fieldset [disabled]="busy()">
      <legend>{{ scaleOnly() ? "Change copies" : "Manage endpoint" }} · {{ t.name }}</legend>
      @if (error()) {
        <p role="alert" class="problem">{{ error() }}</p>
      }
      @if (t.token !== token) {
        <p>Settings changed. Close and reopen to review the latest settings.</p>
      } @else if (t.phase === "Recovering" && !scaleOnly()) {
        <p>Restarting the previous models.</p>
        <button mat-stroked-button color="warn" (click)="save('stop')">Stop serving</button>
      } @else if (!["Ready", "Stopped", "Idle", "Degraded", "Failed"].includes(t.phase)) {
        <p>Wait for the current operation to finish.</p>
      } @else {
        @if (!scaleOnly() && t.rotations?.length) {
          <h3>Changed read profiles</h3>
          @for (change of t.rotations; track change) {
            <p>{{ change }}</p>
          }
          <p>
            Future deployments will use these revisions. The running deployment keeps its current
            credentials.
          </p>
          <button mat-stroked-button (click)="save('rebind')">Approve profile revisions</button>
        }
        @if (t.phase !== "Failed" || t.applied) {
          @if (t.applied) {
            <p>
              {{ copyProgress(t.ready, t.replicas) }} · Revision {{ t.applied }} stays active.
              @if (t.limits) {
                <br />Limits per copy · {{ t.limits }}
              }
              @if (t.memory_floor && !t.memory_request) {
                Each copy needs a minimum {{ t.memory_floor }} RAM.
              }
            </p>
          }
          <div class="row replica-controls">
            <mat-form-field appearance="outline">
              <mat-label>Number of copies</mat-label>
              <input
                matInput
                type="number"
                min="1"
                [max]="maxCopies"
                step="1"
                pattern="[0-9]+"
                required
                [(ngModel)]="replicas"
                #count="ngModel"
              />
              <mat-hint>1–{{ maxCopies }} copies</mat-hint>
              <mat-error>Enter a whole number from 1 to {{ maxCopies }}.</mat-error>
            </mat-form-field>
            <button
              mat-stroked-button
              [disabled]="count.invalid || replicas === t.replicas"
              (click)="save('scale')"
            >
              Apply changes
            </button>
          </div>
          @if (
            t.applied &&
            count.valid &&
            (t.cpu_request ||
              t.memory_request ||
              (t.gpu_request !== null && t.gpu_request !== undefined))
          ) {
            <app-resource-summary
              [copies]="replicas"
              [cpu]="t.cpu_request"
              [memory]="t.memory_request"
              [gpu]="t.gpu_request"
            />
          }
        }
        @if (!scaleOnly()) {
          <details>
            <summary>Access</summary>
            @for (person of people(); track person.id) {
              <label
                ><input
                  type="checkbox"
                  [checked]="users.includes(person.id)"
                  (change)="toggle(person.id)"
                />{{ person.name }} · {{ person.email }} · {{ person.role }}</label
              >
            }
            <button mat-stroked-button [disabled]="!loaded()" (click)="save('access')">
              Save access
            </button>
          </details>
          @if (t.phase === "Stopped" || t.phase === "Idle") {
            <button mat-stroked-button color="warn" (click)="save('delete')">
              Delete endpoint
            </button>
          } @else {
            <button mat-stroked-button color="warn" (click)="save('stop')">Stop serving</button>
          }
        }
      }
      <button mat-button (click)="cancelled.emit()">Close</button>
    </fieldset>`,
})
export class TargetAdminComponent implements OnInit {
  readonly copyProgress = copyProgress;
  readonly scaleOnly = input(false);
  readonly target = input.required<TargetStatus>();
  readonly done = output<TargetStatus | null>();
  readonly cancelled = output<void>();
  readonly people = signal<UserDTO[]>([]);
  readonly error = signal("");
  readonly busy = signal(false);
  readonly loaded = signal(false);
  private readonly dialog = inject(MatDialog);
  private readonly api = inject(ModelImportService);
  private readonly directory = inject(UsersService);
  users: number[] = [];
  readonly maxCopies = COMMUNITY_MAX_COPIES;
  replicas = 1;
  token = "";
  async ngOnInit() {
    const t = this.target();
    this.token = t.token;
    this.replicas = t.replicas;
    if (this.scaleOnly()) return;
    this.users = [...t.users];
    try {
      const list: UserDTO[] = await firstValueFrom(this.directory.listUsersApiAuthUsersGet());
      this.people.set(
        list.filter((p) => p.is_active && ["member", "viewer"].includes(p.role.toLowerCase())),
      );
      this.users = this.users.filter((id) => this.people().some((p) => p.id === id));
      this.loaded.set(true);
    } catch {
      this.error.set("Unable to load users. Access changes are disabled.");
    }
  }
  toggle(id: number) {
    this.users = this.users.includes(id) ? this.users.filter((i) => i !== id) : [...this.users, id];
  }
  async save(action: "scale" | "access" | "rebind" | "stop" | "delete") {
    const t = this.target();
    if (this.busy() || t.token !== this.token || (this.scaleOnly() && action !== "scale")) return;
    if (action === "scale" && !validCopies(this.replicas, this.maxCopies)) return;
    this.busy.set(true);
    try {
      if (action === "stop" || action === "delete") {
        const stop = action === "stop";
        const confirmed = await firstValueFrom(
          this.dialog
            .open(ProductionConfirmComponent, {
              data: {
                action: stop ? "Stop serving" : "Delete endpoint",
                name: t.name,
                message: stop
                  ? "This removes the inference endpoint and stops its workloads."
                  : "This deletes the serving history. Imported releases remain available.",
              },
            })
            .afterClosed(),
        );
        if (!confirmed || this.target().token !== this.token) return;
      }
      const result = await firstValueFrom(
        this.api.manageServingTarget({
          name: t.name,
          revision: t.revision,
          token: this.token,
          action,
          ...(action === "scale" ? { replicas: this.replicas } : {}),
          ...(action === "access" ? { users: this.users } : {}),
        }),
      );
      this.done.emit(result);
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not update this endpoint."));
    } finally {
      this.busy.set(false);
    }
  }
}
