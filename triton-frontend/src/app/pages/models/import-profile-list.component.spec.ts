import { MatSelect } from "@angular/material/select";
import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { ImportProfileListComponent } from "./import-profile-list.component";

describe("Production profiles", () => {
  async function matchingProfiles() {
    const bindings = ["north", "south"].map((target) => ({
      target,
      provider: "git",
      name: "releases",
      revision: 1,
      share_target: true,
      endpoint: "https://git.example.org/" + target,
    }));
    TestBed.configureTestingModule({
      imports: [ImportProfileListComponent],
      providers: [
        {
          provide: ModelImportService,
          useValue: {
            catalogApiModelsGet: () => of({ bindings, role: "member" }),
            testReadProfile: () => of({ message: "North connected" }),
          },
        },
      ],
    });
    const fixture = TestBed.createComponent(ImportProfileListComponent);
    const page = fixture.componentInstance;
    fixture.detectChanges();
    await fixture.whenStable();
    return { fixture, page };
  }

  it("keeps connection results scoped to the tested group", async () => {
    // Arrange
    const { fixture, page } = await matchingProfiles();
    await page.action(page.current!, false);
    fixture.detectChanges();
    const before = fixture.nativeElement.textContent;

    // Act
    page.query = "south";
    fixture.detectChanges();

    // Assert
    expect(before).toContain("North connected");
    expect(fixture.nativeElement.textContent).toContain("git.example.org/south");
    expect(fixture.nativeElement.textContent).not.toContain("North connected");
  });

  it("restores the filtered selection on cancel", async () => {
    // Arrange
    const { fixture, page } = await matchingProfiles();
    page.query = "south";
    fixture.detectChanges();
    page.add();
    fixture.detectChanges();
    const list = fixture.nativeElement.querySelector(".profile-list");

    // Act
    page.cancel();
    fixture.detectChanges();

    // Assert
    expect(list).toBeNull();
    expect(page.current?.target).toBe("south");
  });

  async function editor() {
    TestBed.configureTestingModule({
      imports: [ImportProfileListComponent],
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
    page.add();
    fixture.detectChanges();
    const picker = { value: "north" } as MatSelect;
    page.changeGroup("north", picker);
    fixture.detectChanges();
    const form = page.form()!;
    return { fixture, page, picker, form };
  }

  it("shows URL and username errors for an empty profile", async () => {
    // Arrange
    const { fixture, form } = await editor();

    // Act
    await form.save();
    fixture.detectChanges();

    // Assert
    expect(fixture.nativeElement.textContent).toContain("Enter an HTTPS URL");
    expect(fixture.nativeElement.textContent).toContain("Enter the username");
  });

  for (const confirmed of [false, true]) {
    it(
      confirmed
        ? "clears credentials on group change"
        : "keeps credentials on cancelled group change",
      async () => {
        // Arrange
        const { fixture, page, picker, form } = await editor();
        form.username = "reader";
        form.password = "sample";
        spyOn(window, "confirm").and.returnValue(confirmed);

        // Act
        page.changeGroup("south", picker);
        fixture.detectChanges();

        // Assert
        expect(page.editor?.target).toBe(confirmed ? "south" : "north");
        expect(page.form()?.password).toBe(confirmed ? "" : "sample");
        expect(page.form()?.username).toBe(confirmed ? "" : "reader");
        expect(page.canLeave()).toBe(confirmed);
      },
    );
  }

  for (const provider of ["git", "s3"]) {
    async function profiles() {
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
            useValue: {
              catalogApiModelsGet: () =>
                of({ bindings, group_names: { production: "prod1" }, role: "member" }),
            },
          },
        ],
      });
      const fixture = TestBed.createComponent(ImportProfileListComponent);
      fixture.componentRef.setInput("provider", provider);
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
      return fixture;
    }

    it("lists authorized " + provider + " connections with edit permissions", async () => {
      // Arrange
      const fixture = await profiles();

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

    it("shows an empty result for an unmatched " + provider + " search", async () => {
      // Arrange
      const fixture = await profiles();

      // Act
      fixture.componentInstance.query = "another";
      fixture.detectChanges();
      // Assert
      expect(fixture.nativeElement.textContent).toContain("No matching profiles.");
    });

    it("shows the group name when adding a " + provider + " profile", async () => {
      // Arrange
      const fixture = await profiles();
      fixture.componentInstance.query = "another";
      fixture.detectChanges();

      // Act
      fixture.componentInstance.add();
      fixture.detectChanges();
      // Assert
      expect(fixture.nativeElement.textContent).toContain("Group · prod1");
      expect(fixture.componentInstance.editor?.target).toBe("production");
      expect(fixture.nativeElement.textContent).not.toContain("production");
    });
  }
});
