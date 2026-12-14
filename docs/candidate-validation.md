# Validate and publish a model

1. **Data scientist** — Submit the model. If evaluation inputs are missing, open the same handoff and choose **Add test data**. Save the test inputs, expected results and passing criterion.
2. **ML engineer** — Claim the task and open its workspace. Under **Conversion (writable)**, right-click the model folder and choose **Validate Model**. Follow the result under **Release status**. Run the test again if the model, test data or passing criterion changes.
3. **Publish** — Right-click the model folder and choose **Publish model**. Select the workspace image or a serving image built for this task. If a test is required, publication waits for that model and image to pass. Choose a destination if prompted. The release link appears under **Release status**.

Engineering can always start preparing a handoff without test data. Administrators set **Validation before publishing** under **Settings → Model preparation**. With **Optional**, the submitter chooses whether publication requires validation. When validation is not required, **Publish model** uploads the workspace folder directly to the selected publish destination and writes its release metadata. The progress display skips the test steps.

For open-ended answers, select **Have the ML engineer review the model answers** and supply the test inputs. After **Validate Model** runs, the assigned engineer reads the answers under **Release status** and chooses **Passed** or **Failed**.

For automatic comparison, supply two JSON files. For example, a model with input `X` and output `Y` can use `{"data":[{"X":[3]}]}` as input and `{"validation_data":[{"Y":[6]}]}` as the expected result. Use your model's tensor names. Each input has one expected result in the same order. For streaming responses, list output values in arrival order. For a stream of text fragments, you can supply the complete expected text as one string. `accuracy >= 0.95` requires at least 95% of the examples to match all expected output values.

For a text answer, use `{"validation_data":[{"text_output":{"contains":"Paris"}}]}` to check a case-sensitive substring in the complete response. For numeric predictions, use `{"validation_data":[{"Y":{"values":[6],"absoluteTolerance":0.1}}]}` to accept values from 5.9 to 6.1 inclusive. A substring check only tests for the specified text.

The standard test checks one model version per run. It requires the validation namespace and an approved profile with storage, runtime resources and supported hardware. Omit the profile's `evaluator` field to use the installed Perf Analyzer. For a custom SDK image, pin `perfAnalyzer.image` by digest.
