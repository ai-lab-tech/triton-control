import type { InstanceResourceUsage } from "../../api/generated";
export interface PerformancePoint {
  timestamp: number;
  requests_per_second: number;
  error_percent?: number | null;
  p95_ms?: number | null;
}
export type InstanceAssignedUser = {
  name: string;
  role: string;
};

export type InstanceRepositoryModel = {
  name: string;
  version: string;
  state: string;
  reason: string;
};

export type Instance = {
  id: string;
  name: string;
  url: string;
  status: "healthy" | "warning" | "down";
  version: string;
  region: string;
  models: number;
  healthLive: boolean;
  healthReady: boolean;
  healthLastCheckedAt: string;
  healthError: string;
  tritonVerifySsl: boolean;
  tritonCaCertificate: string;
  metricsUrl: string;
  metricsLastCheckedAt: string;
  metricsError: string;
  preparationTaskId?: string;
  deploymentRuntime: string;
  deploymentNamespace: string;
  deploymentName: string;
  deploymentServiceName: string;
  deploymentSecretName: string;
  deploymentImage: string;
  deploymentRepository: string;
  deploymentBackend: string;
  deploymentLog: string;
  isSelfDeployed: boolean;
  podStatuses: string[];
  serverMetadata: Record<string, unknown> | null;
  qps: number;
  usage?: InstanceResourceUsage;
  performance?: PerformancePoint[];
  resourceMetrics?: { label: string; value: string; description: string; coverage?: string }[];
  assignedUsers: InstanceAssignedUser[];
  s3: {
    enabled: boolean;
    bucket: string;
    region: string;
    endpoint: string;
    prefix: string;
    accessKey: string;
    secretConfigured: boolean;
    useHttps: boolean;
    verifySsl: boolean;
    caCertificate: string;
  };
  modelFiles: { name: string; type: "folder" | "file"; level: number }[];
  repositoryModels: InstanceRepositoryModel[];
};
