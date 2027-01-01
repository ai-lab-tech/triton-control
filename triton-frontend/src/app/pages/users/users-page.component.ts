import { MatPaginatorModule } from "@angular/material/paginator";
import { Location, TitleCasePipe } from "@angular/common";
import { MatSlideToggleModule } from "@angular/material/slide-toggle";
import { MatSnackBar } from "@angular/material/snack-bar";
import { ProductionAccess } from "./access-groups/access-groups";
import { AccessGroupsPanelComponent } from "./access-groups/access-groups-panel.component";
import { InstancePickerComponent } from "./instance-picker.component";
import {
  HostListener,
  viewChild,
  Component,
  computed,
  inject,
  signal,
  TemplateRef,
} from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";

import { MatCheckboxModule } from "@angular/material/checkbox";
import { TeamsApiService, TeamMember } from "../teams/teams-api.service";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { InstallationService } from "../../shared/installation/installation.service";

import { FormsModule } from "@angular/forms";
import { MatCardModule } from "@angular/material/card";
import { MatButtonModule } from "@angular/material/button";
import { MatIconModule } from "@angular/material/icon";
import { MatDialog, MatDialogModule } from "@angular/material/dialog";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatSelectModule } from "@angular/material/select";
import { MatInputModule } from "@angular/material/input";
import { MatProgressSpinnerModule } from "@angular/material/progress-spinner";

import { Store } from "@ngrx/store";
import { Actions, ofType } from "@ngrx/effects";
import { toSignal } from "@angular/core/rxjs-interop";
import { catchError, firstValueFrom, map, of, startWith, Subject, switchMap } from "rxjs";
import { ModelImportService, UsersService } from "../../api/generated";

import { NewUserDialogComponent } from "./new-user-dialog/new-user-dialog.component";
import { type UserRow } from "../../state/users/users.reducer";
import {
  addInstanceToUserSucceeded,
  createUserSucceeded,
  deleteUserRequested,
  deleteUserFailed,
  deleteUserSucceeded,
  updateUserRoleFailed,
  updateUserRoleRequested,
  updateUserRoleSucceeded,
  usersDataLoaded,
  usersPageOpened,
} from "../../state/users/users.actions";
import {
  selectUsers,
  selectUsersError,
  selectUsersInstances,
  selectUsersOidcEnabled,
  selectUsersLoading,
} from "../../state/users/users.selectors";

interface AccessDraft {
  role?: string;
  engineer?: boolean;
  instances?: string[];
  error?: string;
}
@Component({
  selector: "app-users-page",
  standalone: true,
  imports: [
    TitleCasePipe,
    MatPaginatorModule,
    InstancePickerComponent,
    AccessGroupsPanelComponent,
    MatSlideToggleModule,
    FormsModule,
    MatCheckboxModule,
    MatCardModule,
    MatButtonModule,
    MatIconModule,
    MatDialogModule,
    MatFormFieldModule,
    MatSelectModule,
    MatInputModule,
    MatProgressSpinnerModule,
  ],
  styleUrl: "./users-page.component.scss",
  templateUrl: "./users-page.component.html",
})
export class UsersPageComponent {
  private readonly store = inject(Store);
  private readonly dialog = inject(MatDialog);
  private readonly usersApi = inject(UsersService);
  private readonly installation = inject(InstallationService);
  readonly production = computed(() => this.installation.snapshot()?.mode === "production");
  readonly engineering = computed(() => this.installation.allows("development_jobs"));
  private readonly modelsApi = inject(ModelImportService);
  private readonly refreshGrants = new Subject<void>();
  readonly accessState = toSignal(
    this.refreshGrants.pipe(
      switchMap(() =>
        this.modelsApi.productionAccess().pipe(
          map((grants: Record<number, ProductionAccess>) => ({ status: "ready" as const, grants })),
          startWith({ status: "loading" as const }),
          catchError(() => of({ status: "failed" as const })),
        ),
      ),
    ),
  );

  loadGrants(): void {
    if (this.production()) this.refreshGrants.next();
  }

