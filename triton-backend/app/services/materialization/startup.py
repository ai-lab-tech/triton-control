"""Effective runtime arguments for a verified startup repository."""

VERIFIED_STARTUP_ARGS = (
    "--model-repository=/models",
    "--model-control-mode=none",
    "--repository-poll-secs=0",
    "--strict-readiness=true",
    "--exit-on-error=true",
)
