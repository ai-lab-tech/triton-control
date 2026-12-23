"""Database engine setup and session lifecycle management.

Provides:
  ``engine``            — the global SQLAlchemy/SQLModel engine, configured
                           from the ``DATABASE_URL`` environment variable
                           (defaults to a local PostgreSQL instance).
  ``get_session()``     — FastAPI dependency that yields a ``Session`` and
                           commits on success or rolls back on error.
  ``session_factory()`` — context-manager variant for background tasks that
                           run outside the FastAPI request lifecycle.
  ``init_db()``         — creates all tables that do not yet exist;
                           called once on application startup.

Notes:
  - SQL echo is disabled by default; set ``DATABASE_ECHO=1`` when debugging
    database statements.
  - ``pool_pre_ping=True`` recycles stale pooled connections automatically.
"""

import os
from pathlib import Path
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import text
from sqlmodel import Session, create_engine

# Load variables from a local .env file if present.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")


DATABASE_URL = os.getenv(
    "DATABASE_URL",

    # fallback default value
    "postgresql://triton:tritonpw@localhost:5433/triton_backend",
)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


engine = create_engine(
    DATABASE_URL,
    echo=_parse_bool(os.getenv("DATABASE_ECHO"), default=False),
    pool_pre_ping=True,  # Verify connections before using
)


def get_session() -> Generator[Session, None, None]:
    """
    Get database session for FastAPI dependency injection.

    Yields:
        Session: SQLModel database session
    """
    with Session(engine) as session:
        yield session


def session_factory() -> Session:
    """Return a plain Session bound to the application engine.

    Use this outside of FastAPI's dependency injection (background tasks,
    middleware).  The caller is responsible for closing the session::

        with session_factory() as session:
            ...
    """
    return Session(engine)


def init_db() -> None:
    """Initialize database - create all tables."""
    from app.db.entities import (  # Import models to register them
        AccessGroupEntity,
        AccessGroupInstanceEntity,
        AccessGroupMemberEntity,
        AccountLifecycleTokenEntity,
        BuildContextEntity,
        BuildContextReceiptEntity,
        BuildQualificationEntity,
        CandidateImportEntity,
        CodeServerEntity,
        DashboardAlertEntity,
        DeploymentPolicyEntity,
        EmailConfigEntity,
        ErrorEventEntity,
        HandoffEntity,
        HandoffNotificationEntity,
        LocalBindingPolicyEntity,
        LocalCredentialEntity,
        MlflowEntity,
        ModelPerfJobEntity,
        OidcConfigEntity,
        PerfAnalyzerEntity,
        PerfAnalyzerRunEntity,
        PreparationAttemptEntity,
        PreparationSnapshotEntity,
        PreparationTaskEntity,
        PreparationTaskEventEntity,
        RecoveryRateLimitEntity,
        ReleaseSourceEntity,
        ReleaseSourceEventEntity,
        S3ProfileEntity,
        SecurityEventEntity,
        TeamEntity,
        TeamEventEntity,
        TritonInstanceEntity,
        UserEntity,
        UserTeamEntity,
        WorkflowS3CredentialEntity,
    )
    from app.db.s3_credentials import migrate_legacy_credentials
    from app.db.schema import create_tables

    create_tables(engine)
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE triton_instances ADD COLUMN IF NOT EXISTS perf_deleting BOOLEAN NOT NULL DEFAULT FALSE"
        ))
    _migrate_users_account_lifecycle()
    _migrate_triton_instances_table()
    _migrate_oidc_config_table()
    _migrate_perf_analyzer_table()
    _migrate_s3_profiles_table()
    _migrate_s3_profile_name_uniqueness()
    migrate_legacy_credentials(engine)
    _migrate_mlflow_table()
    _migrate_workflow_s3_profile_links()
    _migrate_deployment_policy_table()