  readonly users = toSignal(this.store.select(selectUsers), { initialValue: [] as UserRow[] });
  readonly lastActiveAdminId = computed(() => {
    const admins = this.users().filter(
      (user) => user.isActive && user.role.trim().toLowerCase() === "admin",
    );
    return admins.length === 1 ? admins[0].id : null;
  });
  readonly instances = toSignal(this.store.select(selectUsersInstances), {
    initialValue: [] as string[],
  });
  readonly loading = toSignal(this.store.select(selectUsersLoading), { initialValue: false });
  readonly error = toSignal(this.store.select(selectUsersError), { initialValue: "" });

  private readonly engineeringApi = inject(TeamsApiService);
  private engineeringGroupId = "";
  readonly engineeringMembers = signal<TeamMember[]>([]);
  readonly engineeringBusy = signal(true);
  readonly engineeringError = signal("");

  readonly deleting = signal(false);
  readonly deleteError = signal<{ userId: number; message: string } | null>(null);
  async confirmDelete(user: UserRow, template: TemplateRef<unknown>) {
    const approved = await firstValueFrom(
      this.dialog
        .open(template, {
          data: user,
          width: "28rem",
          ariaLabel: "Delete user?",
          autoFocus: "first-tabbable",
        })
        .afterClosed(),
    );
    if (approved === true) this.deleteUser(user);
  }
  positionActions(event: MouseEvent, menu: HTMLElement): void {
    const trigger = (event.currentTarget as HTMLElement).getBoundingClientRect();
    menu.style.right = Math.max(8, window.innerWidth - trigger.right) + "px";
    if (window.innerHeight - trigger.bottom >= 180) {
      menu.style.top = trigger.bottom + "px";
      menu.style.bottom = "auto";
    } else {
      menu.style.bottom = window.innerHeight - trigger.top + "px";
      menu.style.top = "auto";
    }
  }

  isEngineer(userId: number): boolean {
    return this.engineeringMembers().some(
      (member) => member.user_id === userId && member.is_active,
    );
  }

  async loadEngineeringGroup(): Promise<void> {
    this.engineeringBusy.set(true);
    this.engineeringError.set("");
    try {
      const group = await firstValueFrom(this.engineeringApi.engineeringGroup());
      this.engineeringGroupId = group.id;
      this.engineeringMembers.set(await firstValueFrom(this.engineeringApi.members(group.id)));
    } catch (error) {
      this.engineeringError.set(
        mapApiErrorMessage(error, "Could not load engineering responsibility."),
      );
    } finally {
      this.engineeringBusy.set(false);
    }
  }

  readonly accessPanel = viewChild(AccessGroupsPanelComponent);
  readonly roles = ["viewer", "member", "admin"];
  readonly descriptions: Record<string, string> = {
    viewer: "Read-only access to assigned instances",
    member: "Use assigned instances and add new ones",
    admin: "Manage users, settings and all instances",
  };
  readonly search = signal("");
  readonly roleFilter = signal("");
  readonly statusFilter = signal("");
  readonly engineerOnly = signal(false);
  readonly drafts = signal<Partial<Record<number, AccessDraft>>>({});
  readonly busy = signal(false);
  readonly snack = inject(MatSnackBar);
  readonly visible = computed(() =>
    this.users().filter((u) => {
      const term = this.search().trim().toLowerCase();
      return (
        (!term || [u.name, u.email].some((s) => s.toLowerCase().includes(term))) &&
        (!this.roleFilter() || u.role.trim().toLowerCase() === this.roleFilter()) &&
        (!this.engineerOnly() || this.isEngineer(u.id)) &&
        (!this.statusFilter() || this.statusFilter() === this.status(u))
      );
    }),
  );
  private readonly location = inject(Location);
  readonly pageSize = 50;
  readonly pageIndex = signal(0);
  readonly currentPage = computed(() =>
    Math.min(this.pageIndex(), Math.max(0, Math.ceil(this.visible().length / this.pageSize) - 1)),
  );
  readonly pageRows = computed(() => {
    const start = this.currentPage() * this.pageSize;
    return this.visible().slice(start, start + this.pageSize);
  });

  // Search may contain email addresses. Keep it out of URLs and request logs.
  saveFilters(page = 0) {
    this.pageIndex.set(page);
    const filters = {
      search: this.search(),
      role: this.roleFilter(),
      status: this.statusFilter(),
      engineerOnly: this.engineerOnly(),
      page,
    };
    this.location.replaceState(this.location.path(true), "", {
      ...(this.location.getState() as object),
      userFilters: filters,
    });
  }

