import { DatePipe, NgTemplateOutlet } from "@angular/common";
import { ActivatedRoute } from "@angular/router";
import { SettingsService } from "../../api/generated";
import {
  Component,
  Injector,
  ElementRef,
  viewChild,
  effect,
  inject,
  input,
  OnInit,
  output,
  signal,
} from "@angular/core";
import { MatButtonModule } from "@angular/material/button";
import { MatCheckboxModule } from "@angular/material/checkbox";
import { MatIconModule } from "@angular/material/icon";
import { MatMenuModule } from "@angular/material/menu";
import { RouterLink } from "@angular/router";
import { FormsModule } from "@angular/forms";
import { firstValueFrom } from "rxjs";
import {
  ConnectionDetails,
  Destination,
  DestinationCheck,
  DestinationInput,
  Preview,
  PublishDestinationsService,
  S3ProfileDTO,
  S3ProfilesService,
  TeamDTO,
  TeamsService,
} from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { ConnectionEditorComponent } from "./connection-editor.component";

@Component({
  selector: "app-publish-destinations",
  standalone: true,
  imports: [
    DatePipe,
    NgTemplateOutlet,
    MatButtonModule,
    MatCheckboxModule,
    MatIconModule,
    MatMenuModule,
    FormsModule,
    ConnectionEditorComponent,
    RouterLink,
  ],
  templateUrl: "./publish-destinations.component.html",
  styleUrl: "./publish-destinations.component.scss",
})
export class PublishDestinationsComponent implements OnInit {
  readonly results = signal(new Map<string, DestinationCheck>());
  readonly testing = signal("");
  readonly activeId = signal("");
  search = "";
  matching() {
    const term = this.search.trim().toLowerCase();
    if (!term) return this.visibleEntries();
    return this.visibleEntries().filter((d) =>
      [
        d.name,
        this.teamName(d.team_id),
        this.profileName(d.model_connection),
        this.profileName(d.metadata_connection),
      ].some((value) => value?.toLowerCase().includes(term)),
    );
  }
  active(): Destination | undefined {
    const rows = this.matching();
    return rows.find((row) => row.id === this.activeId()) ?? rows[0];
  }
  statusLabel(id: string) {
    if (this.testing() === id) return "Testing…";
    const result = this.results().get(id);
    return result ? (result.ok ? "Test passed" : "Test failed") : "No test result";
  }
  async copy(value: string) {
    this.message.set("");
    this.error.set("");
    try {
      await navigator.clipboard.writeText(value);
      this.message.set("Copied to clipboard.");
    } catch {
      this.error.set("Could not copy. Select the text and copy it manually.");
    }
  }
  async credentialsChanged() {
    this.connectionEditor = false;
    this.results.set(new Map());
    await this.run(() => this.load());
  }
  private readonly injector = inject(Injector);
  private readonly route = inject(ActivatedRoute, { optional: true });
  readonly standalonePage = this.route?.snapshot?.routeConfig?.path === "connections/destinations";
  readonly validation = signal("Loading…");
  readonly steps = ["General", "Model storage", "Configuration", "Review"];
  readonly dialog = viewChild<ElementRef<HTMLDialogElement>>("wizard");
  constructor() {
    effect(() => {
      const dialog = this.dialog()?.nativeElement;
      if (dialog && !dialog.open) dialog.showModal();
    });
  }
  step = 0;
  newStorage = false;
  newGit = false;
  git = this.emptyGit();
  private emptyGit() {
    return { name: "", kind: "github", endpoint: "", ca_pem: "", secret: "" };
  }
  cancelGit() {
    this.newGit = false;
    this.git = this.emptyGit();
    this.error.set("");
  }
  async createGit() {
    let created: ConnectionDetails | undefined;
    await this.run(async () => {
      const { secret, ...profile } = this.git;
      const saved = await firstValueFrom(
        this.api.createConnectionApiPublishDestinationsConnectionsPost({
          ...profile,
          credentials: { secret },
        }),
      );
      this.connections.update((rows) => [...rows, saved]);
      created = saved;
      this.cancelGit();
    });
    if (created) await this.selectMetadata(created.id);
  }
  profilePath(id: string | number) {
    if (this.profiles().some((p) => p.id === id)) return "/s3-profiles/publishing";
    return this.repositories().some((p) => p.id === id) ? "/git-profiles" : null;
  }
  readonly linkedName = this.route?.snapshot?.queryParamMap?.get("destination");
  readonly linkedProfile = this.route?.snapshot?.queryParamMap?.get("profile");
  readonly filtered = signal(true);
  visibleEntries() {
    if (!this.standalonePage || !this.filtered() || !this.linkedName || !this.linkedProfile)
      return this.entries();
    return this.entries().filter(
      (d) =>
        d.name === this.linkedName &&
        [d.model_connection, d.metadata_connection].some((id) => String(id) === this.linkedProfile),
    );
  }
  storage = this.emptyStorage();
  private emptyStorage() {
    return {
      name: "",
      bucket: "",
      endpoint: "",
      access_key: "",
      secret_key: "",
      region: "us-east-1",
      prefix: "",
      ca_certificate: "",
      force_path_style: true,
      publication_only: true,
    };
  }
  async createStorage() {
    await this.run(async () => {
      const saved = await firstValueFrom(
        this.profilesApi.createS3ProfileApiS3ProfilesPost({ ...this.storage }),
      );
      this.profiles.update((rows) => [...rows, saved]);
      this.selectStorage(saved.id);
      this.cancelStorage();
    });
  }
  cancelStorage() {
    this.newStorage = false;
    this.storage = this.emptyStorage();
  }
  move(delta: number) {
    this.message.set("");
    this.error.set("");
    this.step += delta;
    this.dialog()?.nativeElement.scrollTo(0, 0);
  }
  profileName(id: string | number) {
    return (
      this.profiles().find((p) => p.id === id)?.name ??
      this.connections().find((p) => p.id === id)?.name ??
      "S3"
    );
  }
  async testSaved(item: Destination) {
    await this.run(async () => {
      this.testing.set(item.id);
      try {
        const result = await firstValueFrom(
          this.api.checkSavedDestinationApiPublishDestinationsKeyTestPost(item.id),
        );
        this.results.update((previous) => new Map(previous).set(item.id, result));
      } finally {
        this.testing.set("");
      }
    });
  }
  private checkMessage(storage: boolean) {
    return storage
      ? "Temporary S3 objects verified. Release file permissions were not tested."
      : "Temporary model storage and Git branch checks passed.";
  }
  private async loadValidation() {
    try {
      const data = await firstValueFrom(
        this.injector.get(SettingsService).readApiSettingsModelPreparationGet(),
      );
      const rule = data.limits.require_model_validation;
      this.validation.set(rule === true ? "Required" : rule === false ? "Disabled" : "Per handoff");
    } catch {
      this.validation.set("Unavailable");
    }
  }
  readonly task = input<string>();
  readonly destinationChosen = output<string>();
  readonly team = input<string>();
  private readonly api = inject(PublishDestinationsService);
  private readonly profilesApi = inject(S3ProfilesService);
  readonly profiles = signal<S3ProfileDTO[]>([]);
  private readonly teamsApi = inject(TeamsService);
  readonly entries = signal<Destination[]>([]);
  readonly connections = signal<ConnectionDetails[]>([]);
  readonly teams = signal<TeamDTO[]>([]);
  readonly canManage = signal(false);
  readonly preview = signal<Preview | null>(null);
  readonly busy = signal(false);
  readonly message = signal("");
  readonly error = signal("");
  selected = "";
  editing = false;
  editingId = "";
  connectionEditor = false;
  rotating?: ConnectionDetails;
  form = this.blank();
  metadataId: string | number = "";
  legacyModel = "";
  legacyMetadata = "";
  storageOptionsOpen = false;
  serving = { requests: { cpu: "", memory: "" }, limits: { cpu: "", memory: "" }, gpuCount: 0 };
  metadataBucket = "";
  metadataFolder = "";

