import { DEVELOPMENT_MAX_COPIES, validCopies, cpuPattern } from "../../shared/capacity";
import { ResourceSummaryComponent } from "../../shared/resource-summary.component";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { AuthStore } from "../../shared/auth/auth.store";
import { S3ProfileLabelComponent } from "../../shared/s3-profile-label.component";
import { isEndpointHostname, resolvedEndpointHostname } from "../../shared/endpoint-hostname";
import { Component, inject, signal } from "@angular/core";
import { HttpClient } from "@angular/common/http";
import { FormsModule } from "@angular/forms";
import { Router, RouterLink } from "@angular/router";

import { MatButtonModule } from "@angular/material/button";
import { MatCheckboxModule } from "@angular/material/checkbox";
import { MatExpansionModule } from "@angular/material/expansion";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatIconModule } from "@angular/material/icon";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { MonacoEditorModule, NGX_MONACO_EDITOR_CONFIG } from "ngx-monaco-editor-v2";
import { firstValueFrom } from "rxjs";

import { BASE_PATH, CreateDeploymentRequest, DeploymentsService } from "../../api/generated/index";
import { mapApiErrorMessage } from "../../shared/api-error-message";

type S3Profile = {
  used_by_mlflow?: boolean;
  id: number;
  name: string;
  endpoint: string;
  bucket: string;
  region: string;
  access_key: string;
  secret_key: string;
  prefix: string;
  force_path_style: boolean;
  ca_certificate: string;
};

const DEFAULT_CPU = "4";
const DEFAULT_MEMORY_GI = 10;
const DEFAULT_GPU_COUNT = 0;

@Component({
  selector: "app-new-deployment-page",
  standalone: true,
  imports: [
    ResourceSummaryComponent,
    S3ProfileLabelComponent,
    FormsModule,
    MatButtonModule,
    MatCheckboxModule,
    MatExpansionModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatSelectModule,
    MonacoEditorModule,
    RouterLink,
  ],
  providers: [
    {
      provide: NGX_MONACO_EDITOR_CONFIG,
      useValue: {
        baseUrl: "assets",
      },
    },
  ],
  styleUrl: "./new-deployment-page.component.scss",
  templateUrl: "./new-deployment-page.component.html",
})
export class NewDeploymentPageComponent {
  private readonly router = inject(Router);
  private readonly deploymentsApi = inject(DeploymentsService);
  private readonly http = inject(HttpClient);
  private readonly basePath = `${inject(BASE_PATH, { optional: true }) ?? ""}`
    .trim()
    .replace(/\/$/, "");

  private readonly auth = inject(AuthStore);
  readonly previousInstance = signal<number | null>(null);
  private get requestStorageKey(): string {
    return `deployment-request:${this.auth.userEmail()}`;
  }

  private requestKey(payload: CreateDeploymentRequest): string {
    // Works for existing HTTP development installations too (SubtleCrypto requires HTTPS).
    const fingerprint = bytesToHex(sha256(new TextEncoder().encode(JSON.stringify(payload))));
    let stored: { fingerprint?: string; key?: string } = {};
    try {
      stored = JSON.parse(sessionStorage.getItem(this.requestStorageKey) || "{}");
    } catch {
      /* new request */
    }
    const key =
      stored.fingerprint === fingerprint && stored.key
        ? stored.key
        : bytesToHex(crypto.getRandomValues(new Uint8Array(16)));
    sessionStorage.setItem(
      this.requestStorageKey,
      JSON.stringify({ fingerprint, key, name: payload.deployment_name }),
    );
    return key;
  }

  private async recoverRequest(): Promise<void> {
    try {
      const stored = JSON.parse(sessionStorage.getItem(this.requestStorageKey) || "{}");
      if (!stored.key || !stored.name) return;
      const result = await firstValueFrom(
        this.http.get<{ instance_id: number } | null>(
          `${this.basePath}/api/deployments/requests/${encodeURIComponent(stored.key)}`,
          { params: { deployment_name: stored.name } },
        ),
      );
      this.previousInstance.set(result?.instance_id ?? null);
    } catch {
      /* The normal status page remains available when recovery is temporarily unavailable. */
    }
  }

