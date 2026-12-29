import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { Component, ElementRef, inject, input, output, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { Profile } from "./import-profiles";

@Component({
  selector: "app-import-profile-editor",
  imports: [MatFormFieldModule, MatInputModule, FormsModule, MatButtonModule],
  templateUrl: "./import-profile-editor.component.html",
  styleUrl: "./models.component.scss",
  styles: [":host{padding:0;margin:0}"],
})
export class ImportProfileEditorComponent {
  readonly profile = input.required<Profile>();
  readonly groupName = input<string>();
  readonly admin = input(false);
  readonly retry = input(false);
  readonly testAfterSave = input(false);
  readonly saved = output<Profile>();
  readonly cancelled = output<void>();
  private readonly api = inject(ModelImportService);
  readonly busy = signal(false);
  readonly error = signal("");
  username = "";
  password = "";
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  attempted = false;
  resetCredentials() {
    this.username = this.password = "";
    this.error.set("");
    this.attempted = false;
  }
  get needsCredentials() {
    return !this.profile().revision || !!this.username.trim() || !!this.password;
  }
  valid() {
    const d = this.profile();
    if (
      !/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(d.name) ||
      !d.target.trim() ||
      !d.endpoint.trim() ||
      (!d.revision && !this.username.trim()) ||
      Boolean(this.username.trim()) !== Boolean(this.password)
    )
      return false;
    return (
      this.validEndpoint() &&
      (d.provider === "git" || (d.provider === "s3" ? !!d.bucket.trim() : !!d.prefix?.trim()))
    );
  }

  validEndpoint() {
    const d = this.profile();
    try {
      const url = new URL(d.endpoint.trim());
      if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash)
        return false;
      if (d.provider === "git") return !!url.pathname.replace(/\//g, "");
      return url.pathname === "/";
    } catch {
      return false;
    }
  }
  async save() {
    if (this.busy()) return;
    this.attempted = true;
    if (!this.valid()) {
      const d = this.profile();
      const field =
        d.provider === "s3" && !d.bucket.trim()
          ? "bucket"
          : !this.validEndpoint()
            ? "endpoint"
            : d.provider === "registry" && !d.prefix?.trim()
              ? "prefix"
              : !this.username.trim()
                ? "username"
                : "password";
      this.host.nativeElement.querySelector<HTMLInputElement>('[name="' + field + '"]')?.focus();
      return;
    }
    const draft = this.profile();
    this.busy.set(true);
    this.error.set("");
    try {
      const data = {
        ...draft,
        users: [],
        share_target: !draft.revision || !!draft.share_target,
        endpoint: draft.endpoint.trim().replace(/\/$/, ""),
        prefix: draft.prefix || null,
        username: this.username.trim() || null,
        password: this.password || null,
      };
      delete data.editable;
      delete data.in_use;
      await firstValueFrom(this.api.saveBindingApiModelsBindingsPut(data));
      this.password = this.username = "";
      this.saved.emit(draft);
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not save this profile."));
    } finally {
      this.busy.set(false);
    }
  }
}
