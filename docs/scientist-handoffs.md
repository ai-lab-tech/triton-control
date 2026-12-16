# Submit a model to engineering

## From a Triton instance

1. Open the instance and click **Prepare for production**.
2. Select your model and version. The form links a unique previous version automatically. If prompted, choose the previous handoff.
3. If the model was renamed or numbering restarted at 1, use **Link a previous version**. Select **Breaking API change** if existing apps need an update.

## Submit an unpacked Triton repository

1. Open **Engineering queue → Submit model**.
2. Choose **Triton repository folder** and your S3 profile.
3. Enter the folder relative to the profile prefix. For `projects/iris/classifier/config.pbtxt` with prefix `projects/`, enter `iris/`.

## Add test data now or later

- **Check automatically** if you know what to check. Provide test inputs and expected answers in the same order. Enter `95` to require 95% correct answers.
- **Ask an engineer to check** if several answers could be right. Provide the test inputs and optionally describe a good answer.

A word check accepts both “Paris” and “Not Paris”. Choose an engineer when meaning matters.

## Submit

Click **Submit to engineering**. Keep the S3 files available until engineering finishes. Track progress in the **Engineering queue**. [Production deployment](production-import.md) is a separate step.
