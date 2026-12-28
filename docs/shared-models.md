# Change models on a shared production instance

## Test and publish models together

1. In **Development → Instances**, open the instance where the models are ready. Choose **Prepare for production**.
2. Under **Model selection**, check the models to prepare or use **Select all** for all ready models, including those hidden by search. Choose one ready version per model. The highest ready version is selected by default. Review the count and choose **Prepare models** to submit one task.
3. In the task workspace, save the folder containing the selected models as one candidate. Choose a publish destination.
4. Open the task and choose **Test together**. All selected models run on the same Triton instance. Each must pass the test. Choose **Publish to** followed by the destination, then **Copy release link**.
5. In **Production → Import model**, import that one link. Review all names and versions on the existing instance before applying the release.

If ML made testing optional and the installation permits it, **Publish without testing** creates a release marked **Not tested**. Use the regular release workflow where allowed. Shared model changes require validated releases.

The standard test uses the same examples for all models by default. If they need different examples, use a top-level `models` object keyed by model name in the input or expected results file. For example, `{"models":{"first":{"validation_data":[{"Y":[6]}]},"second":{"validation_data":[{"Y":[9]}]}}}` supplies separate expected answers. Select one version per model.

## Change a production instance

In **Production → Models**, choose an instance. Select **Update fraud** or choose a published version. Use **Add a model** to include another release in the same change. A release can bring several models with it. **Review changes** shows the entire result, including models that will keep their versions.

For example, updating fraud v1 to v2 retains churn v3. Clients requesting fraud v1 explicitly will need to change versions. Requests for churn v3 continue on the same endpoint. To remove churn, select **Remove** and confirm the removal on the review screen. To remove every model, stop the instance instead.

You do not need to edit release links or enter quotas. Each release already describes its resource needs. An administrator sets the catalog limits and can set a separate Kubernetes quota for the serving namespace.

Review shows combined resources per replica. Review and Apply check available namespace quota for pods, CPU, memory and GPUs, including replacement replicas. Kubernetes evaluates quotas with scope selectors at admission. Kubernetes makes the final scheduling decision. Quota checks cannot guarantee free GPU memory. Each release needs signed validation. A single validated release covers the entire group and counts its resource requirements once. Separate releases may never have run together in Development. Production checks that all models load before routing traffic.

By default the worker starts a full replacement alongside the current replicas. All currently ready replicas can continue serving. Allow enough space for a second copy, including GPUs. If capacity is unavailable the update waits. On a single-replica instance you can instead select **Stop all models first**. This uses zero surge and permits one unavailable replica. It interrupts **every** model, even retained ones. A failed startup extends the outage while the previous deployment restarts.

The page shows ready capacity and distinguishes requested versions from active versions. If startup fails, check the instance for details. To return to a previously served set, choose **Restore a previous model set**, review all versions, explicitly select any removals, then confirm. The worker creates a new revision. Restoring reruns the same checks, including validation expiry. If another person changes the instance, refresh and review again.

## Enable a Community catalog

Enable Community serving in the production chart and put one object per catalog under `communityServing.sharedModels`. The chart passes the same JSON map in `TRITON_SHARED_MODELS` to the API and worker. The default empty map leaves the existing direct S3 flow available. The keys of each catalog object are listed below.

| Key | Required value |
| --- | --- |
| `runtime` | Exact validated `HardwareRuntime` with architecture, operatingSystem, cpuModel, gpuCount and tritonVersion. For GPU nodes include gpuModel, driverVersion and cudaVersion. |
| `selector` | Nonempty Kubernetes node labels restricting placement to nodes matching that hardware. |
| `capacity` | Per-replica CPU and memory ceiling, for example `{"cpu":"6","memory":"12Gi"}`. Allow the sum of the limits of distinct releases. Releases must agree on the shared runtime's GPU count. |
| `validation` | Trusted `GatePolicy` with identity, issuers (public keys), evaluator, requiredCriteria and maxValiditySeconds. Use the policy for the Development environment that signed the evidence. |

The opt-in fixture in [test_community_minikube.py](https://github.com/ai-lab-tech/triton-control/blob/main/triton-backend/tests/test_community_minikube.py) shows the object structure with disposable test evidence. Supply independently qualified production settings. Save read-only credentials in the production profiles. Keep secrets out of the chart values above.

An administrator creates an endpoint from an imported release and grants users access. Members need access to the instance. All releases must share its read-only S3 profile, metadata source, image repository and registry. Community refuses governed instances and secured releases even when the Enterprise extension is unavailable. Use the independent approval process for governed deployments.

## What runs on each replica

Preview starts from the active revision. Confirmation checks the caller, revision, active deployment identity and generation, selected releases, profile revisions, runtime policy, resource settings and rollout choice again. Each release needs passing signed Development evidence for the same image digest and compatible hardware. An image change requires validated publications for all affected models.

Models published together are updated and removed together. Publish models separately if you want to manage them independently.

By default, Triton reads each release directly from S3. For TensorRT-LLM, vLLM or configurations with local engine or tokenizer paths, the existing startup check downloads the verified model folders into a temporary directory on each replica. Development validation uses the same logic. Triton sees a read-only `/models` directory. Allow local disk space for all releases on the replica. The published files in S3 stay unchanged.

Grant read and list access to the published files. The worker checks the current object version, size and full SHA-256 from S3 before starting the deployment. If the full checksum is unavailable, it verifies the bytes. Every new replica checks the exact file list and stored version IDs before Triton starts. For releases without version IDs it checks the full SHA-256. Keep published prefixes write-protected because Triton reads current objects. The checker uses the installed backend image digest from Kubernetes pod status. Ensure that image is pullable in the serving namespace. If Kubernetes reports only a local image ID, set `app.image.digest` to the registry digest (`sha256:` followed by 64 lowercase hex characters) for the installed app tag. The chart uses that digest for the API and worker.

Admission checks names, published configurations, version policies and ensemble dependencies. Every replacement replica must report all pinned model versions ready. Only then does the worker switch the existing Service. The previous revision stays in history for review and restore.
