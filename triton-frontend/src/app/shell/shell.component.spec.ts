import { HttpClient } from "@angular/common/http";
import { RouterTestingHarness } from "@angular/router/testing";
import { APP_ROUTES } from "../app.routes";
import { ModelImportService } from "../api/generated";
import { InstallationService } from "../shared/installation/installation.service";
/* eslint-disable @typescript-eslint/no-explicit-any */
import { BreakpointObserver } from "@angular/cdk/layout";
import { TestBed } from "@angular/core/testing";
import { provideRouter, Router } from "@angular/router";
import { of, Subject } from "rxjs";
import { MockStore, provideMockStore } from "@ngrx/store/testing";
import { DevelopmentService, InstancesService } from "../api/generated/index";
import { AuthStore } from "../shared/auth/auth.store";
import { AuthService } from "../shared/auth/auth.service";
import { ShellComponent } from "./shell.component";
import { HandoffsApiService } from "../pages/handoffs/handoffs-api.service";
import { selectDashboardFleetHealthPercentage } from "../state/dashboard/dashboard.selectors";

describe("Account navigation", () => {
  for (const role of ["admin", "member", "viewer"]) {
    it(
      "keeps administration in the sidebar and logout in the account menu for " + role,
      async () => {
        // Arrange
        await TestBed.configureTestingModule({
          imports: [ShellComponent],
          providers: [
            provideRouter([]),
            provideMockStore({
              selectors: [{ selector: selectDashboardFleetHealthPercentage, value: null }],
            }),
            {
              provide: AuthService,
              useValue: { getAuthOptions: async () => ({ kubernetesEnabled: false }) },
            },
            { provide: DevelopmentService, useValue: {} },
          ],
        }).compileComponents();
        TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Alex", role });
        const fixture = TestBed.createComponent(ShellComponent);
        fixture.detectChanges();

        // Act
        fixture.nativeElement.querySelector(".user-chip").click();
        fixture.detectChanges();
        await Promise.resolve();

        // Assert
        for (const path of ["/users", "/settings", "/error-logs"]) {
          expect(fixture.nativeElement.querySelectorAll(`nav a[href="${path}"]`).length)
            .withContext(path)
            .toBe(role === "admin" ? 1 : 0);
        }
        expect(document.querySelectorAll("[role=menu] a").length).toBe(0);
        expect(document.querySelector("[role=menu] button.sign-out")).toBeTruthy();
      },
    );
  }
});
describe("Workspace navigation", () => {
  it("lists multiple workspaces under Workspaces and removes the list when only one remains", async () => {
    // Arrange
    const personal = { id: 1, name: "personal" };
    const task = { id: 2, name: "task-generated", task_title: "Prepare Iris" };
    await TestBed.configureTestingModule({
      imports: [ShellComponent],
      providers: [
        provideRouter([]),
        provideMockStore({
          selectors: [{ selector: selectDashboardFleetHealthPercentage, value: null }],
        }),
        {
          provide: AuthService,
          useValue: { getAuthOptions: async () => ({ kubernetesEnabled: true }) },
        },
        { provide: BreakpointObserver, useValue: { observe: () => of({ matches: false }) } },
        {
          provide: DevelopmentService,
          useValue: { listCodeServersApiDevelopmentGet: () => of([personal, task]) },
        },
        { provide: HandoffsApiService, useValue: { notifications: () => of([]) } },
      ],
    }).compileComponents();
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: { development_tools: true, direct_deployment: true },
    } as any);
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Engineer", role: "member" });
    const fixture = TestBed.createComponent(ShellComponent);

    // Act
    fixture.detectChanges();
    await fixture.componentInstance.workspaceDirectory.refresh();
    await Promise.resolve();
    fixture.detectChanges();
    const links = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll(".workspace-nav-list a"),
    );

    // Assert
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/workspaces?workspace=1",
      "/workspaces?workspace=2",
    ]);
    expect(links[0]?.textContent).toContain("personal");
    expect(links[1]?.textContent).toContain("Prepare Iris");
    fixture.componentInstance.workspaceDirectory.remove(task.id);
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".workspace-nav-list")).toBeNull();
  });
});

