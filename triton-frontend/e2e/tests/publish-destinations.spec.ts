import { randomUUID } from "node:crypto";
import { expect, Page, test } from "@playwright/test";

const frontend = process.env.SMOKE_FRONTEND_URL ?? "http://127.0.0.1:4200";
const task = process.env.PUBLISH_TEST_TASK_ID;
const s3 = process.env.PUBLISH_TEST_S3_ENDPOINT;
const git = process.env.PUBLISH_TEST_GIT_REPOSITORY;
const ca = process.env.PUBLISH_TEST_CA_PEM;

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
  await page.addInitScript(
    (token) => localStorage.setItem("triton_access_token", token),
    access_token,
  );
});

async function addWriter(page: Page, name: string, kind: "s3" | "git") {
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
test("configures private writers in Settings and reuses the Git destination from a task", async ({
  page,
}) => {
  // Arrange
  const name = "Git publication " + randomUUID();
  await page.goto(frontend + "/settings");
  await page.getByRole("tab", { name: "Publish destinations" }).click();
  await expect(page.getByRole("tab", { name: "Release sources" })).toHaveCount(0);
  await page.getByRole("button", { name: "Add destination", exact: true }).click();
  await page.getByLabel("Destination name").fill(name);
  if (process.env.PUBLISH_TEST_TEAM)
    await page.getByLabel("Authorized team").selectOption({ label: process.env.PUBLISH_TEST_TEAM });

  // Act
  await addWriter(page, name, "s3");
  await addWriter(page, name, "git");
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
});

test("configures a private S3 destination inline and previews the versioned metadata path", async ({
  page,
}) => {
  // Arrange
  const name = "S3 publication " + randomUUID();
  await page.goto(frontend + "/preparation/tasks/" + task);
  await page.getByRole("button", { name: "Publish model", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Publish model" });
  // Act
  await dialog.getByRole("button", { name: "Add destination" }).click();
  await dialog.getByLabel("Destination name").fill(name);
  await addWriter(page, name, "s3");
  await dialog.getByLabel("Model bucket").fill(process.env.PUBLISH_TEST_S3_BUCKET ?? "models");
  await dialog.getByLabel("Metadata folder").fill("connection-tests/metadata");
  await dialog.getByRole("button", { name: "Save destination" }).click();
  await dialog.getByRole("button", { name: "Use destination and preview" }).click();
  await dialog.getByText("Writer connections", { exact: true }).click();
  await dialog
    .locator("details p")
    .filter({ hasText: name + " s3 · " + s3 })
    .getByRole("button", { name: "Rotate credentials" })
    .click();
  await dialog.getByLabel("Access key ID").fill(process.env.PUBLISH_TEST_S3_KEY!);
  await dialog.getByLabel("Secret access key").fill(process.env.PUBLISH_TEST_S3_SECRET!);
  await dialog.getByRole("button", { name: "Save connection", exact: true }).click();
  await dialog.getByRole("button", { name: "Edit destination" }).click();
  await dialog.getByLabel("Metadata folder").fill("connection-tests/rotated");
  await dialog.getByRole("button", { name: "Save destination", exact: true }).click();
  await dialog.getByRole("button", { name: "Use destination and preview" }).click();
  // Assert
  await expect(dialog).toContainText("/connection-tests/rotated/target-");
  await expect(dialog).not.toContainText("refs/heads/");
});
