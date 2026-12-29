import { ActivatedRoute } from "@angular/router";
import { MatIconModule } from "@angular/material/icon";
import { MatMenuModule } from "@angular/material/menu";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatDialog } from "@angular/material/dialog";
import { MatSelectModule } from "@angular/material/select";
import { MatAutocompleteModule } from "@angular/material/autocomplete";
import { ProductionConfirmComponent } from "./production-confirm.component";
import { Component, HostListener, inject, input, OnInit, signal, viewChild } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { ImportProfileEditorComponent } from "./import-profile-editor.component";
import { Profile, newProfile } from "./import-profiles";

@Component({
  selector: "app-import-profile-list",
  imports: [
    FormsModule,
    MatIconModule,
    MatMenuModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
    MatAutocompleteModule,
    MatButtonModule,
    ImportProfileEditorComponent,
  ],
  styleUrls: [
    "../s3-profiles/s3-profiles-page.component.scss",
    "../connections/profile-list.component.scss",
    "./import-profile-list.component.scss",
  ],
  templateUrl: "./import-profile-list.component.html",
})
export class ImportProfileListComponent implements OnInit {
  readonly registry = !!inject(ActivatedRoute, { optional: true })?.snapshot.data?.[
    "registryProfiles"
  ];
  readonly provider = input<"git" | "s3" | "registry">(this.registry ? "registry" : "git");
  readonly embedded = input(false);
  readonly observations = signal(new Map<string, { ok: boolean; message: string; time: string }>());
  key(p: Profile) {
    return JSON.stringify([p.target, p.name, p.revision]);
  }
  record(p: Profile, ok: boolean, message: string) {
    this.observations.update((values) =>
      new Map(values).set(this.key(p), { ok, message, time: new Date().toLocaleTimeString() }),
    );
  }
  get label() {
    return this.provider() === "git" ? "Git" : "S3";
  }
  readonly profiles = signal<Profile[]>([]);
  readonly error = signal("");
  private readonly api = inject(ModelImportService);
  readonly loading = signal(true);
  query = "";
  get filtered() {
    const term = this.query.trim().toLowerCase();
    return this.profiles().filter((p) =>
      [p.name, p.target, p.endpoint, p.bucket, p.prefix].join(" ").toLowerCase().includes(term),
    );
  }
  private readonly dialog = inject(MatDialog);
  readonly busy = signal(false);

  selected?: Profile;
  get current() {
    return (
      this.filtered.find(
        (p) => p.name === this.selected?.name && p.target === this.selected?.target,
      ) ?? this.filtered[0]
    );
  }
  select(p: Profile) {
    this.selected = p;

    this.error.set("");
  }
  async saved(p: Profile) {
    this.editor = undefined;
    this.query = "";
    this.select(p);
    await this.load();
    const saved = this.profiles().find((item) => item.name === p.name && item.target === p.target);
    if (saved && !this.registry) await this.action(saved, false);
  }
  async action(p: Profile, remove: boolean) {
    if (this.busy()) return;
    this.busy.set(true);
    this.select(p);
    const data = { target: p.target, metadata: p.name, revision: p.revision };
    try {
      if (remove) {
        const confirmed = await firstValueFrom(
          this.dialog
            .open(ProductionConfirmComponent, {
              data: {
                action: "Delete profile",
                name: p.name,
                message:
                  "Remove saved credentials from " + p.target + "? Files will stay in storage.",
              },
            })
            .afterClosed(),
        );
        if (!confirmed) return;
        await firstValueFrom(this.api.deleteUnusedProfile(data));
        this.observations.update((values) => {
          const next = new Map(values);
          next.delete(this.key(p));
          return next;
        });
        await this.load();
      } else {
        const result = await firstValueFrom(this.api.testReadProfile(data));
        this.record(p, true, result.message);
      }
    } catch (e) {
      if (remove) this.error.set(mapApiErrorMessage(e, "Could not delete this profile."));
      else this.record(p, false, mapApiErrorMessage(e, "Connection failed."));
    } finally {
      this.busy.set(false);
    }
  }
  admin = false;
  targets: string[] = [];
  editor?: Profile;
  readonly form = viewChild(ImportProfileEditorComponent);
  private baseline = "";

  private startEditor(draft: Profile) {
    this.editor = draft;
    this.baseline = JSON.stringify(draft);
  }

  private hasChanges() {
    const form = this.form();
    return (
      !!this.editor &&
      (JSON.stringify(this.editor) !== this.baseline || !!form?.username || !!form?.password)
    );
  }

  @HostListener("window:beforeunload", ["$event"])
  preventDraftLoss(event: BeforeUnloadEvent) {
    if (this.hasChanges()) event.preventDefault();
  }

  canLeave() {
    return (
      !this.form()?.busy() &&
      (!this.hasChanges() || window.confirm("Discard unsaved profile changes?"))
    );
  }

  cancel() {
    if (this.canLeave()) this.editor = undefined;
  }

  changeTarget(target: string, picker: { value: string }) {
    const draft = this.editor;
    if (!draft || draft.target === target) return;
    const form = this.form();
    if (!form?.username && !form?.password && !draft.ca && !draft.users?.length) {
      draft.target = target;
      return;
    }
    if (!this.canLeave()) {
      picker.value = draft.target;
      return;
    }
    this.add(target);
    if (form) {
      form.username = form.password = "";
      form.error.set("");
    }
  }

  ngOnInit() {
    void this.load();
  }
  async load() {
    this.loading.set(true);
    this.error.set("");
    this.profiles.set([]);
    this.targets = [];
    this.admin = false;
    try {
      const catalog = await firstValueFrom(this.api.catalogApiModelsGet());
      const profiles: Profile[] = catalog.bindings;
      this.admin = catalog.role === "admin";
      this.targets =
        catalog.role === "viewer"
          ? []
          : [
              ...new Set<string>([
                ...profiles.map((p) => p.target),
                ...(catalog.use_cases ?? []),
                ...(this.admin ? (catalog.review_targets ?? []) : []),
              ]),
            ];
      this.profiles.set(profiles.filter((p) => p.provider === this.provider()));
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not load import profiles."));
    } finally {
      this.loading.set(false);
    }
  }
  edit(p: Profile) {
    this.select(p);
    this.startEditor({ ...p, users: [...(p.users ?? [])] });
  }
  add(target = this.targets.length === 1 ? this.targets[0] : "") {
    this.startEditor(
      newProfile(
        target,
        this.registry ? "registry" : "metadata",
        { provider: this.provider(), endpoint: "", bucket: "", prefix: "" },
        this.profiles(),
      ),
    );
  }
}