  deploymentName = "";
  image = "nvcr.io/nvidia/tritonserver:26.06-py3";
  accessMode: "internal" | "ingress" = "internal";
  basicAuthEnabled = false;
  basicAuthUsername = "";
  basicAuthPassword = "";
  ingressHost = "";
  ingressScheme: "http" | "https" = "https";
  selectedS3ProfileId = "";
  s3Url = "";
  s3Bucket = "";
  s3Prefix = "";
  backend: "triton" | "vllm" = "triton";
  modelControlMode: "explicit" | "poll" = "poll";
  repositorySyncMode: "direct" | "init" | "sidecar" = "direct";
  repositoryPollSecs = 15;
  modelName = "";
  exampleModelName = "";
  exampleRequest = "";
  readonly exampleEditorOptions = {
    language: "json",
    theme: "vs-dark",
    automaticLayout: true,
    minimap: { enabled: false },
    wordWrap: "on" as const,
  };

  readonly cpuPattern = cpuPattern;
  readonly maxCopies = DEVELOPMENT_MAX_COPIES;
  replicas = 1;
  gpuCount: number | null = DEFAULT_GPU_COUNT;
  cpu = DEFAULT_CPU;
  memoryGi: number | null = DEFAULT_MEMORY_GI;
  readonly requirementsTxt = signal("");
  readonly s3Profiles = signal<S3Profile[]>([]);
  readonly profilesFailed = signal(false);
  readonly s3ProfilesLoading = signal(false);
  readonly requirementsEditorOptions = {
    theme: "vs-dark",
    language: "plaintext",
    automaticLayout: true,
    minimap: { enabled: false },
    wordWrap: "on" as const,
  };

  private readonly _message = signal("");
  private readonly _messageTone = signal<"info" | "success" | "error">("info");
  readonly deploying = signal(false);
  readonly message = this._message.asReadonly();
  readonly messageTone = this._messageTone.asReadonly();

  readonly baseDomain = signal("");
  readonly allowHttp = signal(false);
  readonly ingressEnabled = signal(false);
  async loadEndpointPolicy(): Promise<void> {
    try {
      const policy = await firstValueFrom(
        this.deploymentsApi.getDeploymentPolicyApiDeploymentsPolicyGet(),
      );
      this.baseDomain.set(policy.base_domain || "");
      this.allowHttp.set(policy.allow_http);
      this.ingressEnabled.set(policy.ingress_enabled);
    } catch {
      this.allowHttp.set(false);
      this.ingressEnabled.set(false);
    }
  }

  constructor() {
    void this.recoverRequest();
    void this.loadEndpointPolicy();
    void this.loadS3Profiles();
  }

  endpointPreview(): string {
    return this.ingressHost.trim()
      ? this.ingressScheme + "://" + resolvedEndpointHostname(this.ingressHost, this.baseDomain())
      : "";
  }

  ingressStatus(): { label: string; tone: "neutral" | "ok" | "warn" | "error"; detail: string } {
    if (this.accessMode === "internal")
      return { label: "Internal", tone: "neutral", detail: "Cluster Service" };
    const hasHost = this.ingressHost.trim().length > 0;
    if (hasHost) {
      return {
        label: "On",
        tone: "ok",
        detail: "Administrator-managed ingress",
      };
    }
    return { label: "Check", tone: "warn", detail: "Set an Ingress hostname" };
  }

  requirementsStatus(): {
    label: string;
    tone: "neutral" | "ok" | "warn" | "error";
    detail: string;
  } {
    const count = this.requirementsPackageCount();
    if (count <= 0) {
      return { label: "Off", tone: "neutral", detail: "No packages" };
    }
    const packageLabel = count === 1 ? "Package" : "Packages";
    return { label: "On", tone: "ok", detail: `${count} ${packageLabel}` };
  }

  modelControlStatus(): { label: string; tone: "neutral" | "ok"; detail: string } {
    if (this.modelControlMode === "poll") {
      return {
        label: "Poll",
        tone: "ok",
        detail: `Every ${this.repositoryPollSecs || 15}s`,
      };
    }
    return { label: "Explicit", tone: "neutral", detail: "Manual loading" };
  }

