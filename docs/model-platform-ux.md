# Model platform UX review

The most costly ambiguity is the difference between a release that exists, a release assigned to a deployment and one ready to serve. A user deciding whether to rely on a model needs its name, version, validation evidence and serving state together. The original interface distributed those answers across infrastructure screens. The first changes keep the existing Angular Material shell and make those answers visible earlier.

This extends the [initial audit](ux-audit.md) on local branch `local/ui-ux-pro-max`. Priorities reflect the risk of a wrong model decision or a blocked task. They are not usage statistics.

## Workflow and navigation

| User question | Development installation | Production installation |
| --- | --- | --- |
| Where do I start? | Submit model for preparation, or open the engineering queue | Browse releases or import a published release |
| What can I trust? | Check the task's validation requirements, evidence and publication status | Compare versions, validation, compatibility and deployment readiness |
| Where is a model running? | Open Models and filter by model, version, instance or readiness | Find the release in Models, follow the endpoint and check its status |
| Can I use it? | Send inference to a ready version. Profiling is a separate performance check. | Check serving health and the endpoint details available to the current role |

Keep these paths separate. Direct Kubernetes deployment from an S3 repository is a development capability. Production imports register a release and may require independent approval before rollout. A successful image build alone establishes neither validation nor approval.

## Implemented findings

Paths below are relative to `triton-frontend/src/app`.

| Priority | Evidence and consequence | Change and verification |
| --- | --- | --- |
| P1 | In `pages/models/models.component.ts` the Live filter matched a digest even when deployment status was failed. Changing candidate selection at the same time could put an active release back in the approval queue. | Keep active ownership for ordering and review. Require Ready for Live and exclude unavailable status. A ready active target qualifies even when another target is degraded. Unit tests cover failed, degraded, stale and ready cases. |
| P1 | `state/dashboard` reset failures to loading values with empty alerts. A user could read an outage as an all-clear. | Separate loading, failure, empty and loaded states. Show unknown health with Retry and update the sidebar. A simulated HTTP 503 suppressed the all-clear. Retry restored the instance table. |
| P1 | In `pages/instances` a registered instance could be found by region but not by its model. Production catalog search ignored the versions listed in a release. | Search registered names and repository versions, preview matching names, search catalog versions and clear empty filters. Chromium found a synthetic instance by fraud_detector and its catalog release by fraud_detector v18. A repository entry alone does not establish readiness. |
| P1 | Inference reloaded the last response, latency and metrics from browser storage under the generic heading Response. An engineer could attribute them to an edited request. | Mark restored output with the model and version and explain how to rerun. Label subsequent output Last response. Protect persistence during target changes. Tested hydration and resubmission with mocked actions. |
| P1 | On Add Deployment a failed profile request became an empty dropdown. The disabled Deploy action hid the first failing requirement. | Separate loading, failure with Retry, empty with setup and refresh, and profile selection. Reuse one validation function for the disabled state and the next corrective action. Keep the form open during profile setup. Tested missing profiles and fractional memory. |
| P2 | Dashboard prioritized instance counts, URLs and an admin log shortcut. Development users had to find Engineering queue to submit a model. | Add capability-aware entry actions and display reported model names beside runtime state. Move logs below alerts. Keep URLs and creation dates on wider screens. |
| P2 | Release cards put models under Startup after image and bucket. Empty catalogs still showed three filters. | Promote version and validation, keep breaking changes visible and move infrastructure into Advanced details. Offer Import model to allowed roles on the page. Distinguish no access or releases from a filter with no matches. |
| P2 | At 375 px the dashboard overflowed by 299 px in development and 310 px in production. Resizing from desktop also left the navigation drawer covering content. | Constrain the grid, compact the stat cards, simplify narrow rows and keep desktop drawer state separate. The same fixtures now have zero page overflow. |

## Discovery and consistency follow-up

**Start with Models.** In development, choose Models in the Serving sidebar or Browse models on Dashboard. Search by model name, version or instance. For example, searching for `fraud_detector v18` produces one row per matching instance. Test inference opens the selected instance, model and version directly. No request runs until the user sends it. The production Models page still opens the release catalog.

