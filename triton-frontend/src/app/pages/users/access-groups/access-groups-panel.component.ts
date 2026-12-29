import { Component, computed, DestroyRef, inject, input, output, signal } from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { MatButtonModule } from "@angular/material/button";
import { MatCardModule } from "@angular/material/card";
import { forkJoin } from "rxjs";
import { MatIconModule } from "@angular/material/icon";
import { MatDialog } from "@angular/material/dialog";
import { mapApiErrorMessage } from "../../../shared/api-error-message";
import { UserRow } from "../../../state/users/users.reducer";
import {
  AccessGroup,
  AccessGroupsApiService,
  InstanceId,
  assignedInstances,
  labelInstances,
} from "./access-groups-api.service";
import { openAccessGroupsDialog } from "./access-groups-dialog.component";

@Component({
  selector: "app-access-groups-panel",
  imports: [MatButtonModule, MatCardModule, MatIconModule],
  templateUrl: "./access-groups-panel.component.html",
  styleUrl: "./access-groups-panel.component.scss",
})
export class AccessGroupsPanelComponent {
  private readonly api = inject(AccessGroupsApiService);
  private readonly dialog = inject(MatDialog);
  private readonly destroyRef = inject(DestroyRef);
  readonly users = input.required<UserRow[]>();
  readonly changed = output<void>();
  readonly usersLoading = input(false);
  readonly instances = signal(new Map<InstanceId, string>());
  readonly groups = signal<AccessGroup[]>([]);
  readonly useCases = computed(() => this.groups().filter((group) => group.use_case));
  readonly viewerGroups = computed(() => this.groups().filter((group) => !group.use_case));
  readonly loading = signal(false);
  readonly error = signal("");

  constructor() {
    this.load();
  }

  load(): void {
    this.loading.set(true);
    this.error.set("");
    forkJoin({ groups: this.api.list(), instances: this.api.instances(true) })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: ({ groups, instances }) => {
          this.instances.set(new Map(labelInstances(instances).map(({ id, name }) => [id, name])));
          this.groups.set(groups);
          this.loading.set(false);
        },
        error: (error) => {
          this.error.set(mapApiErrorMessage(error, "Could not load access groups."));
          this.loading.set(false);
        },
      });
  }

  memberNames(group: AccessGroup) {
    return (
      this.users()
        .filter((u) => group.user_ids.includes(u.id))
        .map((u) => u.name)
        .join(", ") || "—"
    );
  }
  groupInstances(group: AccessGroup) {
    return assignedInstances(group)
      .map((id) => ({ id, name: this.instances().get(id) ?? "Unavailable instance" }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  open(group?: AccessGroup, useCase = group ? !!group.use_case : true): void {
    openAccessGroupsDialog(this.dialog, { users: this.users(), groupId: group?.id, useCase })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((changed) => {
        if (changed || group) this.load();
        if (changed) this.changed.emit();
      });
  }
}
