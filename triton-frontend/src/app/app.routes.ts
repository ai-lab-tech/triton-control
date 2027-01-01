import type { InstanceModelProfilePageComponent } from "./pages/instances/profile/instance-model-profile-page.component";
import type { InstanceS3BrowserPageComponent } from "./pages/instances/s3/instance-s3-browser-page.component";
import { connectionGuard } from "./pages/connections/connections";
import type { ImportProfileListComponent } from "./pages/models/import-profile-list.component";
import type { PreparationDetailComponent } from "./pages/preparation/preparation-detail.component";
import { inject } from "@angular/core";
import { InstallationService } from "./shared/installation/installation.service";
import { installationGuard } from "./shared/installation/installation.guard";
import { Router, Routes } from "@angular/router";
import { adminGuard, authGuard } from "./shared/auth/auth.guard";
import type { UsersPageComponent } from "./pages/users/users-page.component";
import type { S3ProfilesPageComponent } from "./pages/s3-profiles/s3-profiles-page.component";

const productionProfiles = async () => {
  const installation = inject(InstallationService);
  if (!installation.snapshot()) await installation.load();
  return installation.snapshot()?.mode === "production";
};

export const APP_ROUTES: Routes = [
  {
    path: "signin",
    loadComponent: () =>
      import("./pages/login/login-page.component").then((m) => m.LoginPageComponent),
  },
  {
    path: "forgot-password",
    loadComponent: () =>
      import("./pages/account-lifecycle/account-lifecycle-page.component").then(
        (m) => m.AccountLifecyclePageComponent,
      ),
    data: { mode: "forgot" },
  },
  {
    path: "activate-account",
    loadComponent: () =>
      import("./pages/account-lifecycle/account-lifecycle-page.component").then(
        (m) => m.AccountLifecyclePageComponent,
      ),
    data: { mode: "activate" },
  },
  {
    path: "reset-password",
    loadComponent: () =>
      import("./pages/account-lifecycle/account-lifecycle-page.component").then(
        (m) => m.AccountLifecyclePageComponent,
      ),
    data: { mode: "reset" },
  },
  {
    path: "",
    loadComponent: () => import("./shell/shell.component").then((m) => m.ShellComponent),
    canActivate: [authGuard],
    canActivateChild: [installationGuard],
    children: [
      {
        path: "preparation",
        data: { capability: "development_jobs" },
        loadComponent: () =>
          import("./pages/preparation/engineering-queue.component").then(
            (m) => m.EngineeringQueueComponent,
          ),
      },
      {
        path: "preparation/tasks/:taskId",
        data: { capability: "development_jobs" },
        canDeactivate: [(page: PreparationDetailComponent) => page.canLeave()],
        loadComponent: () =>
          import("./pages/preparation/preparation-detail.component").then(
            (m) => m.PreparationDetailComponent,
          ),
      },
      {
        path: "installation-restricted",
        loadComponent: () =>
          import("./shared/installation/installation-restricted.component").then(
            (m) => m.InstallationRestrictedComponent,
          ),
      },
      {
        path: "preparation/tasks/:taskId/builds",
        data: { capability: "development_jobs" },
        loadComponent: () =>
          import("./pages/builds/task-builds-page.component").then(
            (m) => m.TaskBuildsPageComponent,
          ),
      },
      { path: "", pathMatch: "full", redirectTo: "dashboard" },
      {
        path: "dashboard",
        loadComponent: () =>
          import("./pages/dashboard/dashboard-page.component").then(
            (m) => m.DashboardPageComponent,
          ),
      },
      {
        path: "preparation/handoffs/new",
        data: { capability: "development_jobs" },
        loadComponent: () =>
          import("./pages/handoffs/handoff-page.component").then((m) => m.HandoffPageComponent),
      },
      {
        path: "preparation/handoffs/:handoffId",
        data: { capability: "development_jobs" },
        loadComponent: () =>
          import("./pages/handoffs/handoff-page.component").then((m) => m.HandoffPageComponent),
      },
      {
        path: "model-explorer",
        data: { capability: "interactive_inference" },
        loadComponent: () =>
          import("./pages/models/model-explorer.component").then((m) => m.ModelExplorerComponent),
      },
      {
        path: "models",
        data: { productionOnly: true },
        loadComponent: () =>
          import("./pages/models/models.component").then((m) => m.ModelsComponent),
      },
      {
        path: "instances",
        loadComponent: () =>
          import("./pages/instances/instances-page.component").then(
            (m) => m.InstancesPageComponent,
          ),
      },
      {
        path: "workspaces",
        data: { capability: "development_tools" },
        loadComponent: () =>
          import("./pages/workspaces/workspaces-page.component").then(
            (m) => m.WorkspacesPageComponent,
          ),
      },
      { path: "development", redirectTo: "workspaces", pathMatch: "full" },
      {
        path: "deployments/new",
        data: { capability: "direct_deployment" },
        loadComponent: () =>
          import("./pages/deployments/new-deployment-page.component").then(
            (m) => m.NewDeploymentPageComponent,
          ),
      },
      {
        path: "workflows",
        data: { capability: "development_tools" },
        loadComponent: () =>
          import("./pages/workflows/workflows-page.component").then(
            (m) => m.WorkflowsPageComponent,
          ),
      },
      {
        path: "mlflow",
        data: { capability: "development_tools" },
        loadComponent: () =>
          import("./pages/mlflow/mlflow-page.component").then((m) => m.MlflowPageComponent),
      },
      {
        path: "instances/serving/:name",
        data: { productionOnly: true, capability: "serving_read" },
        loadComponent: () =>
          import("./pages/instances/detail/instance-detail-page.component").then(
            (m) => m.InstanceDetailPageComponent,
          ),
      },
      {
        path: "instances/:id",
        loadComponent: () =>
          import("./pages/instances/detail/instance-detail-page.component").then(
            (m) => m.InstanceDetailPageComponent,
          ),
      },
      {
        path: "instances/:id/models/:modelName/versions/:version/infer",
        data: { capability: "interactive_inference" },
        loadComponent: () =>
          import("./pages/instances/infer/instance-model-infer-page.component").then(
            (m) => m.InstanceModelInferPageComponent,
          ),
      },
      {
        path: "instances/:id/models/:modelName/versions/:version/profile",
        canDeactivate: [(page: InstanceModelProfilePageComponent) => page.canLeave()],
        data: { capability: "development_jobs" },
        loadComponent: () =>
          import("./pages/instances/profile/instance-model-profile-page.component").then(
            (m) => m.InstanceModelProfilePageComponent,
          ),
      },
      {
        path: "instances/:id/s3",
        canDeactivate: [(page: InstanceS3BrowserPageComponent) => page.canLeave()],
        loadComponent: () =>
          import("./pages/instances/s3/instance-s3-browser-page.component").then(
            (m) => m.InstanceS3BrowserPageComponent,
          ),
      },
      {
        path: "git-profiles",
        canMatch: [productionProfiles],
        canActivate: [connectionGuard],
        canDeactivate: [(page: ImportProfileListComponent) => page.canLeave()],
        data: { productionOnly: true },
        loadComponent: () =>
          import("./pages/models/import-profile-list.component").then(
            (m) => m.ImportProfileListComponent,
          ),
      },
      {
        path: "git-profiles",
        loadComponent: () =>
          import("./pages/git-profiles/git-profiles-page.component").then(
            (m) => m.GitProfilesPageComponent,
          ),
        canActivate: [connectionGuard],
        data: { capability: "development_jobs", developmentOnly: true },
      },
      {
        path: "s3-profiles/publishing",
        loadComponent: () =>
          import("./pages/s3-profiles/s3-profiles-page.component").then(
            (m) => m.S3ProfilesPageComponent,
          ),
        canActivate: [connectionGuard],
        data: { capability: "development_jobs", publishing: true },
        canDeactivate: [(page: S3ProfilesPageComponent) => page.canLeave()],
      },
      {
        path: "s3-profiles",
        canActivate: [connectionGuard],
        loadComponent: () =>
          import("./pages/s3-profiles/s3-profiles-page.component").then(
            (m) => m.S3ProfilesPageComponent,
          ),
        canDeactivate: [(page: S3ProfilesPageComponent) => page.canLeave()],
      },
      {
        path: "users",
        loadComponent: () =>
          import("./pages/users/users-page.component").then((m) => m.UsersPageComponent),
        canActivate: [adminGuard],
        canDeactivate: [(page: UsersPageComponent) => page.canLeave()],
      },
      { path: "teams", redirectTo: "users", pathMatch: "full" },
      {
        path: "connections",
        pathMatch: "full",
        redirectTo: "s3-profiles",
      },
      {
        path: "connections/registries",
        canMatch: [productionProfiles],
        canActivate: [connectionGuard],
        canDeactivate: [(page: ImportProfileListComponent) => page.canLeave()],
        data: { productionOnly: true, capability: "artifact_read", registryProfiles: true },
        loadComponent: () =>
          import("./pages/models/import-profile-list.component").then(
            (m) => m.ImportProfileListComponent,
          ),
      },
      {
        path: "connections/registries",
        canActivate: [connectionGuard],
        data: { capability: "trust_admin", developmentOnly: true },
        loadComponent: () =>
          import("./pages/connections/registries.component").then((m) => m.RegistriesComponent),
      },
      {
        path: "connections/destinations",
        canActivate: [connectionGuard],
        data: { capability: "development_jobs" },
        loadComponent: () =>
          import("./pages/publication/publish-destinations.component").then(
            (m) => m.PublishDestinationsComponent,
          ),
      },
      {
        path: "settings",
        loadComponent: () =>
          import("./pages/settings/settings-page.component").then((m) => m.SettingsPageComponent),
        runGuardsAndResolvers: "paramsOrQueryParamsChange",
        canActivate: [
          adminGuard,
          (route) => {
            const tab = route.queryParamMap.get("tab");
            if (tab === "registries") return inject(Router).parseUrl("/connections/registries");
            if (tab === "destinations" || tab === "publish-destinations")
              return inject(Router).parseUrl("/connections/destinations");
            return true;
          },
        ],
      },
      {
        path: "error-logs",
        loadComponent: () =>
          import("./pages/error-logs/error-logs-page.component").then(
            (m) => m.ErrorLogsPageComponent,
          ),
        canActivate: [adminGuard],
      },
    ],
  },
  { path: "**", redirectTo: "signin" },
];