def _migrate_users_account_lifecycle() -> None:
    """Add credential revocation state and make password-less local users inactive."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS users
                ADD COLUMN IF NOT EXISTS credential_version INTEGER NOT NULL DEFAULT 0
                """
            )
        )
        conn.execute(
            text(
                """
                UPDATE users
                SET is_active = FALSE
                WHERE auth_provider = 'local' AND password_hash IS NULL
                """
            )
        )


def _migrate_oidc_config_table() -> None:
    """Apply lightweight schema migration for oidc_config."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS oidc_config
                ADD COLUMN IF NOT EXISTS client_secret VARCHAR NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS oidc_config
                ADD COLUMN IF NOT EXISTS ca_certificate TEXT NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS oidc_config
                DROP COLUMN IF EXISTS post_logout_redirect_uri
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS oidc_config
                DROP COLUMN IF EXISTS silent_refresh_redirect_uri
                """
            )
        )


def _migrate_triton_instances_table() -> None:
    """Apply lightweight schema migration for triton_instances."""
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS example_model_name VARCHAR"))
        conn.execute(text("ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS example_request JSON"))
        conn.execute(text(
            "ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS inference_examples JSON DEFAULT '{}'"
        ))
        conn.execute(text(
            "ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS preparation_task_id VARCHAR"
        ))
        conn.execute(text("ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS perf_candidate JSON"))
        conn.execute(text("ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS mlflow_model_uri VARCHAR"))
        conn.execute(text("ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS mlflow_model_name VARCHAR"))
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS server_metadata JSON
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS repository_models JSON NOT NULL DEFAULT '[]'
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS health_live BOOLEAN NOT NULL DEFAULT FALSE
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS health_ready BOOLEAN NOT NULL DEFAULT FALSE
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS health_last_checked_at TIMESTAMP
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS health_error VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS s3_ca_certificate TEXT NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS triton_verify_ssl BOOLEAN NOT NULL DEFAULT FALSE
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS triton_ca_certificate TEXT NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS metrics_url VARCHAR
                """
            )
        )
        conn.execute(text("ALTER TABLE IF EXISTS triton_instances ADD COLUMN IF NOT EXISTS resource_usage JSON"))
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS metrics_cpu DOUBLE PRECISION NOT NULL DEFAULT 0
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS metrics_ram DOUBLE PRECISION NOT NULL DEFAULT 0
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS metrics_gpu DOUBLE PRECISION NOT NULL DEFAULT 0
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS metrics_last_checked_at TIMESTAMP
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS metrics_error VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS deployment_runtime VARCHAR NOT NULL DEFAULT 'external'
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS deployment_namespace VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS deployment_name VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS deployment_service_name VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS deployment_secret_name VARCHAR
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS deployment_log TEXT NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS is_self_deployed BOOLEAN NOT NULL DEFAULT FALSE
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS triton_instances
                ADD COLUMN IF NOT EXISTS pod_statuses JSON NOT NULL DEFAULT '[]'
                """
            )
        )


