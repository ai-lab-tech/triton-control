import { Component, computed, DestroyRef, inject, input, output, signal } from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { MatButtonModule } from "@angular/material/button";
import { MatCardModule } from "@angular/material/card";
import { forkJoin, Subscription } from "rxjs";
import { MatIconModule } from "@angular/material/icon";
import { MatDialog } from "@angular/material/dialog";
import { mapApiErrorMessage } from "../../../shared/api-error-message";
import { UserRow } from "../../../state/users/users.reducer";
import {
  AccessGroup,
  InstanceId,
  InstanceOption,
  groupPermission,
  ProductionAccess,
  assignedInstances,
  labelInstances,
} from "./access-groups";
import { AccessGroupsApiService } from "./access-groups-api.service";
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
  private readonly options = signal(new Map<InstanceId, InstanceOption>());
  private readonly registered = new Map<string, string>();
  private readonly servingOptions = new Map<string, InstanceOption>();
  readonly groups = signal<AccessGroup[]>([]);
  readonly useCases = computed(() => this.groups().filter((group) => group.use_case));
  readonly viewerGroups = computed(() => this.groups().filter((group) => !group.use_case));
  readonly loading = signal(false);
  readonly error = signal("");

  private request?: Subscription;

  constructor() {
    this.load();
  }

  load(): void {
    this.request?.unsubscribe();
    this.loading.set(true);
    this.error.set("");
    this.request = forkJoin({ groups: this.api.list(), instances: this.api.instances(true) })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: ({ groups, instances }) => {
          const labels = labelInstances(instances);
          this.options.set(new Map(labels.map((option) => [option.id, option])));
          this.registered.clear();
          this.servingOptions.clear();
          instances.forEach(({ id, name }, index) => {
            if (typeof id === "number") this.registered.set(name, labels[index].name);
            else this.servingOptions.set(name, labels[index]);
          });
          this.groups.set(groups);
          this.loading.set(false);
        },
        error: (error) => {
          this.error.set(mapApiErrorMessage(error, "Could not load access groups."));
          this.loading.set(false);
        },
      });
  }

  assignments(
    user: Pick<UserRow, "role" | "instances" | "id">,
    access?: Partial<ProductionAccess>,
  ) {
    const member = user.role.trim().toLowerCase() === "member";
    const groups = member ? this.useCases() : this.viewerGroups();
    const catalogs = new Set(access?.groups ?? []);
    const directModes = new Map<string, string>();
    const direct = [
      ...user.instances.map((name) => this.registered.get(name) ?? name),
      ...(access?.direct_endpoints ?? []).map((name) => {
        const option = this.servingOptions.get(name);
        const display = option?.name ?? name;
        if (!option) directModes.set(display, "Access unknown");
        else if (member && typeof option.id === "string" && option.id.startsWith("instance:"))
          directModes.set(display, "Deploy & scale");
        return display;
      }),
    ];
    const rows = groups
      .filter((g) => g.user_ids.includes(user.id))
      .map((g) => {
        const modes = new Map<string, string>();
        const sources = new Map<string, string>();
        const instances = g.instance_ids.map(
          (id) => this.options().get(id)?.name ?? "Unavailable instance",
        );
        for (const name of access?.group_endpoints?.[g.id] ?? []) {
          const option = this.servingOptions.get(name);
          const display = option?.name ?? name;
          instances.push(display);
          if (member && option?.catalog && catalogs.has(option.catalog)) {
            modes.set(
              display,
              String(option.id).startsWith("rollout:")
                ? "Two-person approval"
                : "Deploy, scale & stop",
            );
            if (option.catalog !== g.use_case) sources.set(display, "Group access");
          } else modes.set(display, "View only");
        }
        return {
          name: g.name,
          instances: instances.sort((a, b) => a.localeCompare(b)),
          modes,
          sources,
        };
      });
    const names = new Set([...direct, ...rows.flatMap((row) => row.instances)]);
    return { rows, direct, directModes, count: names.size };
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
      .map((id) => {
        const option = this.options().get(id);
        return {
          id,
          name: option?.name ?? "Unavailable instance",
          permission: option ? groupPermission(option, group.use_case) : "",
        };
      })
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  open(group?: AccessGroup, useCase = group ? !!group.use_case : true): void {
    if (this.loading() || this.usersLoading()) return;
    openAccessGroupsDialog(this.dialog, { users: this.users(), groupId: group?.id, useCase })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((changed) => {
        if (changed || group) {
          this.load();
          this.changed.emit();
        }
      });
  }
}
