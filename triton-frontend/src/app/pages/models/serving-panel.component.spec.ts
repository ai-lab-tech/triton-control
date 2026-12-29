import { provideRouter } from "@angular/router";
import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService, UsersService } from "../../api/generated";
import { ModelsComponent } from "./models.component";

describe("Community serving", () => {
  const entry = {
    target: "lab",
    metadata: "published",
    digest: "v2",
    storage: "files",
    registry: null,
    validation: "passed",
    object: {},
    release: {
      metadata: { name: "iris", release: "second" },
      spec: {
        repositoryAccess: "direct-s3",
        image: "team/iris@sha256:abc",
        repository: { uri: "s3://models/iris" },
        models: [{ name: "iris", versions: ["2"] }],
        resourcesPerReplica: {
          requests: { cpu: "1", memory: "1Gi" },
          limits: { cpu: "2", memory: "2Gi" },
          gpuCount: 1,
        },
      },
    },
  };
  const idle = {
    name: "blue",
    namespace: "serve",
    catalog: "lab",
    source: "published",
    writable: true,
    repository: "team/iris",
    replicas: 2,
    storage: "files",
    registry: null,
    revision: 0,
    phase: "Idle",
    history: [],
    active: null,
  };
  async function setup(
    targets: object[],
    role = "member",
    validation = "passed",
    release = entry.release,
  ) {
    const api = jasmine.createSpyObj("ModelImportService", [
      "catalogApiModelsGet",
      "listServingTargets",
      "serveRelease",
      "createServingTarget",
    ]);
    api.catalogApiModelsGet.and.returnValue(
      of({
        role,
        entries: [{ ...entry, release, validation }],
        bindings: [],
        targets,
        namespace: "serve",
      }),
    );
    api.listServingTargets.and.returnValue(of(targets));
    api.serveRelease.and.returnValue(of({ ...idle, revision: 1, phase: "Queued" }));
    api.createServingTarget.and.returnValue(of(idle));
    const directory = jasmine.createSpyObj("UsersService", ["listUsersApiAuthUsersGet"]);
    directory.listUsersApiAuthUsersGet.and.returnValue(
      of([{ id: 2, name: "Sam", email: "sam@lab", role: "member", is_active: true }]),
    );
    TestBed.configureTestingModule({
      imports: [ModelsComponent],
      providers: [
        provideRouter([]),
        { provide: ModelImportService, useValue: api },
        { provide: UsersService, useValue: directory },
      ],
    });
    const fixture = TestBed.createComponent(ModelsComponent);
    const host = fixture.nativeElement as HTMLElement;
    const render = async () => {
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
    };
    const click = async (label: string) => {
      const button = Array.from(host.querySelectorAll("button")).find(
        (b) => b.textContent?.trim() === label,
      );
      if (!button) throw new Error("Missing button " + label);
      button.click();
      await render();
    };
    const select = async () => {
      const select = host.querySelector("app-serving-panel select") as HTMLSelectElement;
      select.selectedIndex = 1;
      select.dispatchEvent(new Event("change"));
      await render();
    };
    await render();
    return { api, host, click, select, render, fixture };
  }

  it("uses the instance from the Models link for both import and deployment", async () => {
    // Arrange
    const { fixture, host, render, click } = await setup(
      [idle, { ...idle, name: "west" }],
      "admin",
    );
    fixture.componentInstance.selectedInstance = "west";
    await render();

    // Act
    await click("Start serving");

    // Assert
    expect(host.querySelector(".models-header a")?.getAttribute("href")).toContain("instance=west");
    expect(host.querySelector("app-serving-panel h3")?.textContent).toContain("west");
  });

  it("explains read-only instances without offering deployment", async () => {
    // Arrange
    const { host } = await setup([
      { ...idle, writable: false },
      { ...idle, name: "west", writable: false },
    ]);

    // Act
    const note = host.querySelector(".read-only");

    // Assert
    expect(note?.textContent).toContain("monitoring only");
    expect(note?.querySelectorAll("a").length).toBe(2);
    expect(host.textContent).not.toContain("Start serving");
  });

  async function breakingSwitch(restore: boolean) {
    const state = await setup([
      {
        ...idle,
        phase: "Ready",
        revision: 3,
        active: restore ? "v3" : "v1",
        history: restore ? ["v3", "v2"] : ["v1"],
        breaking_releases: ["v2"],
        breaking_paths: { v2: [restore ? "v3" : "middle"] },
      },
    ]);
    const entries = state.fixture.componentInstance.catalog.entries;
    const boundary = structuredClone(entries[0]);
    boundary.digest = restore ? "v3" : "middle";
    boundary.lineage = {
      handoff: {
        breaking_api_change: true,
        revision: "3",
        source: { client_changes: "The response format changed." },
      },
    };
    entries.push(boundary);
    await state.click(restore ? "Restore" : "Update");
    await state.select();
    return state;
  }

  for (const action of ["restore", "update"]) {
    it("shows the crossed API change before " + action, async () => {
      // Arrange
      const { host, click, api } = await breakingSwitch(action === "restore");

      // Act
      await click("Confirm " + action);

      // Assert
      const panel = host.querySelector("app-serving-panel")!;
      expect(panel.textContent).toContain(
        action === "restore" ? "Restoring this version" : "Existing apps may stop working.",
      );
      expect(panel.textContent).toContain("Revision 3 · The response format changed.");
      expect(api.serveRelease).not.toHaveBeenCalled();
    });

    it("sends explicit consent for the breaking " + action, async () => {
      // Arrange
      const { host, click, api, render } = await breakingSwitch(action === "restore");
      (host.querySelector('app-serving-panel input[type="checkbox"]') as HTMLInputElement).click();
      await render();

      // Act
      await click("Confirm " + action);

      // Assert
      expect(api.serveRelease).toHaveBeenCalledWith(
        jasmine.objectContaining({ digest: "v2", accept_breaking_change: true }),
      );
    });
  }

  it("still warns when an older server only supplies the release flag", async () => {
    // Arrange
    const { click, select, fixture, host } = await setup([
      { ...idle, phase: "Ready", revision: 1, active: "v1" },
    ]);
    fixture.componentInstance.catalog.entries[0].lineage = {
      handoff: { breaking_api_change: true },
    };
    await click("Update");

    // Act
    await select();

    // Assert
    expect(host.textContent).toContain("Existing apps may stop working.");
  });

  it("blocks confirmation for missing or duplicate history", async () => {
    // Arrange
    const { click, select, host } = await setup([
      { ...idle, phase: "Ready", revision: 1, active: "v1", blocked_releases: ["v2"] },
    ]);
    await click("Update");

    // Act
    await select();

    // Assert
    expect(host.textContent).toContain("Cannot verify release history");
    expect(host.textContent).not.toContain("Confirm update");
  });

  it("keeps serving endpoint names out of catalog group choices", async () => {
    const { fixture, host } = await setup([idle], "admin");
    const page = fixture.componentInstance;
    expect(page.targets).toEqual(["lab"]);
    expect(page.groups[0].primary[0].digest).toBe("v2");
    expect(host.querySelector(".group")?.textContent).toContain("lab");
    expect(host.querySelector(".endpoint")).toBeNull();
    page.filter = "live";
    expect(page.groups.length).toBe(0);
  });

  for (const role of ["member", "admin"]) {
    it("links both assigned instances of the release for " + role, async () => {
      // Arrange
      const { host } = await setup(
        [
          { ...idle, name: "opt-125m-v1", requested: "v2", phase: "Failed" },
          { ...idle, name: "opt-125m-v2", requested: "v2", phase: "Failed" },
        ],
        role,
      );

      // Act
      const links = Array.from(host.querySelectorAll("article a"));

      // Assert
      expect(links.map((link) => link.textContent?.trim())).toEqual([
        "View deployment · opt-125m-v1 · Failed",
        "View deployment · opt-125m-v2 · Failed",
      ]);
      expect(links.map((link) => link.getAttribute("href"))).toEqual([
        "/instances/serving/opt-125m-v1",
        "/instances/serving/opt-125m-v2",
      ]);
    });
  }

  it("links failed attempts only to the release requested for that catalog", async () => {
    const { host } = await setup(
      [
        { ...idle, name: "failed", requested: "v2", phase: "Failed" },
        { ...idle, name: "old", requested: "v1", phase: "Failed" },
        { ...idle, name: "other", catalog: "different", requested: "v2" },
      ],
      "admin",
    );
    const links = host.querySelectorAll('a[href^="/instances/serving/"]');
    expect(links.length).toBe(1);
    expect(links[0].getAttribute("href")).toBe("/instances/serving/failed");
    expect(host.textContent).not.toContain("Manage instance");
  });

  it("suggests the short endpoint name from Dev when creating a new endpoint", async () => {
    const release = {
      ...entry.release,
      metadata: { ...entry.release.metadata, endpointName: "iris-live" },
    };
    const { click, host } = await setup([], "admin", "passed", release);
    await click("Start serving");
    await click("New instance");
    expect(host.querySelector<HTMLInputElement>("app-serving-panel input[required]")?.value).toBe(
      "iris-live",
    );
  });

  it("keeps group administration out of the admin serving flow", async () => {
    // Arrange
    const { api, click, host } = await setup([], "admin");

    // Act
    await click("Start serving");
    await click("New instance");
    expect(host.textContent).not.toContain("Grant access");
    await click("Create instance");

    // Assert
    expect(host.textContent).not.toContain("Manage access");
    expect(api.serveRelease).not.toHaveBeenCalled();
    expect(host.textContent).toContain("Confirm start serving");
  });

  it("keeps use case settings out of member deployment controls", async () => {
    const { host, click, select } = await setup([idle]);
    await click("Start serving");
    await select();
    expect(host.textContent).not.toContain("Manage access");
  });

  it("hides totals above the Community copy limit", async () => {
    // Arrange
    const { click, host, render } = await setup([], "admin");
    await click("Start serving");
    await click("New instance");
    const input = host.querySelector<HTMLInputElement>('app-serving-panel input[type="number"]')!;
    // Act
    input.value = "50";
    input.dispatchEvent(new Event("input"));
    await render();
    // Assert
    expect(host.querySelector("app-serving-panel app-resource-summary")).toBeNull();
    expect(host.textContent).toContain("Enter a whole number from 1 to 32");
  });

  it("creates an isolated target before requesting confirmation", async () => {
    // Arrange
    const { api, click, host } = await setup([], "admin");
    await click("Start serving");
    await click("New instance");

    // Act
    await click("Create instance");

    // Assert
    expect(api.createServingTarget).toHaveBeenCalledWith({
      name: "iris",
      namespace: "serve",
      catalog: "lab",
      digest: "v2",
      users: [],
      replicas: 1,
    });
    expect(api.serveRelease).not.toHaveBeenCalled();
    expect(host.textContent).toContain("Confirm start serving");
  });

  for (const [action, revision, history] of [
    ["Start serving", 0, []],
    ["Update", 1, ["v1"]],
    ["Restore", 2, ["v1", "v2"]],
  ] as const) {
    it("confirms the selected release for " + action, async () => {
      // Arrange
      const { api, click, select, host } = await setup([
        {
          ...idle,
          revision,
          history,
          active: revision ? "v1" : null,
          phase: revision ? "Ready" : "Idle",
        },
      ]);
      await click(action);
      await select();
      const review = host.querySelector("app-serving-panel section")?.textContent;

      // Act
      await click("Confirm " + action.toLowerCase());

      // Assert
      expect(review).toContain("iris · versions 2");
      expect(review?.replace(/\s+/g, " ")).toContain("iris · Release second · 2 copies in serve");
      expect(review).toContain("1 GPU");
      expect(review).toContain("1Gi–2Gi");
      expect(review).toContain("Total for 2 copies");
      expect(review).toContain("2 GiB");
      expect(api.serveRelease).toHaveBeenCalledOnceWith({ name: "blue", digest: "v2", revision });
      expect(host.textContent).toContain("Deployment requested for blue");
    });
  }

  it("warns before serving an untested Dev publication", async () => {
    // Arrange
    const { api, click, select, host } = await setup([idle], "member", "not_tested");
    await click("Start serving");

    // Act
    await select();

    // Assert
    expect(host.textContent).toContain("Published without model tests in Dev");
    expect(host.textContent).toContain("Confirm start serving");
    expect(api.serveRelease).not.toHaveBeenCalled();
  });

  it("invalidates the confirmation when another user updates the target", async () => {
    // Arrange
    const { api, click, select, fixture, render, host } = await setup([idle]);
    await click("Start serving");
    await select();
    api.listServingTargets.and.returnValue(of([{ ...idle, revision: 1, phase: "Loading model" }]));

    // Act
    await fixture.componentInstance.refreshServing();
    await render();

    // Assert
    expect(host.textContent).toContain("Instance changed");
    expect(host.textContent).not.toContain("Confirm start serving");
  });

  it("links a viewer to the instance without duplicating monitoring or controls", async () => {
    // Arrange
    const { host } = await setup(
      [
        {
          ...idle,
          active: "v2",
          applied: 1,
          revision: 1,
          phase: "Ready",
          ready: 2,
          endpoint: "http://blue.serve.svc:8000",
        },
      ],
      "viewer",
    );

    // Act
    const text = host.textContent;

    // Assert
    const link = host.querySelector('a[href="/instances/serving/blue"]');
    expect(link?.textContent).toContain("View deployment · blue");
    expect(text).not.toContain("replicas serving");
    expect(text).not.toContain("http://blue.serve.svc:8000");
    expect(text).not.toContain("Manage instance");
    expect(text).not.toContain("Start serving");
  });
});
