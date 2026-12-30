import { Component, inject, Injector, signal } from "@angular/core";
import { MatAutocompleteModule } from "@angular/material/autocomplete";
import { FormsModule } from "@angular/forms";
import { ErrorStateMatcher } from "@angular/material/core";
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
import { ModelImportService } from "../../../api/generated";
import { firstValueFrom, forkJoin, of } from "rxjs";
import { mapApiErrorMessage } from "../../../shared/api-error-message";
import { UserRow } from "../../../state/users/users.reducer";
import {
  AccessGroup,
  GroupAssignment,
  InstanceOption,
  InstanceId,
  assignedInstances,
  groupPermission,
  labelInstances,
} from "./access-groups";
import { AccessGroupsApiService } from "./access-groups-api.service";

export interface AccessGroupsDialogData {
  users: UserRow[];
  groupId?: string;
  useCase?: boolean;
}

function sameSelection<T>(current: T[], saved: T[]): boolean {
  return current.length === saved.length && current.every((id) => saved.includes(id));
}

@Component({
  selector: "app-access-groups-dialog",
  imports: [
    FormsModule,
    MatAutocompleteModule,
    MatButtonModule,
    MatDialogModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
  ],
  templateUrl: "./access-groups-dialog.component.html",
  styleUrl: "./access-groups-dialog.component.scss",
})
export class AccessGroupsDialogComponent {
  private readonly api = inject(AccessGroupsApiService);
  private readonly dialog =
    inject<MatDialogRef<AccessGroupsDialogComponent, boolean>>(MatDialogRef);
  readonly data: AccessGroupsDialogData = inject(MAT_DIALOG_DATA);
  private readonly injector = inject(Injector);
  get selectedInstances() {
    const ids = new Set(this.instanceIds);
    return this.instances().filter((option) => ids.has(option.id));
  }
  permission(option: InstanceOption) {
    return groupPermission(option, this.useCase);
  }
  instanceLabel(option: InstanceOption) {
    if (!this.data.useCase) return option.name;
    return option.name + " · " + this.permission(option);
  }
  eligible(user: UserRow, role: string) {
    return (
      user.role.trim().toLowerCase() === role &&
      user.isActive &&
      (!user.accountStatus || user.accountStatus === "active")
    );
  }
  get suggestions() {
    return this.existing.filter((key) => key.includes(this.useCase));
  }
  existing: string[] = [];
  governed: string[] = [];
  get useCase() {
    if (this.selected?.use_case) return this.selected.use_case;

    const name = this.name.trim().toLowerCase();
    // Consecutive hyphens are significant in catalog IDs (for example qa--existing).
    if (/^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/.test(name)) return name;

    return name
      .replaceAll("ä", "ae")
      .replaceAll("ö", "oe")
      .replaceAll("ü", "ue")
      .replaceAll("ß", "ss")
      .normalize("NFKD")
      .replace(/\p{M}/gu, "")
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "");
  }
  readonly nameErrors: ErrorStateMatcher = {
    isErrorState: (control) =>
      !!(this.name.length || control?.touched) &&
      (!this.name.trim() || (!!this.data.useCase && this.invalidCatalog)),
  };
  get conflictingGroup() {
    if (this.selected || !this.data.useCase) return undefined;
    const key = this.useCase;
    return this.groups().find((group) => group.use_case === key);
  }
  get invalidCatalog() {
    return !this.useCase || this.useCase.length > 63 || !!this.conflictingGroup;
  }
  get needsPair() {
    return this.governed.includes(this.useCase);
  }
  // Existing governed groups must still allow revocation.
  get enablingReview() {
    return !this.selected && this.needsPair;
  }
  readonly hasViewers = this.data.users.some((user) => this.eligible(user, "viewer"));
  readonly hasMembers = this.data.users.some((user) => this.eligible(user, "member"));
  readonly groups = signal<AccessGroup[]>([]);
  readonly instances = signal<InstanceOption[]>([]);
  readonly busy = signal(false);
  readonly loaded = signal(false);
  readonly error = signal("");
  selected?: AccessGroup;
  name = "";
  userIds: number[] = [];
  instanceIds: InstanceId[] = [];
  confirmingDelete = false;

  constructor() {
    void this.reload();
  }

  get hasEdits(): boolean {
    return (
      this.name.trim() !== (this.selected?.name ?? "") ||
      !sameSelection(this.userIds, this.selected?.user_ids ?? []) ||
      !sameSelection(this.instanceIds, this.selected ? assignedInstances(this.selected) : [])
    );
  }

  canClose(result: unknown): boolean {
    return result === true || (!this.busy() && (result === false || !this.hasEdits));
  }

  async reload(): Promise<void> {
    if (this.busy()) return;
    await this.run(async () => {
      this.loaded.set(false);
      const useCase = !!this.data.useCase;
      const { groups, catalog, instances } = await firstValueFrom(
        forkJoin({
          groups: this.api.list(),
          instances: this.api.instances(useCase),
          catalog: useCase ? this.injector.get(ModelImportService).catalogApiModelsGet() : of(null),
        }),
      );
      const matching = groups.filter((group) => !!group.use_case === useCase);
      const group = matching.find((item) => item.id === this.data.groupId);
      if (this.data.groupId && !group) {
        this.error.set("This group was deleted. Close the dialog to refresh the list.");
        return;
      }
      this.groups.set(matching);
      this.instances.set(labelInstances(instances));
      if (catalog) {
        this.governed = catalog.review_targets ?? [];
        this.existing = [
          ...new Set<string>([
            ...(catalog.entries ?? []).map((entry: { target: string }) => entry.target),
            ...(catalog.targets ?? []).map((t: { catalog: string }) => t.catalog),
            ...(catalog.bindings ?? []).map((p: { target: string }) => p.target),
            ...this.governed,
          ]),
        ].filter((key) => !groups.some((g) => g.use_case === key));
      }
      this.choose(group);
      this.loaded.set(true);
    });
  }

  private choose(group?: AccessGroup): void {
    this.selected = group;
    this.name = group?.name ?? "";
    this.userIds = [...(group?.user_ids ?? [])];
    this.instanceIds = group ? assignedInstances(group) : [];
    this.confirmingDelete = false;
  }

  get canSave(): boolean {
    return (
      this.loaded() &&
      !this.busy() &&
      !this.confirmingDelete &&
      !!this.name.trim() &&
      this.hasEdits &&
      (!this.data.useCase ||
        (!this.invalidCatalog && (!this.enablingReview || this.userIds.length >= 2)))
    );
  }

  async save(): Promise<void> {
    if (!this.canSave) return;
    const assignment: GroupAssignment = {
      name: this.name.trim(),
      user_ids: this.userIds,
      instance_ids: this.instanceIds.filter((id) => typeof id === "number"),
      ...(this.data.useCase
        ? {
            use_case: this.useCase,
            serving_ids: this.instanceIds.filter((id) => typeof id === "string"),
          }
        : {}),
    };
    await this.run(async () => {
      await firstValueFrom(this.api.save(assignment, this.selected));
      this.dialog.close(true);
    });
  }

  async remove(group: AccessGroup): Promise<void> {
    if (!this.loaded() || group !== this.selected || !this.confirmingDelete || this.busy()) return;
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
