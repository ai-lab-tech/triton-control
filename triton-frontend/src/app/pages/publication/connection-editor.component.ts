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
  readonly existing = input.required<ConnectionDetails>();
  readonly saved = output<ConnectionDetails>();
  readonly cancelled = output<void>();
  readonly error = signal("");
  readonly busy = signal(false);
  accessKey = "";
  secret = "";

  async save() {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    const current = this.existing();
    try {
      const credentials = current.workload_identity
        ? {}
        : {
            access_key: current.kind === "s3" ? this.accessKey : "",
            secret: this.secret,
          };
      const request = this.api.rotateCredentialsApiPublishDestinationsConnectionsKeyCredentialsPut(
        credentials,
        current.id,
      );
      this.saved.emit(await firstValueFrom(request));
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not save this connection."));
    } finally {
      this.secret = "";
      this.accessKey = "";
      this.busy.set(false);
    }
  }
}
