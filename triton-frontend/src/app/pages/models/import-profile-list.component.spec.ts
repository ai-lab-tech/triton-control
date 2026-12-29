import { MatSelect } from "@angular/material/select";
import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { ModelImportService } from "../../api/generated";
import { ImportProfileListComponent } from "./import-profile-list.component";

describe("Production profiles", () => {
  it("keeps a test result with its original group when searching identical profile names", async () => {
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
    await page.action(page.current!, false);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("North connected");
    page.query = "south";
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("git.example.org/south");
    expect(fixture.nativeElement.textContent).not.toContain("North connected");
    page.add();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector(".profile-list")).toBeNull();
    page.cancel();
    fixture.detectChanges();
    expect(page.current?.target).toBe("south");
  });

  it("preserves the original group on cancel and clears credentials on a confirmed switch", async () => {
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
    await form.save();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain("Enter an HTTPS URL");
    expect(fixture.nativeElement.textContent).toContain("Enter the username");
    form.username = "reader";
    form.password = "sample";
    const confirm = spyOn(window, "confirm").and.returnValue(false);
    expect(page.canLeave()).toBeFalse();
    page.changeGroup("south", picker);
    expect(page.editor?.target).toBe("north");
    expect(form.password).toBe("sample");
    confirm.and.returnValue(true);
    page.changeGroup("south", picker);
    fixture.detectChanges();
    expect(page.editor?.target).toBe("south");
    expect(page.form()?.password).toBe("");
    expect(page.form()?.username).toBe("");
    expect(page.canLeave()).toBeTrue();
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
      expect(fixture.nativeElement.querySelectorAll("article").length).toBe(1);
      expect(fixture.nativeElement.textContent).toContain(provider + ".example.org");
      expect(fixture.nativeElement.textContent).toContain("Revision 4");
      expect(fixture.nativeElement.textContent).toContain("Test connection");
      expect(fixture.nativeElement.textContent).not.toContain("Delete unused profile");
      expect(fixture.nativeElement.textContent.includes("Edit profile")).toBe(provider === "s3");
      fixture.componentInstance.query = "another";
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain("No matching profiles.");
      fixture.componentInstance.add();
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain("Group · prod1");
      expect(fixture.componentInstance.editor?.target).toBe("production");
      expect(fixture.nativeElement.textContent).not.toContain("production");
    });
  }
});