describe("Production member navigation", () => {
  it("keeps a single current link when navigating between instance details, Models and import", async () => {
    // Arrange
    TestBed.configureTestingModule({
      providers: [
        provideRouter([{ path: "**", component: ShellComponent }]),
        provideMockStore({
          selectors: [{ selector: selectDashboardFleetHealthPercentage, value: null }],
        }),
        {
          provide: AuthService,
          useValue: { getAuthOptions: async () => ({ kubernetesEnabled: false }) },
        },
        { provide: DevelopmentService, useValue: {} },
        { provide: HandoffsApiService, useValue: { notifications: () => of([]) } },
      ],
    });
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { artifact_read: true },
    } as any);
    TestBed.inject(AuthStore).setAuthenticatedUser({
      name: "Sam",
      role: "member",
      accessAllowed: true,
    });
    const harness = await RouterTestingHarness.create();
    for (const [url, label] of [
      ["/instances/serving/iris", "Instances"],
      ["/models?target=lab&instance=iris", "Models"],
      ["/models?import=true&target=lab&instance=iris", "Import model"],
      ["/models?target=lab", "Models"],
    ]) {
      // Act
      await harness.navigateByUrl(url, ShellComponent);
      await harness.fixture.whenStable();
      harness.detectChanges();
      // Assert
      const links = harness.routeNativeElement!.querySelectorAll("a.active");
      expect(Array.from(links, (link) => link.getAttribute("aria-label")))
        .withContext(url)
        .toEqual([label]);
      expect(links[0]?.getAttribute("aria-current")).toBe("page");
    }
  });

  for (const provider of ["s3", "git"]) {
    it("opens authorized " + provider + " profiles with no admin capabilities", async () => {
      // Arrange
      const policy = {
        mode: "production",
        explanation: "Production",
        capabilities: { artifact_read: true },
      };
      const bindings = ["s3", "git"].map((provider) => ({
        name: provider + "-shared",
        provider,
        target: "vision",
        revision: 1,
        editable: false,
        endpoint: "https://" + provider + ".example.org",
      }));
      TestBed.configureTestingModule({
        providers: [
          provideRouter(APP_ROUTES),
          { provide: BreakpointObserver, useValue: { observe: () => of({ matches: false }) } },
          provideMockStore({
            selectors: [{ selector: selectDashboardFleetHealthPercentage, value: null }],
          }),
          {
            provide: AuthService,
            useValue: { getAuthOptions: async () => ({ kubernetesEnabled: false }) },
          },
          {
            provide: HttpClient,
            useValue: { get: (url: string) => of(url.endsWith("/api/capabilities") ? policy : []) },
          },
          {
            provide: ModelImportService,
            useValue: { catalogApiModelsGet: () => of({ bindings, role: "member" }) },
          },
          { provide: DevelopmentService, useValue: {} },
          { provide: HandoffsApiService, useValue: { notifications: () => of([]) } },
        ],
      });
      TestBed.inject(AuthStore).setAuthenticatedUser({
        name: "Sam",
        role: "member",
        accessAllowed: true,
      });
      const harness = await RouterTestingHarness.create();
      // Act
      await harness.navigateByUrl("/" + provider + "-profiles", ShellComponent);
      const trigger =
        harness.routeNativeElement!.querySelector<HTMLButtonElement>(".account-trigger")!;
      trigger.focus();
      trigger.click();
      harness.detectChanges();
      await harness.fixture.whenStable();
      harness.detectChanges();
      // Assert
      const host = harness.routeNativeElement!;
      expect(host.querySelector("h1")?.textContent).toContain(
        provider === "s3" ? "S3 Profiles" : "Git Profiles",
      );
      expect(host.querySelector(".profile-list, .profile-layout")?.textContent).toContain(
        provider + "-shared",
      );
      const menu = document.querySelector<HTMLElement>("[role=menu]")!;
      for (const label of ["Git Profiles", "S3 Profiles"]) {
        expect(host.querySelectorAll('a[data-label="' + label + '"]').length).toBe(1);
        expect(menu.textContent).not.toContain(label);
      }
      expect(menu.textContent).toContain("Log out");
      expect(menu.textContent).not.toContain("User Management");
      expect(document.title).toBe(
        (provider === "s3" ? "S3" : "Git") + " Profiles | Triton Control",
      );
      const logout = menu.querySelector<HTMLButtonElement>("button.sign-out")!;
      expect(trigger.getAttribute("aria-expanded")).toBe("true");
      logout.focus();
      logout.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", keyCode: 27, bubbles: true }),
      );
      harness.detectChanges();
      await harness.fixture.whenStable();
      expect(document.activeElement).toBe(trigger);
      expect(trigger.getAttribute("aria-expanded")).toBe("false");
      host.querySelector<HTMLAnchorElement>(".skip")!.click();
      expect(document.activeElement).toBe(host.querySelector("main"));
      expect(trigger.getAttribute("aria-expanded")).toBe("false");
    });
  }
});

