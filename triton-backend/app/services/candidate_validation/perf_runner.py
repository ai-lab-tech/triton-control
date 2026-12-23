"""Standard-library entry point mounted into the pinned Perf Analyzer SDK image."""

import csv
import hashlib
import json
import operator
import platform
import re
import subprocess  # nosec B404
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from urllib.parse import quote

COMPARE = {"gte": operator.ge, "lte": operator.le, "eq": operator.eq}


def local_get(path: str, port: int = 8000) -> bytes:
    client = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        client.request("GET", path)
        response = client.getresponse()
        if response.status != 200:
            raise ValueError(f"Triton returned HTTP {response.status}")
        return response.read(4 * 1024**2)
    finally:
        client.close()


def gpu_probe() -> dict[str, Any]:
    # This sequential init container releases its GPU allocation before Triton starts.
    rows = subprocess.check_output(  # nosec B603 B607
        ["nvidia-smi", "--query-gpu=uuid,name,driver_version", "--format=csv,noheader"], text=True
    )
    devices = list(csv.reader(rows.splitlines(), skipinitialspace=True))
    banner = subprocess.check_output(["nvidia-smi"], text=True)  # nosec B603 B607
    cuda = re.search(r"CUDA Version:\s*([0-9.]+)", banner)
    if not devices or not cuda or len({tuple(row[1:]) for row in devices}) != 1:
        raise ValueError("Cannot identify a uniform GPU target")
    return {
        "ids": sorted(row[0] for row in devices),
        "gpuCount": len(devices),
        "gpuModel": devices[0][1].replace(" ", "-"),
        "driverVersion": devices[0][2],
        "cudaVersion": cuda[1],
    }


def target(manifest: dict[str, Any], directory: Path) -> dict[str, Any]:
    cpu = next(
        line.split(":", 1)[1].strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines()
        if line.startswith(("model name", "CPU part"))
    )
    gpu = {"gpuCount": 0, "gpuModel": None, "driverVersion": None, "cudaVersion": None}
    if manifest["startup"]["resourcesPerReplica"]["gpuCount"]:
        observed = json.loads((directory / "gpu.json").read_bytes())
        ids = observed.pop("ids")
        visible = set(re.findall(r'gpu_uuid="([^"]+)"', local_get("/metrics", 8002).decode()))
        if visible != set(ids):
            raise ValueError("Serving GPU differs from the measured GPU")
        gpu = observed
    return {
        "architecture": {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()],
        "operatingSystem": "linux",
        "cpuModel": hashlib.sha256(cpu.encode()).hexdigest(),
        "tritonVersion": json.loads(local_get("/v2"))["version"],
        **gpu,
    }


def cases(dataset: Any, expected: Any) -> list[tuple[Any, Any]]:
    rows = dataset["data"]
    outputs = expected["validation_data"]
    if not isinstance(rows, list) or not rows or not isinstance(outputs, list) or len(rows) != len(outputs):
        raise ValueError("Supply a matching expected output for each input")
    return list(zip(rows, outputs, strict=True))


def numeric(value: Any) -> bool:
    return type(value) in (float, int) and Decimal(str(value)).is_finite()


def validate_expected(rule: Any) -> None:
    if isinstance(rule, list) and rule:
        return
    if isinstance(rule, dict):
        if set(rule) == {"contains"} and isinstance(rule["contains"], str) and rule["contains"].strip():
            return
        if set(rule) == {"values", "absoluteTolerance"}:
            values = rule["values"]
            tolerance = rule["absoluteTolerance"]
            if (
                isinstance(values, list)
                and values
                and all(numeric(v) for v in values)
                and numeric(tolerance)
                and tolerance >= 0
            ):
                return
    raise ValueError("Supply expected values, a nonempty contains string or numeric values with absoluteTolerance")


def matches_values(actual: list[Any], rule: dict[str, Any] | list[Any]) -> bool:
    if isinstance(rule, dict):
        if "contains" in rule:
            return all(isinstance(v, str) for v in actual) and rule["contains"] in "".join(actual)
        expected = rule["values"]
        tolerance = Decimal(str(rule["absoluteTolerance"]))
        return len(actual) == len(expected) and all(
            numeric(v) and abs(Decimal(str(v)) - Decimal(str(e))) <= tolerance for v, e in zip(actual, expected)
        )
    if len(rule) == 1 and isinstance(rule[0], str) and all(isinstance(v, str) for v in actual):
        actual = ["".join(actual)]
    return actual == rule


