import { ActivatedRoute, provideRouter } from "@angular/router";
import { InstallationService } from "../../shared/installation/installation.service";
import { provideHttpClient } from "@angular/common/http";
import { provideHttpClientTesting, HttpTestingController } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { NoopAnimationsModule } from "@angular/platform-browser/animations";

import { BASE_PATH } from "../../api/generated/index";
import { AuthStore } from "../../shared/auth/auth.store";
import { S3ProfilesPageComponent } from "./s3-profiles-page.component";

describe("S3ProfilesPageComponent", () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [NoopAnimationsModule, S3ProfilesPageComponent],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: BASE_PATH, useValue: "http://localhost:8000/" },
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

    TestBed.inject(AuthStore).setAuthenticatedUser({
      name: "Admin",
      role: "admin",
      accessAllowed: true,
    });
  });

  afterEach(() => {
    TestBed.inject(HttpTestingController).verify();
    TestBed.inject(AuthStore).logout();
  });

  function createComponent(profiles: unknown[] = []) {
    const fixture = TestBed.createComponent(S3ProfilesPageComponent);
    TestBed.inject(HttpTestingController)
      .expectOne((req) => req.url === "http://localhost:8000/api/s3-profiles")
      .flush(profiles);
    return fixture;
  }

  for (const publishing of [false, true]) {
    it(
      "isolates " +
        (publishing ? "publishing" : "development") +
        " profiles and assigns the scope on creation",
      async () => {
        TestBed.inject(ActivatedRoute).snapshot.data = { publishing };
        const items = [
          { id: 1, name: "Training", bucket: "train" },
          { id: 2, name: "Releases", bucket: "prod", publication_only: true },
        ];
        const fixture = createComponent(items);
        await fixture.whenStable();
        fixture.detectChanges();
        const page = fixture.componentInstance;
        const root = fixture.nativeElement as HTMLElement;
        expect(root.querySelectorAll('[role="tab"]').length).toBe(2);
        expect(root.textContent).toContain("Development (1)");
        expect(root.textContent).toContain("Publishing (1)");
        expect(root.querySelector(".profile-entry")?.textContent).toContain(
          publishing ? "Releases" : "Training",
        );
        expect(root.textContent).not.toContain(publishing ? "Training" : "Releases");
        expect(page.selectedId).toBe(publishing ? "2" : "1");
        page.newProfile();
        fixture.detectChanges();
        expect(root.querySelector("#s3-profile-access")).toBeNull();
        expect(page.draft.publication_only).toBe(publishing);
        Object.assign(page.draft, {
          name: "Storage",
          endpoint: "https://example.com",
          bucket: "models",
          access_key: "access",
          secret_key: "key",
        });
        const saving = page.saveProfile();
        const http = TestBed.inject(HttpTestingController);
        const request = http.expectOne("http://localhost:8000/api/s3-profiles");
        expect(request.request.body.publication_only).toBe(publishing);
        const saved = { ...request.request.body, secret_key: "", id: 3 };
        request.flush(saved);
        await Promise.resolve();
        http.expectOne((req) => req.url.endsWith("/api/s3-profiles")).flush([...items, saved]);
        await saving;
        expect(page.selectedId).toBe("3");
        expect(page.visibleProfiles().length).toBe(2);
      },
    );
  }
  it("MemberCanViewGlobalProfilesWithoutManagementControls", async () => {
    // Arrange
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Member", role: "member" });
    const fixture = createComponent([
      {
        id: 7,
        name: "global-models",
        used_by_mlflow: true,
        endpoint: "https://s3",
        bucket: "models",
      },
    ]);
    // Act
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelector(".profile-name").textContent).toBe("global-models");
    expect(fixture.nativeElement.querySelector(".usage-badge").textContent).toContain(
      "MLflow artifact store",
    );
    expect(fixture.nativeElement.querySelector("input")).toBeNull();
  });

  for (const action of ["saveProfile", "deleteProfile"] as const) {
    it(`blocks member ${action} without sending a mutation`, async () => {
      // Arrange
      TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Member", role: "member" });
      const fixture = createComponent([
        { id: 7, name: "dev", endpoint: "https://s3", bucket: "models" },
      ]);
      await fixture.whenStable();
      // Act
      await fixture.componentInstance[action]();
      // Assert
      TestBed.inject(HttpTestingController).expectNone((request) => request.method !== "GET");
    });
  }

  it("shows workflow links and only marks a successful S3 list check as passed", async () => {
    const fixture = createComponent([
      {
        id: 7,
        name: "Models",
        workflow_credentials: ["daily"],
        endpoint: "https://s3",
        bucket: "models",
      },
    ]);
    await fixture.whenStable();
    fixture.detectChanges();
    const page = fixture.componentInstance;
    const root = fixture.nativeElement as HTMLElement;
    expect(root.textContent).toContain("Not tested");

    fixture.detectChanges();
    expect(root.textContent).toContain("Workflow credential · daily");
    const check = page.action("test", page.profiles()[0]);
    const req = TestBed.inject(HttpTestingController).expectOne(
      "http://localhost:8000/api/s3-profiles/7/test",
    );
    expect(req.request.method).toBe("POST");
    req.flush({ status: "listed" });
    await check;
    fixture.detectChanges();
    expect(root.textContent).toContain("List passed");
  });
  it("shows MLflow usage separately from the editable profile name", async () => {
    // Arrange
    const fixture = createComponent([
      { id: 7, name: "dev", used_by_mlflow: true, endpoint: "https://s3", bucket: "models" },
    ]);
    // Act
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelector("#s3-profile-name")).toBeNull();
    expect(fixture.nativeElement.querySelector(".editor h2").textContent).toContain("dev");
    expect(fixture.nativeElement.querySelector(".profile-usage dt").textContent).toBe("Usage");
    expect(fixture.nativeElement.querySelector(".profile-usage dd").textContent).toBe(
      "MLflow artifact store",
    );
    const trigger = fixture.nativeElement.querySelector(".profile-entry");
    expect(trigger.querySelector(".profile-name").textContent).toBe("dev");
    expect(trigger.querySelector(".usage-badge")).not.toBeNull();
  });

  it("protects a dirty profile on browser refresh", async () => {
    // Arrange
    const fixture = createComponent();
    await fixture.whenStable();
    fixture.componentInstance.newProfile();
    fixture.componentInstance.draft.name = "unsaved";
    const event = new Event("beforeunload", { cancelable: true }) as BeforeUnloadEvent;
    // Act
    fixture.componentInstance.preventDraftLoss(event);
    // Assert
    expect(event.defaultPrevented).toBeTrue();
  });

  it("keeps edits when route navigation is declined", async () => {
    // Arrange
    const fixture = createComponent();
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.newProfile();
    page.draft.name = "unsaved";
    spyOn(window, "confirm").and.returnValue(false);
    // Act
    const allowed = page.canLeave();
    // Assert
    expect(allowed).toBeFalse();
    expect(page.hasChanges()).toBeTrue();
  });

  it("opens a saved profile in view mode and discards draft edits on cancel", async () => {
    // Arrange
    const fixture = createComponent([
      { id: 8, name: "minio-test", endpoint: "https://minio", prefix: "" },
    ]);
    await fixture.whenStable();
    const component = fixture.componentInstance;
    component.editProfile();
    component.draft.prefix = "team-a";
    const dirty = component.hasChanges();
    spyOn(window, "confirm").and.returnValue(true);
    // Act
    component.cancelChanges();
    fixture.detectChanges();
    // Assert
    expect(dirty).toBeTrue();
    expect(component.mode).toBe("view");
    expect(component.draft.prefix).toBe("");
    expect(component.selectedId).toBe("8");
    expect(fixture.nativeElement.querySelector("#s3-profile-prefix")).toBeNull();
  });

  it("CreateComponent_ProfilesLoaded_SelectsFirstProfile", async () => {
    const fixture = createComponent([
      {
        id: 7,
        name: "dev-minio",
        endpoint: "https://host.minikube.internal:9000",
        bucket: "triton-models",
        region: "us-east-1",
        access_key: "ak",
        secret_key: "sk",
        prefix: "",
        force_path_style: true,
        ca_certificate: "cert",
      },
    ]);
    await fixture.whenStable();

    const component = fixture.componentInstance;

    expect(component.selectedId).toBe("7");
    expect(component.draft.name).toBe("dev-minio");
    expect(component.usesHttpsS3()).toBeTrue();
  });

  it("NewProfile_SelectedProfileExists_ClearsDraft", async () => {
    const fixture = createComponent([
      {
        id: 8,
        name: "http-minio",
        endpoint: "http://minio:9000",
        bucket: "bucket",
        region: "eu",
        access_key: "ak",
        secret_key: "sk",
        prefix: "",
        force_path_style: false,
        ca_certificate: "ignored",
      },
    ]);
    await fixture.whenStable();

    const component = fixture.componentInstance;
    component.newProfile();

    expect(component.selectedId).toBe("");
    expect(component.draft.name).toBe("");
    expect(component.draft.force_path_style).toBeTrue();
    expect(component.usesHttpsS3()).toBeFalse();
  });

  it("SaveProfile_HttpEndpoint_PreservesPrefixAndClearsCertificate", async () => {
    // Arrange
    const fixture = createComponent();
    await fixture.whenStable();
    const component = fixture.componentInstance;
    component.newProfile();
    component.draft = {
      id: 0,
      name: " local ",
      endpoint: " http://minio:9000 ",
      bucket: " models ",
      region: "",
      access_key: " ak ",
      secret_key: "sk",
      prefix: "team/models",
      force_path_style: true,
      ca_certificate: "stale-cert",
    };

    // Act
    const savePromise = component.saveProfile();
    const http = TestBed.inject(HttpTestingController);
    const saveRequest = http.expectOne(
      (req) => req.url === "http://localhost:8000/api/s3-profiles",
    );
    saveRequest.flush({ ...component.draft, id: 9, name: "local" });
    await Promise.resolve();
    http
      .expectOne((req) => req.url === "http://localhost:8000/api/s3-profiles")
      .flush([{ ...component.draft, id: 9, name: "local" }]);
    await savePromise;

    // Assert
    expect(saveRequest.request.method).toBe("POST");
    expect(saveRequest.request.body).toEqual({
      publication_only: false,
      name: "local",
      endpoint: "http://minio:9000",
      bucket: "models",
      region: "us-east-1",
      access_key: "ak",
      secret_key: "sk",
      prefix: "team/models",
      force_path_style: true,
      ca_certificate: "",
    });
    expect(component.selectedId).toBe("9");
    expect(component.message()).toBe("Profile created.");
    expect(component.messageTone()).toBe("success");
  });

  it("SaveProfile_ShowsCertificateValidationErrorAndPreservesDraft", async () => {
    // Arrange
    const fixture = createComponent();
    await fixture.whenStable();
    const component = fixture.componentInstance;
    component.newProfile();
    component.draft = {
      id: 0,
      name: "dev",
      endpoint: "minio:9000",
      bucket: "models",
      region: "us-east-1",
      access_key: "ak",
      secret_key: "sk",
      prefix: "",
      force_path_style: true,
      ca_certificate: "----BEGIN CERTIFICATE-----",
    };
    // Act
    const saving = component.saveProfile();
    const request = TestBed.inject(HttpTestingController).expectOne(
      (req) => req.url === "http://localhost:8000/api/s3-profiles",
    );

    request.flush(
      {
        detail: [
          {
            loc: ["body", "ca_certificate"],
            msg: "Invalid PEM CA certificate: use five dashes.",
          },
        ],
      },
      { status: 422, statusText: "Unprocessable Entity" },
    );
    await saving;
    // Assert
    expect(component.usesHttpsS3()).toBeTrue();
    expect(request.request.body.ca_certificate).toBe(component.draft.ca_certificate);
    expect(component.message()).toContain("use five dashes");
    expect(component.messageTone()).toBe("error");
    expect(component.draft.ca_certificate).toBe("----BEGIN CERTIFICATE-----");
  });

  it("DeleteProfile_SelectedProfile_DeletesAndReloadsProfiles", async () => {
    const fixture = createComponent([
      {
        id: 10,
        name: "delete-me",
        endpoint: "https://minio:9000",
        bucket: "bucket",
        region: "us-east-1",
        access_key: "ak",
        secret_key: "sk",
        prefix: "",
        force_path_style: true,
        ca_certificate: "cert",
      },
    ]);
    await fixture.whenStable();

    const component = fixture.componentInstance;
    const deletePromise = component.deleteProfile();
    const http = TestBed.inject(HttpTestingController);
    const deleteRequest = http.expectOne("http://localhost:8000/api/s3-profiles/10");
    expect(deleteRequest.request.method).toBe("DELETE");
    deleteRequest.flush({});
    await Promise.resolve();
    http.expectOne((req) => req.url === "http://localhost:8000/api/s3-profiles").flush([]);
    await deletePromise;

    expect(component.selectedId).toBe("");
    expect(component.message()).toBe("S3 profile deleted.");
  });
  for (const withGlobal of [false, true]) {
    it("shows production tabs only alongside global S3 profiles: " + withGlobal, async () => {
      TestBed.inject(InstallationService).snapshot.set({
        mode: "production",
        explanation: "Production",
        capabilities: { artifact_read: true, credential_admin: true },
      });
      const fixture = createComponent(
        withGlobal
          ? [{ id: 7, name: "global-store", bucket: "global", endpoint: "https://s3" }]
          : [],
      );
      fixture.detectChanges();
      TestBed.inject(HttpTestingController)
        .expectOne((req) => req.url.endsWith("/api/models"))
        .flush({ bindings: [], role: "admin" });
      await fixture.whenStable();
      fixture.detectChanges();
      const root = fixture.nativeElement as HTMLElement;
      const tabs = root.querySelectorAll<HTMLButtonElement>('[role="tab"]');
      expect(tabs.length).toBe(withGlobal ? 2 : 0);
      expect(root.textContent).toContain("Add S3 profile");
      expect(root.querySelector<HTMLButtonElement>(".add-profile")?.disabled).toBeTrue();
      expect(root.textContent).toContain("Create a use case group in User Management");
      if (withGlobal) {
        tabs[1].click();
        fixture.detectChanges();
        expect(root.querySelector("app-import-profile-list")?.closest("[hidden]")).toBeTruthy();
        expect(root.querySelector(".editor h2")?.textContent).toContain("global-store");
      }
    });
  }
  it("production admins can rotate credentials but cannot edit scope or create profiles", async () => {
    // Arrange
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      explanation: "Production",
      capabilities: { credential_admin: true, trust_admin: false },
    });
    const profile = {
      id: 7,
      name: "approved",
      endpoint: "https://s3",
      bucket: "models",
      region: "us-east-1",
      prefix: "approved",
      access_key: "old",
      secret_key: "",
      ca_certificate: "",
    };
    const fixture = createComponent([profile]);
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.editProfile();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    component.draft.access_key = "rotated";
    component.draft.secret_key = "new-secret";
    // Act
    component.newProfile();
    const saving = component.saveProfile();
    const http = TestBed.inject(HttpTestingController);
    const request = http.expectOne("http://localhost:8000/api/s3-profiles/7");
    // Assert
    expect(component.selectedId).toBe("7");
    expect(fixture.nativeElement.querySelector("#s3-profile-bucket").disabled).toBeTrue();
    expect(fixture.nativeElement.querySelector("#s3-profile-secret-key").disabled).toBeFalse();
    expect(request.request.body).toEqual({ access_key: "rotated", secret_key: "new-secret" });
    request.flush(profile);
    await Promise.resolve();
    http.expectOne((req) => req.url === "http://localhost:8000/api/s3-profiles").flush([profile]);
    await saving;
  });
});
