import { Component, computed, inject, input, output, signal } from "@angular/core";
import { FormsModule } from "@angular/forms";
import { S3ProfileLabelComponent } from "../../shared/s3-profile-label.component";
import { ConnectionChecks } from "./connections";

interface Profile {
  id: number | string;
  name: string;
  kind?: string;
  endpoint: string;
  bucket?: string;
  publication_only?: boolean;
  publish_destinations?: string[];
  used_by_mlflow?: boolean;
  used_by_publish_destination?: boolean;
}

@Component({
  selector: "app-profile-list",
  imports: [FormsModule, S3ProfileLabelComponent],
  template: `
    @if (profiles().length > 1 || query()) {
      <input
        type="search"
        aria-label="Search profiles"
        placeholder="Search profiles…"
        name="profileSearch"
        autocomplete="off"
        [ngModel]="query()"
        (ngModelChange)="query.set($event)"
      />
    }
    <div class="list">
      @for (p of filtered(); track p.id) {
        <button
          class="profile-entry"
          [disabled]="disabled()"
          [attr.aria-current]="selected() === p.id ? 'true' : null"
          (click)="pick.emit(p)"
        >
          @if (kind() === "s3") {
            <app-s3-profile-label [profile]="p" [showDestination]="false" />
          } @else {
            <span class="profile-name">{{ p.name }}</span>
            @if (p.publish_destinations?.length) {
              <span class="usage-badge">Publish destination</span>
            }
          }
          <small>
            @if (kind() === "git") {
              {{ p.kind === "github" ? "GitHub" : "GitLab" }}
            } @else {
              {{ p.bucket ? "s3://" + p.bucket : p.endpoint }}
            }
          </small>
        </button>
      } @empty {
        <p role="status">
          {{
            query()
              ? "No matching profiles."
              : loading()
                ? "Loading profiles…"
                : "No saved profiles."
          }}
        </p>
        @if (query()) {
          <button type="button" class="clear" (click)="query.set('')">Clear search</button>
        }
      }
    </div>
  `,
  styleUrl: "./profile-list.component.scss",
})
export class ProfileListComponent<T extends Profile> {
  readonly kind = input.required<"s3" | "git">();
  readonly profiles = input.required<T[]>();
  readonly selected = input<string | number>();
  readonly disabled = input(false);
  readonly loading = input(false);
  readonly query = signal("");
  readonly pick = output<T>();
  readonly filtered = computed(() => {
    const term = this.query().trim().toLowerCase();
    return this.profiles().filter((p) =>
      [p.name, p.kind, p.bucket, p.endpoint].some((field) => field?.toLowerCase().includes(term)),
    );
  });
}
@Component({
  selector: "app-check-status",
  template: `
    @let result = checks.result(kind(), id());
    <span role="status" [class.ok]="result?.ok" [class.failed]="result?.ok === false">
      @if (result) {
        {{
          result.ok ? (kind() === "s3" ? "List passed" : "Writable branch found") : "Check failed"
        }}
        · {{ result.at }}
      } @else {
        Not tested
      }
    </span>
  `,
  styles: ["span{font-size:.85rem;color:#546781}.ok{color:#00695c}.failed{color:#b42318}"],
})
export class CheckStatusComponent {
  readonly kind = input.required<"s3" | "git">();
  readonly id = input.required<string | number>();
  readonly checks = inject(ConnectionChecks);
}