  s3Destination(): string {
    return this.buildS3RepositoryUrl(this.s3Url, this.s3Bucket, this.s3Prefix);
  }

  backendChanged(): void {
    this.repositorySyncMode = this.usesSyncedRepository() ? "sidecar" : "direct";
    if (this.backend === "vllm" && !this.gpuCount) {
      this.gpuCount = 1;
    }
  }

  setSyncedLlmBackend(enabled: boolean): void {
    this.backend = enabled ? "vllm" : "triton";
    this.backendChanged();
  }

  async loadS3Profiles(): Promise<void> {
    this.profilesFailed.set(false);
    this.s3ProfilesLoading.set(true);
    try {
      this.s3Profiles.set(
        await firstValueFrom(this.http.get<S3Profile[]>(this.apiUrl("/api/s3-profiles"))),
      );
    } catch {
      this.profilesFailed.set(true);
      this.s3Profiles.set([]);
    } finally {
      this.s3ProfilesLoading.set(false);
    }
  }

  s3ProfileChanged(): void {
    const profile = this.s3Profiles().find((item) => String(item.id) === this.selectedS3ProfileId);
    if (!profile) {
      return;
    }
    this.s3Url = profile.endpoint;
    this.s3Bucket = profile.bucket;
    this.s3Prefix = profile.prefix || "";
  }

