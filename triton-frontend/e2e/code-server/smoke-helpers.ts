import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { expect, type APIRequestContext, type FrameLocator } from "@playwright/test";

export const phase = process.env.PLUGIN_SMOKE_PHASE || "baseline";
export const workspaceImage = "plugin-smoke-workspace:local";
export const prefix = "smoke";
const s3Script = resolve(__dirname, "s3.py");

export function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is required. Use e2e/code-server/run.sh.`);
  return value;
}

export function s3(operation: string, ...args: string[]): string {
  return execFileSync(
    process.env.PLUGIN_SMOKE_PYTHON || "python3",
    [s3Script, operation, ...args],
    {
      encoding: "utf8",
      stdio: "pipe",
      timeout: 30_000,
    },
  );
}

export function credentials() {
  return { email: "plugins@example.com", password: required("PLUGIN_SMOKE_PASSWORD") };
}
export async function login(request: APIRequestContext) {
  expect((await request.post("/api/auth/login", { data: credentials() })).ok()).toBeTruthy();
}

export async function command(workbench: FrameLocator, title: string): Promise<void> {
  // Workspace restoration can dismiss the palette during extension activation.
  // Retry opening the palette if it closes before the command can be clicked.
  const palette = workbench.locator(".quick-input-widget:visible");
  const choice = palette.getByRole("option").filter({ hasText: title }).first();
  await expect(async () => {
    await workbench.locator(".part.editor").click({ position: { x: 50, y: 100 } });
    await workbench.locator("body").press("F1");
    await palette.locator("input").fill(`>${title}`, { timeout: 2000 });
    await choice.click({ timeout: 2000 });
  }).toPass({ timeout: 30_000 });
}
