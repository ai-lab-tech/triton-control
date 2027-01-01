import { HttpErrorResponse } from "@angular/common/http";
import { trainingMetricLabel } from "../../shared/training-metric";
import { HandoffPageComponent } from "../handoffs/handoff-page.component";
import { verifiedInputs, hasUnversionedInputs } from "../handoffs/handoff-view";
import { HandoffReceipt } from "../handoffs/handoffs-api.service";
import { releaseProgress } from "./release-progress";
import { TASK_WORKSPACE_DELETED } from "../../shared/workspace-directory.service";
import { ClipboardModule } from "@angular/cdk/clipboard";
import { PublishDestinationsComponent } from "../publication/publish-destinations.component";
import {
  Component,
  computed,
  DestroyRef,
  ElementRef,
  HostListener,
  NgZone,
  ViewChild,
  inject,
  signal,
} from "@angular/core";
import { DatePipe, DecimalPipe, JsonPipe, NgTemplateOutlet } from "@angular/common";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import {
  AnswerDecision,
  PreparationApiService,
  missingTestInputs,
  Overview,
  Attempt,
  TaskEvent,
  SnapshotReceipt,
  WorkspaceValidation,
} from "./preparation-api.service";
import {
  HandoffsApiService,
  TaskWorkspaceOptions,
  WorkspaceSizing,
} from "../handoffs/handoffs-api.service";
import { BuildsApiService, TaskBuild, buildLabel } from "../builds/builds-api.service";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { AnswerReviewComponent, reviewFor } from "./answer-review.component";
import { ValidationMetricPipe } from "./validation-metric.pipe";
import { ValidationRunsComponent, criterionOperator } from "./validation-runs.component";
import { TaskWorkspaceOptionsComponent } from "../handoffs/task-workspace-options.component";

@Component({
  selector: "app-preparation-detail",
  standalone: true,
  imports: [
    HandoffPageComponent,
    ClipboardModule,
    PublishDestinationsComponent,
    DatePipe,
    DecimalPipe,
    AnswerReviewComponent,
    ValidationMetricPipe,
    ValidationRunsComponent,
    JsonPipe,
    NgTemplateOutlet,
    FormsModule,
    RouterLink,
    MatButtonModule,
    TaskWorkspaceOptionsComponent,
  ],
  templateUrl: "./preparation-detail.component.html",
  styleUrls: ["./preparation.scss", "./preparation-detail.component.scss"],
})
export class PreparationDetailComponent {
  readonly trainingMetricLabel = trainingMetricLabel;
  private readonly route = inject(ActivatedRoute);
  readonly queueFilters = Object.fromEntries(
    ["view", "q", "source", "breaking"].map((key) => [
      key,
      this.route.snapshot?.queryParamMap?.get(key),
    ]),
  );
  readonly verifiedInputs = verifiedInputs;
  readonly hasUnversionedInputs = hasUnversionedInputs;
  readonly audit = signal<HandoffReceipt | null>(null);
  readonly auditError = signal("");
  async showAudit(id: string) {
    if (this.audit()) return;
    this.auditError.set("");
    const generation = this.generation;
    try {
      const item = await firstValueFrom(this.workspaces.get(id));
      if (generation === this.generation) this.audit.set(item);
    } catch (e) {
      if (generation === this.generation)
        this.auditError.set(mapApiErrorMessage(e, "Could not load verified files."));
    }
  }
  readonly testsOpen = signal(false);
  @ViewChild("testDialog") set drawer(el: ElementRef<HTMLDialogElement> | undefined) {
    this.testDialog = el?.nativeElement;
    if (el && !el.nativeElement.open && this.testsOpen()) el.nativeElement.showModal();
  }
  testDialog?: HTMLDialogElement;
  editTests() {
    if (!this.canLeave()) return;
    this.testsOpen.set(true);
    if (this.testDialog && !this.testDialog.open) this.testDialog.showModal();
  }
  closeTests() {
    this.testsOpen.set(false);
    if (this.route.snapshot?.queryParamMap?.has("evaluation"))
      void this.router.navigate([], {
        relativeTo: this.route,
        queryParams: { evaluation: null },
        queryParamsHandling: "merge",
        replaceUrl: true,
      });
  }
  readonly inputOptions = [
    ["evaluation_dataset", "Test inputs"],
    ["baseline", "Expected answers"],
    ["acceptance_criteria", "Acceptance criteria"],
    ["model_files", "Model files"],
    ["expected_behavior", "Expected behavior"],
  ];
  toggleInput(key: string, checked: boolean) {
    const keys = new Set(this.missing.split(",").filter(Boolean));
    if (checked) keys.add(key);
    else keys.delete(key);
    this.missing = Array.from(keys).join(",");
  }
  refreshTask() {
    // The full reload tears down the review form and discards unsaved verdicts.
    if (this.pendingReview()) void this.refreshProgress();
    else void this.load();
  }