  async deploy(): Promise<void> {
    if (!this.canDeploy()) {
      this.setMessage("Required fields are missing.", "error");
      return;
    }

    let exampleRequest: Record<string, unknown> | undefined;
    if (this.exampleRequest.trim()) {
      try {
        const parsed: unknown = JSON.parse(this.exampleRequest);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("Expected a JSON object.");
        }
        exampleRequest = parsed as Record<string, unknown>;
        if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(this.exampleModelName.trim())) {
          throw new Error("Enter the model name for the example request.");
        }
      } catch (error) {
        this.setMessage(
          `Invalid example request: ${error instanceof Error ? error.message : "Invalid JSON."}`,
          "error",
        );
        return;
      }
    }

    this.deploying.set(true);
    this.setMessage("", "info");

    const payload: CreateDeploymentRequest = {
      deployment_name: this.deploymentName.trim(),
      image: this.image.trim(),
      access_mode: this.accessMode,
      ingress_scheme: this.accessMode === "ingress" ? this.ingressScheme : undefined,
      ingress_host: this.accessMode === "ingress" ? this.ingressHost.trim() : undefined,
      basic_auth_enabled: this.accessMode === "ingress" && this.basicAuthEnabled,
      basic_auth_username:
        this.accessMode === "ingress" && this.basicAuthEnabled ? this.basicAuthUsername : undefined,
      basic_auth_password:
        this.accessMode === "ingress" && this.basicAuthEnabled ? this.basicAuthPassword : undefined,
      s3_profile_id: Number(this.selectedS3ProfileId),
      repository_prefix: this.s3Prefix.trim().replace(/^\/+|\/+$/g, ""),
      model_control_mode: this.modelControlMode,
      repository_poll_secs: this.repositoryPollSecs,
      repository_sync_mode: this.usesSyncedRepository() ? "sidecar" : this.repositorySyncMode,
      model_name: this.modelName.trim() || undefined,
      example_model_name: exampleRequest ? this.exampleModelName.trim() : undefined,
      example_request: exampleRequest,
      allow_metrics: true,
      requirements_txt: this.requirementsTxt().trim() || undefined,
      replicas: this.replicas === 1 ? undefined : this.replicas,
      gpu_count: this.gpuCount ?? undefined,
      cpu: this.cpu.trim() || undefined,
      cpu_limit: this.cpu.trim() || undefined,
      memory: this.memoryQuantity() || undefined,
      memory_limit: this.memoryQuantity() || undefined,
    };

    try {
      const key = this.requestKey(payload);
      const response = await firstValueFrom(
        this.deploymentsApi.createDeploymentApiDeploymentsPost(payload, key),
      );
      this.setMessage("Deployment accepted. Waiting for serving readiness.", "info");
      this.basicAuthPassword = "";
      if (response.instance_id) {
        void this.router.navigateByUrl(`/instances/${response.instance_id}`, {
          state: { openLogsOnce: true },
        });
      } else {
        void this.router.navigateByUrl("/instances");
      }
    } catch (error) {
      this.setMessage(mapApiErrorMessage(error, "Failed to create deployment."), "error");
    } finally {
      this.deploying.set(false);
    }
  }

  usesSyncedRepository(): boolean {
    const image = this.image.toLowerCase();
    return this.backend === "vllm" || image.includes("trtllm") || image.includes("tensorrtllm");
  }

  deploymentBlocker(): string {
    if (!this.deploymentName.trim()) return "Enter a deployment name.";
    if (!this.image.trim()) return "Enter a container image.";
    if (this.s3ProfilesLoading() && !this.s3Profiles().length) return "Loading S3 profiles…";
    if (this.profilesFailed()) return "Retry loading S3 profiles in Model repository.";
    if (!this.s3Profiles().length) return "An S3 profile is required for the model repository.";
    if (!this.s3Profiles().some((profile) => String(profile.id) === this.selectedS3ProfileId))
      return "Choose an S3 profile for the model repository.";
    if (this.accessMode !== "internal") {
      if (!this.ingressEnabled()) return "Select cluster-only access.";
      if (!isEndpointHostname(this.ingressHost)) return "Enter a valid ingress hostname.";
      if ((!this.allowHttp() || this.basicAuthEnabled) && this.ingressScheme !== "https")
        return "Choose HTTPS for this endpoint.";
      if (this.basicAuthEnabled && (!this.basicAuthUsername || !this.basicAuthPassword))
        return "Enter both a username and password for basic authentication.";
    }
    if (!validCopies(this.replicas, this.maxCopies))
      return `Choose between 1 and ${this.maxCopies} replicas.`;
    if (!cpuPattern.test(this.cpu)) return "Enter a valid CPU request.";
    if (!this.hasValidMemoryGi())
      return "Memory Request per copy must be a whole number of GiB, one or higher.";
    if (!this.hasValidGpuCount()) return "Set the GPU count to a whole number, zero or higher.";
    return "";
  }

  canDeploy(): boolean {
    return !this.deploying() && !this.deploymentBlocker();
  }

  private hasValidGpuCount(): boolean {
    const value = this.gpuCount ?? 0;
    return value >= 0 && Number.isInteger(value);
  }

  private setMessage(message: string, tone: "info" | "success" | "error"): void {
    this._message.set(message);
    this._messageTone.set(tone);
  }

  memoryQuantity(): string {
    const value = this.memoryGi ?? 0;
    return value > 0 && Number.isInteger(value) ? `${value}Gi` : "";
  }

  private hasValidMemoryGi(): boolean {
    const value = this.memoryGi ?? 0;
    return value > 0 && Number.isInteger(value);
  }

  private apiUrl(path: string): string {
    return `${this.basePath}${path}`;
  }

  private normalizeS3Url(value: string): string {
    const raw = value.trim();
    if (!raw) {
      return raw;
    }
    if (raw.startsWith("s3://")) {
      return raw;
    }
    if (raw.startsWith("http://") || raw.startsWith("https://")) {
      return `s3://${raw}`;
    }
    return raw;
  }

  private buildS3RepositoryUrl(endpoint: string, bucket: string, prefix: string): string {
    if (!endpoint.trim()) {
      return "";
    }
    const normalizedEndpoint = this.normalizeS3Url(endpoint).replace(/\/+$/, "");
    const normalizedBucket = bucket.trim().replace(/^\/+|\/+$/g, "");
    const normalizedPrefix = prefix.trim().replace(/^\/+|\/+$/g, "");
    const path = [normalizedBucket, normalizedPrefix].filter(Boolean).join("/");
    return path ? `${normalizedEndpoint}/${path}` : normalizedEndpoint;
  }

  private requirementsPackageCount(): number {
    return this.requirementsTxt()
      .split(/\r?\n/)
      .map((line) => line.split("#", 1)[0].trim())
      .filter((line) => line.length > 0).length;
  }
}
