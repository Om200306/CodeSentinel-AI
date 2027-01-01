import axios, { AxiosError, type InternalAxiosRequestConfig } from "axios";

export const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

let inMemoryAccessToken: string | null = null;
let inMemoryAuthMethod: "github_oauth" | "passkey" = "github_oauth";
let refreshPromise: Promise<string | null> | null = null;
let sessionExpiredHandler: (() => void) | null = null;

export function setAccessToken(token: string | null): void {
  inMemoryAccessToken = token && token.trim() ? token.trim() : null;
}

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

export function setAuthMethod(method: "github_oauth" | "passkey"): void {
  inMemoryAuthMethod = method;
}

export function registerSessionExpiredHandler(handler: (() => void) | null): void {
  sessionExpiredHandler = handler;
}

export class ApiError extends Error {
  status: number | null;
  isNetworkError: boolean;

  constructor(message: string, status: number | null = null, isNetworkError = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.isNetworkError = isNetworkError;
  }
}

function extractFastApiErrorMessage(data: unknown, fallback: string): string {
  if (!data || typeof data !== "object") {
    return fallback;
  }

  const record = data as { detail?: unknown; message?: unknown };
  if (typeof record.detail === "string" && record.detail.trim()) {
    return record.detail;
  }
  if (Array.isArray(record.detail) && record.detail.length > 0) {
    const first = record.detail[0] as { msg?: unknown; loc?: unknown };
    if (first && typeof first.msg === "string") {
      return first.msg;
    }
  }
  if (typeof record.message === "string" && record.message.trim()) {
    return record.message;
  }
  return fallback;
}

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30_000,
  withCredentials: true,
  headers: {
    "Content-Type": "application/json",
  },
});

const AUTH_NO_REFRESH_PATHS = [
  "/auth/github/login",
  "/auth/github/exchange",
  "/auth/refresh",
  "/auth/logout",
  "/admin/auth/login/",
  "/admin/auth/refresh",
  "/admin/auth/logout",
  "/admin/auth/recovery/",
  "/admin/verification/preview",
  "/admin/verification/approve",
  "/admin/verification/reject",
  "/admin/passkeys/enrollment/bind",
  "/admin/passkeys/register/",
];

interface RetryableRequestConfig extends InternalAxiosRequestConfig {
  _retry?: boolean;
}

apiClient.interceptors.request.use((config) => {
  if (inMemoryAccessToken && !config.headers.Authorization) {
    config.headers.Authorization = `Bearer ${inMemoryAccessToken}`;
  }
  return config;
});

async function attemptSingleRefresh(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = apiClient
      .post<{ access_token: string }>(inMemoryAuthMethod === "passkey" ? "/admin/auth/refresh" : "/auth/refresh")
      .then((res) => {
        const nextToken = res.data?.access_token ?? null;
        setAccessToken(nextToken);
        return nextToken;
      })
      .catch(() => {
        setAccessToken(null);
        return null;
      })
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
}

apiClient.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    if (!error.response) {
      return Promise.reject(
        new ApiError(
          "Unable to reach the CodeSentinel backend API. Verify the server is running.",
          null,
          true,
        ),
      );
    }

    const status = error.response.status;
    const originalConfig = error.config as RetryableRequestConfig | undefined;
    const urlPath = originalConfig?.url ?? "";
    const skipRefresh = AUTH_NO_REFRESH_PATHS.some((p) => urlPath.includes(p));

    if (status === 401 && originalConfig && !originalConfig._retry && !skipRefresh) {
      originalConfig._retry = true;
      const newToken = await attemptSingleRefresh();
      if (newToken) {
        originalConfig.headers.Authorization = `Bearer ${newToken}`;
        return apiClient.request(originalConfig);
      }
      if (sessionExpiredHandler) {
        sessionExpiredHandler();
      }
    }

    const message = extractFastApiErrorMessage(
      error.response.data,
      error.message || `Request failed with status ${status}`,
    );
    return Promise.reject(new ApiError(message, status, false));
  },
);

export function getApiErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "An unexpected error occurred.";
}
