import { Component, inject } from "@angular/core";
import { ActivatedRoute, RouterLink } from "@angular/router";
import { toSignal } from "@angular/core/rxjs-interop";
import { InstallationService } from "./installation.service";

@Component({
  standalone: true,
  imports: [RouterLink],
  template: `<section class="card" aria-labelledby="policy-title">
    <h1 class="page-title" id="policy-title">This action is unavailable</h1>
    <p>{{ installation.label() }}</p>
    @if (!installation.snapshot()) {
      <p>Could not load access settings. Check your connection and try again.</p>
    } @else if (installation.snapshot()?.mode === "production") {
      <p>
        Use Development for engineering and interactive tools. In Production, you can view the
        serving instances you have access to.
      </p>
    } @else if (params().get("reason") === "production-only") {
      <p>This page is available only in a Production installation.</p>
    } @else if (params().get("reason") === "development-jobs") {
      <p>
        The engineering queue and development jobs require a Member or Admin role. Ask your
        administrator for Member access.
      </p>
    } @else {
      <p>
        Your account does not have access to this page in Development. Contact your administrator.
      </p>
    }
    <a routerLink="/instances">Return to serving instances</a>
  </section>`,
  styles: [
    `
      .card {
        max-width: 48rem;
        margin: auto;
        padding: var(--card-padding);
      }
      a {
        color: #0f766e;
        text-decoration: underline;
      }
    `,
  ],
})
export class InstallationRestrictedComponent {
  readonly params = toSignal(inject(ActivatedRoute).queryParamMap, { requireSync: true });
  readonly installation = inject(InstallationService);
}
