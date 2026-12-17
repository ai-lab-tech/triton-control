import { Component, inject } from "@angular/core";
import { MAT_DIALOG_DATA, MatDialogModule } from "@angular/material/dialog";
import { MatButtonModule } from "@angular/material/button";

@Component({
  imports: [MatDialogModule, MatButtonModule],
  template: ` <h2 mat-dialog-title>{{ data.action }} {{ data.name }}?</h2>
    <mat-dialog-content>{{ data.message }}</mat-dialog-content>
    <mat-dialog-actions align="end">
      <button mat-button [mat-dialog-close]="false">Cancel</button>
      <button mat-flat-button color="warn" [mat-dialog-close]="true">{{ data.action }}</button>
    </mat-dialog-actions>`,
})
export class ProductionConfirmComponent {
  readonly data = inject<{ action: string; name: string; message: string }>(MAT_DIALOG_DATA);
}
