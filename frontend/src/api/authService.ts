import { apiClient, setAccessToken } from "@/api/axios";
import type {
  AuthenticatedUser,
  LogoutResponse,
  OAuthLoginResponse,
  TokenResponse,
} from "@/types/api";

export const authService = {
  async getGitHubLoginUrl(redirectUri?: string): Promise<OAuthLoginResponse> {
    const { data } = await apiClient.get<OAuthLoginResponse>("/auth/github/login", {
      params: redirectUri ? { redirect_uri: redirectUri } : undefined,
    });
    return data;
  },

  async exchangeOAuthCode(code: string, state: string): Promise<TokenResponse> {
    const { data } = await apiClient.post<TokenResponse>("/auth/github/exchange", {
      code,
      state,
    });
    setAccessToken(data.access_token);
    return data;
  },

  async refreshSession(): Promise<TokenResponse> {
    const { data } = await apiClient.post<TokenResponse>("/auth/refresh");
    setAccessToken(data.access_token);
    return data;
  },

  async logout(): Promise<LogoutResponse> {
    try {
      const { data } = await apiClient.post<LogoutResponse>("/auth/logout");
      return data;
    } finally {
      setAccessToken(null);
    }
  },

  async getMe(): Promise<AuthenticatedUser> {
    const { data } = await apiClient.get<AuthenticatedUser>("/auth/me");
    return data;
  },
};
