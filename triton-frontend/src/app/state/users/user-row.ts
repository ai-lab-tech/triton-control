import type { UserDTO } from "../../api/generated";
import type { UserRow } from "./users.reducer";

function normalizeRole(role: string | undefined): string {
  const value = (role ?? "").trim().toLowerCase();
  if (value === "admin") return "admin";
  if (value === "viewer") return "viewer";
  if (value === "member") return "member";
  if (value === "ml engineer" || value === "sre" || value === "user") return "member";
  return "viewer";
}

export function toUserRow(row: UserDTO): UserRow {
  return {
    id: row.id ?? 0,
    name: row.name ?? "",
    email: row.email ?? "",
    role: normalizeRole(row.role),
    isActive: row.is_active ?? false,
    accountStatus: (row.account_status ?? (row.is_active ? "active" : "inactive")) as
      "active" | "invitation_pending" | "approval_pending" | "inactive",
    auth: (row.auth_provider ?? "local") as "local" | "oidc",
    instances: row.assigned_instances ?? [],
  };
}
