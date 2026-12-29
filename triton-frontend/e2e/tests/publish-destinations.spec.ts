import { randomUUID } from "node:crypto";
import { expect, Page, test } from "@playwright/test";

const frontend = process.env.SMOKE_FRONTEND_URL ?? "http://127.0.0.1:4200";
const task = process.env.PUBLISH_TEST_TASK_ID;
const s3 = process.env.PUBLISH_TEST_S3_ENDPOINT;
const git = process.env.PUBLISH_TEST_GIT_REPOSITORY;
const ca = process.env.PUBLISH_TEST_CA_PEM;

function s3ProfileName() {
  return "Publication " + test.info().testId + "-" + test.info().retry;
}

test.beforeEach(async ({ page, request }) => {
  test.skip(
    !task || !s3 || !git,
    "Requires a disposable development installation, task and writable provider fixtures.",
  );
  // Arrange
  const login = await request.post("/api/auth/login", {
    data: {
      email: process.env.SMOKE_ADMIN_EMAIL ?? "admin@example.com",
      password: process.env.SMOKE_ADMIN_PASSWORD ?? "ChangeMe123!",
    },
  });
  expect(login.ok()).toBeTruthy();
  const { access_token } = await login.json();
  const profile = await request.post("/api/s3-profiles", {
    headers: { Authorization: "Bearer " + access_token },
    data: {
      name: s3ProfileName(),
      publication_only: true,
      endpoint: s3,
      bucket: process.env.PUBLISH_TEST_S3_BUCKET ?? "models",
      prefix: "connection-tests",
      ca_certificate: ca ?? "",
      access_key: process.env.PUBLISH_TEST_S3_KEY,
      secret_key: process.env.PUBLISH_TEST_S3_SECRET,
    },
  });
  expect(profile.ok()).toBeTruthy();
  await page.addInitScript(
    (token) => localStorage.setItem("triton_access_token", token),
    access_token,
  );
});

async function selectProfile(page: Page) {
  const name = s3ProfileName();
  await page
    .getByLabel("Publishing S3 profile", { exact: true })
    .selectOption({ label: name + " · " + (process.env.PUBLISH_TEST_S3_BUCKET ?? "models") });
  await expect(page.getByText("Add S3 connection…")).toHaveCount(0);
}
for (const provider of ["GitHub", "GitLab"]) {
  test(`saves a ${provider} repository with its destination and previews it from a task`, async ({
    page,
  }) => {
    // Arrange
    const name = "Git publication " + randomUUID();
    const profileName = provider + " " + randomUUID();
    await page.goto(frontend + "/git-profiles");
    await page.getByRole("button", { name: "New profile" }).click();
    await page.getByLabel("Profile name").fill(profileName);
    await page.getByRole("combobox", { name: "Provider" }).click();
    await page.getByRole("option", { name: provider }).click();
    await page.getByLabel("Repository URL").fill(git!);
    await page.getByLabel("Repository access token").fill(process.env.PUBLISH_TEST_GIT_TOKEN!);
    if (ca) {
      await page.getByText("Private CA certificate", { exact: true }).click();
      await page.getByLabel("Certificate (PEM)").fill(ca);
    }
    await page.getByRole("button", { name: "Save profile" }).click();
    await expect(page.getByRole("heading", { name: profileName })).toBeVisible();
    await page.goto(frontend + "/connections/destinations");
    await expect(page.getByRole("tab", { name: /^(Model|Release) sources$/ })).toHaveCount(0);
    await page.getByRole("button", { name: "Add destination", exact: true }).click();
    await page.getByLabel("Destination name").fill(name);
    const teams = page.getByRole("combobox", { name: "Team", exact: true });
    if (process.env.PUBLISH_TEST_TEAM && (await teams.count())) {
      await teams.selectOption({ label: process.env.PUBLISH_TEST_TEAM });
    } else if (process.env.PUBLISH_TEST_TEAM) {
      await expect(page.locator(".fixed-team dd")).toHaveText(process.env.PUBLISH_TEST_TEAM);
    }

    // Act
    const next = page.getByRole("button", { name: "Next", exact: true });
    await next.click();
    await selectProfile(page);
    await next.click();
    await page
      .getByLabel("Deployment configuration")
      .selectOption({ label: profileName + " · " + provider });
    await expect(page.locator('#publication-branches option[value="trunk"]')).toHaveCount(1);
    await page.getByLabel("Publication branch").fill("trunk");
    await expect(page.getByLabel("Repository access token")).toHaveCount(0);
    await next.click();
    await page.getByRole("button", { name: "Test connection", exact: true }).click();
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "Temporary model storage and Git branch checks passed" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Save destination", exact: true }).click();
    await expect(page.getByText("Destination saved.", { exact: true })).toBeVisible();
    await page.goto(frontend + "/git-profiles");
    await page.getByRole("button", { name: new RegExp("^" + profileName) }).click();
    await expect(page.getByRole("button", { name: new RegExp("^" + profileName) })).toContainText(
      "Publish destination",
    );
    await expect(page.getByRole("region", { name: "Git profile details" })).toContainText(name);
    await page.goto(frontend + "/s3-profiles");
    await page.getByRole("tab", { name: /Publishing/ }).click();
    const s3Profile = page.locator(".profile-entry").filter({ hasText: s3ProfileName() });
    await expect(s3Profile).toBeVisible();
    await s3Profile.click();
    await expect(page.locator(".profile-usage")).toContainText(name);
    await page.goto(frontend + "/preparation/tasks/" + task);
    await page.getByRole("button", { name: /^(Choose|Change) publish destination$/ }).click();
    const dialog = page.getByRole("dialog", { name: "Choose publish destination" });
    await dialog.getByRole("button", { name: "Use " + name, exact: true }).click();

    // Assert
    await expect(
      dialog.getByRole("heading", { name: "Where your model will be published" }),
    ).toBeVisible();
    await dialog.getByText("Triton startup options", { exact: true }).click();
    await expect(
      dialog
        .locator("details")
        .filter({ has: page.getByText("Triton startup options", { exact: true }) })
        .locator("code"),
    ).toHaveText("--repository-poll-secs=0 --strict-readiness=true --exit-on-error=true");
    await expect(dialog).toContainText("Git branch");
    await expect(dialog.getByText("Read binding", { exact: true })).toHaveCount(0);
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    await expect(page.getByText("Publish destination: " + name, { exact: true })).toBeVisible();
    await expect(page.locator(".assignment").getByText(name, { exact: true })).toBeVisible();
    await page.reload();
    await expect(page.locator(".assignment").getByText(name, { exact: true })).toBeVisible();
    await expect(page.getByText("Publish destination: " + name, { exact: true })).toBeVisible();
  });
}

