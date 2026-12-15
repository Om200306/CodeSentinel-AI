import { apiClient } from "@/api/axios";
import type {
  ClearMemoryResponse,
  RepositoryMemorySettingsResponse,
  ReviewMemoryItem,
  ReviewMemoryListResponse,
} from "@/types/api";

export interface ListMemoriesParams {
  status?: string;
  category?: string;
  file_path?: string;
  limit?: number;
  offset?: number;
}

export const memoryService = {
  async listMemories(
    repositoryId: number,
    params: ListMemoriesParams = {},
  ): Promise<ReviewMemoryListResponse> {
    const query: Record<string, string | number> = {
      limit: params.limit ?? 20,
      offset: params.offset ?? 0,
    };
    if (params.status) query.status = params.status;
    if (params.category) query.category = params.category;
    if (params.file_path) query.file_path = params.file_path;

    const { data } = await apiClient.get<ReviewMemoryListResponse>(
      `/memory/${repositoryId}`,
      { params: query },
    );
    return data;
  },

  async updateSettings(
    repositoryId: number,
    memoryEnabled: boolean,
  ): Promise<RepositoryMemorySettingsResponse> {
    const { data } = await apiClient.patch<RepositoryMemorySettingsResponse>(
      `/memory/${repositoryId}/settings`,
      { memory_enabled: memoryEnabled },
    );
    return data;
  },

  async updateItemStatus(
    repositoryId: number,
    memoryId: number,
    status: "open" | "dismissed" | "accepted" | "addressed",
    resolutionNote?: string,
  ): Promise<ReviewMemoryItem> {
    const { data } = await apiClient.patch<ReviewMemoryItem>(
      `/memory/${repositoryId}/items/${memoryId}`,
      {
        status,
        ...(resolutionNote !== undefined ? { resolution_note: resolutionNote } : {}),
      },
    );
    return data;
  },

  async deleteItem(repositoryId: number, memoryId: number): Promise<void> {
    await apiClient.delete(`/memory/${repositoryId}/items/${memoryId}`);
  },

  async clearRepositoryMemory(
    repositoryId: number,
  ): Promise<ClearMemoryResponse> {
    const { data } = await apiClient.delete<ClearMemoryResponse>(
      `/memory/${repositoryId}`,
    );
    return data;
  },
};
