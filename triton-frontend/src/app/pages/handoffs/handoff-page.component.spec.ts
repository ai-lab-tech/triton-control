import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestbedHarnessEnvironment } from "@angular/cdk/testing/testbed";
import { MatSelectHarness } from "@angular/material/select/testing";
import { TestBed } from "@angular/core/testing";
import { By } from "@angular/platform-browser";
import { ActivatedRoute, convertToParamMap, provideRouter, Router } from "@angular/router";
import { BehaviorSubject } from "rxjs";
import { AuthStore } from "../../shared/auth/auth.store";
import { HandoffPageComponent } from "./handoff-page.component";
import { HandoffPickerComponent } from "./handoff-picker.component";
import { TaskWorkspaceOptionsComponent } from "./task-workspace-options.component";

const receipt = {
  id: "receipt-1",
  task: {
    id: "task-1",
    state: "queued",
    missing_inputs: ["evaluation_dataset"],
    blocked_reasons: [],
  },
  request: {
    title: "Iris",
    revision: "2",
    previous_handoff_id: "previous-receipt",
    source: { kind: "s3" },
  },
  source: { key: "iris.onnx", version_id: "v1", file: { digest: "sha256:abc", size: 5 } },
  dataset: null,
  baseline: null,
  created_at: "2026-11-15T12:00:00Z",
};

