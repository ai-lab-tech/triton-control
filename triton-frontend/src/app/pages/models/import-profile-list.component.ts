import { ActivatedRoute, RouterLink } from "@angular/router";
import { MatIconModule } from "@angular/material/icon";
import { MatMenuModule } from "@angular/material/menu";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { MatDialog } from "@angular/material/dialog";
import { MatSelect, MatSelectModule } from "@angular/material/select";
import { ProductionConfirmComponent } from "./production-confirm.component";
import {
  afterNextRender,
  HostListener,
  viewChild,
  Component,
  ElementRef,
  inject,
  Injector,
  input,
  OnInit,
  signal,
} from "@angular/core";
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
    RouterLink,
    MatIconModule,
    MatMenuModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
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
  readonly loadError = signal("");
  readonly savedName = signal("");
  private readonly api = inject(ModelImportService);
  readonly loading = signal(true);
  query = "";
  get filtered() {
    const term = this.query.trim().toLowerCase();
    return this.profiles().filter((p) =>
      [p.name, this.groupName(p.target), p.endpoint, p.bucket, p.prefix]
        .join(" ")
        .toLowerCase()
        .includes(term),
    );
  }
  private readonly dialog = inject(MatDialog);
  readonly busy = signal(false);
  readonly testing = signal(false);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);

  private focusAfterRender(selector: string) {
    afterNextRender(() => this.host.nativeElement.querySelector<HTMLElement>(selector)?.focus(), {
      injector: this.injector,
    });
  }

  readonly form = viewChild(ImportProfileEditorComponent);
  private baseline = "";

  private dirty() {
    const form = this.form();
    return (
      !!this.editor &&
      (JSON.stringify(this.editor) !== this.baseline || !!form?.username || !!form?.password)
    );
  }

  @HostListener("window:beforeunload", ["$event"])
  preventDraftLoss(event: BeforeUnloadEvent) {
    if (this.dirty() || this.form()?.busy()) event.preventDefault();
  }

  canLeave() {
    return (
      !this.form()?.busy() && (!this.dirty() || window.confirm("Discard unsaved profile changes?"))
    );
  }

  changeGroup(target: string, picker: MatSelect) {
    const draft = this.editor;
    if (!draft || draft.revision || target === draft.target) return;
    if (!this.canLeave()) {
      picker.value = draft.target;
      return;
    }
    this.form()?.resetCredentials();
    this.startProfile(target);
  }

  cancel() {
    if (!this.canLeave()) return;
    const editing = !!this.editor?.revision;
    this.editor = undefined;
    this.focusAfterRender(editing ? ".edit-profile" : ".add-profile");
  }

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
    this.savedName.set(p.name);
    this.editor = undefined;
    this.query = "";
    this.select(p);
    await this.load();
    if (this.loadError()) this.focusAfterRender(".retry-profiles");
    const saved = this.profiles().find((item) => item.name === p.name && item.target === p.target);
    if (saved) {
      this.focusAfterRender(".profile-detail h2");
      if (!this.registry) await this.action(saved, false);
    }
  }
  async action(p: Profile, remove: boolean) {
    if (this.busy()) return;
    if (remove) this.savedName.set("");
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
                  "Remove saved credentials from " +
                  this.groupName(p.target) +
                  "? Files will stay in storage.",
              },
            })
            .afterClosed(),
        );
        if (!confirmed) return;
        await firstValueFrom(this.api.deleteUnusedProfile(data));
        this.query = "";
        this.observations.update((values) => {
          const next = new Map(values);
          next.delete(this.key(p));
          return next;
        });
        await this.retryLoad();
      } else {
        this.testing.set(true);
        const result = await firstValueFrom(this.api.testReadProfile(data));
        this.record(p, true, result.message);
      }
    } catch (e) {
      if (remove) this.error.set(mapApiErrorMessage(e, "Could not delete this profile."));
      else this.record(p, false, mapApiErrorMessage(e, "Connection failed."));
    } finally {
      this.testing.set(false);
      this.busy.set(false);
    }
  }
  admin = false;
  private groupNames: Record<string, string> = {};
  groupName(key: string) {
    return this.groupNames[key] ?? key;
  }
  targets: string[] = [];
  editor?: Profile;
  ngOnInit() {
    void this.load();
  }
  async retryLoad() {
    await this.load();
    this.focusAfterRender(this.loadError() ? ".retry-profiles" : ".profile-list h2");
  }

  private async load() {
    this.loading.set(true);
    this.error.set("");
    this.loadError.set("");
    this.profiles.set([]);
    this.targets = [];
    this.admin = false;
    try {
      const catalog = await firstValueFrom(this.api.catalogApiModelsGet());
      const profiles: Profile[] = catalog.bindings;
      this.groupNames = catalog.group_names ?? {};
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
      this.loadError.set(mapApiErrorMessage(e, "Could not load import profiles."));
    } finally {
      this.loading.set(false);
    }
  }
  edit(p: Profile) {
    this.savedName.set("");
    this.select(p);
    this.editor = { ...p };
    this.baseline = JSON.stringify(this.editor);
    this.focusAfterRender(".profile-form h2");
  }
  add() {
    if (!this.targets.length || this.busy() || this.loading()) return;
    this.savedName.set("");
    this.focusAfterRender(".profile-form h2");
    this.startProfile(this.targets.length === 1 ? this.targets[0] : "");
  }
  private startProfile(target: string) {
    this.editor = newProfile(
      target,
      this.registry ? "registry" : "metadata",
      { provider: this.provider(), endpoint: "", bucket: "", prefix: "" },
      this.profiles(),
    );
    this.baseline = JSON.stringify(this.editor);
  }
}
