import { MatMenuModule } from "@angular/material/menu";
import { MatIconModule } from "@angular/material/icon";
import { ActivatedRoute } from "@angular/router";
import { ConnectionChecks } from "../connections/connections";
import { ProfileListComponent, CheckStatusComponent } from "../connections/profile-list.component";
import { RouterLink } from "@angular/router";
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
    ProfileListComponent,
    CheckStatusComponent,
    RouterLink,
    FormsModule,
    MatMenuModule,
    MatIconModule,
    MatButtonModule,
    MatInputModule,
    MatFormFieldModule,
    MatSelectModule,
    ConnectionEditorComponent,
  ],
  templateUrl: "./git-profiles-page.component.html",
  styleUrl: "../s3-profiles/s3-profiles-page.component.scss",
})
export class GitProfilesPageComponent implements OnInit {
  private readonly api = inject(PublishDestinationsService);
  private readonly checks = inject(ConnectionChecks);
  private readonly profileId = inject(ActivatedRoute, {
    optional: true,
  })?.snapshot?.queryParamMap?.get("profile");
  private add =
    inject(ActivatedRoute, { optional: true })?.snapshot?.queryParamMap?.get("add") === "true";
  readonly profiles = signal<ConnectionDetails[]>([]);
  readonly busy = signal(false);
  readonly error = signal("");
  selected?: ConnectionDetails;
  editing = false;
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
      this.selected = this.profiles().find((p) => p.id === this.profileId) ?? this.profiles()[0];
      if (this.add) {
        this.add = false;
        this.open();
      }
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not load Git profiles."));
    } finally {
      this.busy.set(false);
    }
  }
  async testConnection(profile: ConnectionDetails) {
    if (this.busy() || this.creating || this.editing || this.rotating) return;
    this.open(profile);

    this.busy.set(true);
    try {
      const branches = await firstValueFrom(
        this.api.listBranchesApiPublishDestinationsConnectionsKeyBranchesGet(profile.id),
      );
      const writable = Array.isArray(branches) && branches.length > 0;
      this.checks.record("git", profile.id, writable);
      if (!writable)
        this.error.set(
          "No writable branch found. Check repository permissions or test a specific branch in Publish Destinations.",
        );
    } catch (e) {
      this.checks.record("git", profile.id, false);
      this.error.set(mapApiErrorMessage(e, "Could not read repository branches."));
    } finally {
      this.busy.set(false);
    }
  }
  open(profile?: ConnectionDetails) {
    this.selected = profile;
    this.editing = false;
    this.creating = !profile;
    this.rotating = false;
    this.error.set("");
    this.draft = this.blank();
  }
  edit(profile: ConnectionDetails) {
    this.open(profile);
    this.editing = true;
    this.draft = {
      name: profile.name,
      kind: profile.kind,
      endpoint: profile.endpoint,
      ca_pem: profile.ca_pem ?? "",
      secret: "",
    };
  }
  async remove(profile: ConnectionDetails) {
    if (!window.confirm(`Delete Git profile "${profile.name}"?`)) return;
    this.busy.set(true);
    this.error.set("");
    try {
      await firstValueFrom(
        this.api.deleteGitProfileApiPublishDestinationsConnectionsKeyDelete(profile.id),
      );
      this.checks.clear("git", profile.id);
      this.profiles.update((rows) => rows.filter((row) => row.id !== profile.id));
      this.open(this.profiles()[0]);
      this.creating = false;
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not delete Git profile."));
    } finally {
      this.busy.set(false);
    }
  }
  profileSaved(saved: ConnectionDetails) {
    this.checks.clear("git", saved.id);
    this.profiles.update((rows) =>
      rows.some((row) => row.id === saved.id)
        ? rows.map((row) => (row.id === saved.id ? saved : row))
        : [...rows, saved],
    );
    this.open(saved);
  }
  async save() {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    const { secret, ...config } = this.draft;
    try {
      const current = this.editing ? this.selected : undefined;
      const saved = await firstValueFrom(
        current
          ? this.api.updateGitProfileApiPublishDestinationsConnectionsKeyPut(
              { name: config.name, ca_pem: config.ca_pem },
              current.id,
            )
          : this.api.createConnectionApiPublishDestinationsConnectionsPost({
              ...config,
              credentials: { secret },
            }),
      );
      this.profileSaved(saved);
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not save Git profile."));
    } finally {
      this.busy.set(false);
    }
  }
}