  readonly dirty = computed(() => Object.keys(this.drafts()).length > 0);
  readonly savingRoleFor = signal<number | null>(null);
  readonly blocked = computed(
    () => this.busy() || this.deleting() || this.savingRoleFor() !== null,
  );
  readonly adminName = signal("");
  status(user: UserRow) {
    return user.accountStatus ?? (user.isActive ? "active" : "inactive");
  }
  stage(user: UserRow, patch: AccessDraft) {
    if (this.blocked()) return;
    const draft = { ...this.drafts()[user.id], ...patch };
    delete draft.error;
    if (draft.role === "admin") delete draft.instances;
    if (draft.role === user.role.trim().toLowerCase() || user.id === this.lastActiveAdminId())
      delete draft.role;
    if (draft.engineer === this.isEngineer(user.id)) delete draft.engineer;
    if (
      draft.instances &&
      draft.instances.length === user.instances.length &&
      draft.instances.every((i) => user.instances.includes(i))
    )
      delete draft.instances;
    this.replace(user.id, draft);
  }
  private replace(id: number, draft: AccessDraft) {
    this.drafts.update((all) => {
      const next = { ...all };
      if (Object.keys(draft).length) next[id] = draft;
      else delete next[id];
      return next;
    });
  }
  discard(user: UserRow) {
    if (!this.blocked()) this.replace(user.id, {});
  }
  difference(items: string[], others: string[]) {
    return items.filter((i) => !others.includes(i)).join(", ");
  }
  canLeave() {
    return !this.blocked() && (!this.dirty() || window.confirm("Discard unsaved user changes?"));
  }
  @HostListener("window:beforeunload", ["$event"])
  onUnload(event: BeforeUnloadEvent) {
    if (this.dirty() || this.busy()) event.preventDefault();
  }

  async save(user: UserRow, confirmation: TemplateRef<unknown>) {
    const draft = this.drafts()[user.id];
    if (this.blocked() || !draft) return;
    if (draft.role && this.lastActiveAdminId() === user.id) {
      this.snack.open("Keep at least one active admin. Save a promotion first.", "Close", {
        duration: 6000,
      });
      return;
    }
    this.busy.set(true);
    try {
      if (draft.role === "admin") {
        this.adminName.set(user.name + " (" + user.role + " → admin)");
        const approved = await firstValueFrom(
          this.dialog
            .open(confirmation, {
              width: "30rem",
              ariaLabel: "Grant admin access?",
              autoFocus: "first-tabbable",
            })
            .afterClosed(),
        );
        if (approved !== true) return;
      }
      if (await this.persist(user, { ...draft })) {
        this.snack.open("Changes saved for " + user.name, "Close", { duration: 4000 });
      }
    } finally {
      this.busy.set(false);
    }
  }

  private async persist(user: UserRow, pending: AccessDraft) {
    const userId = user.id;
    delete pending.error;
    let saved = false;
    const complete = (field: keyof AccessDraft) => {
      delete pending[field];
      saved = true;
      this.replace(userId, { ...pending });
    };
    const saveRole = async (role: string) => {
      if (this.lastActiveAdminId() === userId)
        throw new Error("Cannot change the last active admin.");
      const updated = await firstValueFrom(
        this.usersApi.updateUserRoleApiAuthUsersUserIdRolePut({ role }, userId),
      );
      this.store.dispatch(updateUserRoleSucceeded({ userId, role, isActive: updated.is_active }));
      complete("role");
    };
    try {
      // Reduce privileges before adding assignments. Apply elevations last.
      if (
        pending.role &&
        this.roles.indexOf(pending.role) < this.roles.indexOf(user.role.trim().toLowerCase())
      )
        await saveRole(pending.role);
      if (pending.instances && !this.production()) {
        const instances = pending.instances;
        await firstValueFrom(
          this.usersApi.updateUserInstancesApiAuthUsersUserIdInstancesPut(
            { assigned_instances: instances },
            userId,
          ),
        );
        this.store.dispatch(addInstanceToUserSucceeded({ userId, instances }));
        complete("instances");
      }
      if (pending.engineer !== undefined) {
        if (!this.engineering() || !this.engineeringGroupId || this.engineeringError())
          throw new Error("Engineering group unavailable.");
        this.engineeringMembers.set(
          await firstValueFrom(
            this.engineeringApi.setMember(this.engineeringGroupId, userId, pending.engineer),
          ),
        );
        complete("engineer");
      }
      if (pending.role) await saveRole(pending.role);
      return true;
    } catch (error) {
      pending.error =
        (saved ? "Some changes were saved. " : "") +
        mapApiErrorMessage(error, "Could not save changes. Review and retry.");
      this.replace(userId, pending);
      return false;
    }
  }