  private blank(): DestinationInput {
    return {
      require_s3_versioning: true,
      name: "",
      team_id: this.team() ?? "",
      model_connection: "",
      metadata_connection: "",
      models: { bucket: "", prefix: "" },
      branch: null,
    };
  }

  ngOnInit() {
    void this.run(() => this.load()).then(() => {
      if (!this.task() && this.canManage() && !this.error()) {
        void this.loadValidation();
        if (this.standalonePage && this.route?.snapshot.queryParamMap.get("add") === "true")
          void this.edit();
      }
    });
  }
  private async load() {
    const task = this.task();
    const choices = await firstValueFrom(
      task
        ? this.api.workspaceChoicesApiPublishDestinationsTasksTaskIdChoicesGet(task)
        : this.api.listDestinationsApiPublishDestinationsGet(),
    );
    this.entries.set(choices.destinations);
    this.results.set(
      new Map((choices.checks ?? []).map((r: DestinationCheck) => [r.destination_id, r])),
    );
    this.canManage.set(choices.can_manage);
    this.selected = choices.selected ?? "";
    if (choices.can_manage) {
      const [connections, teams, profiles] = await Promise.all([
        firstValueFrom(this.api.listConnectionsApiPublishDestinationsConnectionsGet()),
        firstValueFrom(this.teamsApi.listTeamsApiTeamsGet()),
        firstValueFrom(this.profilesApi.listS3ProfilesApiS3ProfilesGet(true)),
      ]);
      this.profiles.set(profiles.filter((p: S3ProfileDTO) => p.publication_only));
      this.connections.set(connections.connections);
      this.teams.set(teams.filter((team: TeamDTO) => team.is_active));
    }
  }
  async edit(item?: Destination) {
    if (item && this.task()) {
      // Task choices can include a generated target name. Only edit the shared settings.
      const id = item.id;
      let saved: Destination | undefined;
      await this.run(async () => {
        const settings = await firstValueFrom(this.api.listDestinationsApiPublishDestinationsGet());
        saved = settings.destinations.find(
          (entry: Destination) => entry.id === id && entry.team_id === this.team(),
        );
        if (!saved) this.error.set("This destination is no longer available.");
      });
      if (!saved) return;
      item = saved;
    }
    this.step = 0;
    this.cancelStorage();
    this.editingId = item?.id ?? "";
    this.form = item ? { ...item, models: { ...item.models } } : this.blank();
    this.serving = structuredClone(
      item?.serving_resources ?? {
        requests: { cpu: "", memory: "" },
        limits: { cpu: "", memory: "" },
        gpuCount: 0,
      },
    );
    this.form.model_storage_binding ??= "production-models";
    this.form.registry_binding ??= "serving-registry";
    this.form.require_s3_versioning ??= true;
    this.form.team_id ||= this.teams()[0]?.id ?? "";
    this.metadataId =
      item && item.metadata_connection !== item.model_connection ? item.metadata_connection : "";
    this.metadataBucket = item?.metadata?.bucket ?? "";
    this.metadataFolder = item?.metadata?.prefix ?? "";
    this.legacyModel = typeof item?.model_connection === "string" ? item.model_connection : "";
    this.legacyMetadata = typeof this.metadataId === "string" ? this.metadataId : "";
    this.storageOptionsOpen = false;
    if (!item && this.profiles().length === 1) this.selectStorage(this.profiles()[0].id);
    this.editing = true;
    this.message.set("");
    this.error.set("");
    await this.discoverBranches(item?.branch);
  }
  teamName(id: string) {
    return this.teams().find((team) => team.id === id)?.name;
  }
  metadataLocation(item: Destination) {
    if (item.metadata) {
      const { bucket, prefix } = item.metadata;
      return `s3://${bucket}${prefix ? "/" + prefix : ""}`;
    }
    const repository = this.connections().find(
      (connection) => connection.id === item.metadata_connection,
    );
    return [repository?.name || "Git", item.branch].filter(Boolean).join(" · ");
  }
  selectedTeamName() {
    return (
      this.teams().find((entry) => entry.id === this.form.team_id)?.name ??
      "No active team available"
    );
  }
  selectStorage(id: number | string) {
    this.form.model_connection = id;
    const profile = this.profiles().find((item) => item.id === id);
    this.storageOptionsOpen = !!id && !profile;
    if (profile) {
      this.form.models = { bucket: profile.bucket, prefix: profile.prefix || "" };
      if (!this.metadataId) {
        this.metadataBucket = "";
        this.metadataFolder = profile.prefix || "";
      }
    }
  }
  async selectMetadata(id: string | number) {
    this.metadataId = id;
    const profile = this.profiles().find((item) => item.id === id);
    this.metadataBucket = profile?.bucket ?? "";
    this.metadataFolder = profile?.prefix ?? (id ? "" : this.form.models.prefix || "");
    await this.discoverBranches();
  }
  readonly branches = signal<string[]>([]);
  async discoverBranches(savedBranch?: string | null) {
    this.form.branch = savedBranch ?? null;
    this.branches.set([]);
    const connection = this.metadataId;
    if (!connection || this.metadataKind() === "s3" || typeof connection !== "string") return;
    await this.run(async () => {
      const names: string[] = await firstValueFrom(
        this.api.listBranchesApiPublishDestinationsConnectionsKeyBranchesGet(connection),
      );
      if (this.metadataId !== connection) return;
      this.branches.set(names);
    });
  }
  repositories() {
    return this.connections().filter((c) => c.kind !== "s3");
  }
  legacyWriters() {
    return this.connections().filter((c) => c.kind === "s3");
  }
  metadataKind() {
    return this.connections().find((c) => c.id === this.metadataId)?.kind ?? "s3";
  }
  closeEditor() {
    this.cancelGit();
    this.cancelStorage();
    this.error.set("");
    this.message.set("");
    this.editing = false;
  }
  get invalidEndpoint() {
    const name = this.form.target_name?.trim();
    return !!name && !/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(name);
  }
  get incomplete() {
    return (
      this.invalidEndpoint ||
      !this.form.name.trim() ||
      !this.form.team_id ||
      !this.form.model_connection ||
      !this.form.models.bucket.trim() ||
      !this.form.model_storage_binding?.trim() ||
      !this.form.registry_binding?.trim() ||
      ((Object.values(this.serving.requests).some(Boolean) ||
        Object.values(this.serving.limits).some(Boolean) ||
        !!this.serving.gpuCount) &&
        (!this.serving.requests.cpu.trim() ||
          !this.serving.requests.memory.trim() ||
          !this.serving.limits.cpu.trim() ||
          !this.serving.limits.memory.trim() ||
          !Number.isInteger(this.serving.gpuCount) ||
          this.serving.gpuCount < 0))
    );
  }

