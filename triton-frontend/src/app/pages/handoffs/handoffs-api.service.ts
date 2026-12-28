import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { DOCUMENT } from "@angular/common";
import { firstValueFrom } from "rxjs";
import { HttpClient } from "@angular/common/http";
import { inject, Injectable } from "@angular/core";
import { BASE_PATH, CodeServerDTO, ControlLineage } from "../../api/generated";

export interface RepositoryHistory {
  model: string;
  versions: string[];
  previous: PreviousHandoff[];
}

export interface PreviousHandoff {
  id: string;
  title: string;
  version: string;
  created_at: string;
}

export interface WorkspaceSizing {
  input_bytes: number;
  recommended_gib: number;
  maximum_gib: number;
  existing_storage_size: string | null;
  default_image: string;
  existing_image?: string | null;
  existing_gpu_count?: number | null;
  existing_cpu?: string | null;
  existing_memory?: string | null;
}

export interface TaskWorkspaceOptions {
  storage_size: string;
  image: string;
  gpu_count: number;
  cpu?: string;
  memory?: string;
}

export interface CaptureOperation {
  id: string;
  state: string;
  message: string;
  result: {
    error_code?: string;
    profile_id?: number;
    handoff_id?: string;
    bytes_verified?: number;
  };
}
export interface SourceInput {
  kind: "s3";
  profile_id: number;
  path: string;
  version_id?: string;
  expected_digest?: string;
}
export interface RepositoryInput {
  additional_models?: { name: string; versions: string[] }[];
  additional_model?: { name: string; versions: string[] };
  model?: { name: string; versions: string[] };
  kind: "s3_repository";
  profile_id: number;
  path: string;
}
interface Requirements {
  require_s3_versioning: boolean;
  require_model_validation: boolean;
}
export interface HandoffRequest extends Partial<Requirements> {
  schema_version: 1;
  origin: { installation_id: string; record_id: string };
  breaking_api_change?: boolean;
  client_changes?: string;
  model_page?: string;
  new_model?: boolean;
  previous_handoff_id?: string | null;
  revision: string;
  title: string;
  source: SourceInput | RepositoryInput;
  lineage?: ControlLineage | null;
  dataset: SourceInput | null;
  baseline: SourceInput | null;
  expected_behavior: string | null;
  acceptance_criteria: string | null;
}
export interface ResolvedInput {
  version_id: string | null;
  key: string;
  file: { path?: string; digest: string; size: number };
}
export interface ResolvedRepository {
  key: string;
  files: ResolvedInput[];
}
export interface HandoffReceipt {
  inferred_handoff_id?: string | null;
  requirements?: Requirements;
  can_claim?: boolean;
  can_open_workspace?: boolean;
  can_update_test_data?: boolean;
  id: string;
  request: HandoffRequest;
  source: ResolvedInput | ResolvedRepository;
  source_snapshot?: { inventory: string };
  dataset: ResolvedInput | null;
  baseline: ResolvedInput | null;
  task: {
    id: string;
    revision?: number;
    assignee_user_id?: number | null;
    state: string;
    missing_inputs: string[];
    blocked_reasons: string[];
  };
  created_at: string;
}
export interface HandoffNotification {
  id: string;
  handoff_id: string;
  message: string;
  read_at: string | null;
  created_at: string;
}
export interface SourceProfile {
  endpoint: string;
  id: number;
  name: string;
  bucket: string;
  prefix: string;
}

@Injectable({ providedIn: "root" })
export class HandoffsApiService {
  private readonly http = inject(HttpClient);
  private readonly document = inject(DOCUMENT);
  private readonly base = `${inject(BASE_PATH, { optional: true }) ?? ""}`.replace(/\/$/, "");
  async recentModels() {
    // Only load the Dev tracking data on request. Normal file submissions
    // also work when MLflow is absent.
    const status = await firstValueFrom(
      this.http.get<{ ready: boolean; base_path: string }>(this.base + "/api/mlflow"),
    );
    if (!status.ready) throw Error("MLflow is unavailable");
    const root = this.base + status.base_path.replace(/\/?$/, "/") + "api/2.0/mlflow/";
    const experiments = await firstValueFrom(
      this.http.post<{ experiments?: { experiment_id: string; name: string }[] }>(
        root + "experiments/search",
        { max_results: 100 },
      ),
    );
    const names = new Map(experiments.experiments?.map((e) => [e.experiment_id, e.name]));
    if (!names.size) return [];
    type Run = {
      info: { run_name?: string; run_id: string; experiment_id: string; start_time: number };
      outputs?: { model_outputs?: { model_id: string }[] };
    };
    const results = await firstValueFrom(
      this.http.post<{ runs?: Run[] }>(root + "runs/search", {
        experiment_ids: Array.from(names.keys()),
        max_results: 50,
        order_by: ["attributes.start_time DESC"],
      }),
    );
    const byModel = new Map<string, Run[]>();
    for (const run of results.runs ?? []) {
      const ids = new Set(run.outputs?.model_outputs?.map((m) => m.model_id));
      for (const id of ids) {
        if (!/^m-[a-zA-Z0-9_-]+$/.test(id)) continue;
        const runs = byModel.get(id) ?? [];
        runs.push(run);
        byModel.set(id, runs);
      }
    }

    return Promise.all(
      Array.from(byModel, async ([id, runs]) => {
        // An evaluation can list the same output as the training run.
        const source = runs.length === 1 ? runs[0].info.run_id : await this.sourceRun(root, id);
        const run = runs.find((r) => r.info.run_id === source);
        const name = run?.info.run_name?.trim() || source || id;
        return {
          uri: "models:/" + id,
          name: (run?.outputs?.model_outputs?.length ?? 0) > 1 ? name + " · " + id : name,
          experiment: run && names.get(run.info.experiment_id),
          started: run?.info.start_time,
        };
      }),
    );
  }

