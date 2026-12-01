import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { PublishDestinationsService } from "../../api/generated";
import { ConnectionEditorComponent } from "./connection-editor.component";

describe("ConnectionEditorComponent", () => {
  it("clears credentials and identity settings before creating a writer for another provider", async () => {
    // Arrange
    const create = jasmine.createSpy().and.returnValue(of({ id: "git" }));
    TestBed.configureTestingModule({
      providers: [
        {
          provide: PublishDestinationsService,
          useValue: {
            createConnectionApiPublishDestinationsConnectionsPost: create,
          },
        },
      ],
    });
    const editor = TestBed.createComponent(ConnectionEditorComponent).componentInstance;
    Object.assign(editor, {
      accessKey: "s3-key",
      secret: "s3-secret",
      identity: true,
      endpoint: "https://s3.example",
    });
    // Act
    editor.changeProvider("gitlab");
    expect(editor.secret).toBe("");
    expect(editor.endpoint).toBe("");
    editor.secret = "git-token";
    editor.endpoint = "https://git.example/group/repo";
    await editor.save();
    // Assert
    expect(create).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({
        kind: "gitlab",
        workload_identity: false,
        credentials: { access_key: "", secret: "git-token" },
      }),
    );
  });
});
