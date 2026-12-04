import { Component, inject, OnInit, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatInputModule } from "@angular/material/input";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatSelectModule } from "@angular/material/select";
import { firstValueFrom } from "rxjs";
import { ConnectionDetails, PublishDestinationsService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { ConnectionEditorComponent } from "../publication/connection-editor.component";

@Component({
  selector: "app-git-profiles-page",
  imports: [
    FormsModule,
    MatButtonModule,
    MatInputModule,
    MatFormFieldModule,
    MatSelectModule,
    ConnectionEditorComponent,
  ],
  templateUrl: "./git-profiles-page.component.html",
  styles: [
    ":host .usage-badge { display: inline-block; font-size: .75rem; border-radius: 1rem; padding: .15rem .5rem; background: #e4f4f1; color: #075953; }",
  ],
  styleUrl: "../s3-profiles/s3-profiles-page.component.scss",
})
export class GitProfilesPageComponent implements OnInit {
  private readonly api = inject(PublishDestinationsService);
  readonly profiles = signal<ConnectionDetails[]>([]);
  readonly busy = signal(false);
  readonly error = signal("");
  selected?: ConnectionDetails;
  creating = false;
  rotating = false;
  draft = this.blank();

  private blank() {
    return { name: "", kind: "github", endpoint: "", secret: "", ca_pem: "" };
  }
  async ngOnInit() {
    this.busy.set(true);
    try {
      const result = await firstValueFrom(
        this.api.listConnectionsApiPublishDestinationsConnectionsGet(),
      );
      this.profiles.set(result.connections.filter((p: ConnectionDetails) => p.kind !== "s3"));
      this.selected = this.profiles()[0];
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not load Git profiles."));
    } finally {
      this.busy.set(false);
    }
  }
  open(profile?: ConnectionDetails) {
    this.selected = profile;
    this.creating = !profile;
    this.rotating = false;
    this.error.set("");
    this.draft = this.blank();
  }
  async save() {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    const { secret, ...config } = this.draft;
    try {
      const saved = await firstValueFrom(
        this.api.createConnectionApiPublishDestinationsConnectionsPost({
          ...config,
          credentials: { secret },
        }),
      );
      this.profiles.update((rows) => [...rows, saved]);
      this.open(saved);
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not save Git profile."));
    } finally {
      this.busy.set(false);
    }
  }
}
