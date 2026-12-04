import { TestBed } from "@angular/core/testing";
import { of } from "rxjs";
import { PublishDestinationsService } from "../../api/generated";
import { ConnectionEditorComponent } from "./connection-editor.component";

describe("Saved publication credentials", () => {
  it("rotates the token for a saved repository", async () => {
    const rotate = jasmine.createSpy().and.returnValue(of({ id: "repo" }));
    TestBed.configureTestingModule({
      providers: [
        {
          provide: PublishDestinationsService,
          useValue: { rotateCredentialsApiPublishDestinationsConnectionsKeyCredentialsPut: rotate },
        },
      ],
    });
    const fixture = TestBed.createComponent(ConnectionEditorComponent);
    fixture.componentRef.setInput("existing", { kind: "github", id: "repo" });
    fixture.componentInstance.secret = "new-token";
    await fixture.componentInstance.save();
    expect(rotate).toHaveBeenCalledOnceWith({ access_key: "", secret: "new-token" }, "repo");
    expect(fixture.componentInstance.secret).toBe("");
  });
});
