import { APP_ROUTES } from "./app.routes";
import { adminGuard, profileGuard } from "./shared/auth/auth.guard";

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
    for (const route of profiles)
      expect(route.canActivate).toContain(
        route.data?.["capability"] === "development_jobs" ? adminGuard : profileGuard,
      );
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
