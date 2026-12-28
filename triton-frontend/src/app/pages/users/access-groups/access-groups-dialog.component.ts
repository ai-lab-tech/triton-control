import { Component, inject, Injector, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import {
  MAT_DIALOG_DATA,
  MatDialog,
  MatDialogModule,
  MatDialogRef,
} from "@angular/material/dialog";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { ModelImportService, TargetStatus } from "../../../api/generated";
import { firstValueFrom, forkJoin } from "rxjs";
import { mapApiErrorMessage } from "../../../shared/api-error-message";
import { UserRow } from "../../../state/users/users.reducer";
import {
  AccessGroup,
  AccessGroupsApiService,
  GroupAssignment,
  InstanceOption,
} from "./access-groups-api.service";

export interface AccessGroupsDialogData {
  users: UserRow[];
  account?: UserRow;
  groupId?: string;
  useCase?: boolean;
  catalog?: string;
}

function sameSelection(current: number[], saved: number[]): boolean {
  return current.length === saved.length && current.every((id) => saved.includes(id));
}

@Component({
  selector: "app-access-groups-dialog",
  imports: [
    FormsModule,
    MatButtonModule,
    MatDialogModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
  ],
  templateUrl: "./access-groups-dialog.component.html",
  styles: ["mat-form-field { display: block; margin-top: 0.75rem; }"],
})
export class AccessGroupsDialogComponent {
  private readonly api = inject(AccessGroupsApiService);
  private readonly dialog =
    inject<MatDialogRef<AccessGroupsDialogComponent, boolean>>(MatDialogRef);
  readonly data: AccessGroupsDialogData = inject(MAT_DIALOG_DATA);
  private readonly injector = inject(Injector);
  targets: TargetStatus[] = [];
  existing: string[] = [];
  governed: string[] = [];
  modes: Record<string, "team" | "review"> = {};
  get useCase() {
    return (
      this.data.catalog ||
      this.selected?.use_case ||
      this.name
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-|-$/g, "")
    );
  }
  get endpoints() {
    return this.targets.filter((t) => t.catalog === this.useCase && !t.governed);
  }
  get needsPair() {
    return (
      this.governed.includes(this.useCase) ||
      this.endpoints.some((t) => this.modes[t.name] === "review")
    );
  }
  // Revoking access must stay possible even when it leaves too few members to approve.
  get enablingReview() {
    return (
      (!this.selected && this.governed.includes(this.useCase)) ||
      this.endpoints.some(
        (t) => this.modes[t.name] === "review" && this.selected?.endpoints?.[t.name] !== "review",
      )
    );
  }
  setMode(name: string, mode: "team" | "review" | "") {
    if (mode) this.modes[name] = mode;
    else delete this.modes[name];
  }
  readonly hasViewers = this.data.users.some((user) => user.role.trim().toLowerCase() === "viewer");
  readonly groups = signal<AccessGroup[]>([]);
  readonly instances = signal<InstanceOption[]>([]);
  readonly busy = signal(false);
  readonly loaded = signal(false);
  readonly error = signal("");
  selected?: AccessGroup;
  name = "";
  userIds: number[] = [];
  instanceIds: number[] = [];
  confirmingDelete = false;

  constructor() {
    void this.reload();
  }

  get hasEdits(): boolean {
    return (
      this.name.trim() !== (this.selected?.name ?? "") ||
      !sameSelection(this.userIds, this.selected?.user_ids ?? []) ||
      !sameSelection(this.instanceIds, this.selected?.instance_ids ?? []) ||
      JSON.stringify(this.modes) !== JSON.stringify(this.selected?.endpoints ?? {})
    );
  }

  canClose(result: unknown): boolean {
    return result === true || (!this.busy() && (result === false || !this.hasEdits));
  }

  async reload(): Promise<void> {
    await this.run(async () => {
      this.loaded.set(false);
      if (this.data.useCase) {
        const { groups, catalog } = await firstValueFrom(
          forkJoin({
            groups: this.api.list(),
            catalog: this.injector.get(ModelImportService).catalogApiModelsGet(),
          }),
        );
        this.targets = catalog.targets ?? [];
        this.governed = catalog.review_targets ?? [];
        this.existing = [
          ...new Set<string>([
            ...this.targets.map((t) => t.catalog),
            ...catalog.bindings.map((p: { target: string }) => p.target),
            ...this.governed,
          ]),
        ].filter((key) => !groups.some((g) => g.use_case === key));
        const group = groups.find((g) =>
          this.data.catalog
            ? g.use_case === this.data.catalog
            : g.id === this.data.groupId && g.use_case,
        );
        if (this.data.groupId && !group) throw new Error("This use case no longer exists.");
        this.choose(group);
        this.modes = { ...group?.endpoints };
        this.loaded.set(true);
        return;
      }
      const { groups, instances } = await firstValueFrom(
        forkJoin({ groups: this.api.list(), instances: this.api.instances() }),
      );
      const viewers = groups.filter((group) => !group.use_case);
      const group = viewers.find((group) => group.id === this.data.groupId);
      if (this.data.groupId && !group) {
        this.error.set("This group was deleted. Close the dialog to refresh the list.");
        return;
      }
      this.groups.set(viewers);
      this.instances.set(instances);
      this.choose(group);
      this.loaded.set(true);
    });
  }

  private choose(group?: AccessGroup): void {
    this.selected = group;
    this.name = group?.name ?? this.data.catalog ?? "";
    this.userIds = [...(group?.user_ids ?? [])];
    this.instanceIds = [...(group?.instance_ids ?? [])];
    this.confirmingDelete = false;
  }

  async save(): Promise<void> {
    const assignment: GroupAssignment = {
      name: this.name.trim(),
      user_ids: this.userIds,
      instance_ids: this.instanceIds,
      ...(this.data.useCase ? { use_case: this.useCase, endpoints: this.modes } : {}),
    };
    if (!this.loaded() || !assignment.name || !this.hasEdits || this.busy()) return;
    if (this.data.useCase && (!this.useCase || (this.enablingReview && this.userIds.length < 2)))
      return;
    await this.run(async () => {
      await firstValueFrom(this.api.save(assignment, this.selected));
      this.dialog.close(true);
    });
  }

  async remove(group: AccessGroup): Promise<void> {
    if (!this.confirmingDelete || this.busy()) return;
    await this.run(async () => {
      await firstValueFrom(this.api.delete(group));
      this.dialog.close(true);
    });
  }

  private async run(action: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set("");
    try {
      await action();
    } catch (error) {
      this.error.set(mapApiErrorMessage(error, "Could not manage access groups."));
    } finally {
      this.busy.set(false);
    }
  }
}

export function openAccessGroupsDialog(dialog: MatDialog, data: AccessGroupsDialogData) {
  return dialog
    .open<AccessGroupsDialogComponent, AccessGroupsDialogData, boolean>(
      AccessGroupsDialogComponent,
      {
        data,
        width: "36rem",
        maxWidth: "95vw",
        closePredicate: (result, _config, component) =>
          component instanceof AccessGroupsDialogComponent && component.canClose(result),
      },
    )
    .afterClosed();
}
