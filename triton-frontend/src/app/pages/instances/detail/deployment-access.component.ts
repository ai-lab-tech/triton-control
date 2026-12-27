import { isEndpointHostname, resolvedEndpointHostname } from "../../../shared/endpoint-hostname";
import {
  Component,
  inject,
  input,
  OnChanges,
  SimpleChanges,
  OnInit,
  output,
  signal,
} from "@angular/core";
import { ClipboardModule } from "@angular/cdk/clipboard";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatCheckboxModule } from "@angular/material/checkbox";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatSelectModule } from "@angular/material/select";
import { firstValueFrom, Observable } from "rxjs";
import {
  DeploymentAccessRequest,
  DeploymentAccessResponse,
  DeploymentsService,
} from "../../../api/generated";
import { mapApiErrorMessage } from "../../../shared/api-error-message";

@Component({
  selector: "app-deployment-access",
  standalone: true,
  imports: [
    ClipboardModule,
    FormsModule,
    MatButtonModule,
    MatCheckboxModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
  ],
  templateUrl: "./deployment-access.component.html",
  styleUrl: "./deployment-access.component.scss",
})
export class DeploymentAccessComponent implements OnInit, OnChanges {
  readonly instanceId = input.required<string>();
  readonly canWrite = input(false);
  readonly servingUpdate =
    input<(body: DeploymentAccessRequest, name: string) => Observable<DeploymentAccessResponse>>();
  readonly saved = output<DeploymentAccessResponse>();
  readonly reload = output<void>();
  readonly changingCredentials = signal(false);
  readonly copyMessage = signal("");
  private readonly api = inject(DeploymentsService);
  readonly access = input.required<DeploymentAccessResponse | null | undefined>();
  readonly busy = signal(false);
  readonly baseDomain = signal("");
  readonly allowHttp = signal(false);
  readonly ingressEnabled = signal(false);

  async loadPolicy(): Promise<void> {
    try {
      const policy = await firstValueFrom(this.api.getDeploymentPolicyApiDeploymentsPolicyGet());
      this.baseDomain.set(policy.base_domain || "");
      this.allowHttp.set(policy.allow_http);
      this.ingressEnabled.set(policy.ingress_enabled);
    } catch {
      this.allowHttp.set(false);
      this.ingressEnabled.set(false);
    }
  }

  readonly editing = signal(false);
  readonly error = signal("");
  readonly message = signal("");
  mode: "internal" | "ingress" = "internal";
  host = "";
  scheme: "http" | "https" = "https";
  authEnabled = false;
  username = "";
  password = "";

  ngOnChanges(changes: SimpleChanges): void {
    if (changes["instanceId"] && !changes["instanceId"].firstChange) {
      this.cancel();
      this.message.set("");
      this.copyMessage.set("");
    }
  }

  ngOnInit(): void {
    void this.loadPolicy();
  }

  edit(): void {
    const access = this.access();
    if (!access || !this.canWrite() || this.busy()) return;
    this.mode = access.access_mode;
    this.host = this.servingUpdate()
      ? this.instanceId()
      : access.hostname || access.ingress_host?.split(".")[0] || "";
    this.scheme = access.ingress_scheme || "https";
    this.authEnabled =
      this.servingUpdate() && this.mode === "internal" ? true : !!access.basic_auth_enabled;
    this.username = "";
    this.password = "";
    this.message.set("");
    this.changingCredentials.set(false);
    this.editing.set(true);
  }

  cancel(): void {
    this.username = "";
    this.password = "";
    this.editing.set(false);
    this.error.set("");
  }

  endpointPreview(): string {
    return this.host.trim()
      ? this.scheme +
          "://" +
          resolvedEndpointHostname(this.host, this.baseDomain(), this.access()?.ingress_host)
      : "";
  }

  valid(): boolean {
    if (this.mode === "internal") return true;
    if (!this.ingressEnabled() || !isEndpointHostname(this.host)) return false;
    if (this.servingUpdate() && !this.baseDomain()) return false;
    if (
      this.scheme === "http" &&
      !this.allowHttp() &&
      !(
        this.access()?.ingress_scheme === "http" &&
        resolvedEndpointHostname(this.host, this.baseDomain(), this.access()?.ingress_host) ===
          this.access()?.ingress_host
      )
    )
      return false;
    if (!this.authEnabled) return true;
    if (this.scheme !== "https") return false;
    return (
      (!!this.username && !!this.password) ||
      (!!this.access()?.basic_auth_enabled &&
        !this.changingCredentials() &&
        !this.username &&
        !this.password)
    );
  }

  async save(): Promise<void> {
    if (!this.canWrite() || this.busy() || !this.valid()) return;
    this.busy.set(true);
    this.error.set("");
    const id = this.instanceId();
    const ingress = this.mode === "ingress";
    try {
      const body: DeploymentAccessRequest = {
        access_mode: this.mode,
        ingress_host: ingress ? this.host.trim() : undefined,
        ingress_scheme: ingress ? this.scheme : undefined,
        basic_auth_enabled: ingress && this.authEnabled,
        basic_auth_username: ingress && this.authEnabled ? this.username || undefined : undefined,
        basic_auth_password: ingress && this.authEnabled ? this.password || undefined : undefined,
      };
      const update = this.servingUpdate();
      const response = await firstValueFrom(
        update
          ? update(body, id)
          : this.api.updateDeploymentAccessApiDeploymentsInstanceIdAccessPut(body, id),
      );
      if (this.instanceId() !== id) return;
      this.cancel();
      this.message.set(
        update
          ? "Endpoint saved."
          : "Endpoint saved. The ingress controller may take a moment to apply the changes.",
      );
      this.saved.emit(response);
    } catch (error) {
      if (this.instanceId() !== id) return;
      this.error.set(
        mapApiErrorMessage(error, "Could not update access settings. Reload before retrying."),
      );
    } finally {
      this.password = "";
      this.busy.set(false);
    }
  }
}
