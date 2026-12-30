import { inject, Injectable } from "@angular/core";
import { HttpClient } from "@angular/common/http";
import { firstValueFrom } from "rxjs";
import { BASE_PATH, PreparationService, TrainingSummary } from "../../api/generated";

export interface Task {
  id: string;
  title: string;
  state: string;
  revision: number;
  assigned_team_id: string;
  submitter_user_id: number;
  assignee_user_id: number | null;
  source_snapshot_id: string | null;
  missing_inputs: string[];
  blocked_reasons: string[];
  created_at: string;
  updated_at: string;
}
const evaluationInputs = ["evaluation_dataset", "baseline", "acceptance_criteria"];

export function missingTestInputs(task: Pick<Task, "missing_inputs">) {
  return task.missing_inputs.filter((name) => evaluationInputs.includes(name));
}

export function waitingForTestData(task: Pick<Task, "state" | "blocked_reasons">): boolean {
  return (
    task.state !== "cancelled" &&
    evaluationInputs.some((name) => task.blocked_reasons.includes(`missing_input:${name}`))
  );
}

export interface QueueEntry {
  stage?: string;
  validation_status?: string;
  validation_method?: string;
  current_release_link?: string | null;
  engineer?: boolean;
  can_edit_tests?: boolean;
  submitted_by_me?: boolean;
  assigned_to_me?: boolean;
  test_data_needed?: boolean;
  last_published_at?: string | null;
  task: Task;
  source: {
    kind: string;
    location?: string | null;
    model_version?: string | null;
    revision: string | null;
    models: string[];
    snapshot_id: string | null;
    previous_label?: string | null;
    previous_handoff_id?: string | null;
    breaking_api_change?: boolean;
    mlflow_model?: string | null;
    model_page?: string | null;
    client_changes?: string | null;
    training?: TrainingSummary | null;
    previous_training?: TrainingSummary | null;
    previous_mlflow_model?: string | null;
    handoff_id: string | null;
    instance_id: number | null;
  };
  team_name: string;
  submitter_name: string;
  assignee_name: string | null;
  actions: {
    add_test_data?: boolean;
    claim: boolean;
    release: boolean;
    request_information: boolean;
    select_destination: boolean;
    read_validation: boolean;
    submit_validation: boolean;
    open_workspace: boolean;
    workspace_blocked_reason?: string | null;
  };
}
interface CapturedFile {
  path: string;
  size: number;
}

export interface Overview extends QueueEntry {
  test_data_requested?: boolean;
  handoff_inputs?: {
    model_files: CapturedFile[];
    dataset: CapturedFile | null;
    baseline: CapturedFile | null;
    acceptance_criteria: string | null;
    invalid_criteria?: boolean;
    manual_review: boolean;
    identical_files: boolean;
    test_inputs_provided: boolean;
  } | null;
  workspace_state?: "not_created" | "created" | "deleted";
  validation_required?: boolean;
  versioning_required?: boolean | null;
  release_current?: boolean;
  last_test_state?: string | null;
  test_valid_until?: string | null;
  published_release?: {
    release_link: string;
    destination: string;
    validation?: string | null;
  } | null;
  publish_destination?: string | null;
  conversions?: {
    export_id: string;
    directory: string;
    status: string;
    bucket: string | null;
    prefix: string | null;
  }[];
  candidates: {
    models?: { name: string; versions: string[] }[];
    installation_id: string;
    record_id: string;
    candidate_digest: string;
    created_at: string;
  }[];
}
export interface Attempt {
  id: string;
  created_at: string;
  attempt: {
    operation: string;
    tool: string | null;
    input_inventory: string;
    output_inventory: string;
    origin: { installation_id: string; record_id: string };
  };
}
export interface TaskEvent {
  id: number;
  action: string;
  revision: number;
  created_at: string;
  changes: Record<string, unknown>;
}
export interface SnapshotReceipt {
  id: string;
  manifest_digest: string;
  task: Task;
  manifest: {
    instance_id: number;
    instance_name: string;
    captured_at: string;
    previous_snapshot_id: string | null;
    gaps: string[];
    inventory: { files: { path: string; size: number; digest: string }[] };
    workspace_inventory: { files: { path: string; size: number; digest: string }[] };
    request: { expected_behavior: string | null; acceptance_criteria: string | null };
  };
}
export interface CaptureOperation {
  id: string;
  kind: string;
  target: string;
  state: string;
  message: string;
  cancel_requested: boolean;
  result: Record<string, unknown>;
}
export interface SnapshotSource {
  kind: "hf" | "example" | "manual";
  repository?: string;
  revision?: string;
  resolved_commit?: string;
  serving_manifest?: string;
  acquisition_record?: string;
  checkpoint_files?: string[];
  commit?: string;
  project_path?: string;
  author?: string;
  ai_assisted?: boolean;
  workspace_model_root?: string;
  model_card?: string;
  license_file?: string;
  source_documents?: string[];
}
export interface SnapshotRequest {
  source?: SnapshotSource;
  workspace?: { workspace_id: number; files: string[] };
  title: string;
  models: { name: string; versions: string[] }[];
  deployment_uid?: string;
  expected_generation?: number;
  repository?: { profile_id: number; prefix: string };
  expected_behavior: string | null;
  acceptance_criteria: string | null;
}
interface ValidationCriterion {
  metric: string;
  operator: string;
  threshold: string;
  unit: string;
}

