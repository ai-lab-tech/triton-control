import { TestBed } from "@angular/core/testing";
import { of, throwError } from "rxjs";
import { PublishDestinationsService, TeamsService } from "../../api/generated";
import { PublishDestinationsComponent } from "./publish-destinations.component";

describe("PublishDestinationsComponent", () => {
  const repository = {
    id: "repo",
    name: "Repository",
    kind: "github",
    endpoint: "https://github.com/team/repo",
  };
  const discover = jasmine.createSpy();
  let picker: PublishDestinationsComponent;
  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        {
          provide: PublishDestinationsService,
          useValue: { listBranchesApiPublishDestinationsConnectionsKeyBranchesGet: discover },
        },
        { provide: TeamsService, useValue: {} },
      ],
    });
    picker = TestBed.createComponent(PublishDestinationsComponent).componentInstance;
    picker.connections.set([repository]);
  });
  it("loads branches for the edited repository and retains the saved branch", async () => {
    // Arrange
    discover.and.returnValue(of(["main", "release"]));
    picker.branches.set(["unrelated"]);
    // Act
    await picker.edit({
      id: "destination",
      team_id: "team",
      name: "Destination",
      model_connection: "s3",
      metadata_connection: repository.id,
      models: { bucket: "models" },
      branch: "release",
    });
    // Assert
    expect(picker.branches()).toEqual(["main", "release"]);
    expect(picker.form.branch).toBe("release");
  });
  it("reports partial success when branch discovery fails after a writer is saved", async () => {
    // Arrange
    discover.and.returnValue(throwError(() => new Error("discovery unavailable")));
    picker.editing = true;
    // Act
    await picker.connected(repository);
    // Assert
    expect(picker.error()).toContain("Writer saved.");
    expect(picker.message()).toBe("");
    expect(picker.branches()).toEqual([]);
  });
});
