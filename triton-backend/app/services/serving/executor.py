"""A revision gets a separate Deployment. Only ready candidates can receive the stable Service."""

from typing import Any, Callable

from kubernetes import client  # type: ignore[import-untyped]
from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from sqlmodel import Session

from app.core.canonical import digest
from app.db.entities import ServingOperationEntity, ServingTargetEntity
from app.exceptions import ConflictError
from app.repositories import community_serving as store
from app.services.kubernetes_client import scale_deployment
from app.services.production_rollout import TARGET
from app.services.serving.admission import service_name
from app.services.serving.render import Workload, prepare
from app.services.serving.shared_workload import prepare_set

TIMEOUT = (3, 10)
SCALE_CONFLICT = "Deployment generation changed. Scaling was cancelled. Review the current replicas before retrying."
OWNER = "triton-control/owner"
REVISION = "triton-control/revision"
RELEASE = "triton-control/release"


def read(method: Callable[..., Any], name: str, namespace: str) -> Any:
    try:
        return method(name, namespace, _request_timeout=TIMEOUT)
    except ApiException as error:
        if error.status != 404:
            raise
        return None


def require_owned(resource: Any, labels: dict[str, str], uid: str | None) -> None:
    actual = resource.metadata.labels or {}
    if (uid and resource.metadata.uid != uid) or any(actual.get(k) != v for k, v in labels.items()):
        raise ConflictError("The Kubernetes resource belongs to another writer or was replaced.")


def startup_failure(container: Any) -> str:
    """Persist only known diagnostics. Raw logs can contain credentials and URLs."""
    terminated = container.last_state and container.last_state.terminated
    if not terminated:
        return f"{container.name} repeatedly failed. Kubernetes reported no exit details."
    summary = f"{container.name} exited with code {terminated.exit_code} (CrashLoopBackOff)."
    if terminated.reason == "OOMKilled":
        return f"{summary} Kubernetes killed the container for exceeding available memory (OOMKilled)."
    message = (terminated.message or "").lower()
    for markers, diagnosis in (
        (("certificate verify failed", "ssl certificate problem", "x509:", "curlcode: 60"),
         "TLS certificate verification failed. Check the S3 endpoint and trusted CA."),
        (("accessdenied", "access denied", "invalidaccesskeyid", "signaturedoesnotmatch"),
         "Storage rejected access. Check the S3 profile and bucket permissions."),
        (("nosuchbucket", "nosuchkey"), "The S3 bucket or model object was not found."),
        (("could not resolve host", "name or service not known"), "The container could not resolve a hostname."),
        (("read-only file system",), "Startup tried to write to a read-only filesystem."),
        (("permission denied",), "The container reported a permission error."),
        (("modulenotfounderror", "no module named"), "The runtime image is missing a Python dependency."),
        (("out of memory", "failed to allocate memory"), "Memory allocation failed during startup."),
        (("no cuda-capable device", "no gpus are available"), "The model requires an available GPU."),
        (("unexpected inference input", "unexpected inference output", "model configuration is invalid"),
         "Triton rejected the model configuration. Check config.pbtxt against the model."),
        (("failed to load model", "failed to load all models", "failed to load '"),
         "Triton failed to load the model. Check the model files, configuration and runtime image."),
        (("failed to poll model repository", "failed to stat file", "failed to open directory"),
         "Triton could not read the model repository."),
    ):
        if any(marker in message for marker in markers):
            return f"{summary} {diagnosis}"
    return f"{summary} No specific cause was identified. Capture live logs during the next startup."


def progress(pods: list[Any]) -> tuple[str, str]:
    loading = False
    for pod in pods:
        for condition in pod.status.conditions or []:
            if condition.reason == "Unschedulable":
                return "Waiting for capacity", "Check available CPU, memory and GPUs in the serving namespace."
        for container in (pod.status.init_container_statuses or []) + (pod.status.container_statuses or []):
            waiting = container.state.waiting
            if waiting and waiting.reason in {"ErrImagePull", "ImagePullBackOff", "InvalidImageName"}:
                return "Pulling image", "Check registry access, the pinned image and node certificate trust."
            if waiting and waiting.reason == "CrashLoopBackOff":
                return "Failed", startup_failure(container)
            if container.name == "triton" and container.state.running:
                loading = True
    return ("Loading model" if loading else "Pulling image"), ""


