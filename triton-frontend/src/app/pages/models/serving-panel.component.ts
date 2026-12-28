import { COMMUNITY_MAX_COPIES, validCopies } from "../../shared/capacity";
import { ResourceSummaryComponent } from "../../shared/resource-summary.component";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { Component, inject, input, output, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { firstValueFrom } from "rxjs";
import { ModelImportService, TargetStatus, UserDTO, UsersService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import type { Entry } from "./models.component";

export function changeNotes(entries: Entry[], entry: Entry, path?: string[]): string[] {
  const versions = new Map(
    entries.filter((item) => item.target === entry.target).map((item) => [item.digest, item]),
  );
  return (path?.length ? path : [entry.digest]).flatMap((digest) => {
    const version = digest === entry.digest ? entry : versions.get(digest);
    const handoff = version?.lineage?.handoff;
    const note = handoff?.source?.client_changes;
    if (!handoff?.breaking_api_change || !note) return [];
    const revision = handoff.revision;
    const label =
      revision && /^\d{1,6}$/.test(revision)
        ? "Revision " + revision
        : version?.release.metadata.name;
    return [label + " · " + note];
  });
}

export function actionFor(target: TargetStatus, digest: string) {
  if (!target.active) return "Start serving";
  if (target.active === digest) return "Already serving";
  return target.history.includes(digest) ? "Restore" : "Update";
}

export function accepts(target: TargetStatus, entry: Entry) {
  return (
    entry.release.spec.repositoryAccess === "direct-s3" &&
    !target.shared &&
    !target.governed &&
    target.catalog === entry.target &&
    target.source === entry.metadata &&
    target.repository === entry.release.spec.image.split("@")[0] &&
    target.storage === entry.storage &&
    target.registry === entry.registry
  );
}

@Component({
  selector: "app-serving-panel",
  imports: [
    ResourceSummaryComponent,
    MatFormFieldModule,
    MatInputModule,
    MatButtonModule,
    FormsModule,
  ],
  templateUrl: "./serving-panel.component.html",
  styleUrl: "./models.component.scss",
  styles: [":host {padding: 0}"],
})
export class ServingPanelComponent {
  readonly entry = input.required<Entry>();
  readonly entries = input<Entry[]>([]);
  readonly targets = input.required<TargetStatus[]>();
  readonly namespace = input.required<string>();
  readonly admin = input(false);
  readonly manageAccess = output<void>();
  readonly changed = output<TargetStatus>();
  readonly closed = output<void>();
  private readonly api = inject(ModelImportService);
  private readonly directory = inject(UsersService);
  readonly busy = signal(false);
  readonly error = signal("");
  readonly people = signal<UserDTO[]>([]);
  selected?: TargetStatus;
  creating = false;
  name = "";
  readonly maxCopies = COMMUNITY_MAX_COPIES;
  replicas = 1;
  users: number[] = [];
  acknowledged = false;
  get blocked() {
    return !!this.selected?.blocked_releases?.includes(this.entry().digest);
  }
  get notes() {
    return changeNotes(
      this.entries(),
      this.entry(),
      this.selected?.breaking_paths?.[this.entry().digest],
    );
  }
  get breaking() {
    const target = this.selected;
    if (!target?.active) return false;
    return (
      target.breaking_releases?.includes(this.entry().digest) ??
      !!this.entry().lineage?.handoff?.breaking_api_change
    );
  }
  grant(id: number) {
    this.users = this.users.includes(id) ? this.users.filter((x) => x !== id) : [...this.users, id];
  }
  sameTarget(a?: TargetStatus, b?: TargetStatus) {
    return a?.name === b?.name && a?.revision === b?.revision;
  }
  get available() {
    return this.targets().filter((t) => t.writable && accepts(t, this.entry()));
  }
  get action() {
    return this.selected ? actionFor(this.selected, this.entry().digest) : "Start serving";
  }
  get stale() {
    return this.selected && !this.available.some((t) => this.sameTarget(t, this.selected));
  }
  async newTarget() {
    this.acknowledged = false;
    this.creating = true;
    this.selected = undefined;
    const metadata = this.entry().release.metadata;
    this.name = metadata.endpointName || metadata.name;
    this.error.set("");
    try {
      const people: UserDTO[] = await firstValueFrom(this.directory.listUsersApiAuthUsersGet());
      this.people.set(
        people.filter((p) => p.is_active && ["member", "viewer"].includes(p.role.toLowerCase())),
      );
    } catch (e) {
      this.error.set(
        mapApiErrorMessage(e, "Could not load users. Retry or create an admin-only target."),
      );
    }
  }
  async create() {
    if (this.busy() || !this.creating || !validCopies(this.replicas, this.maxCopies)) return;
    this.busy.set(true);
    this.error.set("");
    try {
      const entry = this.entry();
      const target = await firstValueFrom(
        this.api.createServingTarget({
          catalog: entry.target,
          digest: entry.digest,
          namespace: this.namespace(),
          name: this.name.trim(),
          replicas: this.replicas,
          users: this.users,
        }),
      );
      this.selected = target;
      this.changed.emit(target);
      this.creating = false;
    } catch (e) {
      this.error.set(mapApiErrorMessage(e, "Could not create this target."));
    } finally {
      this.busy.set(false);
    }
  }
  async confirm() {
    const target = this.selected;
    if (this.blocked || (this.breaking && !this.acknowledged)) return;
    if (!target || this.busy() || this.stale || target.active === this.entry().digest) return;
    this.busy.set(true);
    this.error.set("");
    try {
      const result = await firstValueFrom(
        this.api.serveRelease({
          name: target.name,
          digest: this.entry().digest,
          revision: target.revision,
          ...(this.breaking ? { accept_breaking_change: true } : {}),
        }),
      );
      this.changed.emit(result);
      this.closed.emit();
    } catch (e) {
      this.error.set(
        mapApiErrorMessage(e, "Could not start this release. Review the current target."),
      );
    } finally {
      this.busy.set(false);
    }
  }
}
