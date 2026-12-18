import { TestBed } from "@angular/core/testing";
import { provideMockActions } from "@ngrx/effects/testing";
import { firstValueFrom, of } from "rxjs";
import { DashboardService, InstancesService, ModelImportService } from "../../api/generated";
import { InstallationService } from "../../shared/installation/installation.service";
import { DashboardEffects } from "./dashboard.effects";
import { dashboardPageOpened } from "./dashboard.actions";
import { selectDashboardFleetHealthPercentage } from "./dashboard.selectors";

describe("Production fleet", () => {
  it("counts healthy and failed serving targets without registered instances", async () => {
    TestBed.configureTestingModule({
      providers: [
        DashboardEffects,
        provideMockActions(() => of(dashboardPageOpened())),
        { provide: InstancesService, useValue: { listInstancesApiInstancesGet: () => of([]) } },
        {
          provide: DashboardService,
          useValue: { listDashboardAlertsApiDashboardAlertsGet: () => of([]) },
        },
        {
          provide: ModelImportService,
          useValue: {
            listServingTargets: () =>
              of([
                { name: "iris", phase: "Ready", models: ["iris v1"] },
                { name: "opt", phase: "Failed" },
              ]),
          },
        },
      ],
    });
    TestBed.inject(InstallationService).snapshot.set({
      mode: "production",
      explanation: "",
      capabilities: { serving_read: true },
    });
    const result = await firstValueFrom(TestBed.inject(DashboardEffects).loadData$);
    if (!("stats" in result)) throw new Error("Missing fleet data");
    expect(result.stats.map((stat) => stat.value)).toEqual([2, 1, 1]);
    expect(result.instances[0].serving).toBeTrue();
    expect(selectDashboardFleetHealthPercentage.projector(result.stats, false)).toBe(50);
  });
});
