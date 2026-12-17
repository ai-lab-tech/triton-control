import { Injectable, Injector, inject, signal, computed, DestroyRef } from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { finalize } from "rxjs";
import { ModelImportService, TargetStatus } from "../../api/generated";
import { InstallationService } from "../../shared/installation/installation.service";
import { mapApiErrorMessage } from "../../shared/api-error-message";

@Injectable()
export class ServingTargets {
  private readonly injector = inject(Injector);
  private readonly destroy = inject(DestroyRef);
  private readonly installation = inject(InstallationService);
  readonly enabled = computed(
    () =>
      this.installation.snapshot()?.mode === "production" &&
      this.installation.allows("serving_read"),
  );
  readonly items = signal<TargetStatus[]>([]);
  readonly loaded = signal(false);
  readonly loading = signal(false);
  readonly error = signal("");

  refresh() {
    if (!this.enabled() || this.loading()) return;
    const before = this.items();
    this.loading.set(true);
    this.injector
      .get(ModelImportService)
      .listServingTargets()
      .pipe(
        takeUntilDestroyed(this.destroy),
        finalize(() => this.loading.set(false)),
      )
      .subscribe({
        next: (items) => {
          if (before !== this.items()) return;
          this.items.set(items);
          this.loaded.set(true);
          this.error.set("");
        },
        error: (e) => {
          // Keep the last snapshot on transient errors, but drop it on access loss.
          if (e?.status === 401 || e?.status === 403) this.items.set([]);
          this.error.set(mapApiErrorMessage(e, "Could not load serving targets."));
        },
      });
  }
}
