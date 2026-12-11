"""Run Validate Model with a real Triton Python model and the installed SDK."""

import hashlib
import os
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from kubernetes import client  # type: ignore[import-untyped]

from app.core.canonical import canonical_bytes, inventory_digest
from app.db.entities import OperationEntity
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.validation import ValidationManifest
from app.services.candidate_validation.execution import reconcile
from app.services.candidate_validation.workload import Inputs, perf_evaluator
from tests import test_materialization_kubernetes as cluster
from tests.materialization_fixtures import inventory, policy
from tests.test_candidate_validation import fixture

SERVING = os.getenv("PERF_VALIDATION_TEST_TRITON", "")


@unittest.skipUnless(
    SERVING and cluster.IMAGE and cluster.KUBECONFIG, "Requires real Triton and a qualification cluster"
)
class PerfValidationTests(cluster.MaterializerKubernetesFixture):
    files = {
        "check/config.pbtxt": b'name: "check"\nbackend: "python"\nmax_batch_size: 0\n'
        b'input [{name: "X" data_type: TYPE_INT32 dims: [1]}]\noutput [{name: "Y" data_type: TYPE_INT32 dims: [1]}]\n'
        b"instance_group [{kind: KIND_CPU}]",
        "check/1/model.py": b"import triton_python_backend_utils as pb\nclass TritonPythonModel:\n"
        b"    def execute(self, requests):\n"
        b'        return [pb.InferenceResponse(output_tensors=[pb.Tensor("Y",pb.get_input_tensor_by_name(r,"X")'
        b".as_numpy()*2)]) for r in requests]\n",
    }
    handoff_files = {
        "/fixture/handoff/data": '{"data":[{"X":[3]}]}',
        "/fixture/handoff/right": '{"validation_data":[{"Y":[6]}]}',
        "/fixture/handoff/wrong": '{"validation_data":[{"Y":[7]}]}',
    }

    def run_validation(self, expected, manual=False):
        raw = fixture("manifest")
        files = inventory(self.files)
        desired = MaterializationPlan.model_validate(
            {
                "materializer_image": cluster.IMAGE,
                "source_inventory": files,
                "prepared_inventory": files,
                "objects": [{"path": name, "version_id": "v1"} for name in self.files],
                "normalization": {"version": "triton-layout/v1"},
            }
        )

        def ref(key, data):
            return {"uri": key, "digest": "sha256:" + hashlib.sha256(data).hexdigest()}

        raw.update(
            image=SERVING,
            sourceCode=None,
            evaluator=perf_evaluator().model_dump(by_alias=True),
            dataset=ref("dataset", self.handoff_files["/fixture/handoff/data"].encode()),
            expectedOutputs=ref("expected", self.handoff_files["/fixture/handoff/" + expected].encode()),
        )
        raw["repository"].update(
            uri="s3://fixture/test",
            materializerImage=cluster.IMAGE,
            preparedInventoryDigest=inventory_digest(files),
            inventoryDigest=inventory_digest(files),
        )
        raw["startup"]["models"] = [{"name": "check", "versions": ["1"]}]
        raw["startup"]["resourcesPerReplica"]["limits"]["memory"] = "2Gi"
        startup = {k: raw["startup"][k] for k in ("models", "resourcesPerReplica")}
        raw["startup"]["configuration"] = ref("candidates/" + "a" * 64 + "/startup.json", canonical_bytes(startup))
        raw["criteria"] = raw["criteria"][:1]
        if manual:
            raw["criteria"] = [
                {
                    "metric": "human-review",
                    "category": "correctness",
                    "unit": "decision",
                    "operator": "eq",
                    "threshold": "1",
                }
            ]
            raw["expectedOutputs"] = ref("builtin/engineer-review", b"review")
        cpu = next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith(("model name", "CPU part"))
        )
        raw["supportedTargets"][0].update(
            cpuModel=hashlib.sha256(cpu.encode()).hexdigest(), tritonVersion=os.environ["PERF_VALIDATION_TEST_VERSION"]
        )
        manifest = ValidationManifest.model_validate(raw)
        inputs = Inputs(
            plan=desired,
            policy=policy(cluster.IMAGE, cluster.PLATFORM),
            evaluation_keys={"dataset": "handoff/data"}
            if manual
            else {"dataset": "handoff/data", "expected": "handoff/" + expected},
            storage=StorageBinding(
                bucket="fixture", prefix="test", secret_name="fixture", allow_http=True, endpoint="http://fixture:8080"
            ),
        )
        task = uuid4()
        self.core.create_namespaced_config_map(
            self.ns,
            {
                "metadata": {"name": "validation-inputs-" + task.hex},
                "immutable": True,
                "data": {"inputs.json": inputs.model_dump_json()},
            },
        )
        operation = OperationEntity(
            id=uuid4().hex, target=str(task), payload=manifest.model_dump(by_alias=True, mode="json"), result={}
        )
        with patch.dict(os.environ, TRITON_VALIDATION_NAMESPACE=self.ns):
            for _ in range(150):
                result = reconcile(operation, Mock(), self.core, client.BatchV1Api(self.api))
                operation.result = result.result
                if result.state != "pending":
                    return result
                time.sleep(1)
        self.fail("Validation timed out")

    def test_correct_and_incorrect_expectations(self):
        for expected, state, score in (("right", "succeeded", "1"), ("wrong", "failed", "0")):
            with self.subTest(expected=expected):
                result = self.run_validation(expected)
                self.assertEqual(result.state, state, result)
                self.assertEqual(result.result["report"]["metrics"][0]["value"], score)


