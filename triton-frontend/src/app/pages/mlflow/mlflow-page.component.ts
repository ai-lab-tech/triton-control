import { S3ProfileLabelComponent } from "../../shared/s3-profile-label.component";
import { Component, DestroyRef, OnDestroy, inject, signal } from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { HttpClient } from "@angular/common/http";
import { DomSanitizer, SafeResourceUrl } from "@angular/platform-browser";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, ParamMap, RouterLink } from "@angular/router";
import { firstValueFrom, interval } from "rxjs";

import { MatButtonModule } from "@angular/material/button";
import { MatCardModule } from "@angular/material/card";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatIconModule } from "@angular/material/icon";
import { MatSelectModule } from "@angular/material/select";
import { MatInputModule } from "@angular/material/input";

import { BASE_PATH } from "../../api/generated/index";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { AuthStore } from "../../shared/auth/auth.store";
import { AuthService } from "../../shared/auth/auth.service";
import { ChromeService } from "../../shared/chrome.service";

type MlflowInstallResponse = {
  namespace: string;
  deployment_name: string;
  service_name: string;
  image: string;
  applied_resources: string[];
  s3_profile_id?: number | null;
  s3_profile_name?: string;
  artifact_root?: string;
};

type MlflowStatusResponse = {
  installed: boolean;
  configured_version: string;
  status: string;
  ready: boolean;
  status_message: string;
  base_path: string;
  service_url: string;
  installation: MlflowInstallResponse | null;
};

type InstallMlflowRequest = {
  s3_profile_id: number;
  installation_name: string;
};

@Component({
  selector: "app-mlflow-page",
  standalone: true,
  imports: [
    S3ProfileLabelComponent,
    FormsModule,
    MatButtonModule,
    MatCardModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatSelectModule,
    RouterLink,
  ],
  templateUrl: "./mlflow-page.component.html",
  styleUrl: "./mlflow-page.component.scss",
})
export class MlflowPageComponent implements OnDestroy {
  private readonly http = inject(HttpClient);
  private readonly sanitizer = inject(DomSanitizer);
  readonly isAdmin = inject(AuthStore).isAdmin;
  private readonly auth = inject(AuthService);
  private readonly chrome = inject(ChromeService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly basePath = `${inject(BASE_PATH, { optional: true }) ?? ""}`
    .trim()
    .replace(/\/$/, "");

  installationName = "mlflow";
  s3ProfileId: number | null = null;
  readonly s3Profiles = signal<
    { id: number; name: string; used_by_mlflow?: boolean; bucket: string; prefix: string }[]
  >([]);

  readonly loading = signal(true);
  readonly installing = signal(false);
  readonly uninstalling = signal(false);
  readonly frameLoading = signal(false);
  readonly status = signal<MlflowStatusResponse | null>(null);
  readonly frameUrl = signal<SafeResourceUrl | null>(null);
  readonly frameRawUrl = signal<string | null>(null);
  readonly message = signal("");
  readonly messageTone = signal<"info" | "success" | "error">("info");
  readonly connectionInterrupted = signal(false);
  private statusEpoch = 0;
  private pendingStatusEpoch: number | null = null;
  private reloadNonce = 0;
  private query?: ParamMap;
  private destination = "";

  constructor() {
    this.chrome.hideTopbar();
    inject(ActivatedRoute)
      .queryParamMap.pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((query) => {
        this.query = query;
        this.statusEpoch++;
        this.destination = "";
        this.frameRawUrl.set(null);
        this.frameUrl.set(null);
        this.message.set("");
        void this.load();
      });
    interval(5000)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => {
        const current = this.status();
        if (
          !this.installing() &&
          !this.uninstalling() &&
          (current?.status === "deleting" ||
            (current?.installed && !current.ready && current.status !== "delete_failed") ||
            this.connectionInterrupted())
        ) {
          void this.load(true);
        }
      });
  }

  ngOnDestroy(): void {
    this.chrome.showTopbar();
  }

