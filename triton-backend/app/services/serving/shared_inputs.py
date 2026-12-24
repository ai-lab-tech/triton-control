"""Resolve immutable publications and check what can load together before a rollout."""

import json
import os
from contextlib import closing
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel
from sqlmodel import Session

from app.core.canonical import digest
from app.db.entities import ServingTargetEntity
from app.exceptions import ConflictError, ForbiddenError
from app.repositories import community_serving as store
from app.schemas.community_serving import ModelPin
from app.schemas.gate_evidence import GatePolicy
from app.schemas.serving_metadata import Quantities, Resources, cpu_value, memory_value
from app.schemas.validation import HardwareRuntime
from app.services.contract_io import MetadataError
from app.services.gate_evidence import POLICY_FILE, verify_with_policy
from app.services.import_bindings import resolve
from app.services.local_bindings import ResolvedCredential
from app.services.release_reader.published import Published, read_published
from app.services.release_reader.s3 import open_client, read_object
from app.services.serving.composition import pins
from app.services.storage.s3_client import s3_prefix_contains
from app.services.triton.config import parse_triton_config_pbtxt


class Environment(BaseModel, extra="forbid"):
    runtime: HardwareRuntime
    validation: GatePolicy
    capacity: Quantities
    selector: dict[str, str]


def environment(catalog: str) -> Environment:
    if POLICY_FILE in os.environ:
        raise ForbiddenError("Use the independent approval workflow for this installation.")
    try:
        settings = Environment.model_validate(json.loads(os.getenv("TRITON_SHARED_MODELS", "{}"))[catalog])
        if not settings.selector:
            raise ValueError
        return settings
    except (ValueError, KeyError, TypeError):
        raise ConflictError("Ask an administrator to configure shared model serving for this catalog.") from None


@dataclass
class Source:
    publication: Published
    storage: ResolvedCredential
    selected: list[ModelPin]
    binding: str


@dataclass
class Inputs:
    settings: Environment
    sources: list[Source]
    resources: Resources
    profiles: dict[str, int]


def total(resources: list[Resources], settings: Environment) -> Resources:
    def add(parts: list[Quantities]) -> Quantities:
        cpu = sum(int(cpu_value(q.cpu) * 1000) for q in parts)
        memory = sum(memory_value(q.memory) for q in parts)
        return Quantities(cpu=f"{cpu}m", memory=str(memory))

    limits = add([r.limits for r in resources])
    if (cpu_value(limits.cpu) > cpu_value(settings.capacity.cpu)
            or memory_value(limits.memory) > memory_value(settings.capacity.memory)
            or any(r.gpu_count != settings.runtime.gpu_count for r in resources)):
        raise ConflictError("These models need more resources than this instance allows. Choose another instance.")
    return Resources.model_validate({
        "requests": add([r.requests for r in resources]), "limits": limits, "gpuCount": settings.runtime.gpu_count,
    })


def check_config(source: Source, model: ModelPin, runtime: HardwareRuntime, client: Any) -> set[tuple[str, int]]:
    plan = source.publication.plan
    folder = model.name + "/"
    path = folder + "config.pbtxt"
    versions = {obj.path: obj.version_id for obj in plan.objects}
    if path not in versions:
        raise ConflictError(f"Publish {model.name} with a model configuration.")
    prefix = urlsplit(source.publication.release.spec.repository.uri).path.strip("/")
    item = read_object(client, source.storage, "/".join(filter(None, (prefix, path))), versions[path])
    if not any(f.path == path and f.digest == item.identity.content_hash for f in plan.source_inventory.files):
        raise ConflictError(f"The configuration for {model.name} changed after publication.")
    config = parse_triton_config_pbtxt(item.data, runtime.triton_version)
    if (config.name and config.name != model.name) or config.HasField("model_repository_agents"):
        raise ConflictError(f"Check the published name and loading settings for {model.name}.")
    available = {f.path.split("/")[1] for f in plan.source_inventory.files
                 if f.path.startswith(folder) and f.path.count("/") >= 2 and f.path.split("/")[1].isdigit()}
    policy = config.version_policy
    if policy.HasField("specific"):
        selected = {str(v) for v in policy.specific.versions}
    elif policy.HasField("all"):
        selected = available
    else:
        selected = set(sorted(available, key=int)[-(policy.latest.num_versions or 1):])
    if selected != set(model.versions) or not selected <= available:
        raise ConflictError(f"The version settings for {model.name} do not load exactly the published versions.")
    return {(step.model_name, step.model_version)
            for step in config.ensemble_scheduling.step}


