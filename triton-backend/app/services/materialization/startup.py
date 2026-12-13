"""Effective runtime arguments for a verified startup repository."""

REPOSITORY_STARTUP_ARGS = (
    "--repository-poll-secs=0",
    "--strict-readiness=true",
    "--exit-on-error=true",
)


VERIFIED_STARTUP_ARGS = (
    "--model-repository=/models",
    "--model-control-mode=none",
    *REPOSITORY_STARTUP_ARGS,
)