  pendingRoleByUserId: Record<number, string> = {};
  readonly lifecycleMessage = signal("");
  readonly manualLink = signal("");
  readonly lifecycleActionRunning = signal(false);
  readonly passwordResetUserId = signal<number | null>(null);
  private readonly oidcEnabled = toSignal(this.store.select(selectUsersOidcEnabled), {
    initialValue: false,
  });
  readonly emailLifecycleAvailable = signal(false);
  readonly registrationOnly = computed(
    () => !this.oidcEnabled() && !this.emailLifecycleAvailable(),
  );
  readonly emailLifecycleStatus = signal<"loading" | "disabled" | "enabled" | "unavailable">(
    "loading",
  );

  constructor() {
    const filters = (
      this.location.getState() as {
        userFilters?: {
          search: string;
          role: string;
          status: string;
          page: number;
          engineerOnly: boolean;
        };
      } | null
    )?.userFilters;
    if (filters) {
      this.engineerOnly.set(this.engineering() && filters.engineerOnly === true);
      this.search.set(typeof filters.search === "string" ? filters.search : "");
      if (this.roles.includes(filters.role)) this.roleFilter.set(filters.role);
      if (["active", "inactive", "invitation_pending", "approval_pending"].includes(filters.status))
        this.statusFilter.set(filters.status);
      if (Number.isSafeInteger(filters.page) && filters.page >= 0) this.pageIndex.set(filters.page);
    }
    const actions$ = inject(Actions);
    actions$
      .pipe(ofType(deleteUserFailed, deleteUserSucceeded), takeUntilDestroyed())
      .subscribe((action) => {
        this.deleting.set(false);
        if ("message" in action) this.deleteError.set(action);
        else {
          this.snack.open("User deleted", "Close", { duration: 4000 });
        }
      });

    actions$
      .pipe(ofType(updateUserRoleSucceeded, deleteUserSucceeded), takeUntilDestroyed())
      .subscribe(() => {
        if (!this.production()) return;
        this.accessPanel()?.load();
        this.loadGrants();
      });

    // Sync pendingRoleByUserId when data loads or a role update settles
    actions$.pipe(ofType(usersDataLoaded), takeUntilDestroyed()).subscribe(({ users }) => {
      this.pendingRoleByUserId = Object.fromEntries(
        users.map((u) => [u.id, u.role.trim().toLowerCase()]),
      );
    });

    actions$.pipe(ofType(createUserSucceeded), takeUntilDestroyed()).subscribe(({ user }) => {
      this.pendingRoleByUserId = {
        ...this.pendingRoleByUserId,
        [user.id]: user.role.trim().toLowerCase(),
      };
    });

    actions$
      .pipe(ofType(updateUserRoleSucceeded), takeUntilDestroyed())
      .subscribe(({ userId, role }) => {
        this.pendingRoleByUserId = { ...this.pendingRoleByUserId, [userId]: role };
        this.savingRoleFor.set(null);
      });

    actions$
      .pipe(ofType(updateUserRoleFailed), takeUntilDestroyed())
      .subscribe(({ userId, prevRole }) => {
        this.pendingRoleByUserId = { ...this.pendingRoleByUserId, [userId]: prevRole };
        this.savingRoleFor.set(null);
      });

    this.store.dispatch(usersPageOpened());
    void this.loadEmailLifecycleAvailability();
    if (this.engineering()) void this.loadEngineeringGroup();
    this.loadGrants();
  }

  get lifecycleActionDisabledReason(): string {
    switch (this.emailLifecycleStatus()) {
      case "loading":
        return "Checking account email lifecycle availability.";
      case "disabled":
        return "Enable manual-link or SMTP email lifecycle in Settings.";
      case "unavailable":
        return "Account email lifecycle availability could not be loaded.";
      default:
        return "";
    }
  }

  openNewUserDialog(): void {
    this.dialog.open(NewUserDialogComponent, {
      width: "520px",
      panelClass: "custom-dialog",
      data: {
        emailLifecycleAvailable: this.emailLifecycleAvailable(),
      },
    });
  }

