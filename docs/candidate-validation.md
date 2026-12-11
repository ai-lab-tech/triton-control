# Validate and publish a model

1. **Data scientist** — Submit the model. If the task shows **Waiting for test data**, open the same handoff and choose **Add test data**. Save the test inputs, expected results and passing criterion.
2. **ML engineer** — Claim the task and open its workspace. Under **Conversion (writable)**, right-click the model folder and choose **Validate Model**. Follow the result under **Release status**. Run the test again if the model, test data or passing criterion changes.
3. **Publish** — After the test passes, choose a publish destination. Right-click the same folder and choose **Publish model**. The release link appears under **Release status**.

Admins can turn off **Validate model before publishing** under **Settings → Model preparation**. Engineering can then claim the task without test data and publish without a test. The progress display skips the test steps.

**Publish model** saves the selected folder, builds and pushes a missing serving image, runs any required validation and publishes to the task’s destination. If no destination is selected, choose one during publication. A failed build or test stops publication.
