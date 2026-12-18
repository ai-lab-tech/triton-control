# Submit a model to engineering

## From a Triton instance

1. Open the instance and click **Prepare for production**.
2. Select your model and version. A single match is linked automatically, even for a correction to the same version. If several submissions match, choose the one you are updating.
3. If the model was renamed or numbering restarted at 1, check the link. Use **Link a previous version** or **Change previous version** to select the last submission. Select **Breaking API change** if existing apps need an update.

## Submit an unpacked Triton repository

1. Open **Engineering queue → Submit model**.
2. Keep the default **Triton repository folder** and choose your S3 profile.
3. Enter the folder relative to the profile prefix. For `projects/iris/classifier/config.pbtxt` with prefix `projects/`, enter `iris/`.
4. Check the detected model and version, then select **Submit**. Leave the title blank to use the model name.

For a folder with one model, Triton Control shows the highest numbered version and submits the whole folder. Keep the same model name and S3 location for updates. Adding `2/` after submitting `1/` automatically links version 2 to version 1. Adding `3/` continues the same history. No MLflow setup is needed.

If multiple older submissions match, Triton Control uses the most recent submission at the closest compatible version you can access.

## Add test data now or later

- **Check automatically** if you know what to check. Provide test inputs and expected answers in the same order. Enter `95` to require 95% correct answers.
- **Ask an engineer to check** if several answers could be right. Provide the test inputs and optionally describe a good answer.

On a new submission, select **Add test data** to enter test inputs. **Leave out test data** keeps your entries in the form and excludes them from this submission.

A word check accepts both “Paris” and “Not Paris”. Choose an engineer when meaning matters.

## Submit

Click **Submit to engineering**. Keep the S3 files available until engineering finishes. Track progress in the **Engineering queue**. [Production deployment](production-import.md) is a separate step.
