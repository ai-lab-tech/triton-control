"""Triton repository layout checks over captured bytes, never executable code."""

import re
from pathlib import Path

from app.exceptions import BadRequestError
from app.schemas.candidate_import import ModelInventory
from app.schemas.lineage import FileEntry, InventoryV1
from app.schemas.model_names import valid_model_name
from app.services.candidates.artifacts import CaptureLimits, safe_path
from app.services.triton.config import parse_triton_config_pbtxt

# Only root-level provenance sidecars are excluded. The same filename inside a
# model/version is a runtime artifact and remains part of the model identity.
METADATA_FILES = frozenset({"lineage.json", "inventory.json", "receipt.json", "import-receipt.json", "validation.json"})
METADATA_DIRECTORIES = frozenset({".triton-control"})
PLATFORMS = {
    "onnxruntime_onnx": "onnxruntime",
    "tensorrt_plan": "tensorrt",
    "pytorch_libtorch": "pytorch",
    "tensorflow_graphdef": "tensorflow",
    "tensorflow_savedmodel": "tensorflow",
}
ROOT_ARTIFACTS = frozenset({"requirements.txt", "Dockerfile", "serving.json", "README.md", ".gitignore"})
FILENAMES = {"python": "model.py", "onnxruntime": "model.onnx", "tensorrt": "model.plan", "pytorch": "model.pt"}


def check_model_name(folder: str, configured: str) -> None:
    if not configured or configured == folder:
        return
    # Keep untrusted config text out of code-server notifications.
    current = f'name: "{configured}"' if valid_model_name(configured) else "the invalid model name"
    raise BadRequestError(
        f'Model name mismatch in {folder}/config.pbtxt. '
        f'Change {current} to name: "{folder}" to match the folder.'
    )


def partition(inventory: InventoryV1) -> tuple[InventoryV1, InventoryV1]:
    files: list[FileEntry] = []
    metadata: list[FileEntry] = []
    for entry in inventory.files:
        first = entry.path.split("/", 1)[0]
        target = metadata if entry.path in METADATA_FILES or first in METADATA_DIRECTORIES else files
        target.append(entry)

    def key(entry: FileEntry) -> bytes:
        return entry.path.encode("utf-8")

    return InventoryV1(files=tuple(sorted(files, key=key))), InventoryV1(files=tuple(sorted(metadata, key=key)))


def workspace_models(inventory: InventoryV1, limits: CaptureLimits) -> tuple[ModelInventory, ...]:
    """Describe a workspace repository from its manifest. Triton parses configs when it loads the model."""
    configs: set[str] = set()
    versions: dict[str, set[str]] = {}
    for entry in inventory.files:
        parts = safe_path(entry.path, limits).split("/")
        if len(parts) == 1 and entry.path in ROOT_ARTIFACTS:
            continue
        if len(parts) < 2:
            raise BadRequestError("Invalid Triton model repository path")
        model = parts[0]
        if not valid_model_name(model):
            raise BadRequestError(f"Invalid Triton model name: {model}")
        model_versions = versions.setdefault(model, set())
        if parts[1:] == ["config.pbtxt"]:
            if not 0 < entry.size <= limits.max_config_bytes:
                raise BadRequestError("Invalid config.pbtxt size")
            configs.add(model)
        elif parts[1:] == ["model.py"]:
            continue
        elif len(parts) >= 3 and re.fullmatch(r"[1-9][0-9]{0,18}", parts[1]) and int(parts[1]) <= 2**63 - 1:
            model_versions.add(parts[1])
        else:
            raise BadRequestError(f"Model {model} requires positive numeric version directories")
    if not configs or configs != versions.keys() or not all(versions.values()):
        raise BadRequestError("Each model needs a config.pbtxt and a nonempty version directory")
    return tuple(ModelInventory(name=name, backend=None, versions=tuple(sorted(versions[name], key=int)))
                 for name in sorted(configs))


def validate_layout(
    root: Path, inventory: InventoryV1, triton_version: str, expected_backends: dict[str, str], limits: CaptureLimits
) -> tuple[ModelInventory, ...]:
    paths = {entry.path for entry in inventory.files}
    if not paths:
        raise BadRequestError("Prepared Triton repository is empty")
    if any("/" not in path and path not in ROOT_ARTIFACTS for path in paths):
        raise BadRequestError("Unsupported root-level repository artifact")
    names = sorted({path.split("/", 1)[0] for path in paths if "/" in path})
    if not names:
        raise BadRequestError("Prepared repository contains no Triton models")
    if not set(expected_backends) <= set(names):
        raise BadRequestError("Expected backend references an absent model")
    result = []
    for name in names:
        if not valid_model_name(name):
            raise BadRequestError("Invalid Triton model name")
        config_path = f"{name}/config.pbtxt"
        if config_path not in paths:
            raise BadRequestError(f"Model {name} requires config.pbtxt")
        content = (root / config_path).read_bytes()
        if len(content) > limits.max_config_bytes:
            raise BadRequestError("config.pbtxt exceeds capture limits")
        config = parse_triton_config_pbtxt(content, triton_version)
        check_model_name(name, config.name)
        platform = config.platform
        backend = config.backend
        if platform and platform not in PLATFORMS:
            raise BadRequestError(f"Model {name} declares an unsupported platform")
        platform_backend = PLATFORMS.get(platform)
        if backend and platform_backend and backend != platform_backend:
            raise BadRequestError(f"Model {name} has conflicting backend/platform declarations")
        backend = backend or platform_backend
        if not backend or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", backend):
            raise BadRequestError(f"Model {name} requires an explicit backend or supported platform")
        if name in expected_backends and expected_backends[name] != backend:
            raise BadRequestError(f"Model {name} backend does not match the requested backend")
        if config.HasField("ensemble_scheduling") or config.HasField("model_repository_agents"):
            raise BadRequestError("Ensembles and repository agents require a future multi-source contract")
        model_paths = {path for path in paths if path.startswith(name + "/")}
        versions: set[str] = set()
        for path in model_paths - {config_path}:
            relative = path[len(name) + 1 :]
            parts = relative.split("/")
            # Triton's shared Python implementation can live in model.py at the
            # model root; configs and this helper remain inventoried.
            if relative == "model.py" and backend == "python":
                continue
            if len(parts) < 2 or not re.fullmatch(r"[1-9][0-9]*", parts[0]) or int(parts[0]) > 2**63 - 1:
                raise BadRequestError(f"Model {name} requires positive numeric version directories")
            versions.add(parts[0])
        if not versions:
            raise BadRequestError(f"Model {name} has no nonempty version directory")
        if config.version_policy.HasField("specific"):
            selected = {str(version) for version in config.version_policy.specific.versions}
            if not selected or not selected <= versions:
                raise BadRequestError(f"Model {name} selects absent model versions")
        filename = config.default_model_filename or FILENAMES.get(backend)
        if platform == "tensorflow_graphdef" and not filename:
            filename = "model.graphdef"
        if platform == "tensorflow_savedmodel" and not filename:
            filename = "model.savedmodel"
        if filename:
            safe_path(filename, limits)
        for version in versions:
            prefix = f"{name}/{version}/"
            directory_model = platform == "tensorflow_savedmodel" and any(
                path.startswith(prefix + str(filename) + "/") for path in paths
            )
            if filename and prefix + filename not in paths and not directory_model:
                raise BadRequestError(f"Model {name} version {version} is missing its declared model artifact")
        result.append(ModelInventory(name=name, backend=backend, versions=tuple(sorted(versions, key=int))))
    return tuple(result)
