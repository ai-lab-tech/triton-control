"""Publish real Triton Python models with a disposable signing key and synthetic validation reports."""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import boto3
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.canonical import inventory_digest
from app.schemas.lineage import InventoryV1, ServingCandidateV1
from app.schemas.materialization import MaterializationPlan
from app.schemas.publish_destinations import Destination
from app.schemas.validation import EvidenceEnvelope, ValidationManifest, ValidationReport
from app.services.candidates.artifacts import CaptureLimits
from app.services.gate_evidence import package_evidence, signing_message
from app.services.publication.service import publish
from app.services.publication.storage import S3Store, checksum
from app.services.publication.workspace_bundle import write_bundle
from app.services.serving_metadata import load_metadata
from app.services.validation import artifact_subjects, document_digest
from tests.test_validation_contracts import data

IMAGE = "nvcr.io/nvidia/tritonserver@sha256:a40838bb4587d2aceb46b1e7fd144afb24c9016c219dd3eba31716e4e28dbfc7"


def input_name(version):
    return "X2" if version == 2 else "X3"


def model(version):
    return {
        "iris/config.pbtxt": f'''name: "iris"
backend: "python"
max_batch_size: 0
input [{{ name: "{input_name(version)}" data_type: TYPE_INT32 dims: [1] }}]
output [{{ name: "Y" data_type: TYPE_INT32 dims: [1] }}]
instance_group [{{ kind: KIND_CPU }}]'''.encode(),
        "iris/1/model.py": f'''import triton_python_backend_utils as pb
class TritonPythonModel:
    def execute(self, requests):
        return [pb.InferenceResponse(output_tensors=[pb.Tensor("Y",
                pb.get_input_tensor_by_name(r, "{input_name(version)}").as_numpy() + {version})]) for r in requests]
'''.encode(),
    }


class Publication:
    def __init__(self, directory, bucket):
        self.directory = directory
        self.bucket = bucket
        self.client = boto3.client(
            "s3", endpoint_url=os.environ["CANDIDATE_IMPORT_TEST_S3_ENDPOINT"], region_name="us-east-1"
        )
        self.client.create_bucket(Bucket=bucket)
        self.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        self.store = S3Store(self.client, bucket, "metadata")
        self.key = Ed25519PrivateKey.generate()
        self.target = None
        self.previous = None
        self.destination = Destination.model_validate(
            {
                "name": "iris",
                "target_name": "iris",
                "id": uuid4(),
                "team_id": uuid4(),
                "models": {"bucket": bucket},
                "metadata": {"bucket": bucket, "prefix": "metadata"},
                "model_connection": uuid4(),
                "metadata_connection": uuid4(),
            }
        )

    def evidence(self, manifest):
        subjects = artifact_subjects(manifest).model_dump(by_alias=True)
        report = ValidationReport.model_validate(
            {
                **data("report-passed"),
                "subjects": subjects,
                "manifestDigest": document_digest(manifest),
                "measuredTarget": manifest.supported_targets[0],
            }
        )
        now = datetime.now(timezone.utc)
        envelope = EvidenceEnvelope.model_validate(
            {
                **data("evidence"),
                "subjects": subjects,
                "issuedAt": now.isoformat(),
                "validUntil": (now + timedelta(hours=1)).isoformat(),
                "report": {"uri": "report.json", "digest": document_digest(report)},
            }
        )
        signature = self.key.sign(signing_message(envelope)).hex()
        archive = package_evidence(manifest, report, envelope, signature)
        (self.directory / "validation-archive.json").write_bytes(archive)
        return {"subjects": subjects, "uri": "evidence.json", "digest": document_digest(envelope)}

    def publish(self, version, name="iris", *, broken=False):
        files = model(version)
        if name != "iris":
            files = {path.replace("iris", name).replace("/1/", f"/{version}/"):
                     body.replace(b"iris", name.encode()) for path, body in files.items()}
            if broken:
                files[f"{name}/{version}/model.py"] = b"raise RuntimeError('simulated startup failure')"
        inventory = InventoryV1.model_validate(
            {"files": [{"path": path, "size": len(body), "digest": checksum(body)} for path, body in files.items()]}
        )
        identity = inventory_digest(inventory)
        prefix = "prod/models/" + identity[7:]
        for path, body in files.items():
            self.client.put_object(Bucket=self.bucket, Key=prefix + "/" + path, Body=body)
        plan = MaterializationPlan.model_validate(
            {
                "materializer_image": None,
                "source_inventory": inventory,
                "prepared_inventory": inventory,
                "objects": [{"path": path, "version_id": None} for path in files],
            }
        )
        task = uuid4()
        origin = {"installation_id": f"workspace-{task}", "record_id": str(task)}
        candidate = ServingCandidateV1.model_validate(
            {
                "origin": origin,
                "derived_from_snapshot": {"origin": origin, "kind": "manual", "inventory": identity},
                "attempts": [
                    {
                        "origin": origin,
                        "operation": "packaging",
                        "input_inventory": identity,
                        "output_inventory": identity,
                    }
                ],
                "output_inventory": identity,
            }
        )
        raw = data("manifest")
        raw["image"] = IMAGE
        raw["repository"] = {
            "uri": f"s3://{self.bucket}/{prefix}/",
            "inventoryDigest": identity,
            "preparedInventoryDigest": identity,
        }
        if name != "iris":
            raw["supportedTargets"][0]["tritonVersion"] = "2.70.0"
        startup = raw["startup"]
        startup["models"] = [{"name": name, "versions": ["1" if name == "iris" else str(version)]}]
        startup["resourcesPerReplica"]["limits"]["memory"] = "3Gi"
        manifest = ValidationManifest.model_validate(raw)
        validation = self.evidence(manifest) if version == 2 or name != "iris" else {"status": "not_tested"}
        filename = write_bundle(
            self.directory,
            task,
            str(version),
            "test",
            self.destination,
            candidate,
            [],
            IMAGE,
            plan,
            raw["repository"],
            startup["models"],
            startup["resourcesPerReplica"],
            validation,
        )
        self.target = publish(
            self.directory,
            self.store,
            self.client,
            self.bucket,
            "prod",
            CaptureLimits(),
            self.target,
            prior_release=self.previous,
            metadata_only=True,
            embed_lineage=True,
            allow_untested=version != 2,
        )
        self.previous = load_metadata(self.store.read(filename)).document
        return f"s3://{self.bucket}/metadata/{filename}"