def responses_match(trace: Path, outputs: dict[str, Any], streaming: bool) -> bool:
    experiments = json.loads(trace.read_bytes())["experiments"]
    requests = [r for experiment in experiments for r in experiment["requests"]]
    if not requests:
        raise ValueError("Perf Analyzer recorded no responses")
    for request in requests:
        frames = request["response_outputs"]
        # The SDK records Triton's final, data-free notification as empty strings.
        if streaming and frames and frames[-1] == dict.fromkeys(outputs, ""):
            frames = frames[:-1]
        if not frames or any(set(frame) != set(outputs) for frame in frames):
            return False
        for key, expected in outputs.items():
            values = []
            for frame in frames:
                part = frame[key]
                values.extend(part if isinstance(part, list) else [part])
            if not matches_values(values, expected):
                return False
    return True


def accuracy(manifest: dict[str, Any], directory: Path, work: Path, review: list[Any] | None = None) -> Decimal:
    models = [(m["name"], v) for m in manifest["startup"]["models"] for v in m["versions"]]
    dataset = json.loads((directory / "dataset").read_bytes())
    expected = None if review is not None else json.loads((directory / "expected").read_bytes())
    scores = []
    for model, version in models:
        inputs = dataset["models"][model] if "models" in dataset else dataset
        outputs = expected["models"][model] if expected is not None and "models" in expected else expected
        scores.append(model_accuracy(model, version, inputs, outputs, work, review, len(models) > 1))
    if review is not None:
        return Decimal(0)
    # Report the least favorable result so no model can mask a failing one.
    criterion = manifest["criteria"][0]
    if criterion["operator"] == "lte":
        return max(scores)
    if criterion["operator"] == "eq":
        return next((score for score in scores if score != Decimal(criterion["threshold"])), scores[0])
    return min(scores)