describe("HandoffPageComponent", () => {
  let params: BehaviorSubject<ReturnType<typeof convertToParamMap>>;
  let query: BehaviorSubject<ReturnType<typeof convertToParamMap>>;
  let http: HttpTestingController;
  async function setup(
    id: string | null = null,
    role = "member",
    requireS3Versioning = true,
    previous = "",
    instance = "",
    evaluation = false,
    optional = false,
  ) {
    params = new BehaviorSubject(convertToParamMap(id ? { handoffId: id } : {}));
    query = new BehaviorSubject(
      convertToParamMap(
        previous ? { previous, evaluation: evaluation ? "1" : "" } : instance ? { instance } : {},
      ),
    );
    await TestBed.configureTestingModule({
      imports: [HandoffPageComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: ActivatedRoute,
          useValue: {
            queryParamMap: query.asObservable(),
            paramMap: params.asObservable(),
            snapshot: {
              queryParamMap: convertToParamMap(
                previous
                  ? { previous, evaluation: evaluation ? "1" : "" }
                  : instance
                    ? { instance }
                    : {},
              ),
            },
          },
        },
      ],
    }).compileComponents();
    TestBed.inject(AuthStore).setAuthenticatedUser({
      name: "Scientist",
      email: "scientist@test.invalid",
      role,
    });
    http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(HandoffPageComponent);
    if (!id && (role === "member" || role === "admin")) {
      http.expectOne("/api/preparation/handoff-submission-policy").flush({
        require_s3_versioning: requireS3Versioning,
        require_model_validation: optional,
        versioning_optional: optional,
        validation_optional: optional,
      });
    }
    return fixture;
  }
  afterEach(() => http.verify());

  it("prefills the serving instance and submits only its selected ready version on confirmation", async () => {
    // Arrange
    const fixture = await setup(null, "member", false, "", "16");
    http
      .expectOne((req) => req.url.endsWith("/api/instances/16"))
      .flush({
        id: 16,
        name: "iris-classifier",
        repository_models: [{ name: "iris", version: "1", state: "READY" }],
        s3: {
          enabled: true,
          bucket: "models",
          endpoint: "https://storage.test",
          prefix: "team/exports/iris",
        },
      });
    http.expectOne("/api/s3-profiles").flush([
      {
        id: 1,
        name: "Other storage",
        bucket: "models",
        endpoint: "https://elsewhere.test",
        prefix: "team/exports",
      },
      { id: 2, name: "Team", bucket: "models", endpoint: "https://storage.test", prefix: "team" },
    ]);
    await fixture.whenStable();
    http
      .expectOne("/api/preparation/handoff-source-check")
      .flush({ versioned: true, require_s3_versioning: true });
    fixture.detectChanges();
    http.expectOne((req) => req.url.endsWith("/handoff-predecessors")).flush([]);
    await fixture.whenStable();
    const earlyCaptures = http.match("/api/preparation/handoff-captures");

    // Act
    const submitted = fixture.componentInstance.submit();
    const request = http.expectOne("/api/preparation/handoff-captures");

    // Assert
    expect(earlyCaptures).toEqual([]);
    expect(request.request.body.title).toContain("iris-classifier");
    expect(request.request.body.source).toEqual({
      kind: "s3_repository",
      profile_id: 2,
      path: "exports/iris",
      model: { name: "iris", versions: ["1"] },
    });
    expect(fixture.nativeElement.textContent).toContain("s3://models/team/exports/iris");
    request.flush({ id: "capture", state: "failed", message: "fixture", result: {} });
    await submitted;
  });

  async function servingDraft(matches: (typeof previous)[] = []) {
    const fixture = await setup(null, "member", false, "", "16");
    http
      .expectOne((req) => req.url.endsWith("/api/instances/16"))
      .flush({
        id: 16,
        name: "iris",
        repository_models: [{ name: "iris", version: "1", state: "READY" }],
        s3: { enabled: true, bucket: "models", endpoint: "https://s3.test", prefix: "iris" },
      });
    http
      .expectOne("/api/s3-profiles")
      .flush([
        { id: 1, name: "Models", bucket: "models", endpoint: "https://s3.test", prefix: "" },
      ]);
    await fixture.whenStable();
    http
      .expectOne("/api/preparation/handoff-source-check")
      .flush({ versioned: true, require_s3_versioning: true });
    const lookup = http.expectOne((req) => req.url.endsWith("/handoff-predecessors"));
    expect(lookup.request.params.get("version")).toBe("1");
    expect(lookup.request.params.has("installation")).toBeFalse();
    lookup.flush(matches);
    await fixture.whenStable();
    fixture.detectChanges();
    return fixture;
  }

  const previous = {
    id: receipt.id,
    title: "Classifier training",
    version: "1",
    created_at: receipt.created_at,
  };

  function selectVersion(page: HandoffPageComponent, version: string) {
    page.readyVersions.push(version);
    page.selectServingVersion(version);
    http
      .expectOne("/api/preparation/handoff-source-check")
      .flush({ versioned: true, require_s3_versioning: true });
    return http.expectOne((req) => req.url.endsWith("/handoff-predecessors"));
  }

  it("links a correction to the same version even for version one", async () => {
    // Arrange
    const fixture = await servingDraft([previous]);
    const page = fixture.componentInstance;

    // Act
    const linked = page.previousHandoffId;
    selectVersion(page, "iris:2").flush([{ ...previous, id: "second", version: "2" }]);
    await fixture.whenStable();

    // Assert
    expect(linked).toBe(previous.id);
    expect(page.previousHandoffId).toBe("second");
    expect(page.previousTitle).toBe("iris:2");
  });

  it("detects folder versions, links one previous submission and clears it on a path change", async () => {
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.profileId = 1;
    page.sourceKind = "s3_repository";
    page.sourcePath = "repo";
    page.checkSource(0);
    http
      .expectOne(
        (req) =>
          req.url === "/api/preparation/handoff-source-check" &&
          req.params.get("installation_id") === document.location.origin,
      )
      .flush({
        versioned: true,
        require_s3_versioning: true,
        repository: { model: "iris", versions: ["1", "2"], previous: [previous] },
      });
    fixture.detectChanges();
    expect(page.previousHandoffId).toBe(previous.id);
    expect(page.suggestedTitle).toBe("iris");
    expect(fixture.nativeElement.textContent).toContain("iris · Version 2");
    expect(fixture.nativeElement.textContent).toContain("Previous version: 1");
    expect(fixture.nativeElement.querySelector("app-handoff-picker")).toBeNull();
    expect(fixture.nativeElement.textContent).not.toContain(previous.id);
    const pending = page.submit();
    const post = http.expectOne("/api/preparation/handoff-captures");
    expect(post.request.body.previous_handoff_id).toBeNull();
    post.flush({ detail: "Please retry" }, { status: 503, statusText: "Unavailable" });
    await pending;
    expect(fixture.nativeElement.textContent).not.toContain("Technical details");
    page.sourcePath = "";
    page.checkSource(0);
    expect(page.previousHandoffId).toBe("");
    expect(page.detectedModel()).toBe("");
  });

  it("uses the detected model name and skips test data on a new folder submission", async () => {
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.sourcePath = "exports";
    page.checkSource(0);
    http
      .expectOne(
        (req) =>
          req.url === "/api/preparation/handoff-source-check" &&
          req.params.get("installation_id") === document.location.origin,
      )
      .flush({
        versioned: true,
        require_s3_versioning: true,
        repository: { model: "iris", versions: ["1", "2"], previous: [] },
      });
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('[type="submit"]').disabled).toBeFalse();
    const pending = page.submit();
    const post = http.expectOne("/api/preparation/handoff-captures");
    expect(post.request.body.title).toBe("iris");
    expect(post.request.body.source.path).toBe("exports");
    expect(post.request.body.dataset).toBeNull();
    post.flush({ detail: "Please retry" }, { status: 503, statusText: "Unavailable" });
    await pending;
  });

  it("keeps the previous submission removable when the source path is cleared", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Models", bucket: "models", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.sourceKind = "s3";
    page.sourcePath = "iris";
    page.linkPrevious(previous.id, previous.title);
    page.breakingApiChange = true;
    fixture.detectChanges();

    // Act
    page.sourcePath = "";
    fixture.detectChanges();
    const picker = fixture.debugElement
      .queryAll(By.directive(HandoffPickerComponent))
      .map((node) => node.componentInstance as HandoffPickerComponent)
      .find((item) => item.linkOnly());
    picker?.selected.emit({ id: "", title: "" });
    fixture.detectChanges();

    // Assert
    expect(page.previousHandoffId).toBe("");
    expect(page.breakingApiChange).toBeFalse();
    expect(fixture.nativeElement.querySelector('[name="breakingApiChange"]')).toBeNull();
  });

  it("links the unique previous version without exposing revision or handoff IDs", async () => {
    // Arrange
    const fixture = await servingDraft();
    const page = fixture.componentInstance;

    // Act
    const lookup = selectVersion(page, "iris:2");
    expect(page.lookupBlocked).toBeTrue();
    lookup.flush([previous]);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(lookup.request.params.get("model")).toBe("iris");
    expect(lookup.request.params.get("instance_id")).toBe("16");
    expect(lookup.request.params.get("version")).toBe("2");
    expect(page.previousHandoffId).toBe(receipt.id);
    expect(fixture.nativeElement.textContent).toContain("iris:1");
    expect(fixture.nativeElement.textContent).not.toContain(receipt.id);
    expect(
      fixture.nativeElement.querySelector('[name="revision"], [name="previousHandoff"]'),
    ).toBeNull();
    expect(page.lookupBlocked).toBeFalse();
  });

  it("requires a choice for multiple targets and clears the choice on model change", async () => {
    // Arrange
    const fixture = await servingDraft();
    const page = fixture.componentInstance;
    selectVersion(page, "iris:3").flush([previous, { ...previous, id: "other", version: "2" }]);
    await fixture.whenStable();
    fixture.detectChanges();
    expect(page.lookupBlocked).toBeTrue();
    expect(page.previousHandoffId).toBe("");

    // Act
    const choices = fixture.nativeElement.querySelectorAll(".candidate");
    expect(choices[0].textContent).toContain("Version 1");
    expect(choices[1].textContent).toContain("Version 2");
    choices[1].click();
    expect(page.previousTitle).toContain("Version 2");
    expect(page.previousHandoffId).toBe("other");
    page.breakingApiChange = true;
    selectVersion(page, "other:3").flush([]);
    await fixture.whenStable();

    // Assert
    expect(page.lookupBlocked).toBeFalse();
    expect(page.previousHandoffId).toBe("");
    expect(page.breakingApiChange).toBeFalse();
  });

  it("ignores an older lookup after switching versions, including when the latest check fails", async () => {
    // Arrange
    const fixture = await servingDraft();
    const page = fixture.componentInstance;
    const stale = selectVersion(page, "iris:2");

    // Act
    selectVersion(page, "iris:3").flush({}, { status: 503, statusText: "Unavailable" });
    stale.flush([previous]);
    await fixture.whenStable();
    await page.submit();

    // Assert
    expect(page.lookup()).toBe("failed");
    expect(page.previousHandoffId).toBe("");
    http.expectNone("/api/preparation/handoff-captures");
  });

  it("links an instance to an MLflow predecessor without replacing its source", async () => {
    // Arrange
    const fixture = await servingDraft();
    const picker = fixture.debugElement.query(
      By.directive(HandoffPickerComponent),
    ).componentInstance;
    picker.selected.emit({ id: receipt.id, title: receipt.request.title });
    fixture.componentInstance.breakingApiChange = true;

    // Act
    const pending = fixture.componentInstance.submit();
    http.expectOne("/api/preparation/handoffs/" + receipt.id).flush({
      ...receipt,
      request: {
        ...receipt.request,
        origin: { installation_id: "mlflow-lab", record_id: "models:/previous" },
      },
    });
    await Promise.resolve();
    const capture = http.expectOne("/api/preparation/handoff-captures");
    capture.flush({ id: "capture", state: "failed", message: "fixture", result: {} });
    await pending;

    // Assert
    expect(picker.linkOnly()).toBeTrue();
    expect(capture.request.body.origin).toEqual({
      installation_id: "mlflow-lab",
      record_id: "instance:16:iris",
    });
    expect(capture.request.body.previous_handoff_id).toBe(receipt.id);
    expect(capture.request.body.breaking_api_change).toBeTrue();
    expect(capture.request.body.source.model).toEqual({ name: "iris", versions: ["1"] });
  });

  it("assigns a fresh revision to a new serving handoff for the same model version", async () => {
    // Arrange
    const fixture = await servingDraft();
    const page = fixture.componentInstance;
    const firstRevision = page.revision;

    // Act
    page.newSubmission();

    // Assert
    expect(page.selectedVersion).toBe("iris:1");
    expect(page.revision).toMatch(/^revision-[a-f0-9]{32}$/);
    expect(page.revision).not.toBe(firstRevision);
  });

  it("reveals the generic help for each evaluation field without submitting the form", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    await fixture.whenStable();
    fixture.detectChanges();
    const form = fixture.nativeElement as HTMLElement;
    expect(form.querySelector('[name="dataset"]')).toBeNull();
    form.querySelector<HTMLButtonElement>(".test-toggle")!.click();
    fixture.detectChanges();
    const fields = [
      ["dataset", "Test inputs", "representative inputs"],
      ["baseline", "Expected answers", "expected outputs in the same order"],
      ["behavior", "Review notes", "important edge cases"],
      ["criteria", "Pass rule", "accuracy >= 0.95"],
    ];

    for (const [name, label, expected] of fields) {
      const button = form.querySelector<HTMLButtonElement>(`button[aria-label="${label} help"]`)!;
      const input = form.querySelector(`[name="${name}"]`)!;
      const help = form.querySelector<HTMLElement>(`#evaluation-help-${name}`)!;

      // Act
      button.click();
      fixture.detectChanges();

      // Assert
      expect(button.type).toBe("button");
      expect(button.getAttribute("aria-expanded")).toBe("true");
      expect(button.getAttribute("aria-controls")).toBe(help.id);
      expect(input.getAttribute("aria-describedby")?.split(" ")).toContain(help.id);
      expect(help.hidden).toBeFalse();
      expect(help.textContent).toContain(expected);

      button.click();
      fixture.detectChanges();
      expect(help.hidden).toBeTrue();
    }
    http.expectNone("/api/preparation/handoff-captures");
  });

  it("hides automatic checks for a human review and restores the answers and percentage on return", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.title = "Iris";
    page.sourceKind = "s3";
    page.sourcePath = "iris.onnx";
    page.profileId = 1;
    page.showTestData.set(true);
    page.datasetPath = "inputs.json";
    page.baselinePath = "answers.json";
    page.criteria = "accuracy >= 0.95";
    fixture.detectChanges();
    await fixture.whenStable();
    const host = fixture.nativeElement as HTMLElement;
    const methods = host.querySelectorAll<HTMLInputElement>('[name="reviewMethod"]');
    const input = (name: string) => host.querySelector<HTMLInputElement>(`[name="${name}"]`);

    // Act
    methods[1].click();
    fixture.detectChanges();
    await fixture.whenStable();
    const excluded = !input("baseline") && !input("criteria");
    expect(host.textContent).toContain("Provide only the test inputs");
    const pending = page.submit();
    const request = http.expectOne("/api/preparation/handoff-captures");
    request.flush({}, { status: 400, statusText: "Invalid fixture" });
    await pending;
    fixture.detectChanges();
    methods[0].click();
    fixture.detectChanges();
    await fixture.whenStable();

    // Assert
    expect(excluded).toBeTrue();
    expect(request.request.body.baseline).toBeNull();
    expect(request.request.body.acceptance_criteria).toBe("human-review == 1");
    expect(request.request.body.dataset.path).toBe("inputs.json");
    expect(input("baseline")?.value).toBe("answers.json");
    expect(input("criteria")?.value).toBe("95");
  });

  it("blocks malformed percentages instead of treating them as empty", async () => {
    // Arrange
    const fixture = await servingDraft();
    const page = fixture.componentInstance;
    page.showTestData.set(true);
    fixture.detectChanges();
    await fixture.whenStable();
    const host = fixture.nativeElement as HTMLElement;
    const field = host.querySelector<HTMLInputElement>('[name="criteria"]')!;

    for (const value of ["95e", "--", "95.123", "105", "95,"]) {
      // Act
      field.value = value;
      field.dispatchEvent(new Event("input"));
      fixture.detectChanges();
      await page.submit();

      // Assert
      expect(host.querySelector("#percentage-error")).not.toBeNull();
      expect(host.querySelector<HTMLButtonElement>('[type="submit"]')?.disabled).toBeTrue();
      http.expectNone("/api/preparation/handoff-captures");
    }
  });

  for (const manual of [true, false]) {
    it(
      "omits collapsed test data and ignores its validation, manual review = " + manual,
      async () => {
        // Arrange
        const fixture = await servingDraft();
        const page = fixture.componentInstance;
        page.showTestData.set(true);
        page.engineerReview = manual;
        page.minimumPercent = "105";
        page.datasetPath = "tests.json";
        page.baselinePath = "answers.json";
        page.expectedBehavior = "Check the result";
        fixture.detectChanges();
        await fixture.whenStable();

        // Act
        fixture.nativeElement.querySelector(".test-toggle").click();
        fixture.detectChanges();
        await fixture.whenStable();
        fixture.detectChanges();
        const pending = page.submit();
        const capture = http.expectOne("/api/preparation/handoff-captures");
        capture.flush({ id: "capture", state: "failed", message: "fixture", result: {} });
        await pending;

        // Assert
        expect(fixture.nativeElement.querySelector('[name="dataset"]')).toBeNull();
        expect(capture.request.body).toEqual(
          jasmine.objectContaining({
            dataset: null,
            baseline: null,
            acceptance_criteria: null,
            expected_behavior: null,
          }),
        );
        expect(page.datasetPath).toBe("tests.json");
      },
    );
  }

  it("sends a percentage as an accuracy threshold and rejects out-of-range values", async () => {
    // Arrange
    const fixture = await servingDraft();
    const page = fixture.componentInstance;
    page.datasetPath = "questions.json";
    page.baselinePath = "answers.json";
    page.showTestData.set(true);
    page.minimumPercent = "101";
    await page.submit();
    http.expectNone("/api/preparation/handoff-captures");

    // Act
    page.minimumPercent = "97,5";
    const pending = page.submit();
    const request = http.expectOne("/api/preparation/handoff-captures");
    request.flush({ id: "capture", state: "failed", message: "fixture", result: {} });
    await pending;

    // Assert
    expect(request.request.body.acceptance_criteria).toBe("accuracy >= 0.975");
    expect(request.request.body.baseline.path).toBe("answers.json");
  });

  it("prefills an incomplete handoff and submits the missing data as a new revision", async () => {
    // Arrange
    const fixture = await setup(null, "member", true, receipt.id);
    const origin = { installation_id: "lab-dev", record_id: "model-17" };
    const model = { kind: "s3", profile_id: 1, path: "models/iris.onnx" };
    const baseline = { kind: "s3", profile_id: 2, path: "results/baseline.json" };
    http.expectOne("/api/s3-profiles").flush([
      { id: 1, name: "Models", bucket: "models", prefix: "" },
      { id: 2, name: "Results", bucket: "results", prefix: "" },
    ]);
    http.expectOne("/api/preparation/handoffs/receipt-1").flush({
      ...receipt,
      request: {
        ...receipt.request,
        origin,
        source: model,
        dataset: null,
        baseline,
        expected_behavior: "Predict species",
        acceptance_criteria: "Match saved predictions",
      },
      baseline: { version_id: "baseline-v1", file: { digest: "sha256:baseline", size: 12 } },
    });
    await fixture.whenStable();
    const verification = http.expectOne("/api/preparation/handoff-source-check");
    verification.flush({ versioned: true, require_s3_versioning: true });
    fixture.detectChanges();
    await fixture.whenStable();
    const form = fixture.nativeElement as HTMLElement;
    const input = (name: string) => form.querySelector<HTMLInputElement>(`[name="${name}"]`)!;
    const displayed = [
      input("title").value,
      input("source").value,
      input("baseline").value,
      input("behavior").value,
      input("criteria").value,
    ];
    const page = fixture.componentInstance;
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);

    // Act
    const pending = page.submit();
    const post = http.expectOne("/api/preparation/handoff-captures");
    post.flush({
      id: "capture-new",
      state: "succeeded",
      message: "",
      result: { handoff_id: "receipt-new" },
    });
    await pending;

    // Assert
    expect(verification.request.body.version_id).toBe("v1");
    expect(form.textContent).toContain("Add missing information");
    expect(displayed).toEqual([
      "Iris",
      model.path,
      baseline.path,
      "Predict species",
      "Match saved predictions",
    ]);
    expect(post.request.body.previous_handoff_id).toBe(receipt.id);
    expect(post.request.body.revision).toMatch(/^revision-[a-f0-9]{32}$/);
    expect(post.request.body.origin).toEqual(origin);
    expect(post.request.body.source).toEqual({
      ...model,
      version_id: "v1",
      expected_digest: "sha256:abc",
    });
    expect(post.request.body.baseline).toEqual({
      ...baseline,
      version_id: "baseline-v1",
      expected_digest: "sha256:baseline",
    });
    expect(post.request.body.dataset).toBeNull();
    expect(navigate).toHaveBeenCalledWith(["/preparation/handoffs", "receipt-new"]);
  });

  it("identifies the submission when adding test data after submission", async () => {
    // Arrange
    const fixture = await setup(null, "member", true, receipt.id, "", true);
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Models", bucket: "models", prefix: "" }]);

    // Act
    http.expectOne("/api/preparation/handoffs/receipt-1").flush(receipt);
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    expect(
      host.querySelector('header a[href="/preparation/handoffs/receipt-1"]')?.textContent?.trim(),
    ).toBe("Iris");
    expect(host.querySelector(".step-number")).toBeNull();
    expect(host.textContent).not.toContain("You can submit now");
  });

  it("adds test data to the existing handoff and keeps the model source fixed", async () => {
    const fixture = await setup(null, "member", true, receipt.id, "", true);
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Models", bucket: "models", prefix: "" }]);
    http.expectOne("/api/preparation/handoffs/receipt-1").flush({
      ...receipt,
      task: { ...receipt.task, revision: 3 },
      request: { ...receipt.request, source: { kind: "s3", profile_id: 1, path: "iris.onnx" } },
    });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('[name="source"]')).toBeNull();
    const page = fixture.componentInstance;
    page.datasetPath = "inputs.json";
    page.baselinePath = "outputs.json";
    page.criteria = "accuracy >= 0.95";
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    const saved = page.submit();
    const put = http.expectOne("/api/preparation/handoffs/receipt-1/evaluation");
    expect(put.request.method).toBe("PUT");
    expect(put.request.body.expected_revision).toBe(3);
    expect(put.request.body.dataset.path).toBe("inputs.json");
    put.flush(receipt);
    await saved;
    expect(navigate).toHaveBeenCalledWith(["/preparation/handoffs", receipt.id]);
  });

  it("blocks submission and offers retry if the linked handoff cannot be loaded", async () => {
    // Arrange
    const fixture = await setup(null, "member", true, receipt.id);
    http.expectOne("/api/s3-profiles").flush([]);

    // Act
    http
      .expectOne("/api/preparation/handoffs/receipt-1")
      .flush({}, { status: 404, statusText: "Not Found" });
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.componentInstance.submit();

    // Assert
    expect(fixture.nativeElement.querySelector("form")).toBeNull();
    expect(fixture.nativeElement.textContent).toContain("Retry loading form");
    http.expectNone("/api/preparation/handoff-captures");
  });

  it("checks and submits independent optional requirements without waiting for test data", async () => {
    // Arrange
    const fixture = await setup(null, "member", true, "", "", false, true);
    http.expectOne("/api/s3-profiles").flush([{ id: 1, name: "Lab", bucket: "test", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.title = "My model";
    page.profileId = 1;
    page.sourceKind = "s3";
    page.sourcePath = "iris.onnx";
    spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    fixture.detectChanges();

    // Act
    const boxes = fixture.nativeElement.querySelectorAll("mat-checkbox input");
    boxes[0].click();
    const check = http.expectOne(
      "/api/preparation/handoff-source-check?require_s3_versioning=false",
    );
    check.flush({ versioned: false, require_s3_versioning: false });
    fixture.detectChanges();
    const pending = page.submit();
    const capture = http.expectOne("/api/preparation/handoff-captures");

    // Assert
    expect(boxes.length).toBe(2);
    expect(capture.request.body.require_s3_versioning).toBeFalse();
    expect(capture.request.body.require_model_validation).toBeTrue();
    expect(capture.request.body.dataset).toBeNull();
    capture.flush({ id: "capture", state: "succeeded", result: { handoff_id: "saved" } });
    await pending;
  });

  it("checks the latest repository and preserves the draft when the policy changes", async () => {
    // Arrange
    const fixture = await setup(null, "admin");
    http.expectOne("/api/s3-profiles").flush([{ id: 1, name: "Lab", bucket: "test", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.title = "My model";
    page.sourceKind = "s3_repository";
    page.profileId = 1;
    page.sourcePath = "old";
    // Act
    page.checkSource();
    page.sourcePath = "repo";
    page.checkSource(0);
    await fixture.whenStable();
    const check = http.expectOne((req) => req.url === "/api/preparation/handoff-source-check");

    check.flush({ versioned: false, require_s3_versioning: true });
    fixture.detectChanges();
    const blocked = page.sourceBlocked;
    const guidance = fixture.nativeElement.textContent;
    await page.submit();

    page.checkSource(0);
    await fixture.whenStable();
    http
      .expectOne((req) => req.url === "/api/preparation/handoff-source-check")
      .flush({ versioned: false, require_s3_versioning: false });
    fixture.detectChanges();
    // Assert
    expect(check.request.body.path).toBe("repo");
    expect(blocked).toBeTrue();
    expect(guidance).toContain("Settings → Model preparation");
    http.expectNone("/api/preparation/handoff-captures");
    expect(page.sourceBlocked).toBeFalse();
    expect(fixture.nativeElement.textContent).toContain("Model source verified.");
    expect(
      fixture.nativeElement.querySelector('[aria-label="Model object path help"]'),
    ).toBeTruthy();
    expect(page.title).toBe("My model");
  });

  it("defers verification on older servers without showing a versioning error", async () => {
    // Arrange
    const fixture = await setup(null, "member", false);
    http.expectOne("/api/s3-profiles").flush([{ id: 1, name: "Lab", bucket: "test", prefix: "" }]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.profileId = 1;
    page.sourceKind = "s3";
    page.sourcePath = "iris.onnx";
    // Act
    page.checkSource(0);
    http
      .expectOne("/api/preparation/handoff-source-check")
      .flush({ detail: "Not Found" }, { status: 404, statusText: "Not Found" });
    fixture.detectChanges();
    // Assert
    expect(page.sourceBlocked).toBeFalse();
    expect(fixture.nativeElement.textContent).toContain("when you submit");
    expect(fixture.nativeElement.textContent).not.toContain("Enable versioning");
  });

  it("explains how to submit a folder entered as a file", async () => {
    // Arrange
    const fixture = await setup();
    http.expectOne("/api/s3-profiles").flush([]);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.profileId = 1;
    page.sourceKind = "s3";
    page.sourcePath = "model_repository/";
    // Act
    page.checkSource(0);
    // Assert
    expect(page.sourceBlocked).toBeTrue();
    expect(page.checkError()).toContain("Triton repository folder");
  });

  it("keeps the empty form free of verification messages", async () => {
    // Arrange
    const fixture = await setup(null, "member", false);
    http.expectOne("/api/s3-profiles").flush([]);

    // Act
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.querySelector(".source-note")).toBeNull();
    expect(fixture.nativeElement.textContent).not.toContain("Model source verified.");
  });

  it("shows the source form with no team picker", async () => {
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "test" }]);
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Submit model");
    expect(fixture.componentInstance.profileId).toBe(1);
    expect(fixture.nativeElement.querySelector("#check-question")).toBeNull();
    expect(fixture.nativeElement.querySelector('[type="submit"]').textContent).toContain("Submit");
    expect(fixture.nativeElement.querySelector('[name="team"]')).toBeNull();
  });
  it("submits one capture from the rendered handoff form", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    await fixture.whenStable();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const form = fixture.nativeElement.querySelector("form") as HTMLFormElement;
    const button = form.querySelector<HTMLButtonElement>('button[type="submit"]')!;
    const initiallyDisabled = button.disabled;
    const loader = TestbedHarnessEnvironment.loader(fixture);
    const profile = await loader.getHarness(
      MatSelectHarness.with({ selector: '[name="profile"]' }),
    );

    // Act
    const sourceType = await loader.getHarness(
      MatSelectHarness.with({ selector: '[name="sourceKind"]' }),
    );
    expect(await sourceType.getValueText()).toBe("Triton repository folder");
    await sourceType.open();
    await sourceType.clickOptions({ text: /Single file or archive/ });
    await profile.open();
    await profile.clickOptions({ text: /Lab/ });
    for (const [name, value] of [
      ["title", "Street detector"],
      ["source", "street/model.onnx"],
    ]) {
      const input = form.querySelector<HTMLInputElement>(`input[name="${name}"]`)!;
      input.value = value;
      input.dispatchEvent(new Event("input"));
    }
    fixture.detectChanges();
    const checking = button.disabled;
    fixture.componentInstance.checkSource(0);
    const check = http.expectOne("/api/preparation/handoff-source-check");

    check.flush({ versioned: false, require_s3_versioning: true });
    fixture.detectChanges();
    const blockedMessage = form.textContent;
    const blocked = button.disabled;
    fixture.componentInstance.checkSource(0);
    http
      .expectOne("/api/preparation/handoff-source-check")
      .flush({ versioned: true, require_s3_versioning: true });
    fixture.detectChanges();
    const verified = button.disabled;
    button.click();

    // Assert
    expect(initiallyDisabled).toBeTrue();
    expect(checking).toBeTrue();
    expect(check.request.body.kind).toBe("s3");
    expect(blockedMessage).toContain("Ask an administrator");
    expect(blocked).toBeTrue();
    expect(verified).toBeFalse();
    const capture = http.expectOne("/api/preparation/handoff-captures");
    expect(capture.request.method).toBe("POST");
    expect(capture.request.body.title).toBe("Street detector");
    expect(capture.request.body.source.path).toBe("street/model.onnx");
    capture.flush({}, { status: 400, statusText: "Invalid fixture" });
    await fixture.whenStable();
  });
  it("offers existing handoffs by name without asking for IDs or revision numbers", async () => {
    // Arrange
    const fixture = await setup();
    http.expectOne("/api/s3-profiles").flush([]);
    await fixture.whenStable();
    fixture.detectChanges();
    const host = fixture.nativeElement as HTMLElement;
    fixture.componentInstance.sourceKind = "s3";
    fixture.detectChanges();
    const picker = host.querySelector("app-handoff-picker details") as HTMLDetailsElement;
    http.expectNone((req) => req.url.endsWith("/queue"));

    // Act
    picker.open = true;
    picker.dispatchEvent(new Event("toggle"));
    const request = http.expectOne((req) => req.url.endsWith("/queue"));
    request.flush([
      {
        task: { id: "task-1", title: "Prepare Iris", created_at: receipt.created_at },
        source: { handoff_id: receipt.id },
        submitter_name: "Alex",
      },
    ]);
    fixture.detectChanges();

    // Assert
    expect(request.request.params.get("view")).toBe("handoffs");
    expect(picker.textContent).toContain("Prepare Iris");
    expect(picker.textContent).toContain("Alex");
    expect(picker.querySelector("a")?.getAttribute("href")).toBe(
      "/preparation/handoffs/new?previous=receipt-1",
    );
  });

  it("submits explicit inputs and keeps the same identity after a retry", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    const page = fixture.componentInstance;
    page.title = "Iris";
    page.profileId = 1;
    page.sourceKind = "s3";
    page.sourcePath = "iris.onnx";
    page.previousHandoffId = "previous-receipt";
    page.breakingApiChange = true;
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    const resolvePrevious = async () => {
      http.expectOne("/api/preparation/handoffs/previous-receipt").flush({
        ...receipt,
        request: {
          ...receipt.request,
          origin: { installation_id: "mlflow-lab", record_id: "models:/m-old" },
        },
      });
      await Promise.resolve();
    };
    let pending = page.submit();
    await resolvePrevious();
    const first = http.expectOne("/api/preparation/handoff-captures");
    const identity = first.request.body.origin;
    const key = first.request.headers.get("Idempotency-Key");
    first.flush({ detail: "Please retry" }, { status: 503, statusText: "Unavailable" });
    await pending;
    const busyAfterFailure = page.busy();

    // Act
    pending = page.submit();
    await resolvePrevious();
    const retry = http.expectOne("/api/preparation/handoff-captures");
    retry.flush({
      id: "capture-1",
      state: "succeeded",
      message: "",
      result: { handoff_id: receipt.id },
    });
    await pending;

    // Assert
    expect(first.request.body.breaking_api_change).toBeTrue();
    expect(first.request.body.dataset).toBeNull();
    expect(first.request.body.previous_handoff_id).toBe("previous-receipt");
    expect(busyAfterFailure).toBeFalse();
    expect(identity.installation_id).toBe("mlflow-lab");
    expect(retry.request.body.origin).toEqual(identity);
    expect(retry.request.headers.get("Idempotency-Key")).toBe(key);
    expect(retry.request.body.revision).toBe(first.request.body.revision);
    expect(retry.request.body.previous_handoff_id).toBe("previous-receipt");
    expect(navigate).toHaveBeenCalledWith(["/preparation/handoffs", "receipt-1"]);
  });

  it("clears the original receipt and revision when starting over on the same route", async () => {
    // Arrange
    const fixture = await setup(null, "member", true, receipt.id);
    http.expectOne("/api/s3-profiles").flush([]);
    http.expectOne("/api/preparation/handoffs/" + receipt.id).flush(receipt);
    await fixture.whenStable();
    const page = fixture.componentInstance;
    expect(page.original()?.id).toBe(receipt.id);
    expect(page.sourceKind).toBe("s3");

    // Act
    page.newSubmission();
    query.next(convertToParamMap({}));
    http.expectOne("/api/s3-profiles").flush([]);
    http
      .expectOne("/api/preparation/handoff-submission-policy")
      .flush({ require_s3_versioning: true });
    await fixture.whenStable();

    // Assert
    expect(page.original()).toBeNull();
    expect(page.sourceKind).toBe("s3_repository");
    expect(page.revision).toMatch(/^revision-[a-f0-9]{32}$/);
    expect(page.originalId).toBe("");
    expect(page.previousHandoffId).toBe("");
    expect(page.title).toBe("");
  });

  it("starts an unchanged new submission with a fresh key after cancellation", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    const page = fixture.componentInstance;
    page.title = "Iris";
    page.profileId = 1;
    page.sourceKind = "s3";
    page.sourcePath = "iris.onnx";
    spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    let pending = page.submit();
    const first = http.expectOne("/api/preparation/handoff-captures");
    const key = first.request.headers.get("Idempotency-Key");
    const body = first.request.body;
    first.flush({ id: "old-job", state: "pending", message: "", result: {} });
    await pending;
    pending = page.captureAction("cancel");
    http
      .expectOne("/api/operations/old-job/cancel")
      .flush({ id: "old-job", state: "cancelled", message: "", result: {} });
    await pending;
    fixture.detectChanges();
    const link = Array.from(fixture.nativeElement.querySelectorAll("a")) as HTMLAnchorElement[];
    // Act
    link.find((item) => item.textContent?.trim() === "New submission")!.click();
    page.checkSource(0);
    http
      .expectOne("/api/preparation/handoff-source-check")
      .flush({ versioned: true, require_s3_versioning: true });
    pending = page.submit();
    const fresh = http.expectOne("/api/preparation/handoff-captures");
    // Assert
    expect(fresh.request.body.revision).not.toBe(body.revision);
    expect(fresh.request.body).toEqual({ ...body, revision: fresh.request.body.revision });
    expect(fresh.request.headers.get("Idempotency-Key")).not.toBe(key);
    fresh.flush({
      id: "new-job",
      state: "succeeded",
      message: "",
      result: { handoff_id: "receipt-1" },
    });
    await pending;
  });

  for (const [missing, action] of [
    ["evaluation_dataset", "Add test data"],
    ["license_review", "Update test data"],
  ]) {
    it(`shows only the appropriate evaluation action when missing ${missing}`, async () => {
      // Arrange
      const fixture = await setup(receipt.id);
      const response = http.expectOne("/api/preparation/handoffs/" + receipt.id);

      // Act
      response.flush({
        ...receipt,
        can_update_test_data: true,
        requirements: { require_model_validation: true, require_s3_versioning: false },
        task: { ...receipt.task, missing_inputs: [missing] },
      });
      await fixture.whenStable();
      fixture.detectChanges();

      // Assert
      const host = fixture.nativeElement as HTMLElement;
      const links = Array.from(host.querySelectorAll('a[href*="evaluation=1"]'));
      expect(links.map((link) => link.textContent?.trim())).toEqual([action]);
      expect(host.textContent?.includes("Add test data before publishing")).toBe(
        missing === "evaluation_dataset",
      );
    });
  }

  it("allows optional test data without a warning", async () => {
    // Arrange
    const fixture = await setup(receipt.id);
    const response = http.expectOne("/api/preparation/handoffs/" + receipt.id);

    // Act
    response.flush({
      ...receipt,
      can_update_test_data: true,
      requirements: { require_model_validation: false },
    });
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    expect(host.textContent).not.toContain("Missing information");
    expect(host.textContent).toContain("Add test data");
  });
  it("renders missing inputs, pinned object version, and consistent navigation actions", async () => {
    // Arrange
    const fixture = await setup("receipt-1");
    http.expectOne("/api/preparation/handoffs/receipt-1").flush(receipt);

    // Act
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    const text = host.textContent ?? "";
    const breadcrumbs = host.querySelector('nav[aria-label="Breadcrumb"]');
    expect(text).toContain("Missing information");
    expect(text).toContain("Evaluation dataset");
    expect(text).toContain("v1");
    expect(text).not.toContain("task-1");
    expect(text).not.toContain("receipt-1");
    expect(breadcrumbs?.querySelector('a[href="/preparation"]')?.textContent?.trim()).toBe(
      "Engineering queue",
    );
    expect(
      breadcrumbs?.querySelector('a[href="/preparation/tasks/task-1"]')?.textContent?.trim(),
    ).toBe("Iris");
    expect(
      host
        .querySelector('.header-actions a[href="/preparation/handoffs/new"]')
        ?.textContent?.trim(),
    ).toBe("Submit model");
    expect(
      host.querySelector('.actions a[href="/preparation/tasks/task-1"]')?.textContent?.trim(),
    ).toBe("Open task");
    expect(text).not.toContain("Build serving image");
    expect(text).not.toContain("Assign to me");
    expect(text).not.toContain("Open task workspace");
    expect(host.querySelector("article details")?.hasAttribute("open")).toBeFalse();
    expect(host.querySelector('a[href="/preparation/handoffs/previous-receipt"]')).not.toBeNull();
  });
  it("hides submission and revision links on a read-only receipt", async () => {
    const fixture = await setup(receipt.id, "viewer");
    http.expectOne("/api/preparation/handoffs/" + receipt.id).flush({
      ...receipt,
      task: { ...receipt.task, missing_inputs: [] },
    });
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".header-actions a")).toBeNull();
  });

  for (const staleResult of ["success", "failure"]) {
    it(`ignores stale refresh ${staleResult} after navigation to another receipt`, async () => {
      const fixture = await setup(receipt.id);
      const page = fixture.componentInstance;
      const endpoint = "/api/preparation/handoffs/";
      http.expectOne(endpoint + receipt.id).flush(receipt);
      await fixture.whenStable();
      page.reloadReceipt();
      const refresh = http.expectOne(endpoint + receipt.id);
      params.next(convertToParamMap({ handoffId: "next" }));
      const next = http.expectOne(endpoint + "next");
      if (staleResult === "success") {
        next.flush({ ...receipt, id: "next" });
        await Promise.resolve();
        refresh.flush(receipt);
      } else {
        refresh.flush({}, { status: 500, statusText: "Failed" });
        await Promise.resolve();
        expect(page.busy()).toBeTrue();
        next.flush({ ...receipt, id: "next" });
      }
      await fixture.whenStable();
      expect(page.receipt()?.id).toBe("next");
      expect(page.error()).toBe("");
      expect(page.busy()).toBeFalse();
    });
  }
  it("does not load source profiles or submit for viewers", async () => {
    const fixture = await setup(null, "viewer");
    await fixture.componentInstance.submit();
    fixture.detectChanges();
    http.expectNone("/api/s3-profiles");
    http.expectNone("/api/preparation/handoff-captures");
    expect(fixture.nativeElement.textContent).toContain("requires member or administrator access");
  });
  it("keeps access errors visible without rendering receipt content", async () => {
    const fixture = await setup("private");
    http
      .expectOne("/api/preparation/handoffs/private")
      .flush(
        { detail: "Preparation task access denied" },
        { status: 403, statusText: "Forbidden" },
      );
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('[role="alert"]').textContent).toContain(
      "access denied",
    );
    expect(fixture.componentInstance.receipt()).toBeNull();
  });
  it("claims using the current revision and reloads the receipt", async () => {
    const fixture = await setup("receipt-1");
    http.expectOne("/api/preparation/handoffs/receipt-1").flush({
      ...receipt,
      can_claim: true,
      task: { ...receipt.task, revision: 4, assignee_user_id: null },
    });
    await fixture.whenStable();
    const pending = fixture.componentInstance.claimTask();
    const claim = http.expectOne("/api/preparation-tasks/task-1/claim");
    expect(claim.request.body.expected_revision).toBe(4);
    claim.flush({});
    await Promise.resolve();
    http.expectOne("/api/preparation/handoffs/receipt-1").flush({
      ...receipt,
      task: { ...receipt.task, revision: 5, assignee_user_id: 2 },
    });
    await pending;
    expect(fixture.componentInstance.receipt()?.task.assignee_user_id).toBe(2);
  });
  it("previews actual input storage before creating with the chosen capacity", async () => {
    // Arrange
    const fixture = await setup("receipt-1");
    http
      .expectOne("/api/preparation/handoffs/receipt-1")
      .flush({ ...receipt, can_open_workspace: true });
    await fixture.whenStable();
    const page = fixture.componentInstance;
    spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    // Act
    const preview = page.prepareWorkspace();
    http.expectOne("/api/preparation/tasks/task-1/workspace-sizing").flush({
      input_bytes: 16 * 1073741824,
      recommended_gib: 24,
      maximum_gib: 50,
      existing_storage_size: null,
      default_image: "registry.test/default:1",
    });
    await preview;
    fixture.detectChanges();
    const options = fixture.debugElement.query(By.directive(TaskWorkspaceOptionsComponent))
      .componentInstance as TaskWorkspaceOptionsComponent;
    // Assert
    expect(options.draft().storage).toBe(24);
    expect(options.draft().image).toBe("registry.test/default:1");
    expect(options.draft().gpu).toBe(0);
    http.expectNone("/api/preparation/tasks/task-1/workspace");
    // Act
    options.draft.set({
      storage: 30,
      image: "registry.test/converter:2",
      gpu: 1,
      cpu: 1.5,
      memory: 4096,
    });
    options.confirm();
    const request = http.expectOne("/api/preparation/tasks/task-1/workspace");
    const body = request.request.body;
    request.flush({ workspace: { id: 42 } });
    await fixture.whenStable();
    // Assert
    expect(body).toEqual({
      workspace: {
        storage_size: "30Gi",
        image: "registry.test/converter:2",
        gpu_count: 1,
        cpu: "1500m",
        memory: "4096Mi",
      },
    });
  });
  it("blocks workspace creation when the estimate exceeds the admin maximum", async () => {
    // Arrange
    const fixture = await setup("receipt-1");
    http
      .expectOne("/api/preparation/handoffs/receipt-1")
      .flush({ ...receipt, can_open_workspace: true });
    await fixture.whenStable();
    const page = fixture.componentInstance;
    page.workspaceSizing.set({
      input_bytes: 40 * 1073741824,
      recommended_gib: 60,
      maximum_gib: 50,
      existing_storage_size: null,
      default_image: "registry.test/default:1",
    });
    fixture.detectChanges();
    const options = fixture.debugElement.query(By.directive(TaskWorkspaceOptionsComponent))
      .componentInstance as TaskWorkspaceOptionsComponent;
    // Act
    options.confirm();
    // Assert
    expect(options.valid()).toBeFalse();
    http.expectNone("/api/preparation/tasks/task-1/workspace");
  });
  it("shows saved workspace resources and reopens without sending overrides", async () => {
    // Arrange
    const fixture = await setup("receipt-1");
    http
      .expectOne("/api/preparation/handoffs/receipt-1")
      .flush({ ...receipt, can_open_workspace: true });
    await fixture.whenStable();
    spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    fixture.componentInstance.workspaceSizing.set({
      input_bytes: 10,
      recommended_gib: 6,
      maximum_gib: 50,
      existing_storage_size: "10Gi",
      default_image: "registry.test/default:1",
      existing_image: "registry.test/converter:2",
      existing_gpu_count: 1,
      existing_cpu: "1500m",
      existing_memory: "4096Mi",
    });
    fixture.detectChanges();
    const settings = fixture.debugElement.query(By.directive(TaskWorkspaceOptionsComponent))
      .nativeElement as HTMLElement;

    // Act
    settings.querySelector("button")?.click();
    const request = http.expectOne("/api/preparation/tasks/task-1/workspace");
    request.flush({ workspace: { id: 42 } });
    await fixture.whenStable();

    // Assert
    expect(settings.textContent).toContain("registry.test/converter:2");
    expect(settings.textContent).toContain("GPUs: 1");
    expect(settings.textContent).toContain("CPU: 1500m");
    expect(settings.textContent).toContain("RAM: 4096Mi");
    expect(settings.querySelector("input")).toBeNull();
    expect(request.request.body).toEqual({});
  });
  it("opens the task workspace and navigates to its exact instance", async () => {
    const fixture = await setup("receipt-1");
    http
      .expectOne("/api/preparation/handoffs/receipt-1")
      .flush({ ...receipt, can_open_workspace: true });
    await fixture.whenStable();
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    const pending = fixture.componentInstance.openWorkspace();
    http.expectOne("/api/preparation/tasks/task-1/workspace").flush({ workspace: { id: 42 } });
    await pending;
    expect(navigate).toHaveBeenCalledWith(["/workspaces"], { queryParams: { workspace: 42 } });
  });
  it("shows assignment revocation errors and permits retry", async () => {
    const fixture = await setup("receipt-1");
    http
      .expectOne("/api/preparation/handoffs/receipt-1")
      .flush({ ...receipt, can_open_workspace: true });
    await fixture.whenStable();
    const pending = fixture.componentInstance.openWorkspace();
    http
      .expectOne("/api/preparation/tasks/task-1/workspace")
      .flush(
        { detail: "Only the current eligible assignee may open this task workspace" },
        { status: 403, statusText: "Forbidden" },
      );
    await pending;
    expect(fixture.componentInstance.error()).toContain("current eligible assignee");
    expect(fixture.componentInstance.busy()).toBeFalse();
  });
  it("submits a repository folder while keeping evaluation inputs as individual objects", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "test" }]);
    const page = fixture.componentInstance;
    page.profileId = 1;
    page.title = "Generated Triton repository";
    page.sourceKind = "s3_repository";
    page.sourcePath = " repositories/iris/ ";
    page.checkSource(0);
    http
      .expectOne((req) => req.url === "/api/preparation/handoff-source-check")
      .flush({ versioned: true, require_s3_versioning: true });
    page.showTestData.set(true);
    page.datasetPath = "evaluation/data.csv";
    page.baselinePath = "evaluation/baseline.json";
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);

    // Act
    const pending = page.submit();
    const submission = http.expectOne("/api/preparation/handoff-captures");
    const body = submission.request.body;
    submission.flush({
      id: "capture-1",
      state: "succeeded",
      message: "",
      result: { handoff_id: receipt.id },
    });
    await pending;

    // Assert
    expect(body.source).toEqual({
      kind: "s3_repository",
      profile_id: 1,
      path: "repositories/iris/",
    });
    expect(body.dataset).toEqual({ kind: "s3", profile_id: 1, path: "evaluation/data.csv" });
    expect(body.baseline.kind).toBe("s3");
    expect(navigate).toHaveBeenCalledWith(["/preparation/handoffs", "receipt-1"]);
  });

  it("renders repository files with their exact versions and inventory hash", async () => {
    // Arrange
    const fixture = await setup("receipt-1");
    http.expectOne("/api/preparation/handoffs/receipt-1").flush({
      ...receipt,
      request: { ...receipt.request, source: { kind: "s3_repository" } },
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
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    const text = fixture.nativeElement.textContent;
    for (const expected of [
      "config-v1",
      "model-v2",
      "sha256:inventory",
      "iris/1/model.onnx",
      "/inputs/verified/source",
    ]) {
      expect(text).toContain(expected);
    }
  });
  it("shows queued capture progress and allows cancellation without holding the submission request", async () => {
    // Arrange
    const fixture = await setup();
    http
      .expectOne("/api/s3-profiles")
      .flush([{ id: 1, name: "Lab", bucket: "models", prefix: "" }]);
    const page = fixture.componentInstance;
    page.title = "Large model";
    page.profileId = 1;
    page.sourceKind = "s3";
    page.sourcePath = "model.onnx";
    const navigate = spyOn(TestBed.inject(Router), "navigate").and.resolveTo(true);
    // Act
    const pending = page.submit();
    const request = http.expectOne("/api/preparation/handoff-captures");
    const key = request.request.headers.get("Idempotency-Key");
    request.flush({ id: "job-1", state: "pending", message: "Queued", result: {} });
    await pending;
    fixture.detectChanges();
    // Assert
    expect(key?.length).toBe(64);
    expect(page.busy()).toBeFalse();
    expect(fixture.nativeElement.textContent).toContain("Model capture: pending");
    expect(fixture.nativeElement.textContent).toContain("Cancel capture");
    expect(fixture.nativeElement.querySelector("form")).toBeNull();
    expect(navigate).toHaveBeenCalledWith(
      [],
      jasmine.objectContaining({ queryParams: { capture: "job-1" } }),
    );
    fixture.destroy();
  });
});
