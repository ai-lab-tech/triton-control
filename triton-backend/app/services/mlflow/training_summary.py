"""Freeze a small, optional training summary during Dev handoff capture."""
from typing import Any

from sqlmodel import Session

from app.db.entities import UserEntity
from app.exceptions import AppError
from app.schemas.control_lineage import ControlLineage
from app.schemas.lineage import TrainingSummary
from app.services.perf_analyzer.benchmark_tracking import api, stable_id


def capture(session: Session, lineage: ControlLineage, submitter: UserEntity) -> TrainingSummary | None:
    # Only contact the local, configured Dev installation. Never follow a
    # producer URL or resolve a mutable registry alias.
    uri = lineage.source.model_uri if lineage.source else lineage.origin.record_id
    try:
        if uri.startswith("models:/"):
            model = stable_id(uri[8:])
            info = api(session, "logged-models/" + model)["model"]["info"]
            if info.get("model_id") != model or not info.get("source_run_id"):
                return None
            run_id = stable_id(info["source_run_id"])
        else:
            run_id = stable_id(uri.split("/")[1])
        if lineage.source and lineage.source.training_run_id not in (None, run_id):
            return None
        run = api(session, "runs/get", run_id=run_id)["run"]
        if run["info"]["run_id"] != run_id:
            return None
        data = run["data"]
        tags = {t["key"]: t["value"] for t in data.get("tags", [])}
        metrics = {m["key"]: m.get("value") for m in data.get("metrics", [])}
        score: dict[str, Any] = {}
        for key in ("holdout_accuracy", "test_accuracy", "val_accuracy", "accuracy"):
            value = metrics.get(key)
            if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 1:
                score = {"metric": key, "accuracy": float(value)}
                break
        return TrainingSummary(
            run_id=run_id, experiment_id=run["info"]["experiment_id"],
            trained_by=submitter.name if tags.get("mlflow.user") == submitter.email else None,
            **score,
        )
    except (AppError, KeyError, TypeError, ValueError, AttributeError):
        # External origins and older installations can still submit a model.
        return None
