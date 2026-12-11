"""Translate publication failures without exposing provider credentials or signed URLs."""

import logging
import re
import traceback
from collections.abc import Iterator
from contextlib import contextmanager

# Only the exception type is used to report Git failures.
from subprocess import CalledProcessError  # nosec B404
from uuid import uuid4

from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError, SSLError

from app.exceptions import AppError, BadGatewayError, BadRequestError, ServiceUnavailableError
from app.services.contract_io import MetadataError


class PublicationError(ValueError):
    """A message written for the publisher. Never include remote error bodies."""


def git_failure(error: CalledProcessError) -> str:
    action = next((arg for arg in error.cmd[1:] if arg in {"clone", "push", "commit", "add", "show", "rev-parse"}),
                  "command")
    stderr = (error.stderr or b"").lower()
    reasons = (
        (b"authentication failed", "authentication failed"),
        (b"repository not found", "repository not found or inaccessible"),
        (b"remote branch", "branch unavailable on the remote"),
        (b"could not resolve host", "could not resolve the Git host"),
        (b"certificate", "TLS certificate verification failed"),
        (b"protected branch", "the branch is protected"),
        (b"403", "access denied"),
        (b"non-fast-forward", "the remote branch has changed"),
        (b"fetch first", "the remote branch has changed"),
    )
    reason = next((message for marker, message in reasons if marker in stderr), f"exit code {error.returncode}")
    return f"Git {action} failed ({reason})."


@contextmanager
def publication_errors() -> Iterator[None]:
    try:
        yield
    except AppError:
        raise
    except (PublicationError, MetadataError) as exc:
        raise BadRequestError(str(exc)) from None
    except CalledProcessError as exc:
        raise BadGatewayError(git_failure(exc)) from None
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        code = code if re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", code) else "unknown error"
        raise BadGatewayError(f"S3 {exc.operation_name} failed ({code}).") from None
    except SSLError:
        raise BadGatewayError("TLS verification failed for the S3 endpoint.") from None
    except EndpointConnectionError:
        raise BadGatewayError("The backend could not connect to the S3 endpoint.") from None
    except NoCredentialsError:
        raise ServiceUnavailableError("The backend has no credentials for the S3 endpoint.") from None
    except TimeoutError:
        raise BadGatewayError("The publication transfer timed out.") from None
    except Exception as exc:
        reference = uuid4().hex[:12]
        # Trace locations are enough to identify the failing call without logging URLs, tokens or input values.
        logging.getLogger(__name__).error("Publication %s: %s\n%s", reference, type(exc).__name__,
                                          "".join(traceback.format_tb(exc.__traceback__)))
        message = f"Unexpected backend error during publication. Log reference: {reference}."
        raise ServiceUnavailableError(message) from None
