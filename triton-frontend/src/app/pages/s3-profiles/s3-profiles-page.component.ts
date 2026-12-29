import { NgTemplateOutlet } from "@angular/common";
import { MatTabsModule } from "@angular/material/tabs";
import { ActivatedRoute } from "@angular/router";
import { ConnectionChecks } from "../connections/connections";
import { ProfileListComponent, CheckStatusComponent } from "../connections/profile-list.component";
import { RouterLink } from "@angular/router";
import { ImportProfileListComponent } from "../models/import-profile-list.component";
import { InstallationService } from "../../shared/installation/installation.service";
import { S3ProfileLabelComponent } from "../../shared/s3-profile-label.component";
import { Component, HostListener, computed, inject, signal, viewChild } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { HttpClient } from "@angular/common/http";
import { firstValueFrom } from "rxjs";

import { MatButtonModule } from "@angular/material/button";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatIconModule } from "@angular/material/icon";
import { MatInputModule } from "@angular/material/input";
import { MatMenuModule } from "@angular/material/menu";

import { BASE_PATH } from "../../api/generated/index";
import { AuthStore } from "../../shared/auth/auth.store";
import { mapApiErrorMessage } from "../../shared/api-error-message";

type S3Profile = {
  workflow_credentials?: string[];
  publication_only?: boolean;
  used_by_mlflow?: boolean;
  used_by_publish_destination?: boolean;
  publish_destinations?: string[];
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

@Component({
  selector: "app-s3-profiles-page",
  standalone: true,
  imports: [
    NgTemplateOutlet,
    MatTabsModule,
    ProfileListComponent,
    CheckStatusComponent,
    RouterLink,
    ImportProfileListComponent,
    S3ProfileLabelComponent,
    FormsModule,
    MatButtonModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatMenuModule,
  ],
  styleUrl: "./s3-profiles-page.component.scss",
  templateUrl: "./s3-profiles-page.component.html",
})
export class S3ProfilesPageComponent {
  readonly installation = inject(InstallationService);
  private readonly http = inject(HttpClient);
  private readonly auth = inject(AuthStore);
  private readonly basePath = `${inject(BASE_PATH, { optional: true }) ?? ""}`
    .trim()
    .replace(/\/$/, "");

  private readonly checks = inject(ConnectionChecks);
  private readonly route = inject(ActivatedRoute).snapshot;
  private readonly profileId = this.route.queryParamMap.get("profile");
  private add = this.route.queryParamMap.get("add") === "true";
  readonly globalTab = signal(!!this.profileId);
  readonly showTabs = computed(
    () => this.canManage() && this.installation.snapshot()?.mode === "development",
  );
  readonly publishing = computed(() => this.showTabs() && this.route.data["publishing"] === true);
  readonly publishingCount = computed(
    () => this.profiles().filter((p) => p.publication_only).length,
  );
  readonly visibleProfiles = computed(() =>
    this.showTabs()
      ? this.profiles().filter((p) => !!p.publication_only === this.publishing())
      : this.profiles(),
  );
  readonly profiles = signal<S3Profile[]>([]);
  readonly loading = signal(false);
  readonly saving = signal(false);
  readonly message = signal("");
  readonly messageTone = signal<"success" | "error" | "info">("info");
  selectedId = "";

  mode: "view" | "create" | "edit" = "view";
  get creating(): boolean {
    return this.mode === "create";
  }
  private baseline = "";
  private previousId = "";

  draft = this.emptyDraft();

  constructor() {
    void this.loadProfiles();
  }

  canManage(): boolean {
    return this.auth.isAdmin() && this.installation.allows("credential_admin");
  }

  usesHttpsS3(): boolean {
    const endpoint = this.draft.endpoint.trim().toLowerCase();
    return (
      !!this.draft.publication_only ||
      endpoint.startsWith("https://") ||
      (!!endpoint && !endpoint.includes("://"))
    );
  }

  async loadProfiles(): Promise<void> {
    if (!this.auth.canWriteInstances()) return;
    this.loading.set(true);
    try {
      const profiles = await firstValueFrom(
        this.http.get<S3Profile[]>(this.apiUrl("/api/s3-profiles"), {
          params: this.canManage() ? { include_publication: true } : {},
        }),
      );
      this.profiles.set(profiles);
      if (this.add) {
        this.add = false;
        this.newProfile();
      } else if (!this.selectedId) {
        const visible = this.visibleProfiles();
        const selected = visible.find((p) => String(p.id) === this.profileId) ?? visible[0];
        this.selectProfile(selected ? String(selected.id) : "");
      }
    } catch (error) {
      this.setMessage(mapApiErrorMessage(error, "Failed to load S3 profiles."), "error");
    } finally {
      this.loading.set(false);
    }
  }

  async action(action: "credentials" | "test", profile: S3Profile) {
    if (this.mode !== "view" || this.saving()) return;
    this.openProfile(String(profile.id));
    if (action === "credentials") {
      this.editProfile();
      setTimeout(() => document.getElementById("s3-profile-access-key")?.focus());
    }

    if (action === "test") {
      this.saving.set(true);
      try {
        const result = await firstValueFrom(
          this.http.post<{ status: string }>(
            this.apiUrl("/api/s3-profiles/" + profile.id + "/test"),
            {},
          ),
        );
        if (result.status !== "listed") throw new Error();
        this.checks.record("s3", profile.id, true);
        this.setMessage("S3 list check passed. Write access was not tested.", "success");
      } catch (e) {
        this.checks.record("s3", profile.id, false);
        this.setMessage(mapApiErrorMessage(e, "S3 list check failed."), "error");
      } finally {
        this.saving.set(false);
      }
    }
  }

  selectProfile(id: string): void {
    this.mode = "view";
    const profile = this.visibleProfiles().find((item) => String(item.id) === id);
    this.selectedId = profile ? id : "";
    this.draft = profile ? { ...profile, secret_key: "" } : this.emptyDraft();
    this.baseline = JSON.stringify(this.draft);
  }

  newProfile(): void {
    if (!this.installation.allows("trust_admin") || this.creating || !this.canLeave()) return;
    this.previousId = this.selectedId;
    this.mode = "create";
    this.message.set("");
    this.selectedId = "";
    this.draft = this.emptyDraft();
    this.baseline = JSON.stringify(this.draft);
  }

  editProfile(): void {
    this.mode = "edit";
    this.message.set("");
  }

  hasChanges(): boolean {
    return this.mode !== "view" && JSON.stringify(this.draft) !== this.baseline;
  }

  @HostListener("window:beforeunload", ["$event"])
  preventDraftLoss(event: BeforeUnloadEvent): void {
    if (this.hasChanges()) event.preventDefault();
  }

  private readonly imports = viewChild(ImportProfileListComponent);
  canLeave(): boolean {
    return (
      !this.saving() &&
      (this.imports()?.canLeave() ?? true) &&
      (!this.hasChanges() || window.confirm("Discard unsaved profile changes?"))
    );
  }

  openProfile(id: string): void {
    if ((id !== this.selectedId || this.mode !== "view") && this.canLeave()) {
      this.message.set("");
      this.selectProfile(id);
    }
  }

  cancelChanges(): void {
    if (this.canLeave()) {
      this.selectProfile(this.creating ? this.previousId : this.selectedId);
      this.message.set("");
    }
  }

  confirmDelete(): void {
    const profile = this.profiles().find((item) => String(item.id) === this.selectedId);
    if (profile && window.confirm('Delete S3 profile "' + profile.name + '"?'))
      void this.deleteProfile();
  }

  async saveProfile(): Promise<void> {
    if (
      !this.canManage() ||
      this.saving() ||
      (!this.selectedId && !this.installation.allows("trust_admin"))
    )
      return;
    this.saving.set(true);
    const payload = {
      name: this.draft.name.trim(),
      endpoint: this.draft.endpoint.trim(),
      bucket: this.draft.bucket.trim(),
      region: this.draft.region.trim() || "us-east-1",
      access_key: this.draft.access_key.trim(),
      secret_key: this.draft.secret_key,
      prefix: this.draft.prefix,
      force_path_style: this.draft.force_path_style,
      ca_certificate: this.usesHttpsS3() ? this.draft.ca_certificate.trim() : "",
    };
    try {
      const saved = this.selectedId
        ? await firstValueFrom(
            this.http.put<S3Profile>(
              this.apiUrl(`/api/s3-profiles/${this.selectedId}`),
              this.installation.snapshot()?.mode === "production"
                ? { access_key: payload.access_key, secret_key: payload.secret_key }
                : payload,
            ),
          )
        : await firstValueFrom(
            this.http.post<S3Profile>(this.apiUrl("/api/s3-profiles"), {
              ...payload,
              publication_only: this.publishing(),
            }),
          );
      this.checks.clear("s3", saved.id);
      this.setMessage(this.selectedId ? "Changes saved." : "Profile created.", "success");
      this.profiles.update((items) =>
        items.some((item) => item.id === saved.id)
          ? items.map((item) => (item.id === saved.id ? saved : item))
          : [...items, saved],
      );
      this.selectProfile(String(saved.id));
      await this.loadProfiles();
      this.selectProfile(String(saved.id));
    } catch (error) {
      this.setMessage(mapApiErrorMessage(error, "Failed to save S3 profile."), "error");
    } finally {
      this.saving.set(false);
    }
  }

  async deleteProfile(): Promise<void> {
    if (!this.canManage() || !this.selectedId || this.saving()) return;
    this.saving.set(true);
    try {
      await firstValueFrom(this.http.delete(this.apiUrl(`/api/s3-profiles/${this.selectedId}`)));
      this.checks.clear("s3", this.selectedId);
      this.setMessage("S3 profile deleted.", "success");
      this.profiles.update((items) => items.filter((item) => String(item.id) !== this.selectedId));
      this.selectProfile("");
      await this.loadProfiles();
    } catch (error) {
      this.setMessage(mapApiErrorMessage(error, "Failed to delete S3 profile."), "error");
    } finally {
      this.saving.set(false);
    }
  }

  private emptyDraft(): S3Profile {
    return {
      id: 0,
      publication_only: this.publishing(),
      name: "",
      endpoint: "",
      bucket: "",
      region: "us-east-1",
      access_key: "",
      secret_key: "",
      prefix: "",
      force_path_style: true,
      ca_certificate: "",
    };
  }

  private setMessage(message: string, tone: "success" | "error" | "info"): void {
    this.message.set(message);
    this.messageTone.set(tone);
  }

  private apiUrl(path: string): string {
    return `${this.basePath}${path}`;
  }
}