  publishOpen = false;
  @ViewChild(PublishDestinationsComponent) publishPicker?: PublishDestinationsComponent;
  @ViewChild(AnswerReviewComponent) answerReview?: AnswerReviewComponent;
  @ViewChild("publishDialog") private publishDialog?: ElementRef<HTMLDialogElement>;
  readonly copyStatus = signal<"copied" | "failed" | null>(null);
  private copyResetTimer?: ReturnType<typeof setTimeout>;

  onReleaseCopied(copied: boolean) {
    clearTimeout(this.copyResetTimer);
    this.copyStatus.set(copied ? "copied" : "failed");
    if (copied) this.copyResetTimer = setTimeout(() => this.copyStatus.set(null), 2000);
  }

  hasUnsavedReview(): boolean {
    return !!this.pendingReview() && !!this.answerReview?.hasDrafts();
  }

  @HostListener("window:beforeunload", ["$event"])
  preventDraftLoss(event: BeforeUnloadEvent) {
    if (this.savingReview() || this.hasUnsavedReview()) event.preventDefault();
  }

  canLeave(): boolean {
    return (
      !this.savingReview() &&
      (!this.hasUnsavedReview() || window.confirm("Discard unsaved answer review decisions?"))
    );
  }

  openPublishDestinationDialog() {
    this.publishOpen = true;
    this.publishDialog?.nativeElement.showModal();
  }
  private readonly api = inject(PreparationApiService);
  private readonly workspaces = inject(HandoffsApiService);
  private readonly buildsApi = inject(BuildsApiService);
  private readonly router = inject(Router);
  private generation = 0;
  private id = "";
  readonly entry = signal<Overview | null>(null);
  readonly attempts = signal<Attempt[]>([]);
  readonly events = signal<TaskEvent[]>([]);
  readonly snapshot = signal<SnapshotReceipt | null>(null);
  readonly builds = signal<TaskBuild[]>([]);
  readonly buildsError = signal("");
  readonly moreBuilds = signal(false);
  readonly buildsBusy = signal(false);
  readonly moreAttempts = signal(false);
  readonly moreEvents = signal(false);
  readonly validation = signal<WorkspaceValidation | null>(null);
  readonly validating = signal(false);
  readonly validationError = signal("");
  readonly validationStale = signal(false);
  readonly submittedRun = signal("");
  readonly publishError = signal("");
  optionalTests = false;
  private readonly selection = signal("");
  get selectedValidation() {
    return this.selection();
  }
  private submissionKey = "";
  private validationTimer?: ReturnType<typeof setTimeout>;
  private canReadValidation(item = this.entry()) {
    return (
      !!item?.actions.read_validation && (!item.published_release || item.release_current === false)
    );
  }
  get canRunValidation() {
    const item = this.entry();
    return (
      !!item?.actions.submit_validation &&
      this.canReadValidation(item) &&
      !!this.selectedChoice &&
      !this.busy() &&
      !this.validating() &&
      !this.validationStale() &&
      !this.submittedRun() &&
      !this.selectedChoice.reviewAttempt &&
      !this.releaseProgress(item).running
    );
  }