class Executor:
    def __init__(self, api: Any, target: ServingTargetEntity):
        self.apps = client.AppsV1Api(api)
        self.core = client.CoreV1Api(api)
        self.target = target
        self.ns = target.namespace
        self.name = service_name(target)
        self.owner = {OWNER: target.identity.hex}

    def selector(self, revision: int) -> dict[str, str]:
        return {**self.owner, REVISION: str(revision)}

    def deployment(self, change: ServingOperationEntity, *, allow_zero: bool = False) -> Any:
        obj = read(self.apps.read_namespaced_deployment, f"{self.name}-{change.revision}", self.ns)
        if obj:
            labels = self.selector(change.revision)
            require_owned(obj, labels, change.workload_uid)
            if (
                (obj.metadata.annotations or {}).get(RELEASE) != change.digest
                or TARGET in (obj.metadata.annotations or {})
                or obj.spec.selector.match_labels != labels
                or (change.phase != "Scaling" and obj.spec.replicas != self.target.replicas
                    and not (allow_zero and obj.spec.replicas == 0))
            ):
                raise ConflictError("Deployment no longer matches the admitted revision.")
        return obj

    def install(self, change: ServingOperationEntity, work: Workload) -> None:
        name = f"{self.name}-{change.revision}"
        labels = self.selector(change.revision)
        work.template["metadata"]["labels"] = labels
        body: dict[str, Any] = {
            "metadata": {"name": name, "labels": labels, "annotations": {RELEASE: change.digest}},
            "spec": {"replicas": self.target.replicas, "selector": {"matchLabels": labels}, "template": work.template},
        }
        pause = (change.model_set or {}).get("strategy") == "pause"
        if pause:
            body["spec"]["replicas"] = 0
        obj = self.deployment(change, allow_zero=pause)
        if not obj:
            if change.workload_uid:
                raise ConflictError("The prepared Deployment was removed.")
            obj = self.apps.create_namespaced_deployment(self.ns, body, _request_timeout=TIMEOUT)
        change.workload_uid = obj.metadata.uid
        parent = {"apiVersion": "apps/v1", "kind": "Deployment", "name": name, "uid": change.workload_uid}
        for doc in work.secrets:
            meta = doc["metadata"]
            meta.update(labels=labels, ownerReferences=[parent])
            existing = read(self.core.read_namespaced_secret, meta["name"], self.ns)
            if existing:
                require_owned(existing, labels, None)
                if not existing.immutable or not any(
                    ref.uid == change.workload_uid for ref in existing.metadata.owner_references or []
                ):
                    raise ConflictError("Unowned serving credentials. Check namespace ownership.")
            else:
                self.core.create_namespaced_secret(self.ns, doc, _request_timeout=TIMEOUT)
        change.phase = "Pausing" if pause else "Pulling image"

    def route(self, service: Any, revision: int) -> Any:
        selector = self.selector(revision)
        if not service:
            if self.target.service_uid:
                raise ConflictError("The managed Service was removed.")
            body = {
                "metadata": {"name": self.name, "labels": self.owner},
                "spec": {"selector": selector, "ports": [{"name": "http", "port": 8000}]},
            }
            return self.core.create_namespaced_service(self.ns, body, _request_timeout=TIMEOUT)
        changes = [
            {"op": "test", "path": "/metadata/resourceVersion", "value": service.metadata.resource_version},
            {"op": "test", "path": "/metadata/uid", "value": self.target.service_uid},
            {"op": "replace", "path": "/spec/selector", "value": selector},
        ]
        return self.core.patch_namespaced_service(self.name, self.ns, changes, _request_timeout=TIMEOUT)

    def retire(self, change: ServingOperationEntity) -> bool:
        if obj := self.deployment(change, allow_zero=True):
            self.apps.delete_namespaced_deployment(
                obj.metadata.name,
                self.ns,
                body={"preconditions": {"uid": obj.metadata.uid}},
                _request_timeout=TIMEOUT,
            )
            return True
        return False

    def resize(self, deployment: Any, replicas: int) -> None:
        meta = deployment.metadata
        scale_deployment(self.apps, self.ns, meta.name, meta.uid, meta.resource_version, replicas)

    def start_paused(self, change: ServingOperationEntity, live: Any, previous: ServingOperationEntity) -> None:
        # The candidate and its read credentials already exist at zero replicas.
        if live.spec.replicas:
            if previous.generation != live.metadata.generation:
                raise ConflictError("The running instance changed before the pause.")
            self.resize(live, 0)
            return
        if live.status.observed_generation != live.metadata.generation or live.status.replicas:
            return
        candidate = self.deployment(change, allow_zero=True)
        if not candidate:
            raise ConflictError("The replacement was removed.")
        if not candidate.spec.replicas:
            self.resize(candidate, 1)
        change.phase = "Pulling image"

    def reconcile(self, db: Session, change: ServingOperationEntity) -> None:
        target = self.target
        if change.phase == "Stopped":
            return
        if change.phase == "Stopping":
            service = read(self.core.read_namespaced_service, self.name, self.ns)
            if service:
                if not target.service_uid:
                    raise ConflictError("Cannot remove an unrecorded service.")
                require_owned(service, self.owner, target.service_uid)
                self.core.delete_namespaced_service(
                    self.name, self.ns, body={"preconditions": {"uid": target.service_uid}}, _request_timeout=TIMEOUT,
                )
                return
            for revision in (target.applied, target.retiring):
                pending = store.operation(db, target.name, revision)
                if pending and pending.workload_uid and self.retire(pending):
                    return
            target.applied = target.retiring = target.ready = 0
            target.service_uid = None
            change.phase, change.detail = "Stopped", ""
            return
        if change.phase == "Scaling":
            obj = self.deployment(change)
            if not obj or not change.workload_uid or change.revision != target.applied:
                raise ConflictError("The active deployment is unavailable.")
            drifted = obj.metadata.generation != change.generation
            if obj.spec.replicas != target.replicas and not drifted and change.generation:
                scale_deployment(
                    self.apps, self.ns, f"{self.name}-{change.revision}", change.workload_uid,
                    obj.metadata.resource_version, target.replicas,
                )
                return
            # A matching count also covers an earlier write whose response was lost.
            # Otherwise a different writer won. Return to the verified live state.
            change.detail = SCALE_CONFLICT if obj.spec.replicas != target.replicas else ""
            target.replicas = obj.spec.replicas
            change.generation = obj.metadata.generation
            target.ready = obj.status.ready_replicas or 0
            change.phase = "Ready"
            return
        service = read(self.core.read_namespaced_service, self.name, self.ns)
        if service:
            require_owned(service, self.owner, target.service_uid)
            expected = [self.selector(target.applied)] if target.applied else []
            if change.workload_uid and change.phase not in {"Failed", "Recovering"}:
                expected.append(self.selector(change.revision))
            if service.spec.selector not in expected:
                raise ConflictError("Unexpected Service revision. Check target ownership.")
        elif target.service_uid:
            raise ConflictError("The managed Service is missing.")
        if target.retiring:
            pending = store.operation(db, target.name, target.retiring)
            if pending:
                self.retire(pending)
            if change.phase == "Failed" and (change.model_set or {}).get("strategy") == "pause":
                change.phase = "Recovering"
            target.retiring = 0
        previous = store.operation(db, target.name, target.applied)
        pause = (change.model_set or {}).get("strategy") == "pause" and change.revision != target.applied
        live = self.deployment(previous, allow_zero=pause) if previous else None
        if previous:
            target.ready = (live.status.ready_replicas or 0) if live else 0
            if live and previous.workload_uid and not previous.generation:
                previous.generation = live.metadata.generation
        if change.phase == "Ready":
            if change.detail != SCALE_CONFLICT:
                change.detail = "" if target.ready == target.replicas else "Check pod readiness and available capacity."
            return
        if change.phase in {"Failed", "Recovering"}:
            if pause and previous and live:
                if not live.spec.replicas:
                    change.phase = "Recovering"
                    suffix = " Restarting the previous models."
                    if not change.detail.endswith(suffix):
                        change.detail += suffix
                    self.resize(live, 1)
                elif change.phase == "Recovering":
                    # An unschedulable pod must not prevent a corrective rollout.
                    if live.status.observed_generation == live.metadata.generation:
                        previous.generation = live.metadata.generation
                        change.phase = "Failed"
                        change.detail = change.detail.removesuffix(" Restarting the previous models.")
            return
        if change.model_set:
            if (change.model_set["base"] != target.applied or change.model_set["replicas"] != target.replicas
                    or change.model_set["base_digest"] != (previous.digest if previous else None)
                    or digest(change.model_set) != change.digest
                    or (previous and (not live or live.metadata.uid != change.model_set["base_uid"]
                        or (live.spec.replicas and live.metadata.generation != change.model_set["base_generation"])))):
                raise ConflictError("The running models changed. Review the instance again.")
            if change.phase == "Pausing" and previous:
                self.start_paused(change, live, previous)
                return
        change.detail = ""
        if change.phase == "Queued":
            change.phase = "Fetching files"
            return
        if change.phase == "Fetching files":
            name = f"{self.name}-{change.revision}"
            work = (prepare_set(db, target, change, name) if change.model_set
                    else prepare(db, target, change.digest, name))
            self.install(change, work)
            return
        candidate = self.deployment(change)
        if not candidate:
            raise ConflictError("The candidate Deployment disappeared.")
        state = candidate.status
        change.ready = state.ready_replicas or 0
        routed = service and service.spec.selector == self.selector(change.revision)
        if not routed and (
            state.observed_generation != candidate.metadata.generation
            or state.available_replicas != target.replicas
            or change.ready != target.replicas
        ):
            selector = ",".join(f"{k}={v}" for k, v in self.selector(change.revision).items())
            pods = self.core.list_namespaced_pod(self.ns, label_selector=selector, _request_timeout=TIMEOUT)
            change.phase, change.detail = progress(pods.items)
            if ((not change.model_set or pause or change.phase != "Waiting for capacity")
                    and any(c.reason == "ProgressDeadlineExceeded" for c in state.conditions or [])):
                change.phase = "Failed"
                change.detail = change.detail or "Startup timed out. Check model versions and pod events."
            if change.phase == "Failed":
                target.retiring = change.revision
                if pause and previous:
                    change.phase = "Recovering"
            return
        if not routed:
            service = self.route(service, change.revision)
        target.service_uid = service.metadata.uid
        # Save the observed switch before cleanup. A timed-out delete must never mask live traffic.
        target.retiring = target.applied
        target.applied = change.revision
        change.generation = candidate.metadata.generation
        target.ready = change.ready
        change.phase, change.detail = "Ready", ""
