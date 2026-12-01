import { Component, inject, input, OnInit, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { firstValueFrom } from "rxjs";
import {
  ConnectionDetails,
  Destination,
  DestinationInput,
  Preview,
  PublishDestinationsService,
  TeamDTO,
  TeamsService,
} from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { ConnectionEditorComponent } from "./connection-editor.component";

@Component({
  selector: "app-publish-destinations",
  standalone: true,
  imports: [FormsModule, ConnectionEditorComponent],
  templateUrl: "./publish-destinations.component.html",
  styleUrl: "./publish-destinations.component.scss",
})
export class PublishDestinationsComponent implements OnInit {
  readonly task = input<string>();
  readonly team = input<string>();
  private readonly api = inject(PublishDestinationsService);
  private readonly teamsApi = inject(TeamsService);
  readonly entries = signal<Destination[]>([]);
  readonly identityEndpoint = signal<string | null>(null);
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
  metadataId = "";
  metadataBucket = "";
  metadataFolder = "";

  private blank(): DestinationInput {
    return {
      name: "",
      team_id: this.team() ?? "",
      model_connection: "",
      metadata_connection: "",
      models: { bucket: "", prefix: "" },
      branch: null,
    };
  }

  ngOnInit() {
    void this.run(() => this.load());
  }
  private async load() {
    const task = this.task();
    const choices = await firstValueFrom(
      task
        ? this.api.workspaceChoicesApiPublishDestinationsTasksTaskIdChoicesGet(task)
        : this.api.listDestinationsApiPublishDestinationsGet(),
    );
    this.entries.set(choices.destinations);
    this.canManage.set(choices.can_manage);
    this.selected = choices.selected ?? this.selected;
    if (choices.can_manage) {
      const [connections, teams] = await Promise.all([
        firstValueFrom(this.api.listConnectionsApiPublishDestinationsConnectionsGet()),
        firstValueFrom(this.teamsApi.listTeamsApiTeamsGet()),
      ]);
      this.connections.set(connections.connections);
      this.identityEndpoint.set(connections.identity_endpoint);
      this.teams.set(teams.filter((team: TeamDTO) => team.is_active));
    }
  }
  async edit(item?: Destination) {
    this.editingId = item?.id ?? "";
    this.form = item ? { ...item, models: { ...item.models } } : this.blank();
    this.form.team_id ||= this.teams()[0]?.id ?? "";
    this.metadataId =
      item && item.metadata_connection !== item.model_connection ? item.metadata_connection : "";
    this.metadataBucket = item?.metadata?.bucket ?? "";
    this.metadataFolder = item?.metadata?.prefix ?? "";
    this.editing = true;
    this.message.set("");
    this.error.set("");
    await this.discoverBranches(item?.branch);
  }
  readonly branches = signal<string[]>([]);
  async discoverBranches(savedBranch?: string | null) {
    this.form.branch = savedBranch ?? null;
    this.branches.set([]);
    const connection = this.metadataId;
    if (this.metadataKind() === "s3") return;
    await this.run(async () => {
      const names: string[] = await firstValueFrom(
        this.api.listBranchesApiPublishDestinationsConnectionsKeyBranchesGet(connection),
      );
      if (this.metadataId !== connection) return;
      this.branches.set(names);
      this.form.branch = savedBranch ?? names[0] ?? null;
    });
  }
  metadataKind() {
    return this.connections().find((c) => c.id === this.metadataId)?.kind ?? "s3";
  }
  newConnection(current?: ConnectionDetails) {
    this.rotating = current;
    this.connectionEditor = true;
  }
  async connected(value: ConnectionDetails) {
    this.connections.update((rows) => [...rows.filter((row) => row.id !== value.id), value]);
    if (this.editing && !this.rotating) {
      if (value.kind === "s3" && !this.form.model_connection) this.form.model_connection = value.id;
      else {
        this.metadataId = value.id;
        await this.discoverBranches();
        if (this.error()) {
          this.error.set("Writer saved. " + this.error());
          this.connectionEditor = false;
          return;
        }
      }
    }
    this.connectionEditor = false;
    this.message.set("Writer connection saved.");
  }
  get incomplete() {
    return (
      !this.form.name.trim() ||
      !this.form.team_id ||
      !this.form.model_connection ||
      !this.form.models.bucket.trim()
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
        this.message.set("Write access verified.");
        return;
      }
      const result = await firstValueFrom(
        this.editingId
          ? this.api.updateDestinationApiPublishDestinationsKeyPut(body, this.editingId)
          : this.api.createDestinationApiPublishDestinationsPost(body),
      );
      await this.load();
      this.selected = result.id;
      this.preview.set(null);
      this.editing = false;
      this.message.set("Destination saved.");
    });
  }
  async choose() {
    const task = this.task();
    if (!task || !this.selected) return;
    await this.run(async () =>
      this.preview.set(
        await firstValueFrom(
          this.api.selectDestinationApiPublishDestinationsTasksTaskIdSelectionPut(
            { destination_id: this.selected },
            task,
          ),
        ),
      ),
    );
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
