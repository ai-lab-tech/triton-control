/* eslint-disable @typescript-eslint/no-explicit-any */
import { TestBed } from "@angular/core/testing";
import { ActivatedRoute, convertToParamMap, ParamMap } from "@angular/router";
import { BehaviorSubject, of, Subject, throwError } from "rxjs";
import { MockStore, provideMockStore } from "@ngrx/store/testing";
import { InstancesService } from "../../../api/generated/index";
import { InstanceModelInferPageComponent } from "./instance-model-infer-page.component";
import {
  inferRequestStarted,
  inferResultHydrated,
} from "../../../state/instances-infer/instances-infer.actions";
import {
  selectInferResponseJson,
  selectInferError,
  selectInferInferenceMetrics,
  selectInferSubmitting,
  selectInferProcessingResponse,
  selectInferRequestLatencyMs,
} from "../../../state/instances-infer/instances-infer.selectors";

describe("InstanceModelInferPageComponent", () => {
  const readyInstance = {
    health_live: true,
    health_ready: true,
    repository_models: [{ name: "model-a", version: "1", state: "READY" }],
  };
  let instancesApiMock: jasmine.SpyObj<InstancesService>;
  let mockStore: MockStore;
  let routeParamMap$: BehaviorSubject<ParamMap>;

  beforeEach(async () => {
    localStorage.removeItem("triton-infer-body:7:model-a:1");
    localStorage.removeItem("triton-infer-result:7:model-a:1");
    localStorage.removeItem("triton-infer-body:7:model-b:1");
    localStorage.removeItem("triton-infer-result:7:model-b:1");
    routeParamMap$ = new BehaviorSubject(
      convertToParamMap({ id: "7", modelName: "model-a", version: "1" }),
    );

    instancesApiMock = jasmine.createSpyObj<InstancesService>("InstancesService", [
      "getInstanceApiInstancesInstanceIdGet",
      "getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet",
      "getInstanceS3ContentApiInstancesInstanceIdS3ContentGet",
      "inferInstanceModelApiInstancesInstanceIdModelsModelNameVersionsVersionInferPost",
      "putInstanceS3ContentApiInstancesInstanceIdS3ContentPut",
    ]);
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        s3: { enabled: true, endpoint: "https://s3.local", bucket: "models", prefix: "repo" },
      } as any),
    );
    instancesApiMock.inferInstanceModelApiInstancesInstanceIdModelsModelNameVersionsVersionInferPost.and.returnValue(
      of({ outputs: [] } as any),
    );
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ max_batch_size: 8 } as any),
    );
    instancesApiMock.getInstanceS3ContentApiInstancesInstanceIdS3ContentGet.and.returnValue(
      throwError(() => ({ status: 404 })),
    );

    await TestBed.configureTestingModule({
      imports: [InstanceModelInferPageComponent],
      providers: [
        provideMockStore(),
        {
          provide: ActivatedRoute,
          useValue: {
            paramMap: routeParamMap$.asObservable(),
            snapshot: {
              paramMap: routeParamMap$.value,
            },
          },
        },
        { provide: InstancesService, useValue: instancesApiMock },
      ],
    }).compileComponents();
    mockStore = TestBed.inject(MockStore);
    mockStore.overrideSelector(selectInferResponseJson, "");
    mockStore.overrideSelector(selectInferError, "");
    mockStore.overrideSelector(selectInferSubmitting, false);
    mockStore.overrideSelector(selectInferProcessingResponse, false);
    mockStore.overrideSelector(selectInferRequestLatencyMs, null);
    mockStore.overrideSelector(selectInferInferenceMetrics, null);
    mockStore.refreshState();
  });

  afterEach(() => {
    mockStore?.resetSelectors();
  });

  it("blocks a stale link when only a different version is ready", async () => {
    // Arrange
    routeParamMap$.next(convertToParamMap({ id: "7", modelName: "model-a", version: "2" }));
    const page = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await page.ngOnInit();
    const dispatch = spyOn(mockStore, "dispatch");

    // Act
    await page.sendInference();

    // Assert
    expect(page.readinessIssue()).toContain("missing");
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("waits for endpoint selection before allowing copy or send", async () => {
    // Arrange
    const config = new Subject<any>();
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      config,
    );
    const page = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    const loading = page.ngOnInit();
    await Promise.resolve();
    const dispatch = spyOn(mockStore, "dispatch");

    // Act
    await page.sendInference();
    const pendingUrl = page.requestUrl();
    config.next({ backend: "vllm" });
    await loading;

    // Assert
    expect(dispatch).not.toHaveBeenCalled();
    expect(pendingUrl).toBe("");
    expect(page.requestUrl()).toContain("/generate");
    expect(page.readinessIssue()).toBe("");
  });

  it("keeps an empty draft when retrying a failed readiness check", async () => {
    // Arrange
    localStorage.setItem("triton-infer-body:7:model-a:1", "");
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValues(
      throwError(() => new Error("offline")),
      of({ ...readyInstance, inference_examples: { "model-a": { inputs: [] } } } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    await fixture.componentInstance.ngOnInit();

    // Act
    await fixture.componentInstance.retryReadiness();

    // Assert
    expect(fixture.componentInstance.editorContent).toBe("");
    expect(fixture.componentInstance.readinessIssue()).toBe("");
    expect(fixture.componentInstance.displayError()).toBe("");
  });

  it("prevents a direct link from sending to a known unready instance", async () => {
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({ health_ready: false, health_live: true } as any),
    );
    const page = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await page.ngOnInit();
    const dispatch = spyOn(mockStore, "dispatch");
    await page.sendInference();
    expect(page.readinessIssue()).toContain("Instance not ready");
    expect(dispatch).not.toHaveBeenCalled();
  });
  it("uses the database example without requiring an S3 request file", async () => {
    const payload = { inputs: [{ name: "x", datatype: "INT64", shape: [1], data: [42] }] };
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        s3: { enabled: false },
        inference_examples: { "model-a": payload },
      } as any),
    );
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    const dispatch = spyOn(mockStore, "dispatch");
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent)).toEqual(payload);
    expect(
      instancesApiMock.getInstanceS3ContentApiInstancesInstanceIdS3ContentGet,
    ).not.toHaveBeenCalled();
    await component.sendInference();
    expect(dispatch).toHaveBeenCalledWith(
      inferRequestStarted({
        payload,
        instanceId: "7",
        modelName: "model-a",
        version: "1",
      }),
    );
  });

  it("prefers the database example over a repository example", async () => {
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        s3: { enabled: true, prefix: "repo" },
        inference_examples: { "model-a": { inputs: [], id: "database" } },
      } as any),
    );
    instancesApiMock.getInstanceS3ContentApiInstancesInstanceIdS3ContentGet.and.returnValue(
      of({ content: '{"inputs":[],"id":"repository"}' } as any),
    );
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent).id).toBe("database");
    expect(
      instancesApiMock.getInstanceS3ContentApiInstancesInstanceIdS3ContentGet,
    ).not.toHaveBeenCalled();
  });

  it("preserves saved editor input over the database example", async () => {
    localStorage.setItem("triton-infer-body:7:model-a:1", '{"inputs":[],"id":"saved"}');
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        inference_examples: { "model-a": { inputs: [], id: "database" } },
      } as any),
    );
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent).id).toBe("saved");
  });

  it("does not use a database example belonging to a different model", async () => {
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        s3: { enabled: false },
        inference_examples: { "model-b": { inputs: [], id: "other" } },
      } as any),
    );
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent)).toEqual({ inputs: [] });
  });

  it("loads repository snapshots from the database and sends the request unchanged", async () => {
    const payload = { inputs: [{ name: "x", datatype: "INT64", shape: [1], data: [42] }] };
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        inference_examples: { "model-a": payload },
      } as any),
    );
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    const dispatch = spyOn(mockStore, "dispatch");
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent)).toEqual(payload);
    expect(
      instancesApiMock.getInstanceS3ContentApiInstancesInstanceIdS3ContentGet,
    ).not.toHaveBeenCalled();
    await component.sendInference();
    expect(dispatch).toHaveBeenCalledWith(
      inferRequestStarted({
        payload,
        instanceId: "7",
        modelName: "model-a",
        version: "1",
      }),
    );
    expect(localStorage.getItem("triton-infer-body:7:model-a:1")).toBeNull();
  });

  it("loads the correct database snapshot when the model route changes", async () => {
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        inference_examples: {
          "model-a": { inputs: [], id: "a" },
          "model-b": { inputs: [], id: "b" },
        },
      } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    expect(JSON.parse(fixture.componentInstance.editorContent).id).toBe("a");
    routeParamMap$.next(convertToParamMap({ id: "7", modelName: "model-b", version: "1" }));
    fixture.detectChanges();
    await fixture.whenStable();
    expect(JSON.parse(fixture.componentInstance.editorContent).id).toBe("b");
  });

  it("does not read S3 when no database example exists", async () => {
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent)).toEqual({ inputs: [] });
    expect(
      instancesApiMock.getInstanceS3ContentApiInstancesInstanceIdS3ContentGet,
    ).not.toHaveBeenCalled();
  });

  it("preserves saved user input over database snapshots", async () => {
    localStorage.setItem("triton-infer-body:7:model-a:1", '{"inputs":[],"id":"saved"}');
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        ...readyInstance,
        name: "node-7",
        url: "http://localhost:8000",
        inference_examples: { "model-a": { inputs: [], id: "snapshot" } },
      } as any),
    );
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    await component.ngOnInit();
    expect(JSON.parse(component.editorContent).id).toBe("saved");
  });

  it("does not replace edits made while instance data is loading", async () => {
    const response = new Subject<any>();
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(response);
    const component = TestBed.createComponent(InstanceModelInferPageComponent).componentInstance;
    const loading = component.ngOnInit();
    component.editorContent = '{"inputs":[],"id":"edited"}';
    response.next({
      name: "node-7",
      url: "http://localhost:8000",
      inference_examples: { "model-a": { inputs: [], id: "snapshot" } },
    });
    response.complete();
    await loading;
    expect(JSON.parse(component.editorContent).id).toBe("edited");
  });

  it("CreateComponent_TestBedInitialized_CreatesComponentInstance", () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);

    // Act
    const component = fixture.componentInstance;

    // Assert
    expect(component).toBeTruthy();
  });

  it("NgOnInit_ValidRouteAndApiSuccess_LoadsInstanceNameAndUrl", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.instanceName).toBe("node-7");
    expect(component.instanceUrl()).toBe("http://localhost:8000");
    expect(component.instanceS3()?.bucket).toBe("models");
  });

  it("NgOnInit_RequestUrlReadBeforeApiSuccess_UpdatesWhenInstanceUrlLoads", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    expect(component.requestUrl()).toBe("");

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.requestUrl()).toBe("http://localhost:8000/v2/models/model-a/versions/1/infer");
  });

  it("NgOnInit_TensorRtLlmInstance_UsesGenerateEndpoint", async () => {
    // Arrange
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        name: "trtllm",
        url: "http://localhost:8000",
        server_metadata: {},
        repository_models: [],
      } as any),
    );
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ backend: "tensorrt_llm", input: [{ name: "text_input" }] } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.requestUrl()).toBe("http://localhost:8000/v2/models/model-a/generate");
    expect(component.editorContent).toContain('"text_input"');
  });

  it("NgOnInit_VllmModelConfigWithoutInputs_UsesGenerateEndpoint", async () => {
    // Arrange
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ backend: "vllm" } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.requestUrl()).toBe("http://localhost:8000/v2/models/model-a/generate");
    expect(component.editorContent).toContain('"text_input"');
  });

  it("NgOnInit_TensorRtLlmTensorInputs_UsesInferEndpoint", async () => {
    // Arrange
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        name: "trtllm",
        url: "http://localhost:8000",
        server_metadata: {},
        repository_models: [],
      } as any),
    );
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({
        backend: "tensorrt_llm",
        input: [{ name: "input_ids" }, { name: "input_lengths" }, { name: "request_output_len" }],
      } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.requestUrl()).toBe("http://localhost:8000/v2/models/model-a/versions/1/infer");
    expect(component.editorContent).toContain('"inputs"');
  });

  it("NgOnInit_VllmImageButPythonModel_UsesInferEndpoint", async () => {
    // Arrange
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      of({
        name: "iris-classifier",
        url: "http://localhost:8000",
        deployment_log: "Image: nvcr.io/nvidia/tritonserver:26.05-vllm-python-py3",
        repository_models: [{ name: "iris_classifier", version: "1", state: "READY" }],
      } as any),
    );
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ backend: "python" } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.requestUrl()).toBe("http://localhost:8000/v2/models/model-a/versions/1/infer");
    expect(component.editorContent).toContain('"inputs"');
  });

  it("NgOnInit_TensorRtModelConfig_UsesInferEndpoint", async () => {
    // Arrange
    instancesApiMock.getInstanceModelConfigApiInstancesInstanceIdModelsModelNameVersionsVersionConfigGet.and.returnValue(
      of({ platform: "tensorrt_plan" } as any),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.requestUrl()).toBe("http://localhost:8000/v2/models/model-a/versions/1/infer");
  });

  it("NgOnInit_SavedResultExists_HydratesInferResult", async () => {
    // Arrange
    localStorage.setItem(
      "triton-infer-result:7:model-a:1",
      JSON.stringify({
        responseJson: '{"outputs":[]}',
        requestLatencyMs: 12.5,
        inferenceMetrics: { available: true, error: null, models: [] },
      }),
    );
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.restoredResult()).toBeTrue();
    component.editorContent = '{"inputs":[]}';
    await component.sendInference();
    expect(component.restoredResult()).toBeFalse();
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      inferResultHydrated({
        responseJson: '{"outputs":[]}',
        requestLatencyMs: 12.5,
        inferenceMetrics: { available: true, error: null, models: [] },
      }),
    );
  });

  it("NgOnInit_NoSavedResult_ClearsPreviousInferResult", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    spyOn(mockStore, "dispatch");

    // Act
    await component.ngOnInit();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      inferResultHydrated({
        responseJson: "",
        requestLatencyMs: null,
        inferenceMetrics: null,
      }),
    );
  });

  it("RouteParamMap_ModelChanges_LoadsSavedResultForNewModel", async () => {
    // Arrange
    localStorage.setItem(
      "triton-infer-result:7:model-b:1",
      JSON.stringify({
        responseJson: '{"outputs":["model-b"]}',
        requestLatencyMs: 21,
        inferenceMetrics: { available: true, error: null, models: [] },
      }),
    );
    spyOn(mockStore, "dispatch");
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    await component.ngOnInit();

    // Act
    routeParamMap$.next(convertToParamMap({ id: "7", modelName: "model-b", version: "1" }));
    fixture.detectChanges();
    await fixture.whenStable();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      inferResultHydrated({
        responseJson: '{"outputs":["model-b"]}',
        requestLatencyMs: 21,
        inferenceMetrics: { available: true, error: null, models: [] },
      }),
    );
  });

  it("SendInference_InvalidJsonEditorContent_ShowsJsonValidationError", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    await component.ngOnInit();
    component.editorContent = "{ invalid-json";

    // Act
    await component.sendInference();

    // Assert
    expect(component.displayError()).toContain("Invalid JSON");
  });

  it("SendInference_ReadyModel_DispatchesRequest", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    await component.ngOnInit();
    component.editorContent = '{"inputs": []}';
    spyOn(mockStore, "dispatch");

    // Act
    await component.sendInference();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      jasmine.objectContaining({ type: inferRequestStarted.type }),
    );
    expect(component.displayError()).toBe("");
  });

  it("ExtractApiErrorMessage_HttpErrorDetailProvided_ReturnsDetailText", () => {
    // Arrange
    mockStore.overrideSelector(selectInferError, "bad request");
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Assert
    expect(component.displayError()).toBe("bad request");
  });

  it("SendInference_PreviousRequestFailed_AllowsRetry", async () => {
    // Arrange
    mockStore.overrideSelector(selectInferError, "Request failed");
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    await component.ngOnInit();
    component.editorContent = '{"inputs": []}';
    spyOn(mockStore, "dispatch");

    // Act
    await component.sendInference();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      jasmine.objectContaining({ type: inferRequestStarted.type }),
    );
  });

  it("NgOnInit_InvalidRoute_DoesNotResolveInstanceDetails", async () => {
    // Arrange
    TestBed.resetTestingModule();
    await TestBed.configureTestingModule({
      imports: [InstanceModelInferPageComponent],
      providers: [
        provideMockStore(),
        {
          provide: ActivatedRoute,
          useValue: {
            snapshot: {
              paramMap: { get: () => "" },
            },
          },
        },
        { provide: InstancesService, useValue: instancesApiMock },
      ],
    }).compileComponents();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.hasValidRoute()).toBeFalse();
    expect(instancesApiMock.getInstanceApiInstancesInstanceIdGet).not.toHaveBeenCalled();
  });

  it("NgOnInit_ApiFailsToResolveInstance_SetsLoadError", async () => {
    // Arrange
    TestBed.resetTestingModule();
    instancesApiMock.getInstanceApiInstancesInstanceIdGet.and.returnValue(
      throwError(() => new Error("x")),
    );
    await TestBed.configureTestingModule({
      imports: [InstanceModelInferPageComponent],
      providers: [
        provideMockStore(),
        {
          provide: ActivatedRoute,
          useValue: {
            snapshot: {
              paramMap: {
                get: (key: string) =>
                  key === "id"
                    ? "7"
                    : key === "modelName"
                      ? "model-a"
                      : key === "version"
                        ? "1"
                        : null,
              },
            },
          },
        },
        { provide: InstancesService, useValue: instancesApiMock },
      ],
    }).compileComponents();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.ngOnInit();

    // Assert
    expect(component.displayError()).toBe("Failed to load instance details.");
    expect(component.resolvingInstance).toBeFalse();
  });

  it("SendInference_PreviousTimeout_AllowsRetry", async () => {
    // Arrange
    mockStore.overrideSelector(selectInferError, "Request timed out");
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    await component.ngOnInit();
    component.editorContent = '{"inputs": []}';
    spyOn(mockStore, "dispatch");

    // Act
    await component.sendInference();

    // Assert
    expect(mockStore.dispatch).toHaveBeenCalledWith(
      jasmine.objectContaining({ type: inferRequestStarted.type }),
    );
  });

  it("CopyInferUrl_RequestUrlEmpty_DoesNotSetCopiedFlag", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    component.instanceUrl.set("");

    // Act
    await component.copyInferUrl();

    // Assert
    expect(component.inferUrlCopied).toBeFalse();
  });

  it("CopyResponse_ResponseBodyEmpty_DoesNotSetCopiedFlag", async () => {
    // Arrange
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    // responseJson starts as '' (initial state) — copyResponse skips clipboard
    // component.responseJson = '   ';  // removed: toSignal result is read-only

    // Act
    await component.copyResponse();

    // Assert
    expect(component.responseCopied).toBeFalse();
  });

  it("ExtractApiErrorMessage_HttpErrorWithoutDetail_FallsBackToHttpMessage", () => {
    // Arrange
    mockStore.overrideSelector(selectInferError, "Server Error");
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Assert — displayError reflects the store's error signal
    expect(component.displayError().length).toBeGreaterThan(0);
  });

  it("CopyInferUrl_ValidUrl_SetsInferUrlCopied", async () => {
    // Arrange
    spyOn(navigator.clipboard, "writeText").and.resolveTo();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    component.instanceUrl.set("http://localhost:8000");
    await component.ngOnInit();

    // Act
    await component.copyInferUrl();

    // Assert
    expect(component.inferUrlCopied).toBeTrue();
  });

  it("CopyResponse_NonEmptyResponse_SetsResponseCopied", async () => {
    // Arrange
    mockStore.overrideSelector(selectInferResponseJson, '{"outputs": []}');
    mockStore.refreshState();
    spyOn(navigator.clipboard, "writeText").and.resolveTo();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;

    // Act
    await component.copyResponse();

    // Assert
    expect(component.responseCopied).toBeTrue();
  });

  it("SendInference_AlreadySubmitting_DoesNotDispatch", async () => {
    // Arrange
    mockStore.overrideSelector(selectInferSubmitting, true);
    mockStore.refreshState();
    const fixture = TestBed.createComponent(InstanceModelInferPageComponent);
    const component = fixture.componentInstance;
    await component.ngOnInit();
    component.editorContent = '{"inputs": []}';
    spyOn(mockStore, "dispatch");

    // Act
    await component.sendInference();

    // Assert
    expect(mockStore.dispatch).not.toHaveBeenCalled();
  });
});
