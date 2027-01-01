import { TestBed } from "@angular/core/testing";
import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { ActivatedRoute, convertToParamMap, provideRouter, Router } from "@angular/router";
import { of } from "rxjs";
import { EngineeringQueueComponent } from "./engineering-queue.component";
import { PreparationDetailComponent } from "./preparation-detail.component";
import { ExperimentPreparationComponent } from "./experiment-preparation.component";
import { Configuration } from "../../api/generated";
import { Overview } from "./preparation-api.service";
import { AuthStore } from "../../shared/auth/auth.store";
import { InstallationService } from "../../shared/installation/installation.service";
import { Instance } from "../instances/instances.data";

const entry: Overview = {
  task: {
    id: "task-1",
    title: "Prepare Iris",
    state: "queued",
    revision: 1,
    assigned_team_id: "team-1",
    submitter_user_id: 4,
    assignee_user_id: null,
    source_snapshot_id: null,
    missing_inputs: ["test_data"],
    blocked_reasons: ["missing_input:test_data"],
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
  source: {
    kind: "s3",
    revision: "v1",
    models: ["iris"],
    snapshot_id: null,
    handoff_id: "handoff-1",
    instance_id: null,
  },
  team_name: "Engineering",
  submitter_name: "Scientist",
  assignee_name: null,
  actions: {
    claim: true,
    release: false,
    request_information: false,
    open_workspace: false,
    select_destination: false,
    read_validation: false,
    submit_validation: false,
  },
  candidates: [],
};
const instance = {
  id: "7",
  name: "Experiment",
  isSelfDeployed: false,
  deploymentRuntime: "external",
  s3: {
    enabled: true,
    bucket: "models",
    prefix: "iris",
    endpoint: "https://s3.test",
    accessKey: "fixture",
    secretConfigured: true,
  },
  repositoryModels: [{ name: "iris", version: "1", state: "READY", reason: "" }],
} as Instance;
const operation = {
  id: "capture-1",
  kind: "experiment.snapshot",
  target: "7",
  state: "pending",
  message: "Queued",
  cancel_requested: false,
  result: {},
};

describe("Engineering preparation workflow", () => {
  let http: HttpTestingController;
  beforeEach(() => {
    sessionStorage.clear();
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        {
          provide: Configuration,
          useValue: new Configuration({ basePath: window.location.origin }),
        },
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: ActivatedRoute,
          useValue: {
            paramMap: of(convertToParamMap({ taskId: "task-1" })),
            snapshot: { queryParamMap: convertToParamMap({}) },
          },
        },
      ],
    });
    http = TestBed.inject(HttpTestingController);
    TestBed.inject(AuthStore).setAuthenticatedUser({
      name: "Engineer",
      email: "engineer@example.test",
      role: "member",
    });
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      capabilities: { development_jobs: true },
      explanation: "Development",
    });
  });
  afterEach(() => http.verify());
  it("offers a retry when the queue fails without calling it empty", async () => {
    // Arrange
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    const queueRequest = (req: { params: { get(key: string): string | null } }) =>
      req.params.get("view") === "all";
    http.expectOne(queueRequest).flush(null, { status: 503, statusText: "Unavailable" });
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const before = host.textContent;
    const reload = Array.from(host.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Reload queue",
    )!;

    // Act
    reload.click();
    http.expectOne(queueRequest).flush([entry]);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(before).not.toContain("No active preparation tasks");
    expect(host.querySelector("[role=alert]")).toBeNull();
    expect(host.querySelector(".task-title-link")?.textContent).toContain("iris");
  });

  it("only lets admins delete from the queue after confirming the named task", async () => {
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http.expectOne((req) => req.params.get("view") === "all").flush([entry]);
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    expect(host.querySelector(".delete-task")).toBeNull();
    TestBed.inject(AuthStore).setAuthenticatedUser({
      name: "Admin",
      email: "admin@example.test",
      role: "admin",
    });
    fixture.detectChanges();
    const remove = {
      click: () => {
        host.querySelector<HTMLButtonElement>(".mat-mdc-menu-trigger")!.click();
        fixture.detectChanges();
        document.querySelector<HTMLButtonElement>(".delete-task")!.click();
      },
    };
    const dialog = host.querySelector<HTMLDialogElement>(".delete-dialog")!;
    const endpoint = "/api/preparation-tasks/task-1/cancel";
    remove.click();
    fixture.detectChanges();
    expect(dialog.open).toBeTrue();
    expect(dialog.textContent).toContain(entry.task.title);
    dialog.querySelector<HTMLButtonElement>("button")!.click();
    expect(dialog.open).toBeFalse();
    http.expectNone(endpoint);
    remove.click();
    fixture.detectChanges();
    dialog.querySelector<HTMLButtonElement>(".confirm-delete")!.click();
    const request = http.expectOne(endpoint);
    expect(request.request.body.expected_revision).toBe(entry.task.revision);
    expect(request.request.body.reason).toBeTruthy();
    expect(fixture.componentInstance.entries().length).toBe(1);
    request.flush({ ...entry.task, state: "cancelled" });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.componentInstance.entries()).toEqual([]);
    expect(host.querySelector(".task-title-link")).toBeNull();
  });
  it("keeps a task visible if deletion fails after a concurrent change", async () => {
    TestBed.inject(AuthStore).setAuthenticatedUser({
      name: "Admin",
      email: "admin@example.test",
      role: "admin",
    });
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http.expectOne((req) => req.params.get("view") === "all").flush([entry]);
    await fixture.whenStable();
    fixture.detectChanges();
    fixture.nativeElement.querySelector(".mat-mdc-menu-trigger").click();
    fixture.detectChanges();
    document.querySelector<HTMLButtonElement>(".delete-task")!.click();
    fixture.nativeElement.querySelector(".confirm-delete").click();
    http
      .expectOne("/api/preparation-tasks/task-1/cancel")
      .flush({ detail: "Preparation task changed" }, { status: 409, statusText: "Conflict" });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector("tbody th").textContent).toContain(entry.task.title);
    expect(fixture.nativeElement.querySelector('[role="alert"]')).not.toBeNull();
  });
  it("shows incomplete tasks and refreshes the winning assignment after a claim conflict", async () => {
    // Arrange
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http.expectOne("/api/preparation-tasks/queue?limit=50&offset=0&view=all").flush([entry]);
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Test data");
    expect(fixture.nativeElement.textContent).toContain("Scientist");
    // Act
    const pending = fixture.componentInstance.claim(entry);
    const claim = http.expectOne("/api/preparation-tasks/task-1/claim");
    expect(claim.request.body).toEqual({ expected_revision: 1 });
    claim.flush({ detail: "Already assigned" }, { status: 409, statusText: "Conflict" });
    await Promise.resolve();
    await Promise.resolve();
    http
      .expectOne("/api/preparation-tasks/queue?limit=50&offset=0&view=all")
      .flush([
        { ...entry, assignee_name: "Other engineer", actions: { ...entry.actions, claim: false } },
      ]);
    await pending;
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).toContain("Other engineer");
    expect(fixture.nativeElement.textContent).toContain("Already assigned");
    expect(fixture.nativeElement.textContent).not.toContain("Assign to me");
  });
  it("links my required test data directly and keeps optional inputs out of warnings", async () => {
    // Arrange
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    const optional = {
      submitted_by_me: true,
      ...entry,
      task: {
        ...entry.task,
        missing_inputs: ["baseline", "evaluation_dataset", "acceptance_criteria"],
        blocked_reasons: [],
      },
      source: { ...entry.source, previous_handoff_id: "old-id", previous_label: "classifier:1" },
      actions: { ...entry.actions, claim: false },
    };

    // Act
    fixture.componentInstance.selectView("submitted");
    http
      .expectOne((req) => req.params.get("view") === "all")
      .flush([
        optional,
        {
          ...optional,
          task: { ...optional.task, id: "task-2" },
          test_data_needed: true,
          actions: { ...optional.actions, add_test_data: true },
        },
      ]);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const rows = fixture.nativeElement.querySelectorAll("tbody tr");
    expect(rows[1].querySelector(".missing")).toBeNull();
    expect(rows[0].textContent).toContain("classifier:1");
    expect(rows[0].textContent).not.toContain("old-id");
    expect(rows[0].textContent).toContain("Test data needed");
    expect(rows[0].querySelector(".row-action a").getAttribute("href")).toBe(
      "/preparation/tasks/task-2?view=submitted&evaluation=1",
    );
  });

  it("confirms a claim even when the task leaves the unassigned view", async () => {
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http.expectOne("/api/preparation-tasks/queue?limit=50&offset=0&view=all").flush([entry]);
    await fixture.whenStable();
    fixture.componentInstance.selectView("unassigned");

    await fixture.whenStable();

    const pending = fixture.componentInstance.claim(entry);
    const task = { ...entry.task, state: "claimed", assignee_user_id: 2, revision: 2 };
    http.expectOne("/api/preparation-tasks/task-1/claim").flush(task);
    await Promise.resolve();
    await Promise.resolve();
    http.expectOne("/api/preparation-tasks/queue?limit=50&offset=0&view=all").flush([
      {
        ...entry,
        task,
        assigned_to_me: true,
        assignee_name: "Engineer",
        actions: { ...entry.actions, claim: false },
      },
    ]);
    await pending;
    fixture.detectChanges();

    expect(fixture.nativeElement.textContent).toContain("Assigned to you · Prepare Iris");
    expect(fixture.nativeElement.textContent).toContain("Open task");
    expect(fixture.nativeElement.textContent).toContain("No unassigned preparation tasks.");

    fixture.componentInstance.selectView("mine");
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector("tbody").textContent).toContain("Engineer");
  });
  it("inspects retained candidates and attempts without presenting task status as deployment status", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    http.expectOne("/api/preparation-tasks/task-1/overview").flush({
      ...entry,
      candidates: [1, 2].map((n) => ({
        installation_id: "dev",
        record_id: `candidate-${n}`,
        models: n === 1 ? [{ name: "smollm", versions: ["1", "3"] }] : [],
        candidate_digest: `digest-${n}`,
        created_at: entry.task.created_at,
      })),
    });
    await Promise.resolve();
    await Promise.resolve();
    http.expectOne("/api/preparation-tasks/task-1/attempts?limit=50&offset=0").flush([
      {
        id: "attempt-1",
        created_at: entry.task.created_at,
        attempt: {
          operation: "conversion",
          tool: "converter",
          origin: { record_id: "convert-1" },
          input_inventory: "input",
          output_inventory: "output",
        },
      },
    ]);
    http.expectOne("/api/preparation-tasks/task-1/events?limit=50&offset=0").flush([]);
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    const text = fixture.nativeElement.textContent;
    expect(text).toMatch(/smollm\s*· Versions\s+1, 3/);
    expect(text).toContain("Saved candidate");
    expect(text).not.toContain("candidate-1");
    expect(text).not.toContain("digest-1");
    expect(text).toContain("conversion");
    expect(text).toContain("Queued");
    expect(text).toContain(
      "These records do not establish production validation or deployment approval.",
    );
    expect(text).not.toContain("Open task workspace");
    fixture.destroy();
  });
  it("keeps the workspace visible and groups secondary engineer actions", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      actions: { ...entry.actions, claim: false, open_workspace: true, release: true },
    });

    // Act
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    const actions = host.querySelector(".assignment details");
    expect(actions?.hasAttribute("open")).toBeFalse();
    expect(actions?.textContent).toContain("Unassign myself");
    expect(actions?.textContent).toContain("Build serving image");
    expect(actions?.textContent).not.toContain("Open task workspace");
    expect(host.querySelector(".task-actions > button")?.textContent).toContain(
      "Open task workspace",
    );
    fixture.destroy();
  });
  it("loads build history without changing task status", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad(entry);
    // Act
    const pending = fixture.componentInstance.loadBuilds();
    http.expectOne("/api/builds?task_id=task-1&limit=50&offset=0").flush([
      {
        id: "build-1",
        operation: { state: "succeeded" },
        attempts: [
          { number: 1, state: "failed", final_digest: null },
          { number: 2, state: "succeeded", final_digest: "sha256:retained" },
        ],
      },
    ]);
    await pending;
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).toContain("Attempt 1: failed");
    expect(fixture.nativeElement.textContent).toContain("Attempt 2: succeeded");
    expect(fixture.componentInstance.entry()?.task.state).toBe("queued");
    fixture.destroy();
  });
  it("does not offer task mutations to a read-only submitter", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    http.expectOne("/api/preparation-tasks/task-1/overview").flush({
      ...entry,
      actions: {
        claim: false,
        release: false,
        request_information: false,
        open_workspace: false,
      },
    });
    await Promise.resolve();
    await Promise.resolve();
    http.expectOne("/api/preparation-tasks/task-1/attempts?limit=50&offset=0").flush([]);
    http.expectOne("/api/preparation-tasks/task-1/events?limit=50&offset=0").flush([]);
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    await fixture.whenStable();
    // Act
    await fixture.componentInstance.action("claim");
    fixture.detectChanges();
    // Assert
    http.expectNone("/api/preparation-tasks/task-1/claim");
    expect(fixture.nativeElement.textContent).not.toContain("Assign to me");
  });
  it("renders repository files with their exact versions and inventory hash", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad(entry);
    fixture.detectChanges();
    http.expectNone("/api/preparation/handoffs/handoff-1");
    const pending = fixture.componentInstance.showAudit("handoff-1");
    http.expectOne("/api/preparation/handoffs/handoff-1").flush({
      request: { source: { kind: "s3_repository" } },
      source_snapshot: { inventory: "sha256:inventory" },
      source: {
        key: "repositories/iris",
        files: [
          {
            key: "repositories/iris/iris/config.pbtxt",
            version_id: "config-v1",
            file: { path: "iris/config.pbtxt", digest: "sha256:config", size: 12 },
          },
          {
            key: "repositories/iris/iris/1/model.onnx",
            version_id: "model-v2",
            file: { path: "iris/1/model.onnx", digest: "sha256:model", size: 42 },
          },
        ],
      },
    });

    // Act
    await pending;
    fixture.detectChanges();

    // Assert
    const text = fixture.nativeElement.textContent;
    for (const expected of [
      "config-v1",
      "model-v2",
      "sha256:inventory",
      "iris/1/model.onnx",
      "sha256:model",
    ]) {
      expect(text).toContain(expected);
    }
  });
  it("loads one page at a time and keeps a vanished source scoped until explicitly cleared", async () => {
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    const page = fixture.componentInstance;
    http
      .expectOne((req) => req.params.get("offset") === "0")
      .flush(
        Array.from({ length: 50 }, (_, i) => ({
          ...entry,
          task: { ...entry.task, id: String(i) },
          source: { ...entry.source, instance_id: 1 },
        })),
      );
    await fixture.whenStable();
    fixture.detectChanges();
    http.expectNone((req) => req.params.get("offset") === "50");
    expect(page.busy()).toBeFalse();
    expect(page.hasMore()).toBeTrue();
    const pending = page.load();
    http.expectOne((req) => req.params.get("offset") === "50").flush([entry]);
    await pending;
    expect(page.entries().length).toBe(51);
    page.source.set("Instance");
    fixture.detectChanges();
    const refresh = page.load(true);
    http.expectOne((req) => req.params.get("offset") === "0").flush([entry]);
    await refresh;
    fixture.detectChanges();
    expect(page.source()).toBe("Instance");
    expect(page.visible()).toEqual([]);
    expect(fixture.nativeElement.querySelector('select[aria-label="Source"]').value).toBe(
      "Instance",
    );
    page.clearFilters();
    expect(page.source()).toBe("");
    expect(page.visible().length).toBe(1);
  });
  it("includes missing test data in the waiting filter before a request is made", async () => {
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http.expectOne((req) => req.params.get("view") === "all").flush([entry]);
    await fixture.whenStable();
    fixture.componentInstance.selectView("waiting");
    expect(fixture.componentInstance.visible().map((row) => row.task.id)).toEqual([entry.task.id]);
  });
  it("searches visible fields and prioritizes test data in the waiting view", async () => {
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    const page = fixture.componentInstance;
    http
      .expectOne((req) => req.params.get("view") === "all")
      .flush([
        {
          ...entry,
          stage: "Check failed",
          assignee_name: "Alex",
          task: { ...entry.task, state: "claimed" },
          source: { ...entry.source, location: "lab/path", model_version: "2" },
          test_data_needed: true,
          actions: { ...entry.actions, add_test_data: true },
        },
      ]);
    await fixture.whenStable();
    page.selectView("waiting");
    fixture.detectChanges();
    for (const term of ["lab/path", "alex", "v2"]) {
      page.search.set(term);
      expect(page.visible().length).toBe(1);
    }
    expect(fixture.nativeElement.querySelector(".row-action").textContent).toContain(
      "Add test data",
    );
    expect(fixture.nativeElement.querySelector(".status").getAttribute("data-state")).toBe(
      "Check failed",
    );
  });
  it("uses the computed stage on detail and does not reopen a visible drawer", async () => {
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({ ...entry, stage: "Ready to publish", can_edit_tests: true });
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".task-status").textContent).toContain(
      "Ready to publish",
    );
    const dialog = fixture.nativeElement.querySelector(".test-drawer") as HTMLDialogElement;
    dialog.showModal();
    const show = spyOn(dialog, "showModal");
    fixture.componentInstance.editTests();
    expect(show).not.toHaveBeenCalled();
    dialog.close();
    // Closing a native dialog can trigger the task's window-focus refresh in Chrome.
    const refreshes = http.match("/api/preparation-tasks/task-1/overview");
    expect(refreshes.length).toBeLessThanOrEqual(1);
    for (const refresh of refreshes) {
      expect(refresh.request.method).toBe("GET");
      refresh.flush(fixture.componentInstance.entry());
    }
    fixture.destroy();
  });
  it("keeps stale releases active and filters current releases by submitter and source", async () => {
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http
      .expectOne((req) => req.params.get("view") === "all")
      .flush([
        { ...entry, last_published_at: "2026-01-01" },
        {
          ...entry,
          task: { ...entry.task, id: "second" },
          current_release_link: "s3://bucket/model",
          submitter_name: "Sarah",
          stage: "Published",
        },
      ]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    expect(page.groups().all.map((e) => e.task.id)).toEqual(["task-1"]);
    page.selectView("published");
    page.filter("SARAH");
    await new Promise((resolve) => setTimeout(resolve, 300));
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Copy release link");
    expect(page.counts()["all"]).toBe(0);
    page.source.set("Instance");
    expect(page.visible()).toEqual([]);
  });
  async function finishDetailLoad(value: Overview) {
    http.expectOne("/api/preparation-tasks/task-1/overview").flush(value);
    await Promise.resolve();
    await Promise.resolve();
    if (
      value.actions.read_validation &&
      (!value.published_release || value.release_current === false)
    )
      http.expectOne("/api/preparation-tasks/task-1/workspace-validation").flush({
        choices: [],
        missing: ["Save a model candidate to this task first."],
        attempts: [],
      });
    http.expectOne("/api/preparation-tasks/task-1/attempts?limit=50&offset=0").flush([]);
    http.expectOne("/api/preparation-tasks/task-1/events?limit=50&offset=0").flush([]);
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
  }
  it("opens Change publish destination in a modal and updates the task only after Use succeeds", async () => {
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      publish_destination: "Old",
      actions: { ...entry.actions, select_destination: true },
    });
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const dialog = host.querySelector<HTMLDialogElement>("dialog.destination-dialog")!;
    expect(dialog.open).toBeFalse();
    Array.from(host.querySelectorAll("button"))
      .find((b) => b.textContent.trim() === "Change publish destination")!
      .click();
    fixture.detectChanges();
    expect(dialog.open).toBeTrue();
    const api = "/api/publish-destinations/tasks/task-1";
    http
      .expectOne((req) => req.url.endsWith(api + "/choices"))
      .flush({
        selected: "old",
        can_manage: false,
        destinations: [
          { id: "old", name: "Old", models: { bucket: "previous" } },
          { id: "new", name: "New", models: { bucket: "next" } },
        ],
      });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(dialog.querySelector(".current h3")?.textContent).toBe("Old");
    dialog.querySelector<HTMLButtonElement>('[aria-label="Use New"]')!.click();
    const selection = () => http.expectOne((req) => req.url.endsWith(api + "/selection"));
    selection().flush({ detail: "Unavailable" }, { status: 409, statusText: "Conflict" });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(dialog.querySelector(".current h3")?.textContent).toBe("Old");
    expect(dialog.querySelector('[role="alert"]')).not.toBeNull();
    dialog.querySelector<HTMLButtonElement>('[aria-label="Use New"]')!.click();
    const request = selection();
    expect(request.request.body).toEqual({ destination_id: "new" });
    expect(host.querySelector(".destination-pill")?.textContent).toContain("Old");
    request.flush({
      model_location: "s3://next/models",
      metadata_location: "Git",
      startup_args: [],
    });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(host.querySelector(".destination-pill")?.textContent).toContain("New");
    expect(dialog.querySelector(".current h3")?.textContent).toBe("New");
    dialog.close();
    // Native dialogs can trigger the task's window-focus refresh in Chrome.
    for (const refresh of http.match("/api/preparation-tasks/task-1/overview")) {
      refresh.flush(fixture.componentInstance.entry());
    }
    fixture.destroy();
  });
  it("labels training comparisons with the same metric names as Production", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    const training = {
      experiment_id: "1",
      run_id: "now",
      accuracy: "0.9474",
      metric: "val_accuracy",
    };
    await finishDetailLoad({
      ...entry,
      source: {
        ...entry.source,
        mlflow_model: "models:/m-1",
        training,
        previous_training: {
          ...training,
          run_id: "previous",
          metric: "test_accuracy",
          accuracy: 0,
        },
      },
    });

    // Act
    fixture.detectChanges();

    // Assert
    const text = fixture.nativeElement.querySelector(".source-meta details").textContent;
    expect(text).toContain("Validation accuracy 94.74%");
    expect(text).toContain("Test accuracy 0%");
  });

  const verifiedInputs = {
    model_files: [{ path: "classifier/2/model.py", size: 543 }],
    dataset: { path: "evaluation/input.json", size: 52 },
    baseline: { path: "evaluation/baseline.json", size: 52 },
    acceptance_criteria: "accuracy >= 0.9",
    manual_review: false,
    identical_files: false,
    test_inputs_provided: true,
  };

  it("warns about matching files without marking model validation as passed", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      handoff_inputs: { ...verifiedInputs, identical_files: true },
      task: { ...entry.task, missing_inputs: [], blocked_reasons: [] },
    });
    // Act
    fixture.detectChanges();
    // Assert
    const page: HTMLElement = fixture.nativeElement;
    expect(page.textContent).toContain("Identical test files");
    expect(page.textContent).toContain("evaluation/input.json");
    expect(page.textContent).toContain("evaluation/baseline.json");
    expect(page.textContent).toContain("52 bytes");
    expect(page.textContent).toContain("accuracy >= 0.9");
    expect(page.textContent).toContain("Inputs provided");
    const validation = Array.from(page.querySelectorAll(".release-steps li")).find((node) =>
      node.textContent?.includes("Validation"),
    );
    expect(validation?.getAttribute("data-status")).toBe("Pending");
  });

  it("warns about invalid saved criteria while preserving the original text", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      handoff_inputs: {
        ...verifiedInputs,
        acceptance_criteria: "looks fine",
        invalid_criteria: true,
      },
    });
    // Act
    fixture.detectChanges();
    // Assert
    const page: HTMLElement = fixture.nativeElement;
    expect(page.textContent).toContain("looks fine");
    expect(page.textContent).toContain("Invalid acceptance criteria");
    expect(page.textContent).toContain("accuracy >= 0.95");
  });

  it("explains assignment restrictions when the workspace has its inputs", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      handoff_inputs: verifiedInputs,
      workspace_state: "created",
      assignee_name: "Alex",
      task: {
        ...entry.task,
        state: "claimed",
        assignee_user_id: 2,
        missing_inputs: [],
        blocked_reasons: [],
      },
      actions: {
        ...entry.actions,
        claim: false,
        release: true,
        workspace_blocked_reason:
          "This task is assigned to Alex. Only the assigned engineer can open this workspace.",
      },
    });
    // Act
    fixture.detectChanges();
    // Assert
    const page: HTMLElement = fixture.nativeElement;
    const notice = page.querySelector("#workspace-blocked-reason");
    expect(notice?.querySelector("strong")?.textContent).toBe("Workspace access restricted");
    expect(notice?.textContent).toContain("This task is assigned to Alex.");
    expect(notice?.textContent).toContain("Only the assigned engineer can open this workspace.");
    expect(
      page.querySelector<HTMLButtonElement>('[aria-describedby="workspace-blocked-reason"]')
        ?.disabled,
    ).toBeTrue();
    expect(page.textContent).not.toContain("required inputs");
    expect(page.textContent).not.toContain("Identical test files");
    expect(page.textContent).not.toContain("Right-click");
  });

  it("explains why engineer review has no expected results file", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      handoff_inputs: {
        ...verifiedInputs,
        manual_review: true,
        baseline: null,
        acceptance_criteria: "human-review == 1",
      },
      task: { ...entry.task, missing_inputs: [], blocked_reasons: [] },
    });
    // Act
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).toContain("Not required for engineer review");
    expect(fixture.nativeElement.textContent).toContain("Inputs provided");
  });

  it("shows that a handoff without test inputs is waiting for its submitter", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      validation_required: true,
      task: {
        ...entry.task,
        missing_inputs: ["evaluation_dataset", "baseline", "acceptance_criteria"],
        blocked_reasons: [],
      },
      actions: { ...entry.actions, request_information: true },
      versioning_required: false,
      handoff_inputs: {
        ...verifiedInputs,
        dataset: null,
        baseline: null,
        acceptance_criteria: null,
        test_inputs_provided: false,
      },
    });

    // Act
    fixture.detectChanges();
    const status = fixture.nativeElement.querySelector(".release-status") as HTMLElement;

    // Assert
    expect(status.textContent).toContain("1 of 8 complete");
    expect(status.textContent).toContain("must add test data before publication");
    expect(status.textContent).toContain("Preparation can continue");
    expect(status.textContent).toContain("Request test data");
    expect(fixture.nativeElement.textContent).toContain("S3 input versioning");
    fixture.destroy();
  });
  it("keeps a pending test data request disabled after a reload", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      validation_required: true,
      test_data_requested: true,
      test_data_needed: true,
      task: { ...entry.task, missing_inputs: ["evaluation_dataset"], blocked_reasons: [] },
      actions: { ...entry.actions, request_information: true, add_test_data: false },
      handoff_inputs: {
        ...verifiedInputs,
        dataset: null,
        baseline: null,
        acceptance_criteria: null,
        test_inputs_provided: false,
      },
    });

    // Act
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    const buttons = Array.from(host.querySelectorAll<HTMLButtonElement>(".release-status button"));
    expect(
      buttons.find((button) => button.textContent?.includes("Test data requested"))?.disabled,
    ).toBeTrue();
    fixture.destroy();
  });
  it("shows that an engineer can claim a handoff with complete test inputs", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      validation_required: true,
      task: { ...entry.task, missing_inputs: [], blocked_reasons: [] },
    });

    // Act
    fixture.detectChanges();
    const status = fixture.nativeElement.querySelector(".release-status") as HTMLElement;

    // Assert
    expect(status.textContent).toContain("2 of 8 complete");
    expect(status.textContent).toContain("Assign this task to yourself");
    fixture.destroy();
  });
  it("refreshes the release progress when another tab deletes this task's workspace", async () => {
    const channel = { onmessage: null as ((event: MessageEvent) => void) | null, close: () => {} };
    spyOn(window, "BroadcastChannel").and.returnValue(channel as BroadcastChannel);
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    const task = { ...entry, workspace_state: "created" as const };
    await finishDetailLoad(task);
    const url = "/api/preparation-tasks/task-1/overview";
    channel.onmessage!(new MessageEvent("message", { data: "other-task" }));
    http.expectNone(url);
    channel.onmessage!(new MessageEvent("message", { data: "task-1" }));
    http.expectOne(url).flush({ ...task, workspace_state: "deleted" });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('li[data-status="Deleted"]').textContent).toContain(
      "Task workspace",
    );
    fixture.destroy();
  });
  it("shows a pending engineer review to a submitter without validation access", async () => {
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    const item = { ...entry, last_test_state: "awaiting_review" };
    await finishDetailLoad(item);
    const progress = fixture.componentInstance.releaseProgress(item);
    expect(progress.steps.find((step) => step.label === "Validation")?.status).toBe(
      "Awaiting review",
    );
    fixture.destroy();
  });
  async function untestedDetail(overrides: Partial<Overview> = {}) {
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    const task = {
      ...entry,
      task: { ...entry.task, state: "claimed", assignee_user_id: 2 },
      publish_destination: "Dev",
      workspace_state: "created" as const,
      candidates: [
        {
          record_id: "iris",
          installation_id: "dev",
          candidate_digest: "digest",
          created_at: "2026-01-01T00:00:00Z",
        },
      ],
      actions: { ...entry.actions, read_validation: true },
    };
    await finishDetailLoad({ ...task, ...overrides });
    const component = fixture.componentInstance;
    component.validation.set({
      validationRequired: false,
      choices: [],
      attempts: [],
      missing: [],
      untestedChoices: [{ identity: "iris" }],
    });
    return fixture;
  }
  it("shows the pending publication to an engineer with workspace access", async () => {
    // Arrange
    const fixture = await untestedDetail({
      actions: { ...entry.actions, claim: false, open_workspace: true },
    });

    // Act
    fixture.detectChanges();
    const status = fixture.nativeElement.querySelector(".release-status") as HTMLElement;

    // Assert
    expect(status.textContent).toContain("5 of 6 complete");
    expect(status.textContent).toContain("Choose Publish model");
    expect(status.querySelectorAll("li").length).toBe(6);
    fixture.destroy();
  });
  it("shows a deleted workspace before publication", async () => {
    // Arrange
    const fixture = await untestedDetail({ workspace_state: "deleted" });

    // Act
    fixture.detectChanges();
    const status = fixture.nativeElement.querySelector(".release-status") as HTMLElement;

    // Assert
    expect(status.textContent).toContain("4 of 6 complete");
    expect(status.querySelector('li[data-status="Deleted"]')?.textContent).toContain(
      "Task workspace",
    );
    fixture.destroy();
  });
  it("shows the release link after publication", async () => {
    // Arrange
    const fixture = await untestedDetail({
      workspace_state: "deleted",
      published_release: {
        release_link: "s3://dev/releases/iris.json",
        destination: "Dev",
        validation: "not_tested",
      },
    });

    // Act
    fixture.detectChanges();
    const status = fixture.nativeElement.querySelector(".release-status") as HTMLElement;

    // Assert
    expect(status.textContent).toContain("6 of 6 complete");
    expect(status.textContent).toContain("Not tested");
    expect(status.textContent).toContain("Share the release link with the production team.");
    expect(status.querySelector(".release-link > button")?.textContent).toContain(
      "Copy release link",
    );
    const link = status.querySelector(".release-link details") as HTMLDetailsElement;
    expect(link.open).toBeFalse();
    link.querySelector("summary")!.click();
    expect(link.open).toBeTrue();
    expect(link.textContent).toContain("s3://dev/releases/iris.json");
    fixture.destroy();
  });
  for (const state of ["cancelled", "awaiting_information"] as const) {
    it(`keeps validation reports readable without offering submission when ${state}`, async () => {
      const fixture = TestBed.createComponent(PreparationDetailComponent);
      await finishDetailLoad({
        ...entry,
        task: { ...entry.task, state },
        actions: {
          ...entry.actions,
          request_information: state === "awaiting_information",
          read_validation: true,
        },
      });
      const refresh = fixture.componentInstance.checkValidation();
      http.expectOne("/api/preparation-tasks/task-1/workspace-validation").flush({
        missing: [],
        choices: [
          {
            identity: "selected",
            label: "CPU",
            candidateDigest: "sha256:candidate",
            passingAttempt: "old-run",
            manifest: { startup: { models: [] }, dataset: {}, expectedOutputs: {}, criteria: [] },
          },
        ],
        attempts: [{ id: "old-run", state: "succeeded", result: { report: { status: "passed" } } }],
      });
      await refresh;
      fixture.detectChanges();
      const page = fixture.nativeElement as HTMLElement;
      expect(page.textContent).toContain("Open passing report");
      expect(page.textContent).toContain("passed");
      expect(
        Array.from(page.querySelectorAll("button")).some(
          (button) => button.textContent?.trim() === "Validate model",
        ),
      ).toBeFalse();
      fixture.destroy();
    });
  }
  for (const required of [true, false]) {
    it("publishes the selected pair with validation required = " + required, async () => {
      const fixture = TestBed.createComponent(PreparationDetailComponent);
      const models = [
        { name: "iris", versions: ["1"] },
        { name: "other", versions: ["3"] },
      ];
      await finishDetailLoad({
        ...entry,
        task: { ...entry.task, assignee_user_id: 4, missing_inputs: [], state: "claimed" },
        source: { ...entry.source, models: ["iris", "other"] },
        candidates: [
          {
            installation_id: "one",
            record_id: "one",
            candidate_digest: "saved",
            created_at: entry.task.created_at,
            models,
          },
        ],
        publish_destination: "Production",
        validation_required: required,
        actions: {
          ...entry.actions,
          read_validation: true,
          submit_validation: true,
          select_destination: true,
        },
      });
      const url = "/api/preparation-tasks/task-1/workspace-validation";
      const choice = {
        identity: "pair",
        label: "test",
        candidateDigest: "saved",
        manifest: { startup: { models }, dataset: {}, expectedOutputs: {}, criteria: [] },
      };
      void fixture.componentInstance.checkValidation();
      http.expectOne(url).flush({
        validationRequired: required,
        choices: required ? [choice] : [],
        attempts: [],
        missing: [],
        untestedChoices: required ? [] : [{ identity: "pair", models }],
      });
      await fixture.whenStable();
      fixture.detectChanges();
      const button = (name: string) =>
        Array.from<HTMLButtonElement>(fixture.nativeElement.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === name,
        );
      if (required) {
        expect(button("Publish to Production")).toBeUndefined();
        button("Test together")!.click();
        const test = http.expectOne(url);
        expect(test.request.body.identity).toBe("pair");
        test.flush({ id: "run", state: "pending" });
        await fixture.whenStable();
        http.expectOne(url).flush({
          choices: [{ ...choice, passingAttempt: "run" }],
          attempts: [
            {
              id: "run",
              state: "succeeded",
              result: { manifestDigest: "pair", envelope: { validUntil: "2099-01-01" } },
            },
          ],
          missing: [],
        });
        await fixture.whenStable();
        fixture.detectChanges();
      }
      button(required ? "Publish to Production" : "Publish without testing")!.click();
      const base = "/api/publish-destinations/tasks/task-1/";
      http
        .expectOne(base + "choices")
        .flush({ selected: "dest", destinations: [{ id: "dest", name: "Production" }] });
      await fixture.whenStable();
      http.expectOne(base + "preview/dest").flush({ destination_revision: "current" });
      await fixture.whenStable();
      const publish = http.expectOne(base + "publish");
      expect(publish.request.body).toEqual({
        identity: "pair",
        attempt: required ? "run" : null,
        destination_revision: "current",
        transfer_from_candidate: true,
      });
      publish.flush({
        release_link: "s3://release",
        destination: "Production",
        validation: required ? "run" : "not_tested",
      });
      await fixture.whenStable();
      fixture.detectChanges();
      expect(button("Copy release link")).toBeDefined();
      fixture.destroy();
    });
  }

  const validationUrl = "/api/preparation-tasks/task-1/workspace-validation";
  const validationChoice = {
    identity: "test-selection",
    label: "CPU correctness",
    candidateDigest: "sha256:candidate",
    passingAttempt: null,
    manifest: {
      image: "runtime@digest",
      dataset: { uri: "inputs" },
      expectedOutputs: { uri: "expected" },
      criteria: [{ metric: "accuracy", unit: "ratio", operator: "gte", threshold: "0.95" }],
      startup: { models: [{ name: "iris", versions: ["7"] }] },
    },
  };
  const validationState = { choices: [validationChoice], attempts: [], missing: [] };

  it("recovers a submitted run after the follow-up validation request fails", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      actions: { ...entry.actions, read_validation: true, submit_validation: true },
    });
    const page = fixture.componentInstance;
    const load = page.checkValidation();
    http.expectOne(validationUrl).flush(validationState);
    await load;
    const submit = page.checkValidation(true);
    http.expectOne({ method: "POST", url: validationUrl }).flush({ id: "run-7", state: "pending" });
    await Promise.resolve();
    http.expectOne({ method: "GET", url: validationUrl }).flush(null, {
      status: 503,
      statusText: "Unavailable",
    });
    await submit;
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const notice = host.textContent;
    const runButton = Array.from(host.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Validate model",
    );
    const blocked = runButton?.disabled;
    const refresh = Array.from(host.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Refresh validation",
    )!;

    // Act
    await page.checkValidation(true);
    refresh.click();
    http.expectOne({ method: "GET", url: validationUrl }).flush({
      ...validationState,
      attempts: [
        {
          id: "run-7",
          state: "failed",
          result: {
            manifestDigest: validationChoice.identity,
            report: {
              metrics: [
                { criterion: validationChoice.manifest.criteria[0], value: "0.91", passed: false },
              ],
            },
          },
        },
      ],
    });
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    http.expectNone({ method: "POST", url: validationUrl });
    expect(notice).toContain("Validation submitted");
    expect(blocked).toBeTrue();
    expect(page.submittedRun()).toBe("");
    expect(page.validationStale()).toBeFalse();
    expect(host.querySelector(".attempt-disclosure summary")?.textContent).toContain("Failed");
    const metrics = host.querySelector(".validation-metrics")?.textContent;
    expect(metrics).toContain("91%");
    expect(metrics).toMatch(/Required ≥\s+95%/);
    expect(runButton?.disabled).toBeFalse();
  });

  it("does not submit validation when the server only grants read access", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({ ...entry, actions: { ...entry.actions, read_validation: true } });
    const page = fixture.componentInstance;
    const load = page.checkValidation();
    http.expectOne(validationUrl).flush(validationState);
    await load;

    // Act
    await page.checkValidation(true);
    fixture.detectChanges();

    // Assert
    http.expectNone(validationUrl);
    expect(page.selectedChoice?.identity).toBe(validationChoice.identity);
    expect(fixture.nativeElement.textContent).not.toContain("Validate model");
  });

  it("clears retained validation evidence if the server withdraws read access", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({ ...entry, actions: { ...entry.actions, read_validation: true } });
    const page = fixture.componentInstance;
    page.validation.set(validationState);

    // Act
    const refresh = page.checkValidation();
    http.expectOne(validationUrl).flush(null, { status: 403, statusText: "Forbidden" });
    await refresh;
    fixture.detectChanges();

    // Assert
    expect(page.validation()).toBeNull();
    expect(page.canRunValidation).toBeFalse();
    expect(fixture.nativeElement.querySelector(".validation-summary")).toBeNull();
  });

  it("starts validation from the task and displays the retained attempt", async () => {
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      actions: { ...entry.actions, read_validation: true, submit_validation: true },
    });
    const url = "/api/preparation-tasks/task-1/workspace-validation";
    const choice = {
      identity: "test-selection",
      label: "CPU correctness",
      candidateDigest: "sha256:candidate",
      manifest: {
        image: "runtime@digest",
        dataset: { uri: "inputs" },
        expectedOutputs: { uri: "expected" },
        criteria: [{ metric: "accuracy", unit: "ratio", operator: "gte", threshold: 0.95 }],
        startup: { models: [{ name: "iris", versions: ["7"] }] },
      },
    };
    const state = { choices: [choice], attempts: [], missing: [] };
    const refresh = fixture.componentInstance.checkValidation();
    http.expectOne(url).flush(state);
    await refresh;
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Triton versions 7");
    expect(fixture.nativeElement.textContent).not.toContain("Choose a model and test");
    const setup = fixture.nativeElement.querySelector(".validation-inputs");
    expect(setup.textContent).toContain("Dataset");
    expect(setup.textContent).toContain("inputs");
    expect(setup.textContent).toContain("Expected results");
    expect(setup.textContent).toContain("expected");
    expect(setup.textContent).toContain("Accuracy ≥ 95%");
    expect(fixture.nativeElement.querySelector(".validation-summary details").open).toBeFalse();
    const buttons: HTMLButtonElement[] = Array.from(
      fixture.nativeElement.querySelectorAll("button"),
    );
    buttons.find((button) => button.textContent?.trim() === "Validate model")!.click();
    const submission = http.expectOne(url);
    expect(submission.request.body).toEqual({ identity: choice.identity });
    expect(submission.request.headers.has("Idempotency-Key")).toBeTrue();
    submission.flush({ id: "run-7", state: "pending" });
    await Promise.resolve();
    await Promise.resolve();
    http.expectOne(url).flush({
      ...state,
      attempts: [
        {
          id: "run-7",
          state: "failed",
          result: { manifestDigest: choice.identity },
          message: "Wrong prediction",
        },
      ],
    });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Wrong prediction");
    expect(fixture.nativeElement.querySelector('li[data-status="Failed"]').textContent).toContain(
      "Validation",
    );
    fixture.destroy();
  });
  const reviewChoice = {
    ...validationChoice,
    label: "Engineer review",
    reviewAttempt: "run",
    canReview: true,
    manifest: {
      ...validationChoice.manifest,
      expectedOutputs: { uri: "builtin/engineer-review" },
      startup: { models: [{ name: "qwen2.5-instruct", versions: ["1"] }] },
    },
  };
  const reviewRun = {
    id: "run",
    state: "succeeded",
    result: {
      outcome: "awaiting_review",
      manifestDigest: reviewChoice.identity,
      reviewExamples: [
        {
          input: { prompt: ["How do I reset my password?"] },
          answer: { text: "Select Forgot password and follow the reset link." },
        },
        {
          input: { prompt: ["I’m locked out. Can I recover my account?"] },
          answer: { text: "Open the sign-in page and request a password reset email." },
        },
        {
          input: { prompt: ["What if I no longer have access to my email?"] },
          answer: {
            text: "Contact your administrator to verify your identity and restore access.",
          },
        },
      ],
      report: { engineerReview: { responseDigest: "response" } },
    },
  };

  async function loadReview(canReview: boolean, examples = reviewRun.result.reviewExamples) {
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      actions: { ...entry.actions, read_validation: true, submit_validation: canReview },
    });
    const refresh = fixture.componentInstance.checkValidation();
    http.expectOne(validationUrl).flush({
      choices: [{ ...reviewChoice, canReview }],
      attempts: [{ ...reviewRun, result: { ...reviewRun.result, reviewExamples: examples } }],
      missing: [],
    });
    await refresh;
    fixture.detectChanges();
    return fixture;
  }

  function selectCase(host: HTMLElement, index: number) {
    const select = host.querySelector<HTMLSelectElement>(".case-nav select")!;
    select.selectedIndex = index;
    select.dispatchEvent(new Event("change"));
  }

  function verdict(host: HTMLElement, passed: boolean, comment = "") {
    host.querySelectorAll<HTMLInputElement>(".verdict input")[passed ? 0 : 1].click();
    const note = host.querySelector<HTMLTextAreaElement>(".comment textarea")!;
    note.value = comment;
    note.dispatchEvent(new Event("input"));
  }

  for (const [decision, passed] of [
    ["Accept run", true],
    ["Reject run", false],
  ] as const) {
    it(`records “${decision}” for a run with varied LLM answers`, async () => {
      // Arrange
      const fixture = await loadReview(true);
      const host = fixture.nativeElement as HTMLElement;
      const button = host.querySelector<HTMLButtonElement>(".answer-review footer button")!;
      const comment = passed ? "Equivalent wording" : "Missing recovery step";

      // Act
      verdict(host, true);
      selectCase(host, 1);
      fixture.detectChanges();
      const second = host.querySelector(".answers")?.textContent;
      verdict(host, passed, comment);
      selectCase(host, 2);
      fixture.detectChanges();
      const third = host.querySelector(".answers")?.textContent;
      verdict(host, true);
      fixture.detectChanges();
      expect(button.textContent?.trim()).toBe(decision);
      button.click();
      button.click();
      const request = http.expectOne({
        method: "POST",
        url: window.location.origin + validationUrl + "/run/review",
      });
      request.flush({});
      await Promise.resolve();
      await Promise.resolve();
      http.expectOne(validationUrl).flush({ choices: [], attempts: [], missing: [] });
      await fixture.whenStable();

      // Assert
      expect(second).toContain("request a password reset email");
      expect(third).toContain("Contact your administrator");
      expect(request.request.body).toEqual({
        identity: reviewChoice.identity,
        response_digest: "response",
        passed,
        answers: [
          { passed: true, comment: "" },
          { passed, comment },
          { passed: true, comment: "" },
        ],
      });
    });
  }

  it("keeps the active review visible and supporting records collapsed on open task", async () => {
    // Arrange
    const fixture = await loadReview(true);
    const host = fixture.nativeElement as HTMLElement;

    // Act
    const title = host.querySelector(".release-heading h2");
    const history = host.querySelector<HTMLDetailsElement>(".task-body > .history")!;
    const source = host.querySelector<HTMLDetailsElement>(".model-source")!;

    // Assert
    expect(title?.textContent?.trim()).toBe("Review model answers");
    expect(host.querySelector(".answer-review")?.closest("details")).toBeNull();
    expect(host.querySelector(".latest-run")).toBeNull();
    expect(host.querySelector(".milestones")).toBeNull();
    expect(host.querySelector(".validation-inputs")?.closest("details")?.open).toBeFalse();
    expect(source.open).toBeFalse();
    expect(history.open).toBeFalse();
    expect(history.textContent).toContain("Build history");
    expect(history.textContent).toContain("Task history");
  });

  it("leads with a failed run and keeps the selected test configuration accessible", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      actions: { ...entry.actions, read_validation: true, submit_validation: true },
    });
    const refresh = fixture.componentInstance.checkValidation();
    http.expectOne(validationUrl).flush({
      ...validationState,
      attempts: [
        {
          id: "failed-run",
          state: "failed",
          message: "Unexpected answer",
          result: { manifestDigest: validationChoice.identity },
        },
      ],
    });
    await refresh;
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const run = host.querySelector(".latest-run")!;
    const setup = host.querySelector<HTMLDetailsElement>(".validation-summary details")!;

    // Act
    const collapsed = !setup.open;
    setup.querySelector("summary")!.click();

    // Assert
    expect(run.textContent).toContain("Unexpected answer");
    expect(run.compareDocumentPosition(setup) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(collapsed).toBeTrue();
    expect(setup.open).toBeTrue();
    expect(setup.querySelector(".validation-inputs")?.textContent).toContain("Dataset");
  });

  it("blocks partial decisions and requires a reason for a rejected answer", async () => {
    // Arrange
    const fixture = await loadReview(true);
    const host = fixture.nativeElement as HTMLElement;

    // Act
    verdict(host, false, "  ");
    fixture.detectChanges();
    await fixture.componentInstance.decideReview([{ passed: true, comment: "" }]);

    // Assert
    expect(host.querySelector(".answer-review footer button")?.hasAttribute("disabled")).toBeTrue();
    expect(host.textContent).toContain("0 of 3 reviewed");
    expect(host.textContent).toContain("Reason for rejection");
    http.expectNone(window.location.origin + validationUrl + "/run/review");
  });

  it("preserves drafts after a failed save and clears them for new answers", async () => {
    // Arrange
    const fixture = await loadReview(true);
    const host = fixture.nativeElement as HTMLElement;
    for (const i of [0, 1, 2]) {
      selectCase(host, i);
      fixture.detectChanges();
      verdict(host, true, "Reviewed " + i);
    }
    fixture.detectChanges();
    const button = host.querySelector<HTMLButtonElement>(".answer-review footer button")!;

    // Act
    button.click();
    http
      .expectOne(window.location.origin + validationUrl + "/run/review")
      .flush({}, { status: 503, statusText: "Unavailable" });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(button.disabled).toBeTrue();
    const refresh = fixture.componentInstance.checkValidation();
    http
      .expectOne(validationUrl)
      .flush({ choices: [reviewChoice], attempts: [reviewRun], missing: [] });
    await refresh;
    fixture.detectChanges();

    // Assert
    expect(button.disabled).toBeFalse();
    expect(host.querySelector<HTMLTextAreaElement>(".comment textarea")?.value).toBe("Reviewed 2");
    const updated = {
      ...reviewRun,
      result: { ...reviewRun.result, report: { engineerReview: { responseDigest: "updated" } } },
    };
    const reload = fixture.componentInstance.checkValidation();
    http
      .expectOne(validationUrl)
      .flush({ choices: [reviewChoice], attempts: [updated], missing: [] });
    await reload;
    fixture.detectChanges();
    expect(host.textContent).toContain("0 of 3 reviewed");
    expect(host.querySelector<HTMLTextAreaElement>(".comment textarea")?.value).toBe("");
  });

  it("compares only earlier answers from the same manifest and input", async () => {
    // Arrange
    const fixture = await loadReview(true);
    const prior = {
      ...reviewRun,
      id: "prior",
      created_at: "2026-01-01",
      result: {
        ...reviewRun.result,
        reviewExamples: [
          {
            input: reviewRun.result.reviewExamples[0].input,
            answer: { text: "Previous response" },
          },
          { input: { prompt: ["Different question"] }, answer: { text: "Unrelated response" } },
        ],
      },
    };
    const other = {
      ...prior,
      id: "other",
      created_at: "2026-01-02",
      result: {
        ...prior.result,
        manifestDigest: "other",
        reviewExamples: [
          { input: reviewRun.result.reviewExamples[0].input, answer: { text: "Wrong model" } },
        ],
      },
    };
    const host = fixture.nativeElement as HTMLElement;

    // Act
    const refresh = fixture.componentInstance.checkValidation();
    http.expectOne(validationUrl).flush({
      choices: [reviewChoice],
      attempts: [prior, other, { ...reviewRun, created_at: "2026-01-03" }],
      missing: [],
    });
    await refresh;
    fixture.detectChanges();

    // Assert
    expect(host.querySelector(".answers")?.textContent).toContain("Previous response");
    selectCase(host, 1);
    fixture.detectChanges();
    expect(host.querySelector(".answers")?.textContent).not.toContain("Previous answer");
  });

  it("lets a read-only reviewer inspect answers without recording a decision", async () => {
    // Arrange
    const fixture = await loadReview(false);

    // Act
    await fixture.componentInstance.decideReview(
      reviewRun.result.reviewExamples.map(() => ({ passed: true, comment: "" })),
    );
    selectCase(fixture.nativeElement, 2);
    fixture.detectChanges();

    // Assert
    const review = fixture.nativeElement.querySelector(".answer-review");
    expect(review.textContent).toContain("Contact your administrator");
    expect(review.querySelector("input,textarea,footer button")).toBeNull();
    http.expectNone(window.location.origin + validationUrl + "/run/review");
  });

  it("blocks a decision when the captured examples are unavailable", async () => {
    // Arrange
    const fixture = await loadReview(true, []);

    // Act
    await fixture.componentInstance.decideReview([]);

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Review examples are unavailable");
    expect(fixture.nativeElement.querySelector(".answer-review")).toBeNull();
    http.expectNone(window.location.origin + validationUrl + "/run/review");
  });

  it("restores queue view and filters from URL query parameters and clears them back to the URL", async () => {
    // Arrange
    const route = TestBed.inject(ActivatedRoute) as unknown as {
      snapshot: { queryParamMap: ReturnType<typeof convertToParamMap> };
    };
    route.snapshot.queryParamMap = convertToParamMap({
      view: "waiting",
      q: "Iris",
      breaking: "1",
    });
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    const breakingEntry: Overview = {
      ...entry,
      source: { ...entry.source, breaking_api_change: true },
      test_data_needed: true,
    };

    // Act
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http
      .expectOne("/api/preparation-tasks/queue?limit=50&offset=0&view=all")
      .flush([breakingEntry]);
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const searchBox = host.querySelector<HTMLInputElement>('input[name="taskSearch"]')!;
    const activeTab = host.querySelector<HTMLButtonElement>('.view-tab[aria-pressed="true"]')!;
    const initialView = fixture.componentInstance.view();
    const initialValue = searchBox.value;
    fixture.componentInstance.clearFilters();
    fixture.detectChanges();

    // Assert
    expect(initialView).toBe("waiting");
    expect(activeTab.textContent).toContain("Waiting on data (1)");
    expect(initialValue).toBe("Iris");
    expect(searchBox.value).toBe("");
    expect(navigate).toHaveBeenCalledWith(
      [],
      jasmine.objectContaining({
        queryParams: { view: "waiting", q: null, source: null, breaking: null },
        replaceUrl: true,
      }),
    );
    route.snapshot.queryParamMap = convertToParamMap({});
    fixture.destroy();
  });

  it("preserves queue filters on task links and the return breadcrumb without reopening the test editor", async () => {
    // Arrange
    const snapshot = TestBed.inject(ActivatedRoute).snapshot;
    const filters = { view: "all", q: "Iris", source: "Instance", breaking: "1" };
    const query = new URLSearchParams(filters).toString();
    Object.assign(snapshot, { queryParamMap: convertToParamMap(filters) });
    const queue = TestBed.createComponent(EngineeringQueueComponent);
    http
      .expectOne((req) => req.params.get("view") === "all")
      .flush([
        {
          ...entry,
          source: { ...entry.source, instance_id: 1, breaking_api_change: true },
          actions: { ...entry.actions, claim: false },
        },
      ]);
    await queue.whenStable();
    queue.detectChanges();

    // Act
    const links = (queue.nativeElement as HTMLElement).querySelectorAll<HTMLAnchorElement>(
      "tbody a[href*='/preparation/tasks/']",
    );
    Object.assign(snapshot, { queryParamMap: convertToParamMap({ ...filters, evaluation: "1" }) });
    const task = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad(entry);
    task.detectChanges();

    // Assert
    expect(links.length).toBe(2);
    for (const link of links) expect(link.search).toBe("?" + query);
    expect(task.nativeElement.querySelector(".page-breadcrumbs a").getAttribute("href")).toBe(
      "/preparation?" + query,
    );
    queue.destroy();
    task.destroy();
  });

  it("keeps a linked source selected until matching tasks arrive on a later page", async () => {
    // Arrange
    Object.assign(TestBed.inject(ActivatedRoute).snapshot, {
      queryParamMap: convertToParamMap({ view: "all", source: "Instance" }),
    });
    const fixture = TestBed.createComponent(EngineeringQueueComponent);
    http
      .expectOne((req) => req.params.get("offset") === "0")
      .flush(
        Array.from({ length: 50 }, (_, i) => ({
          ...entry,
          task: { ...entry.task, id: String(i) },
        })),
      );
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    const firstPage = fixture.componentInstance.visible();
    const source = host.querySelector<HTMLSelectElement>('select[aria-label="Source"]')!.value;

    // Act
    host.querySelector<HTMLButtonElement>(".queue-footer button")!.click();
    http
      .expectOne((req) => req.params.get("offset") === "50")
      .flush([{ ...entry, source: { ...entry.source, instance_id: 7 } }]);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(firstPage).toEqual([]);
    expect(source).toBe("Instance");
    expect(fixture.componentInstance.visible().map((row) => row.task.id)).toEqual(["task-1"]);
  });

  it("keeps decisions, rejection reasons and the selected test when a switch is cancelled", async () => {
    // Arrange
    const fixture = await loadReview(true);
    const page = fixture.componentInstance;
    const host = fixture.nativeElement as HTMLElement;
    const confirm = spyOn(window, "confirm").and.returnValue(false);
    const refresh = page.checkValidation();
    http.expectOne(validationUrl).flush({
      choices: [reviewChoice, { ...validationChoice, identity: "other" }],
      attempts: [reviewRun],
      missing: [],
    });
    await refresh;
    fixture.detectChanges();
    verdict(host, true);
    selectCase(host, 1);
    fixture.detectChanges();
    verdict(host, false, "Missing step");
    fixture.detectChanges();
    const picker = host.querySelector<HTMLSelectElement>(".validation-picker select")!;

    // Act
    picker.selectedIndex = 1;
    picker.dispatchEvent(new Event("change"));
    fixture.detectChanges();

    // Assert
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(picker.selectedIndex).toBe(0);
    expect(page.selectedValidation).toBe(reviewChoice.identity);
    expect(host.querySelector(".answer-review header")?.textContent).toContain("2 of 3 reviewed");
    expect(host.querySelector<HTMLTextAreaElement>(".comment textarea")?.value).toBe(
      "Missing step",
    );
    expect(picker.options[0].text.trim().startsWith("Engineer review")).toBeTrue();

    // Act
    confirm.and.returnValue(true);
    picker.selectedIndex = 1;
    picker.dispatchEvent(new Event("change"));
    fixture.detectChanges();

    // Assert
    expect(page.selectedValidation).toBe("other");
    expect(host.querySelector(".answer-review")).toBeNull();
    fixture.destroy();
  });

  it("jumps over reviewed cases, restores focus and guards unsaved decisions on navigation", async () => {
    // Arrange
    const fixture = await loadReview(true);
    const host = fixture.nativeElement as HTMLElement;
    const page = fixture.componentInstance;
    const confirm = spyOn(window, "confirm").and.returnValue(false);

    const jump = () =>
      Array.from(host.querySelectorAll<HTMLButtonElement>(".case-nav button")).find((button) =>
        button.textContent?.includes("Next unreviewed"),
      );
    const initialJump = jump();
    selectCase(host, 1);
    fixture.detectChanges();
    verdict(host, true, "Clear explanation");
    selectCase(host, 0);
    fixture.detectChanges();
    const jumpButton = jump()!;
    const beforeClickLabel = jumpButton.textContent?.trim();

    // Act
    jumpButton.click();
    fixture.detectChanges();
    const afterClickLabel = jump()?.textContent?.trim();
    verdict(host, true);
    fixture.detectChanges();
    jump()!.focus();
    jump()!.click();
    fixture.detectChanges();
    const blockedLeave = page.canLeave();
    confirm.and.returnValue(true);
    const confirmedLeave = page.canLeave();

    // Assert
    expect(initialJump).toBeUndefined();
    expect(beforeClickLabel).toBe("Next unreviewed (Case 3)");
    expect(afterClickLabel).toBe("Next unreviewed (Case 1)");
    expect(jump()).toBeUndefined();
    expect(host.querySelector<HTMLSelectElement>(".case-nav select")?.selectedIndex).toBe(0);
    expect(document.activeElement).toBe(host.querySelector(".case-nav select"));
    expect(blockedLeave).toBeFalse();
    expect(confirmedLeave).toBeTrue();
    expect(confirm).toHaveBeenCalledTimes(2);
    fixture.destroy();
  });

  it("offers a selectable link on clipboard failure and clears the alert after retrying", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      published_release: {
        release_link: "s3://releases/release-iris.json",
        destination: "Production",
        validation: "run-1",
      },
      release_current: true,
    });
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;

    // Act
    fixture.componentInstance.onReleaseCopied(false);
    fixture.detectChanges();

    // Assert
    expect(host.querySelector(".release-link [role=alert] code")?.textContent).toBe(
      "s3://releases/release-iris.json",
    );

    // Act
    fixture.componentInstance.onReleaseCopied(true);
    fixture.detectChanges();

    // Assert
    expect(host.querySelector(".release-link [role=alert]")).toBeNull();
    const copyButton = Array.from(
      host.querySelectorAll<HTMLButtonElement>(".release-link button"),
    ).find((button) => button.textContent?.trim() === "Copied");
    expect(copyButton).toBeDefined();
    fixture.destroy();
  });

  it("shows why an assigned handoff cannot open its workspace with outstanding task inputs", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      task: {
        ...entry.task,
        state: "claimed",
        assignee_user_id: 2,
        missing_inputs: ["license_review"],
        blocked_reasons: ["missing_input:license_review"],
      },
      actions: {
        ...entry.actions,
        claim: false,
        release: true,
        workspace_blocked_reason: "Provide the required inputs before opening the workspace.",
        request_information: true,
        read_validation: true,
        submit_validation: true,
      },
    });

    // Act
    fixture.detectChanges();
    const assignment = fixture.nativeElement.querySelector(".assignment") as HTMLElement;
    const workspace = Array.from(assignment.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Open task workspace",
    );
    workspace?.click();

    // Assert
    expect(fixture.nativeElement.textContent).toContain(
      "Provide the missing inputs listed under Needs attention.",
    );
    expect(workspace?.disabled).toBeTrue();
    expect(workspace?.getAttribute("aria-describedby")).toBe("workspace-blocked-reason");
    expect(assignment.querySelector("#workspace-blocked-reason")?.textContent).toContain(
      "required inputs",
    );
    http.expectNone("/api/preparation/tasks/task-1/workspace-sizing");
    fixture.destroy();
  });
  it("requests information with the current revision and retains the assignee", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    const assigned = {
      ...entry,
      task: { ...entry.task, assignee_user_id: 2, state: "claimed", revision: 2 },
      actions: {
        ...entry.actions,
        claim: false,
        release: true,
        request_information: true,
        read_validation: true,
        submit_validation: true,
      },
    };
    await finishDetailLoad(assigned);
    const page = fixture.componentInstance;
    page.reason = "Please supply representative examples";
    page.missing = "test_data, expected_results";
    // Act
    const pending = page.action("request-information");
    const request = http.expectOne("/api/preparation-tasks/task-1/request-information");
    expect(request.request.body).toEqual({
      expected_revision: 2,
      reason: page.reason,
      missing_inputs: ["test_data", "expected_results"],
    });
    request.flush({ ...assigned.task, state: "awaiting_information", revision: 3 });
    await Promise.resolve();
    await Promise.resolve();
    await finishDetailLoad({
      ...assigned,
      task: { ...assigned.task, state: "awaiting_information", revision: 3 },
    });
    await pending;
    // Assert
    expect(page.entry()?.task.state).toBe("awaiting_information");
    expect(page.entry()?.task.assignee_user_id).toBe(2);
    fixture.destroy();
  });
  it("releases an assignment and refreshes available actions", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({
      ...entry,
      actions: { ...entry.actions, claim: false, release: true },
    });
    // Act
    const pending = fixture.componentInstance.action("release-claim");
    const request = http.expectOne("/api/preparation-tasks/task-1/release-claim");
    expect(request.request.body.expected_revision).toBe(1);
    request.flush(entry.task);
    await Promise.resolve();
    await Promise.resolve();
    await finishDetailLoad(entry);
    await pending;
    // Assert
    expect(fixture.componentInstance.entry()?.actions.claim).toBeTrue();
    fixture.destroy();
  });
  it("uses workspace sizing and navigates to the exact workspace", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    await finishDetailLoad({ ...entry, actions: { ...entry.actions, open_workspace: true } });
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    const page = fixture.componentInstance;
    // Act
    let pending = page.prepareWorkspace();
    http.expectOne("/api/preparation/tasks/task-1/workspace-sizing").flush({
      input_bytes: 10,
      recommended_gib: 6,
      maximum_gib: 50,
      existing_storage_size: null,
      default_image: "registry.test/default:1",
    });
    await pending;
    const options = { storage_size: "10Gi", image: "registry.test/custom:1", gpu_count: 2 };
    pending = page.openWorkspace(options);
    const request = http.expectOne("/api/preparation/tasks/task-1/workspace");
    expect(request.request.body).toEqual({ workspace: options });
    request.flush({ workspace: { id: 42 } });
    await pending;
    // Assert
    expect(navigate).toHaveBeenCalledWith(["/workspaces"], { queryParams: { workspace: 42 } });
    fixture.destroy();
  });
  it("renders immutable snapshot gaps and links back to the original experiment", async () => {
    // Arrange
    const fixture = TestBed.createComponent(PreparationDetailComponent);
    const snapshotEntry = {
      ...entry,
      source: { ...entry.source, kind: "experiment", snapshot_id: "snapshot-1", instance_id: 7 },
    };
    const pending = finishDetailLoad(snapshotEntry);
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    http.expectOne("/api/preparation/snapshots/snapshot-1").flush({
      id: "snapshot-1",
      manifest_digest: "digest",
      manifest: {
        captured_at: entry.task.created_at,
        previous_snapshot_id: null,
        gaps: ["runtime_changes_unknown"],
        request: { expected_behavior: null, acceptance_criteria: null },
        inventory: { files: [{ path: "iris/1/model.onnx", size: 10, digest: "checksum" }] },
        workspace_inventory: { files: [] },
      },
    });
    await pending;
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).toContain("runtime_changes_unknown");
    expect(fixture.nativeElement.textContent).toContain("iris/1/model.onnx");
    expect(
      fixture.nativeElement.querySelector('nav[aria-label="Breadcrumb"] a[href="/preparation"]')
        ?.textContent,
    ).toContain("Engineering queue");
    expect(
      fixture.nativeElement
        .querySelector('.source-links a[href="/instances/7"]')
        ?.textContent?.trim(),
    ).toBe("Open source instance");
    expect(fixture.nativeElement.textContent).toContain("Verified source files & checksums");
    expect(
      fixture.nativeElement.querySelector('.assignment a[href="/preparation/tasks/task-1/builds"]'),
    ).toBeNull();
    fixture.destroy();
  });
  function captureFixture() {
    const fixture = TestBed.createComponent(ExperimentPreparationComponent);
    fixture.componentRef.setInput("instance", instance);
    fixture.detectChanges();
    spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    return fixture;
  }
  it("disables capture for task deployments and instances without recorded storage", () => {
    // Arrange
    const fixture = captureFixture();
    for (const change of [
      { preparationTaskId: "task-1" },
      { s3: null },
      { repositoryModels: [] },
    ]) {
      // Act
      fixture.componentRef.setInput("instance", { ...instance, ...change });
      // Assert
      expect(fixture.componentInstance.allowed()).toBeFalse();
    }
    fixture.destroy();
  });
  it("sends the snapshot contract, retains idempotency after a lost response and never mutates the experiment", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    const before = JSON.stringify(instance);
    // Act
    let pending = page.submit();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const key = first.request.headers.get("Idempotency-Key");
    expect(first.request.body.models).toEqual([{ name: "iris", versions: ["1"] }]);
    first.flush({}, { status: 502, statusText: "Lost response" });
    await pending;
    pending = page.submit();
    const retry = http.expectOne("/api/instances/7/preparation-requests");
    expect(retry.request.headers.get("Idempotency-Key")).toBe(key);
    retry.flush({ operation: { ...operation, state: "succeeded", result: { task_id: "task-1" } } });
    await pending;
    page.expanded.set(true);
    fixture.detectChanges();
    // Assert
    expect(JSON.stringify(instance)).toBe(before);
    expect(fixture.nativeElement.querySelector('a[href="/instances/7"]')).not.toBeNull();
    expect(
      fixture.nativeElement.querySelector('a[href="/preparation/tasks/task-1"]'),
    ).not.toBeNull();
    expect(
      http.match((request) => ["PUT", "PATCH", "DELETE"].includes(request.method)).length,
    ).toBe(0);
    fixture.destroy();
  });
  it("blocks new submissions while resuming status and retries the existing snapshot", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    // Act
    let pending = page.monitor("capture-1");
    await page.submit();
    http.expectNone("/api/instances/7/preparation-requests");
    http.expectOne("/api/operations/capture-1").flush({ ...operation, state: "failed" });
    await pending;
    pending = page.act("retry");
    http
      .expectOne("/api/operations/capture-1/retry")
      .flush({ ...operation, state: "succeeded", result: { task_id: "task-1" } });
    await pending;
    // Assert
    expect(page.taskId()).toBe("task-1");
    expect(page.busy()).toBeFalse();
    fixture.destroy();
  });
  it("shows the recorded S3 location and preselects the only served version", () => {
    // Arrange
    const fixture = captureFixture();
    // Act
    fixture.componentInstance.begin();
    fixture.detectChanges();
    // Assert
    http.expectNone("/api/s3-profiles");
    expect(fixture.nativeElement.textContent).toContain("s3://models/iris");
    expect(fixture.componentInstance.models).toBe("iris:1");
    fixture.destroy();
  });
  it("uses a fresh capture key after explicit cancellation", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    let pending = page.submit();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const key = first.request.headers.get("Idempotency-Key");
    first.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    // Act
    page.newCapture();
    pending = page.submit();
    const next = http.expectOne("/api/instances/7/preparation-requests");
    const nextKey = next.request.headers.get("Idempotency-Key");
    next.flush({
      operation: {
        ...operation,
        id: "capture-2",
        state: "succeeded",
        result: { task_id: "task-2" },
      },
    });
    await pending;
    // Assert
    expect(nextKey).not.toBe(key);
    fixture.destroy();
  });
  it("hides and rejects capture in production and for viewers", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      capabilities: { development_jobs: false },
      explanation: "Production",
    });
    // Act
    await page.submit();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).not.toContain("Prepare for production");
    http.expectNone("/api/instances/7/preparation-requests");
    // Act
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      capabilities: { development_jobs: true },
      explanation: "Development",
    });
    TestBed.inject(AuthStore).setAuthenticatedUser({ name: "Viewer", role: "viewer" });
    await page.submit();
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.textContent).not.toContain("Prepare for production");
    http.expectNone("/api/instances/7/preparation-requests");
    fixture.destroy();
  });
  it("pins managed capture to observed deployment identity", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    fixture.componentRef.setInput("instance", {
      ...instance,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    });
    // Act
    const pending = page.submit();
    http.expectOne("/api/instances/7/pods").flush({
      managed: true,
      deployment: { uid: "deployment-uid", generation: 3, stale: false },
      pods: [],
    });
    await Promise.resolve();
    await Promise.resolve();
    const request = http.expectOne("/api/instances/7/preparation-requests");
    expect(request.request.body.deployment_uid).toBe("deployment-uid");
    expect(request.request.body.expected_generation).toBe(3);
    request.flush({
      operation: { ...operation, state: "succeeded", result: { task_id: "task-1" } },
    });
    await pending;
    fixture.destroy();
  });

  it("replays the original managed request without observing a later rollout", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    fixture.componentRef.setInput("instance", {
      ...instance,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    });
    let pending = page.submit();
    http
      .expectOne("/api/instances/7/pods")
      .flush({ managed: true, deployment: { uid: "original", generation: 3, stale: false } });
    await Promise.resolve();
    await Promise.resolve();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const key = first.request.headers.get("Idempotency-Key");
    const body = first.request.body;
    first.flush({}, { status: 502, statusText: "Lost response" });
    await pending;
    // Act
    pending = page.submit();
    const retry = http.expectOne("/api/instances/7/preparation-requests");
    const retryKey = retry.request.headers.get("Idempotency-Key");
    const retryBody = retry.request.body;
    retry.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    fixture.destroy();
    // Assert
    http.expectNone("/api/instances/7/pods");
    expect(retryKey).toBe(key);
    expect(retryBody).toEqual(body);
    expect(retryBody.expected_generation).toBe(3);
  });
  it("retains the memory request when session storage writes fail", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    spyOn(Storage.prototype, "setItem").and.throwError("QuotaExceededError");
    let pending = page.submit();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const key = first.request.headers.get("Idempotency-Key");
    first.flush({}, { status: 502, statusText: "Lost response" });
    await pending;
    // Act
    pending = page.submit();
    const retry = http.expectOne("/api/instances/7/preparation-requests");
    const retryKey = retry.request.headers.get("Idempotency-Key");
    retry.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    fixture.destroy();
    // Assert
    expect(retryKey).toBe(key);
  });
  it("restores the saved request after reload instead of the current instance defaults", async () => {
    // Arrange
    const saved = {
      title: "Original selection",
      models: [{ name: "iris", versions: ["1", "2"] }],
      repository: { profile_id: 9, prefix: "original" },
      expected_behavior: "Original behavior",
      acceptance_criteria: null,
      deployment_uid: "before-rollout",
      expected_generation: 3,
    };
    sessionStorage.setItem(
      "preparation-capture:engineer@example.test:7",
      JSON.stringify({ key: "original-key", payload: JSON.stringify(saved) }),
    );
    const fixture = TestBed.createComponent(ExperimentPreparationComponent);
    fixture.componentRef.setInput("instance", {
      ...instance,
      isSelfDeployed: true,
      deploymentRuntime: "kubernetes",
    });
    spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    fixture.detectChanges();
    const page = fixture.componentInstance;
    // Act
    const pending = page.submit();
    const request = http.expectOne("/api/instances/7/preparation-requests");
    const body = request.request.body;
    const key = request.request.headers.get("Idempotency-Key");
    request.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    // Assert
    expect(page.title).toBe(saved.title);
    expect(page.models).toBe("iris:1\niris:2");
    expect(body).toEqual(saved);
    expect(key).toBe("original-key");
    http.expectNone("/api/instances/7/pods");
    fixture.destroy();
  });
  it("requires a selection when several versions are ready", () => {
    // Arrange
    const fixture = TestBed.createComponent(ExperimentPreparationComponent);
    fixture.componentRef.setInput("instance", {
      ...instance,
      repositoryModels: ["1", "2"].map((version) => ({ name: "iris", version, state: "READY" })),
    });
    // Act
    fixture.detectChanges();
    // Assert
    expect(fixture.componentInstance.readyModels()).toEqual(["iris:1", "iris:2"]);
    expect(fixture.componentInstance.valid()).toBeFalse();
    fixture.destroy();
  });
  it("does not revive a completed request when storage removal fails", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    let pending = page.submit();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const key = first.request.headers.get("Idempotency-Key");
    first.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    spyOn(Storage.prototype, "removeItem").and.throwError("Storage unavailable");
    // Act
    page.newCapture();
    pending = page.submit();
    const next = http.expectOne("/api/instances/7/preparation-requests");
    const nextKey = next.request.headers.get("Idempotency-Key");
    next.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    // Assert
    expect(nextKey).not.toBe(key);
    fixture.destroy();
  });

  it("allows correcting an initial admission rejection", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    let pending = page.submit();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const firstKey = first.request.headers.get("Idempotency-Key");
    first.flush({ detail: "Invalid repository" }, { status: 400, statusText: "Bad Request" });
    await pending;
    // Act
    pending = page.submit();
    const corrected = http.expectOne("/api/instances/7/preparation-requests");
    const key = corrected.request.headers.get("Idempotency-Key");
    const repository = corrected.request.body.repository;
    corrected.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    // Assert
    expect(key).not.toBe(firstKey);
    expect(repository).toBeUndefined();
    fixture.destroy();
  });
  it("retains an uncertain request through a later authorization rejection", async () => {
    // Arrange
    const fixture = captureFixture();
    const page = fixture.componentInstance;
    let pending = page.submit();
    const first = http.expectOne("/api/instances/7/preparation-requests");
    const key = first.request.headers.get("Idempotency-Key");
    first.flush({}, { status: 502, statusText: "Lost response" });
    await pending;
    // Act
    pending = page.submit();
    http
      .expectOne("/api/instances/7/preparation-requests")
      .flush({}, { status: 403, statusText: "Forbidden" });
    await pending;
    pending = page.submit();
    const recovered = http.expectOne("/api/instances/7/preparation-requests");
    const recoveredKey = recovered.request.headers.get("Idempotency-Key");
    recovered.flush({ operation: { ...operation, state: "cancelled" } });
    await pending;
    // Assert
    expect(recoveredKey).toBe(key);
    fixture.destroy();
  });
});
