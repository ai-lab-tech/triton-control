import { NO_ERRORS_SCHEMA } from "@angular/core";
import { TestBed, fakeAsync, tick } from "@angular/core/testing";
import { HttpClientTestingModule, HttpTestingController } from "@angular/common/http/testing";
import { provideRouter } from "@angular/router";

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
    expect(ring.getBoundingClientRect().width).toBeGreaterThan(0);
    expect(getComputedStyle(ring).animationName).toContain("mlflow-spin");
    expect(ring.closest("button")?.disabled).toBeTrue();
    expect(ring.closest("button")?.textContent).toContain("Installing MLflow");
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
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;
    await flushMicrotasks();
    await flushInitialStatus();
    await flushMicrotasks();

    component.installationName = "mlflow";
    component.s3ProfileId = 3;
    const installPromise = component.install();
    await flushMicrotasks();

    const installReq = http.expectOne("/api/mlflow");
    installReq.error(new ProgressEvent("error"));
    await flushMicrotasks();

    const statusReq = http.expectOne("/api/mlflow");
    statusReq.flush(creatingStatus);
    await flushMicrotasks();
    await installPromise;

    expect(component.status()?.installed).toBeTrue();
    expect(component.connectionInterrupted()).toBeFalse();
    expect(component.message()).toBe("");
  });

  it("polls status while installed but not ready", fakeAsync(() => {
    const component = TestBed.createComponent(MlflowPageComponent).componentInstance;

    tick();
    http.expectOne("/api/mlflow").flush(creatingStatus);
    tick();

    tick(5000);
    http.expectOne("/api/mlflow").error(new ProgressEvent("error"));
    tick();
    expect(component.status()?.installed).toBeTrue();
    expect(component.connectionInterrupted()).toBeTrue();
    tick(5000);
    const pollReq = http.expectOne("/api/mlflow");
    expect(pollReq.request.method).toBe("GET");
    pollReq.flush({
      ...creatingStatus,
      status: "ready",
      ready: true,
      status_message: "MLflow pod is Running.",
    });
    tick();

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

  it("uninstalls when confirmed by an admin", async () => {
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

    const uninstallPromise = component.uninstall();
    await flushMicrotasks();
    const uninstallReq = http.expectOne("/api/mlflow");
    expect(uninstallReq.request.method).toBe("DELETE");
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Uninstalling MLflow…");
    expect(fixture.nativeElement.querySelector(".create-view")).toBeNull();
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

    expect(component.status()?.installed).toBeFalse();
    expect(component.frameUrl()).toBeNull();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("MLflow uninstalled.");
    expect(fixture.nativeElement.textContent).not.toContain("Deployment/mlflow");
    expect(component.messageTone()).toBe("success");
  });
});
