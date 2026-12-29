import { HttpClient } from "@angular/common/http";
import { inject, Injectable } from "@angular/core";
import { BASE_PATH } from "../../../api/generated";

export interface ProductionAccess {
  groups: string[];
  profile_catalogs?: string[];
  endpoints: string[];
  direct_endpoints: string[];
  group_endpoints: Record<string, string[]>;
}

export interface GroupAssignment {
  name: string;
  use_case?: string | null;
  endpoints?: Record<string, "team">;
  user_ids: number[];
  instance_ids: number[];
  serving_ids?: string[];
}

export interface AccessGroup extends GroupAssignment {
  id: string;
  revision: number;
}

export type InstanceId = number | string;

export function assignedInstances(group: GroupAssignment): InstanceId[] {
  return [...group.instance_ids, ...(group.serving_ids ?? [])];
}

export interface InstanceOption {
  id: InstanceId;
  catalog?: string;
  name: string;
}

export function groupPermission(option: InstanceOption, catalog?: string | null) {
  if (typeof option.id === "number" || !catalog) return "View only";
  if (option.id.startsWith("rollout:")) return "Governed · view only";
  return option.catalog === catalog ? "Deploy, scale & stop" : "View only unless models are shared";
}

export function labelInstances(options: InstanceOption[]): InstanceOption[] {
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const { name } of options) {
    if (seen.has(name)) duplicates.add(name);
    seen.add(name);
  }
  return options.map(({ id, name, ...extra }) => {
    const source = typeof id === "number" ? "Registered server" : "Serving instance";
    return { ...extra, id, name: duplicates.has(name) ? name + " · " + source : name };
  });
}

@Injectable({ providedIn: "root" })
export class AccessGroupsApiService {
  private readonly http = inject(HttpClient);
  private readonly base = String(inject(BASE_PATH, { optional: true }) ?? "").replace(/\/$/, "");
  private readonly url = this.base + "/api/access-groups";

  list() {
    return this.http.get<AccessGroup[]>(this.url);
  }

  instances(includeServing = false) {
    return this.http.get<InstanceOption[]>(this.url + "/instance-options", {
      params: includeServing ? { include_serving: true } : {},
    });
  }

  save(assignment: GroupAssignment, existing?: AccessGroup) {
    return existing
      ? this.http.put<AccessGroup>(this.url + "/" + existing.id, {
          ...assignment,
          revision: existing.revision,
        })
      : this.http.post<AccessGroup>(this.url, assignment);
  }

  delete(group: AccessGroup) {
    return this.http.delete<void>(this.url + "/" + group.id, {
      params: { revision: group.revision },
    });
  }
}