export interface ValidationChoice {
  identity: string;
  label: string;
  candidateDigest: string;
  reviewAttempt?: string;
  canReview?: boolean;
  passingAttempt: string | null;
  manifest: {
    image: string;
    startup: { models: { name: string; versions: string[] }[] };
    dataset: { uri: string };
    expectedOutputs: { uri: string };
    criteria: ValidationCriterion[];
  };
}
export interface WorkspaceValidation {
  validationRequired?: boolean;
  untestedChoices?: { identity: string; models?: { name: string; versions: string[] }[] }[];
  choices: ValidationChoice[];
  missing: string[];
  attempts: ValidationAttempt[];
}

export interface AnswerDecision {
  passed: boolean;
  comment: string;
}

export interface ReviewExample {
  input: Record<string, unknown>;
  answer: Record<string, unknown>;
}

export interface ValidationAttempt extends Omit<CaptureOperation, "result"> {
  created_at?: string;
  result: {
    outcome?: string;
    manifestDigest?: string;
    envelope?: unknown;
    report?: {
      status?: string;
      engineerReview?: { responseDigest?: string };
      metrics?: { criterion: ValidationCriterion; value: string; passed: boolean }[];
      errors?: { code: string; diagnostic?: { uri: string } | null }[];
    };
    reviewExamples?: ReviewExample[];
    answerDecisions?: AnswerDecision[];
  };
}
@Injectable({ providedIn: "root" })
export class PreparationApiService {
  private readonly preparation = inject(PreparationService);
  private readonly http = inject(HttpClient);
  private readonly base = `${inject(BASE_PATH, { optional: true }) ?? ""}`.replace(/\/$/, "");
  queue(offset = 0, view = "all", search = "") {
    return this.http.get<QueueEntry[]>(`${this.base}/api/preparation-tasks/queue`, {
      params: { limit: 50, offset, view, ...(search ? { search } : {}) },
    });
  }
  overview(id: string) {
    return this.http.get<Overview>(
      `${this.base}/api/preparation-tasks/${encodeURIComponent(id)}/overview`,
    );
  }
  action(
    task: Task,
    action: "claim" | "release-claim" | "request-information" | "cancel",
    extra: Record<string, unknown> = {},
  ) {
    return this.http.post<Task>(
      `${this.base}/api/preparation-tasks/${encodeURIComponent(task.id)}/${action}`,
      { ...extra, expected_revision: task.revision },
    );
  }
  review(
    id: string,
    run: string,
    identity: string,
    responseDigest: string,
    answers: AnswerDecision[],
  ) {
    return this.preparation.reviewModelAnswerApiPreparationTasksTaskIdWorkspaceValidationRunIdReviewPost(
      {
        identity,
        response_digest: responseDigest,
        passed: answers.every((answer) => answer.passed),
        answers,
      },
      id,
      run,
    );
  }
  async publishGroup(id: string, destination: string, identity: string, attempt: string | null) {
    const base = this.base + "/api/publish-destinations/tasks/" + encodeURIComponent(id);
    const options = await firstValueFrom(
      this.http.get<{ selected: string | null; destinations: { id: string; name: string }[] }>(
        base + "/choices",
      ),
    );
    const selected = options.destinations.find((d) => d.id === options.selected);
    if (!selected || selected.name !== destination)
      throw new Error("Choose the publish destination again.");
    const preview = await firstValueFrom(
      this.http.get<{ destination_revision: string }>(base + "/preview/" + selected.id),
    );
    return firstValueFrom(
      this.http.post<NonNullable<Overview["published_release"]>>(base + "/publish", {
        identity,
        attempt,
        destination_revision: preview.destination_revision,
        transfer_from_candidate: true,
      }),
    );
  }
  validation(id: string, optional = false) {
    return this.http.get<WorkspaceValidation>(
      `${this.base}/api/preparation-tasks/${encodeURIComponent(id)}/workspace-validation${optional ? "?manual_test=true" : ""}`,
    );
  }
  validate(id: string, identity: string, key: string) {
    return this.http.post<CaptureOperation>(
      `${this.base}/api/preparation-tasks/${encodeURIComponent(id)}/workspace-validation`,
      { identity },
      { headers: { "Idempotency-Key": key } },
    );
  }
  attempts(id: string, offset = 0) {
    return this.http.get<Attempt[]>(
      `${this.base}/api/preparation-tasks/${encodeURIComponent(id)}/attempts`,
      { params: { limit: 50, offset } },
    );
  }
  events(id: string, offset = 0) {
    return this.http.get<TaskEvent[]>(
      `${this.base}/api/preparation-tasks/${encodeURIComponent(id)}/events`,
      { params: { limit: 50, offset } },
    );
  }
  snapshot(id: string) {
    return this.http.get<SnapshotReceipt>(
      `${this.base}/api/preparation/snapshots/${encodeURIComponent(id)}`,
    );
  }
  capture(instanceId: string, request: SnapshotRequest, key: string) {
    return this.http.post<{ operation: CaptureOperation; snapshot_url: string }>(
      `${this.base}/api/instances/${encodeURIComponent(instanceId)}/preparation-requests`,
      request,
      { headers: { "Idempotency-Key": key } },
    );
  }
  operation(id: string) {
    return this.http.get<CaptureOperation>(`${this.base}/api/operations/${encodeURIComponent(id)}`);
  }
  operationAction(id: string, action: "cancel" | "retry") {
    return this.http.post<CaptureOperation>(
      `${this.base}/api/operations/${encodeURIComponent(id)}/${action}`,
      {},
    );
  }
}
