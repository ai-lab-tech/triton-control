import { HttpClient } from "@angular/common/http";
import { Injectable, inject } from "@angular/core";
import { BASE_PATH } from "../api/generated";

interface RegistryStatus {
  configured: boolean;
  registry_addresses?: string[] | null;
}

@Injectable({ providedIn: "root" })
export class RegistrySettingsService {
  private readonly http = inject(HttpClient);
  private readonly url =
    `${inject(BASE_PATH, { optional: true }) ?? ""}`.replace(/\/$/, "") + "/api/settings/registry";

  getStatus() {
    return this.http.get<RegistryStatus>(this.url);
  }

  checkImageAccess(image: string) {
    return this.http.get<"anonymous" | "credentials_required" | "unknown">(
      `${this.url}/image-access`,
      { params: { image } },
    );
  }

  update(dockerconfigjson: string) {
    return this.http.put<RegistryStatus>(this.url, { dockerconfigjson });
  }
  change(dockerconfigjson: string, address?: string) {
    return this.http.patch<RegistryStatus>(
      this.url,
      { dockerconfigjson },
      { params: address ? { address } : {} },
    );
  }
  test(address: string) {
    return this.http.post<"connected" | "reachable" | "denied" | "unknown">(
      this.url + "/test",
      null,
      { params: { address } },
    );
  }
}
