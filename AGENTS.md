# Local validation

Use [.agents/skills/local-ci/SKILL.md](.agents/skills/local-ci/SKILL.md) when preparing commits, pushes or CI fixes. Check the intended changes before committing and the outgoing revisions before pushing. Enabled Git hooks count as those checks. Follow the same checks manually when hooks are unavailable.

Fix failures within the requested work and rerun the failing checks. Preserve other edits and partial staging. Do not skip hooks, remove tests, suppress findings or lower coverage thresholds to get a green run. Report unresolved failures and skipped checks accurately.

# Triton Control frontend guidance

Consult [the UX audit](docs/ux-audit.md) for priorities. Use the user-installed UI UX Pro Max skill for Angular and accessibility reviews when available. Keep the project's visual language when applying its recommendations.

## Design and interaction

- Start with the shared theme in `triton-frontend/src/styles.scss`. Reuse Angular Material, the teal palette, IBM Plex Sans for body text, Space Grotesk for headings and Material Icons. Keep existing typography and component density.
- Use `--page-gap`, `--card-padding`, `--control-height` and the existing ink and mist colors before introducing local values. Keep focus rings visible. Respect reduced motion.
- Use concise English action labels. Show the common action next to its target. Reserve overflow menus for occasional actions. Give each icon button an accessible name that includes its target.
- Keep the current configuration, scope and consequences visible. Put explanatory infrastructure details behind a disclosure. Show only actions supported by the installation and user permissions.
- Distinguish loading, empty, stale and failed states. Preserve drafts on failure. Explain invalid values beside the inputs, prevent duplicate submissions and confirm destructive actions by naming the affected resource.
- Show a verified connection only after a real check. Never expose stored credentials in summaries, errors, logs or test fixtures.
- Prefer native buttons and links within rows. Ensure the same actions work by keyboard and pointer. Keep dialogs labelled, manage focus and return it to the trigger.

## Verification

Run the Angular tests for changed flows, lint changed files and build from `triton-frontend`. Use the project's generated API client without editing generated files. For layout changes, check narrow and wide layouts, zoom, long identifiers and keyboard focus. Record unverified scenarios. Keep edits scoped to the current worktree and coordinate shared Settings changes before integrating parallel work.

## Model platform workflows

Use [the model platform review](docs/model-platform-ux.md) for workflow decisions. Lead with model identity, version, validation and serving state. Keep release import, approval, active deployment, readiness and a successful inference distinct. Preserve role and installation boundaries. Check failed rollouts, stale data and saved results as well as successful requests.

Use the shared `.page-heading` with `.page-title`, `.page-subtitle` and `.page-actions` for standard page headers. For searchable lists, use `.filter-bar` with labelled outline Material fields, search first and scoped filters next. Keep model version and instance together when the same model can appear on multiple servers.