  deleteUser(user: UserRow): void {
    if (this.blocked() || this.drafts()[user.id] || this.lastActiveAdminId() === user.id) return;
    this.deleting.set(true);
    this.deleteError.set(null);
    this.store.dispatch(deleteUserRequested({ userId: user.id, email: user.email }));
  }

  updateRole(user: UserRow, role: string): void {
    if (!role || this.blocked() || this.lastActiveAdminId() === user.id) {
      return;
    }
    if (role === user.role.trim().toLowerCase() && user.isActive) {
      return;
    }
    this.savingRoleFor.set(user.id);

    this.store.dispatch(
      updateUserRoleRequested({ userId: user.id, role, prevRole: user.role.trim().toLowerCase() }),
    );
  }

  approveUser(user: UserRow): void {
    const role = this.pendingRoleByUserId[user.id] || user.role.trim().toLowerCase() || "viewer";
    this.updateRole(user, role);
  }

  async reissueInvitation(user: UserRow): Promise<void> {
    if (!this.emailLifecycleAvailable() || this.lifecycleActionRunning()) {
      return;
    }
    await this.runLifecycleAction(async () => {
      const response = await firstValueFrom(
        this.usersApi.reissueInvitationEndpointApiAuthInvitationsUserIdReissuePost(user.id),
      );
      this.showLifecycleResponse(response, "Invitation reissued.");
    });
  }

  async revokeInvitation(user: UserRow): Promise<void> {
    if (!this.emailLifecycleAvailable() || this.lifecycleActionRunning()) {
      return;
    }
    await this.runLifecycleAction(async () => {
      await firstValueFrom(
        this.usersApi.revokeInvitationEndpointApiAuthInvitationsUserIdDelete(user.id),
      );
      this.lifecycleMessage.set("Invitation canceled.");
      this.manualLink.set("");
      this.store.dispatch(usersPageOpened());
    });
  }

  async issuePasswordReset(user: UserRow): Promise<void> {
    if (!this.emailLifecycleAvailable() || this.lifecycleActionRunning()) {
      return;
    }
    this.passwordResetUserId.set(user.id);
    try {
      await this.runLifecycleAction(async () => {
        this.lifecycleMessage.set(
          "Issuing password reset… Delivery may take a few seconds to complete.",
        );
        const response = await firstValueFrom(
          this.usersApi.adminResetEndpointApiAuthPasswordResetsPost({ user_id: user.id }),
        );
        this.showLifecycleResponse(response, "Password reset issued.");
      });
    } finally {
      this.passwordResetUserId.set(null);
    }
  }

  async copyManualLink(): Promise<void> {
    const link = this.manualLink();
    if (!link) return;
    await navigator.clipboard.writeText(link);
    this.lifecycleMessage.set("One-time link copied.");
  }

  private showLifecycleResponse(
    response: { manual_link?: string | null; delivered?: boolean },
    fallback: string,
  ): void {
    const link = response.manual_link ?? "";
    this.manualLink.set(link);
    this.lifecycleMessage.set(
      response.delivered
        ? "Email accepted by the SMTP server."
        : link
          ? "Copy this link now and transfer it through a trusted channel."
          : fallback,
    );
  }

  private async runLifecycleAction(action: () => Promise<void>): Promise<void> {
    if (this.lifecycleActionRunning()) {
      return;
    }
    this.lifecycleActionRunning.set(true);
    this.lifecycleMessage.set("");
    this.manualLink.set("");
    try {
      await action();
    } catch (error: unknown) {
      this.lifecycleMessage.set(
        (error as { error?: { detail?: string } })?.error?.detail ?? "Lifecycle action failed.",
      );
    } finally {
      this.lifecycleActionRunning.set(false);
    }
  }

  private async loadEmailLifecycleAvailability(): Promise<void> {
    try {
      const settings = await firstValueFrom(
        this.usersApi.getEmailSettingsEndpointApiAuthEmailSettingsGet(),
      );
      const available =
        settings.delivery_mode === "manual-link" || settings.delivery_mode === "smtp";
      this.emailLifecycleAvailable.set(available);
      this.emailLifecycleStatus.set(available ? "enabled" : "disabled");
    } catch {
      this.emailLifecycleAvailable.set(false);
      this.emailLifecycleStatus.set("unavailable");
    }
  }
}
