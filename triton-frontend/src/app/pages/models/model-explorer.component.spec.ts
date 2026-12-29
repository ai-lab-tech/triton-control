import { Location } from "@angular/common";
import { provideLocationMocks } from "@angular/common/testing";
import { TestBed } from "@angular/core/testing";
import { provideRouter } from "@angular/router";
import { provideMockStore } from "@ngrx/store/testing";
import { InstallationService } from "../../shared/installation/installation.service";
import {
  selectInstances,
  selectInstancesListLoading,
  selectInstancesLoadFailed,
} from "../../state/instances-list/instances-list.selectors";
import { ModelExplorerComponent } from "./model-explorer.component";

describe("Development models", () => {
  function setup(failed = false, names = ["east", "west"]) {
    const instances = names.map((name, id) => ({
      id: String(id + 1),
      name,
      healthLive: true,
      healthReady: id === 0,
      modelNames: ["iris", "legacy"],
      repositoryModels: [
        { name: "iris", version: "2", state: "READY" },
        { name: "iris", version: "11", state: "UNAVAILABLE" },
      ],
    }));
    TestBed.configureTestingModule({
      imports: [ModelExplorerComponent],
      providers: [
        provideRouter([]),
        provideLocationMocks(),
        provideMockStore({
          selectors: [
            { selector: selectInstances, value: instances },
            { selector: selectInstancesListLoading, value: false },
            { selector: selectInstancesLoadFailed, value: failed },
          ],
        }),
      ],
    });
    TestBed.inject(InstallationService).snapshot.set({
      mode: "development",
      explanation: "Development",
      capabilities: { interactive_inference: true },
    });
    const fixture = TestBed.createComponent(ModelExplorerComponent);
    fixture.detectChanges();
    return fixture;
  }
  it("keeps duplicate names separate and offers inference only for ready versions on healthy instances", () => {
    const fixture = setup();
    const page = fixture.componentInstance;

    expect(page.rows().length).toBe(6);
    expect(page.rows()[0].version).toBe("11");
    const actions = fixture.nativeElement.querySelectorAll('a[href$="/infer"]');
    expect(actions.length).toBe(1);
    expect(actions[0].getAttribute("href")).toBe("/instances/1/models/iris/versions/2/infer");
  });

  it("filters by version and readiness together", () => {
    const page = setup().componentInstance;

    page.query.set("IRIS v2");
    const matches = page.filtered();
    page.status.set("ready");

    expect(matches.length).toBe(2);
    expect(page.filtered().map((row) => row.instance)).toEqual(["east"]);
  });

  it("clears both filters", () => {
    const page = setup().componentInstance;
    page.query.set("iris");
    page.status.set("ready");

    page.clear();

    expect(page.filtered().length).toBe(6);
  });
  it("keeps the current page when refreshing a long list", () => {
    const page = setup(
      false,
      Array.from({ length: 8 }, (_, i) => "node-" + i),
    ).componentInstance;
    page.saveFilters(1);

    page.refresh();

    expect(page.page()).toBe(1);
    expect(page.visible().length).toBe(4);
  });

  it("names the instance and version on the only link for an unavailable row", () => {
    const fixture = setup();

    const links = fixture.nativeElement.querySelectorAll("article:first-of-type a");

    expect(links.length).toBe(1);
    expect(links[0].getAttribute("aria-label")).toBe("View instance east for iris version 11");
  });

  it("restores filters on return and clamps a page that no longer exists", () => {
    const page = setup().componentInstance;
    page.query.set("iris v2");
    page.status.set("ready");
    page.saveFilters(4);
    expect(TestBed.inject(Location).path()).not.toContain("iris");
    const restored = TestBed.createComponent(ModelExplorerComponent).componentInstance;
    expect(restored.filtered().map((row) => row.instance)).toEqual(["east"]);
    expect(restored.page()).toBe(0);
  });
  it("hides stale inference actions when refreshing fails", () => {
    const fixture = setup(true);
    expect(fixture.nativeElement.querySelector("[role=alert]")).toBeTruthy();
    expect(fixture.nativeElement.querySelector('a[href$="/infer"]')).toBeNull();
  });
});