def model_accuracy(model: str, version: str, dataset: dict[str, Any], expected: Any,
                   work: Path, review: list[Any] | None, together: bool) -> Decimal:
    route = "/v2/models/" + quote(model, safe="") + "/versions/" + quote(version, safe="")
    metadata = json.loads(local_get(route))
    required = {field["name"] for field in metadata["outputs"]}
    config = json.loads(local_get(route + "/config"))
    decoupled = config.get("model_transaction_policy", {}).get("decoupled") or config.get("backend") == "vllm"
    if review is None:
        data = cases(dataset, expected)
    else:
        rows = dataset["data"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
            raise ValueError("Supply between one and 100 examples for review")
        data = [(row, {}) for row in rows]
    passed = 0
    for inputs, outputs in data:
        if (
            not isinstance(inputs, dict)
            or not inputs
            or not required
            or not isinstance(outputs, dict)
            or (review is None and set(outputs) != required)
        ):
            raise ValueError("Supply named inputs and all expected output tensors")
        for rule in outputs.values():
            validate_expected(rule)
        compare_trace = review is not None or decoupled or any(isinstance(rule, dict) for rule in outputs.values())
        input_file = work / "case.json"
        payload = {"data": [inputs]}
        if not compare_trace:
            payload["validation_data"] = [outputs]
        input_file.write_text(json.dumps(payload))
        metrics = work / "metrics.csv"
        metrics.unlink(missing_ok=True)
        cmd = json.loads(Path("/plan", "grpc.json" if decoupled else "http.json").read_bytes())
        cmd[cmd.index("-m") + 1] = model
        cmd[cmd.index("-x") + 1] = version
        cmd[cmd.index("--input-data") + 1] = str(input_file)
        cmd.extend(["--max-trials", "8", "--stability-percentage", "999", "-f", str(metrics)])
        trace = work / "responses.json"
        if compare_trace:
            trace.unlink(missing_ok=True)
            cmd.extend(["--profile-export-file", str(trace)])
        run = subprocess.run(cmd, cwd=work, capture_output=True, timeout=3600, check=False)  # nosec B603
        log = run.stdout + run.stderr
        if review is None and b"Output doesn't match expected output" in log:
            continue
        if run.returncode or not metrics.exists():
            print(log[-2000:].decode(errors="replace"), file=sys.stderr)
            raise ValueError("Perf Analyzer did not finish the test")
        with metrics.open() as stream:
            if not any(float(r["Inferences/Second"]) > 0 for r in csv.DictReader(stream)):
                raise ValueError("Perf Analyzer recorded no successful requests")
        if review is not None:
            requests = [r for ex in json.loads(trace.read_bytes())["experiments"] for r in ex["requests"]]
            frames = requests[0]["response_outputs"] if requests else []
            if decoupled and frames and frames[-1] == dict.fromkeys(required, ""):
                frames = frames[:-1]
            if not frames or any(set(frame) != required for frame in frames):
                raise ValueError("No complete model answer available for review")
            answer = {}
            for key in sorted(required):
                parts = [frame[key] for frame in frames]
                answer[key] = "".join(parts) if all(isinstance(part, str) for part in parts) else parts
            if len(review) >= 100:
                raise ValueError("Supply at most 100 review examples across all models")
            review.append({"input": {model + " v" + version: inputs} if together else inputs, "answer": answer})
            if len(json.dumps(review, ensure_ascii=False).encode()) > 8192:
                raise ValueError("Answers are too large to review. Submit fewer or shorter examples.")
        elif not compare_trace or responses_match(trace, outputs, bool(decoupled)):
            passed += 1
    return Decimal(passed) / len(data)


def evaluate(manifest: dict[str, Any], identity: str, directory: Path, work: Path) -> dict[str, Any]:
    repo = manifest["repository"]
    report: dict[str, Any] = {
        "apiVersion": manifest["apiVersion"],
        "kind": "ValidationReport",
        "manifestDigest": identity,
        "evaluator": manifest["evaluator"],
        "subjects": {
            "image": manifest["image"].split("@")[1],
            "inventoryDigest": repo["inventoryDigest"],
            "preparedInventoryDigest": repo["preparedInventoryDigest"],
            "materializerImage": repo["materializerImage"].split("@")[1] if repo.get("materializerImage") else None,
            "validationInput": identity,
            "sourceCode": (manifest.get("sourceCode") or {}).get("digest"),
        },
        "startedAt": datetime.now(timezone.utc).isoformat(),
        "measuredTarget": None,
        "metrics": [],
        "errors": [],
    }
    try:
        profile = target(manifest, directory)
        report["measuredTarget"] = profile
        if profile not in manifest["supportedTargets"]:
            report.update(status="unsupported", errors=[{"code": "unsupported-target"}])
        elif manifest["expectedOutputs"]["uri"] == "builtin/engineer-review":
            examples: list[Any] = []
            accuracy(manifest, directory, work, examples)
            encoded = json.dumps(examples, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            report.update(
                status="awaiting_review",
                engineerReview={"responseDigest": "sha256:" + hashlib.sha256(encoded.encode()).hexdigest()},
            )
            report["reviewExamples"] = examples
        elif any(
            (c["metric"], c["category"], c["unit"]) != ("accuracy", "correctness", "ratio")
            for c in manifest["criteria"]
        ):
            report.update(status="error", errors=[{"code": "missing-metric"}])
        else:
            score = accuracy(manifest, directory, work)
            (criterion,) = manifest["criteria"]
            passed = COMPARE[criterion["operator"]](score, Decimal(criterion["threshold"]))
            report.update(
                status="passed" if passed else "failed",
                metrics=[{"criterion": criterion, "value": format(score, "f"), "passed": passed}],
            )
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError) as error:
        print(f"Standard model test failed: {error}", file=sys.stderr)
        report.update(status="error", errors=[{"code": "evaluation-failure"}])
    report["completedAt"] = datetime.now(timezone.utc).isoformat()
    return report


if __name__ == "__main__":
    if sys.argv[1] == "gpu":
        Path("/verified/gpu.json").write_text(json.dumps(gpu_probe()))
    else:
        with tempfile.TemporaryDirectory() as temporary:
            print(
                json.dumps(
                    evaluate(
                        json.loads(Path("/plan/manifest.json").read_bytes()),
                        sys.argv[1],
                        Path("/verified"),
                        Path(temporary),
                    )
                )
            )
