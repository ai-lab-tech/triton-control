import {
  test,
  expect,
  type BrowserContext,
  type Page,
  type FrameLocator,
  type APIResponse,
} from "@playwright/test";
import { command, login, phase, prefix, s3, workspaceImage } from "./smoke-helpers";

test.describe.serial("engineering workspace", () => {
  let context: BrowserContext;
  let page: Page;
  let workbench: FrameLocator;
  let taskWorkspaceId: number | undefined;
  let buildTaskId: string;

  test.beforeAll(async ({ browser, baseURL }) => {
    test.setTimeout(600_000);
    context = await browser.newContext({
      baseURL,
      viewport: { width: 1600, height: 1100 },
      recordVideo: { dir: "test-results/code-server/videos" },
    });
    await login(context.request);
    page = await context.newPage();
    workbench = page.frameLocator('iframe[title="Workspace"]');
    const profiles = await jsonResponse(await context.request.get("/api/s3-profiles"));
    const profileId = profiles.find((profile: { name: string }) => profile.name === "Smoke S3").id;
    const users = await jsonResponse(await context.request.get("/api/auth/users"));
    const userId = users.find((user: { email: string }) => user.email === "plugins@example.com").id;
    const team = await jsonResponse(await context.request.put("/api/teams/engineering"));
    await jsonResponse(await context.request.put(`/api/teams/${team.id}/members/${userId}`));
    const artifact = (role: string) => ({
      profile_id: profileId,
      path: `build-${phase}-${role}.txt`,
    });
    for (const role of ["source", "dataset", "baseline"]) {
      s3("put", `${prefix}/${artifact(role).path}`, `Serving build smoke ${role}`);
    }
    const receipt = await jsonResponse(
      await context.request.post("/api/preparation/handoffs", {
        data: {
          origin: { installation_id: "plugin-smoke", record_id: `serving-build-${phase}` },
          revision: "1",
          title: "Serving build smoke",
          source: artifact("source"),
          dataset: artifact("dataset"),
          baseline: artifact("baseline"),
          expected_behavior: "Read task build history using managed workspace credentials.",
          acceptance_criteria: "accuracy >= 0.95",
        },
      }),
    );
    await jsonResponse(
      await context.request.post(`/api/preparation-tasks/${receipt.task.id}/claim`, {
        data: { expected_revision: receipt.task.revision },
      }),
    );
    const opened = await jsonResponse(
      await context.request.post(`/api/preparation/tasks/${receipt.task.id}/workspace`, {
        data: {
          workspace: {
            name: `build-smoke-${phase}`,
            image: workspaceImage,
            theme: "Default Dark+",
            // Omit storage_size so task inputs determine the required capacity.
            memory: "1Gi",
            cpu: "250m",
          },
        },
      }),
    );
    taskWorkspaceId = opened.workspace.id;
    buildTaskId = receipt.task.id;
    await expect
      .poll(
        async () => {
          const workspace = await jsonResponse(
            await context.request.get(`/api/development/${taskWorkspaceId}`),
          );
          return workspace.status;
        },
        { timeout: 480_000, intervals: [3000] },
      )
      .toBe("ready");
  });
  test.afterEach(async () => {
    const testInfo = test.info();
    if (testInfo.status !== testInfo.expectedStatus && page) {
      await testInfo.attach("workspace", {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    }
  });

  test.afterAll(async () => {
    if (context) {
      try {
        if (taskWorkspaceId !== undefined) {
          await jsonResponse(await context.request.delete(`/api/development/${taskWorkspaceId}`));
        }
      } finally {
        await context.close();
      }
    }
  });

  async function jsonResponse(response: APIResponse) {
    if (!response.ok())
      throw new Error(`Smoke setup failed: ${response.status()} ${await response.text()}`);
    return response.json();
  }

  test("task build history uses the managed workspace credential", async () => {
    await page.goto(`/workspaces?workspace=${taskWorkspaceId}`);
    await expect(workbench.locator(".monaco-workbench.vs-dark")).toBeVisible({ timeout: 90_000 });
    await expect(page.locator(".frame-loading")).toBeHidden();
    const notification = workbench.locator(".notifications-toasts");

    // Act
    await command(workbench, "Triton Control: Inspect serving builds");

    // Assert: the installed extension host authenticated against the real backend.
    await expect(notification).toContainText("No serving builds for this task yet.");
    await expect(workbench.locator(".quick-input-widget")).toBeHidden();
  });

  test("an assigned task can select a Dockerfile and cancel before submitting a build", async () => {
    // Arrange
    const options = await jsonResponse(
      await context.request.get(`/api/builds/options?task_id=${buildTaskId}`),
    );
    expect(options.local_archive).toBe(true);
    const picker = workbench
      .locator(".quick-input-widget")
      .filter({ hasText: "Select Dockerfile" });

    // Act
    await command(workbench, "Triton Control: Build serving image");
    await expect(picker).toBeVisible();
    await picker.locator("input:visible").press("Escape");

    // Assert
    await expect(picker).toBeHidden();
    expect(
      await jsonResponse(await context.request.get(`/api/builds?task_id=${buildTaskId}`)),
    ).toEqual([]);
  });
});
