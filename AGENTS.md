# Local validation

Use [.agents/skills/local-ci/SKILL.md](.agents/skills/local-ci/SKILL.md) when preparing commits, pushes or CI fixes. Check the intended changes before committing and the outgoing revisions before pushing. Enabled Git hooks count as those checks. Follow the same checks manually when hooks are unavailable.

Fix failures within the requested work and rerun the failing checks. Preserve other edits and partial staging. Do not skip hooks, remove tests, suppress findings or lower coverage thresholds to get a green run. Report unresolved failures and skipped checks accurately.
