import { Router, provideRouter } from "@angular/router";
import { ComponentFixture, TestBed } from "@angular/core/testing";
import { TestbedHarnessEnvironment } from "@angular/cdk/testing/testbed";
import { MatSelectHarness } from "@angular/material/select/testing";
import { By } from "@angular/platform-browser";
import { of, Subject, throwError } from "rxjs";
import { HttpErrorResponse } from "@angular/common/http";
import { UsersService, ModelImportService, TargetStatus } from "../../api/generated";
import { ImportProfileEditorComponent } from "./import-profile-editor.component";
import { TargetAdminComponent } from "./target-admin.component";
import { ModelsComponent } from "./models.component";
import { ReleaseBrowserComponent } from "./release-browser.component";
import { gitReleaseLink } from "./import-profiles";

describe("Production model imports", () => {
  const binding = {
    target: "prod",
    provider: "s3",
    bucket: "model-bucket",
    name: "saved",
    users: [],
    revision: 1,
  };
  const entry = {
    target: "prod",
    digest: "r3",
    metadata: "saved",
    storage: "files",
    registry: "pull",
    release: {
      metadata: { name: "iris-v1", release: "r-abcdef" },
      spec: {
        models: [],
        repository: { uri: "s3://model-bucket/models/" },
        image: "image@sha256:abc",
      },
    },
    validation: "not_tested",
    link: "s3://model-bucket/release-iris.r1.json?versionId=v1",
    object: { content_hash: "hash" },
  };
  async function setup(role: string, bindings = [binding]) {
    const service = jasmine.createSpyObj("ModelImportService", [
      "catalogApiModelsGet",
      "browseApiModelsBrowsePost",
      "reviewRollout",
      "approveRollout",
      "testImportApiModelsTestPost",
      "importReleaseApiModelsImportPost",
      "saveBindingApiModelsBindingsPut",
    ]);
    service.catalogApiModelsGet.and.returnValue(
      of({ role, entries: [structuredClone(entry)], bindings }),
    );
    const directory = jasmine.createSpyObj("UsersService", ["listUsersApiAuthUsersGet"]);
    TestBed.configureTestingModule({
      imports: [ModelsComponent],
      providers: [
        provideRouter([]),
        { provide: UsersService, useValue: directory },
        { provide: ModelImportService, useValue: service },
      ],
    });
    const fixture = TestBed.createComponent(ModelsComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    return { fixture, service, directory, page: fixture.componentInstance };
  }
  it("uses the display name for filtering and keeps the release key for imports", async () => {
    const { fixture, page } = await setup("member");
    page.catalog.group_names = { prod: "Vision Team" };
    page.query = "vision team";
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector("h2.group").textContent.trim()).toBe("Vision Team");
    expect(page.target).toBe("prod");
    expect(page.groups[0].name).toBe("prod");
  });

  it("shows assigned monitoring instances even without a visible release", async () => {
    const { fixture, page } = await setup("member");
    page.catalog.entries = [];
    page.deployments.set([{ name: "west", catalog: "private", writable: false } as TargetStatus]);
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    expect(host.querySelector(".read-only a")?.getAttribute("href")).toBe(
      "/instances/serving/west",
    );
    expect(host.textContent).not.toContain("Start serving");
  });

  function releaseBrowser(fixture: ComponentFixture<ModelsComponent>): ReleaseBrowserComponent {
    return fixture.debugElement.query(By.directive(ReleaseBrowserComponent)).componentInstance;
  }

  function accessProfile(fixture: ComponentFixture<ModelsComponent>) {
    return TestbedHarnessEnvironment.loader(fixture).getHarness(
      MatSelectHarness.with({ selector: '[name="accessProfile"]' }),
    );
  }

  it("names saved profiles and marks a pending browse request", async () => {
    // Arrange
    const { fixture, page, service } = await setup("member");
    page.importing = true;
    const pending = new Subject<string[]>();
    service.browseApiModelsBrowsePost.and.returnValue(pending);

    // Act
    page.browseMode = true;
    fixture.detectChanges();
    const loading = fixture.nativeElement.querySelector("app-release-browser").textContent;
    pending.next([entry.link]);
    pending.complete();
    await fixture.whenStable();
    fixture.detectChanges();
    const selected = fixture.nativeElement.querySelector("app-release-browser");

    // Assert
    expect(loading).toContain("saved");
    expect(loading).toContain("Loading");
    expect(selected.textContent).not.toContain("Loading");
    expect(selected.querySelector("li strong").textContent).toBe("iris");
    expect(selected.querySelector("details code").textContent).toBe(entry.link);
  });

  it("shows a repository once and checks a release with its chosen access profile", async () => {
    // Arrange
    const { fixture, page, service } = await setup("member");
    const repo = "https://github.com/acme/models";
    const links = ["iris", "orchid"].map(
      (name) => repo + "/blob/" + "a".repeat(40) + "/release-" + name + ".r-123.json",
    );
    page.catalog.bindings = Array.from({ length: 6 }, (_, i) => ({
      ...page.catalog.bindings[0],
      provider: "git",
      endpoint: repo + (i % 2 ? ".git/" : ""),
      bucket: "",
      name: "profile-" + i,
    }));
    page.importing = true;
    service.browseApiModelsBrowsePost.and.returnValue(of(links));
    service.testImportApiModelsTestPost.and.returnValue(
      of({ entry: { ...entry, link: links[1] }, errors: {} }),
    );
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;

    // Act
    host.querySelector<HTMLButtonElement>(".import-method button:last-child")!.click();
    fixture.detectChanges();
    const browser = releaseBrowser(fixture);
    const sources = browser.sources();
    const beforeSelection = service.browseApiModelsBrowsePost.calls.count();
    const select = await accessProfile(fixture);
    await select.clickOptions({ text: "profile-3" });
    const sameSources = sources === browser.sources();
    const items = host.querySelectorAll("app-release-browser li");
    const heading = host.querySelector("app-release-browser h3")?.textContent;
    items[1].querySelector<HTMLButtonElement>(":scope > button")!.click();
    await fixture.whenStable();

    // Assert
    expect(sources.length).toBe(1);
    expect(sources[0].profiles.length).toBe(6);
    expect(sameSources).toBeTrue();
    expect(beforeSelection).toBe(0);
    expect(heading).toContain("Release links (2)");
    expect(items.length).toBe(2);
    expect(service.browseApiModelsBrowsePost).toHaveBeenCalledOnceWith({
      target: "prod",
      metadata: "profile-3",
    });
    expect(service.testImportApiModelsTestPost).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({ target: "prod", metadata: "profile-3", link: links[1] }),
      true,
    );
    expect(service.importReleaseApiModelsImportPost).not.toHaveBeenCalled();
  });

  it("cancels stale listings and separates identically named S3 buckets on different servers", async () => {
    // Arrange
    const { fixture, page, service } = await setup("member");
    const profile = page.catalog.bindings[0];
    page.catalog.bindings = [
      { ...profile, endpoint: "https://first.example.org" },
      { ...profile, name: "second", endpoint: "https://second.example.org" },
      { ...profile, name: "files", storage_only: true },
      { ...profile, name: "image", provider: "registry" },
      { ...profile, name: "other", target: "other" },
    ];
    const pending = new Subject<string[]>();
    service.browseApiModelsBrowsePost.and.returnValues(pending, of([]));
    page.importing = page.browseMode = true;
    fixture.detectChanges();
    const browser = releaseBrowser(fixture);
    const trigger = fixture.nativeElement.querySelector('mat-select[name="releaseSource"]');
    function chooseSource(index: number) {
      trigger.click();
      fixture.detectChanges();
      document.querySelectorAll<HTMLElement>("mat-option")[index].click();
      fixture.detectChanges();
    }

    // Act
    const sources = browser.sources();
    chooseSource(0);
    chooseSource(1);
    pending.next([entry.link]);
    pending.complete();
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(sources.length).toBe(2);
    expect(service.browseApiModelsBrowsePost.calls.allArgs()).toEqual([
      [{ target: "prod", metadata: "saved" }],
      [{ target: "prod", metadata: "second" }],
    ]);
    expect(fixture.nativeElement.textContent).toContain("No releases found");
    expect(fixture.nativeElement.querySelector("app-release-browser li")).toBeNull();
  });

  for (const [provider, detail] of [
    ["s3", "Cannot list published releases. Check metadata read and list permissions."],
    ["git", "Could not read the configured Git source"],
  ] as const) {
    it(`shows the ${provider} profile error on 502 and safely returns empty rows`, async () => {
      // Arrange
      const { fixture, page, service } = await setup("member");
      page.catalog.bindings = [
        { ...page.catalog.bindings[0], provider, endpoint: "https://example.test/team/models" },
      ];
      service.browseApiModelsBrowsePost.and.returnValue(
        throwError(() => new HttpErrorResponse({ status: 502, error: { detail } })),
      );

      // Act
      page.importing = page.browseMode = true;
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();

      // Assert
      expect(
        fixture.nativeElement.querySelector("app-release-browser [role=alert]").textContent.trim(),
      ).toBe(detail);
      expect(releaseBrowser(fixture).rows()).toEqual([]);
    });
  }

  it("keeps the gateway fallback without a provider message and retries the listing", async () => {
    // Arrange
    const { fixture, page, service } = await setup("member");
    page.importing = true;
    service.browseApiModelsBrowsePost.and.returnValues(
      throwError(() => new HttpErrorResponse({ status: 502, error: { detail: " " } })),
      of([entry.link]),
    );
    page.browseMode = true;
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const alert = host.querySelector("app-release-browser [role=alert]");

    // Act
    host.querySelector<HTMLButtonElement>("app-release-browser button")!.click();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    expect(alert?.textContent).toContain("Connection to the backend is unavailable");
    expect(host.querySelector("app-release-browser [role=alert]")).toBeNull();
    expect(host.querySelector("app-release-browser li strong")?.textContent).toBe("iris");
    expect(service.browseApiModelsBrowsePost).toHaveBeenCalledTimes(2);
  });

  it("preserves a pasted link when switching methods", async () => {
    // Arrange
    const { fixture, page, service } = await setup("member");
    const host = fixture.nativeElement as HTMLElement;
    page.importing = true;
    page.changeLink(entry.link);
    service.browseApiModelsBrowsePost.and.returnValue(of([entry.link]));
    fixture.detectChanges();

    // Act
    host.querySelector<HTMLButtonElement>(".import-method button:last-child")!.click();
    fixture.detectChanges();
    await fixture.whenStable();
    host.querySelector<HTMLButtonElement>(".import-method button")!.click();
    fixture.detectChanges();
    await fixture.whenStable();

    // Assert
    expect(host.querySelector<HTMLInputElement>("input[name=releaseLink]")?.value).toBe(entry.link);
    expect(service.testImportApiModelsTestPost).not.toHaveBeenCalled();
  });

  it("asks for the group before suggesting a new profile", async () => {
    // Arrange
    const { fixture, service } = await setup("member", [
      binding,
      { ...binding, target: "other", name: "other" },
    ]);

    // Act
    await TestBed.inject(Router).navigateByUrl("/?import=true");
    fixture.detectChanges();

    // Assert
    const text = fixture.nativeElement.textContent;
    expect(text).toContain("Choose a use case group to browse its releases.");
    expect(text).not.toContain("add a Git or S3 metadata profile");
    expect(service.browseApiModelsBrowsePost).not.toHaveBeenCalled();
  });

  it("offers a metadata profile for a selected group with only model storage", async () => {
    // Arrange
    const { fixture, page } = await setup("member");
    page.catalog.bindings = [{ ...page.catalog.bindings[0], storage_only: true }];

    // Act
    await TestBed.inject(Router).navigateByUrl("/?import=true");
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("add a Git or S3 metadata profile");
    expect(fixture.nativeElement.querySelector(".import-method")).toBeNull();
  });

  it("preselects the instance bucket and access profile and lets the user change it", async () => {
    // Arrange
    const { fixture, page, service } = await setup("member");
    const profile = page.catalog.bindings[0];
    page.catalog.bindings = [
      profile,
      { ...profile, name: "instance-access" },
      { ...profile, name: "other", bucket: "elsewhere" },
    ];
    page.deployments.set([
      { name: "blue", catalog: "prod", source: "instance-access" } as TargetStatus,
    ]);
    service.browseApiModelsBrowsePost.and.returnValue(of([entry.link]));
    await TestBed.inject(Router).navigateByUrl("/?import=true&target=prod&instance=blue");
    fixture.detectChanges();

    // Act
    fixture.nativeElement.querySelector(".import-method button:last-child").click();
    fixture.detectChanges();
    const select = await accessProfile(fixture);
    const initial = await select.getValueText();
    page.error = "Previous profile failed";
    await select.clickOptions({ text: "saved" });

    // Assert
    expect(initial).toBe("instance-access");
    expect(releaseBrowser(fixture).source()?.location).toBe("s3://model-bucket");
    expect(service.browseApiModelsBrowsePost.calls.allArgs()).toEqual([
      [{ target: "prod", metadata: "instance-access" }],
      [{ target: "prod", metadata: "saved" }],
    ]);
    expect(page.error).toBe("");
  });

  for (const [outcome, errors] of [
    ["success", {}],
    ["storage failure", { storage: "Access denied" }],
    ["registry failure", { registry: "Pull denied" }],
  ] as const) {
    it(`returns to the selected S3 prefix after preview with ${outcome}`, async () => {
      // Arrange
      const { fixture, page, service } = await setup("member");
      const profile = { ...page.catalog.bindings[0], prefix: "metadata" };
      page.catalog.bindings = [{ ...profile, name: "alternative" }, profile];
      const link = "s3://model-bucket/metadata/team/release-iris.r1.json";
      service.browseApiModelsBrowsePost.and.returnValue(of([link]));
      service.testImportApiModelsTestPost.and.returnValue(
        of({ entry: { ...entry, link }, errors, needs: [] }),
      );
      page.importing = page.browseMode = true;
      fixture.detectChanges();
      const select = await accessProfile(fixture);
      await select.clickOptions({ text: "saved" });
      const host = fixture.nativeElement as HTMLElement;

      // Act
      host.querySelector<HTMLButtonElement>("app-release-browser li > button")!.click();
      await fixture.whenStable();
      fixture.detectChanges();
      const preview = page.check;
      Array.from(host.querySelectorAll("button"))
        .find((b) => b.textContent?.trim() === "Browse other releases")!
        .click();
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();

      // Assert
      expect(service.testImportApiModelsTestPost).toHaveBeenCalledOnceWith(
        jasmine.objectContaining({ target: "prod", metadata: "saved", link }),
        true,
      );
      expect(preview?.errors).toEqual(errors);
      expect(page.check).toBeUndefined();
      expect(releaseBrowser(fixture).profile()?.name).toBe("saved");
      expect(host.querySelector("app-release-browser li small")?.textContent).toBe(
        "metadata/team/",
      );
      expect(service.importReleaseApiModelsImportPost).not.toHaveBeenCalled();
    });
  }

  it("extracts the release path only from commit-pinned GitHub and GitLab links", () => {
    // Arrange
    const repo = "https://git.example.org/team/project";
    const path = "dir/release-iris.r1.json";

    // Act
    const github = gitReleaseLink(repo + "/blob/" + "A".repeat(40) + "/" + path);
    const gitlab = gitReleaseLink(repo + "/-/blob/" + "b".repeat(64) + "/" + path);
    const short = gitReleaseLink(repo + "/blob/abc/" + path);

    // Assert
    expect(github).toEqual({ endpoint: repo, path });
    expect(gitlab).toEqual({ endpoint: repo, path });
    expect(short).toBeUndefined();
  });

  it("allows stopping during recovery without showing other settings", async () => {
    const { directory } = await setup("admin");
    directory.listUsersApiAuthUsersGet.and.returnValue(of([]));
    const fixture = TestBed.createComponent(TargetAdminComponent);
    fixture.componentRef.setInput("target", {
      name: "primary",
      phase: "Recovering",
      token: "current",
      users: [],
    });
    fixture.detectChanges();
    const text = fixture.nativeElement.textContent;
    expect(text).toContain("Stop serving");
    expect(text).not.toContain("Apply replicas");
    expect(text).not.toContain("Save access");
  });

  for (const role of ["member", "admin", "viewer"]) {
    it("handles sidebar import navigation on the open catalog for " + role, async () => {
      const { fixture, page } = await setup(role);
      const router = TestBed.inject(Router);
      expect(fixture.nativeElement.querySelector(".models-header button")).toBeNull();
      await router.navigateByUrl("/?import=true");
      fixture.detectChanges();
      expect(page.importing).toBe(role !== "viewer");
      if (role === "viewer") return;
      expect(fixture.nativeElement.querySelector("fieldset h2").textContent).toContain(
        "Import model",
      );
      page.cancelImport();
      await fixture.whenStable();
      expect(router.url).toBe("/");
      await router.navigateByUrl("/?import=true");
      expect(page.importing).toBeTrue();
      await router.navigateByUrl("/");
      expect(page.importing).toBeFalse();
    });
  }
  it("normalizes pasted Git links and waits for target selection", async () => {
    const { page, service } = await setup("admin");
    page.catalog.review_targets = ["iris"];
    page.target = "";
    expect(page.targets).toContain("iris");
    const clipboardData = new DataTransfer();
    const prefix = "https://github.com/acme/releases/blob/";
    clipboardData.setData(
      "text/plain",
      " " + prefix + "A".repeat(40) + "/release-iris.json?plain=1#L1 ",
    );
    page.changeLink(clipboardData.getData("text/plain"));
    expect(page.link).toBe(prefix + "a".repeat(40) + "/release-iris.json");
    expect(page.error).toBe("");
    expect(page.editor).toBeUndefined();
    expect(service.testImportApiModelsTestPost).not.toHaveBeenCalled();
  });

  async function trainingRecord() {
    const { page, fixture } = await setup("member");
    Object.assign(page.catalog.entries[0], {
      lineage: {
        handoff: {
          revision: "3",
          breaking_api_change: true,
          source: {
            training: {
              trained_by: "Dana",
              metric: "holdout_accuracy",
              accuracy: "0.947368",
              run_id: "run3",
            },
            engineer: "Morgan",
            client_changes: "Send two values.",
          },
        },
      },
    });
    return fixture;
  }

  it("shows the recorded training facts without connecting production to MLflow", async () => {
    // Arrange
    const fixture = await trainingRecord();

    // Act
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    for (const text of ["94.74%", "Dana", "Morgan", "Apps need an update", "run3"])
      expect(host.textContent).toContain(text);
    expect(host.querySelector('a[href*="mlflow"]')).toBeNull();
    expect(host.querySelector<HTMLDetailsElement>("details.app-note")!.open).toBeFalse();
  });

  it("reveals client changes on demand", async () => {
    // Arrange
    const fixture = await trainingRecord();
    fixture.detectChanges();
    const note = fixture.nativeElement.querySelector("details.app-note") as HTMLDetailsElement;

    // Act
    note.querySelector("summary")!.click();

    // Assert
    expect(note.open).toBeTrue();
    expect(note.textContent).toContain("Send two values.");
  });

  it("shows revision history and independent approval before review", async () => {
    // Arrange
    const { page, fixture } = await setup("member");
    page.catalog.review_targets = ["prod"];
    Object.assign(page.catalog.entries[0], {
      imported_by_self: true,
      lineage: {
        handoff: {
          revision: "2",
          breaking_api_change: true,
          previous_handoff_id: "old-handoff",
          mlflow_origin: { record_id: "iris:1" },
        },
        replaces_release: { record_id: "old-release" },
      },
    });

    // Act
    fixture.detectChanges();

    // Assert
    const text = fixture.nativeElement.textContent;
    for (const value of [
      "Handoff revision",
      "Apps need an update",
      "old-handoff",
      "iris:1",
      "old-release",
      "Ask another member of prod to approve this release",
    ])
      expect(text).toContain(value);
    expect(text).not.toContain("Review deployment");
  });

  async function arrangeCommunity(role: string, active: string) {
    const state = await setup(role);
    const { page } = state;
    Object.assign(page.catalog.entries[0].release.spec, {
      repositoryAccess: "direct-s3",
      resourcesPerReplica: {
        requests: { cpu: "1", memory: "1Gi" },
        limits: { cpu: "1", memory: "1Gi" },
      },
    });
    page.deployments.set([
      {
        name: "iris",
        catalog: entry.target,
        source: entry.metadata,
        repository: "image",
        storage: entry.storage,
        registry: entry.registry,
        writable: role === "member",
        history: [active],
        active,
      } as TargetStatus,
    ]);
    return state;
  }

  it("lets a Community importer deploy directly without a second member", async () => {
    const { fixture, page } = await arrangeCommunity("member", "prior");
    page.catalog.entries[0].imported_by_self = true;
    fixture.detectChanges();
    expect(page.hasGovernedTargets).toBeFalse();
    expect(fixture.nativeElement.textContent).toContain("Update");
    expect(fixture.nativeElement.textContent).not.toContain("approve");
    page.filter = "approval";
    expect(page.groups).toEqual([]);
  });

  for (const role of ["viewer", "admin"]) {
    it("keeps approval read-only for " + role, async () => {
      const { page, fixture } = await setup(role);
      page.catalog.review_targets = [entry.target];
      fixture.detectChanges();
      const host = fixture.nativeElement as HTMLElement;
      expect(host.textContent).toContain("Waiting for another member of prod to approve.");
      expect(host.textContent).not.toContain("Review deployment");
      page.catalog.live[entry.target] = { digest: entry.digest, status: "ready" };
      fixture.detectChanges();
      expect(host.textContent).not.toContain("Waiting for another member");
    });
  }

  it("keeps an enrolled target on review when cluster status is unavailable", async () => {
    const { fixture, page } = await setup("member");
    page.catalog.review_targets = [entry.target];
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Review deployment");
    expect(fixture.nativeElement.textContent).not.toContain("Start serving");
    expect(fixture.nativeElement.textContent).not.toContain("Republish this model");
  });
  async function arrangeReview() {
    const state = await setup("member");
    const { fixture, service, page } = state;
    const candidate = page.catalog.entries[0];
    const current = structuredClone(candidate);
    current.digest = "r2";
    current.release.metadata.name = "iris-v0";
    current.release.spec.image = "image@sha256:old";
    current.release.spec.models = [{ name: "iris", versions: ["2"] }];
    current.validation = "passed";
    page.catalog.entries.push(current);
    page.catalog.live["prod"] = { digest: "r2", status: "ready" };
    service.reviewRollout.and.returnValue(
      of({
        target: "prod",
        next: "r3",
        current: "r2",
        namespace: "production",
        deployment: "iris-live",
        action: "update",
        breaking: true,
        review: "token",
      }),
    );
    await page.reviewRelease(candidate);
    fixture.detectChanges();
    return state;
  }

  for (const action of ["update", "rollback"]) {
    it("shows the intermediate API note in the governed " + action + " review", async () => {
      // Arrange
      const { fixture, page } = await arrangeReview();
      const intermediate = structuredClone(page.catalog.entries[0]);
      intermediate.digest = "middle";
      intermediate.release.metadata.name = "iris-intermediate";
      intermediate.lineage = {
        handoff: {
          revision: "cb98876c-8a27-423e-ac0b-9a9bdcb73221",
          breaking_api_change: true,
          source: { client_changes: "New response format." },
        },
      };
      page.catalog.entries.push(intermediate);
      page.review = { ...page.review!, action, path: ["middle"] };

      // Act
      fixture.detectChanges();

      // Assert
      const consent = fixture.nativeElement.querySelector(
        'label.problem input[type="checkbox"]',
      ) as HTMLInputElement;
      expect(consent.parentElement!.previousElementSibling!.textContent).toContain(
        "iris-intermediate · New response format.",
      );
    });
  }

  it("marks the running version and highlights release differences", async () => {
    // Arrange
    const { fixture } = await arrangeReview();

    // Act
    const articles = fixture.nativeElement.querySelectorAll("article");

    // Assert
    expect(articles[0].textContent).toContain("Live");
    expect(articles[1].querySelectorAll("tr.changed").length).toBe(3);
    const review = articles[1].querySelector("section");
    expect(review.querySelector("h3").textContent.trim()).toBe("Update iris-v0 to iris-v1");
    expect(review.querySelector("table").textContent).not.toContain("sha256:");
    const advanced = review.querySelector("details");
    expect(advanced.open).toBeFalse();
    expect(advanced.textContent).toContain("production/iris-live");
    expect(advanced.textContent).toContain("Current digest");
    expect(advanced.textContent).toContain("Proposed digest");
    expect(advanced.textContent).toContain("image@sha256:old");
    expect(articles[1].textContent).toContain("iris · 2");
  });

  it("keeps a failed deployment out of Live without turning it into an approval candidate", async () => {
    const { page } = await arrangeReview();
    page.catalog.live["prod"].status = "failed";
    page.filter = "live";
    expect(page.groups).toEqual([]);
    page.filter = "approval";
    expect(page.groups[0].primary.map((e) => e.digest)).toEqual(["r3"]);
    page.filter = "all";
    page.query = "iris v2";
    expect(page.groups[0].primary.map((e) => e.digest)).toEqual(["r2"]);
  });
  it("offers a read-only status refresh when a failed release has no reachable target", async () => {
    const { fixture, page, service } = await arrangeReview();
    page.catalog.live["prod"].status = "failed";
    fixture.detectChanges();
    const recovery = fixture.nativeElement.querySelector(".recovery");
    expect(recovery.textContent).toContain("Deployment target unavailable");
    expect(recovery.textContent).toContain("Refresh status");
    recovery.querySelector("button").click();
    await fixture.whenStable();
    expect(service.catalogApiModelsGet).toHaveBeenCalledTimes(2);
    expect(service.approveRollout).not.toHaveBeenCalled();
  });
  it("refreshes import profiles without losing the selected use case or link", async () => {
    const { page } = await setup("member");
    page.importing = true;
    page.target = "prod";
    page.link = entry.link;
    await page.reloadCatalog();
    expect(page.target).toBe("prod");
    expect(page.link).toBe(entry.link);
    expect(page.importing).toBeTrue();
  });
  it("uses target health for Live and marks stale data unavailable", async () => {
    const { page } = await arrangeReview();
    const current = page.catalog.entries[1];
    page.deployments.set([
      { catalog: "prod", active: "r2", phase: "Degraded" } as ReturnType<
        typeof page.deployments
      >[number],
    ]);
    expect(page.deploymentStatus(current)).toBe("degraded");
    page.refreshError.set("offline");
    expect(page.deploymentStatus(current)).toBe("unavailable");
    expect(page.isReady(current)).toBeFalse();
  });
  it("counts a ready shared model as live and excludes a requested-only release", async () => {
    const { page } = await arrangeReview();
    page.catalog.live = {};
    page.deployments.set([
      {
        catalog: "prod",
        phase: "Ready",
        active_models: [{ digest: "r2" }],
        requested_models: [{ digest: "r3" }],
      } as ReturnType<typeof page.deployments>[number],
    ]);

    page.filter = "live";

    expect(page.groups[0].primary.map((entry) => entry.digest)).toEqual(["r2"]);
  });

  it("filters approval candidates separately from the active release", async () => {
    const { page } = await arrangeReview();
    page.filter = "approval";
    expect(page.groups[0].primary.map((e) => e.digest)).toEqual(["r3"]);
    page.filter = "live";
    expect(page.groups[0].primary.map((e) => e.digest)).toEqual(["r2"]);
  });

  it("blocks unacknowledged API changes", async () => {
    // Arrange
    const { fixture, service, page } = await arrangeReview();

    // Act
    await page.approve(page.review!);

    // Assert
    const button = Array.from(
      fixture.nativeElement.querySelectorAll("button") as NodeListOf<HTMLButtonElement>,
    ).find((b) => b.textContent?.includes("Approve update"))!;
    expect(button.disabled).toBeTrue();
    expect(service.approveRollout).not.toHaveBeenCalled();
  });

  it("submits the reviewed digest and explicit consent", async () => {
    // Arrange
    const { service, page } = await arrangeReview();
    service.approveRollout.and.returnValue(of({ status: "progressing" }));
    page.acknowledge = true;

    // Act
    await page.approve(page.review!);

    // Assert
    expect(service.approveRollout).toHaveBeenCalledWith({
      target: "prod",
      digest: "r3",
      review: "token",
      approve: true,
      accept_breaking_change: true,
    });
  });

  it("shows catalog details without import controls for viewers", async () => {
    // Arrange
    const { fixture } = await setup("viewer");

    // Act
    const content = fixture.nativeElement.textContent;

    // Assert
    expect(content).toContain("Not tested");
    expect(content).not.toContain("not_tested");
    expect(content).not.toContain("Import model");
  });
  it("keeps the release ID under advanced details", async () => {
    // Arrange
    const { fixture } = await setup("viewer");
    const article = fixture.nativeElement.querySelector("article");

    // Act
    const details = article.querySelector("details");

    // Assert
    expect(article.querySelector("h3").textContent.trim()).toBe("iris-v1");
    expect(details.open).toBeFalse();
    expect(details.textContent).toContain("r-abcdef");
    expect(details.textContent).toContain("Runtime and storage");
    expect(details.querySelector('[aria-label="Copy source link"]')).toBeTruthy();
    expect(details.querySelector('[aria-label="Copy model files path"]')).toBeTruthy();
  });

  it("keeps copyable release identifiers inside the import preview details", async () => {
    // Arrange
    const { fixture, service, page } = await setup("member");
    page.importing = true;
    page.link = entry.link;
    service.testImportApiModelsTestPost.and.returnValue(of({ entry, errors: {} }));

    // Act
    await page.test();
    fixture.detectChanges();

    // Assert
    const preview = fixture.nativeElement.querySelector("fieldset section") as HTMLElement;
    expect(preview.querySelector("h3")?.textContent).toContain("iris-v1");
    for (const label of ["release ID", "release digest"]) {
      const copy = preview.querySelector('[aria-label="Copy ' + label + '"]');
      expect(copy?.closest("details")?.open).toBeFalse();
    }
  });

  it("asks for container image access only when the image needs credentials", async () => {
    const { fixture, service, page } = await setup("member");
    page.importing = true;
    page.link = entry.link;
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).not.toContain("Container image access");
    service.testImportApiModelsTestPost.and.returnValue(
      of({
        entry: {
          ...entry,
          release: {
            ...entry.release,
            spec: { ...entry.release.spec, image: "private.example.org/team/iris@sha256:abc" },
          },
        },
        errors: { registry: "Pull denied" },
        needs: ["registry"],
      }),
    );
    await page.test();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Container image access");
    expect(fixture.nativeElement.textContent).toContain("private.example.org/team/iris");
    expect(fixture.nativeElement.textContent).not.toContain("registry profile");
  });

  it("blocks import when the registry check fails", async () => {
    // Arrange
    const { fixture, service, page } = await setup("member");
    await TestBed.inject(Router).navigateByUrl("/?import=true");
    page.link = "s3://model-bucket/release-iris.r1.json";
    service.testImportApiModelsTestPost.and.returnValue(
      of({ entry, errors: { registry: "Pull denied" } }),
    );
    await page.test();
    fixture.detectChanges();

    // Act
    await page.submit();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Pull denied");
    expect(fixture.nativeElement.textContent).not.toContain("Add connection");
    expect(service.importReleaseApiModelsImportPost).not.toHaveBeenCalled();
  });

  it("submits only the verified pin after a retry", async () => {
    // Arrange
    const { service, page } = await setup("member");
    page.link = "s3://model-bucket/release-iris.r1.json";
    service.testImportApiModelsTestPost.and.returnValues(
      of({ entry, errors: { registry: "Pull denied" } }),
      of({ entry, errors: {} }),
    );
    await page.test();
    await page.test();
    service.importReleaseApiModelsImportPost.and.returnValue(of({ reused: true }));

    // Act
    await page.submit();

    // Assert
    expect(service.importReleaseApiModelsImportPost).toHaveBeenCalledWith(
      jasmine.objectContaining({
        target: "prod",
        metadata: "saved",
        expected_hash: "hash",
        link: entry.link,
      }),
    );
    expect(page.notice).toContain("already been imported");
  });

  it("requires a fresh preview after cancelling an import", async () => {
    // Arrange
    const { service, page } = await setup("member");
    page.importing = true;
    page.link = entry.link;
    service.testImportApiModelsTestPost.and.returnValue(of({ entry, errors: {} }));
    await page.test();

    // Act
    page.cancelImport();

    // Assert
    expect(page.check).toBeUndefined();
    expect(page.link).toBe("");
    expect(page.importing).toBeFalse();
  });

  it("uses a shared saved profile before asking for credentials", async () => {
    // Arrange
    const { page, service } = await setup("member");
    page.link = entry.link;
    service.testImportApiModelsTestPost.and.returnValue(of({ entry, errors: {} }));

    // Act
    await page.test();

    // Assert
    expect(service.testImportApiModelsTestPost).toHaveBeenCalledWith(
      jasmine.objectContaining({ target: "prod", metadata: "saved" }),
      true,
    );
    expect(page.editor).toBeUndefined();
    expect(page.check?.entry.link).toBe(entry.link);
  });

  it("prompts for the exact Git repository from the release link", async () => {
    // Arrange
    const { page, service } = await setup("member");
    page.link =
      "https://git.example.org/team/lab/models/-/blob/" + "a".repeat(40) + "/release-iris.r1.json";

    // Act
    await page.test();

    // Assert
    expect(service.testImportApiModelsTestPost).not.toHaveBeenCalled();
    expect(page.editor?.endpoint).toBe("https://git.example.org/team/lab/models");
    expect(page.editor?.provider).toBe("git");
    expect(page.editor?.share_target).toBeTrue();
  });

  it("clears the previous target's credential draft on target change", async () => {
    // Arrange
    const { page } = await setup("member");
    page.link = "s3://new-bucket/releases/release-iris.r1.json";
    await page.test();
    page.target = "another";

    // Act
    page.switchTarget();

    // Assert
    expect(page.editor).toBeUndefined();
    expect(page.check).toBeUndefined();
  });

  it("keeps a failed release check on its selected profile and preserves the pasted draft", async () => {
    // Arrange
    const { page, service } = await setup("member");
    page.catalog.bindings.push({ ...page.catalog.bindings[0], name: "second" });
    page.browseMode = true;
    page.link = "s3://model-bucket/draft.json";
    service.testImportApiModelsTestPost.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 403 })),
    );

    // Act
    await page.test({ profile: "second", link: entry.link });

    // Assert
    expect(service.testImportApiModelsTestPost).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({ metadata: "second", link: entry.link }),
      true,
    );
    expect(page.browseMode).toBeTrue();
    expect(page.error).toContain("second");
    expect(page.link).toBe("s3://model-bucket/draft.json");
    expect(page.editor).toBeUndefined();
    expect(page.check).toBeUndefined();
  });

  it("checks other compatible profiles before asking for a new one", async () => {
    // Arrange
    const { page, service } = await setup("member");
    page.catalog.bindings.push({ ...page.catalog.bindings[0], name: "second" });
    page.link = entry.link;
    service.testImportApiModelsTestPost.and.returnValues(
      throwError(() => new HttpErrorResponse({ status: 403 })),
      of({ entry, errors: {} }),
    );

    // Act
    await page.test();

    // Assert
    expect(service.testImportApiModelsTestPost.calls.mostRecent().args[0].metadata).toBe("second");
    expect(page.editor).toBeUndefined();
  });

  it("checks a pasted link without using another bucket's profile", async () => {
    // Arrange
    const { page, service, fixture } = await setup("member");
    page.importing = true;
    fixture.detectChanges();
    const clipboardData = new DataTransfer();
    clipboardData.setData("text/plain", "s3://other/releases/release-iris.r1.json?versionId=v1");

    // Act
    const input = fixture.nativeElement.querySelector("input");
    const paste = new ClipboardEvent("paste", { clipboardData, cancelable: true });
    input.dispatchEvent(paste);
    expect(paste.defaultPrevented).toBeFalse();
    input.value = clipboardData.getData("text/plain");
    input.dispatchEvent(new Event("input"));
    expect(page.editor).toBeUndefined();
    await page.test();
    await fixture.whenStable();

    // Assert
    expect(service.testImportApiModelsTestPost).not.toHaveBeenCalled();
    expect(page.editor?.bucket).toBe("other");
    expect(page.editor?.prefix).toBe("releases");
    expect(page.editor?.share_target).toBeTrue();
  });

  it("proposes the model storage location after metadata verification", async () => {
    // Arrange
    const { page, service } = await setup("member");
    page.link = entry.link;
    service.testImportApiModelsTestPost.and.returnValue(
      of({ entry, errors: { storage: "Access denied" }, needs: ["storage"] }),
    );

    // Act
    await page.test();

    // Assert
    expect(page.editor).toEqual(
      jasmine.objectContaining({ bucket: "model-bucket", prefix: "models", storage_only: true }),
    );
    expect(page.link).toBe(entry.link);
  });

  it("requires a target, bucket and HTTPS endpoint for a storage profile", async () => {
    await setup("admin");
    const editor = TestBed.createComponent(ImportProfileEditorComponent);
    const draft = {
      provider: "s3",
      name: "iris-storage",
      bucket: "",
      target: "",
      endpoint: "https://storage.example.org",
      revision: 0,
      storage_only: false,
    };
    editor.componentRef.setInput("profile", draft);
    editor.detectChanges();
    const form = editor.componentInstance;
    form.username = "reader";
    form.password = "secret";
    expect(form.valid()).toBeFalse();
    draft.target = "iris";
    expect(form.valid()).toBeFalse();
    draft.bucket = "iris-models";
    expect(form.valid()).toBeTrue();
    expect(editor.nativeElement.textContent).not.toContain("s3:///");
    expect(editor.nativeElement.textContent).toContain("Model files");
    draft.provider = "git";
    draft.bucket = "";
    expect(form.valid()).toBeFalse();
    draft.endpoint = "https://github.com/acme/releases";
    expect(form.valid()).toBeTrue();
  });

  it("lets an admin share a restricted Git profile only with its group", async () => {
    const { service, directory } = await setup("admin");
    const editor = TestBed.createComponent(ImportProfileEditorComponent);
    editor.componentRef.setInput("profile", {
      ...binding,
      provider: "git",
      endpoint: "https://git.example.org/team/models",
      bucket: "",
      share_target: false,
      users: [7],
    });
    editor.componentRef.setInput("admin", true);
    editor.componentRef.setInput("groupName", "Vision");
    service.saveBindingApiModelsBindingsPut.and.returnValue(of({ revision: 2 }));
    editor.detectChanges();
    await editor.whenStable();
    const checkbox = editor.nativeElement.querySelector(".group-sharing input");
    expect(checkbox.checked).toBeFalse();
    expect(editor.nativeElement.textContent).toContain("Share with members of Vision");
    checkbox.click();
    await editor.componentInstance.save();
    expect(service.saveBindingApiModelsBindingsPut).toHaveBeenCalledWith(
      jasmine.objectContaining({ users: [], share_target: true, target: "prod" }),
    );
    expect(directory.listUsersApiAuthUsersGet).not.toHaveBeenCalled();
  });

  it("shares new profiles with the selected group without loading the user directory", async () => {
    // Arrange
    const { service, directory, page } = await setup("admin");
    page.link = "s3://new-bucket/releases/release-iris.r1.json";
    await page.test();
    const editor = TestBed.createComponent(ImportProfileEditorComponent);
    editor.componentRef.setInput("profile", page.editor);
    editor.componentRef.setInput("groupName", "Prod team");
    editor.componentRef.setInput("admin", true);
    service.saveBindingApiModelsBindingsPut.and.returnValue(of({ revision: 1 }));
    const form = editor.componentInstance;
    editor.detectChanges();
    form.profile().endpoint = "https://storage.example.org";
    form.username = "reader";
    form.password = "secret";

    // Act
    await form.save();

    // Assert
    expect(service.saveBindingApiModelsBindingsPut).toHaveBeenCalledWith(
      jasmine.objectContaining({ users: [], share_target: true, target: form.profile().target }),
    );
    expect(directory.listUsersApiAuthUsersGet).not.toHaveBeenCalled();
    expect(editor.nativeElement.textContent).toContain("Members of Prod team");
    expect(form.password).toBe("");
    expect(form.username).toBe("");
  });
});
