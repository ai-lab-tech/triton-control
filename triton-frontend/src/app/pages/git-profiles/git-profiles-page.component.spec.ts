import { TestBed } from "@angular/core/testing";
import { of, throwError } from "rxjs";
import { PublishDestinationsService } from "../../api/generated";
import { GitProfilesPageComponent } from "./git-profiles-page.component";

describe("Git Profiles", () => {
  const profile = {
    id: "git",
    kind: "github",
    name: "Releases",
    endpoint: "https://github.com/team/models",
  };
  function setup() {
    const api = jasmine.createSpyObj("Git profiles", [
      "listConnectionsApiPublishDestinationsConnectionsGet",
      "updateGitProfileApiPublishDestinationsConnectionsKeyPut",
      "deleteGitProfileApiPublishDestinationsConnectionsKeyDelete",
    ]);
    TestBed.configureTestingModule({
      providers: [{ provide: PublishDestinationsService, useValue: api }],
    });
    return { api, page: TestBed.createComponent(GitProfilesPageComponent).componentInstance };
  }
  it("lists only saved Git repositories", async () => {
    const { api, page } = setup();
    api.listConnectionsApiPublishDestinationsConnectionsGet.and.returnValue(
      of({ connections: [profile, { ...profile, kind: "s3" }] }),
    );
    await page.ngOnInit();
    expect(page.profiles()).toEqual([profile]);
  });
  it("updates the selected profile name and CA without submitting a token", async () => {
    const { api, page } = setup();
    page.profiles.set([profile]);
    page.edit(profile);
    page.draft.name = "Production";
    api.updateGitProfileApiPublishDestinationsConnectionsKeyPut.and.returnValue(
      of({ ...profile, name: "Production" }),
    );
    await page.save();
    expect(api.updateGitProfileApiPublishDestinationsConnectionsKeyPut).toHaveBeenCalledOnceWith(
      { name: "Production", ca_pem: "" },
      "git",
    );
    expect(page.selected?.name).toBe("Production");
  });
  it("keeps the profile when deletion is rejected", async () => {
    const { api, page } = setup();
    page.open(profile);
    spyOn(window, "confirm").and.returnValue(true);
    api.deleteGitProfileApiPublishDestinationsConnectionsKeyDelete.and.returnValue(
      throwError(() => new Error("in use")),
    );
    await page.remove(profile);
    expect(page.selected).toEqual(profile);
    expect(page.error()).toBeTruthy();
  });
});
