# Validate and publish a model

1. **Data scientist** — Submit the model. If evaluation inputs are missing, open the same handoff and choose **Add test data**. Save the test inputs, expected results and passing criterion.
2. **ML engineer** — Claim the task and open its workspace. Under **Conversion (writable)**, right-click the model folder and choose **Validate Model**. Follow the result under **Release status**. If the model is already selected, choose **Validate model** there to run the test. Repeat after changing the model, test data or passing criterion.
3. **Publish** — Right-click the model folder and choose **Publish model**. Select the workspace image or a serving image built for this task. If a test is required, publication waits for that model and image to pass. Choose a destination if prompted. The release link appears under **Release status**.

Engineering can always start preparing a handoff without test data. Administrators set **Validation before publishing** under **Settings → Model preparation**. With **Optional**, the submitter chooses whether publication requires validation. When validation is not required, **Publish model** uploads the workspace folder directly to the selected publish destination and writes its release metadata. The progress display skips the test steps.

For open-ended answers, select **Have the ML engineer review the model answers** and supply the test inputs. After **Validate Model** runs, the assigned engineer reads the answers under **Release status** and chooses **Passed** or **Failed**.

For automatic comparison, supply two JSON files. For example, a model with input `X` and output `Y` can use `{"data":[{"X":[3]}]}` as input and `{"validation_data":[{"Y":[6]}]}` as the expected result. Use your model's tensor names. Each input has one expected result in the same order. For streaming responses, list output values in arrival order. For a stream of text fragments, you can supply the complete expected text as one string. `accuracy >= 0.95` requires at least 95% of the examples to match all expected output values.

For a text answer, use `{"validation_data":[{"text_output":{"contains":"Paris"}}]}` to check a case-sensitive substring in the complete response. For numeric predictions, use `{"validation_data":[{"Y":{"values":[6],"absoluteTolerance":0.1}}]}` to accept values from 5.9 to 6.1 inclusive. A substring check only tests for the specified text.

The standard test checks one model version per run. It requires the validation namespace and an approved profile with storage, runtime resources and supported hardware. Omit the profile's `evaluator` field to use the installed Perf Analyzer. For a custom SDK image, pin `perfAnalyzer.image` by digest.

## Direct S3 validation

The validation job checks the current S3 object versions, sizes and checksums, then starts Triton on the selected folder. It compares predictions only after the requested versions are ready. Keep the model prefix immutable throughout the run. If a file changed, select the updated folder and run **Validate model** again.

For administrators, the chart reuses the backend image for input checks. The `validation-defaults` ConfigMap in the validation namespace needs a read-only model connection in `storage`. Limit its `secret_name` to listing and reading the approved model files and their versions. Triton receives this credential. For handoffs, set `test_secret` to a separate read-only Secret for the dataset and expected outputs. Only the input check receives that credential. Both Secrets use `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.

When migrating an existing profile, replace its old `policy` field with the direct S3 settings above. Keep the existing evaluations and publish a new validation result for the selected folder. The task workspace needs no extra image or qualification record.
