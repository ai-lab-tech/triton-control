import { provideHttpClient } from "@angular/common/http";
import { provideHttpClientTesting, HttpTestingController } from "@angular/common/http/testing";
import { TestBed } from "@angular/core/testing";
import { RegistrySettingsComponent } from "./registry-settings.component";
import { BASE_PATH } from "../../api/generated";

describe("RegistrySettingsComponent", () => {
  beforeEach(() =>
    TestBed.configureTestingModule({
      imports: [RegistrySettingsComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: BASE_PATH, useValue: "" },
      ],
    }),
  );
  afterEach(() => TestBed.inject(HttpTestingController).verify());
  async function configuredComponent() {
    const fixture = TestBed.createComponent(RegistrySettingsComponent);
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.imported = true;
    TestBed.inject(HttpTestingController)
      .expectOne("/api/settings/registry")
      .flush({ configured: true });
    await Promise.resolve();
    return component;
  }

  it("loads status without populating the credential editor", async () => {
    // Arrange
    const fixture = TestBed.createComponent(RegistrySettingsComponent);
    const component = fixture.componentInstance;
    const http = TestBed.inject(HttpTestingController);
    // Act
    http.expectOne("/api/settings/registry").flush({
      configured: true,
      registry_addresses: ["ghcr.io", "localhost:5000"],
    });
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    expect(component.configured()).toBeTrue();
    expect(component.draft).toBe("");
    const card: HTMLElement = fixture.nativeElement;
    expect(
      Array.from(
        card.querySelectorAll(".entry"),
        (item) =>
          item.querySelector("small")?.textContent ?? item.querySelector("strong")?.textContent,
      ),
    ).toEqual(["ghcr.io", "localhost:5000"]);
    expect(card.querySelector("textarea")).toBeNull();
    const actions = card.querySelectorAll<HTMLButtonElement>(".row-actions button");
    expect(actions.length).toBe(6);
    expect(card.querySelector("[aria-haspopup=menu]")).toBeNull();
    actions[2].click();
    fixture.detectChanges();
    expect(card.querySelector("dialog[open]")?.textContent).toContain("ghcr.io");
    expect(component.configured()).toBeTrue();
    component.close();
  });

  it("shows an unavailable status after a load failure and updates the badge on retry", async () => {
    // Arrange
    const fixture = TestBed.createComponent(RegistrySettingsComponent);
    const http = TestBed.inject(HttpTestingController);
    const card: HTMLElement = fixture.nativeElement;
    fixture.detectChanges();
    const loading = card.querySelector(".chip")?.textContent;

    http.expectOne("/api/settings/registry").flush(null, {
      status: 503,
      statusText: "Service Unavailable",
    });
    await fixture.whenStable();
    fixture.detectChanges();
    const unavailable = card.querySelector(".chip")?.textContent;
    const retry = card.querySelector("button");
    // Act

    retry?.click();
    http.expectOne("/api/settings/registry").flush({ configured: false });
    await fixture.whenStable();
    fixture.detectChanges();
    // Assert
    expect(loading).toContain("Loading status");
    expect(unavailable).toContain("Status unavailable");
    expect(retry?.textContent).toContain("Retry");
    expect(card.textContent).toContain("No registries connected");
    expect(card.querySelector("button")?.textContent).toContain("Add registry");
  });

  it("saves credentials and clears the editor after success", async () => {
    // Arrange
    const component = await configuredComponent();
    const secret = '{"auths":{"registry":{"auth":"secret"}}}';
    component.draft = secret;
    const http = TestBed.inject(HttpTestingController);
    // Act
    const saved = component.save(false);
    const req = http.expectOne("/api/settings/registry");
    req.flush({ configured: true });
    await saved;
    // Assert
    expect(req.request.method).toBe("PATCH");
    expect(req.request.body).toEqual({ dockerconfigjson: secret });
    expect(component.draft).toBe("");
    expect(component.configured()).toBeTrue();
  });

  it("removes stored credentials explicitly", async () => {
    // Arrange
    const component = await configuredComponent();
    const http = TestBed.inject(HttpTestingController);
    // Act
    component.open("remove", "ghcr.io");
    const saved = component.save(true);
    const req = http.expectOne("/api/settings/registry?address=ghcr.io");
    req.flush({ configured: false });
    await saved;
    // Assert
    expect(req.request.body).toEqual({ dockerconfigjson: "" });
    expect(component.configured()).toBeFalse();
  });

  it("preserves the draft when saving fails", async () => {
    // Arrange
    const component = await configuredComponent();
    component.draft = "invalid";
    const http = TestBed.inject(HttpTestingController);
    // Act
    const saved = component.save(false);
    http
      .expectOne("/api/settings/registry")
      .flush({ detail: "Invalid config" }, { status: 422, statusText: "Invalid" });
    await saved;
    // Assert
    expect(component.draft).toBe("invalid");
    expect(component.busy()).toBeFalse();
    expect(component.message()).toContain("Invalid config");
  });

  it("uses a single scoped credential change and forgets the token", async () => {
    const c = await configuredComponent();
    c.open("edit", "ghcr.io");
    c.user = "demo";
    c.token = "sample";
    const saved = c.save();
    const req = TestBed.inject(HttpTestingController).expectOne(
      "/api/settings/registry?address=ghcr.io",
    );
    expect(JSON.parse(req.request.body.dockerconfigjson)).toEqual({
      auths: { "ghcr.io": { auth: btoa("demo:sample") } },
    });
    req.flush({ configured: true, registry_addresses: ["ghcr.io", "docker.io"] });
    await saved;
    expect(c.token).toBe("");
    expect(c.registryAddresses()).toEqual(["ghcr.io", "docker.io"]);
    expect(c.checks().size).toBe(0);
  });
  it("distinguishes reachability from authentication", async () => {
    const c = await configuredComponent();
    const check = c.test("ghcr.io");
    TestBed.inject(HttpTestingController)
      .expectOne("/api/settings/registry/test?address=ghcr.io")
      .flush("reachable");
    await check;
    expect(c.checks().get("ghcr.io")?.status).toBe("Reachable");
  });
});
