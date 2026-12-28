import { NO_ERRORS_SCHEMA } from "@angular/core";
import { TestBed, fakeAsync, tick } from "@angular/core/testing";
import { HttpClientTestingModule, HttpTestingController } from "@angular/common/http/testing";
import { Router, provideRouter } from "@angular/router";

import { BASE_PATH } from "../../api/generated/index";
import { AuthStore } from "../../shared/auth/auth.store";
import { AuthService } from "../../shared/auth/auth.service";
import { ChromeService } from "../../shared/chrome.service";
import { MlflowPageComponent } from "./mlflow-page.component";

describe("MlflowPageComponent", () => {
  let auth: jasmine.SpyObj<AuthService>;
  let chrome: jasmine.SpyObj<ChromeService>;
  let isAdmin: jasmine.Spy;
  let http: HttpTestingController;
  const notInstalledStatus = {
    installed: false,
    configured_version: "3.14.0",
    status: "not_installed",
    ready: false,
    status_message: "",
    base_path: "/api/mlflow/proxy/",
    installation: null,
  };
  const creatingStatus = {
    installed: true,
    configured_version: "3.14.0",
    status: "creating",
    ready: false,
    status_message: "Installation exists. Waiting for MLflow pod to reach Running state.",
    base_path: "/api/mlflow/proxy/",
    service_url: "http://mlflow-service.triton-control.svc.cluster.local:5000",
    installation: {
      namespace: "triton-control",
      deployment_name: "mlflow",
      service_name: "mlflow-service",
      image: "ghcr.io/mlflow/mlflow:v3.14.0",
      applied_resources: ["Deployment/mlflow"],
    },
  };

  beforeEach(async () => {
    auth = jasmine.createSpyObj<AuthService>("AuthService", ["refreshSession"]);
    chrome = jasmine.createSpyObj<ChromeService>("ChromeService", ["hideTopbar", "showTopbar"]);
    auth.refreshSession.and.resolveTo();
    isAdmin = jasmine.createSpy("isAdmin").and.returnValue(false);

    await TestBed.configureTestingModule({
      imports: [MlflowPageComponent, HttpClientTestingModule],
      schemas: [NO_ERRORS_SCHEMA],
      providers: [
        provideRouter([]),
        { provide: AuthService, useValue: auth },
        { provide: AuthStore, useValue: { isAdmin } },
        { provide: ChromeService, useValue: chrome },
        { provide: BASE_PATH, useValue: "" },
      ],
    }).compileComponents();

    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
  });

  async function flushMicrotasks(times = 3): Promise<void> {
    for (let i = 0; i < times; i += 1) {
      await Promise.resolve();
    }
  }

  async function flushInitialStatus(status = notInstalledStatus): Promise<void> {
    http.expectOne("/api/mlflow").flush(status);
    await flushMicrotasks();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 3, name: "artifacts", bucket: "models", prefix: "" }]);
    await flushMicrotasks();
  }

  it("shows the configured MLflow version before installation", async () => {
    // Arrange
    const fixture = TestBed.createComponent(MlflowPageComponent);
    await flushMicrotasks();

    // Act
    await flushInitialStatus({ ...notInstalledStatus, configured_version: "3.16.1" });
    await flushMicrotasks();
    fixture.detectChanges();

    // Assert
    const version = fixture.nativeElement.querySelector('[data-testid="mlflow-install-version"]');
    expect(version.textContent.trim()).toBe("3.16.1");
    expect(fixture.nativeElement.querySelector("#mlflow-image")).toBeNull();
  });

  async function readyPage(url: string) {
    await TestBed.inject(Router).navigateByUrl(url);
    const fixture = TestBed.createComponent(MlflowPageComponent);
    await readyStatus();
    return fixture.componentInstance;
  }

  async function readyStatus() {
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush({ ...creatingStatus, ready: true, status: "ready" });
    await flushMicrotasks();
  }

  const modelApi = "/api/mlflow/proxy/api/2.0/mlflow/logged-models/m-abc";
  const runApi = "/api/mlflow/proxy/api/2.0/mlflow/runs/get?run_id=xyz";
  const modelLink = "/?model=models:/m-abc&view=run";

  it("follows an immutable logged model to its exact training run", async () => {
    // Arrange
    const page = await readyPage(modelLink);

    // Act
    http
      .expectOne(modelApi)
      .flush({ model: { info: { model_id: "m-abc", source_run_id: "xyz" } } });
    await flushMicrotasks();
    http.expectOne(runApi).flush({ run: { info: { experiment_id: "2", run_id: "xyz" } } });
    await flushMicrotasks();

    // Assert
    expect(page.frameRawUrl()).toBe("/api/mlflow/proxy/#/experiments/2/runs/xyz");
  });

  it("opens the logged model when no training run was recorded", async () => {
    // Arrange
    const page = await readyPage(modelLink);

    // Act
    http.expectOne(modelApi).flush({ model: { info: { model_id: "m-abc", experiment_id: "4" } } });
    await flushMicrotasks();

    // Assert
    expect(page.frameRawUrl()).toBe("/api/mlflow/proxy/#/experiments/4/models/m-abc");
    expect(page.message()).toBe("");
  });

  it("clears the previous run when a new link fails on the same page", async () => {
    // Arrange
    const page = await readyPage("/?run=xyz");
    http.expectOne(runApi).flush({ run: { info: { experiment_id: "2", run_id: "xyz" } } });
    await flushMicrotasks();

    // Act
    await TestBed.inject(Router).navigateByUrl(modelLink);
    await readyStatus();
    http.expectOne(modelApi).flush({}, { status: 404, statusText: "Gone" });
    await flushMicrotasks();

    // Assert
    expect(page.frameRawUrl()).toBe("/api/mlflow/proxy/");
    expect(page.message()).toContain("unavailable");
  });

  it("ignores a previous lookup that finishes after navigation", async () => {
    // Arrange
    const page = await readyPage("/?run=xyz");
    const old = http.expectOne(runApi);

    // Act
    await TestBed.inject(Router).navigateByUrl("/?model=models:/m-abc");
    await readyStatus();
    http.expectOne(modelApi).flush({ model: { info: { model_id: "m-abc", experiment_id: "4" } } });
    await flushMicrotasks();
    old.flush({ run: { info: { experiment_id: "2", run_id: "xyz" } } });
    await flushMicrotasks();
    page.reload();

    // Assert
    expect(page.frameRawUrl()).toBe("/api/mlflow/proxy/#/experiments/4/models/m-abc");
    expect(page.message()).toBe("");
  });

  it("loads status and embeds iframe when ready", async () => {
    const fixture = TestBed.createComponent(MlflowPageComponent);
    const component = fixture.componentInstance;

    await flushMicrotasks();
    const req = http.expectOne("/api/mlflow");
    expect(req.request.method).toBe("GET");
    req.flush({
      installed: true,
      status: "ready",
      ready: true,
      status_message: "ok",
      base_path: "/api/mlflow/proxy/",
      installation: {
        namespace: "triton-control",
        deployment_name: "mlflow",
        service_name: "mlflow-service",
        image: "ghcr.io/mlflow/mlflow:v3.14.0",
        applied_resources: ["Deployment/mlflow"],
      },
    });
    await flushMicrotasks();

    expect(component.frameUrl()).not.toBeNull();
    expect(`${component.frameUrl()}`).toContain("/api/mlflow/proxy/?_tc_reload=");
  });

  it("opens the proxied MLflow server in a new tab", async () => {
    const fixture = TestBed.createComponent(MlflowPageComponent);
    const component = fixture.componentInstance;

    await flushMicrotasks();
    const req = http.expectOne("/api/mlflow");
    req.flush({
      installed: true,
      status: "ready",
      ready: true,
      status_message: "ok",
      base_path: "/api/mlflow/proxy/",
      installation: {
        namespace: "triton-control",
        deployment_name: "mlflow",
        service_name: "mlflow-service",
        image: "ghcr.io/mlflow/mlflow:v3.14.0",
        applied_resources: ["Deployment/mlflow"],
      },
    });
    await flushMicrotasks();

    const openSpy = spyOn(window, "open").and.returnValue(null);
    component.openInNewTab();

    expect(component.frameRawUrl()).toBe("/api/mlflow/proxy/");
    expect(openSpy).toHaveBeenCalledWith("/api/mlflow/proxy/", "_blank", "noopener");
  });

  it("copies the in-cluster service url to the clipboard", async () => {
    const fixture = TestBed.createComponent(MlflowPageComponent);
    const component = fixture.componentInstance;

    await flushMicrotasks();
    const req = http.expectOne("/api/mlflow");
    req.flush({
      installed: true,
      status: "ready",
      ready: true,
      status_message: "ok",
      base_path: "/api/mlflow/proxy/",
      service_url: "http://mlflow-service.triton-control.svc.cluster.local:5000",
      installation: {
        namespace: "triton-control",
        deployment_name: "mlflow",
        service_name: "mlflow-service",
        image: "ghcr.io/mlflow/mlflow:v3.14.0",
        applied_resources: ["Deployment/mlflow"],
      },
    });
    await flushMicrotasks();

    const writeText = jasmine.createSpy("writeText").and.resolveTo();
    spyOnProperty(navigator, "clipboard", "get").and.returnValue({
      writeText,
    } as unknown as Clipboard);

    expect(component.status()?.service_url).toBe(
      "http://mlflow-service.triton-control.svc.cluster.local:5000",
    );
    component.copyServiceUrl();

    expect(writeText).toHaveBeenCalledWith(
      "http://mlflow-service.triton-control.svc.cluster.local:5000",
    );
  });

  it("can install when fields are present and not installed", async () => {
    // Arrange
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();
    component.installationName = "mlflow";
    component.s3ProfileId = 3;

    // Act
    await flushMicrotasks();
    const canInstall = component.canInstall();

    // Assert
    expect(canInstall).toBeTrue();
  });

  it("requires an S3 profile before installing", async () => {
    // Arrange
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();

    // Act
    const canInstall = component.canInstall();

    // Assert
    expect(canInstall).toBeFalse();
  });

  it("rejects an S3 profile outside the available profiles", async () => {
    // Arrange
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();
    component.s3ProfileId = 999;

    // Act
    const canInstall = component.canInstall();

    // Assert
    expect(canInstall).toBeFalse();
  });

  it("restores top bar on destroy", async () => {
    const fixture = TestBed.createComponent(MlflowPageComponent);
    await flushMicrotasks();
    await flushInitialStatus();

    fixture.destroy();

    expect(chrome.hideTopbar).toHaveBeenCalled();
    expect(chrome.showTopbar).toHaveBeenCalled();
  });

  it("installs and reloads status", async () => {
    // Arrange
    const fixture = TestBed.createComponent(MlflowPageComponent);
    const component = fixture.componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();
    await flushMicrotasks();

    component.installationName = "mlflow";
    component.s3ProfileId = 3;

    // Act
    const installPromise = component.install();
    await flushMicrotasks();

    fixture.detectChanges();
    const ring = fixture.nativeElement.querySelector("button .loading-ring") as HTMLElement;
    const width = ring.getBoundingClientRect().width;
    const animation = getComputedStyle(ring).animationName;
    const disabled = ring.closest("button")?.disabled;
    const label = ring.closest("button")?.textContent;
    const installReq = http.expectOne("/api/mlflow");
    installReq.flush({
      namespace: "triton-control",
      deployment_name: "mlflow",
      service_name: "mlflow-service",
      image: "ghcr.io/mlflow/mlflow:v3.14.0",
      applied_resources: ["Deployment/mlflow"],
    });
    await flushMicrotasks();

    http.expectOne("/api/mlflow").flush({
      installed: true,
      status: "ready",
      ready: true,
      status_message: "ready",
      base_path: "/api/mlflow/proxy/",
      installation: {
        namespace: "triton-control",
        deployment_name: "mlflow",
        service_name: "mlflow-service",
        image: "ghcr.io/mlflow/mlflow:v3.14.0",
        applied_resources: ["Deployment/mlflow"],
      },
    });
    await flushMicrotasks();
    await installPromise;

    // Assert
    expect(width).toBeGreaterThan(0);
    expect(animation).toContain("mlflow-spin");
    expect(disabled).toBeTrue();
    expect(label).toContain("Installing MLflow");
    expect(installReq.request.method).toBe("POST");
    expect(installReq.request.body.installation_name).toBe("mlflow");
    expect(installReq.request.body.image).toBeUndefined();
    expect(installReq.request.body.s3_profile_id).toBe(3);
    expect(component.message()).toBe("");
    expect(component.frameUrl()).not.toBeNull();
  });

  it("handles install failure", async () => {
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();
    await flushMicrotasks();

    component.installationName = "mlflow";
    component.s3ProfileId = 3;
    expect(component.canInstall()).toBeTrue();
    const installPromise = component.install();
    await flushMicrotasks();
    const installReq = http.expectOne("/api/mlflow");
    installReq.flush({ message: "boom" }, { status: 500, statusText: "Server Error" });
    await installPromise;

    expect(component.messageTone()).toBe("error");
  });

  it("recovers status after install transport failure", async () => {
    // Arrange
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();
    await flushMicrotasks();

    component.installationName = "mlflow";
    component.s3ProfileId = 3;
    // Act
    const installPromise = component.install();
    await flushMicrotasks();

    const installReq = http.expectOne("/api/mlflow");
    installReq.error(new ProgressEvent("error"));
    await flushMicrotasks();

    const statusReq = http.expectOne("/api/mlflow");
    statusReq.flush(creatingStatus);
    await flushMicrotasks();
    await installPromise;

    // Assert
    expect(component.status()?.installed).toBeTrue();
    expect(component.connectionInterrupted()).toBeFalse();
    expect(component.message()).toBe("");
  });

  it("polls status while installed but not ready", fakeAsync(() => {
    // Arrange
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;

    tick();
    http.expectOne("/api/mlflow").flush(creatingStatus);
    tick();

    // Act
    tick(5000);
    http.expectOne("/api/mlflow").error(new ProgressEvent("error"));
    tick();
    const installed = component.status()?.installed;
    const interrupted = component.connectionInterrupted();
    tick(5000);
    const pollReq = http.expectOne("/api/mlflow");

    pollReq.flush({
      ...creatingStatus,
      status: "ready",
      ready: true,
      status_message: "MLflow pod is Running.",
    });
    tick();

    // Assert
    expect(installed).toBeTrue();
    expect(interrupted).toBeTrue();
    expect(pollReq.request.method).toBe("GET");
    expect(component.status()?.ready).toBeTrue();
  }));

  it("reloads frame when status is ready", async () => {
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush({
      installed: true,
      status: "ready",
      ready: true,
      status_message: "ready",
      base_path: "/api/mlflow/proxy/",
      installation: {
        namespace: "triton-control",
        deployment_name: "mlflow",
        service_name: "mlflow-service",
        image: "ghcr.io/mlflow/mlflow:v3.14.0",
        applied_resources: ["Deployment/mlflow"],
      },
    });
    await flushMicrotasks();
    const first = `${component.frameUrl()}`;

    component.reload();
    const second = `${component.frameUrl()}`;

    expect(second).not.toEqual(first);
    expect(second).toContain("_tc_reload=");
  });

  it("hides uninstall and sends no delete request for members", async () => {
    const fixture = TestBed.createComponent(MlflowPageComponent);
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush(creatingStatus);
    await flushMicrotasks();
    fixture.detectChanges();

    await fixture.componentInstance.uninstall();

    expect(fixture.nativeElement.querySelector("button.danger")).toBeNull();
    http.expectNone((req) => req.method === "DELETE");
  });

  it("continues polling a deleting installation and offers retry on failure", fakeAsync(() => {
    // Arrange
    isAdmin.and.returnValue(true);
    const fixture = TestBed.createComponent(MlflowPageComponent);
    tick();
    http.expectOne("/api/mlflow").flush({ ...creatingStatus, status: "deleting", ready: true });
    tick();
    // Act
    tick(5000);
    http.expectOne("/api/mlflow").flush({
      ...creatingStatus,
      status: "delete_failed",
      status_message: "Check Kubernetes access",
    });
    tick();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).toContain("Retry uninstall");
    expect(fixture.nativeElement.textContent).toContain("Check Kubernetes access");
    expect(fixture.nativeElement.textContent).not.toContain("Uninstalling MLflow…");
  }));

  it("refreshes failed removal even while an earlier status request is pending", async () => {
    // Arrange
    isAdmin.and.returnValue(true);
    spyOn(window, "confirm").and.returnValue(true);
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    const ready = { ...creatingStatus, status: "ready", ready: true };
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush(ready);
    await flushMicrotasks();
    const earlier = component.load(true);
    await flushMicrotasks();
    const stale = http.expectOne("/api/mlflow");
    // Act
    const pending = component.uninstall();
    http.expectOne("/api/mlflow").flush(null, { status: 502, statusText: "Bad Gateway" });
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush({ ...creatingStatus, status: "delete_failed" });
    await pending;
    stale.flush(ready);
    await earlier;
    // Assert
    expect(component.status()?.status).toBe("delete_failed");
    expect(component.frameUrl()).toBeNull();
  });

  it("refreshes the saved failure after an unsuccessful uninstall", async () => {
    // Arrange
    isAdmin.and.returnValue(true);
    spyOn(window, "confirm").and.returnValue(true);
    const fixture = TestBed.createComponent(MlflowPageComponent);
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush({ ...creatingStatus, status: "ready", ready: true });
    await flushMicrotasks();
    // Act
    const pending = fixture.componentInstance.uninstall();
    http.expectOne("/api/mlflow").flush(null, { status: 502, statusText: "Bad Gateway" });
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush({ ...creatingStatus, status: "delete_failed" });
    await pending;
    fixture.detectChanges();
    // Assert
    expect(fixture.componentInstance.uninstalling()).toBeFalse();
    expect(fixture.nativeElement.textContent).toContain("Retry uninstall");
    expect(fixture.nativeElement.querySelector("iframe")).toBeNull();
  });

  it("uninstalls when confirmed by an admin", async () => {
    // Arrange
    isAdmin.and.returnValue(true);
    const fixture = TestBed.createComponent(MlflowPageComponent);
    const component = fixture.componentInstance;
    await flushMicrotasks();
    http.expectOne("/api/mlflow").flush({
      installed: true,
      status: "ready",
      ready: true,
      status_message: "ready",
      base_path: "/api/mlflow/proxy/",
      installation: {
        namespace: "triton-control",
        deployment_name: "mlflow",
        service_name: "mlflow-service",
        image: "ghcr.io/mlflow/mlflow:v3.14.0",
        applied_resources: ["Deployment/mlflow"],
      },
    });
    await flushMicrotasks();
    spyOn(window, "confirm").and.returnValue(true);

    // Act
    const uninstallPromise = component.uninstall();
    await flushMicrotasks();
    const uninstallReq = http.expectOne("/api/mlflow");

    fixture.detectChanges();
    const pending = fixture.nativeElement.textContent;
    const createView = fixture.nativeElement.querySelector(".create-view");
    uninstallReq.flush({
      status: "deleted",
      message: "Deployment/mlflow, Service/mlflow-service",
      namespace: "triton-control",
    });
    await flushMicrotasks();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 3, name: "artifacts", bucket: "models", prefix: "" }]);
    await uninstallPromise;

    fixture.detectChanges();
    // Assert
    expect(uninstallReq.request.method).toBe("DELETE");
    expect(pending).toContain("Uninstalling MLflow…");
    expect(createView).toBeNull();
    expect(component.status()?.installed).toBeFalse();
    expect(component.frameUrl()).toBeNull();
    expect(fixture.nativeElement.textContent).toContain("MLflow uninstalled.");
    expect(fixture.nativeElement.textContent).not.toContain("Deployment/mlflow");
    expect(component.messageTone()).toBe("success");
  });
});
