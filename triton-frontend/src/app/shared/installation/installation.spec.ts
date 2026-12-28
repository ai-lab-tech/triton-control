import { TestBed } from "@angular/core/testing";
import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import {
  ActivatedRouteSnapshot,
  Router,
  RouterStateSnapshot,
  provideRouter,
} from "@angular/router";
import { InstallationService } from "./installation.service";
import { RouterTestingHarness } from "@angular/router/testing";
import { InstallationRestrictedComponent } from "./installation-restricted.component";
import { installationGuard } from "./installation.guard";

describe("Installation policy", () => {
  beforeEach(() =>
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    }),
  );
  afterEach(() => TestBed.inject(HttpTestingController).verify());

  for (const mode of ["development", "production"] as const) {
    it(`uses the server's ${mode} capabilities for deep links`, async () => {
      // Arrange
      const route = {
        data: { capability: "development_tools" },
      } as unknown as ActivatedRouteSnapshot;
      // Act
      const result = TestBed.runInInjectionContext(() =>
        installationGuard(route, {} as RouterStateSnapshot),
      );
      const request = TestBed.inject(HttpTestingController).expectOne("/api/capabilities");
      expect(request.request.withCredentials).toBeTrue();
      request.flush({
        mode,
        capabilities: { development_tools: mode === "development" },
        explanation: mode,
      });
      // Assert
      const decision = await result;
      if (mode === "development") expect(decision).toBeTrue();
      else
        expect(TestBed.inject(Router).serializeUrl(decision as never)).toContain(
          "installation-restricted",
        );
    });
  }

  for (const [mode, productionOnly, reason, message] of [
    ["development", false, "development-jobs", "Member or Admin"],
    ["development", true, "production-only", "only in a Production installation"],
    ["production", false, "production-policy", "Use Development"],
    [null, true, "policy-unavailable", "Check your connection"],
  ] as const) {
    it("explains the restriction for " + reason, async () => {
      const policy = TestBed.inject(InstallationService);
      if (mode) policy.snapshot.set({ mode, capabilities: {}, explanation: mode });
      spyOn(policy, "load").and.resolveTo(!!mode);
      const router = TestBed.inject(Router);
      router.resetConfig([
        {
          path: "",
          canActivateChild: [installationGuard],
          children: [
            {
              path: "restricted",
              component: InstallationRestrictedComponent,
              data: { productionOnly, capability: "development_jobs" },
            },
            { path: "installation-restricted", component: InstallationRestrictedComponent },
          ],
        },
      ]);
      const harness = await RouterTestingHarness.create("/restricted");
      expect(router.url).toBe("/installation-restricted?reason=" + reason);
      const text = harness.routeNativeElement?.textContent;
      expect(text).toContain(message);
      if (reason === "development-jobs") expect(text).not.toContain("Production");
    });
  }

  it("clears previously allowed capabilities when the backend is unavailable", async () => {
    // Arrange
    const installation = TestBed.inject(InstallationService);
    installation.snapshot.set({
      mode: "development",
      capabilities: { development_tools: true },
      explanation: "Development",
    });
    // Act
    const result = installation.load();
    TestBed.inject(HttpTestingController)
      .expectOne("/api/capabilities")
      .flush({}, { status: 503, statusText: "Unavailable" });
    // Assert
    expect(await result).toBeFalse();
    expect(installation.allows("development_tools")).toBeFalse();
    expect(installation.snapshot()).toBeNull();
  });

  it("denies unknown capabilities before a policy has loaded", () => {
    // Arrange
    const installation = TestBed.inject(InstallationService);
    // Act / Assert
    expect(installation.allows("direct_deployment")).toBeFalse();
  });
});