  async load(silent = false): Promise<void> {
    const epoch = this.statusEpoch;
    if (this.pendingStatusEpoch === epoch || this.uninstalling()) return;
    this.pendingStatusEpoch = epoch;
    if (!silent) {
      this.loading.set(true);
    }
    try {
      await this.auth.refreshSession().catch(() => undefined);
      const status = await firstValueFrom(
        this.http.get<MlflowStatusResponse>(`${this.basePath}/api/mlflow`),
      );
      if (this.uninstalling() || epoch !== this.statusEpoch) return;
      this.status.set(status);
      this.connectionInterrupted.set(false);
      if (!status.installed) {
        await this.loadS3Profiles();
      }
      if (status.installed && status.ready) {
        const path = status.base_path || "/api/mlflow/proxy/";
        this.destination = "";
        try {
          const destination = await this.trainingDestination(path, this.query);
          if (epoch !== this.statusEpoch || this.destroyRef.destroyed) return;
          this.destination = destination;
        } catch {
          if (epoch !== this.statusEpoch || this.destroyRef.destroyed) return;
          this.setMessage(
            "This training record is unavailable here. You can still browse MLflow.",
            "error",
          );
        }
        if (epoch === this.statusEpoch && !this.destroyRef.destroyed) this.openFrame(path);
      } else {
        this.frameUrl.set(null);
        this.frameRawUrl.set(null);
        this.frameLoading.set(false);
      }
    } catch (error) {
      if (epoch !== this.statusEpoch) return;
      if (this.isTransportError(error)) {
        this.connectionInterrupted.set(true);
      } else {
        this.setMessage(mapApiErrorMessage(error, "Failed to load MLflow status."), "error");
      }
    } finally {
      if (this.pendingStatusEpoch === epoch) this.pendingStatusEpoch = null;
      if (!silent && epoch === this.statusEpoch) {
        this.loading.set(false);
      }
    }
  }

  reload(): void {
    const current = this.status();
    if (current?.installed && current.ready) {
      this.openFrame(current.base_path || "/api/mlflow/proxy/");
      return;
    }
    void this.load();
  }

  onFrameLoaded(): void {
    this.frameLoading.set(false);
  }

  openInNewTab(): void {
    const url = this.frameRawUrl();
    if (url) {
      window.open(url, "_blank", "noopener");
    }
  }

  copyServiceUrl(): void {
    const url = this.status()?.service_url?.trim();
    if (url && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(url);
    }
  }

  canInstall(): boolean {
    return (
      !this.installing() &&
      this.status()?.installed === false &&
      !this.connectionInterrupted() &&
      this.installationName.trim().length > 0 &&
      this.s3Profiles().some((profile) => profile.id === this.s3ProfileId)
    );
  }

  async install(): Promise<void> {
    if (!this.canInstall()) {
      return;
    }

    this.installing.set(true);
    this.message.set("");
    try {
      const payload: InstallMlflowRequest = {
        s3_profile_id: this.s3ProfileId!,
        installation_name: this.installationName.trim(),
      };
      const installation = await firstValueFrom(
        this.http.post<MlflowInstallResponse>(`${this.basePath}/api/mlflow`, payload),
      );
      this.status.set(this.creatingStatus(installation));
      await this.load(true);
    } catch (error) {
      if (this.isTransportError(error)) {
        this.connectionInterrupted.set(true);
        const recovered = await this.recoverInstallStatus();
        if (recovered) {
          return;
        }
      }
      this.setMessage(mapApiErrorMessage(error, "Failed to install MLflow."), "error");
    } finally {
      this.installing.set(false);
    }
  }

  async uninstall(): Promise<void> {
    const current = this.status();
    if (!this.isAdmin() || !current?.installed || this.uninstalling()) {
      return;
    }
    const namespace = current.installation?.namespace || "mlflow";
    const confirmed = window.confirm(
      `Uninstall MLflow and delete resources in namespace "${namespace}"?`,
    );
    if (!confirmed) {
      return;
    }

    this.statusEpoch++;
    this.uninstalling.set(true);
    this.message.set("");
    try {
      await firstValueFrom(this.http.delete(`${this.basePath}/api/mlflow`));
      this.status.set({
        installed: false,
        configured_version: current.configured_version,
        status: "not_installed",
        ready: false,
        status_message: "",
        base_path: "/api/mlflow/proxy/",
        service_url: "",
        installation: null,
      });
      this.frameUrl.set(null);
      this.frameRawUrl.set(null);
      this.frameLoading.set(false);
      this.connectionInterrupted.set(false);
      this.setMessage("MLflow uninstalled.", "success");
    } catch (error) {
      this.setMessage(mapApiErrorMessage(error, "Failed to uninstall MLflow."), "error");
      this.uninstalling.set(false);
      await this.load(true);
      return;
    }
    this.uninstalling.set(false);
    try {
      await this.loadS3Profiles();
    } catch (error) {
      this.setMessage(mapApiErrorMessage(error, "Failed to load S3 profiles."), "error");
    }
  }

