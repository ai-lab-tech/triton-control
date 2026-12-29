import { ActivatedRoute } from "@angular/router";
import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { ImportProfileListComponent } from "./import-profile-list.component";

describe("Production profiles", () => {
  for (const confirmed of [false, true]) {
    it(
      confirmed
        ? "clears credentials when switching use cases"
        : "preserves credentials on cancelled use case changes",
      async () => {
        // Arrange
        TestBed.configureTestingModule({
          providers: [
            {
              provide: ModelImportService,
              useValue: {
                catalogApiModelsGet: () =>
                  of({ bindings: [], role: "member", use_cases: ["north", "south"] }),
              },
            },
          ],
        });
        const fixture = TestBed.createComponent(ImportProfileListComponent);
        fixture.detectChanges();
        await fixture.whenStable();
        const page = fixture.componentInstance;
        page.add("north");
        fixture.detectChanges();
        page.form()!.username = "reader";
        page.form()!.password = "sample";
        const picker = { value: "south" };
        spyOn(window, "confirm").and.returnValue(confirmed);

        // Act
        page.changeTarget("south", picker);
        fixture.detectChanges();

        // Assert
        expect(picker.value).toBe(confirmed ? "south" : "north");
        expect(page.editor?.target).toBe(picker.value);
        expect(page.form()?.username).toBe(confirmed ? "" : "reader");
        expect(page.form()?.password).toBe(confirmed ? "" : "sample");
        expect(page.canLeave()).toBe(confirmed);
      },
    );
  }

  function registryPage() {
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
    return TestBed.createComponent(ImportProfileListComponent);
  }
  it("uses registry credentials for import without a standalone connection test", async () => {
    // Arrange
    const fixture = registryPage();

    // Act
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Container Registries");
    expect(fixture.nativeElement.textContent).toContain(
      "Image access is verified during model import.",
    );
    expect(fixture.nativeElement.textContent).not.toContain("Test connection");
  });

  it("opens a registry draft on the registries page", async () => {
    // Arrange
    const fixture = registryPage();
    fixture.detectChanges();
    await fixture.whenStable();

    // Act
    fixture.componentInstance.add();

    // Assert
    expect(fixture.componentInstance.editor?.provider).toBe("registry");
  });
  for (const provider of ["git", "s3"]) {
    async function profilePage() {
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
      return fixture;
    }

    it("lists only authorized " + provider + " connections and respects edit grants", async () => {
      // Arrange
      const fixture = await profilePage();

      // Act
      fixture.detectChanges();

      // Assert
      expect(fixture.nativeElement.querySelectorAll("article").length).toBe(1);
      expect(fixture.nativeElement.textContent).toContain(provider + ".example.org");
      expect(fixture.nativeElement.textContent).toContain("Revision 4");
      expect(fixture.nativeElement.textContent).toContain("Test connection");
      expect(fixture.nativeElement.textContent).not.toContain("Delete unused profile");
      expect(fixture.nativeElement.textContent.includes("Edit profile")).toBe(provider === "s3");
    });

    it("offers a way to clear an unmatched " + provider + " search", async () => {
      // Arrange
      const fixture = await profilePage();

      // Act
      fixture.componentInstance.query = "another";
      fixture.detectChanges();
      // Assert
      expect(fixture.nativeElement.textContent).toContain("No matching profiles.");
      expect(fixture.nativeElement.textContent).toContain("Clear search");
    });
  }
});
