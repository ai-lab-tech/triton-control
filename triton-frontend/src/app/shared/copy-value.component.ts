import { Clipboard } from "@angular/cdk/clipboard";
import { Component, inject, input, signal } from "@angular/core";
import { MatButtonModule } from "@angular/material/button";
@Component({
  selector: "app-copy-value",
  imports: [MatButtonModule],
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
