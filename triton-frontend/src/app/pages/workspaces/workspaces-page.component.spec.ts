/* eslint-disable @typescript-eslint/no-explicit-any */
import { TestBed, fakeAsync, flushMicrotasks, tick } from "@angular/core/testing";
import { ActivatedRoute, NavigationEnd, Router, UrlTree } from "@angular/router";
import { of, Subject, throwError } from "rxjs";

import { BASE_PATH, CodeServerDTO, DevelopmentService } from "../../api/generated/index";
import { AuthService } from "../../shared/auth/auth.service";
import { WorkspaceDirectory } from "../../shared/workspace-directory.service";
import { RegistrySettingsService } from "../../shared/registry-settings.service";
import { AuthStore } from "../../shared/auth/auth.store";
import { InstallationService } from "../../shared/installation/installation.service";
import { WorkspacesPageComponent } from "./workspaces-page.component";

describe("WorkspacesPageComponent", () => {
  const creatingWorkspace: CodeServerDTO = {
    id: 3,
    name: "workspace",
    namespace: "triton-control",
    statefulset_name: "code-1-workspace",
    service_name: "code-1-workspace-svc",
    image: "nvcr.io/nvidia/tritonserver:26.06-py3",
    url: "/api/development/3/proxy/",
    status: "creating",
    status_message: "Waiting for pod readiness.",
    applied_resources: [],
  };
  const readyWorkspace: CodeServerDTO = {
    ...creatingWorkspace,
    status: "ready",
    status_message: "code-1-workspace-0: Running (Ready)",
  };

  let codeServersApi: jasmine.SpyObj<DevelopmentService>;
  let authService: jasmine.SpyObj<AuthService>;
  let router: jasmine.SpyObj<Router>;
  let navigation: Subject<NavigationEnd>;
  let getRegistryStatus: jasmine.Spy;
  let checkImageAccess: jasmine.Spy;

  beforeEach(async () => {
    window.sessionStorage.clear();
    codeServersApi = jasmine.createSpyObj<DevelopmentService>("DevelopmentService", [
      "listCodeServersApiDevelopmentGet",
      "createCodeServerApiDevelopmentPost",
      "getCodeServerApiDevelopmentCodeServerIdGet",
      "deleteCodeServerApiDevelopmentCodeServerIdDelete",
      "consumeCodeServerDeploymentNavigationApiDevelopmentDeploymentNavigationGet",
    ]);
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(of([]) as any);
    codeServersApi.createCodeServerApiDevelopmentPost.and.returnValue(of(creatingWorkspace) as any);
    codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet.and.returnValue(
      of(readyWorkspace) as any,
    );
    codeServersApi.deleteCodeServerApiDevelopmentCodeServerIdDelete.and.returnValue(of({}) as any);
    codeServersApi.consumeCodeServerDeploymentNavigationApiDevelopmentDeploymentNavigationGet.and.returnValue(
      of({ instance_id: null }) as any,
    );
    authService = jasmine.createSpyObj<AuthService>("AuthService", [
      "refreshSession",
      "getAccessToken",
    ]);
    authService.refreshSession.and.resolveTo();
    authService.getAccessToken.and.returnValue("token-1");
    navigation = new Subject<NavigationEnd>();
    router = jasmine.createSpyObj<Router>(
      "Router",
      ["navigateByUrl", "createUrlTree", "serializeUrl"],
      {
        events: navigation.asObservable(),
      },
    );
    router.createUrlTree.and.returnValue(new UrlTree());
    router.serializeUrl.and.returnValue("/settings?tab=registries");
    getRegistryStatus = jasmine
      .createSpy()
      .and.returnValue(
        of({ configured: true, registry_addresses: ["registry.example.com", "index.docker.io"] }),
      );
    checkImageAccess = jasmine.createSpy().and.returnValue(of("credentials_required"));
    Object.defineProperty(router, "url", { value: "/workspaces", configurable: true });

    await TestBed.configureTestingModule({
      imports: [WorkspacesPageComponent],
      providers: [
        { provide: DevelopmentService, useValue: codeServersApi },
        { provide: AuthService, useValue: authService },
        {
          provide: RegistrySettingsService,
          useValue: { getStatus: getRegistryStatus, checkImageAccess },
        },
        { provide: ActivatedRoute, useValue: {} },
        { provide: BASE_PATH, useValue: "" },
        { provide: Router, useValue: router },
      ],
    }).compileComponents();
  });

  for (const [admin, image, access, notice, probe] of [
    [false, "nvcr.io/model", "credentials_required", "", false],
    [true, "nvcr.io/model", "credentials_required", "Pull credentials required for nvcr.io.", true],
    [true, "nvcr.io/model", "anonymous", "", true],
    [true, "nvcr.io/model", "unknown", "", true],
    [
      true,
      "registry.example.com/model",
      "unknown",
      "Pull credentials saved for registry.example.com.",
      false,
    ],
  ] as const) {
    it(`checks registry guidance for ${image} with ${access} and admin=${admin}`, fakeAsync(() => {
      // Arrange
      if (admin) {
        TestBed.inject(AuthStore).setAuthenticatedUser({ name: "admin", role: "admin" });
        TestBed.inject(InstallationService).snapshot.set({
          mode: "development",
          explanation: "Development",
          capabilities: { trust_admin: true },
        });
      }
      checkImageAccess.and.returnValue(of(access));
      const fixture = TestBed.createComponent(WorkspacesPageComponent);
      const page: HTMLElement = fixture.nativeElement;
      // Act
      fixture.componentInstance.image.set(image);
      flushMicrotasks();
      fixture.detectChanges();
      tick(350);
      fixture.detectChanges();
      // Assert
      expect(getRegistryStatus).toHaveBeenCalledTimes(admin ? 1 : 0);
      if (probe) expect(checkImageAccess).toHaveBeenCalledOnceWith(image);
      else expect(checkImageAccess).not.toHaveBeenCalled();
      if (notice) {
        expect(page.querySelector(".registry-help")?.textContent).toContain(notice);
        expect(page.querySelector(".registry-help a")?.getAttribute("href")).toBe(
          "/settings?tab=registries",
        );
      } else expect(page.querySelector(".registry-help")).toBeNull();
    }));
  }

  it("CreateComponent_TestBedInitialized_CreatesComponentInstance", () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);

    // Act
    const component = fixture.componentInstance;

    // Assert
    expect(component).toBeTruthy();
    expect(codeServersApi.listCodeServersApiDevelopmentGet).toHaveBeenCalled();
  });

  for (const message of ["Waiting for a GPU.", "Waiting for GPU quota.", ""]) {
    it(`shows the scheduling message during startup: ${message || "fallback"}`, async () => {
      // Arrange
      codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(
        of([{ ...creatingWorkspace, status_message: message }]) as any,
      );
      const fixture = TestBed.createComponent(WorkspacesPageComponent);
      // Act
      await fixture.componentInstance.load();
      fixture.detectChanges();
      // Assert
      const frame: HTMLElement = fixture.nativeElement.querySelector(".frame-placeholder");
      expect(frame.querySelector(".placeholder-title")?.textContent).toContain(
        "Workspace is starting",
      );
      expect(frame.querySelector(".placeholder-status")?.textContent).toContain(
        message || "Waiting for the pod to become ready.",
      );
      expect(frame.querySelector(".workspace-spinner")).not.toBeNull();
      expect(frame.querySelector("details")).toBeNull();
    });
  }

  for (const [status, title, detail, spinner] of [
    ["pulling_image", "Downloading workspace image", creatingWorkspace.image, true],
    ["starting_editor", "Workspace is starting", "Waiting for the editor to become ready.", true],
    ["image_pull_auth_failed", "Image pull failed", "Back up any work", false],
    ["image_pull_failed", "Image pull failed", "Check the image name", false],
  ] as const) {
    it(`explains workspace status ${status}`, async () => {
      // Arrange
      codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(
        of([{ ...creatingWorkspace, status }]) as any,
      );
      const fixture = TestBed.createComponent(WorkspacesPageComponent);
      // Act
      await fixture.componentInstance.load();
      fixture.detectChanges();
      // Assert
      const frame: HTMLElement = fixture.nativeElement.querySelector(".frame-placeholder");
      expect(frame.querySelector(".placeholder-title")?.textContent?.trim()).toBe(title);
      expect(frame.querySelector(".placeholder-status")?.textContent).toContain(detail);
      expect(!!frame.querySelector(".workspace-spinner")).toBe(spinner);
      expect(frame.querySelector("details")?.open).toBeFalse();
      expect(frame.querySelector("summary")?.textContent).toContain("Technical details");
    });
  }

  it("OpenInNewTab_ReadyWorkspace_OpensProxiedUrlInNewTab", () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    const openSpy = spyOn(window, "open").and.returnValue(null);

    // Act
    component.openInNewTab(readyWorkspace as any);

    // Assert
    expect(openSpy).toHaveBeenCalledWith("/api/development/3/proxy/", "_blank", "noopener");
  });

  it("OpenInNewTab_WorkspaceNotReady_DoesNotOpen", () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    const openSpy = spyOn(window, "open").and.returnValue(null);

    // Act
    component.openInNewTab(creatingWorkspace as any);

    // Assert
    expect(openSpy).not.toHaveBeenCalled();
  });

  it("Create_SelectedThemeProvided_SendsThemeAndStartsPolling", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    component.theme = "Monokai";
    component.cpu = "2";
    component.memoryGi = 4;

    // Act
    await component.create();
    await Promise.resolve();
    await Promise.resolve();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        name: "workspace",
        theme: "Monokai",
        cpu: "2",
        cpu_limit: "2",
        memory: "4Gi",
        memory_limit: "4Gi",
        image_has_code_server: false,
        install_hf_builder: true,
        install_mlflow: true,
      }),
    );
    expect(codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet).toHaveBeenCalledWith(3);
    expect(component.selectedWorkspaceId()).toBe(3);
    expect(component.workspaces()[0].status).toBe("ready");
    expect(component.embeddedWorkspaceUrl()).not.toBeNull();
  });

  it("opens the personal creation form when only a task workspace exists", async () => {
    // Arrange
    const task = { ...readyWorkspace, task_title: "Convert model", storage_size: "50Gi" };
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(of([task]) as any);
    codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet.and.returnValue(of(task) as any);
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    await fixture.componentInstance.load();
    fixture.detectChanges();
    const view = fixture.nativeElement as HTMLElement;
    expect(view.textContent).toContain("Storage: 50Gi");

    // Act
    Array.from(view.querySelectorAll("button"))
      .find((button) => button.textContent.includes("Create personal workspace"))!
      .click();
    fixture.detectChanges();

    // Assert
    expect(view.querySelector("#code-server-name")).toBeTruthy();
  });

  it("shows cleanup without starting the editor or polling the inaccessible workspace", async () => {
    // Arrange
    const ended = { ...readyWorkspace, url: "", status: "cleanup_only" };
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(of([ended]) as any);
    const fixture = TestBed.createComponent(WorkspacesPageComponent);

    // Act
    await fixture.componentInstance.load();
    fixture.detectChanges();

    // Assert
    const view = fixture.nativeElement as HTMLElement;
    expect(view.querySelector('[aria-label="Delete workspace"]')).toBeTruthy();
    expect(view.querySelector("iframe")).toBeNull();
    expect(view.textContent).not.toContain("Storage: 20Gi");
    expect(codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet).not.toHaveBeenCalled();
  });

  it("CanCreate_DecimalMemoryGi_ReturnsFalse", () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    component.memoryGi = 1.5;

    // Act
    const canCreate = component.canCreate();

    // Assert
    expect(canCreate).toBeFalse();
  });

  it("keeps the active editor mounted while another workspace starts", async () => {
    const other = { ...creatingWorkspace, id: 4, name: "another" };
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(
      of([readyWorkspace, other]) as any,
    );
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    await component.load();
    const editor = component.embeddedWorkspaceUrl();
    expect(editor).toBeTruthy();
    codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet.and.returnValue(
      of({ ...other, status: "ready" }) as any,
    );
    authService.refreshSession.calls.reset();

    await (component as any).pollPendingWorkspaces();

    expect(component.workspaces().find((w) => w.id === 4)?.status).toBe("ready");
    expect(component.embeddedWorkspaceUrl()).toBe(editor);
    expect(authService.refreshSession).not.toHaveBeenCalled();
  });

  it("Load_ReadyWorkspaceReturned_SelectsAndEmbedsWorkspace", async () => {
    // Arrange
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(of([readyWorkspace]) as any);
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.load();

    // Assert
    expect(component.workspaces().length).toBe(1);
    expect(component.selectedWorkspaceId()).toBe(3);
    expect(`${component.embeddedWorkspaceUrl()}`).toContain(
      "/api/development/3/proxy/?_tc_reload=",
    );
  });

  it("Refresh_ApiFails_SetsErrorMessage", async () => {
    // Arrange
    codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet.and.returnValue(
      throwError(() => ({ error: { detail: "backend failed" } })) as any,
    );
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.refresh(creatingWorkspace);

    // Assert
    expect(component.message()).toBe("Failed to refresh workspace.");
    expect(component.messageTone()).toBe("error");
  });

  it("Delete_SelectedWorkspaceDeleted_ClearsSelectionAndFrame", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    await component.load();
    TestBed.inject(WorkspaceDirectory).upsert(readyWorkspace);
    component.selectWorkspace(readyWorkspace);
    const confirm = spyOn(window, "confirm").and.returnValue(true);

    // Act
    await component.delete(readyWorkspace);

    // Assert
    expect(codeServersApi.deleteCodeServerApiDevelopmentCodeServerIdDelete).toHaveBeenCalledWith(3);
    expect(confirm).toHaveBeenCalledWith('Delete workspace "workspace"?');
    expect(component.workspaces()).toEqual([]);
    expect(component.selectedWorkspaceId()).toBeNull();
    expect(component.embeddedWorkspaceUrl()).toBeNull();
  });

  it("Create_InvalidForm_DoesNotCallApi", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    component.name = "";

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).not.toHaveBeenCalled();
    expect(component.messageTone()).toBe("error");
  });

  it("Create_ImageHasCodeServerEnabled_SendsTrueFlag", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    component.imageHasCodeServer = true;

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        image_has_code_server: true,
      }),
    );
  });

  it("Create_HfBuilderDisabled_SendsFalseFlag", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    component.installHfBuilder = false;

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalledWith(
      jasmine.objectContaining({ install_hf_builder: false }),
    );
  });

  it("Create_MlflowEnabled_UsesConfiguredDefaults", async () => {
    // Arrange
    const component = TestBed.createComponent(WorkspacesPageComponent).componentInstance;

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        install_mlflow: true,
      }),
    );
    const request = codeServersApi.createCodeServerApiDevelopmentPost.calls.mostRecent().args[0];
    expect(request.mlflow_version).toBeUndefined();
    expect(request.mlflow_triton_control_version).toBeUndefined();
  });

  it("Create_MlflowDisabled_SendsFalseFlag", async () => {
    // Arrange
    const component = TestBed.createComponent(WorkspacesPageComponent).componentInstance;
    component.installMlflow = false;

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        install_mlflow: false,
      }),
    );
  });

  it("Create_RequestCanceled_ShowsCanceledMessage", async () => {
    // Arrange
    codeServersApi.createCodeServerApiDevelopmentPost.and.returnValue(
      throwError(() => new Error("Canceled")) as any,
    );
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.create();

    // Assert
    expect(component.messageTone()).toBe("error");
    expect(component.message()).toContain("Request was canceled in the browser");
  });

  it("Create_RefreshSessionFails_StillCallsCreateApi", async () => {
    // Arrange
    authService.refreshSession.and.rejectWith(new Error("Not authenticated"));
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalled();
  });

  it("Create_GpuCountAsNumber_SendsParsedGpuCount", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    component.gpuCount = 1;

    // Act
    await component.create();

    // Assert
    expect(codeServersApi.createCodeServerApiDevelopmentPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        gpu_count: 1,
      }),
    );
  });

  it("CodeServerMessage_DeploymentCreated_NavigatesToInstanceLogs", async () => {
    // Arrange
    TestBed.createComponent(WorkspacesPageComponent);

    // Act
    window.dispatchEvent(
      new MessageEvent("message", {
        data: {
          source: "triton-control-deploy",
          type: "deploymentCreated",
          instanceId: 42,
        },
        origin: window.location.origin,
      }),
    );
    await Promise.resolve();
    await Promise.resolve();

    // Assert
    expect(
      codeServersApi.consumeCodeServerDeploymentNavigationApiDevelopmentDeploymentNavigationGet,
    ).toHaveBeenCalled();
    expect(router.navigateByUrl).toHaveBeenCalledWith("/instances/42", {
      state: { openLogsOnce: true },
    });
  });

  it("CodeServerMessage_NullOriginDeploymentCreated_NavigatesToInstanceLogs", async () => {
    // Arrange
    TestBed.createComponent(WorkspacesPageComponent);

    // Act
    window.dispatchEvent(
      new MessageEvent("message", {
        data: {
          source: "triton-control-deploy",
          type: "deploymentCreated",
          instanceId: 43,
        },
        origin: "null",
      }),
    );
    await Promise.resolve();
    await Promise.resolve();

    // Assert
    expect(router.navigateByUrl).toHaveBeenCalledWith("/instances/43", {
      state: { openLogsOnce: true },
    });
  });

  it("DeploymentNavigationPoll_TargetReturned_NavigatesToInstanceLogs", async () => {
    // Arrange
    codeServersApi.consumeCodeServerDeploymentNavigationApiDevelopmentDeploymentNavigationGet.and.returnValue(
      of({ instance_id: 46 }) as any,
    );
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;

    // Act
    await (component as any).pollDeploymentNavigationTarget();

    // Assert
    expect(router.navigateByUrl).toHaveBeenCalledWith("/instances/46", {
      state: { openLogsOnce: true },
    });
  });

  it("CodeServerMessage_ReplayedDeploymentCreated_DoesNotNavigateAgain", async () => {
    // Arrange
    TestBed.createComponent(WorkspacesPageComponent);
    const message = new MessageEvent("message", {
      data: {
        source: "triton-control-deploy",
        type: "deploymentCreated",
        instanceId: 45,
      },
      origin: window.location.origin,
    });

    // Act
    window.dispatchEvent(message);
    await Promise.resolve();
    await Promise.resolve();
    router.navigateByUrl.calls.reset();
    window.dispatchEvent(message);
    await Promise.resolve();
    await Promise.resolve();

    // Assert
    expect(router.navigateByUrl).not.toHaveBeenCalled();
  });

  it("FrameLoaded_PendingDeploymentNavigationTarget_DoesNotNavigateBackToInstance", () => {
    // Arrange
    codeServersApi.consumeCodeServerDeploymentNavigationApiDevelopmentDeploymentNavigationGet.and.returnValue(
      of({ instance_id: 44 }) as any,
    );
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;
    TestBed.inject(WorkspaceDirectory).upsert(readyWorkspace);
    component.selectWorkspace(readyWorkspace);

    // Act
    component.onFrameLoaded();

    // Assert
    expect(
      codeServersApi.consumeCodeServerDeploymentNavigationApiDevelopmentDeploymentNavigationGet,
    ).not.toHaveBeenCalled();
    expect(router.navigateByUrl).not.toHaveBeenCalled();
  });

  it("Load_ReadyWorkspaceReturned_RefreshesBeforeEmbeddingWorkspace", async () => {
    // Arrange
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(of([readyWorkspace]) as any);
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.load();

    // Assert
    expect(codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet).toHaveBeenCalledWith(3);
    expect(component.selectedWorkspaceId()).toBe(3);
    expect(component.embeddedWorkspaceUrl()).not.toBeNull();
  });

  it("Load_WorkspaceSelectedByUrl_RefreshesAndEmbedsRequestedWorkspace", async () => {
    // Arrange
    const component = TestBed.createComponent(WorkspacesPageComponent).componentInstance;
    await component.load();
    const requested = { ...readyWorkspace, id: 7, url: "/api/development/7/proxy/" };
    Object.defineProperty(router, "url", {
      value: "/workspaces?workspace=7",
      configurable: true,
    });
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(
      of([readyWorkspace, requested]) as any,
    );
    codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet.and.returnValue(of(requested) as any);

    // Act
    await component.load();

    // Assert
    expect(codeServersApi.getCodeServerApiDevelopmentCodeServerIdGet).toHaveBeenCalledWith(7);
    expect(component.selectedWorkspaceId()).toBe(7);
    expect(`${component.embeddedWorkspaceUrl()}`).toContain(
      "/api/development/7/proxy/?_tc_reload=",
    );
  });

  it("switches between workspaces on same-page navigation", async () => {
    // Arrange
    const task = {
      ...readyWorkspace,
      id: 7,
      task_title: "Prepare Iris",
      url: "/api/development/7/proxy/",
    };
    codeServersApi.listCodeServersApiDevelopmentGet.and.returnValue(
      of([readyWorkspace, task]) as any,
    );
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const page = fixture.componentInstance;
    await page.load();

    // Act
    navigation.next(new NavigationEnd(2, "/workspaces?workspace=7", "/workspaces?workspace=7"));
    await Promise.resolve();
    await Promise.resolve();

    // Assert
    expect(page.selectedWorkspaceId()).toBe(7);
    expect(page.selectedWorkspace()?.task_title).toBe("Prepare Iris");
    expect(String(page.embeddedWorkspaceUrl())).toContain("/api/development/7/proxy/");
  });

  it("keeps a workspace when deletion is cancelled", async () => {
    // Arrange
    const fixture = TestBed.createComponent(WorkspacesPageComponent);
    const task = { ...readyWorkspace, task_title: "Prepare Iris" };
    const confirm = spyOn(window, "confirm").and.returnValue(false);

    // Act
    await fixture.componentInstance.delete(task);

    // Assert
    expect(confirm).toHaveBeenCalledWith('Delete workspace "Prepare Iris"?');
    expect(codeServersApi.deleteCodeServerApiDevelopmentCodeServerIdDelete).not.toHaveBeenCalled();
  });
});
