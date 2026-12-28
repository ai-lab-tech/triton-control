import { Overview, WorkspaceValidation, waitingForTestData } from "./preparation-api.service";

export function releaseProgress(
  item: Overview,
  state: WorkspaceValidation | null,
  selected: string,
  now: number,
) {
  const receipt = item.release_current === false ? null : item.published_release;
  const choice = state?.choices.find((option) => option.identity === selected);
  const attempt = state?.attempts.find((run) => run.id === choice?.passingAttempt);
  const envelope = attempt?.result["envelope"] as { validUntil?: string } | undefined;
  const passed = state
    ? !!choice?.passingAttempt && Date.parse(envelope?.validUntil ?? "") > now
    : item.last_test_state === "succeeded" && Date.parse(item.test_valid_until ?? "") > now;
  const skipped = receipt
    ? receipt.validation === "not_tested"
    : (state?.validationRequired ?? item.validation_required) === false;
  const together = (choice?.manifest.startup.models.length ?? 0) > 1;
  const handoff = !!item.source.handoff_id;
  const waiting =
    handoff &&
    !skipped &&
    item.task.state !== "cancelled" &&
    (item.handoff_inputs?.test_inputs_provided === false || waitingForTestData(item.task));
  const assigned = !!item.task.assignee_user_id;
  const model = item.candidates.length > 0;
  const destination = !!item.publish_destination;
  const run =
    choice && state?.attempts.find((row) => row.result["manifestDigest"] === choice.identity);
  const runState = state ? run?.state : item.last_test_state;
  const running = ["pending", "running"].includes(runState ?? "");
  const failed = runState === "failed";
  const awaitingReview = !!choice?.reviewAttempt || runState === "awaiting_review";
  const testStatus = awaitingReview
    ? "Awaiting review"
    : running
      ? "In progress"
      : failed
        ? "Failed"
        : runState === "succeeded" && !passed
          ? "Retest required"
          : runState === "cancelled"
            ? "Cancelled"
            : "Pending";
  const step = (label: string, done: boolean, status = "Pending") => ({
    label,
    done: !!receipt || done,
    status: receipt || done ? "Complete" : status,
  });
  const steps = [step("Model submitted", true)];
  if (handoff && !skipped) {
    const provided = item.handoff_inputs?.test_inputs_provided ?? !waiting;
    const done = provided && !waiting;
    steps.push({ label: "Test data", done, status: done ? "Inputs provided" : "Missing" });
  }
  steps.push(
    step("Engineering assignment", assigned),
    step(
      "Task workspace",
      item.workspace_state === "created",
      item.workspace_state === "deleted" ? "Deleted" : "Pending",
    ),
    step("Prepared model", model),
    step("Publish destination", destination),
  );
  if (!skipped) {
    const validation = step("Validation", passed, testStatus);
    if (passed) validation.status = "Passed";
    steps.push(validation);
  }
  steps.push(step("Publication", false));
  let next = "";
  if (!receipt) {
    if (item.task.state === "cancelled") next = "Task cancelled.";
    else if (
      !model &&
      !item.actions.open_workspace &&
      item.task.blocked_reasons.some((reason) => reason.startsWith("missing_input:"))
    )
      next = "Provide the missing inputs listed under Input readiness.";
    else if (item.task.blocked_reasons.includes("no_eligible_engineers"))
      next = "An administrator must assign an engineer to the team.";
    else if (!assigned)
      next = item.actions.claim
        ? "Assign this task to yourself to start."
        : "Waiting for an engineer to take this task.";
    else if (item.workspace_state === "deleted")
      next = item.actions.open_workspace
        ? "Open a new task workspace to continue."
        : "The assigned engineer can open a new task workspace.";
    else if (item.workspace_state === "not_created" && item.actions.open_workspace)
      next = "Open the task workspace to continue.";
    else if (!model && !item.actions.open_workspace && item.workspace_state === "not_created")
      next = "Waiting for the assigned engineer to open the workspace.";
    else if (!model && item.workspace_state === "created" && !item.actions.open_workspace)
      next = "The assigned engineer can continue in the task workspace.";
    else if (waiting) next = "Prepare the model in the task workspace while waiting for test data.";
    else if (!model)
      next = skipped
        ? "Right-click the model folder under Conversion and choose Publish model."
        : "Right-click the model folder under Conversion and choose Validate Model.";
    else if (!skipped && awaitingReview)
      next = choice?.canReview
        ? "Review the model answers below."
        : "Waiting for the assigned engineer to review the answers.";
    else if (!skipped && running && !passed) next = "Validation in progress.";
    else if (!skipped && failed && !passed)
      next = together
        ? "The models did not pass together. Check the results below before trying again."
        : "Validation failed. Review the result and run Validate Model again.";
    else if (!destination)
      next = item.actions.select_destination
        ? "Choose a publish destination."
        : "Waiting for a publish destination.";
    else if (state?.missing.length) next = state.missing.join(" ");
    else if (
      skipped &&
      state?.untestedChoices?.length === 1 &&
      (state.untestedChoices[0].models?.length ?? 0) > 1 &&
      item.actions.select_destination
    )
      next = "Ready to publish together.";
    else if (together && passed && item.actions.select_destination)
      next = "All models passed together.";
    else if (together && item.actions.submit_validation && !skipped)
      next = "Test all models on one instance.";
    else if (skipped || passed)
      next = item.actions.open_workspace
        ? "Choose Publish model in the task workspace."
        : "Ready for the engineer to publish.";
    else if (!state && item.actions.read_validation) next = "";
    else if (choice && item.actions.submit_validation)
      next = "Choose Validate model to run the test.";
    else next = "The assigned engineer validates the model in the task workspace.";
  }
  return {
    steps,
    passed,
    waiting,
    running,
    completed: steps.filter((step) => step.done).length,
    skipped,
    next,
  };
}
