# Triton Control UX audit

See the [model platform review](model-platform-ux.md) for the follow-up findings, browser evidence and implementation status.

Reviewed the Angular frontend at `polished-usability` commit `a75a738c`. Findings come from routes, templates, styles, state handling and tests, guided by UI UX Pro Max. This is a code review with automated checks. It does not measure how frequently users encounter each issue. Paths below are relative to `triton-frontend/src/app`.

## What to fix first

Ranked by potential loss of work, blocked tasks and difficulty of recovery. The first three issues affect the safety of saved data or the ability to complete a task.

| Priority | Observed behavior and impact | Local change | Acceptance check |
| --- | --- | --- | --- |
| P0 | In `pages/instances/s3`, a failed read placed an error string in the editor. Save could overwrite a real file with that string. Missing content also fell back to an empty file in `state/instances-s3`. | Reject missing content, accept a valid empty string, show Retry and block writes until a successful read. Cancel obsolete reads on close. | Fail a read, try Save, retry successfully and edit an empty file. Only the last step can send a write. |
| P1 | Closing the editor or leaving the page could discard work. A second Save could interrupt the first request. | Confirm dirty exits, guard the repository and embedded profiling routes, request browser unload protection and lock edits during a write. Unlock the draft on failure. | Cancel discard, simulate a failed save and retry. Check for one write per attempt. |
| P1 | Folder rows and log selection relied on pointer clicks. Hidden upload inputs and suppressed focus styles blocked keyboard use. The mobile repository grid reserved 304 px before gaps and filename. | Add folder and message buttons, focusable uploads, visible focus, larger row actions and stacked repository metadata at 900 px and below. | Navigate from tree to folder, upload and file actions by keyboard. Check long names at 375 px and 200% zoom. |
| P1 | In `pages/settings/preparation-settings.component.ts`, Reset immediately deleted the override. Fractional limits disabled Save without an explanation. | Confirm Reset, explain whole-number ranges inline, keep the source and handoff scope visible, collapse technical guidance and offer Retry on load failure. | Cancel Reset and verify no DELETE. Enter 1.5 GiB, leave the field and verify the range appears. |
| P1 | In `pages/error-logs`, a slow response could replace the selected source. A failed request could also say there were no errors. | Cancel previous requests, clear stale selection on source changes, label the filter and distinguish failed refresh from empty results. | Switch sources during a request. Fail a refresh with and without existing rows. |
| P2 | Login feedback lacked live roles, the page entrance animated regardless of motion preferences and the development Registries link requested index 6 for six tabs. | Announce login notices and errors, respect reduced motion for page entry and compute the registry index from visible tabs. | Check login failure with a screen reader and open the Registries deep link in development and production. |

## Next improvements

1. **P2 · Registries and image builds.** This base pairs a Docker JSON credential editor with an always-visible build form in `pages/settings/registry-settings.component.html` and `build-settings.component.ts`. Reconcile the parallel usability work before redesigning these files. Show pull access and build output as separate summaries on the same page. Keep Add or Edit visible. Explain when builds stay in the cluster. Show “Credentials saved” unless the backend verifies access. Validate that a user can set up private pulls without configuring a builder.
2. **P2 · Error log inspection on phones.** The six-column table still has a 42 rem minimum width and the details panel is capped at 30 dvh. Test a compact list showing message, source and time with remaining metadata in details. Users should reach a long message without horizontal scrolling and return to the same selection.
3. **P2 · Settings navigation.** The tab order in `pages/settings/settings-page.component.html` and arithmetic in the component can drift when capabilities change. Derive deep links and tabs from the same ordered list. Test every allowed combination, including development without credential administration.
4. **P3 · Motion and feedback.** Audit remaining progress animations, including the repository upload spinner. Keep progress text available when motion is reduced. Verify the existing failure toast and inline editor error do not cause duplicate screen-reader announcements.

## Verification and limits

The local production build completed with Angular warnings in the unchanged Handoffs and MLflow templates. The full Chrome Headless suite passed 781 tests. New coverage includes blocked writes, retry, cancelled discard, repeated saves, failed saves, stale log responses, error states, log selection and fractional limits. The reset test also checks cancellation.

Before release, exercise the acceptance checks against a disposable repository with read-only and writable roles. Verify Monaco focus and browser navigation in both entry points, mobile layout at 375 and 768 px, desktop at 1440 px, screen-reader announcements and reduced motion. Live cluster behavior, visual layout and assistive technology remain unverified. No changes were made to S3 Profiles or Publish Destinations.