describe("ShellComponent", () => {
  let routerEvents$: Subject<any>;
  let routerMock: jasmine.SpyObj<Router>;
  let authServiceMock: jasmine.SpyObj<AuthService>;
  let instancesApiMock: jasmine.SpyObj<InstancesService>;
  let authState: InstanceType<typeof AuthStore>;
  let mockStore: MockStore;

  beforeEach(async () => {
    routerEvents$ = new Subject<any>();
    routerMock = jasmine.createSpyObj<Router>("Router", ["navigateByUrl"], {
      url: "/instances",
      events: routerEvents$.asObservable(),
    });
    routerMock.navigateByUrl.and.resolveTo(true);
    authServiceMock = jasmine.createSpyObj<AuthService>("AuthService", [
      "login",
      "logout",
      "getOidcSettings",
    ]);
    authServiceMock.getOidcSettings.and.resolveTo({
      oidcEnabled: false,
      issuer: "",
      clientId: "",
      clientSecret: "",
      clientSecretConfigured: false,
      redirectUri: "",
      scopes: "openid profile email",
      strictDiscoveryDocumentValidation: false,
      caCertificate: "",
      apiBaseUrl: "http://127.0.0.1:8000",
      configSource: "db",
      kubernetesEnabled: false,
    });
    instancesApiMock = jasmine.createSpyObj<InstancesService>("InstancesService", [
      "listInstancesApiInstancesGet",
    ]);
    instancesApiMock.listInstancesApiInstancesGet.and.returnValue(of([]) as any);

    await TestBed.configureTestingModule({
      imports: [ShellComponent],
      providers: [
        provideMockStore(),
        AuthStore,
        { provide: Router, useValue: routerMock },
        { provide: AuthService, useValue: authServiceMock },
        { provide: InstancesService, useValue: instancesApiMock },
        {
          provide: DevelopmentService,
          useValue: { listCodeServersApiDevelopmentGet: () => of([]) },
        },
        { provide: BreakpointObserver, useValue: { observe: () => of({ matches: false }) } },
      ],
    }).compileComponents();
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: {
        serving_read: true,
        artifact_read: true,
        interactive_inference: true,
        development_tools: true,
        development_jobs: true,
        direct_deployment: true,
        model_write: true,
        artifact_write: true,
        trust_admin: true,
        credential_admin: true,
        identity_admin: true,
      },
    });

    authState = TestBed.inject(AuthStore);
    mockStore = TestBed.inject(MockStore);
  });

  afterEach(() => {
    mockStore?.resetSelectors();
  });

  it("offers a single development model entry without the production import action", () => {
    const shell = TestBed.createComponent(ShellComponent).componentInstance;
    expect(
      shell
        .navItems()
        .filter((item) => item.label === "Models")
        .map((item) => item.path),
    ).toEqual(["/model-explorer"]);
    expect(shell.navItems().some((item) => item.path === "/models")).toBeFalse();
  });
  it("CreateComponent_TestBedInitialized_CreatesComponentInstance", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);

    // Act
    const component = fixture.componentInstance;

    // Assert
    expect(component).toBeTruthy();
  });

  it("keeps the skip link first on initial load and focuses subsequent pages", () => {
    const page = TestBed.createComponent(ShellComponent).componentInstance;
    const main = document.createElement("main");
    const focus = spyOn(main, "focus");
    page.focusPage(main);
    expect(focus).not.toHaveBeenCalled();
    page.focusPage(main);
    expect(focus).toHaveBeenCalledTimes(1);
  });

  it("labels the persistent control with the next navigation action", () => {
    const page = TestBed.createComponent(ShellComponent).componentInstance;
    expect(page.toggleLabel()).toBe("Collapse navigation");
    page.toggleNav();
    expect(page.toggleLabel()).toBe("Expand navigation");
  });

  it("FleetHealth_UserLoggedInAndRowsReturned_ComputesHealthPercentage", () => {
    // Arrange
    mockStore.overrideSelector(selectDashboardFleetHealthPercentage, 50);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });

    // Act + Assert
    expect(component.fleetHealthPercentage()).toBe(50);
  });

  it("places admin links in the development sidebar and respects profile capabilities", () => {
    const installation = TestBed.inject(InstallationService);
    const current = installation.snapshot()!;
    installation.snapshot.set({
      ...current,
      mode: "development",
      capabilities: { ...current.capabilities, credential_admin: true, development_jobs: false },
    });
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });
    const paths = TestBed.createComponent(ShellComponent)
      .componentInstance.navItems()
      .map((item) => item.path);
    expect(paths).toEqual(
      jasmine.arrayContaining(["/users", "/settings", "/error-logs", "/s3-profiles"]),
    );
    expect(paths).not.toContain("/git-profiles");
  });

  it("groups development connections for administrators only", () => {
    const shell = TestBed.createComponent(ShellComponent).componentInstance;
    const paths = () =>
      shell
        .navItems()
        .filter((item) => item.section === "Connections")
        .map((item) => item.path);
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });
    expect(paths()).toEqual([
      "/s3-profiles",
      "/git-profiles",
      "/connections/registries",
      "/connections/destinations",
    ]);
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });
    expect(paths()).toEqual([]);
  });

  it("shows production profiles to members without direct deployment access", () => {
    const installation = TestBed.inject(InstallationService);
    const current = installation.snapshot()!;
    installation.snapshot.set({
      ...current,
      mode: "production",
      capabilities: { ...current.capabilities, direct_deployment: false },
    });
    const shell = TestBed.createComponent(ShellComponent).componentInstance;
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });
    expect(shell.navItems().map((item) => item.path)).toEqual(
      jasmine.arrayContaining(["/models", "/instances", "/git-profiles", "/s3-profiles"]),
    );
    expect(shell.navItems().find((item) => item.label === "Import model")).toEqual(
      jasmine.objectContaining({ path: "/models", icon: "add", queryParams: { import: true } }),
    );
    expect(
      shell
        .navItems()
        .filter((item) => item.section === "Connections")
        .map((item) => item.path),
    ).toEqual(["/s3-profiles", "/git-profiles", "/connections/registries"]);
    expect(shell.navItems().map((item) => item.path)).not.toContain("/deployments/new");
    const adminPaths = () =>
      shell
        .navItems()
        .filter((item) => item.section === "Administration")
        .map((item) => item.path);
    expect(adminPaths()).toEqual([]);
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });
    expect(adminPaths()).toEqual(["/users", "/settings", "/error-logs"]);
    authState.setAuthenticatedUser({ name: "Viewer", role: "viewer", accessAllowed: true });
    expect(shell.navItems().some((item) => item.section === "Connections")).toBeFalse();
    expect(shell.navItems().some((item) => item.label === "Import model")).toBeFalse();
  });

  it("NavItems_KubernetesDisabled_ShowsDisabledKubernetesActions", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });
    component.kubernetesCapabilityLoaded.set(true);
    component.kubernetesEnabled.set(false);

    // Act
    const addDeployment = component.navItems().find((item) => item.path === "/deployments/new");
    const perfAnalyzer = component.navItems().find((item) => item.path === "/perf-analyzers");

    // Assert
    expect(addDeployment?.disabledReason).toContain("Triton Control itself runs in Kubernetes");
    expect(perfAnalyzer).toBeUndefined();
  });

  it("NavItems_KubernetesEnabled_ShowsEnabledKubernetesActions", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Member", role: "member", accessAllowed: true });
    component.kubernetesCapabilityLoaded.set(true);
    component.kubernetesEnabled.set(true);

    // Act
    const addDeployment = component.navItems().find((item) => item.path === "/deployments/new");
    const perfAnalyzer = component.navItems().find((item) => item.path === "/perf-analyzers");

    // Assert
    expect(addDeployment?.disabledReason).toBeUndefined();
    expect(perfAnalyzer).toBeUndefined();
  });

  it("keeps profiles separate from the production administration section", () => {
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });
    const page = TestBed.createComponent(ShellComponent).componentInstance;
    expect(page.navItems().map((i) => i.path)).toContain("/s3-profiles");
    const install = TestBed.inject(InstallationService);
    install.snapshot.set({ ...install.snapshot()!, mode: "production" });
    const administration = page.navItems().filter((item) => item.section === "Administration");
    expect(administration.map((item) => item.path)).toEqual(["/users", "/settings", "/error-logs"]);
  });

  it("Logout_MethodInvoked_CallsAuthLogoutAndNavigatesToLogin", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;

    // Act
    component.logout();

    // Assert
    expect(authServiceMock.logout).toHaveBeenCalled();
    expect(routerMock.navigateByUrl).toHaveBeenCalledWith("/signin");
  });

  it("FleetHealth_HealthPercentageIsNull_ReturnsNullFromSignal", () => {
    // Arrange
    mockStore.overrideSelector(selectDashboardFleetHealthPercentage, null);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;

    // Act + Assert
    expect(component.fleetHealthPercentage()).toBeNull();
  });

  it("FleetHealthLabel_HealthPercentageAvailable_ReturnsFormattedLabel", () => {
    // Arrange
    mockStore.overrideSelector(selectDashboardFleetHealthPercentage, 75);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Admin", role: "admin", accessAllowed: true });

    // Act + Assert
    expect(component.fleetHealthLabel()).toBe("Fleet health 75%");
  });

  it("FleetHealthLabel_UserLoggedOut_ReturnsNotAvailableLabel", () => {
    // Arrange
    mockStore.overrideSelector(selectDashboardFleetHealthPercentage, null);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;

    // Act
    const label = component.fleetHealthLabel();

    // Assert
    expect(label).toBe("Fleet health n/a");
  });

  it("Initials_UserNameHasTwoParts_ReturnsInitialPair", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    authState.setAuthenticatedUser({ name: "Jane Doe", accessAllowed: true });

    // Act
    const initials = component.initials();

    // Assert
    expect(initials).toBe("JD");
  });

  it("CloseNavOnMobile_DesktopLayout_LeavesNavigationStateUnchanged", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    component.navOpen.set(true);

    // Act
    component.closeNavOnMobile();

    // Assert
    expect(component.navOpen()).toBeTrue();
  });
});

