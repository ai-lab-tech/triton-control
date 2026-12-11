import { ClipboardModule } from "@angular/cdk/clipboard";
import { PublishDestinationsComponent } from "../publication/publish-destinations.component";
import { Component, DestroyRef, ElementRef, ViewChild, inject, signal } from "@angular/core";
import { DatePipe, JsonPipe, NgTemplateOutlet } from "@angular/common";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import {
  PreparationApiService,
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
import { TaskWorkspaceOptionsComponent } from "../handoffs/task-workspace-options.component";

@Component({
  selector: "app-preparation-detail",
  standalone: true,
  imports: [
    ClipboardModule,
    PublishDestinationsComponent,
    DatePipe,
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
  publishOpen = false;
  @ViewChild(PublishDestinationsComponent) publishPicker?: PublishDestinationsComponent;
  @ViewChild("publishDialog") private publishDialog?: ElementRef<HTMLDialogElement>;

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
  selectedValidation = "";
  private submissionKey = "";
  private validationTimer?: ReturnType<typeof setTimeout>;
  async checkValidation(start = false) {
    if (this.validating()) return;
    clearTimeout(this.validationTimer);
    const generation = this.generation;
    const id = this.id;
    this.validating.set(true);
    this.validationError.set("");
    try {
      if (start) {
        this.submissionKey ||= crypto.randomUUID();
        await firstValueFrom(this.api.validate(id, this.selectedValidation, this.submissionKey));
        if (generation !== this.generation) return;
        this.submissionKey = "";
      }
      const result = await firstValueFrom(this.api.validation(id));
      if (generation !== this.generation) return;
      this.validation.set(result);
      if (!result.choices.some((choice) => choice.identity === this.selectedValidation))
        this.selectValidation(result.choices[0]?.identity ?? "");
      if (result.attempts.some((run) => !["succeeded", "failed", "cancelled"].includes(run.state)))
        this.validationTimer = setTimeout(() => void this.checkValidation(), 5000);
    } catch (error) {
      if (generation === this.generation)
        this.validationError.set(mapApiErrorMessage(error, "Could not check model validation."));
    } finally {
      if (generation === this.generation) this.validating.set(false);
    }
  }
  selectValidation(value: string) {
    this.selectedValidation = value;
    this.submissionKey = "";
  }
  releaseProgress(item: Overview) {
    const state = this.validation();
    const receipt = item.published_release;
    const choice = state?.choices.find((option) => option.identity === this.selectedValidation);
    const attempt = state?.attempts.find((run) => run.id === choice?.passingAttempt);
    const envelope = attempt?.result["envelope"] as { validUntil?: string } | undefined;
    const passed = !!choice?.passingAttempt && Date.parse(envelope?.validUntil ?? "") > Date.now();
    const skipped = receipt
      ? receipt.validation === "not_tested"
      : state?.validationRequired === false;
    const steps = [
      { label: "Model import", done: !!receipt || !!item.candidates.length },
      { label: "Destination", done: !!receipt || !!item.publish_destination },
    ];
    if (!skipped) steps.push({ label: "Validation", done: !!receipt || passed });
    steps.push({ label: "Publication", done: !!receipt });
    let next = "";
    if (!receipt) {
      if (item.task.state === "cancelled") next = "Task cancelled.";
      else if (!steps[0].done && !item.actions.open_workspace && item.task.missing_inputs.length)
        next = "Provide the missing inputs listed under Input readiness.";
      else if (!steps[0].done)
        next = skipped
          ? "Publishing this folder is not available yet."
          : "Testing this folder is not available yet.";
      else if (!steps[1].done) next = "Choose a publish destination.";
      else if (state?.missing.length) next = state.missing.join(" ");
      else if (state && (skipped ? state.untestedChoices?.length : passed))
        next = "Choose Publish model in the task workspace.";
      else if (state?.attempts.some((run) => ["pending", "running"].includes(run.state)))
        next = "Validation in progress.";
      else if (state?.choices.length) next = "Validate the model before publishing.";
    }
    return { steps, completed: steps.filter((step) => step.done).length, skipped, next };
  }
  readonly sizing = signal<WorkspaceSizing | null>(null);
  reason = "";
  missing = "";
  readonly busy = signal(false);
  readonly error = signal("");
  readonly workspaceError = signal("");
  readonly sourceError = signal("");
  readonly buildLabel = buildLabel;
  constructor() {
    inject(DestroyRef).onDestroy(() => {
      ++this.generation;
      clearTimeout(this.validationTimer);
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
    const generation = ++this.generation;
    const id = this.id;
    this.validation.set(null);
    this.validating.set(false);
    this.validationError.set("");
    this.selectValidation("");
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
      if (entry.actions.read_validation && !entry.published_release) void this.checkValidation();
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
  async action(action: "claim" | "release-claim" | "request-information") {
    const entry = this.entry();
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
      (action === "request-information" && !this.validInformation())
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
                reason: this.reason.trim(),
                missing_inputs: [...new Set(this.missing.split(",").map((name) => name.trim()))],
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
