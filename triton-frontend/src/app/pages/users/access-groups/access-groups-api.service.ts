import { inject, Injectable } from "@angular/core";
import { Observable } from "rxjs";
import { AccessGroupsService } from "../../../api/generated";
import type { AccessGroup, GroupAssignment, InstanceOption } from "./access-groups";

@Injectable({ providedIn: "root" })
export class AccessGroupsApiService {
  private readonly client = inject(AccessGroupsService);

  list(): Observable<AccessGroup[]> {
    return this.client.listGroupsApiAccessGroupsGet();
  }

  instances(includeServing = false): Observable<InstanceOption[]> {
    return this.client.listInstanceOptionsApiAccessGroupsInstanceOptionsGet(includeServing);
  }

  save(assignment: GroupAssignment, existing?: AccessGroup): Observable<AccessGroup> {
    return existing
      ? this.client.updateGroupApiAccessGroupsGroupIdPut(
          { ...assignment, revision: existing.revision },
          existing.id,
        )
      : this.client.createGroupApiAccessGroupsPost(assignment);
  }

  delete(group: AccessGroup): Observable<void> {
    return this.client.deleteGroupApiAccessGroupsGroupIdDelete(group.id, group.revision);
  }
}
