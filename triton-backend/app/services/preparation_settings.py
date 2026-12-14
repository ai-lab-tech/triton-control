"""One effective policy shared by capture, downloads and workspace admission."""

import os
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlmodel import Session

from app.core.access_control import require_admin
from app.exceptions import BadRequestError, ServiceUnavailableError
from app.repositories import handoffs, preparation_config
from app.schemas.handoffs import HandoffRequirements
from app.schemas.preparation_settings import PreparationLimits, PreparationSettings, RequirementMode

ENV_PREFIX = "PREPARATION_"


def defaults() -> PreparationLimits:
    try:
        return PreparationLimits.model_validate({
            name: int(os.environ[ENV_PREFIX + name.upper()])
            for name in ("max_input_gib", "max_workspace_storage_gib", "transfer_timeout_seconds")
            if ENV_PREFIX + name.upper() in os.environ
        })
    except (ValueError, ValidationError):
        raise ServiceUnavailableError("Invalid model preparation deployment limits") from None


def saved_limits(values: dict[str, Any]) -> PreparationLimits:
    """Read overrides saved before the policy was simplified; writes use only the new schema."""
    if "max_input_gib" not in values and "max_workspace_gib" in values:
        values = {
            "max_input_gib": values["max_workspace_gib"],
            **{key: values[key] for key in ("require_s3_versioning", "require_model_validation") if key in values},
            "max_workspace_storage_gib": values.get("max_workspace_storage_gib", 50),
            "transfer_timeout_seconds": min(values.get("capture_timeout_seconds", 3600),
                                            values.get("download_timeout_seconds", 3600)),
        }
    return PreparationLimits.model_validate(values)


def _resolve(mode: RequirementMode, choice: bool | None) -> bool:
    if mode == "optional":
        # Older clients omit choices. Default to the stricter behavior.
        return choice is not False
    if choice is not None and choice != mode:
        raise BadRequestError("The preparation policy does not allow this choice. Reload the submission form.")
    return mode


def requirements(limits: PreparationLimits, versioning: bool | None = None,
                 validation: bool | None = None) -> HandoffRequirements:
    return HandoffRequirements(
        require_s3_versioning=_resolve(limits.require_s3_versioning, versioning),
        require_model_validation=_resolve(limits.require_model_validation, validation),
    )


def recorded(session: Session, limits: PreparationLimits, payload: dict[str, Any]) -> HandoffRequirements:
    values = payload.get("requirements")
    if values is None:
        values = preparation_config.legacy_requirements(session)
    return HandoffRequirements.model_validate(values) if values is not None else requirements(limits)


def effective(session: Session, task_id: UUID | None = None) -> PreparationLimits:
    row = preparation_config.get(session)
    limits = saved_limits(row.limits) if row else defaults()
    if task_id is not None:
        receipt = next(iter(handoffs.for_tasks(session, [task_id])), None)
        if receipt:
            return limits.model_copy(update=recorded(session, limits, receipt.payload).model_dump())
    return limits


def read(session: Session, claims: dict[str, Any]) -> PreparationSettings:
    require_admin(claims)
    row = preparation_config.get(session)
    base = defaults()
    return PreparationSettings(limits=saved_limits(row.limits) if row else base,
                               defaults=base, source="admin" if row else "deployment")


def update(session: Session, claims: dict[str, Any], limits: PreparationLimits | None) -> PreparationSettings:
    require_admin(claims)
    defaults()  # Do not hide invalid deployment configuration behind an override.
    preparation_config.pin_legacy_requirements(session, requirements(effective(session)).model_dump())
    preparation_config.save(session, limits.model_dump() if limits else None)
    return read(session, claims)