class PerfStreamingValidationTests(PerfValidationTests):
    handoff_files = {
        **PerfValidationTests.handoff_files,
        "/fixture/handoff/right": '{"validation_data":[{"Y":[6,9]}]}',
        "/fixture/handoff/wrong": '{"validation_data":[{"Y":[6,8]}]}',
    }
    files = {
        "check/config.pbtxt": PerfValidationTests.files["check/config.pbtxt"]
        + b"\nmodel_transaction_policy {decoupled: true}",
        "check/1/model.py": b"import triton_python_backend_utils as pb\nclass TritonPythonModel:\n"
        b"    def execute(self, requests):\n"
        b"        for r in requests:\n"
        b"            sender = r.get_response_sender()\n"
        b'            output = pb.Tensor("Y",pb.get_input_tensor_by_name(r,"X").as_numpy()*2)\n'
        b"            sender.send(pb.InferenceResponse(output_tensors=[output]))\n"
        b'            second = pb.Tensor("Y",pb.get_input_tensor_by_name(r,"X").as_numpy()*3)\n'
        b"            sender.send(pb.InferenceResponse(output_tensors=[second]))\n"
        b"            sender.send(flags=pb.TRITONSERVER_RESPONSE_COMPLETE_FINAL)\n",
    }


class ToleranceValidationTests(PerfValidationTests):
    handoff_files = {
        **PerfValidationTests.handoff_files,
        "/fixture/handoff/right": '{"validation_data":[{"Y":{"values":[6.1],"absoluteTolerance":0.1}}]}',
        "/fixture/handoff/wrong": '{"validation_data":[{"Y":{"values":[6.2],"absoluteTolerance":0.1}}]}',
    }


class TextValidationTests(PerfStreamingValidationTests):
    handoff_files = {
        **PerfStreamingValidationTests.handoff_files,
        "/fixture/handoff/right": '{"validation_data":[{"Y":{"contains":"Paris"}}]}',
        "/fixture/handoff/wrong": '{"validation_data":[{"Y":{"contains":"Berlin"}}]}',
    }
    files = {
        "check/config.pbtxt": PerfStreamingValidationTests.files["check/config.pbtxt"].replace(
            b'name: "Y" data_type: TYPE_INT32', b'name: "Y" data_type: TYPE_STRING'
        ),
        "check/1/model.py": PerfStreamingValidationTests.files["check/1/model.py"]
        .replace(b"import triton_python", b"import numpy as np\nimport triton_python")
        .replace(b'pb.get_input_tensor_by_name(r,"X").as_numpy()*2', b'np.array([b"The answer is Par"], dtype=object)')
        .replace(b'pb.get_input_tensor_by_name(r,"X").as_numpy()*3', b'np.array([b"is."], dtype=object)'),
    }


class ManualAnswerTests(TextValidationTests):
    def test_correct_and_incorrect_expectations(self):
        result = self.run_validation("right", manual=True)
        self.assertEqual(result.state, "succeeded", result)
        self.assertEqual(result.result["report"]["status"], "awaiting_review")
        self.assertEqual(
            result.result["reviewExamples"], [{"input": {"X": [3]}, "answer": {"Y": "The answer is Paris."}}]
        )
        self.assertNotIn("signature", result.result)
