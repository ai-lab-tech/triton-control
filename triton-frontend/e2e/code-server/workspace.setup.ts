import { test, expect } from "@playwright/test";
import { credentials, login, prefix, required, workspaceImage } from "./smoke-helpers";

// Register and create the personal workspace first. Both workers can then wait
// for their own pods independently, without racing the one-workspace check.
test("bootstrap user, storage and personal workspace", async ({ request }) => {
  const bootstrap = await request.get("/api/auth/bootstrap-status");
  expect(bootstrap.ok()).toBeTruthy();
  if ((await bootstrap.json()).needs_setup) {
    expect(
      (await request.post("/api/auth/bootstrap/register", { data: credentials() })).ok(),
    ).toBeTruthy();
  }
  await login(request);
  const profiles = await request.get("/api/s3-profiles");
  expect(profiles.ok()).toBeTruthy();
  if (!(await profiles.json()).some((p: { name: string }) => p.name === "Smoke S3")) {
    const created = await request.post("/api/s3-profiles", {
      data: {
        name: "Smoke S3",
        endpoint: "http://seaweedfs:9000",
        bucket: "plugin-smoke",
        prefix,
        access_key: required("PLUGIN_SMOKE_S3_KEY"),
        secret_key: required("PLUGIN_SMOKE_S3_SECRET"),
        region: "us-east-1",
        force_path_style: true,
      },
    });
    expect(created.ok()).toBeTruthy();
  }
  const workspaces = await request.get("/api/development");
  expect(workspaces.ok()).toBeTruthy();
  const workspace = (await workspaces.json()).find(
    (item: { name: string }) => item.name === "plugin-smoke",
  );
  if (!workspace) {
    const response = await request.post("/api/development", {
      data: {
        name: "plugin-smoke",
        theme: "Default Dark+",
        image: workspaceImage,
        storage_size: "1Gi",
        memory: "1Gi",
        cpu: "250m",
        install_hf_builder: true,
      },
    });
    expect(response.ok(), await response.text()).toBeTruthy();
  }
});
