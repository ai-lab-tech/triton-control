import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { ImportProfileListComponent } from "./import-profile-list.component";

describe("Production profiles", () => {
  for (const provider of ["git", "s3", "registry"]) {
    it("lists only authorized " + provider + " connections and respects edit grants", async () => {
      const bindings = ["git", "s3", "registry"].map((kind) => ({
        target: "production",
        provider: kind,
        name: kind,
        endpoint: kind + ".example.org",
        editable: kind === "s3",
      }));
      TestBed.configureTestingModule({
        imports: [ImportProfileListComponent],
        providers: [
          {
            provide: ModelImportService,
            useValue: { catalogApiModelsGet: () => of({ bindings, role: "member" }) },
          },
        ],
      });
      const fixture = TestBed.createComponent(ImportProfileListComponent);
      fixture.componentRef.setInput("provider", provider);
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
      expect(fixture.nativeElement.querySelectorAll("article").length).toBe(1);
      expect(fixture.nativeElement.textContent).toContain(provider + ".example.org");
      expect(fixture.nativeElement.textContent.includes("Edit profile")).toBe(provider === "s3");
      fixture.componentInstance.query = "another";
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain("No matching profiles.");
    });
  }
});