  openOptionalTests() {
    if (!this.entry()?.actions.submit_validation || this.busy() || this.validating()) return;
    this.optionalTests = true;
    void this.checkValidation();
  }

  async checkValidation(start = false) {
    if (!this.canReadValidation() || this.validating() || (start && !this.canRunValidation)) return;
    clearTimeout(this.validationTimer);
    const generation = this.generation;
    const id = this.id;
    const isCurrent = () => generation === this.generation && this.canReadValidation();
    this.validating.set(true);
    this.validationError.set("");
    try {
      if (start) {
        this.submissionKey ||= crypto.randomUUID();
        const run = await firstValueFrom(
          this.api.validate(id, this.selectedValidation, this.submissionKey),
        );
        if (!isCurrent()) return;
        this.submittedRun.set(run.id);
        this.submissionKey = "";
      }
      const result = await firstValueFrom(this.api.validation(id, this.optionalTests));
      if (!isCurrent()) return;
      this.validationStale.set(false);
      this.validation.set(this.optionalTests ? { ...result, validationRequired: false } : result);
      if (!result.choices.some((choice) => choice.identity === this.selectedValidation))
        this.selectValidation(result.choices[0]?.identity ?? "");
      if (result.attempts.some((run) => run.id === this.submittedRun())) this.submittedRun.set("");
      if (
        this.submittedRun() ||
        result.attempts.some((run) => ["pending", "running"].includes(run.state))
      )
        this.validationTimer = setTimeout(() => void this.checkValidation(), 5000);
    } catch (error) {
      if (isCurrent()) this.validationFailed(error, "Could not check model validation.");
    } finally {
      if (generation === this.generation) this.validating.set(false);
    }
  }
  private validationFailed(error: unknown, fallback: string) {
    this.validationStale.set(true);
    if (error instanceof HttpErrorResponse && [403, 404].includes(error.status)) {
      this.validation.set(null);
      this.submittedRun.set("");
    }
    this.validationError.set(mapApiErrorMessage(error, fallback));
  }
  readonly criterionOperator = criterionOperator;
  get selectedChoice() {
    return this.validation()?.choices.find((c) => c.identity === this.selectedValidation);
  }
  get untestedGroup() {
    const state = this.validation();
    const options = state?.untestedChoices;
    if (state?.validationRequired !== false || this.optionalTests || options?.length !== 1) return;
    if ((options[0].models?.length ?? 0) > 1) return options[0];
    return;
  }
  async publishGroup(item: Overview) {
    const generation = this.generation;
    const choice = this.selectedChoice;
    const untested = this.untestedGroup;
    const identity = untested?.identity ?? choice?.identity;
    const attempt = untested ? null : choice?.passingAttempt;
    const progress = this.releaseProgress(item);
    if (
      this.busy() ||
      this.validating() ||
      this.validationStale() ||
      !!this.submittedRun() ||
      progress.running ||
      !identity ||
      !item.actions.select_destination ||
      !item.publish_destination ||
      (!untested &&
        (!attempt || !progress.passed || (choice?.manifest.startup.models.length ?? 0) < 2))
    )
      return;
    this.busy.set(true);
    this.publishError.set("");
    try {
      const receipt = await this.api.publishGroup(
        this.id,
        item.publish_destination,
        identity,
        attempt ?? null,
      );
      if (generation === this.generation)
        this.entry.set({ ...item, published_release: receipt, release_current: true });
    } catch (error) {
      if (generation === this.generation)
        this.publishError.set(
          mapApiErrorMessage(
            error,
            "Could not publish both models. Check the destination and try again.",
          ),
        );
    } finally {
      if (generation === this.generation) this.busy.set(false);
    }
  }
  readonly hasSelectedRun = computed(() => {
    const identity = this.selectedValidation;
    return (
      !!identity &&
      !!this.validation()?.attempts.some((run) => run.result.manifestDigest === identity)
    );
  });

