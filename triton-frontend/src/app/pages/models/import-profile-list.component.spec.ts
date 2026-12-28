import { ActivatedRoute } from "@angular/router";
import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { ImportProfileListComponent } from "./import-profile-list.component";

describe("Production profiles", () => {
  it("uses registry credentials for import without a standalone connection test", async () => {
    TestBed.configureTestingModule({
      providers: [
        { provide: ActivatedRoute, useValue: { snapshot: { data: { registryProfiles: true } } } },
        {
          provide: ModelImportService,
          useValue: {
            catalogApiModelsGet: () =>
              of({
                bindings: [
                  {
                    provider: "registry",
                    name: "images",
                    endpoint: "https://registry.example",
                    target: "use-case",
                    prefix: "models",
                    revision: 1,
                  },
                ],
                role: "admin",
              }),
          },
        },
      ],
    });
    const fixture = TestBed.createComponent(ImportProfileListComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Container Registries");
    expect(fixture.nativeElement.textContent).toContain(
      "Image access is verified during model import.",
    );
    expect(fixture.nativeElement.textContent).not.toContain("Test connection");
    fixture.componentInstance.add();
    expect(fixture.componentInstance.editor?.provider).toBe("registry");
  });
  for (const provider of ["git", "s3"]) {
    it("lists only authorized " + provider + " connections and respects edit grants", async () => {
      const bindings = ["git", "s3"].map((kind) => ({
        target: "production",
        provider: kind,
        name: kind,
        revision: 4,
        in_use: true,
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
      expect(fixture.nativeElement.textContent).toContain("Revision 4");
      expect(fixture.nativeElement.textContent).toContain("Test connection");
      expect(fixture.nativeElement.textContent).not.toContain("Delete unused profile");
      expect(fixture.nativeElement.textContent.includes("Edit profile")).toBe(provider === "s3");
      fixture.componentInstance.query = "another";
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain("No matching profiles.");
    });
  }
});
