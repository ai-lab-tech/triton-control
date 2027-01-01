import { HttpErrorResponse } from "@angular/common/http";
import { Component, computed, inject, input, linkedSignal, output } from "@angular/core";
import { rxResource } from "@angular/core/rxjs-interop";
import { MatButtonModule } from "@angular/material/button";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatSelectModule } from "@angular/material/select";
import { ModelImportService } from "../../api/generated";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { CopyValueComponent } from "../../shared/copy-value.component";
import { gitReleaseLink, gitRepository, type Profile } from "./import-profiles";

interface ReleaseSource {
  key: string;
  type: string;
  location: string;
  server?: string;
  profiles: Profile[];
}

export interface ReleaseSelection {
  profile: string;
  link: string;
}

function sourceFor(profile: Profile): ReleaseSource {
  const endpoint = (profile.endpoint || "").replace(/\/+$/, "");
  const s3 = profile.provider === "s3";
  const location = s3
    ? "s3://" + profile.bucket + (profile.prefix ? "/" + profile.prefix : "")
    : gitRepository(endpoint);
  const type = s3
    ? "S3 bucket"
    : location.startsWith("https://github.com/")
      ? "GitHub repository"
      : location.startsWith("https://gitlab.com/")
        ? "GitLab repository"
        : "Git repository";
  // S3 bucket names can repeat on different storage servers.
  const key = JSON.stringify([profile.target, location, s3 ? endpoint : ""]);
  const label = location.replace(/^https:\/\/(github|gitlab)\.com\//, "");
  return { key, type, location: label, server: s3 ? endpoint : undefined, profiles: [] };
}

function releaseInfo(link: string) {
  const path = gitReleaseLink(link)?.path ?? link.split("?")[0].replace(/^s3:\/\/[^/]+\//, "");
  const file = path.slice(path.lastIndexOf("/") + 1);
  const parts = /^release-(.+)\.([^.]+)\.json$/.exec(file);
  const id = parts?.[2];
  const shortId = id && id.length > 20 ? id.slice(0, 10) + "…" + id.slice(-6) : id;
  return { link, name: parts?.[1] ?? file, id, shortId, folder: path.slice(0, -file.length) };
}

@Component({
  selector: "app-release-browser",
  imports: [MatButtonModule, MatFormFieldModule, MatSelectModule, CopyValueComponent],
  templateUrl: "./release-browser.component.html",
  styleUrl: "./release-browser.component.scss",
})
export class ReleaseBrowserComponent {
  private readonly api = inject(ModelImportService);
  readonly profiles = input.required<Profile[]>();
  readonly preferredProfile = input("");
  readonly busy = input(false);
  readonly checkRelease = output<ReleaseSelection>();
  readonly sourceChanged = output<void>();
  readonly sources = computed(() => {
    const groups = new Map<string, ReleaseSource>();
    for (const profile of this.profiles()) {
      const source = sourceFor(profile);
      const group = groups.get(source.key) ?? source;
      group.profiles.push(profile);
      groups.set(source.key, group);
    }
    return [...groups.values()];
  });
  private readonly sourceKey = linkedSignal(() => {
    const preferred = this.preferredProfile();
    return this.sources().find((s) => s.profiles.some((p) => p.name === preferred))?.key ?? "";
  });
  protected readonly profileName = linkedSignal(() => this.preferredProfile());
  readonly source = computed(() => {
    const sources = this.sources();
    return sources.length === 1 ? sources[0] : sources.find((s) => s.key === this.sourceKey());
  });
  readonly profile = computed(() => {
    const profiles = this.source()?.profiles ?? [];
    return profiles.length === 1
      ? profiles[0]
      : profiles.find((p) => p.name === this.profileName());
  });
  readonly releases = rxResource({
    params: () => this.profile(),
    stream: ({ params }) =>
      this.api.browseApiModelsBrowsePost({
        target: params.target,
        metadata: params.name,
      }),
  });
  readonly error = computed(() => {
    const error = this.releases.error();
    if (!error) return "";
    // The browse API uses 502 for provider failures as well as gateway failures.
    if (error instanceof HttpErrorResponse && error.status === 502) {
      const detail = error.error?.detail;
      if (typeof detail === "string" && detail.trim()) return detail.trim();
    }
    return mapApiErrorMessage(error, "Couldn’t load release links. Check the selected profile.");
  });
  readonly rows = computed(() =>
    this.releases.hasValue() ? this.releases.value().map(releaseInfo) : [],
  );

  selectSource(key: string) {
    this.sourceChanged.emit();
    this.profileName.set("");
    this.sourceKey.set(key);
  }
}
