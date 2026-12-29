import { provideHttpClient } from "@angular/common/http";
import { HttpTestingController, provideHttpClientTesting } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { BASE_PATH } from "../../../api/generated";
import { AccessGroupsApiService } from "./access-groups-api.service";

describe("AccessGroupsApiService", () => {
  const url = "/control/api/access-groups";
  const assignment = {
    name: "Vision",
    use_case: "vision",
    user_ids: [4],
    instance_ids: [9],
    serving_ids: ["instance:west"],
  };
  const existing = { ...assignment, id: "one", revision: 3 };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: BASE_PATH, useValue: "/control" },
      ],
    });
  });
  afterEach(() => TestBed.inject(HttpTestingController).verify());

  it("sends both assignment types and the stored revision when updating a group", () => {
    // Arrange
    const api = TestBed.inject(AccessGroupsApiService);
    const http = TestBed.inject(HttpTestingController);

    // Act
    api.save(assignment, existing).subscribe();

    // Assert
    const request = http.expectOne({ method: "PUT", url: url + "/one" });
    expect(request.request.body).toEqual({ ...assignment, revision: 3 });
    request.flush({ ...existing, revision: 4 });
  });

  it("requires the selected group revision when deleting", () => {
    // Arrange
    const api = TestBed.inject(AccessGroupsApiService);
    const http = TestBed.inject(HttpTestingController);

    // Act
    api.delete(existing).subscribe();

    // Assert
    http.expectOne({ method: "DELETE", url: url + "/one?revision=3" }).flush(null);
  });
});