def verify_dependencies(sources: list[Source], models: list[ModelPin], runtime: HardwareRuntime) -> None:
    versions = {m.name: m.versions for m in models}
    graph: dict[str, set[str]] = {}
    for source in sources:
        with closing(open_client(source.storage)) as client:
            for model in source.selected:
                needs = check_config(source, model, runtime, client)
                graph[model.name] = {name for name, _ in needs}
                for name, version in needs:
                    if name not in versions or (version != -1 and str(version) not in versions[name]):
                        raise ConflictError(f"{model.name} also needs {name}. Include its required version.")
    while graph:
        leaves = {name for name, needs in graph.items() if not needs}
        if not leaves:
            raise ConflictError("These models depend on each other in a loop. Check the ensemble configuration.")
        graph = {name: needs - leaves for name, needs in graph.items() if name not in leaves}


def resolve_inputs(
    db: Session, target: ServingTargetEntity, models: list[ModelPin], image: str,
) -> Inputs:
    settings = environment(target.catalog)
    profiles = dict(target.profiles)
    sources = []
    resources = []
    for key in sorted({m.digest for m in models}):
        row = store.release(db, target.catalog, key)
        if not row:
            raise ConflictError("A published release is missing. Refresh the catalog.")
        entry = row.snapshot
        selected = [m for m in models if m.digest == key]
        names = ", ".join(m.name for m in selected)
        if (entry["metadata"] != target.source or entry["registry"] != target.registry
                or image.partition("@")[0] != target.repository or entry["release"]["spec"]["image"] != image
                or not entry["storage"] or entry["storage"] != target.storage
                or any(m not in pins(entry) for m in selected)):
            raise ForbiddenError(f"Choose a release of {names} approved for this instance.")
        if len(selected) != len(pins(entry)):
            raise ConflictError(f"Choose the complete release or publish {names} separately.")
        for name in (target.source, entry["storage"], target.registry):
            if not name:
                continue
            profile = store.binding(db, target.catalog, name)
            if (not profile or profile.revision != profiles.get(name)
                    or profile.revision < entry["revisions"][name]):
                raise ConflictError("A read connection changed. Review access and refresh the preview.")
        metadata = store.binding(db, target.catalog, target.source)
        storage = store.binding(db, target.catalog, entry["storage"])
        if not metadata or not storage:
            raise ConflictError("The release connection is unavailable.")
        connection = resolve(storage)
        try:
            pub = read_published(resolve(metadata), entry["link"], entry["object"]["content_hash"])
            spec = pub.release.spec
            if (pub.digest != key or pub.validation != "passed" or not pub.archive or spec.image != image
                    or spec.security is not None or not spec.resources_per_replica
                    or {o.path: o.version_id for o in pub.plan.objects} != entry["versions"]):
                raise ConflictError(f"Publish {names} after passing Development checks on this runtime.")
            evidence = verify_with_policy(pub.release, pub.archive, target=settings.runtime, policy=settings.validation)
        except MetadataError:
            raise ConflictError(f"Validate {names} in Development on this runtime and publish it again.") from None
        uri = urlsplit(spec.repository.uri)
        if (connection.provider != "s3" or uri.scheme != "s3" or uri.netloc != connection.scope["bucket"]
                or not s3_prefix_contains(connection.scope["prefix"], uri.path.strip("/"))):
            raise ForbiddenError(f"The read connection for {names} does not cover its published files.")
        if spec.repository_access != "direct-s3" or pub.plan.normalization.version != "identity/v1":
            raise ConflictError(f"Republish {names} in Development for direct S3 loading.")
        if len(selected) != len(spec.models):
            raise ConflictError(f"Choose the complete release or publish {names} separately.")
        resources.append(spec.resources_per_replica)
        sources.append(Source(pub, connection, selected, digest({
            "evidence": evidence, "plan": pub.plan.model_dump(mode="json"), "storage": entry["storage"],
        })))
    combined = total(resources, settings)
    verify_dependencies(sources, models, settings.runtime)
    return Inputs(settings, sources, combined, profiles)
