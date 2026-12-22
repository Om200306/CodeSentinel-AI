import { apiClient } from "@/api/axios";
import type {
  PaginatedAuditLogsResponse,
  SecurityReadinessResponse,
} from "@/types/api";

export interface AuditLogFilters {
  action?: string;
  target_type?: string;
  organization_id?: number;
  repository_id?: number;
  limit?: number;
  offset?: number;
}

export const auditService = {
  async listAdminAuditLogs(
    filters: AuditLogFilters = {},
  ): Promise<PaginatedAuditLogsResponse> {
    const { data } = await apiClient.get<PaginatedAuditLogsResponse>("/admin/audit-logs", {
      params: filters,
    });
    return data;
  },

  async listOrganizationAuditLogs(
    orgId: number,
    filters: AuditLogFilters = {},
  ): Promise<PaginatedAuditLogsResponse> {
    const { data } = await apiClient.get<PaginatedAuditLogsResponse>(
      `/organizations/${orgId}/audit-logs`,
      { params: filters },
    );
    return data;
  },

  async listRepositoryAuditLogs(
    repoId: number,
    filters: AuditLogFilters = {},
  ): Promise<PaginatedAuditLogsResponse> {
    const { data } = await apiClient.get<PaginatedAuditLogsResponse>(
      `/repositories/${repoId}/audit-logs`,
      { params: filters },
    );
    return data;
  },

  async getSecurityReadiness(): Promise<SecurityReadinessResponse> {
    const { data } = await apiClient.get<SecurityReadinessResponse>(
      "/admin/security/readiness",
    );
    return data;
  },
};
