import { DestroyRef, Injectable, inject, signal } from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { Subscription, of, switchMap, timer } from "rxjs";
import { mapApiErrorMessage } from "../../shared/api-error-message";
import { HandoffsApiService, HandoffRequest, RepositoryHistory } from "./handoffs-api.service";

@Injectable()
export class HandoffSourceCheck {
  private readonly api = inject(HandoffsApiService);
  private readonly destroyRef = inject(DestroyRef);
  readonly requireS3Versioning = signal(true);
  private sourceCheck?: Subscription;
  readonly checkState = signal<
    "idle" | "checking" | "verified" | "unversioned" | "blocked" | "error" | "unavailable"
  >("idle");
  readonly checkError = signal("");

  check(
    source: HandoffRequest["source"] | null,
    delay: number,
    versioning?: boolean,
    onRepository?: (history: RepositoryHistory) => void,
  ) {
    this.sourceCheck?.unsubscribe();
    this.checkState.set("idle");
    this.checkError.set("");
    if (!source) return;
    if (source.kind === "s3" && source.path.endsWith("/")) {
      this.checkError.set(
        "This path points to a folder. Select “Triton repository folder” under Model source type or enter a file path.",
      );
      this.checkState.set("error");
      return;
    }
    this.checkState.set("checking");
    this.sourceCheck = (delay ? timer(delay) : of(0))
      .pipe(
        switchMap(() => this.api.checkSource(source, versioning)),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe({
        next: (result) => {
          this.requireS3Versioning.set(result.require_s3_versioning);
          if (result.repository) onRepository?.(result.repository);
          this.checkState.set(
            result.versioned
              ? "verified"
              : result.require_s3_versioning
                ? "blocked"
                : "unversioned",
          );
        },
        error: (error) => {
          if (error.status === 404 && error.error?.detail === "Not Found") {
            this.checkState.set("unavailable");
            return;
          }
          this.checkError.set(
            mapApiErrorMessage(error, "Check the profile and model path, then try again."),
          );
          this.checkState.set("error");
        },
      });
  }
}
