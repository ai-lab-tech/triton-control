"""Namespace-scoped process. Each tick resumes committed operations under a target lock."""

import logging
import time
from datetime import datetime, timezone
from typing import Any

from kubernetes.client.rest import ApiException  # type: ignore[import-untyped]
from sqlmodel import Session
from urllib3.exceptions import HTTPError

from app.core.installation_policy import mode
from app.db.database import session_factory
from app.exceptions import AppError
from app.repositories import community_serving as store
from app.services import kubernetes_client
from app.services.contract_io import MetadataError
from app.services.materialization.normalization import MaterializationError
from app.services.serving.admission import namespace, owned
from app.services.serving.executor import Executor

logger = logging.getLogger(__name__)


def tick(db: Session, api: Any, name: str) -> None:
    target = store.lock(db, name, skip=True)
    if not target or not owned(target):
        return
    change = store.current_operation(db, target)
    if not change:
        return
    try:
        Executor(api, target).reconcile(db, change)
    except (ApiException, HTTPError) as error:
        # A timed-out write may have succeeded. Resume from the actual objects next tick.
        status = getattr(error, "status", None)
        if change.phase == "Ready":
            target.ready = 0
        change.detail = (
            "Kubernetes denied access. Check the serving worker RoleBinding."
            if status == 403
            else "Waiting for Kubernetes. Rechecking the applied revision."
        )
        logger.warning("Serving %s revision %s Kubernetes status %s", name, change.revision, status)
    except (AppError, MetadataError, MaterializationError) as error:
        if change.phase == "Ready":
            target.ready = 0
        elif change.phase not in {"Stopping", "Scaling", "Failed", "Recovering"}:
            change.phase = "Failed"
            if change.workload_uid and change.revision != target.applied:
                target.retiring = change.revision
                if target.applied and (change.model_set or {}).get("strategy") == "pause":
                    change.phase = "Recovering"
        if isinstance(error, AppError):
            change.detail = error.detail
        elif isinstance(error, MetadataError):
            change.detail = f"Validation policy rejected the release ({error.code})."
        else:
            change.detail = str(error)
    except Exception as error:
        logger.error("Serving %s revision %s failed (%s)", name, change.revision, type(error).__name__)
        change.detail = "Check access to the release, storage, registry and runtime settings."
        if change.phase == "Fetching files" and not change.workload_uid:
            change.phase = "Failed"
    target.observed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    store.save(db, target, change)


def main() -> None:
    if mode() != "production" or not namespace():
        raise RuntimeError("The worker requires a production serving namespace")
    while True:
        try:
            with session_factory() as db:
                names = [target.name for target in store.targets(db) if owned(target) and target.revision]
            with kubernetes_client.api_client() as api:
                for name in names:
                    with session_factory() as db:
                        tick(db, api, name)
        except Exception as error:
            logger.error("Serving worker unavailable (%s)", type(error).__name__)
        time.sleep(3)


if __name__ == "__main__":
    main()