  private payload(): DestinationInput {
    const { name, team_id, model_connection, models } = this.form;
    const s3 = this.metadataKind() === "s3";
    return {
      name,
      team_id,
      model_connection,
      models,
      require_s3_versioning: this.form.require_s3_versioning ?? true,
      materializer_image: this.form.materializer_image,
      model_storage_binding: this.form.model_storage_binding,
      registry_binding: this.form.registry_binding,
      serving_resources: this.serving.requests.cpu.trim() ? this.serving : null,
      target_name: this.form.target_name?.trim() || null,
      metadata_connection: this.metadataId || model_connection,
      metadata: s3
        ? { bucket: this.metadataBucket || models.bucket, prefix: this.metadataFolder }
        : null,
      branch: s3 ? null : this.form.branch || null,
    };
  }
  async submit(test: boolean) {
    await this.run(async () => {
      const body = this.payload();
      if (test) {
        const verified = await firstValueFrom(
          this.api.testDestinationApiPublishDestinationsTestPost(body),
        );
        this.form.branch = verified.branch;
        this.message.set(this.checkMessage(!!body.metadata));
        return;
      }
      const result = await firstValueFrom(
        this.editingId
          ? this.api.updateDestinationApiPublishDestinationsKeyPut(body, this.editingId)
          : this.api.createDestinationApiPublishDestinationsPost(body),
      );
      // Both create and update run the destination probe before persisting.
      this.activeId.set(result.id);
      this.search = "";
      this.filtered.set(false);
      this.closeEditor();
      this.preview.set(null);
      await this.load();
      if (this.task() && this.selected === result.id) this.destinationChosen.emit(result.name);
      this.message.set("Destination saved.");
    });
  }
  async removeDestination(item: Destination) {
    if (!window.confirm(`Delete destination "${item.name}"?`)) return;
    await this.run(async () => {
      await firstValueFrom(this.api.deleteDestinationApiPublishDestinationsKeyDelete(item.id));
      this.filtered.set(false);
      this.search = "";
      if (this.selected === item.id) this.selected = "";
      await this.load();
      this.message.set("Destination deleted.");
    });
  }
  async choose(id: string) {
    const task = this.task();
    if (!task || !id || this.busy()) return;
    this.preview.set(null);
    await this.run(async () => {
      this.preview.set(
        await firstValueFrom(
          this.api.selectDestinationApiPublishDestinationsTasksTaskIdSelectionPut(
            { destination_id: id },
            task,
          ),
        ),
      );
      this.selected = id;
      const choice = this.entries().find((item) => item.id === id);
      if (choice) {
        this.destinationChosen.emit(choice.name);
        this.message.set(`Task destination saved: ${choice.name}.`);
      }
    });
  }
  private async run(action: () => Promise<void>) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set("");
    this.message.set("");
    try {
      await action();
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not access publish destinations."));
    } finally {
      this.busy.set(false);
    }
  }
}