  private async sourceRun(root: string, id: string) {
    try {
      const response = await firstValueFrom(
        this.http.get<{ model: { info: { model_id: string; source_run_id?: string } } }>(
          root + "logged-models/" + id,
        ),
      );
      const info = response.model.info;
      return info.model_id === id ? info.source_run_id : undefined;
    } catch {
      // Keep the model selectable by ID without attributing it to the wrong run.
      return undefined;
    }
  }

  checkSource(source: RepositoryInput | SourceInput, versioning?: boolean) {
    return this.http.post<{
      versioned: boolean;
      require_s3_versioning: boolean;
      repository?: RepositoryHistory;
    }>(this.base + "/api/preparation/handoff-source-check", source, {
      params: {
        ...(versioning === undefined ? {} : { require_s3_versioning: versioning }),
        ...(source.kind === "s3_repository" && !source.model
          ? { installation_id: this.document.location.origin }
          : {}),
      },
    });
  }
  submit(request: HandoffRequest, submissionId: string) {
    return this.http.post<CaptureOperation>(
      this.base + "/api/preparation/handoff-captures",
      request,
      {
        headers: {
          "Idempotency-Key": bytesToHex(
            sha256(new TextEncoder().encode(`${submissionId}:${JSON.stringify(request)}`)),
          ),
        },
      },
    );
  }
  capture(id: string) {
    return this.http.get<CaptureOperation>(this.base + "/api/operations/" + encodeURIComponent(id));
  }
  captureAction(id: string, action: "cancel" | "retry") {
    return this.http.post<CaptureOperation>(
      this.base + "/api/operations/" + encodeURIComponent(id) + "/" + action,
      {},
    );
  }
  get(id: string) {
    return this.http.get<HandoffReceipt>(
      this.base + "/api/preparation/handoffs/" + encodeURIComponent(id),
    );
  }
  claim(taskId: string, revision: number) {
    return this.http.post(
      this.base + "/api/preparation-tasks/" + encodeURIComponent(taskId) + "/claim",
      {
        expected_revision: revision,
      },
    );
  }
  workspaceSizing(taskId: string) {
    return this.http.get<WorkspaceSizing>(
      this.base + "/api/preparation/tasks/" + encodeURIComponent(taskId) + "/workspace-sizing",
    );
  }
  openWorkspace(taskId: string, workspace?: TaskWorkspaceOptions) {
    return this.http.post<{ task_id: string; workspace: CodeServerDTO }>(
      this.base + "/api/preparation/tasks/" + encodeURIComponent(taskId) + "/workspace",
      workspace ? { workspace } : {},
    );
  }
  browse(profile_id: number, prefix: string) {
    return this.http.get<{ entries: { name: string; type: "folder" | "file" }[] }>(
      this.base + "/api/preparation/handoff-files",
      { params: { profile_id, prefix } },
    );
  }
  profiles() {
    return this.http.get<SourceProfile[]>(this.base + "/api/s3-profiles");
  }
  updateEvaluation(id: string, revision: number, draft: HandoffRequest) {
    return this.http.put<HandoffReceipt>(
      this.base + "/api/preparation/handoffs/" + encodeURIComponent(id) + "/evaluation",
      {
        expected_revision: revision,
        dataset: draft.dataset,
        baseline: draft.baseline,
        acceptance_criteria: draft.acceptance_criteria,
        expected_behavior: draft.expected_behavior,
      },
    );
  }
  predecessors(instanceId: string, model: string, version: string) {
    return this.http.get<PreviousHandoff[]>(this.base + "/api/preparation/handoff-predecessors", {
      params: { instance_id: instanceId, model, version },
    });
  }
  submissionPolicy() {
    return this.http.get<
      Requirements & { versioning_optional?: boolean; validation_optional?: boolean }
    >(this.base + "/api/preparation/handoff-submission-policy");
  }
  notifications() {
    return this.http.get<HandoffNotification[]>(
      this.base + "/api/preparation/notifications?limit=100",
    );
  }
  markRead(id: string) {
    return this.http.put<HandoffNotification>(
      this.base + "/api/preparation/notifications/" + encodeURIComponent(id) + "/read",
      {},
    );
  }
}
