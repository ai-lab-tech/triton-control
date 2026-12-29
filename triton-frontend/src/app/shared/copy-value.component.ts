import { Clipboard } from "@angular/cdk/clipboard";
import { Component, inject, input, signal } from "@angular/core";
import { MatButtonModule } from "@angular/material/button";
@Component({
  selector: "app-copy-value",
  imports: [MatButtonModule],
  styles: [
    `
      :host {
        display: inline-flex;
        align-items: center;
        gap: 0.5rem;
        max-width: 100%;
        vertical-align: middle;
      }
      code {
        min-width: 0;
        overflow-wrap: anywhere;
        font-size: 0.85rem;
      }
      button {
        margin-left: auto;
        flex: none;
        min-height: var(--control-height);
        border: 1px solid #9abbb7;
        color: var(--action-hover);
        background: white;
      }
    `,
  ],
  template: ` <code [title]="value()">{{ short() }}</code>
    <button mat-button type="button" [attr.aria-label]="'Copy ' + label()" (click)="copy()">
      {{ feedback() || "Copy" }}
    </button>`,
})
export class CopyValueComponent {
  readonly value = input.required<string>();
  readonly label = input("value");
  private clipboard = inject(Clipboard);
  readonly feedback = signal("");
  short() {
    return this.value()?.replace(/sha256:([a-f0-9]{4})[a-f0-9]{56}([a-f0-9]{4})/gi, "sha256:$1…$2");
  }
  copy() {
    this.feedback.set(this.clipboard.copy(this.value()) ? "Copied" : "Copy failed");
    setTimeout(() => this.feedback.set(""), 1800);
  }
}
