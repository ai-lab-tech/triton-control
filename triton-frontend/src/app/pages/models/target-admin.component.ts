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
  imports: [MatFormFieldModule, MatInputModule, FormsModule, MatButtonModule],
  styleUrl: "./models.component.scss",
  styles: [":host{padding:0}"],
  template: ` @let t = target();
    <fieldset [disabled]="busy()">
      <legend>Manage endpoint {{ t.name }}</legend>
      @if (error()) {
        <p role="alert" class="problem">{{ error() }}</p>
      }
      @if (t.token !== token) {
        <p>Settings changed. Close and reopen to review the latest settings.</p>
      } @else if (!["Ready", "Stopped", "Idle", "Degraded", "Failed"].includes(t.phase)) {
        <p>Wait for the current operation to finish.</p>
      } @else {
        @if (t.rotations?.length) {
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
        @if (t.phase !== "Failed") {
          <div class="row">
            <mat-form-field appearance="outline"
              ><mat-label>Replicas</mat-label
              ><input matInput type="number" min="1" max="32" [(ngModel)]="replicas"
            /></mat-form-field>
            <button
              mat-stroked-button
              [disabled]="
                replicas === t.replicas || replicas < 1 || replicas > 32 || replicas % 1 !== 0
              "
              (click)="save('scale')"
            >
              Apply replicas
            </button>
          </div>
        }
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
          <button mat-stroked-button color="warn" (click)="save('delete')">Delete endpoint</button>
        } @else {
          <button mat-stroked-button color="warn" (click)="save('stop')">Stop serving</button>
        }
      }
      <button mat-button (click)="cancelled.emit()">Close</button>
    </fieldset>`,
})
export class TargetAdminComponent implements OnInit {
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
  replicas = 1;
  token = "";
  async ngOnInit() {
    const t = this.target();
    this.token = t.token;
    this.replicas = t.replicas;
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
    if (this.busy() || t.token !== this.token) return;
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