  private async loadS3Profiles(): Promise<void> {
    const profiles = await firstValueFrom(
      this.http.get<
        { id: number; name: string; used_by_mlflow?: boolean; bucket: string; prefix: string }[]
      >(`${this.basePath}/api/s3-profiles`),
    );
    this.s3Profiles.set(profiles);
  }

  // Resolve only exact IDs through the authenticated Dev proxy. Never use a
  // handoff URL as the iframe source.
  private async trainingDestination(path: string, query?: ParamMap): Promise<string> {
    const model = query?.get("model");
    let run = query?.get("run");
    if (!model && !run) return "";
    const root = this.basePath + path.replace(/\/?$/, "/") + "api/2.0/mlflow/";
    const id = (value: string | undefined | null) => {
      if (!value || !/^[a-zA-Z0-9_-]{1,128}$/.test(value)) throw Error("Invalid MLflow ID");
      return value;
    };
    if (model?.startsWith("models:/m-")) {
      const key = id(model.slice(8));
      const data = await firstValueFrom(
        this.http.get<{
          model: { info: { experiment_id: string; source_run_id?: string; model_id: string } };
        }>(root + "logged-models/" + key),
      );
      const info = data.model.info;
      if (info.model_id !== key) throw Error("Unknown model");
      if (query?.get("view") !== "run" || !info.source_run_id)
        return "#/experiments/" + id(info.experiment_id) + "/models/" + key;
      run = id(info.source_run_id);
    } else if (model) {
      run = id(/^runs:\/([a-zA-Z0-9_-]+)\/.+/.exec(model)?.[1]);
    }
    const key = id(run);
    const data = await firstValueFrom(
      this.http.get<{ run: { info: { experiment_id: string; run_id: string } } }>(
        root + "runs/get",
        { params: { run_id: key } },
      ),
    );
    if (data.run.info.run_id !== key) throw Error("Unknown run");
    return "#/experiments/" + id(data.run.info.experiment_id) + "/runs/" + key;
  }

  private openFrame(path: string): void {
    this.reloadNonce += 1;
    const normalized = path.startsWith("/") ? path : `/${path}`;
    const separator = normalized.includes("?") ? "&" : "?";
    this.frameLoading.set(true);
    this.frameRawUrl.set(`${this.basePath}${normalized}${this.destination}`);
    this.frameUrl.set(
      this.sanitizer.bypassSecurityTrustResourceUrl(
        `${this.basePath}${normalized}${separator}_tc_reload=${this.reloadNonce}${this.destination}`,
      ),
    );
  }

  private setMessage(message: string, tone: "info" | "success" | "error"): void {
    this.message.set(message);
    this.messageTone.set(tone);
  }

  private creatingStatus(installation: MlflowInstallResponse): MlflowStatusResponse {
    return {
      installed: true,
      configured_version: this.status()?.configured_version ?? "",
      status: "creating",
      ready: false,
      status_message: "",
      base_path: "/api/mlflow/proxy/",
      service_url: "",
      installation,
    };
  }

  private isTransportError(error: unknown): boolean {
    return (error as { status?: unknown } | null)?.status === 0;
  }

  private async recoverInstallStatus(): Promise<boolean> {
    for (let attempt = 0; attempt < 6; attempt += 1) {
      if (attempt > 0) {
        await this.delay(2000);
      }
      await this.load(true);
      const current = this.status();
      if (current?.installed) {
        return true;
      }
    }
    return false;
  }

  private delay(milliseconds: number): Promise<void> {
    return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
  }
}
