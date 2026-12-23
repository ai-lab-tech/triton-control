import { Component, computed, input, output, signal } from "@angular/core";
import { OverlayModule } from "@angular/cdk/overlay";
import { FormsModule } from "@angular/forms";
import { MatButtonModule } from "@angular/material/button";
import { MatCheckboxModule } from "@angular/material/checkbox";
import { A11yModule } from "@angular/cdk/a11y";

@Component({
  selector: "app-instance-picker",
  imports: [OverlayModule, A11yModule, FormsModule, MatButtonModule, MatCheckboxModule],
  template: ` <button
      mat-button
      color="primary"
      cdkOverlayOrigin
      #anchor="cdkOverlayOrigin"
      [disabled]="disabled()"
      [attr.aria-label]="'Assign instances to ' + name()"
      [attr.aria-expanded]="open()"
      (click)="start()"
    >
      {{
        assigned().length
          ? assigned().length + (assigned().length === 1 ? " instance ▾" : " instances ▾")
          : "+ Assign"
      }}
    </button>
    <ng-template
      cdkConnectedOverlay
      [cdkConnectedOverlayOrigin]="anchor"
      [cdkConnectedOverlayOpen]="open()"
      [cdkConnectedOverlayHasBackdrop]="true"
      cdkConnectedOverlayBackdropClass="cdk-overlay-transparent-backdrop"
      [cdkConnectedOverlayPush]="true"
      [cdkConnectedOverlayViewportMargin]="10"
      (backdropClick)="open.set(false)"
      (detach)="open.set(false)"
    >
      <section
        role="dialog"
        aria-modal="true"
        [attr.aria-label]="'Assign instances to ' + name()"
        cdkTrapFocus
        [cdkTrapFocusAutoCapture]="true"
        (keydown.escape)="open.set(false)"
      >
        <header>
          Assign instances
          <button mat-icon-button aria-label="Close" (click)="open.set(false)">×</button>
        </header>
        <input
          type="search"
          cdkFocusInitial
          placeholder="Search instances"
          aria-label="Search instances"
          [(ngModel)]="query"
        />
        <div class="options">
          @for (item of filtered(); track item) {
            <mat-checkbox
              [checked]="values().includes(item)"
              (change)="toggle(item, $event.checked)"
              >{{ item }}</mat-checkbox
            >
          } @empty {
            <p>No matching instances</p>
          }
        </div>
        <footer>
          <small>{{ values().length }} selected · Not saved yet</small>
          <button mat-button (click)="open.set(false)">Cancel</button>
          <button mat-flat-button color="primary" (click)="changed.emit(values()); open.set(false)">
            Done
          </button>
        </footer>
      </section></ng-template
    >`,
  styles: [
    `
      section {
        display: grid;
        gap: 0.55rem;
        width: min(23rem, calc(100vw - 24px));
        max-height: 80dvh;
        overflow: auto;
        background: white;
        color: #1e293b;
        padding: 1rem;
        border-radius: 14px;
        border: 1px solid #dce5ef;
        box-shadow: 0 10px 24px #172b4626;
        box-sizing: border-box;
      }
      header,
      footer {
        display: flex;
        align-items: center;
        justify-content: space-between;
      }
      header {
        font-weight: 600;
      }
      footer {
        border-top: 1px solid #dce5ef;
        padding-top: 0.7rem;
        flex-wrap: wrap;
      }
      small {
        color: #536580;
        margin-right: auto;
      }
      input {
        border: 1px solid #94a3b8;
        border-radius: 9px;
        padding: 0.65rem;
        font: inherit;
        width: 100%;
      }
      .options {
        display: grid;
        max-height: 32dvh;
        overflow: auto;
        overflow-wrap: anywhere;
      }
    `,
  ],
})
export class InstancePickerComponent {
  readonly assigned = input.required<string[]>();
  readonly instances = input.required<string[]>();
  readonly name = input.required<string>();
  readonly disabled = input(false);
  readonly changed = output<string[]>();
  readonly open = signal(false);
  readonly query = signal("");
  readonly values = signal<string[]>([]);
  readonly filtered = computed(() =>
    [...new Set([...this.assigned(), ...this.instances()])].filter((i) =>
      i.toLowerCase().includes(this.query().trim().toLowerCase()),
    ),
  );
  start() {
    this.query.set("");
    this.values.set(this.assigned());
    this.open.set(true);
  }
  toggle(item: string, checked: boolean) {
    this.values.update((values) =>
      checked ? [...values, item] : values.filter((v) => v !== item),
    );
  }
}