describe("ShellComponentHandset", () => {
  let routerMock: jasmine.SpyObj<Router>;
  let authServiceMock: jasmine.SpyObj<AuthService>;
  let instancesApiMock: jasmine.SpyObj<InstancesService>;

  beforeEach(async () => {
    routerMock = jasmine.createSpyObj<Router>("Router", ["navigateByUrl"], {
      url: "/instances",
      events: of(),
    });
    routerMock.navigateByUrl.and.resolveTo(true);
    authServiceMock = jasmine.createSpyObj<AuthService>("AuthService", [
      "login",
      "logout",
      "getOidcSettings",
    ]);
    authServiceMock.getOidcSettings.and.resolveTo({
      oidcEnabled: false,
      issuer: "",
      clientId: "",
      clientSecret: "",
      clientSecretConfigured: false,
      redirectUri: "",
      scopes: "openid profile email",
      strictDiscoveryDocumentValidation: false,
      caCertificate: "",
      apiBaseUrl: "http://127.0.0.1:8000",
      configSource: "db",
      kubernetesEnabled: false,
    });
    instancesApiMock = jasmine.createSpyObj<InstancesService>("InstancesService", [
      "listInstancesApiInstancesGet",
    ]);
    instancesApiMock.listInstancesApiInstancesGet.and.returnValue(of([]) as any);

    await TestBed.configureTestingModule({
      imports: [ShellComponent],
      providers: [
        provideMockStore(),
        AuthStore,
        { provide: Router, useValue: routerMock },
        { provide: AuthService, useValue: authServiceMock },
        { provide: InstancesService, useValue: instancesApiMock },
        {
          provide: DevelopmentService,
          useValue: { listCodeServersApiDevelopmentGet: () => of([]) },
        },
        { provide: BreakpointObserver, useValue: { observe: () => of({ matches: true }) } },
      ],
    }).compileComponents();
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: {
        serving_read: true,
        artifact_read: true,
        interactive_inference: true,
        development_tools: true,
        development_jobs: true,
        direct_deployment: true,
        model_write: true,
        artifact_write: true,
        trust_admin: true,
        credential_admin: true,
        identity_admin: true,
      },
    });
  });

  it("CloseNavOnMobile_HandsetLayout_DoesCloseNavigation", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;
    component.navOpen.set(true);

    // Act
    component.closeNavOnMobile();

    // Assert
    expect(component.navOpen()).toBeFalse();
  });

  it("ToggleNav_HandsetLayout_ChangesNavigationOpenState", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;

    // Act
    component.toggleNav();

    // Assert
    expect(component.navOpen()).toBeTrue();
    expect(component.navOpened()).toBeTrue();
  });

  it("NavOpened_HandsetLayoutAndNavClosed_ReturnsFalse", () => {
    // Arrange
    const fixture = TestBed.createComponent(ShellComponent);
    const component = fixture.componentInstance;

    // Act
    const opened = component.navOpened();

    // Assert
    expect(opened).toBeFalse();
  });
});
