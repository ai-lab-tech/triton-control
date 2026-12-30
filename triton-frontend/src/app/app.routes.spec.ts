import { TestBed } from "@angular/core/testing";
import {
  ActivatedRouteSnapshot,
  provideRouter,
  Router,
  RouterStateSnapshot,
} from "@angular/router";
import { AuthStore } from "./shared/auth/auth.store";
import { InstallationService } from "./shared/installation/installation.service";
import { connectionGuard } from "./pages/connections/connections";
import { APP_ROUTES } from "./app.routes";
import { adminGuard } from "./shared/auth/auth.guard";

describe("APP_ROUTES", () => {
  it("defers protected pages and gives each a browser title", () => {
    const shell = APP_ROUTES.find((route) => route.path === "")!;
    expect(shell.loadComponent).toBeDefined();
    for (const route of shell.children!.filter((route) => !route.redirectTo)) {
      expect(route.loadComponent).withContext(route.path!).toBeDefined();
      expect(route.title).withContext(route.path!).toBeDefined();
    }
  });
  it("guards both profile URLs in production and development", () => {
    // Arrange
    const children = APP_ROUTES.find((route) => route.path === "")!.children!;
    // Act
    const profiles = children.filter(
      (route) => route.path === "git-profiles" || route.path === "s3-profiles",
    );
    // Assert
    expect(profiles.length).toBe(3);
    for (const route of profiles) expect(route.canActivate).toContain(connectionGuard);
  });
  for (const mode of ["production", "development"] as const) {
    for (const role of ["viewer", "member", "admin"]) {
      it(`guards direct connection URLs for ${role} in ${mode}`, () => {
        // Arrange
        TestBed.configureTestingModule({ providers: [provideRouter([])] });
        TestBed.inject(InstallationService).snapshot.set({
          mode,
          explanation: mode,
          capabilities: {
            artifact_read: true,
            credential_admin: true,
            trust_admin: true,
            development_jobs: true,
          },
        });
        TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Sam", role, accessAllowed: true });
        const routes = APP_ROUTES.find((route) => route.path === "")!.children!.filter(
          (route) => route.path?.includes("profiles") || route.path?.startsWith("connections/"),
        );
        const router = TestBed.inject(Router);

        // Act
        const decisions = routes.map((route) =>
          TestBed.runInInjectionContext(() =>
            connectionGuard(
              { routeConfig: route, data: route.data ?? {} } as ActivatedRouteSnapshot,
              {} as RouterStateSnapshot,
            ),
          ),
        );

        // Assert
        expect(routes.length).toBe(7);
        routes.forEach((route, index) => {
          expect(route.canActivate).toContain(connectionGuard);
          const allowed =
            mode === "development"
              ? role === "admin" && !route.data?.["productionOnly"]
              : role !== "viewer" &&
                !route.data?.["developmentOnly"] &&
                !route.data?.["publishing"] &&
                route.path !== "connections/destinations";
          expect(decisions[index])
            .withContext(route.path!)
            .toEqual(allowed ? true : router.createUrlTree(["/dashboard"]));
        });
      });
    }
  }

  it("loads protected pages on demand", () => {
    // Arrange
    const shell = APP_ROUTES.find((route) => route.path === "")!;

    // Act
    const pages = [shell, ...shell.children!.filter((route) => !route.redirectTo)];

    // Assert
    for (const page of pages) expect(page.loadComponent).withContext(page.path!).toBeDefined();
  });

  it("protects engineering team administration with the admin guard", () => {
    // Arrange
    const shell = APP_ROUTES.find((route) => route.path === "");
    // Act
    const teams = shell?.children?.find((route) => route.path === "teams");
    // Assert
    expect(teams?.redirectTo).toBe("users");
    expect(shell?.children?.find((route) => route.path === "users")?.canActivate).toContain(
      adminGuard,
    );
  });
  it("RoutesConfiguration_LoginAndWildcardExist_DefinesExpectedPaths", () => {
    // Arrange
    const paths = APP_ROUTES.map((route) => route.path);

    // Act
    const hasLogin = paths.includes("signin");
    const hasForgotPassword = paths.includes("forgot-password");
    const hasActivation = paths.includes("activate-account");
    const hasReset = paths.includes("reset-password");
    const hasWildcard = paths.includes("**");

    // Assert
    expect(hasLogin).toBeTrue();
    expect(hasForgotPassword).toBeTrue();
    expect(hasActivation).toBeTrue();
    expect(hasReset).toBeTrue();
    expect(hasWildcard).toBeTrue();
  });

  it("RoutesConfiguration_ShellRouteDefined_ContainsExpectedChildPaths", () => {
    // Arrange
    const shellRoute = APP_ROUTES.find((route) => route.path === "");

    // Act
    const childPaths = (shellRoute?.children ?? []).map((child) => child.path);

    // Assert
    expect(shellRoute).toBeDefined();
    expect(childPaths).toContain("dashboard");
    expect(childPaths).toContain("instances");
    expect(childPaths).toContain("instances/:id/models/:modelName/versions/:version/profile");
    expect(childPaths).toContain("deployments/new");
    expect(childPaths).not.toContain("perf-analyzers");
    expect(childPaths).toContain("users");
    expect(childPaths).toContain("settings");
  });
});