test("configures a private S3 destination in the task dialog and previews the versioned metadata path", async ({
  page,
}) => {
  // Arrange
  const name = "S3 publication " + randomUUID();
  await page.goto(frontend + "/preparation/tasks/" + task);
  await page.getByRole("button", { name: /^(Choose|Change) publish destination$/ }).click();
  const dialog = page.getByRole("dialog", { name: "Choose publish destination" });
  // Act
  await dialog.getByRole("button", { name: "Add destination" }).click();
  await dialog.getByLabel("Destination name").fill(name);
  const next = dialog.getByRole("button", { name: "Next", exact: true });
  await next.click();
  await selectProfile(page);
  await next.click();
  await dialog.getByText("Storage folders", { exact: true }).click();
  await dialog.getByLabel("Metadata folder").fill("connection-tests/metadata");
  await next.click();
  await dialog.getByRole("button", { name: "Save destination" }).click();
  await dialog.getByRole("button", { name: "Use " + name, exact: true }).click();
  await dialog
    .getByRole("listitem")
    .filter({ hasText: name })
    .getByRole("button", { name: "Edit destination" })
    .click();
  await dialog.getByText("Storage folders", { exact: true }).click();
  await dialog.getByLabel("Metadata folder").fill("connection-tests/rotated");
  await dialog.getByRole("button", { name: "Save destination", exact: true }).click();
  await dialog.getByRole("button", { name: "Use " + name, exact: true }).click();
  // Assert
  await expect(dialog).toContainText("/connection-tests/rotated/target-");
  await expect(dialog).not.toContainText("refs/heads/");
});

test("keeps a workspace source error visible when choosing a publish destination", async ({
  page,
}) => {
  // Arrange
  await page.route("**/api/preparation-tasks/*/overview", async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    overview.actions.open_workspace = true;
    await route.fulfill({ response, json: overview });
  });
  await page.route("**/workspace-sizing", (route) =>
    route.fulfill({ status: 403, json: { detail: "Source profile is unavailable" } }),
  );
  await page.goto(frontend + "/preparation/tasks/" + task);

  // Act
  await page.getByRole("button", { name: "Open task workspace" }).click();
  const assignment = page.locator("section.assignment");
  await expect(assignment.getByRole("alert")).toContainText("S3 profile");
  await page.getByRole("button", { name: /^(Choose|Change) publish destination$/ }).click();

  // Assert
  const dialog = page.getByRole("dialog", { name: "Choose publish destination" });
  await expect(dialog.getByRole("alert")).toContainText("Couldn’t open the task workspace");
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(assignment.getByRole("alert")).toBeVisible();
});
