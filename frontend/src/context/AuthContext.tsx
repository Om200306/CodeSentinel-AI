import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { registerSessionExpiredHandler, setAccessToken, setAuthMethod } from "@/api/axios";
import { adminAuthService } from "@/api/adminAuthService";
import { authService } from "@/api/authService";
import type { AuthenticatedUser, UserRole } from "@/types/api";

interface AuthContextValue {
  user: AuthenticatedUser | null;
  loading: boolean;
  sessionExpired: boolean;
  clearSessionExpired: () => void;
  startGitHubLogin: () => Promise<void>;
  completeOAuthExchange: (code: string, state: string) => Promise<AuthenticatedUser>;
  loginWithPasskey: (challengeId: string, credential: unknown) => Promise<AuthenticatedUser>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  hasRole: (...roles: UserRole[]) => boolean;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthenticatedUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [sessionExpired, setSessionExpired] = useState(false);

  useEffect(() => {
    registerSessionExpiredHandler(() => {
      setUser(null);
      setAccessToken(null);
      setAuthMethod("github_oauth");
      setSessionExpired(true);
    });
    return () => {
      registerSessionExpiredHandler(null);
    };
  }, []);

  const refreshUser = useCallback(async () => {
    try {
      const me = await authService.getMe();
      setUser(me);
      setAuthMethod(me.auth_method === "passkey" ? "passkey" : "github_oauth");
      setSessionExpired(false);
    } catch {
      setUser(null);
    }
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    authService
      .getMe()
      .then((me) => {
        if (active) {
          setUser(me);
          setAuthMethod(me.auth_method === "passkey" ? "passkey" : "github_oauth");
          setSessionExpired(false);
        }
      })
      .catch(() => {
        if (active) {
          setUser(null);
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });

    return () => {
      active = false;
    };
  }, []);

  const startGitHubLogin = useCallback(async () => {
    const callbackUrl = `${window.location.origin}/auth/callback`;
    const { authorization_url } = await authService.getGitHubLoginUrl(callbackUrl);
    window.location.assign(authorization_url);
  }, []);

  const completeOAuthExchange = useCallback(async (code: string, state: string) => {
    const tokenRes = await authService.exchangeOAuthCode(code, state);
    setUser(tokenRes.user);
    setSessionExpired(false);
    return tokenRes.user;
  }, []);

  const loginWithPasskey = useCallback(async (challengeId: string, credential: unknown) => {
    const tokenRes = await adminAuthService.verifyLogin(challengeId, credential);
    setUser(tokenRes.user);
    setSessionExpired(false);
    return tokenRes.user;
  }, []);

  const logout = useCallback(async () => {
    try {
      if (user?.auth_method === "passkey") {
        await adminAuthService.logoutAdmin();
      } else {
        await authService.logout();
      }
    } finally {
      setUser(null);
      setSessionExpired(false);
    }
  }, [user?.auth_method]);

  const hasRole = useCallback(
    (...roles: UserRole[]) => {
      if (!user) return false;
      return roles.includes(user.role);
    },
    [user],
  );

  const clearSessionExpired = useCallback(() => {
    setSessionExpired(false);
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        sessionExpired,
        clearSessionExpired,
        startGitHubLogin,
        completeOAuthExchange,
        loginWithPasskey,
        logout,
        refreshUser,
        hasRole,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return ctx;
}

export function useOptionalAuth(): AuthContextValue | null {
  return useContext(AuthContext) ?? null;
}
