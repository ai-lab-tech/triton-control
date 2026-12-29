import { NgTemplateOutlet } from "@angular/common";
import { HttpClient } from "@angular/common/http";
import {
  Component,
  computed,
  ElementRef,
  inject,
  input,
  output,
  signal,
  viewChild,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatIconModule } from "@angular/material/icon";
import { MatMenuModule } from "@angular/material/menu";
import { MatTooltipModule } from "@angular/material/tooltip";
import { firstValueFrom } from "rxjs";
import { BASE_PATH } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { registryName } from "./registry-display";

interface Destination {
  reuse_pull_credentials?: boolean;
  dockerconfigjson?: string;
  push_secret?: string | null;
  namespace: string;
  allowed_repositories: string[];
}
interface Settings {
  builder: { executor_image: string; release: string };
  destination: Destination | null;
  status: string;
  has_override: boolean;
  push_credentials_saved: boolean;
  reuse_pull_credentials: boolean;
}
type Action = "add" | "edit" | "remove" | "default" | "details" | "reset";
@Component({
  selector: "app-build-settings",
  imports: [
    NgTemplateOutlet,
    FormsModule,
    MatButtonModule,
    MatIconModule,
    MatMenuModule,
    MatTooltipModule,
  ],
  styleUrl: "./registry-settings.component.scss",
  templateUrl: "./build-settings.component.html",
})
export class BuildSettingsComponent {
  private readonly http = inject(HttpClient);
  private readonly url =
    (inject(BASE_PATH, { optional: true }) ?? "").replace(/\/$/, "") +
    "/api/settings/serving-image-builds/destination";
  readonly settings = signal<Settings | null>(null);
  readonly addresses = input<string[]>([]);
  readonly addRegistry = output<void>();
  readonly panel = viewChild.required<ElementRef<HTMLDialogElement>>("panel");
  readonly repositories = computed(() => this.settings()?.destination?.allowed_repositories ?? []);
  readonly usedRegistries = computed(() =>
    this.settings()?.reuse_pull_credentials ? this.repositories().map((r) => r.split("/")[0]) : [],
  );
  readonly busy = signal(false);
  readonly message = signal("");
  readonly name = registryName;
  readonly titles = {
    add: "Add build destination",
    edit: "Edit destination",
    remove: "Remove destination",
    details: "Build details",
    default: "Set as default",
    reset: "Use installation defaults",
  };
  readonly status = computed(() => {
    const status = this.settings()?.status;
    if (status === "Builder qualified.") return "Ready";
    if (
      status?.startsWith("Local images are saved") ||
      status === "Builds publish to the selected repository."
    )
      return "Configured";
    return status === "The cluster builder still needs setup."
      ? "Setup required"
      : "Needs attention";
  });
  action: Action = "add";
  index = -1;
  namespace = "";
  target = "";
  path = "";
  pushCredentials = "";
  reusePull = false;
  anonymous = false;
  constructor() {
    void this.load();
  }
  load() {
    return this.request("GET");
  }
  open(action: Action, index = -1) {
    const current = this.settings();
    if (!current) return;
    this.message.set("");
    this.action = action;
    this.index = index;
    this.namespace = current.destination?.namespace ?? "triton-builds";
    this.pushCredentials = "";
    this.reusePull = current.reuse_pull_credentials ?? false;
    this.anonymous = false;
    const repo = this.repositories()[index] ?? "";
    const host = repo.split("/")[0];
    const known = this.addresses().includes(host);
    this.target = known ? host : repo || (action === "add" && current.destination) ? "custom" : "";
    this.path = known ? repo.slice(host.length + 1) : repo;
    this.panel().nativeElement.showModal();
  }
  close() {
    this.panel().nativeElement.close();
    this.pushCredentials = "";
    this.message.set("");
  }
  registryAdded(host: string) {
    if (this.panel().nativeElement.open) this.select(host);
  }
  select(target: string) {
    if (target === "add") {
      this.addRegistry.emit();
      return;
    }
    this.target = target;
    this.path = "";
    if (
      !this.repositories().length &&
      !this.settings()?.push_credentials_saved &&
      !this.settings()?.destination?.push_secret
    ) {
      this.reusePull =
        !!target && target !== "custom" && !this.anonymous && !this.pushCredentials.trim();
    }
  }
  async test(repo: string) {
    this.busy.set(true);
    this.message.set("Checking destination…");
    try {
      const result = await firstValueFrom(
        this.http.post<{ detail: string }>(this.url + "/test", null, {
          params: { repository: repo },
        }),
      );
      this.message.set(result.detail);
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Destination check failed."));
    } finally {
      this.busy.set(false);
    }
  }
  save() {
    const repos = [...this.repositories()];
    if (this.action === "reset") return this.request("DELETE");
    if (this.action === "default") {
      repos.unshift(...repos.splice(this.index, 1));
    } else if (this.action === "remove") {
      repos.splice(this.index, 1);
    } else if (this.target) {
      const repo = (this.target === "custom" ? "" : this.target + "/") + this.path.trim();
      if (
        !/^[a-z0-9.-]+(:[0-9]+)?\/[a-z0-9._-]+(\/[a-z0-9._-]+)*$/.test(repo) ||
        repo.includes("..")
      ) {
        this.message.set("Enter a registry and repository without a tag.");
        return;
      }
      if (repos.some((r, i) => i !== this.index && r === repo)) {
        this.message.set("Destination already exists.");
        return;
      }
      repos[this.index < 0 ? repos.length : this.index] = repo;
    } else if (this.index >= 0) {
      repos.splice(this.index, 1);
    }
    if (!this.namespace.trim()) {
      this.message.set("Enter a build namespace in Advanced build settings.");
      return;
    }
    if (!repos.length && this.repositories().length) this.reusePull = false;
    const clear =
      this.anonymous ||
      (!this.reusePull && this.settings()?.reuse_pull_credentials && !this.pushCredentials.trim());
    return this.request("PUT", {
      namespace: this.namespace.trim(),
      allowed_repositories: repos,
      reuse_pull_credentials: this.reusePull,
      dockerconfigjson: this.reusePull
        ? undefined
        : clear
          ? ""
          : this.pushCredentials.trim() || undefined,
    });
  }
  private async request(method: "GET" | "PUT" | "DELETE", body?: Destination) {
    if (this.busy()) return;
    this.busy.set(true);
    this.message.set("");
    try {
      const result = await firstValueFrom(this.http.request<Settings>(method, this.url, { body }));
      this.settings.set(result);
      this.namespace = result.destination?.namespace ?? "triton-builds";
      this.reusePull = result.reuse_pull_credentials ?? false;
      this.pushCredentials = "";
      if (method !== "GET") {
        this.close();
        this.message.set(
          method === "PUT" ? "Build destination saved." : "Using installation defaults.",
        );
      }
    } catch (error) {
      this.message.set(mapApiErrorMessage(error, "Could not access the build destination."));
    } finally {
      this.busy.set(false);
    }
  }
}