  readonly matchesTaskModel = computed(() => {
    const source = this.entry()?.source;
    const models = this.selectedChoice?.manifest.startup.models;
    return (
      source?.models.length === 1 &&
      models?.length === 1 &&
      models[0].name === source.models[0] &&
      models[0].versions.length === 1 &&
      models[0].versions[0] === source.model_version
    );
  });
  readonly savingReview = signal(false);
  readonly pendingReview = computed(() =>
    reviewFor(this.selectedChoice, this.validation()?.attempts ?? []),
  );

  async decideReview(answers: AnswerDecision[]) {
    const review = this.pendingReview();
    if (
      !review ||
      answers.length !== review.examples.length ||
      answers.some((answer) => !answer.passed && !answer.comment.trim()) ||
      this.busy() ||
      !this.canReadValidation() ||
      !this.selectedChoice?.canReview ||
      this.validating() ||
      this.validationStale()
    )
      return;
    this.savingReview.set(true);
    this.validating.set(true);
    const generation = this.generation;
    try {
      await firstValueFrom(
        this.api.review(this.id, review.run, review.identity, review.digest, answers),
      );
    } catch (error) {
      if (generation === this.generation)
        this.validationFailed(error, "Could not save your decision.");
      return;
    } finally {
      if (generation === this.generation) {
        this.savingReview.set(false);
        this.validating.set(false);
      }
    }
    if (generation === this.generation) await this.checkValidation();
  }
  changeValidation(picker: HTMLSelectElement) {
    if (picker.value === this.selectedValidation) return;
    if (!this.canLeave()) {
      picker.value = this.selectedValidation;
      return;
    }
    this.selectValidation(picker.value);
  }
  private selectValidation(value: string) {
    this.selection.set(value);
    this.submissionKey = "";
  }
  releaseProgress(item: Overview) {
    return releaseProgress(item, this.validation(), this.selectedValidation, Date.now());
  }
  readonly sizing = signal<WorkspaceSizing | null>(null);
  reason = "";
  missing = "";
  readonly busy = signal(false);
  readonly error = signal("");
  readonly workspaceError = signal("");
  readonly sourceError = signal("");
  readonly buildLabel = buildLabel;
  private refreshingProgress = false;
  private async refreshProgress() {
    const current = this.entry();
    const generation = this.generation;
    if (!current || this.busy() || this.refreshingProgress || document.hidden) return;
    this.refreshingProgress = true;
    try {
      const updated = await firstValueFrom(this.api.overview(current.task.id));
      if (this.generation !== generation || this.entry() !== current) return;
      this.entry.set(updated);
      if (this.canReadValidation(updated)) {
        await this.checkValidation();
      } else {
        clearTimeout(this.validationTimer);
        this.validation.set(null);
        this.validationError.set("");
        this.validationStale.set(false);
        this.submittedRun.set("");
      }
    } catch (error) {
      if (this.generation === generation && this.entry() === current)
        this.error.set(mapApiErrorMessage(error, "Could not refresh task progress."));
    } finally {
      this.refreshingProgress = false;
    }
  }

