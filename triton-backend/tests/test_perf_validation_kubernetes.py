"""Run Validate Model with a real Triton Python model and the installed SDK."""

import hashlib
import os
import time
import unittest
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import Mock, patch
from uuid import uuid4

import boto3
from botocore.exceptions import ClientError
from kubernetes import client, config  # type: ignore[import-untyped]

from app.core.canonical import canonical_bytes, inventory_digest
from app.db.entities import OperationEntity
from app.schemas.materialization import MaterializationPlan, StorageBinding
from app.schemas.validation import ValidationManifest
from app.services.candidate_validation.execution import reconcile
from app.services.candidate_validation.workload import Inputs, perf_evaluator
from tests.materialization_fixtures import inventory
from tests.test_candidate_validation import fixture

SERVING = os.getenv("PERF_VALIDATION_TEST_TRITON", "")


ENDPOINT = os.getenv("DIRECT_S3_TEST_ENDPOINT", "")
KUBECONFIG = os.getenv("DIRECT_S3_TEST_KUBECONFIG", "")


@unittest.skipUnless(SERVING and KUBECONFIG and ENDPOINT, "Requires real Triton, S3 and a disposable cluster")
class PerfValidationTests(unittest.TestCase):
    versions: ClassVar[dict[str, str]]
    ns: ClassVar[str]
    api: ClassVar[client.ApiClient]
    core: ClassVar[client.CoreV1Api]
    store: ClassVar[Any]

    @classmethod
    def setUpClass(cls):
        cls.api = config.new_client_from_config(config_file=KUBECONFIG)
        cls.addClassCleanup(cls.api.close)
        cls.core = client.CoreV1Api(cls.api)
        cls.ns = "serving-" + uuid4().hex[:10]
        cls.core.create_namespace({"metadata": {"name": cls.ns}})
        cls.addClassCleanup(cls.core.delete_namespace, cls.ns)
        store = boto3.client("s3", endpoint_url=os.environ["CANDIDATE_IMPORT_TEST_S3_ENDPOINT"],
                             region_name="us-east-1")
        cls.store = store
        cls.addClassCleanup(store.close)
        store.create_bucket(Bucket=cls.ns)
        store.put_bucket_versioning(Bucket=cls.ns, VersioningConfiguration={"Status": "Enabled"})
        cls.versions = {}
        for path, body in cls.files.items():
            obj = store.put_object(Bucket=cls.ns, Key="test/" + path, Body=body, ChecksumAlgorithm="SHA256")
            cls.versions[path] = obj["VersionId"]
        for path, value in cls.handoff_files.items():
            store.put_object(Bucket=cls.ns, Key=path.removeprefix("/fixture/"), Body=value.encode())
        ca = os.getenv("AWS_CA_BUNDLE")
        for secret, prefix, denied in (("model-reader", "TEST", "handoff/data"),
                                        ("test-reader", "HANDOFF", "test/check/config.pbtxt")):
            data = {
                "AWS_ACCESS_KEY_ID": os.environ[prefix + "_KEY"],
                "AWS_SECRET_ACCESS_KEY": os.environ[prefix + "_PASSWORD"],
            }
            reader = boto3.client("s3", endpoint_url=os.environ["CANDIDATE_IMPORT_TEST_S3_ENDPOINT"],
                                  aws_access_key_id=data["AWS_ACCESS_KEY_ID"],
                                  aws_secret_access_key=data["AWS_SECRET_ACCESS_KEY"], region_name="us-east-1")
            try:
                reader.head_object(Bucket=cls.ns, Key=denied)
            except ClientError as error:
                if error.response["ResponseMetadata"]["HTTPStatusCode"] != 403:
                    raise
            else:
                raise AssertionError("Reader can access files outside its approved prefix")
            finally:
                reader.close()
            if ca:
                data["ca.crt"] = Path(ca).read_text()
            cls.core.create_namespaced_secret(cls.ns, {"metadata": {"name": secret}, "stringData": data})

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
                "materializer_image": None,
                "source_inventory": files,
                "prepared_inventory": files,
                "objects": [{"path": name, "version_id": self.versions[name]} for name in self.files],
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
            uri=f"s3://{self.ns}/test",
            materializerImage=None,
            preparedInventoryDigest=inventory_digest(files),
            inventoryDigest=inventory_digest(files),
        )
        raw["startup"]["models"] = [
            {"name": key.split("/")[0], "versions": ["1"]} for key in self.files if key.endswith("/config.pbtxt")
        ]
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
            test_secret="test-reader",
            evaluation_keys={"dataset": "handoff/data"}
            if manual
            else {"dataset": "handoff/data", "expected": "handoff/" + expected},
            storage=StorageBinding(
                bucket=self.ns, prefix="test", secret_name="model-reader", allow_http=True, endpoint=ENDPOINT,
                ca_secret_name="model-reader" if os.getenv("AWS_CA_BUNDLE") else None,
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


class JointValidationTests(PerfValidationTests):
    """Only the second model gives a wrong answer in the failing case."""

    files = {
        **PerfValidationTests.files,
        "other/config.pbtxt": (PerfValidationTests.files["check/config.pbtxt"].replace(b"check", b"other")
                               + b'\nparameters { key: "engine_dir" value: { string_value: "1" } }'),
        "other/1/model.py": PerfValidationTests.files["check/1/model.py"].replace(b"*2", b"*3"),
    }
    handoff_files = {
        **PerfValidationTests.handoff_files,
        "/fixture/handoff/right": '{"models":{"check":{"validation_data":[{"Y":[6]}]},'
                                  '"other":{"validation_data":[{"Y":[9]}]}}}',
        "/fixture/handoff/wrong": '{"validation_data":[{"Y":[6]}]}',
    }


class ChangedModelTests(PerfValidationTests):
    def test_correct_and_incorrect_expectations(self):
        self.store.put_object(Bucket=self.ns, Key="test/check/1/model.py", Body=b"changed")
        result = self.run_validation("right")
        self.assertEqual(result.state, "failed")
        self.assertNotIn("report", result.result)
        self.assertNotIn("signature", result.result)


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
