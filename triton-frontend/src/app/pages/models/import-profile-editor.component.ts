import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { Component, inject, input, output, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService, UsersService, UserDTO } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { Profile } from "./import-profiles";

@Component({
  selector: "app-import-profile-editor",
  imports: [MatFormFieldModule, MatInputModule, FormsModule, MatButtonModule],
  templateUrl: "./import-profile-editor.component.html",
  styleUrl: "./models.component.scss",
  styles: [
    ":host{padding:0;margin:0}.credential-field{display:grid;min-width:0;gap:.375rem;font-weight:600;color:var(--ink-700)}.credential-field mat-form-field{min-width:0}",
  ],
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
  private readonly directory = inject(UsersService);
  readonly busy = signal(false);
  readonly people = signal<{ id: number; name: string; email: string }[]>([]);
  readonly error = signal("");
  username = "";
  password = "";
  async loadPeople() {
    if (!this.admin() || this.people().length) return;
    try {
      const people: UserDTO[] = await firstValueFrom(this.directory.listUsersApiAuthUsersGet());
      this.people.set(
        people.filter((p) => p.is_active && ["member", "viewer"].includes(p.role.toLowerCase())),
      );
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not load people."));
    }
  }
  togglePerson(id: number) {
    const profile = this.profile();
    const users = profile.users ?? [];
    profile.users = users.includes(id) ? users.filter((v) => v !== id) : [...users, id];
  }
  valid() {
    const d = this.profile();
    if (
      !d.target.trim() ||
      !d.endpoint.trim() ||
      (!d.revision && !this.username.trim()) ||
      Boolean(this.username.trim()) !== Boolean(this.password)
    )
      return false;
    try {
      const url = new URL(d.endpoint.trim());
      if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash)
        return false;
      if (d.provider === "git") return !!url.pathname.replace(/\//g, "");
      return url.pathname === "/" && (d.provider === "s3" ? !!d.bucket.trim() : !!d.prefix?.trim());
    } catch {
      return false;
    }
  }
  async save() {
    if (this.busy() || !this.valid()) return;
    const draft = this.profile();
    this.busy.set(true);
    this.error.set("");
    try {
      const data = {
        ...draft,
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