def _migrate_perf_analyzer_table() -> None:
    """Apply lightweight schema migration for perf_analyzer."""
    with engine.begin() as conn:
        conn.execute(text("""ALTER TABLE IF EXISTS model_perf_jobs
            ADD COLUMN IF NOT EXISTS mlflow_snapshot JSON,
            ADD COLUMN IF NOT EXISTS mlflow_state VARCHAR,
            ADD COLUMN IF NOT EXISTS mlflow_run_id VARCHAR,
            ADD COLUMN IF NOT EXISTS mlflow_retry_at TIMESTAMP"""))
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS perf_analyzer
                ADD COLUMN IF NOT EXISTS status VARCHAR NOT NULL DEFAULT 'creating'
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS perf_analyzer
                ADD COLUMN IF NOT EXISTS status_message TEXT NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS perf_analyzer
                ADD COLUMN IF NOT EXISTS last_transition_at TIMESTAMP NOT NULL DEFAULT NOW()
                """
            )
        )


def _migrate_s3_profiles_table() -> None:
    """Apply lightweight schema migration for s3_profiles."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS s3_profiles (
                    id SERIAL PRIMARY KEY,
                    owner_user_id INTEGER REFERENCES users(id),
                    name VARCHAR NOT NULL,
                    endpoint VARCHAR NOT NULL,
                    bucket VARCHAR NOT NULL,
                    region VARCHAR NOT NULL DEFAULT 'us-east-1',
                    access_key VARCHAR NOT NULL,
                    secret_key_hash VARCHAR NOT NULL DEFAULT '',
                    secret_key_enc VARCHAR NOT NULL DEFAULT '',
                    prefix VARCHAR NOT NULL DEFAULT '',
                    force_path_style BOOLEAN NOT NULL DEFAULT TRUE,
                    ca_certificate TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_s3_profile_name UNIQUE (name)
                )
                """
            )
        )


def _migrate_s3_profile_name_uniqueness() -> None:
    """Enforce global names on existing tables without rewriting profile data."""
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # Keep concurrent startup processes and writes out until the index exists.
            conn.execute(text("LOCK TABLE s3_profiles IN ACCESS EXCLUSIVE MODE"))
        duplicates = conn.execute(text(
            "SELECT name FROM s3_profiles GROUP BY name HAVING COUNT(*) > 1 ORDER BY name"
        )).scalars().all()
        if duplicates:
            names = ", ".join(repr(name) for name in duplicates)
            raise RuntimeError(
                "Cannot enforce globally unique S3 profile names; duplicate names: "
                f"{names}. Assign distinct names to these profiles in s3_profiles and restart. "
                "No profiles were renamed or deleted."
            )
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_s3_profile_name ON s3_profiles (name)"))
        if conn.dialect.name == "postgresql":
            conn.execute(text("ALTER TABLE s3_profiles ALTER COLUMN owner_user_id DROP NOT NULL"))
            conn.execute(text("ALTER TABLE s3_profiles DROP CONSTRAINT IF EXISTS uq_s3_profile_owner_name"))


def _migrate_mlflow_table() -> None:
    """Apply lightweight schema migration for mlflow singleton table."""
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE mlflow ADD COLUMN IF NOT EXISTS s3_profile_id INTEGER REFERENCES s3_profiles(id)"
        ))
        conn.execute(text("ALTER TABLE mlflow ADD COLUMN IF NOT EXISTS artifact_root VARCHAR NOT NULL DEFAULT ''"))
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS mlflow
                ADD COLUMN IF NOT EXISTS status VARCHAR NOT NULL DEFAULT 'creating'
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS mlflow
                ADD COLUMN IF NOT EXISTS status_message TEXT NOT NULL DEFAULT ''
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS mlflow
                ADD COLUMN IF NOT EXISTS last_transition_at TIMESTAMP NOT NULL DEFAULT NOW()
                """
            )
        )


def _migrate_workflow_s3_profile_links() -> None:
    with engine.begin() as conn:
        conn.execute(text("""
            ALTER TABLE workflow_s3_credentials
            ADD COLUMN IF NOT EXISTS s3_profile_id INTEGER REFERENCES s3_profiles(id),
            ADD COLUMN IF NOT EXISTS s3_profile_name VARCHAR NOT NULL DEFAULT '',
            ADD COLUMN IF NOT EXISTS sync_error VARCHAR NOT NULL DEFAULT '',
            ADD COLUMN IF NOT EXISTS last_synced_at TIMESTAMP
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_workflow_s3_credentials_s3_profile_id
            ON workflow_s3_credentials (s3_profile_id)
        """))
        conn.execute(text("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_workflow_s3_credential_owner_name
            ON workflow_s3_credentials (created_by_user_id, name)
        """))
        conn.execute(text("""
            ALTER TABLE workflow_s3_credentials DROP CONSTRAINT IF EXISTS uq_workflow_s3_credential_name
        """))


def _migrate_deployment_policy_table() -> None:
    """Preserve existing HTTP policy while adding the optional base domain override."""
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE deployment_policy ADD COLUMN IF NOT EXISTS base_domain VARCHAR"
        ))
