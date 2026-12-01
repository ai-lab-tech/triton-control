import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

const frontend = process.env.SMOKE_FRONTEND_URL ?? "http://127.0.0.1:4200";
const task = process.env.PUBLISH_TEST_TASK_ID;
const s3 = process.env.PUBLISH_TEST_S3_ENDPOINT;
const git = process.env.PUBLISH_TEST_GIT_REPOSITORY;
const ca = process.env.PUBLISH_TEST_CA_PEM;

test("configures private writers in Development and reuses a saved destination from Publish model", async ({
  page,
  request,
}) => {
  test.skip(
    !task || !s3 || !git,
    "Requires a disposable development installation, task and writable provider fixtures.",
  );
  // Arrange
  const name = "Browser publication " + randomUUID();
  const login = await request.post("/api/auth/login", {
    data: {
      email: process.env.SMOKE_ADMIN_EMAIL ?? "admin@example.com",
      password: process.env.SMOKE_ADMIN_PASSWORD ?? "ChangeMe123!",
    },
  });
  expect(login.ok()).toBeTruthy();
  const { access_token } = await login.json();
  await page.addInitScript(
    (token) => localStorage.setItem("triton_access_token", token),
    access_token,
  );
  await page.goto(frontend + "/settings");
  await page.getByRole("tab", { name: "Publish destinations" }).click();
  await expect(page.getByRole("tab", { name: "Release sources" })).toHaveCount(0);
  await page.getByRole("button", { name: "Add destination", exact: true }).click();
  await page.getByLabel("Destination name").fill(name);
  if (process.env.PUBLISH_TEST_TEAM)
    await page.getByLabel("Authorized team").selectOption({ label: process.env.PUBLISH_TEST_TEAM });

  // Act
  for (const kind of ["s3", "git"] as const) {
    await page.getByRole("button", { name: "Add writer connection", exact: true }).click();
    await page.getByLabel("Connection name").fill(name + " " + kind);
    await page
      .getByLabel("Provider", { exact: true })
      .selectOption(kind === "s3" ? "s3" : (process.env.PUBLISH_TEST_GIT_PROVIDER ?? "gitlab"));
    if (kind === "s3") {
      await page.getByLabel("S3 endpoint").fill(s3!);
      await page.getByLabel("Access key ID").fill(process.env.PUBLISH_TEST_S3_KEY!);
      await page.getByLabel("Secret access key").fill(process.env.PUBLISH_TEST_S3_SECRET!);
    } else {
      await page.getByLabel("HTTPS repository").fill(git!);
      await page.getByLabel("Repository access token").fill(process.env.PUBLISH_TEST_GIT_TOKEN!);
    }
    if (ca) {
      await page.getByText("Advanced connection settings", { exact: true }).click();
      await page.getByLabel("Private CA certificate").fill(ca);
    }
    await page.getByRole("button", { name: "Save connection", exact: true }).click();
    await expect(page.getByLabel("Connection name")).toHaveCount(0);
  }
  await page.getByLabel("Model bucket").fill(process.env.PUBLISH_TEST_S3_BUCKET ?? "models");
  await page.getByLabel("Model folder").fill("connection-tests");
  await page.getByRole("button", { name: "Test connection", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Write access verified" })).toBeVisible();
  await page.getByRole("button", { name: "Save destination", exact: true }).click();
  await expect(page.getByText("Destination saved.", { exact: true })).toBeVisible();
  await page.goto(frontend + "/preparation/tasks/" + task);
  await page.getByRole("button", { name: "Publish model", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Publish model" });
  await dialog.getByLabel("Publish destination", { exact: true }).selectOption({ label: name });
  await dialog.getByRole("button", { name: "Use destination and preview" }).click();

  // Assert
  await expect(dialog.getByText("Publish preview", { exact: true })).toBeVisible();
  await expect(dialog).toContainText("--model-control-mode=none");
  await expect(dialog).toContainText("--exit-on-error=true");
  await expect(dialog).toContainText("refs/heads/");
  await expect(dialog.getByText("Read binding", { exact: true })).toHaveCount(0);
  // Arrange a second destination inline, reusing the authorized S3 writer for metadata.
  await dialog.getByRole("button", { name: "Add destination" }).click();
  await dialog.getByLabel("Destination name").fill(name + " S3");
  await dialog
    .getByLabel("Model storage connection", { exact: true })
    .selectOption({ label: name + " s3" });
  await dialog.getByLabel("Model bucket").fill(process.env.PUBLISH_TEST_S3_BUCKET ?? "models");
  await dialog.getByLabel("Metadata folder").fill("connection-tests/metadata");
  // Act
  await dialog.getByRole("button", { name: "Save destination" }).click();
  await dialog.getByRole("button", { name: "Use destination and preview" }).click();
  // Assert
  await expect(dialog).toContainText("/connection-tests/metadata/target-");
  await expect(dialog).not.toContainText("refs/heads/");
});