  constructor() {
    const zone = inject(NgZone);
    const refresh = () => void this.refreshProgress();
    const timer = zone.runOutsideAngular(() => setInterval(refresh, 30000));
    const changes =
      typeof BroadcastChannel === "function" ? new BroadcastChannel(TASK_WORKSPACE_DELETED) : null;
    if (changes)
      changes.onmessage = (event) => {
        if (event.data === this.id) refresh();
      };
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("focus", refresh);
    inject(DestroyRef).onDestroy(() => {
      clearInterval(timer);
      changes?.close();
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("focus", refresh);
      ++this.generation;
      clearTimeout(this.validationTimer);
      clearTimeout(this.copyResetTimer);
    });
    inject(ActivatedRoute)
      .paramMap.pipe(takeUntilDestroyed())
      .subscribe((params) => {
        this.id = params.get("taskId") ?? "";
        void this.load();
      });
  }
  label(value: string): string {
    if (value === "claimed") return "Assigned";
    if (value.startsWith("missing_input:")) {
      return this.label(value.slice("missing_input:".length)) + " missing";
    }
    const text = value.replaceAll("_", " ");
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  sourceLabel(kind: string): string {
    if (kind === "s3_repository") return "S3 repository";
    if (kind === "s3") return "S3 object";
    return this.label(kind);
  }

  updatePublishDestination(item: Overview, name: string) {
    if (this.entry()?.task.id === item.task.id)
      this.entry.set({ ...item, publish_destination: name });
  }

  async load() {
    clearTimeout(this.validationTimer);
    clearTimeout(this.copyResetTimer);
    this.copyStatus.set(null);
    const generation = ++this.generation;
    const id = this.id;
    this.validation.set(null);
    this.savingReview.set(false);
    this.validating.set(false);
    this.validationError.set("");
    this.validationStale.set(false);
    this.submittedRun.set("");
    this.publishError.set("");
    this.optionalTests = false;
    this.selectValidation("");
    this.audit.set(null);
    this.auditError.set("");
    this.testsOpen.set(false);
    this.reason = this.missing = "";
    this.entry.set(null);
    this.snapshot.set(null);
    this.sizing.set(null);
    this.attempts.set([]);
    this.events.set([]);
    this.builds.set([]);
    this.moreBuilds.set(false);
    this.buildsError.set("");
    this.busy.set(true);
    this.error.set("");
    this.workspaceError.set("");
    this.sourceError.set("");
    try {
      const entry = await firstValueFrom(this.api.overview(id));
      if (generation !== this.generation) return;
      this.entry.set(entry);
      if (
        this.route.snapshot?.queryParamMap?.get("evaluation") === "1" &&
        (entry.can_edit_tests || entry.actions.add_test_data)
      )
        this.testsOpen.set(true);
      if (this.canReadValidation(entry)) void this.checkValidation();
      const [attempts, events] = await Promise.all([
        firstValueFrom(this.api.attempts(id)),
        firstValueFrom(this.api.events(id)),
      ]);
      if (generation !== this.generation) return;
      this.attempts.set(attempts);
      this.events.set(events);
      this.moreAttempts.set(attempts.length === 50);
      this.moreEvents.set(events.length === 50);
      if (entry.source.snapshot_id) {
        try {
          const snapshot = await firstValueFrom(this.api.snapshot(entry.source.snapshot_id));
          if (generation === this.generation) this.snapshot.set(snapshot);
        } catch (error) {
          if (generation === this.generation)
            this.sourceError.set(mapApiErrorMessage(error, "Could not inspect snapshot."));
        }
      }
    } catch (error) {
      if (generation === this.generation)
        this.error.set(mapApiErrorMessage(error, "Could not load preparation task."));
    } finally {
      if (generation === this.generation) this.busy.set(false);
    }
  }
  validInformation() {
    const names = this.missing.split(",").map((name) => name.trim());
    return (
      !!this.reason.trim() &&
      this.reason.trim().length <= 2000 &&
      names.length <= 50 &&
      names.every((name) => /^[a-z][a-z0-9_]{0,79}$/.test(name))
    );
  }
  async action(action: "claim" | "release-claim" | "request-information", testsOnly = false) {
    const entry = this.entry();
    const gaps = entry && testsOnly ? missingTestInputs(entry.task) : [];
    const allowed =
      entry &&
      (action === "claim"
        ? entry.actions.claim
        : action === "release-claim"
          ? entry.actions.release
          : entry.actions.request_information);
    if (
      !entry ||
      !allowed ||
      this.busy() ||
      (action === "request-information" &&
        (testsOnly ? entry.test_data_requested || !gaps.length : !this.validInformation())) ||
      !this.canLeave()
    )
      return;
    const generation = this.generation;
    this.busy.set(true);
    this.error.set("");
    let message = "";
    try {
      await firstValueFrom(
        this.api.action(
          entry.task,
          action,
          action === "request-information"
            ? {
                reason: testsOnly
                  ? "Please add the missing test data to this handoff."
                  : this.reason.trim(),
                missing_inputs: testsOnly
                  ? gaps
                  : [...new Set(this.missing.split(",").map((name) => name.trim()))],
              }
            : {},
        ),
      );
    } catch (error) {
      message = mapApiErrorMessage(
        error,
        "Task changed or access was revoked. Reload before retrying.",
      );
    }
    if (generation !== this.generation) return;
    await this.load();
    if (message) this.error.set(message);
  }
  async more(kind: "attempts" | "events") {
    if (this.busy()) return;
    const generation = this.generation;
    this.busy.set(true);
    try {
      if (kind === "attempts") {
        const rows = await firstValueFrom(this.api.attempts(this.id, this.attempts().length));
        if (generation === this.generation) {
          this.attempts.update((old) => [...old, ...rows]);
          this.moreAttempts.set(rows.length === 50);
        }
      } else {
        const rows = await firstValueFrom(this.api.events(this.id, this.events().length));
        if (generation === this.generation) {
          this.events.update((old) => [...old, ...rows]);
          this.moreEvents.set(rows.length === 50);
        }
      }
    } catch (error) {
      if (generation === this.generation)
        this.error.set(mapApiErrorMessage(error, "Could not load history."));
    } finally {
      if (generation === this.generation) this.busy.set(false);
    }
  }
  async loadBuilds() {
    if (this.buildsBusy()) return;
    const generation = this.generation;
    this.buildsBusy.set(true);
    this.buildsError.set("");
    try {
      const rows = await firstValueFrom(this.buildsApi.list(this.id, this.builds().length));
      if (generation === this.generation) {
        this.builds.update((old) => [...old, ...rows]);
        this.moreBuilds.set(rows.length === 50);
      }
    } catch (error) {
      if (generation === this.generation)
        this.buildsError.set(
          mapApiErrorMessage(error, "Build history is unavailable for this account."),
        );
    } finally {
      this.buildsBusy.set(false);
    }
  }
  private showWorkspaceError(error: unknown) {
    const message = mapApiErrorMessage(error, "Try opening the workspace again.");
    this.workspaceError.set(
      message === "Source profile is unavailable"
        ? "The S3 profile for this task’s model source is unavailable. Ask an administrator to check it in S3 Profiles."
        : message,
    );
  }
  async prepareWorkspace() {
    if (!this.entry()?.actions.open_workspace || this.busy()) return;
    const generation = this.generation;
    this.busy.set(true);
    this.workspaceError.set("");
    try {
      const sizing = await firstValueFrom(this.workspaces.workspaceSizing(this.id));
      if (generation === this.generation) {
        this.sizing.set(sizing);
      }
    } catch (error) {
      if (generation === this.generation) this.showWorkspaceError(error);
    } finally {
      if (generation === this.generation) this.busy.set(false);
    }
  }
  async openWorkspace(options?: TaskWorkspaceOptions) {
    if (!this.entry()?.actions.open_workspace || this.busy()) return;
    const generation = this.generation;
    this.busy.set(true);
    this.workspaceError.set("");
    try {
      const result = await firstValueFrom(this.workspaces.openWorkspace(this.id, options));
      if (generation === this.generation)
        await this.router.navigate(["/workspaces"], {
          queryParams: { workspace: result.workspace.id },
        });
    } catch (error) {
      if (generation === this.generation) this.showWorkspaceError(error);
    } finally {
      if (generation === this.generation) this.busy.set(false);
    }
  }
}
