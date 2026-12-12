# Pull requests

Always use `.github/pull_request_template.md` when creating or updating a pull
request in this repository. Read the current template, keep all headings and
checklist items in their original order, and replace the prompts with details
specific to the change. Preserve existing review context when editing a PR.
Check only items you have verified and explicitly identify missing evidence.

# Test conventions

- Structure every new or modified test using Arrange–Act–Assert (AAA).
- Mark the three phases with `# Arrange`, `# Act`, and `# Assert` in Python,
  or `// Arrange`, `// Act`, and `// Assert` in JavaScript and TypeScript.
- Put fixtures, stubs, inputs and cleanup registration in Arrange. Invoke the
  behavior in Act and check outcomes in Assert. Keep assertions out of setup
  callbacks.
- Split independent scenarios into separate tests. Parameterized cases should
  each follow AAA. Exception assertions may wrap the action when required by the
  test framework. Check relevant error details in Assert.
