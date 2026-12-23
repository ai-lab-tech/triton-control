import { TestBed } from "@angular/core/testing";
import { HttpResponse } from "@angular/common/http";
import { provideMockActions } from "@ngrx/effects/testing";
import { Action } from "@ngrx/store";
import { Subject } from "rxjs";
import { InstancesService } from "../../api/generated";
import { InstancesInferEffects } from "./instances-infer.effects";
import { inferRequestStarted, inferResultHydrated } from "./instances-infer.actions";

describe("InstancesInferEffects", () => {
  it("discards late results after switching versions and accepts the next request", () => {
    const actions = new Subject<Action>();
    const first = new Subject<HttpResponse<object>>();
    const second = new Subject<HttpResponse<object>>();
    const infer = jasmine.createSpy().and.returnValues(first, second);
    TestBed.configureTestingModule({
      providers: [
        provideMockActions(() => actions),
        InstancesInferEffects,
        {
          provide: InstancesService,
          useValue: {
            inferInstanceModelApiInstancesInstanceIdModelsModelNameVersionsVersionInferPost: infer,
          },
        },
      ],
    });
    const result = jasmine.createSpy();
    const sub = TestBed.inject(InstancesInferEffects).runInference$.subscribe(result);
    const request = { instanceId: "7", modelName: "iris", payload: {} };
    actions.next(inferRequestStarted({ ...request, version: "1" }));
    actions.next(
      inferResultHydrated({ responseJson: "", requestLatencyMs: null, inferenceMetrics: null }),
    );
    actions.next(inferRequestStarted({ ...request, version: "2" }));
    first.next(new HttpResponse({ body: { value: 1 } }));
    expect(result).not.toHaveBeenCalled();
    second.next(new HttpResponse({ body: { value: 2 } }));
    expect(result).toHaveBeenCalledOnceWith(jasmine.objectContaining({ response: { value: 2 } }));
    sub.unsubscribe();
  });
});
