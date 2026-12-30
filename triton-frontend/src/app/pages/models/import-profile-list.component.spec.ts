import { MatSelect } from "@angular/material/select";
import { ActivatedRoute, provideRouter } from "@angular/router";
import { TestBed } from "@angular/core/testing";
import { of, throwError } from "rxjs";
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
        provideRouter([]),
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
        provideRouter([]),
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

  it("explains an invalid profile name and focuses it before submitting", async () => {
    // Arrange
    const { fixture, page, form } = await editor();
    page.editor!.name = "Bad name";
    page.editor!.endpoint = "https://git.example.org/models";
    form.username = "reader";
    form.password = "sample";

    // Act
    await form.save();
    fixture.detectChanges();

    // Assert
    const field = fixture.nativeElement.querySelector('[name="profileName"]');
    expect(document.activeElement).toBe(field);
    expect(field.closest("mat-form-field").textContent).toContain(
      "Start and end with a letter or digit",
    );
    expect(page.editor?.name).toBe("Bad name");
  });

  async function catalogRecovery(initialFailure: boolean) {
    const binding = {
      target: "lab",
      provider: "git",
      endpoint: "https://git.example.org/models",
      name: "releases",
      revision: 1,
      editable: true,
    };
    const catalog = of({ role: "admin", bindings: [binding] });
    const unavailable = throwError(() => new Error("offline"));
    const lookup = jasmine
      .createSpy()
      .and.returnValues(
        initialFailure ? unavailable : catalog,
        initialFailure ? catalog : unavailable,
      );
    const testReadProfile = jasmine.createSpy();
    TestBed.configureTestingModule({
      imports: [ImportProfileListComponent],
      providers: [
        provideRouter([]),
        {
          provide: ModelImportService,
          useValue: { catalogApiModelsGet: lookup, testReadProfile },
        },
      ],
    });
    const fixture = TestBed.createComponent(ImportProfileListComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    return { fixture, lookup, testReadProfile };
  }

  it("distinguishes an unavailable catalog from an empty one and lets the user retry", async () => {
    // Arrange
    const { fixture, lookup } = await catalogRecovery(true);
    const host = fixture.nativeElement as HTMLElement;
    const before = host.textContent;
    const retry = host.querySelector<HTMLButtonElement>(".retry-profiles")!;

    // Act
    retry.click();
    await fixture.whenStable();
    fixture.detectChanges();

    // Assert
    expect(before).toContain("Could not load import profiles");
    expect(before).not.toContain("No saved profiles");
    expect(before).not.toContain("Create a use case group");
    expect(lookup).toHaveBeenCalledTimes(2);
    expect(host.querySelector(".profile-detail h2")?.textContent).toBe("releases");
  });

  it("keeps the successful save visible when the catalog fails to refresh", async () => {
    // Arrange
    const { fixture, testReadProfile } = await catalogRecovery(false);
    const page = fixture.componentInstance;

    // Act
    await page.saved(page.current!);
    fixture.detectChanges();

    // Assert
    const host = fixture.nativeElement as HTMLElement;
    expect(host.querySelector('[role="status"]')?.textContent).toContain("Saved releases.");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain(
      "Could not load import profiles",
    );
    expect(testReadProfile).not.toHaveBeenCalled();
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
        picker.value = "south";
        page.changeGroup("south", picker);
        expect(picker.value).toBe(confirmed ? "south" : "north");
        fixture.detectChanges();

        // Assert
        expect(page.editor?.target).toBe(confirmed ? "south" : "north");
        expect(page.form()?.password).toBe(confirmed ? "" : "sample");
        expect(page.form()?.username).toBe(confirmed ? "" : "reader");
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

    it("shows the group name when adding a " + provider + " profile", async () => {
      // Arrange
      const fixture = await profilePage();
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
