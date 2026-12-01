import { Component, inject, input, output, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { firstValueFrom } from "rxjs";
import { ConnectionDetails, PublishDestinationsService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Component({
  selector: "app-publication-connection-editor",
  standalone: true,
  imports: [FormsModule],
  templateUrl: "./connection-editor.component.html",
})
export class ConnectionEditorComponent {
  private readonly api = inject(PublishDestinationsService);
  readonly identityEndpoint = input<string | null>(null);
  readonly existing = input<ConnectionDetails>();
  readonly saved = output<ConnectionDetails>();
  readonly cancelled = output<void>();
  readonly error = signal("");
  readonly busy = signal(false);
  name = "";
  kind = "s3";
  endpoint = "";
  region = "us-east-1";
  addressing = "auto";
  ca = "";
  identity = false;
  accessKey = "";
  secret = "";

  changeProvider(kind: string) {
    this.kind = kind;
    this.identity = false;
    this.endpoint = "";
    this.secret = "";
    this.accessKey = "";
    this.ca = "";
    this.region = "us-east-1";
    this.addressing = "auto";
  }

  async save() {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    const identity = this.existing()?.workload_identity ?? (this.kind === "s3" && this.identity);
    const credentials = identity
      ? {}
      : {
          access_key: (this.existing()?.kind ?? this.kind) === "s3" ? this.accessKey : "",
          secret: this.secret,
        };
    try {
      const current = this.existing();
      const request = current
        ? this.api.rotateCredentialsApiPublishDestinationsConnectionsKeyCredentialsPut(
            credentials,
            current.id,
          )
        : this.api.createConnectionApiPublishDestinationsConnectionsPost({
            name: this.name,
            endpoint: this.endpoint,
            kind: this.kind,
            credentials,
            region: this.region,
            addressing: this.addressing,
            ca_pem: this.ca,
            workload_identity: this.kind === "s3" && this.identity,
          });
      this.saved.emit(await firstValueFrom(request));
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not save this writer connection."));
    } finally {
      this.secret = "";
      this.accessKey = "";
      this.busy.set(false);
    }
  }
}
