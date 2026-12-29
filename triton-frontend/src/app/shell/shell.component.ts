import { InstallationService } from "../shared/installation/installation.service";
import { HandoffNotificationsComponent } from "../pages/handoffs/handoff-notifications.component";
import { Component, computed, effect, inject, signal } from "@angular/core";

import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from "@angular/router";
import { BreakpointObserver, Breakpoints } from "@angular/cdk/layout";
import { takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { filter, map } from "rxjs/operators";
import { interval } from "rxjs";

import { MatSidenavModule } from "@angular/material/sidenav";
import { MatTooltipModule } from "@angular/material/tooltip";
import { MatIconModule } from "@angular/material/icon";
import { MatButtonModule } from "@angular/material/button";
import { MatToolbarModule } from "@angular/material/toolbar";
import { MatMenuModule } from "@angular/material/menu";
import { MatDividerModule } from "@angular/material/divider";

import { AuthStore } from "../shared/auth/auth.store";
import { AuthService } from "../shared/auth/auth.service";
import { ChromeService } from "../shared/chrome.service";
import { WorkspaceDirectory } from "../shared/workspace-directory.service";
import { environment } from "../../environments/environment";
import { Store } from "@ngrx/store";
import {
  selectDashboardFailed,
  selectDashboardFleetHealthPercentage,
} from "../state/dashboard/dashboard.selectors";
import { dashboardRefreshRequested } from "../state/dashboard/dashboard.actions";

import { ConnectionChecks, developmentLinks } from "../pages/connections/connections";
type NavItem = {
  label: string;
  icon: string;
  path: string;
  queryParams?: { import: boolean };
  disabledReason?: string;
  section?: "Serving" | "Development" | "Connections";
};

@Component({
  selector: "app-shell",
  providers: [ConnectionChecks],
  standalone: true,
  imports: [
    HandoffNotificationsComponent,
    RouterOutlet,
    RouterLink,
    RouterLinkActive,
    MatSidenavModule,
    MatTooltipModule,
    MatIconModule,
    MatButtonModule,
    MatToolbarModule,
    MatMenuModule,
    MatDividerModule,
  ],
  styleUrl: "./shell.component.scss",
  templateUrl: "./shell.component.html",
})
export class ShellComponent {
  readonly installation = inject(InstallationService);
  private readonly auth = inject(AuthStore);
  private readonly oidc = inject(AuthService);
  private readonly store = inject(Store);
  private readonly chrome = inject(ChromeService);
  readonly workspaceDirectory = inject(WorkspaceDirectory);
  readonly workspaces = this.workspaceDirectory.workspaces;
  readonly workspaceLinkMatch = {
    paths: "exact",
    queryParams: "exact",
    fragment: "ignored",
    matrixParams: "ignored",
  } as const;
  readonly topbarHidden = this.chrome.topbarHidden;
  readonly userName = this.auth.userName;
  readonly role = this.auth.role;
  readonly isAdmin = this.auth.isAdmin;
  readonly isLoggedIn = this.auth.isLoggedIn;
  readonly canWriteInstances = computed(
    () => this.auth.canWriteInstances() && this.installation.allows("direct_deployment"),
  );
  readonly kubernetesEnabled = signal(false);
  readonly kubernetesCapabilityLoaded = signal(false);

  readonly navItems = computed<NavItem[]>(() => {
    const kubernetesActionDisabledReason = this.kubernetesActionDisabledReason();
    const items: NavItem[] = [
      { label: "Dashboard", icon: "grid_view", path: "/dashboard" },
      { label: "Models", icon: "inventory_2", path: "/model-explorer", section: "Serving" },
      { label: "Models", icon: "inventory_2", path: "/models", section: "Serving" },
      {
        label: "Import model",
        icon: "add",
        path: "/models",
        queryParams: { import: true },
        section: "Serving",
      },
      { label: "Instances", icon: "dns", path: "/instances", section: "Serving" },
      {
        label: "Add deployment",
        icon: "add",
        path: "/deployments/new",
        section: "Serving",
        disabledReason: kubernetesActionDisabledReason,
      },
      ...(this.installation.allows("development_jobs")
        ? [
            {
              label: "Engineering queue",
              icon: "assignment",
              path: "/preparation",
              section: "Development" as const,
            },
          ]
        : []),
      {
        label: "Workspaces",
        section: "Development",
        icon: "terminal",
        path: "/workspaces",
        disabledReason: kubernetesActionDisabledReason,
      },
      {
        label: "Argo Workflows",
        section: "Development",
        icon: "account_tree",
        path: "/workflows",
        disabledReason: kubernetesActionDisabledReason,
      },
      {
        label: "MLflow",
        section: "Development",
        icon: "insights",
        path: "/mlflow",
        disabledReason: kubernetesActionDisabledReason,
      },
    ];
    if (
      this.installation.snapshot()?.mode === "production" &&
      this.installation.allows("artifact_read") &&
      this.auth.canWriteInstances()
    ) {
      items.push(
        { label: "S3 Profiles", icon: "storage", path: "/s3-profiles", section: "Connections" },
        { label: "Git Profiles", icon: "source", path: "/git-profiles", section: "Connections" },
        {
          label: "Container Registries",
          icon: "inventory_2",
          path: "/connections/registries",
          section: "Connections",
        },
      );
    } else if (this.isAdmin()) {
      const links = developmentLinks(this.installation);
      for (const { label, icon, path } of links)
        items.push({ label, icon, path, section: "Connections" });
    }
    return items.filter((item) => {
      if (item.path === "/model-explorer")
        return (
          this.installation.snapshot()?.mode === "development" &&
          this.installation.allows("interactive_inference")
        );
      if (item.path === "/models")
        return (
          this.installation.snapshot()?.mode === "production" &&
          (!item.queryParams?.import || this.auth.canWriteInstances())
        );
      if (["/workspaces", "/workflows", "/mlflow"].includes(item.path))
        return this.installation.allows("development_tools");
      if (item.path === "/deployments/new") return this.installation.allows("direct_deployment");
      return true;
    });
  });

  readonly kubernetesActionDisabledReason = computed(() => {
    if (!this.canWriteInstances()) {
      return "Requires member or admin access.";
    }
    if (!this.kubernetesCapabilityLoaded()) {
      return "Checking Kubernetes capability.";
    }
    if (!this.kubernetesEnabled()) {
      return "Available when Triton Control itself runs in Kubernetes.";
    }
    return undefined;
  });

  private readonly router = inject(Router);
  private readonly breakpointObserver = inject(BreakpointObserver);
  private readonly fleetHealthPollingIntervalMs = environment.instancePollingIntervalMs ?? 10000;
  readonly appVersion = environment.appVersion;

  readonly isHandset = toSignal(
    this.breakpointObserver.observe(Breakpoints.Handset).pipe(map((state) => state.matches)),
    { initialValue: false },
  );

  readonly navOpen = signal(false);
  readonly navOpened = computed(() => (this.isHandset() ? this.navOpen() : true));
  readonly navCollapsed = signal(false);
  readonly toggleLabel = computed(() =>
    this.isHandset()
      ? "Close navigation"
      : this.navCollapsed()
        ? "Expand navigation"
        : "Collapse navigation",
  );
  readonly importing = toSignal(
    this.router.events.pipe(
      filter((e) => e instanceof NavigationEnd),
      map((e) => this.router.parseUrl(e.urlAfterRedirects).queryParams["import"] === "true"),
    ),
    { initialValue: false },
  );
  readonly adminLinks = computed(() => {
    const links = [
      { path: "/settings", label: "Settings", icon: "tune" },
      { path: "/users", label: "User management", icon: "group" },
    ];
    links.push({ path: "/error-logs", label: "Error logs", icon: "bug_report" });
    return links;
  });
  readonly fleetHealthPercentage = toSignal(
    this.store.select(selectDashboardFleetHealthPercentage),
    { initialValue: null as number | null },
  );
  readonly dashboardFailed = toSignal(this.store.select(selectDashboardFailed));
  readonly fleetHealthLabel = computed(() => {
    const percentage = this.fleetHealthPercentage();
    if (!this.isLoggedIn()) {
      return "Fleet health n/a";
    }
    if (this.dashboardFailed()) return "Fleet health unavailable";
    return percentage == null ? "Fleet health loading..." : `Fleet health ${percentage}%`;
  });

  readonly initials = computed(() => {
    const parts = this.userName().trim().split(/\s+/);
    return (parts[0]?.[0] ?? "A") + (parts[1]?.[0] ?? "B");
  });

  constructor() {
    effect(() => {
      if (
        !this.isLoggedIn() ||
        !this.canWriteInstances() ||
        !this.installation.allows("development_tools")
      ) {
        this.workspaceDirectory.clear();
        return;
      }
      if (this.kubernetesEnabled()) void this.workspaceDirectory.refresh().catch(() => undefined);
    });
    effect(() => {
      if (!this.isLoggedIn()) {
        this.kubernetesEnabled.set(false);
        this.kubernetesCapabilityLoaded.set(false);
        return;
      }
      void this.refreshKubernetesCapability();
    });

    interval(this.fleetHealthPollingIntervalMs)
      .pipe(takeUntilDestroyed())
      .subscribe(() => {
        if (this.isLoggedIn()) {
          this.store.dispatch(dashboardRefreshRequested());
          if (!this.kubernetesCapabilityLoaded()) {
            void this.refreshKubernetesCapability();
          }
        }
      });
  }

  private async refreshKubernetesCapability(): Promise<void> {
    try {
      const options = await this.oidc.getAuthOptions();
      this.kubernetesEnabled.set(!!options.kubernetesEnabled);
      this.kubernetesCapabilityLoaded.set(true);
    } catch (error) {
      this.kubernetesEnabled.set(false);
      this.kubernetesCapabilityLoaded.set(false);
      // Keep a lightweight signal in dev tools when capability fetch fails.
      console.warn("Failed to load kubernetes capability for shell", error);
    }
  }

  private pageActivated = false;
  focusPage(main: HTMLElement) {
    if (this.pageActivated) main.focus({ preventScroll: true });
    this.pageActivated = true;
  }

  toggleNav() {
    if (this.isHandset()) {
      this.navOpen.update((open: boolean) => !open);
      return;
    }
    this.navCollapsed.update((collapsed: boolean) => !collapsed);
  }

  closeNavOnMobile() {
    if (this.isHandset()) {
      this.navOpen.set(false);
    }
  }

  logout() {
    this.oidc.logout();
    this.closeNavOnMobile();
    void this.router.navigateByUrl("/signin");
  }
}
