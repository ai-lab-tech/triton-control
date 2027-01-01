import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { Component, Input, output, DestroyRef, inject, signal } from "@angular/core";
import { DOCUMENT, DatePipe, DecimalPipe, NgTemplateOutlet } from "@angular/common";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { MatTooltipModule } from "@angular/material/tooltip";
import { MatCheckboxModule } from "@angular/material/checkbox";
import { MatButtonModule } from "@angular/material/button";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatProgressSpinnerModule } from "@angular/material/progress-spinner";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { combineLatest, distinctUntilChanged, firstValueFrom, forkJoin, map, of } from "rxjs";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { InstancesService } from "../../api/generated";
import { dtoToInstance } from "../../state/instances.utils";
import type { Instance } from "../instances/instances.data";
import { AuthStore } from "../../shared/auth/auth.store";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import {
  CaptureOperation,
  HandoffsApiService,
  HandoffReceipt,
  HandoffRequest,
  PreviousHandoff,
  ResolvedInput,
  SourceInput,
  SourceProfile,
} from "./handoffs-api.service";

import { HandoffPickerComponent } from "./handoff-picker.component";
import { HandoffSourceCheck } from "./handoff-source-check.service";

@Component({
  providers: [HandoffSourceCheck],
  selector: "app-handoff-page",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    DatePipe,
    DecimalPipe,
    NgTemplateOutlet,
    MatButtonModule,
    MatCheckboxModule,
    MatTooltipModule,
    MatFormFieldModule,
    MatProgressSpinnerModule,
    MatInputModule,
    MatSelectModule,
    HandoffPickerComponent,
  ],
  templateUrl: "./handoff-page.component.html",
  styleUrl: "./handoff-page.component.scss",
})
export class HandoffPageComponent {
  private readonly api = inject(HandoffsApiService);
  private readonly instances = inject(InstancesService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  private readonly document = inject(DOCUMENT);
  readonly isAdmin = inject(AuthStore).isAdmin;
  readonly canSubmit = inject(AuthStore).canWriteInstances;
  readonly profiles = signal<SourceProfile[]>([]);
  versioningOptional = false;
  validationOptional = false;
  readonly validationRequired = signal(false);
  readonly showTestData = signal(false);
  get editingEvaluation() {
    return (
      this.embedded ||
      (!!this.originalId && this.route.snapshot.queryParamMap.get("evaluation") === "1")
    );
  }
  engineerReview = false;
  get missingTests() {
    return (
      !this.datasetPath.trim() ||
      (!this.engineerReview && (!this.baselinePath.trim() || !this.criteria.trim()))
    );
  }
  get missingTestsHint() {
    if (!this.includeTestData) return "";
    if (!this.datasetPath.trim()) return "Enter or browse for test inputs to save.";
    if (!this.engineerReview && !this.baselinePath.trim())
      return "Enter or browse for expected answers to save.";
    if (!this.engineerReview && !this.criteria.trim())
      return this.customRule
        ? "Enter a custom pass rule to save."
        : "Enter a minimum percentage of correct answers to save.";
    return "";
  }
  private readonly verification = inject(HandoffSourceCheck);
  readonly checkState = this.verification.checkState;
  readonly checkError = this.verification.checkError;
  readonly requireS3Versioning = this.verification.requireS3Versioning;
  readonly busy = signal(false);
  readonly error = signal("");
  readonly detail = signal(false);
  readonly draftLoading = signal(false);
  readonly draftLoadFailed = signal(false);
  readonly original = signal<HandoffReceipt | null>(null);
  originalId = "";
  private handoffId = "";
  private receiptGeneration = 0;
  instanceId = "";
  servingInstance: Instance | null = null;
  rows: { name: string; versions: string[]; version: string; selected: boolean }[] = [];
  search = "";
  filter = "all";
  get available() {
    return this.rows.filter((row) => row.versions.length);
  }
  get visibleRows() {
    const term = this.search.trim().toLowerCase();
    return this.rows.filter(
      (row) =>
        row.name.toLowerCase().includes(term) &&
        (this.filter === "all" || (this.filter === "selected" ? row.selected : !row.version)),
    );
  }
  get selection() {
    return this.rows.filter((row) => row.selected && row.versions.includes(row.version));
  }
  get selectedVersion() {
    const first = this.selection[0];
    return first ? first.name + ":" + first.version : "";
  }
  private generatedTitle = "";
  selectAll(selected: boolean) {
    for (const row of this.available) row.selected = selected;
    this.selectionChanged();
  }
  selectionChanged() {
    const selected = this.selection;
    const title = selected.length
      ? (
          "Prepare " +
          selected.map((row) => row.name + ":" + row.version).join(" + ") +
          " from " +
          this.servingInstance?.name
        ).slice(0, 200)
      : "";
    if (!this.title.trim() || this.title === this.generatedTitle) this.title = title;
    this.generatedTitle = title;
    void this.findPrevious();
    this.checkSource(0);
  }

  private draftGeneration = 0;
  readonly capture = signal<CaptureOperation | null>(null);
  readonly evaluationHelp = {
    dataset: {
      label: "Test inputs",
      text: 'For the standard test, put representative inputs in a JSON file on S3, e.g. {"data":[{"X":[3]}]}. Use your model\'s input names.',
    },
    baseline: {
      label: "Expected answers",
      text: 'For the standard test, put expected outputs in the same order in a JSON file on S3, e.g. {"validation_data":[{"Y":[6]}]}. For text, use {"Y":{"contains":"Paris"}}. For numbers, use {"Y":{"values":[6],"absoluteTolerance":0.1}}. Replace Y with your output name.',
    },
    behavior: {
      label: "Review notes",
      text: "Describe what the model should do for typical inputs and how it should handle important edge cases.",
    },
    criteria: {
      label: "Pass rule",
      text: "Enter 95 to require at least 95 correct answers out of 100. For a custom test, use a rule such as accuracy >= 0.95.",
    },
  };
  readonly openHelp = signal<keyof HandoffPageComponent["evaluationHelp"] | null>(null);
  private captureTimer: ReturnType<typeof setTimeout> | undefined;
  private destroyed = false;
  private captureGeneration = 0;
  private submissionId = bytesToHex(crypto.getRandomValues(new Uint8Array(16)));
  title = "";
  profileId: number | null = null;
  sourcePath = "";
  sourceKind: "s3" | "s3_repository" = "s3_repository";
  get revision() {
    return `revision-${this.submissionId}`;
  }
  readonly detectedModel = signal("");
  private folderModel = "";

  get suggestedTitle() {
    if (this.servingInstance || this.originalId) return "";
    return (
      this.folderModel ||
      (this.sourcePath.trim() === "."
        ? this.selectedProfile?.prefix?.split("/").filter(Boolean).pop() ||
          this.selectedProfile?.bucket
        : "") ||
      this.sourcePath.trim().split("/").filter(Boolean).pop() ||
      ""
    ).slice(0, 200);
  }
  private checkedFolder = "";
  breakingApiChange = false;
  clientChanges = "";
  readonly modelPagePattern = /^https:\/\/[a-zA-Z0-9][a-zA-Z0-9.-]*\/[a-zA-Z0-9_./~%+-]+$/;
  modelPage = "";
  addingModelPage = false;
  selectedTraining = "";
  readonly trainingOptions = signal<Awaited<ReturnType<HandoffsApiService["recentModels"]>>>([]);
  readonly loadingTraining = signal(false);
  readonly trainingNotice = signal("");

  async chooseTraining() {
    this.loadingTraining.set(true);
    this.trainingNotice.set("");
    try {
      const models = await this.api.recentModels();
      this.trainingOptions.set(models);
      if (!models.length)
        this.trainingNotice.set("No models found in recent runs. You can still submit your files.");
    } catch {
      this.trainingNotice.set("MLflow is unavailable. You can still submit your files.");
    } finally {
      this.loadingTraining.set(false);
    }
  }
  previousHandoffId = "";
  previousTitle = "";
  readonly candidates = signal<PreviousHandoff[]>([]);
  readonly lookup = signal<"idle" | "loading" | "failed" | "choose" | "linked">("idle");
  private lookupGeneration = 0;

  get lookupBlocked() {
    return ["loading", "failed", "choose"].includes(this.lookup());
  }

  linkPrevious(id = "", title = "") {
    this.manualHistory = this.newModel = false;
    ++this.lookupGeneration;
    this.previousHandoffId = id;
    this.previousTitle = title;
    this.breakingApiChange = false;
    this.lookup.set(id ? "linked" : "idle");
  }

  candidateLabel(item: PreviousHandoff) {
    return item.title + " · Version " + item.version;
  }

  async findPrevious() {
    this.linkPrevious();
    this.candidates.set([]);
    const [model, version] = this.selectedVersion.split(":");
    if (!version || this.selection.length > 1) return;
    const generation = this.lookupGeneration;
    this.lookup.set("loading");
    try {
      const matches = await firstValueFrom(this.api.predecessors(this.instanceId, model, version));
      if (this.destroyed || generation !== this.lookupGeneration) return;
      this.candidates.set(matches);
      if (matches.length === 1) {
        this.linkPrevious(matches[0].id, model + ":" + matches[0].version);
      } else {
        this.lookup.set(matches.length ? "choose" : "idle");
      }
    } catch {
      if (!this.destroyed && generation === this.lookupGeneration) this.lookup.set("failed");
    }
  }
  datasetPath = "";
  datasetProfileId: number | null = null;
  baselinePath = "";
  baselineProfileId: number | null = null;
  expectedBehavior = "";
  customRule = false;
  customCriteria = "";
  minimumPercent = "";

  get includeTestData() {
    return !!this.originalId || this.showTestData();
  }

  private get percentage() {
    const value = this.minimumPercent.trim().replace(",", ".");
    if (!value) return null;
    return /^\d{1,3}(?:\.\d{1,2})?$/.test(value) ? Number(value) : NaN;
  }

  get criteria(): string {
    if (this.customRule) return this.customCriteria;
    const percent = this.percentage;
    if (percent === null || !Number.isFinite(percent) || percent > 100) return "";
    return "accuracy >= " + Number((percent / 100).toFixed(4));
  }

  set criteria(value: string) {
    const standard = /^accuracy >= (0(?:\.\d{1,4})?|1(?:\.0{1,4})?)$/.exec(value);
    this.customRule = !!value && !standard;
    this.customCriteria = this.customRule ? value : "";
    this.minimumPercent = standard ? String(Number((Number(standard[1]) * 100).toFixed(2))) : "";
  }

  get invalidPercent() {
    if (!this.includeTestData || this.engineerReview || this.customRule) return false;
    const percent = this.percentage;
    return percent !== null && (!Number.isFinite(percent) || percent > 100);
  }

  embedded = false;
  @Input() set evaluationId(id: string) {
    this.embedded = true;
    this.originalId = id;
    void this.loadDraft();
  }
  readonly saved = output<void>();
  instanceMode = false;
  readonly choices = signal<{ id: string; name: string }[]>([]);
  readonly listing = signal<{ type: string; name: string }[]>([]);
  readonly loading = signal(false);
  readonly pickerError = signal("");
  private browseGeneration = 0;
  private instanceGeneration = 0;
  get insideModel() {
    return this.listing().some((item) => item.type === "file" && item.name === "config.pbtxt");
  }
  get hasSubfolders() {
    return this.listing().some((item) => item.type === "folder");
  }
  get parentPrefix() {
    return this.prefix.split("/").slice(0, -1).join("/");
  }
  prefix = "";
  browseTarget: "source" | "dataset" | "baseline" = "source";
  get browseProfileId(): number | null {
    if (this.browseTarget === "dataset") return this.datasetProfileId ?? this.profileId;
    if (this.browseTarget === "baseline") return this.baselineProfileId ?? this.profileId;
    return this.profileId;
  }
  get browseProfile() {
    const id = this.browseProfileId;
    return this.profiles().find((profile) => profile.id === id) ?? this.selectedProfile;
  }
  openBrowser(target: "source" | "dataset" | "baseline", dialog: HTMLDialogElement) {
    this.browseTarget = target;
    dialog.showModal();
    void this.browse();
  }
  manualHistory = false;
  newModel = false;
  chooseSource(kind: "instance" | "s3" | "s3_repository") {
    this.error.set("");
    this.addingModelPage = false;
    this.selectedTraining = "";
    ++this.instanceGeneration;
    this.instanceMode = kind === "instance";
    if (kind === "instance") {
      void this.listInstances();
      return;
    }
    this.sourceKind = kind;
    this.sourcePath = "";
    this.linkPrevious();
    if (this.instanceId)
      void this.router.navigate(["/preparation/handoffs/new"]).then(() => {
        this.sourceKind = kind;
        this.checkSource();
      });
    else this.checkSource();
  }
  async listInstances() {
    const generation = ++this.instanceGeneration;
    this.error.set("");
    try {
      const items = await firstValueFrom(this.instances.listInstancesApiInstancesGet(100));
      if (this.destroyed || generation !== this.instanceGeneration) return;
      this.choices.set(
        items
          .filter((item: { preparation_task_id?: string | null }) => !item.preparation_task_id)
          .map((item: { id: number; name: string }) => ({
            id: String(item.id),
            name: item.name,
          })),
      );
    } catch {
      if (this.destroyed || generation !== this.instanceGeneration) return;
      this.error.set("Could not list instances. Try again.");
    }
  }
  pickInstance(instance: string) {
    void this.router.navigate(["/preparation/handoffs/new"], { queryParams: { instance } });
  }
  async browse(prefix = "") {
    const profileId = this.browseProfileId;
    if (!profileId) return;
    const generation = ++this.browseGeneration;
    const current = () =>
      !this.destroyed && generation === this.browseGeneration && profileId === this.browseProfileId;
    this.pickerError.set("");
    this.loading.set(true);
    this.listing.set([]);
    this.prefix = prefix;
    try {
      const result = await firstValueFrom(this.api.browse(profileId, prefix));
      if (current()) this.listing.set(result.entries);
    } catch (e) {
      if (current())
        this.pickerError.set(
          mapApiErrorMessage(e, "Cannot browse this folder. Enter a path instead."),
        );
    } finally {
      if (generation === this.browseGeneration) this.loading.set(false);
    }
  }
  pickPath(path: string, dialog: HTMLDialogElement) {
    if (this.browseTarget === "dataset") {
      this.datasetPath = path;
    } else if (this.browseTarget === "baseline") {
      this.baselinePath = path;
    } else {
      this.sourcePath = path;
      this.checkSource(0);
    }
    dialog.close();
  }
  overrideHistory(id = "", title = "") {
    this.linkPrevious(id, title);
    this.newModel = !id;
    this.manualHistory = true;
  }
  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.destroyed = true;
      clearTimeout(this.captureTimer);
    });
    if (this.route.snapshot.paramMap?.has("taskId")) return;
    const captureId = this.route.snapshot.queryParamMap.get("capture");
    if (captureId && this.canSubmit()) void this.monitorCapture(captureId);
    const draftSource = this.route.queryParamMap.pipe(
      map((params) => ({
        previous: params.get("previous") ?? "",
        instance: params.get("instance") ?? "",
      })),
      distinctUntilChanged((a, b) => a.previous === b.previous && a.instance === b.instance),
    );
    combineLatest([this.route.paramMap, draftSource])
      .pipe(takeUntilDestroyed())
      .subscribe(([params, { previous, instance }]) => {
        if (previous !== this.originalId || instance !== this.instanceId) {
          this.originalId = previous;
          this.instanceId = instance;
          this.instanceMode = !!instance;
          this.servingInstance = null;
          this.showTestData.set(false);
          this.rows = [];
          this.search = this.generatedTitle = "";
          this.filter = "all";
          this.original.set(null);
          this.title = this.sourcePath = this.datasetPath = this.baselinePath = "";
          this.engineerReview = false;
          this.expectedBehavior = this.criteria = "";
          this.linkPrevious();
          this.candidates.set([]);
          this.profileId = this.datasetProfileId = this.baselineProfileId = null;
          this.sourceKind = "s3_repository";
          this.checkSource();
          this.breakingApiChange = false;
          this.clientChanges = "";
          this.modelPage = "";
          this.addingModelPage = false;
          this.selectedTraining = "";
          this.trainingNotice.set("");
          this.openHelp.set(null);
          this.submissionId = bytesToHex(crypto.getRandomValues(new Uint8Array(16)));
        }
        const id = params.get("handoffId");
        this.receiptGeneration++;
        if (this.handoffId) this.busy.set(false);
        this.handoffId = id ?? "";
        this.detail.set(!!id);

        this.error.set("");
        if (id) void this.loadReceipt(id);
        else if (this.canSubmit()) void this.loadDraft();
      });
  }
  async loadDraft() {
    const generation = ++this.draftGeneration;
    this.draftLoading.set(true);
    this.draftLoadFailed.set(false);
    this.error.set("");
    try {
      const { profiles, policy, original, serving } = await firstValueFrom(
        forkJoin({
          profiles: this.api.profiles(),
          serving:
            this.instanceId && !this.originalId
              ? this.instances
                  .getInstanceApiInstancesInstanceIdGet(this.instanceId)
                  .pipe(map(dtoToInstance))
              : of(null),
          policy: this.api.submissionPolicy(),
          original: this.originalId ? this.api.get(this.originalId) : of(null),
        }),
      );
      if (this.destroyed || generation !== this.draftGeneration) return;
      this.versioningOptional = !this.editingEvaluation && !!policy.versioning_optional;
      this.validationOptional = !this.editingEvaluation && !!policy.validation_optional;
      const requirements = this.editingEvaluation ? (original?.requirements ?? policy) : policy;
      this.validationRequired.set(requirements.require_model_validation);
      this.requireS3Versioning.set(requirements.require_s3_versioning);
      this.profiles.set(profiles);
      if (!original && !serving && profiles.length === 1) this.profileId = profiles[0].id;
      if (serving) {
        if (serving.preparationTaskId) {
          await this.router.navigate(["/preparation/tasks", serving.preparationTaskId], {
            replaceUrl: true,
          });
          return;
        }
        this.prefillServingDraft(serving, profiles);
      }
      if (original) {
        this.original.set(original);
        const request = original.request;
        this.title = request.title;
        this.sourceKind = request.source.kind;
        this.profileId = request.source.profile_id;
        this.sourcePath = request.source.path;
        this.modelPage = request.model_page ?? "";
        this.datasetPath = request.dataset?.path ?? "";
        this.datasetProfileId = request.dataset?.profile_id ?? null;
        this.baselinePath = request.baseline?.path ?? "";
        this.baselineProfileId = request.baseline?.profile_id ?? null;
        this.expectedBehavior = request.expected_behavior ?? "";
        this.engineerReview = request.acceptance_criteria === "human-review == 1";
        this.criteria = this.engineerReview ? "" : (request.acceptance_criteria ?? "");
      }
      if (original) this.checkSource(0);
    } catch (error) {
      if (this.destroyed || generation !== this.draftGeneration) return;
      this.draftLoadFailed.set(true);
      this.error.set(
        mapApiErrorMessage(
          error,
          this.originalId
            ? "Could not load the original submission or its source profiles."
            : "Could not load submission settings or source profiles.",
        ),
      );
    } finally {
      if (!this.destroyed && generation === this.draftGeneration) this.draftLoading.set(false);
    }
  }

  private prefillServingDraft(serving: Instance, profiles: SourceProfile[]): void {
    this.servingInstance = serving;
    const groups = new Map<string, Set<string>>();
    for (const row of serving.repositoryModels) {
      const versions = groups.get(row.name) ?? new Set<string>();
      if (row.state.toUpperCase() === "READY" && row.version) versions.add(row.version);
      groups.set(row.name, versions);
    }
    this.rows = Array.from(groups, ([name, values]) => {
      const versions = [...values].sort((a, b) => b.localeCompare(a, "en", { numeric: true }));
      return { name, versions, version: versions[0] ?? "", selected: false };
    }).sort((a, b) => a.name.localeCompare(b.name));
    const repo = serving.s3;
    const prefix = (repo.prefix || "").replace(/^\/+|\/+$/g, "");
    const matches = profiles
      .map((profile) => ({ profile, base: (profile.prefix || "").replace(/^\/+|\/+$/g, "") }))
      .filter(
        ({ profile, base }) =>
          repo.enabled &&
          profile.bucket === repo.bucket &&
          profile.endpoint?.replace(/\/+$/, "") === repo.endpoint.replace(/\/+$/, "") &&
          (!base || base === prefix || prefix.startsWith(base + "/")),
      )
      .sort((a, b) => b.base.length - a.base.length || a.profile.id - b.profile.id);
    if (!matches.length || !this.available.length) {
      this.draftLoadFailed.set(true);
      this.error.set(
        !this.available.length
          ? "This instance has no ready model versions."
          : "No S3 profile covers the serving repository. Configure a profile for its endpoint, bucket and prefix.",
      );
      return;
    }
    const { profile, base } = matches[0];
    this.profileId = profile.id;
    this.sourceKind = "s3_repository";
    this.sourcePath = prefix.slice(base.length).replace(/^\//, "") || ".";
    if (this.available.length === 1) this.available[0].selected = true;
    this.selectionChanged();
  }

  completingHandoff(): boolean {
    return !!this.original()?.task.missing_inputs.length;
  }

  toggleHelp(field: keyof HandoffPageComponent["evaluationHelp"]): void {
    this.openHelp.update((current) => (current === field ? null : field));
  }

  unavailableRevisionProfile(): boolean {
    if (!this.original()) return false;
    const selected = [
      this.editingEvaluation ? null : this.profileId,
      this.datasetPath.trim() ? this.datasetProfileId : null,
      !this.engineerReview && this.baselinePath.trim() ? this.baselineProfileId : null,
    ];
    return selected.some(
      (id) => id !== null && !this.profiles().some((profile) => profile.id === id),
    );
  }

  private objectInput(
    path: string,
    profileId: number,
    previous: SourceInput | null | undefined,
    captured: ResolvedInput | null | undefined,
  ): SourceInput {
    const input: SourceInput = { kind: "s3", profile_id: profileId, path: path.trim() };
    if (
      !this.editingEvaluation &&
      previous?.profile_id === profileId &&
      previous.path === input.path
    ) {
      input.version_id = captured?.version_id ?? previous.version_id;
      input.expected_digest = captured?.file.digest ?? previous.expected_digest;
    }
    return input;
  }
  private async loadReceipt(id: string) {
    const generation = this.receiptGeneration;
    this.busy.set(true);
    try {
      const receipt = await firstValueFrom(this.api.get(id));
      if (!this.destroyed && generation === this.receiptGeneration)
        await this.router.navigate(["/preparation/tasks", receipt.task.id], {
          replaceUrl: true,
          queryParamsHandling: "preserve",
        });
    } catch (error) {
      if (generation === this.receiptGeneration)
        this.error.set(mapApiErrorMessage(error, "Could not load submission."));
    } finally {
      if (generation === this.receiptGeneration) this.busy.set(false);
    }
  }
  private sameSource(profileId: number, path: string) {
    const previous = this.original()?.request;
    return (
      previous?.source.kind === this.sourceKind &&
      previous.source.profile_id === profileId &&
      previous.source.path === path
    );
  }

  private repositoryModel(profileId: number, path: string) {
    const previous = this.original()?.request;
    const sameSource = this.sameSource(profileId, path);
    const [name, version] = this.selectedVersion.split(":");
    const model = this.servingInstance
      ? { name, versions: [version] }
      : sameSource && previous?.source.kind === "s3_repository"
        ? previous.source.model
        : undefined;
    return model;
  }

  get selectedProfile() {
    const id = this.capture()?.result.profile_id ?? this.profileId;
    return this.profiles().find((profile) => profile.id === id);
  }

  get sourceBlocked() {
    return ["checking", "blocked", "error"].includes(this.checkState());
  }

  private modelSource(profileId: number, path: string): HandoffRequest["source"] {
    const original = this.original();
    const previous = original?.request;
    const model = this.repositoryModel(profileId, path);
    const prior =
      this.sameSource(profileId, path) && previous?.source.kind === "s3_repository"
        ? previous.source
        : undefined;
    const others = this.servingInstance
      ? this.selection.slice(1).map((row) => ({ name: row.name, versions: [row.version] }))
      : (prior?.additional_models ?? (prior?.additional_model ? [prior.additional_model] : []));
    return this.sourceKind === "s3_repository"
      ? {
          kind: "s3_repository",
          profile_id: profileId,
          path,
          ...(model ? { model } : {}),
          ...(others.length > 1
            ? { additional_models: others }
            : others.length
              ? { additional_model: others[0] }
              : {}),
        }
      : this.objectInput(
          path,
          profileId,
          previous?.source.kind === "s3" ? previous.source : null,
          original && "version_id" in original.source ? original.source : null,
        );
  }

  checkSource(delay = 600) {
    const path = this.sourcePath?.trim();
    const profileId = this.profileId;
    const source =
      path &&
      profileId &&
      !this.editingEvaluation &&
      !this.capture() &&
      (!this.servingInstance || this.selectedVersion)
        ? this.modelSource(profileId, path)
        : null;
    const folder =
      !this.originalId && !this.instanceId && source?.kind === "s3_repository"
        ? profileId + ":" + path
        : "";
    if (folder !== this.checkedFolder) {
      this.checkedFolder = folder;
      this.linkPrevious();
      this.candidates.set([]);
    }
    this.detectedModel.set("");
    this.folderModel = "";
    this.verification.check(
      source,
      delay,
      this.versioningOptional ? this.requireS3Versioning() : undefined,
      ({ model, versions, previous }) => {
        if (!folder) return;
        this.folderModel = model;
        this.detectedModel.set(model + " · Version " + versions[versions.length - 1]);
        const prior = previous[0];
        if (!this.manualHistory && (prior?.id ?? "") !== this.previousHandoffId) {
          this.linkPrevious(prior?.id, prior?.version);
        }
      },
    );
  }

  newSubmission(): void {
    ++this.captureGeneration;
    clearTimeout(this.captureTimer);
    this.submissionId = bytesToHex(crypto.getRandomValues(new Uint8Array(16)));
    this.capture.set(null);
    this.error.set("");
    this.checkSource();
  }
  async submit() {
    if (
      this.modelPage.length > 512 ||
      (this.modelPage && !this.modelPagePattern.test(this.modelPage)) ||
      this.busy() ||
      this.sourceBlocked ||
      this.lookupBlocked ||
      this.invalidPercent ||
      !this.canSubmit() ||
      (this.originalId && !this.original()) ||
      (this.editingEvaluation && this.missingTests) ||
      this.capture() !== null ||
      (this.instanceId && !this.originalId && !this.selection.length) ||
      this.profileId === null ||
      !(this.title.trim() || this.suggestedTitle) ||
      !this.sourcePath.trim() ||
      this.unavailableRevisionProfile()
    )
      return;
    const original = this.original();
    const previous = original?.request;
    const profileId = this.profileId;
    const path = this.sourcePath.trim();
    const sameSource = this.sameSource(profileId, path);
    const source = this.modelSource(profileId, path);
    const training =
      this.sourceKind === "s3_repository" && !this.servingInstance && !this.modelPage.trim()
        ? this.selectedTraining
        : "";
    const models =
      source.kind === "s3_repository" && source.model
        ? [
            source.model,
            ...(source.additional_models ??
              (source.additional_model ? [source.additional_model] : [])),
          ]
        : [];
    const group = models.length > 1 ? JSON.stringify(models.map((m) => m.name).sort()) : "";
    const draft: HandoffRequest = {
      ...(this.versioningOptional ? { require_s3_versioning: this.requireS3Versioning() } : {}),
      ...(this.validationOptional ? { require_model_validation: this.validationRequired() } : {}),
      schema_version: 1,
      origin:
        sameSource && previous
          ? previous.origin
          : {
              installation_id: previous?.origin.installation_id ?? this.document.location.origin,
              record_id: this.servingInstance
                ? group
                  ? `instance:${this.servingInstance.id}:${models.length === 2 ? "pair" : "group"}:${bytesToHex(sha256(new TextEncoder().encode(group)))}`
                  : `instance:${this.servingInstance.id}:${source.kind === "s3_repository" ? source.model?.name : ""}`
                : `s3-profile:${profileId}:${bytesToHex(sha256(new TextEncoder().encode(path)))}`,
            },
      // Resolve folder history against the captured files on the server.
      previous_handoff_id:
        original?.id ??
        (this.checkedFolder && !this.manualHistory && !this.breakingApiChange
          ? null
          : this.previousHandoffId.trim() || null),
      ...(this.breakingApiChange && (original || this.previousHandoffId.trim())
        ? {
            breaking_api_change: true,
            ...(this.clientChanges.trim() ? { client_changes: this.clientChanges.trim() } : {}),
          }
        : {}),
      ...(this.newModel && !original ? { new_model: true } : {}),
      revision: this.revision,
      title: this.title.trim() || this.suggestedTitle,
      source,
      ...(sameSource && previous?.lineage
        ? { lineage: previous.lineage }
        : this.modelPage.trim()
          ? { model_page: this.modelPage.trim() }
          : {}),
      dataset:
        this.includeTestData && this.datasetPath.trim()
          ? this.objectInput(
              this.datasetPath,
              this.datasetProfileId ?? profileId,
              previous?.dataset,
              original?.dataset,
            )
          : null,
      baseline:
        this.includeTestData && !this.engineerReview && this.baselinePath.trim()
          ? this.objectInput(
              this.baselinePath,
              this.baselineProfileId ?? profileId,
              previous?.baseline,
              original?.baseline,
            )
          : null,
      expected_behavior: this.includeTestData ? this.expectedBehavior.trim() || null : null,
      acceptance_criteria: !this.includeTestData
        ? null
        : this.engineerReview
          ? "human-review == 1"
          : this.criteria.trim() || null,
    };
    if (training && (!sameSource || training !== previous?.lineage?.origin.record_id)) {
      draft.origin = { installation_id: draft.origin.installation_id, record_id: training };
      draft.lineage = { origin: draft.origin };
      delete draft.new_model;
    }
    this.busy.set(true);
    this.error.set("");
    try {
      if (!original && draft.previous_handoff_id) {
        const linked = await firstValueFrom(this.api.get(draft.previous_handoff_id));
        draft.origin.installation_id = linked.request.origin.installation_id;
      }
      if (this.editingEvaluation && original) {
        if (original.task.revision === undefined)
          throw new Error("Reload the submission before updating test data.");
        const updated = await firstValueFrom(
          this.api.updateEvaluation(original.id, original.task.revision, draft),
        );
        if (this.embedded) this.saved.emit();
        else await this.router.navigate(["/preparation/tasks", updated.task.id]);
        return;
      }
      const operation = await firstValueFrom(this.api.submit(draft, this.submissionId));
      this.capture.set(operation);
      await this.router.navigate([], {
        relativeTo: this.route,
        queryParams: { capture: operation.id },
        queryParamsHandling: "merge",
        replaceUrl: true,
      });
      await this.acceptCapture(operation);
    } catch (error) {
      this.error.set(mapApiErrorMessage(error, "Could not submit the model. Please try again."));
    } finally {
      this.busy.set(false);
    }
  }
  private async acceptCapture(operation: CaptureOperation): Promise<void> {
    if (this.destroyed) return;
    this.capture.set(operation);
    if (operation.state === "succeeded" && operation.result.handoff_id) {
      await this.router.navigate(["/preparation/handoffs", operation.result.handoff_id]);
      this.capture.set(null);
    } else if (!["failed", "cancelled"].includes(operation.state)) {
      this.captureTimer = setTimeout(() => {
        void this.monitorCapture(operation.id);
      }, 3000);
    }
  }
  async monitorCapture(id: string): Promise<void> {
    clearTimeout(this.captureTimer);
    const generation = ++this.captureGeneration;
    try {
      const operation = await firstValueFrom(this.api.capture(id));
      if (generation === this.captureGeneration) await this.acceptCapture(operation);
    } catch (error) {
      if (!this.destroyed)
        this.error.set(
          mapApiErrorMessage(error, "Could not read capture progress. Reload to resume."),
        );
    }
  }
  async captureAction(action: "cancel" | "retry"): Promise<void> {
    const current = this.capture();
    if (!current || this.busy()) return;
    this.busy.set(true);
    ++this.captureGeneration;
    clearTimeout(this.captureTimer);
    try {
      await this.acceptCapture(await firstValueFrom(this.api.captureAction(current.id, action)));
    } catch (error) {
      this.error.set(mapApiErrorMessage(error, "Could not update capture."));
    } finally {
      this.busy.set(false);
    }
  }

  reloadReceipt(): void {
    if (!this.handoffId || this.busy()) return;
    this.error.set("");
    void this.loadReceipt(this.handoffId);
  }
}
