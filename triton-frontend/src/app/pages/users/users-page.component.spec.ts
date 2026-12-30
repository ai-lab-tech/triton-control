/* eslint-disable @typescript-eslint/no-explicit-any */
import { HttpClient } from "@angular/common/http";
import { TestBed } from "@angular/core/testing";
import { MatDialog } from "@angular/material/dialog";
import { of, Subject, throwError } from "rxjs";
import { Action } from "@ngrx/store";
import { MockStore, provideMockStore } from "@ngrx/store/testing";
import { provideMockActions } from "@ngrx/effects/testing";
import { ModelImportService, InstancesService, UsersService } from "../../api/generated/index";
import { TeamsApiService } from "../teams/teams-api.service";
import { AccessGroupsApiService } from "./access-groups/access-groups-api.service";
import { UsersPageComponent } from "./users-page.component";
import { InstallationService } from "../../shared/installation/installation.service";
import { selectUsers, selectUsersInstances } from "../../state/users/users.selectors";
import {
  deleteUserRequested,
  deleteUserFailed,
  updateUserRoleFailed,
  updateUserRoleRequested,
  updateUserRoleSucceeded,
} from "../../state/users/users.actions";

describe("UsersPageComponent", () => {
  let usersApiMock: jasmine.SpyObj<UsersService>;
  let instancesApiMock: jasmine.SpyObj<InstancesService>;
  let dialogMock: jasmine.SpyObj<MatDialog>;
  let mockStore: MockStore;
  let actionsSubject: Subject<Action>;

  beforeEach(async () => {
    usersApiMock = jasmine.createSpyObj<UsersService>("UsersService", [
      "listUsersApiAuthUsersGet",
      "authOptionsEndpointApiAuthOptionsGet",
      "getEmailSettingsEndpointApiAuthEmailSettingsGet",
      "registerUserEndpointApiAuthRegisterPost",
      "updateUserInstancesApiAuthUsersUserIdInstancesPut",
      "deleteUserApiAuthUsersUserIdDelete",
      "updateUserRoleApiAuthUsersUserIdRolePut",
      "adminResetEndpointApiAuthPasswordResetsPost",
      "reissueInvitationEndpointApiAuthInvitationsUserIdReissuePost",
      "revokeInvitationEndpointApiAuthInvitationsUserIdDelete",
    ]);
    instancesApiMock = jasmine.createSpyObj<InstancesService>("InstancesService", [
      "listInstancesApiInstancesGet",
    ]);
    dialogMock = jasmine.createSpyObj<MatDialog>("MatDialog", ["open"]);
    actionsSubject = new Subject<Action>();

    usersApiMock.authOptionsEndpointApiAuthOptionsGet.and.returnValue(
      of({ oidc_enabled: true } as any),
    );
    usersApiMock.getEmailSettingsEndpointApiAuthEmailSettingsGet.and.returnValue(
      of({ delivery_mode: "disabled" } as any),
    );
    usersApiMock.listUsersApiAuthUsersGet.and.returnValue(of([] as any));
    instancesApiMock.listInstancesApiInstancesGet.and.returnValue(of([] as any));
    dialogMock.open.and.returnValue({ afterClosed: () => of(undefined) } as any);

    await TestBed.configureTestingModule({
      imports: [UsersPageComponent],
      providers: [
        {
          provide: ModelImportService,
          useValue: {
            productionAccess: () =>
              of({
                2: {
                  groups: ["iris"],
                  group_endpoints: { one: ["blue"] },
                  profile_catalogs: ["production"],
                  endpoints: ["blue"],
                },
              }),
          },
        },
        {
          provide: TeamsApiService,
          useValue: {
            engineeringGroup: () => of({ id: "engineering" }),
            members: () => of([]),
            setMember: () => of([]),
          },
        },
        {
          provide: AccessGroupsApiService,
          useValue: {
            list: () =>
              of([{ id: "one", name: "iris", use_case: "iris", user_ids: [2], instance_ids: [] }]),
            instances: () => of([]),
          },
        },
        provideMockStore(),
        provideMockActions(() => actionsSubject),
        { provide: HttpClient, useValue: {} },
        { provide: UsersService, useValue: usersApiMock },
        { provide: InstancesService, useValue: instancesApiMock },
        { provide: MatDialog, useValue: dialogMock },
      ],
    }).compileComponents();

    mockStore = TestBed.inject(MockStore);
    mockStore.overrideSelector(selectUsers, []);
    mockStore.overrideSelector(selectUsersInstances, []);
  });

  afterEach(() => {
    mockStore.resetSelectors();
  });

  it("replaces a pending access request after a role change", () => {
    // Arrange
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { identity_admin: true },
      explanation: "Production",
    });
    const first = new Subject<any>();
    const second = new Subject<any>();
    spyOn(TestBed.inject(ModelImportService), "productionAccess").and.returnValues(first, second);
    const page = TestBed.createComponent(UsersPageComponent).componentInstance;

    // Act
    actionsSubject.next(updateUserRoleSucceeded({ userId: 2, role: "viewer" }));
    const refreshing = page.accessState();
    second.next({});
    first.next({ 2: { groups: ["old"] } });

    // Assert
    expect(refreshing?.status).toBe("loading");
    expect(page.accessState()).toEqual({ status: "ready", grants: {} });
  });

  it("lets an administrator retry a failed access lookup without reloading accounts", () => {
    // Arrange
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { identity_admin: true },
      explanation: "Production",
    });
    const lookup = spyOn(TestBed.inject(ModelImportService), "productionAccess").and.returnValues(
      throwError(() => new Error("offline")),
      of({} as any),
    );
    const fixture = TestBed.createComponent(UsersPageComponent);
    fixture.detectChanges();

    // Act
    fixture.nativeElement.querySelector('[role="alert"] button').click();
    fixture.detectChanges();

    // Assert
    expect(lookup).toHaveBeenCalledTimes(2);
    expect(fixture.componentInstance.accessState()?.status).toBe("ready");
    expect(fixture.nativeElement.textContent).not.toContain("Could not load production access");
  });

  it("shows production endpoint grants without development assignments", async () => {
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { identity_admin: true },
      explanation: "Production",
    });
    mockStore.overrideSelector(selectUsers, [
      {
        id: 2,
        name: "Sam",
        email: "sam@example.org",
        role: "member",
        auth: "local",
        instances: [],
        isActive: true,
      },
    ]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("1 use case group");
    expect(fixture.nativeElement.textContent).not.toContain("ML engineer");
    const grants = fixture.nativeElement.querySelector("details.grants");
    expect(grants.querySelector("summary").textContent.trim()).toBe(
      "1 use case group · 1 instance",
    );
    expect(grants.textContent).toContain("iris");
    expect(grants.textContent).not.toContain("Models shared through profiles");
    expect(grants.textContent).not.toContain("production");
    expect(grants.textContent).toContain("blue");
    expect(fixture.nativeElement.textContent).not.toContain("View details");
    expect(fixture.nativeElement.querySelector(".auth-badge").textContent).toContain("Local");
  });

  it("expands instance access inline for a mixed-case production member", async () => {
    // Arrange
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { identity_admin: true },
      explanation: "Production",
    });
    const account = {
      id: 2,
      name: "Sam",
      email: "sam@example.org",
      role: " Member ",
      auth: "local" as const,
      instances: [],
      isActive: true,
    };
    mockStore.overrideSelector(selectUsers, [account]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    (fixture.componentInstance as any).dialog = dialogMock;
    await fixture.whenStable();
    fixture.detectChanges();

    // Act
    const grants = fixture.nativeElement.querySelector("details.grants");
    grants.querySelector("summary").click();

    // Assert
    expect(grants.open).toBeTrue();
    expect(grants.textContent).toContain("iris");
    expect(grants.textContent).toContain("blue");
    expect(grants.textContent).not.toContain("Direct assignments");
    expect(dialogMock.open).not.toHaveBeenCalled();
  });

  it("protects the sole active admin until a second admin becomes active", () => {
    // Arrange
    const owner = {
      id: 1,
      name: "Owner",
      email: "owner@example.test",
      role: "admin",
      isActive: true,
      auth: "local" as const,
      instances: [],
    };
    const invited = { ...owner, id: 2, name: "Invited", isActive: false };
    const selector = mockStore.overrideSelector(selectUsers, [owner, invited]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    const deleteOwner = () => fixture.nativeElement.querySelector("#actions-1 .app-menu-danger");

    // Act
    fixture.detectChanges();

    // Assert
    expect(fixture.componentInstance.lastActiveAdminId()).toBe(owner.id);
    expect(deleteOwner().disabled).toBeTrue();
    expect(deleteOwner().textContent).toContain("last active admin");
    expect(fixture.nativeElement.querySelector("tbody .admin-notice").textContent).toContain(
      "Last active admin",
    );

    // Act
    selector.setResult([owner, { ...invited, isActive: true }]);
    mockStore.refreshState();
    fixture.detectChanges();

    // Assert
    expect(deleteOwner().disabled).toBeFalse();
    expect(fixture.nativeElement.querySelector(".admin-notice")).toBeNull();
  });

  it("assigns installation engineering responsibility without changing the user's access role", async () => {
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      capabilities: { development_jobs: true },
      explanation: "Development",
    });
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    await fixture.whenStable();
    const api = TestBed.inject(TeamsApiService);
    const user = {
      id: 2,
      name: "Engineer",
      email: "eng@example.test",
      role: "member",
      isActive: true,
      auth: "local" as const,
      instances: [],
    };
    mockStore.overrideSelector(selectUsers, [user]);
    mockStore.refreshState();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector("tbody").textContent).not.toContain("ML engineer");
    const assignment = spyOn(api, "setMember").and.returnValue(
      of([{ user_id: 2, is_active: true } as any]),
    );
    const dispatch = spyOn(mockStore, "dispatch");
    // Act
    fixture.nativeElement.querySelector("mat-slide-toggle button").click();
    fixture.detectChanges();
    expect(assignment).not.toHaveBeenCalled();
    expect(fixture.nativeElement.querySelector(".review").textContent).toContain(
      "ML engineer: Off → On",
    );
    await fixture.componentInstance.save(user, null as any);
    // Assert
    fixture.detectChanges();
    expect(fixture.componentInstance.dirty()).toBeFalse();
    expect(assignment).toHaveBeenCalledWith("engineering", 2, true);
    expect(fixture.componentInstance.isEngineer(2)).toBeTrue();
    expect(user.role).toBe("member");
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("CreateComponent_TestBedInitialized_CreatesComponentInstance", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);

    // Act
    const component = fixture.componentInstance;

    // Assert
    expect(component).toBeTruthy();
  });

  it("keeps a blocked deletion visible beside the user until dismissed", () => {
    const user = {
      id: 3,
      name: "Kim",
      email: "kim@example.org",
      auth: "oidc" as const,
      role: "viewer",
      instances: [],
      isActive: true,
    };
    mockStore.overrideSelector(selectUsers, [user]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".auth-badge").textContent).toBe("OIDC");
    fixture.componentInstance.deleteUser(user);
    expect(fixture.componentInstance.blocked()).toBeTrue();
    actionsSubject.next(deleteUserFailed({ userId: user.id, message: "Remove workspace first." }));
    fixture.detectChanges();
    expect(fixture.componentInstance.blocked()).toBeFalse();
    expect(fixture.nativeElement.querySelector(".delete-error").textContent).toContain(
      "Remove workspace first.",
    );
    fixture.nativeElement.querySelector(".delete-error button").click();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".delete-error")).toBeNull();
  });
  it("DeleteUser_UserExists_DispatchesDeleteUserAction", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");
    const user = {
      id: 3,
      name: "C",
      email: "c@example.com",
      role: "viewer",
      isActive: true,
      auth: "local" as const,
      instances: [],
    };

    // Act
    component.deleteUser(user);

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      deleteUserRequested({ userId: 3, email: "c@example.com" }),
    );
  });

  it("UpdateRole_EmptyRoleProvided_DoesNotDispatchAction", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");
    const user = {
      id: 4,
      name: "D",
      email: "d@example.com",
      role: "viewer",
      isActive: false,
      auth: "local" as const,
      instances: [],
    };

    // Act
    component.updateRole(user, "");

    // Assert
    expect(mockStore.dispatch).not.toHaveBeenCalled();
  });

  it("UpdateRole_SameRoleAndAlreadyActive_SkipsDispatch", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");
    const user = {
      id: 5,
      name: "E",
      email: "e@example.com",
      role: "admin",
      isActive: true,
      auth: "local" as const,
      instances: [],
    };

    // Act
    component.updateRole(user, "admin");

    // Assert
    expect(mockStore.dispatch).not.toHaveBeenCalled();
  });

  it("UpdateRole_ValidRoleProvided_DispatchesUpdateRoleAction", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");
    const user = {
      id: 6,
      name: "F",
      email: "f@example.com",
      role: "viewer",
      isActive: false,
      auth: "local" as const,
      instances: [],
    };

    // Act
    component.updateRole(user, "member");

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      updateUserRoleRequested({ userId: 6, role: "member", prevRole: "viewer" }),
    );
  });

  const alice = {
    id: 7,
    name: "Alice",
    email: "alice@example.org",
    auth: "local" as const,
    role: "member",
    instances: ["iris"],
    isActive: true,
  };
  it("keeps the saved member grants visible during an admin promotion", async () => {
    // Arrange
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { identity_admin: true },
      explanation: "Production",
    });
    const user = { ...alice, id: 2, role: " Member " };
    mockStore.overrideSelector(selectUsers, [user]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    fixture.detectChanges();
    await fixture.whenStable();

    // Act
    fixture.componentInstance.stage(user, { role: "admin" });
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.querySelector("details.grants").textContent).toContain("blue");
    expect(fixture.nativeElement.textContent).not.toContain("All groups, models and instances");
  });

  it("matches normalized roles when filtering and discards unchanged roles", () => {
    // Arrange
    const user = { ...alice, role: " Member " };
    mockStore.overrideSelector(selectUsers, [user]);
    const page = TestBed.createComponent(UsersPageComponent).componentInstance;

    // Act
    page.roleFilter.set("member");
    page.stage(user, { role: "member" });

    // Assert
    expect(page.visible()).toEqual([user]);
    expect(page.drafts()[user.id]).toBeUndefined();
  });

  it("restores the engineer filter from history in development", () => {
    // Arrange
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      capabilities: { development_jobs: true },
      explanation: "Development",
    });
    const page = TestBed.createComponent(UsersPageComponent).componentInstance;
    page.engineerOnly.set(true);

    // Act
    page.saveFilters();
    const restored = TestBed.createComponent(UsersPageComponent).componentInstance;

    // Assert
    expect(restored.engineerOnly()).toBeTrue();
  });

  it("limits the rendered accounts and clamps the page after filtering", () => {
    mockStore.overrideSelector(
      selectUsers,
      Array.from({ length: 53 }, (_, id) => ({ ...alice, id, name: "Person " + id })),
    );
    const fixture = TestBed.createComponent(UsersPageComponent);
    const page = fixture.componentInstance;
    fixture.detectChanges();
    expect(page.pageRows().length).toBe(50);
    page.pageIndex.set(1);
    expect(page.pageRows().length).toBe(3);
    page.search.set("Person 52");
    expect(page.currentPage()).toBe(0);
    expect(page.pageRows()[0].name).toBe("Person 52");
  });
  function editor() {
    mockStore.overrideSelector(selectUsers, [alice]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    fixture.detectChanges();
    return fixture.componentInstance;
  }
  it("retains drafts across filters and discards role and assignment edits without writing", () => {
    const c = editor();
    c.stage(alice, { role: "viewer", instances: ["other"] });
    c.search.set("bob");
    expect(c.visible()).toEqual([]);
    c.search.set("ALICE@");
    expect(c.visible()).toEqual([alice]);
    expect(c.drafts()[7]?.instances).toEqual(["other"]);
    c.discard(alice);
    expect(c.dirty()).toBeFalse();
    expect(usersApiMock.updateUserInstancesApiAuthUsersUserIdInstancesPut).not.toHaveBeenCalled();
    expect(usersApiMock.updateUserRoleApiAuthUsersUserIdRolePut).not.toHaveBeenCalled();
  });
  it("clears reverted edits", () => {
    const c = editor();
    c.stage(alice, { role: "viewer", instances: [] });
    c.stage(alice, { role: "member", instances: ["iris"] });
    expect(c.dirty()).toBeFalse();
  });
  it("requires explicit admin confirmation and ignores concurrent saves", async () => {
    const c = editor();
    const dialog = c["dialog"];
    const open = jasmine.isSpy(dialog.open)
      ? (dialog as jasmine.SpyObj<MatDialog>).open
      : spyOn(dialog, "open");
    open.and.returnValue({ afterClosed: () => of(false) } as any);
    c.stage(alice, { role: "admin" });
    const request = usersApiMock.updateUserRoleApiAuthUsersUserIdRolePut;
    request.and.returnValue(of({ is_active: true } as any));
    await c.save(alice, null as any);
    expect(request).not.toHaveBeenCalled();
    expect(c.dirty()).toBeTrue();
    open.and.returnValue({ afterClosed: () => of(true) } as any);
    await Promise.all([c.save(alice, null as any), c.save(alice, null as any)]);
    expect(request).toHaveBeenCalledOnceWith({ role: "admin" }, 7);
    expect(c.dirty()).toBeFalse();
  });
  it("retries only outstanding assignments after a partial failure", async () => {
    const c = editor();
    c.stage(alice, { role: "viewer", instances: [] });
    const role = usersApiMock.updateUserRoleApiAuthUsersUserIdRolePut;
    role.and.returnValue(of({ is_active: true } as any));
    const assign = usersApiMock.updateUserInstancesApiAuthUsersUserIdInstancesPut;
    assign.and.returnValues(
      throwError(() => new Error("failed")),
      of({} as any),
    );
    await c.save(alice, null as any);
    expect(c.drafts()[7]?.role).toBeUndefined();
    expect(c.drafts()[7]?.error).toContain("Some changes were saved");
    await c.save(alice, null as any);
    expect(role).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith({ assigned_instances: [] }, 7);
    expect(c.dirty()).toBeFalse();
  });
  it("keeps filters visible and edits only one account at a time", () => {
    const other = { ...alice, id: 8, name: "Bob" };
    mockStore.overrideSelector(selectUsers, [alice, other]);
    const fixture = TestBed.createComponent(UsersPageComponent);
    const c = fixture.componentInstance;
    c.stage(alice, { role: "viewer" });
    c.stage(other, { role: "viewer" });
    c.discard(alice);
    fixture.detectChanges();
    expect(c.drafts()[alice.id]).toBeUndefined();
    expect(c.drafts()[other.id]?.role).toBe("viewer");
    expect(fixture.nativeElement.querySelector("table mat-checkbox")).toBeNull();
    expect(fixture.nativeElement.querySelector(".tools input[type=search]")).not.toBeNull();
    expect(fixture.nativeElement.querySelectorAll(".tools select").length).toBe(2);
  });
  it("UpdateRole_ActionFailed_RestoresPendingRoleViaActionSubscription", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    component.pendingRoleByUserId[7] = "member";

    // Act — emit the failed action through the actions stream
    actionsSubject.next(updateUserRoleFailed({ userId: 7, prevRole: "viewer", message: "error" }));

    // Assert — constructor subscription restores the pending role to prevRole
    expect(component.pendingRoleByUserId[7]).toBe("viewer");
  });

  it("UpdateRole_ActionSucceeded_UpdatesPendingRoleViaActionSubscription", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;

    // Act — emit the succeeded action through the actions stream
    actionsSubject.next(updateUserRoleSucceeded({ userId: 8, role: "admin" }));

    // Assert — constructor subscription sets the pending role
    expect(component.pendingRoleByUserId[8]).toBe("admin");
  });

  it("ApproveUser_PendingRoleAvailable_DelegatesToUpdateRoleWithPendingRole", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    const user = {
      id: 7,
      name: "G",
      email: "g@example.com",
      role: "viewer",
      isActive: false,
      auth: "local" as const,
      instances: [],
    };
    component.pendingRoleByUserId[user.id] = "admin";
    const updateRoleSpy = spyOn(component, "updateRole");

    // Act
    component.approveUser(user);

    // Assert
    expect(updateRoleSpy).toHaveBeenCalledWith(user, "admin");
  });

  it("OpenNewUserDialog_Called_OpensDialog", () => {
    // Arrange
    const fixture = TestBed.createComponent(UsersPageComponent);
    const component = fixture.componentInstance;
    (component as any).dialog = dialogMock;

    // Act
    component.openNewUserDialog();

    // Assert
    expect(dialogMock.open).toHaveBeenCalled();
  });

  it("InvitationPending_ShowsInvitationActionsWithoutApprove", async () => {
    // Arrange
    mockStore.overrideSelector(selectUsers, [
      {
        id: 8,
        name: "Invited User",
        email: "invited@example.com",
        role: "viewer",
        isActive: false,
        accountStatus: "invitation_pending",
        auth: "local",
        instances: [],
      },
    ]);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(UsersPageComponent);

    // Act
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const native = fixture.nativeElement as HTMLElement;
    const actionButtons = Array.from(
      native.querySelectorAll<HTMLButtonElement>(".actions-cell button"),
    );
    const actions = actionButtons.map((button) => button.textContent?.trim());
    const reissueButton = native.querySelector<HTMLButtonElement>(
      '[data-testid="reissue-invitation-action"]',
    );
    const cancelButton = native.querySelector<HTMLButtonElement>(
      '[data-testid="cancel-invitation-action"]',
    );

    // Assert
    expect(actions).toContain("Reissue invite");
    expect(actions).toContain("Cancel invitation");
    expect(actions).not.toContain("Approve");
    expect(actions.some((action) => action?.includes("Delete"))).toBeTrue();
    expect(reissueButton?.disabled).toBeTrue();
    expect(cancelButton?.disabled).toBeTrue();
    expect(reissueButton?.title).toContain("Enable manual-link or SMTP");
    expect(cancelButton?.title).toContain("Enable manual-link or SMTP");

    reissueButton?.click();
    cancelButton?.click();
    expect(
      usersApiMock.reissueInvitationEndpointApiAuthInvitationsUserIdReissuePost,
    ).not.toHaveBeenCalled();
    expect(
      usersApiMock.revokeInvitationEndpointApiAuthInvitationsUserIdDelete,
    ).not.toHaveBeenCalled();
  });

  it("ResetPassword_EmailLifecycleDisabled_DisablesActionWithExplanation", async () => {
    // Arrange
    mockStore.overrideSelector(selectUsers, [
      {
        id: 9,
        name: "Local User",
        email: "local@example.com",
        role: "viewer",
        isActive: true,
        auth: "local",
        instances: [],
      },
    ]);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(UsersPageComponent);

    // Act
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const button = fixture.nativeElement.querySelector(
      '[data-testid="reset-password-action"]',
    ) as HTMLButtonElement;

    // Assert
    expect(button.disabled).toBeTrue();
    expect(button.title).toContain("Enable manual-link or SMTP");
    button.click();
    expect(usersApiMock.adminResetEndpointApiAuthPasswordResetsPost).not.toHaveBeenCalled();
  });

  for (const deliveryMode of ["manual-link", "smtp"]) {
    it(`ResetPassword_EmailLifecycle${deliveryMode}_EnablesAction`, async () => {
      // Arrange
      usersApiMock.getEmailSettingsEndpointApiAuthEmailSettingsGet.and.returnValue(
        of({ delivery_mode: deliveryMode } as any),
      );
      mockStore.overrideSelector(selectUsers, [
        {
          id: 10,
          name: "Local User",
          email: "local@example.com",
          role: "viewer",
          isActive: true,
          auth: "local",
          instances: [],
        },
      ]);
      mockStore.refreshState();
      const fixture = TestBed.createComponent(UsersPageComponent);

      // Act
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
      const button = fixture.nativeElement.querySelector(
        '[data-testid="reset-password-action"]',
      ) as HTMLButtonElement;

      // Assert
      expect(button.disabled).toBeFalse();
      expect(button.title).toBe("");
    });
  }

  it("ResetPassword_SmtpDeliveryPending_ShowsProgressAndPreventsDuplicates", async () => {
    // Arrange
    const response$ = new Subject<any>();
    usersApiMock.getEmailSettingsEndpointApiAuthEmailSettingsGet.and.returnValue(
      of({ delivery_mode: "smtp" } as any),
    );
    usersApiMock.adminResetEndpointApiAuthPasswordResetsPost.and.returnValue(response$);
    const user = {
      id: 12,
      name: "Local User",
      email: "local@example.com",
      role: "viewer",
      isActive: true,
      auth: "local" as const,
      instances: [],
    };
    mockStore.overrideSelector(selectUsers, [user]);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(UsersPageComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    // Act
    const request = fixture.componentInstance.issuePasswordReset(user);
    void fixture.componentInstance.issuePasswordReset(user);
    fixture.detectChanges();
    const native = fixture.nativeElement as HTMLElement;
    const button = native.querySelector<HTMLButtonElement>('[data-testid="reset-password-action"]');

    // Assert
    expect(usersApiMock.adminResetEndpointApiAuthPasswordResetsPost).toHaveBeenCalledTimes(1);
    expect(fixture.componentInstance.passwordResetUserId()).toBe(user.id);
    expect(button?.disabled).toBeTrue();
    expect(button?.getAttribute("aria-busy")).toBe("true");
    expect(button?.querySelector("mat-spinner")).not.toBeNull();
    expect(button?.textContent).toContain("Sending reset");
    expect(native.querySelector('[role="status"]')?.textContent).toContain("few seconds");

    // Act
    response$.next({ delivered: true, manual_link: null });
    response$.complete();
    await request;
    fixture.detectChanges();

    // Assert
    expect(fixture.componentInstance.passwordResetUserId()).toBeNull();
    expect(button?.querySelector("mat-spinner")).toBeNull();
    expect(fixture.componentInstance.lifecycleMessage()).toContain("SMTP server");
  });

  it("SendInvitation_ManualLinkResponse_RendersImmediatelyAndPreventsDuplicateRequests", async () => {
    // Arrange
    const response$ = new Subject<any>();
    usersApiMock.getEmailSettingsEndpointApiAuthEmailSettingsGet.and.returnValue(
      of({ delivery_mode: "manual-link" } as any),
    );
    usersApiMock.reissueInvitationEndpointApiAuthInvitationsUserIdReissuePost.and.returnValue(
      response$,
    );
    const user = {
      id: 11,
      name: "Inactive User",
      email: "inactive@example.com",
      role: "viewer",
      isActive: false,
      accountStatus: "inactive" as const,
      auth: "local" as const,
      instances: [],
    };
    mockStore.overrideSelector(selectUsers, [user]);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(UsersPageComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const button = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>(
        ".actions-cell button",
      ),
    ).find((candidate) => candidate.textContent?.includes("Send invitation"));
    expect(button).toBeDefined();
    expect(fixture.componentInstance.emailLifecycleAvailable()).toBeTrue();
    expect(button!.disabled).toBeFalse();

    // Act
    const request = fixture.componentInstance.reissueInvitation(user);
    void fixture.componentInstance.reissueInvitation(user);
    fixture.detectChanges();

    // Assert
    expect(
      usersApiMock.reissueInvitationEndpointApiAuthInvitationsUserIdReissuePost,
    ).toHaveBeenCalledTimes(1);
    expect(button!.disabled).toBeTrue();
    expect(button!.textContent).toContain("Creating link...");

    // Act
    response$.next({
      delivered: false,
      manual_link: "https://example.test/activate-account?token=latest",
    });
    response$.complete();
    await request;
    fixture.detectChanges();

    // Assert
    const linkInput = (fixture.nativeElement as HTMLElement).querySelector<HTMLInputElement>(
      'input[aria-label="One-time account link"]',
    );
    expect(linkInput?.value).toContain("token=latest");
    expect(fixture.componentInstance.lifecycleActionRunning()).toBeFalse();
  });
});
