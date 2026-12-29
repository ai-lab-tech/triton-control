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
import { ModelImportService, TargetStatus } from "../../api/generated";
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
  styles: [
    ":host{padding:0} fieldset{background:white;border-color:#cbd5e1} legend{font-weight:600;padding-inline:0.5rem} .replica-controls{align-items:start;max-width:36rem} button{margin:0 0.5rem 0.5rem 0} button[color=warn]{color:#b42318;border-color:#c9837d}",
  ],
  template: ` @let t = target();
    <fieldset [disabled]="busy()">
      <legend>
        {{
          memberMode() ? (t.can_stop ? "Manage instance" : "Change copies") : "Manage instance"
        }}
        · {{ t.name }}
      </legend>
      @if (error()) {
        <p role="alert" class="problem">{{ error() }}</p>
      }
      @if (t.token !== token) {
        <p>Settings changed. Close and reopen to review the latest settings.</p>
      } @else if (t.phase === "Recovering" && !memberMode()) {
        <p>Restarting the previous models.</p>
        <button mat-stroked-button color="warn" (click)="save('stop')">Stop serving</button>
      } @else if (!["Ready", "Stopped", "Idle", "Degraded", "Failed"].includes(t.phase)) {
        <p>Wait for the current operation to finish.</p>
      } @else {
        @if (!memberMode() && t.rotations?.length) {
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
        @if (t.applied || (!memberMode() && t.phase !== "Failed")) {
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
        @if (!memberMode() && t.users?.length) {
          <p>{{ t.users.length }} individual grants remain alongside group access.</p>
          <button mat-stroked-button (click)="save('access')">Remove individual grants</button>
        }
        @if (!memberMode() || t.can_stop) {
          @if (!memberMode() && (t.phase === "Stopped" || t.phase === "Idle")) {
            <button mat-stroked-button color="warn" (click)="save('delete')">
              Delete instance
            </button>
          } @else {
            <button mat-stroked-button color="warn" (click)="save('stop')">Stop serving</button>
          }
        }
      }
      <button mat-stroked-button (click)="cancelled.emit()">Close</button>
    </fieldset>`,
})
export class TargetAdminComponent implements OnInit {
  readonly copyProgress = copyProgress;
  readonly memberMode = input(false);
  readonly target = input.required<TargetStatus>();
  readonly done = output<TargetStatus | null>();
  readonly cancelled = output<void>();
  readonly error = signal("");
  readonly busy = signal(false);
  private readonly dialog = inject(MatDialog);
  private readonly api = inject(ModelImportService);
  readonly maxCopies = COMMUNITY_MAX_COPIES;
  replicas = 1;
  token = "";
  ngOnInit() {
    const t = this.target();
    this.token = t.token;
    this.replicas = t.replicas;
  }
  async save(action: "scale" | "access" | "rebind" | "stop" | "delete") {
    const t = this.target();
    if (
      this.busy() ||
      t.token !== this.token ||
      (this.memberMode() && action !== "scale" && !(action === "stop" && t.can_stop))
    )
      return;
    if (action === "scale" && !validCopies(this.replicas, this.maxCopies)) return;
    this.busy.set(true);
    try {
      if (action === "stop" || action === "delete" || action === "access") {
        const stop = action === "stop";
        const confirmed = await firstValueFrom(
          this.dialog
            .open(ProductionConfirmComponent, {
              data: {
                action:
                  action === "access"
                    ? "Remove individual grants"
                    : stop
                      ? "Stop serving"
                      : "Delete instance",
                name: t.name,
                message:
                  action === "access"
                    ? "This revokes all individual grants on this instance. Group access stays unchanged."
                    : stop
                      ? "This stops all models on this instance and removes its pods. You can start it again from Models."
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
          ...(action === "access" ? { users: [] } : {}),
        }),
      );
      this.done.emit(result);
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not update this instance."));
    } finally {
      this.busy.set(false);
    }
  }
}
