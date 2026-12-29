import { TestBed } from "@angular/core/testing";
import { provideRouter } from "@angular/router";
import { of, Subject } from "rxjs";
import { PublishDestinationsService, S3ProfilesService, TeamsService } from "../../api/generated";
import { PublishDestinationsComponent } from "./publish-destinations.component";

describe("PublishDestinationsComponent", () => {
  const repository = {
    id: "repo",
    name: "Repository",
    kind: "github",
    endpoint: "https://github.com/team/repo",
  };
  const discover = jasmine.createSpy();
  let picker: PublishDestinationsComponent;
  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideRouter([]),
        {
          provide: PublishDestinationsService,
          useValue: { listBranchesApiPublishDestinationsConnectionsKeyBranchesGet: discover },
        },
        { provide: S3ProfilesService, useValue: {} },
        { provide: TeamsService, useValue: {} },
      ],
    });
    picker = TestBed.createComponent(PublishDestinationsComponent).componentInstance;
    picker.connections.set([repository]);
  });
  async function destinationList() {
    const model = {
      id: "first",
      name: "Shared",
      team_id: "a",
      model_connection: 7,
      metadata_connection: 7,
      models: { bucket: "models" },
      metadata: { bucket: "models", prefix: "config" },
    };
    const git = {
      ...model,
      id: "other",
      name: "Separate",
      metadata: null,
      metadata_connection: "repo",
      branch: "main",
    };
    const check = jasmine.createSpy().and.returnValue(
      of({
        destination_id: "first",
        checked_at: new Date().toISOString(),
        ok: false,
        detail: "Storage denied",
      }),
    );
    Object.assign(TestBed.inject(PublishDestinationsService), {
      listDestinationsApiPublishDestinationsGet: () =>
        of({
          can_manage: true,
          destinations: [model, git],
          checks: [{ destination_id: "first", ok: true, checked_at: new Date().toISOString() }],
        }),
      listConnectionsApiPublishDestinationsConnectionsGet: () => of({ connections: [repository] }),
      checkSavedDestinationApiPublishDestinationsKeyTestPost: check,
    });
    Object.assign(TestBed.inject(TeamsService), { listTeamsApiTeamsGet: () => of([]) });
    Object.assign(TestBed.inject(S3ProfilesService), {
      listS3ProfilesApiS3ProfilesGet: () => of([{ id: 7, publication_only: true, name: "My S3" }]),
    });
    const fixture = TestBed.createComponent(PublishDestinationsComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const root = fixture.nativeElement as HTMLElement;
    return { root, fixture, check };
  }

  it("removes the previous probe message when editing a destination", async () => {
    // Arrange
    const { fixture, root } = await destinationList();
    const page = fixture.componentInstance;
    await page.edit();
    page.message.set("Temporary model storage and Git branch checks passed.");
    fixture.detectChanges();

    // Act
    root.querySelector("dialog input")!.dispatchEvent(new Event("input", { bubbles: true }));
    fixture.detectChanges();

    // Assert
    expect(root.querySelector("dialog [role=status]")).toBeNull();
  });

  it("shows shared storage once", async () => {
    // Arrange
    const { fixture, root } = await destinationList();

    // Act
    fixture.detectChanges();

    // Assert
    expect(root.querySelectorAll(".target").length).toBe(1);
    expect(root.querySelectorAll(".path").length).toBe(2);
    expect(root.querySelector(".detail")?.textContent).toContain("Test passed");
  });

  it("shows a failed saved check for the tested destination", async () => {
    // Arrange
    const { fixture, root, check } = await destinationList();

    // Act
    root.querySelector<HTMLButtonElement>(".probe button")!.click();
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    expect(check).toHaveBeenCalledWith("first");
    expect(root.querySelector(".detail")?.textContent).toContain("Storage denied");
  });

  it("shows the matching repository and its own test status", async () => {
    // Arrange
    const { fixture, root } = await destinationList();

    // Act
    fixture.componentInstance.search = "repository";
    fixture.detectChanges();
    // Assert
    expect(root.querySelectorAll(".target").length).toBe(2);
    expect(root.querySelector(".detail")?.textContent).toContain("main");
    expect(root.querySelector(".detail")?.textContent).toContain("No test result");
  });

  it("requires complete deployment settings before saving or testing", () => {
    Object.assign(picker.form, {
      name: "test",
      team_id: "team",
      model_connection: 7,
      models: { bucket: "models" },
      registry_binding: "registry",
      model_storage_binding: "models",
    });
    expect(picker.incomplete).toBeFalse();
    picker.serving.requests.cpu = "1";
    expect(picker.incomplete).toBeTrue();
    picker.serving = {
      requests: { cpu: "1", memory: "1Gi" },
      limits: { cpu: "2", memory: "2Gi" },
      gpuCount: 0,
    };
    expect(picker.incomplete).toBeFalse();
    picker.form.registry_binding = " ";
    expect(picker.incomplete).toBeTrue();
  });
  it("saves GitHub and an existing S3 profile from the rendered destination form", async () => {
    const api = TestBed.inject(PublishDestinationsService);
    const save = jasmine.createSpy().and.returnValue(of({ id: "destination" }));
    Object.assign(api, {
      listDestinationsApiPublishDestinationsGet: () => of({ can_manage: true, destinations: [] }),
      listConnectionsApiPublishDestinationsConnectionsGet: () => of({ connections: [repository] }),
      createDestinationApiPublishDestinationsPost: save,
    });
    Object.assign(TestBed.inject(TeamsService), {
      listTeamsApiTeamsGet: () => of([{ id: "team", name: "Team", is_active: true }]),
    });
    Object.assign(TestBed.inject(S3ProfilesService), {
      listS3ProfilesApiS3ProfilesGet: () =>
        of([
          { id: 7, publication_only: true, name: "Models", bucket: "models", prefix: "production" },
        ]),
    });
    const fixture = TestBed.createComponent(PublishDestinationsComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const button = (text: string) =>
      Array.from(root.querySelectorAll("button")).find((el) => el.textContent.trim() === text)!;
    button("Add destination").click();
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    const name = root.querySelector<HTMLInputElement>("input[required]")!;
    const endpoint = root.querySelector<HTMLInputElement>(
      'input[placeholder="Name only, without domain"]',
    )!;
    endpoint.value = "example.com";
    endpoint.dispatchEvent(new Event("input"));
    expect(fixture.componentInstance.invalidEndpoint).toBeTrue();
    endpoint.value = "iris-live";
    endpoint.dispatchEvent(new Event("input"));
    name.value = "Production";
    name.dispatchEvent(new Event("input"));
    const next = async () => {
      fixture.detectChanges();
      button("Next").click();
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
    };
    expect(root.querySelector("dialog")?.open).toBeTrue();
    expect(root.querySelector('select[aria-label="Team"]')).toBeNull();
    expect(root.querySelector(".fixed-team dd")?.textContent?.trim()).toBe("Team");
    await next();
    const profile = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Publishing S3 profile"]',
    )!;
    expect(profile.selectedOptions[0].textContent).toContain("Models");
    expect(root.textContent).not.toContain("Add connection");
    fixture.detectChanges();
    const checkbox = root.querySelector<HTMLInputElement>('mat-checkbox input[type="checkbox"]')!;
    const label = checkbox.labels![0];
    label.closest("details")!.open = true;
    const box = root
      .querySelector("mat-checkbox .mdc-checkbox__background")!
      .getBoundingClientRect();
    const text = label.getBoundingClientRect();
    expect(checkbox.checked).toBeTrue();
    expect(label.textContent.trim()).toBe("Require versioned model storage");
    expect(box.width).toBeGreaterThan(0);
    expect(box.width).toBeLessThanOrEqual(24);
    expect(box.right).toBeLessThanOrEqual(text.left);
    expect(box.top + box.height / 2).toBeGreaterThanOrEqual(text.top);
    expect(box.top + box.height / 2).toBeLessThanOrEqual(text.bottom);
    label.click();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(checkbox.checked).toBeFalse();
    expect(root.textContent).toContain("Unversioned buckets are allowed");
    discover.and.returnValue(of(["main"]));
    await next();
    const metadata = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Deployment configuration"]',
    )!;
    metadata.value = repository.id;
    metadata.dispatchEvent(new Event("change"));
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    await next();
    expect(root.textContent).toContain("s3://models/production/models");
    button("Save destination").click();
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    expect(save).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({
        team_id: "team",
        model_connection: 7,
        metadata_connection: repository.id,
        target_name: "iris-live",
        require_s3_versioning: false,
      }),
    );
    expect(root.textContent).toContain("Destination saved.");
  });
  it("lets a task user choose a destination without exposing management controls", async () => {
    const response = new Subject();
    const select = jasmine.createSpy().and.returnValue(response);
    Object.assign(TestBed.inject(PublishDestinationsService), {
      workspaceChoicesApiPublishDestinationsTasksTaskIdChoicesGet: () =>
        of({
          destinations: [{ id: "dest", name: "Production", models: { bucket: "models" } }],
          selected: null,
          can_manage: false,
        }),
      selectDestinationApiPublishDestinationsTasksTaskIdSelectionPut: select,
    });
    const fixture = TestBed.createComponent(PublishDestinationsComponent);
    fixture.componentRef.setInput("task", "task");
    const chosen = jasmine.createSpy();
    fixture.componentInstance.destinationChosen.subscribe(chosen);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('[aria-label="Edit destination"]')).toBeNull();
    expect(root.textContent).not.toContain("Add destination");
    expect(root.querySelector("select")).toBeNull();
    root.querySelector<HTMLButtonElement>('[aria-label="Use Production"]')!.click();
    expect(root.querySelector(".current-label")).toBeNull();
    expect(select).toHaveBeenCalledOnceWith({ destination_id: "dest" }, "task");
    expect(chosen).not.toHaveBeenCalled();
    response.next({ model_location: "s3://models", metadata_location: "Git", startup_args: [] });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(chosen).toHaveBeenCalledOnceWith("Production");
    expect(fixture.nativeElement.textContent).toContain("Task destination saved: Production.");
  });
  it("opens the shared Settings editor for the task team without persisting an inferred target", async () => {
    const saved = {
      id: "dest",
      name: "Production",
      team_id: "team",
      model_connection: 7,
      metadata_connection: 7,
      models: { bucket: "models" },
      target_name: null,
    };
    const update = jasmine.createSpy().and.returnValue(of(saved));
    Object.assign(TestBed.inject(PublishDestinationsService), {
      workspaceChoicesApiPublishDestinationsTasksTaskIdChoicesGet: () =>
        of({
          destinations: [{ ...saved, target_name: "task-123" }],
          selected: saved.id,
          can_manage: true,
        }),
      listDestinationsApiPublishDestinationsGet: () =>
        of({ destinations: [saved], can_manage: true }),
      listConnectionsApiPublishDestinationsConnectionsGet: () => of({ connections: [] }),
      updateDestinationApiPublishDestinationsKeyPut: update,
    });
    Object.assign(TestBed.inject(TeamsService), {
      listTeamsApiTeamsGet: () => of([{ id: "team", name: "Team", is_active: true }]),
    });
    Object.assign(TestBed.inject(S3ProfilesService), {
      listS3ProfilesApiS3ProfilesGet: () =>
        of([{ id: 7, name: "Models", bucket: "models", publication_only: true }]),
    });
    const fixture = TestBed.createComponent(PublishDestinationsComponent);
    fixture.componentRef.setInput("task", "task");
    fixture.componentRef.setInput("team", "team");
    const root = fixture.nativeElement as HTMLElement;
    const click = async (label: string) => {
      Array.from(root.querySelectorAll("button"))
        .find((b) => b.textContent.trim() === label)!
        .click();
      await fixture.whenStable();
      fixture.detectChanges();
      await fixture.whenStable();
    };
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(root.querySelector(".current-label")?.textContent).toContain("Current");
    expect(root.querySelector(".destination-form")).toBeNull();
    await click("Edit");
    expect(root.querySelector<HTMLInputElement>("input[required]")?.value).toBe("Production");
    expect(root.querySelectorAll(".destination-form").length).toBe(1);
    expect(root.textContent).toContain("keeps the existing release history.");
    await click("Save destination");
    expect(update).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({ target_name: null, team_id: "team" }),
      "dest",
    );
    await click("Add destination");
    expect(root.textContent).toContain("Suggested endpoint name in Production.");
    expect(root.querySelector<HTMLInputElement>("input[required]")?.value).toBe("");
    expect(root.querySelector(".fixed-team dd")?.textContent?.trim()).toBe("Team");
    await click("Cancel");
    expect(root.querySelector(".destination-form")).toBeNull();
    expect(root.querySelector(".current-label")).not.toBeNull();
  });
  it("creates publication-only storage and keeps the selected team and destination name", async () => {
    picker.form.team_id = "team";
    picker.form.name = "Production";
    picker.newStorage = true;
    picker.storage.secret_key = "disposable";
    const create = jasmine
      .createSpy()
      .and.returnValue(
        of({ id: 42, name: "New", bucket: "publish", prefix: "releases", publication_only: true }),
      );
    Object.assign(TestBed.inject(S3ProfilesService), { createS3ProfileApiS3ProfilesPost: create });
    await picker.createStorage();
    expect(create).toHaveBeenCalledWith(jasmine.objectContaining({ publication_only: true }));
    expect(picker.form).toEqual(
      jasmine.objectContaining({
        name: "Production",
        team_id: "team",
        model_connection: 42,
        models: { bucket: "publish", prefix: "releases" },
      }),
    );
    expect(picker.storage.secret_key).toBe("");
    expect(picker.newStorage).toBeFalse();
  });
  it("creates a Git profile in the wizard and selects it without losing storage or the team", async () => {
    const api = TestBed.inject(PublishDestinationsService);
    const create = jasmine.createSpy().and.returnValue(of(repository));
    Object.assign(api, { createConnectionApiPublishDestinationsConnectionsPost: create });
    discover.and.returnValue(of(["main"]));
    picker.connections.set([]);
    picker.form.team_id = "team";
    picker.form.model_connection = 7;
    picker.step = 2;
    picker.newGit = true;
    picker.git = {
      name: repository.name,
      kind: "github",
      endpoint: repository.endpoint,
      ca_pem: "",
      secret: "disposable",
    };
    await picker.createGit();
    expect(create).toHaveBeenCalledWith(
      jasmine.objectContaining({ credentials: { secret: "disposable" } }),
    );
    expect(picker.git.secret).toBe("");
    expect(picker.newGit).toBeFalse();
    expect(picker.step).toBe(2);
    expect(picker.form.team_id).toBe("team");
    expect(picker.form.model_connection).toBe(7);
    expect(picker.metadataId).toBe(repository.id);
    expect(picker.branches()).toEqual(["main"]);
  });
  it("uses the selected profile bucket and prefix for both locations", () => {
    picker.profiles.set([
      {
        id: 7,
        name: "Team models",
        endpoint: "https://s3.example",
        bucket: "models",
        prefix: "production",
        access_key: "",
        secret_key: "",
      },
    ]);
    picker.selectStorage(7);
    expect(picker.form.model_connection).toBe(7);
    expect(picker.form.models).toEqual({ bucket: "models", prefix: "production" });
    expect(picker.metadataFolder).toBe("production");
  });
  for (const kind of ["github", "gitlab"] as const) {
    it(`lists ${kind} branches and preserves manual entry and model storage`, async () => {
      picker.editing = true;
      picker.form.model_connection = 42;
      const branches = new Subject<string[]>();
      discover.and.returnValue(branches);
      picker.connections.set([{ ...repository, kind }]);
      const loading = picker.selectMetadata(repository.id);
      picker.form.branch = "custom-release";
      branches.next(["release", "main"]);
      branches.complete();
      await loading;
      expect(picker.branches()).toEqual(["release", "main"]);
      expect(picker.form.branch).toBe("custom-release");
      expect(picker.form.model_connection).toBe(42);
      await picker.selectMetadata("");
      expect(picker.form.branch).toBeNull();
    });
  }
  it("loads branches for the edited repository and retains the saved branch", async () => {
    // Arrange
    discover.and.returnValue(of(["main", "release"]));
    picker.branches.set(["unrelated"]);
    // Act
    await picker.edit({
      id: "destination",
      team_id: "team",
      name: "Destination",
      model_connection: "s3",
      metadata_connection: repository.id,
      models: { bucket: "models" },
      branch: "release",
    });
    // Assert
    expect(picker.branches()).toEqual(["main", "release"]);
    expect(picker.form.branch).toBe("release");
  });
});