[Desktop Models](assets/ux-review/models-desktop.png) · [Mobile Models](assets/ux-review/models-mobile.png) · [Instances](assets/ux-review/instances-mobile.png) · [Engineering queue](assets/ux-review/queue-mobile.png)

| Observed inconsistency | Implemented change |
| --- | --- |
| The development sidebar offered Instances without a model index. Two instances can report different states for the same version. | New paginated Models list shows instance, version, status and action together. Inference requires a known version, a ready or active model, a live and ready instance and interactive inference access. Unknown or unavailable entries lead to instance details. |
| Page titles, descriptions, action positions and gutters varied by feature. | Shared heading and action styles cover Dashboard, both Models views, Instances, Engineering queue, Add deployment, Create workspace, Settings, User management, Error logs and MLflow setup. The creation form now follows the shell gutters without changing the full-screen IDE. |
| Search used external labels on Instances, floating labels in the catalog and a very narrow field on mobile in the queue. | A common filter bar aligns search and status on both Models views and Instances. Queue search takes a full row on narrow screens. Empty queue results support clearing filters, and the empty active view explains how to start. |
| Instance cards repeated Unavailable for four metrics and used an ambiguous Details action. | Collapse missing measurements into one resource summary when no coverage is reported. Preserve partial readings and use View instance with its accessible name. |

**Scope.** The new development view uses the existing permitted instance list. The API defaults to 100 instances, so a notice appears at that limit. Refresh fetches a new snapshot. Repository state does not establish validation or release approval. A complete index for larger fleets requires backend pagination or model search.

## Next priorities

| Priority | Remaining issue | Recommended change and acceptance test |
| --- | --- | --- |
| P2 | Submit model shows the missing source profile notice below the folder and title fields. | Move prerequisites next to source selection. Test a new submitter with no profiles, a returning engineer and a viewer. |
| P2 | Preparation detail includes test data, attempts, build history, release progress and assignment actions. Its existing milestones and role checks are useful. A long history can separate a blocker from the person who can resolve it. | Test a persistent next-action summary using existing permissions and milestones. For missing inputs distinguish required validation from optional testing. Show who must act and keep attempts expandable. |
| P2 | Create Workspace defaults to image 26.06 while two selected tools recommend 26.10. On phones the long image field clips the tag. | Verify compatibility with maintained image builds before changing defaults. Show the selected tag and one contextual compatibility note. Test default and custom images with both tools enabled. |
| P2 | The serving phase describes a target. During a failed rollout an older revision may still answer requests. Saved inference results also lack run time and request provenance. | Show the last ready revision and requested revision separately when the backend can verify both. Display the result timestamp and whether the request changed. Test a failed upgrade with an older revision still serving. |
| P3 | Add Deployment still mixes image, model loading, storage and infrastructure. | Keep immutable storage warnings visible. Test a compact preflight summary with the selected repository, image and access mode. |

## Browser evidence and limits

Headless Chromium ran the compiled Angular frontend against synthetic HTTP responses. The test intercepted all requests and did not connect to a real cluster. Development screens covered Dashboard, Models, Instances, Engineering queue, Submit model, Add Deployment and Create Workspace. Production screens covered Dashboard and Models. The checks measured the page container at 375, 768 and 1440 CSS pixels. All 27 page-width checks showed zero page overflow. Individual controls may still truncate content. A mocked development viewer filtered five rows to three ready versions, opened the correct inference form and saw no submission action. The production policy blocked the development route. Settings, User management, Error logs and MLflow setup received shared styling but were outside the screenshot sweep.

[Mobile dashboard](assets/ux-review/dashboard.png) · [Production catalog with a failed rollout](assets/ux-review/catalog.png) · [Deployment without profiles](assets/ux-review/deployment.png)

The complete Angular suite passed 787 tests. Changed TypeScript and template lint checks and the application build passed. Existing compiler warnings remain in Handoffs and MLflow. Validation, publication, approval and inference were reviewed in code and component tests. Real workloads, user research, screen readers and a live end-to-end release remain unverified.
