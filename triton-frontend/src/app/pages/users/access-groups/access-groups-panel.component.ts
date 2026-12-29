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
  InstanceOption,
  groupPermission,
  ProductionAccess,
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
  private readonly options = new Map<InstanceId, InstanceOption>();
  private readonly registered = new Map<string, string>();
  private readonly servingOptions = new Map<string, InstanceOption>();
  private readonly serving = new Map<string, string>();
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
          const labels = labelInstances(instances);
          this.instances.set(new Map(labels.map(({ id, name }) => [id, name])));
          this.options.clear();
          for (const option of labels) this.options.set(option.id, option);
          this.registered.clear();
          this.serving.clear();
          this.servingOptions.clear();
          instances.forEach(({ id, name }, index) => {
            const map = typeof id === "number" ? this.registered : this.serving;
            map.set(name, labels[index].name);
            if (typeof id === "string") this.servingOptions.set(name, labels[index]);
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
    const catalogs = new Set([...(access?.groups ?? []), ...(access?.profile_catalogs ?? [])]);
    const modes = new Map<string, string>();
    const sources = new Map<string, string>();
    const label = (name: string) => {
      const display = this.serving.get(name) ?? name;
      const option = this.servingOptions.get(name);
      const catalog = option?.catalog;
      let permission = "View only";
      if (member && catalog && catalogs.has(catalog)) {
        if (String(option.id).startsWith("rollout:")) permission = "Two-person approval";
        else if (Object.values(access?.group_endpoints ?? {}).some((names) => names.includes(name)))
          permission = "Deploy, scale & stop";
      }
      if (
        member &&
        permission === "View only" &&
        access?.direct_endpoints?.includes(name) &&
        !String(option?.id).startsWith("rollout:")
      )
        permission = "Deploy & scale";
      if (
        catalog &&
        (permission === "Deploy, scale & stop" || permission === "Two-person approval")
      ) {
        const via = access?.groups?.includes(catalog) ? "group" : "profile";
        sources.set(display, via === "group" ? "Group access" : "Shared through a profile");
      }
      modes.set(display, permission);
      return display;
    };
    const direct = [
      ...user.instances.map((name) => this.registered.get(name) ?? name),
      ...(access?.direct_endpoints ?? []).map(label),
    ];
    const rows = groups
      .filter((g) => g.user_ids.includes(user.id))
      .map((g) => ({
        name: g.name,
        instances: [
          ...g.instance_ids.map((id) => this.instances().get(id) ?? "Unavailable instance"),
          ...(access?.group_endpoints?.[g.id] ?? []).map(label),
        ].sort((a, b) => a.localeCompare(b)),
      }));
    const names = new Set([...direct, ...rows.flatMap((row) => row.instances)]);
    const shared = (access?.profile_catalogs ?? []).map(
      (key) => this.useCases().find((group) => group.use_case === key)?.name ?? key,
    );
    return { rows, direct, modes, sources, shared, count: names.size };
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
        const option = this.options.get(id);
        return {
          id,
          name: option?.name ?? "Unavailable instance",
          permission: option ? groupPermission(option, group.use_case) : "",
        };
      })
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
