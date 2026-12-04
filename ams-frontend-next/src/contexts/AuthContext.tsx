"use client";

import { createContext, useContext, useState, useEffect, useCallback, useRef, type ReactNode } from "react";
import { apiFetch, SESSION_EXPIRED_EVENT } from "@/lib/api";
import { handleSessionExpired } from "@/lib/sessionExpiry";
import { setApiCacheOwner } from "@/lib/apiCache";

export interface AuthUser {
  id: number;
  username: string;
  email: string;
  first_name: string;
  last_name: string;
  is_superuser: boolean;
  is_staff: boolean;
  permissions: string[];
  assigned_locations: number[];
  groups_display: string[];
  avatar_url?: string | null;
  ai_enabled?: boolean;
}

interface AuthContextValue {
  user: AuthUser | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  updateUser: (user: AuthUser) => void;
  can: (perm: string) => boolean;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const signedInRef = useRef(false);
  useEffect(() => {
    signedInRef.current = user !== null;
  }, [user]);

  // Check if already authenticated on mount
  useEffect(() => {
    apiFetch<AuthUser>("/auth/users/me/")
      .then(me => {
        setApiCacheOwner(me.id);
        setUser(me);
      })
      .catch(() => {
        setApiCacheOwner(null);
        setUser(null);
      })
      .finally(() => setIsLoading(false));
  }, []);

  // A refresh the server rejected means the session is over (audit M-17):
  // drop the user and go to the login page instead of leaving a dead dashboard.
  useEffect(() => {
    const onExpired = () => {
      if (!signedInRef.current) return; // e.g. the first visit to /login
      setApiCacheOwner(null);
      setUser(null);
      handleSessionExpired();
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, onExpired);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, onExpired);
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    await apiFetch("/auth/cookie/login/", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    // After login, fetch the current user
    const me = await apiFetch<AuthUser>("/auth/users/me/");
    setApiCacheOwner(me.id); // before any page reads the cache as this user
    setUser(me);
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiFetch("/auth/cookie/logout/", { method: "POST" });
    } finally {
      setApiCacheOwner(null);
      setUser(null);
    }
  }, []);

  const updateUser = useCallback((nextUser: AuthUser) => {
    setUser(nextUser);
  }, []);

  const can = useCallback(
    (perm: string) => {
      if (!user) return false;
      if (user.is_superuser) return true;
      return user.permissions.some(p => p === perm || p.endsWith(`.${perm}`));
    },
    [user],
  );

  return (
    <AuthContext.Provider value={{ user, isAuthenticated: !!user, isLoading, login, logout, updateUser, can }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
