"""GPU counts accepted by the workspace and serving deployment APIs."""

import unittest

from pydantic import ValidationError

from app.schemas.deployment import CreateDeploymentRequest
from app.schemas.development import CreateCodeServerRequest


class GpuRequestTests(unittest.TestCase):
    def test_explicit_and_omitted_gpu_counts(self):
        # Arrange
        deployment = {"deployment_name": "example", "image": "triton", "s3_profile_id": 1}
        for schema, fields in ((CreateDeploymentRequest, deployment), (CreateCodeServerRequest, {})):
            for extra in ({}, {"gpu_count": None}, {"gpu_count": 0}, {"gpu_count": 2}):
                with self.subTest(schema=schema.__name__, extra=extra):
                    # Act
                    request = schema.model_validate(fields | extra)

                    # Assert
                    self.assertEqual(request.gpu_count, extra.get("gpu_count"))

    def test_invalid_gpu_counts_are_rejected_at_the_request_boundary(self):
        # Arrange
        deployment = {"deployment_name": "example", "image": "triton", "s3_profile_id": 1}
        for schema, fields in ((CreateDeploymentRequest, deployment), (CreateCodeServerRequest, {})):
            for count in (-1, 1.5):
                with self.subTest(schema=schema.__name__, count=count):
                    # Act
                    with self.assertRaises(ValidationError) as raised:
                        schema.model_validate(fields | {"gpu_count": count})

                    # Assert
                    self.assertEqual(raised.exception.errors()[0]["loc"], ("gpu_count",))
