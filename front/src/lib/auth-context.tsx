// Auth context — JWT propio del FastAPI (correo y contraseña, Google y Facebook).

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  loginToBackend, refreshBackendToken, getMe, registerToBackend, getGoogleLoginUrl, getFacebookLoginUrl, exchangeGoogleTicket, linkOAuthAccount,
} from "./api/auth";
import { setApiToken, registerUnauthorizedHandler } from "./api/client";
import type { MeResponse } from "./types/api";

const JWT_KEY = "hilo_jwt";

// ── Types ─────────────────────────────────────────────────────────────────────

interface AuthContextType {
  backendJwt: string | null;
  me: MeResponse | null;
  isAuthenticated: boolean;
  initializing: boolean;
  workspaceId: string | null;
  role: string | null;
  /** Vuelve a pedir los datos de la sesión (p. ej. tras cambiar el nombre). */
  refreshMe: () => Promise<void>;
  login: (email: string, password: string) => Promise<void>;
  signup: (email: string, password: string) => Promise<'verify-email' | 'authenticated'>;
  register: (email: string, password: string, workspaceName: string) => Promise<void>;
  /** Va a Google: crea la cuenta o entra, y sincroniza el calendario en el mismo consentimiento. */
  signInWithGoogle: (intent: 'login' | 'signup') => Promise<void>;
  /** Va a Facebook: crea la cuenta o entra (el calendario se conecta después, en el onboarding). */
  signInWithFacebook: () => Promise<void>;
  /** Cambia el ticket que trae el regreso de Google o Facebook por la sesión. `isNew`: la cuenta se acaba de crear. */
  completeOAuthSignIn: (ticket: string) => Promise<{ isNew: boolean }>;
  /** Vincula Google (o Facebook) a la cuenta de correo existente escribiendo su contraseña, y abre la sesión. */
  completeOAuthLink: (ticket: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | null>(null);

/** Decodifica el payload de un JWT (sin verificar firma — solo lectura client-side). */
function decodeJwtPayload(token: string): Record<string, unknown> | null {
  try {
    const [, b64] = token.split(".");
    return JSON.parse(atob(b64.replace(/-/g, "+").replace(/_/g, "/")));
  } catch {
    return null;
  }
}

/** Retorna true si el token no ha expirado. */
function isTokenValid(token: string): boolean {
  const payload = decodeJwtPayload(token);
  if (!payload || typeof payload.exp !== "number") return false;
  return payload.exp * 1000 > Date.now();
}

// ── Provider ──────────────────────────────────────────────────────────────────

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [backendJwt, setBackendJwt] = useState<string | null>(null);
  const [me, setMe] = useState<MeResponse | null>(null);
  const [initializing, setInitializing] = useState(true);
  const loggingOutRef = useRef(false);

  const applyToken = useCallback((token: string | null) => {
    setApiToken(token);
    setBackendJwt(token);
    if (token) {
      localStorage.setItem(JWT_KEY, token);
    } else {
      localStorage.removeItem(JWT_KEY);
    }
  }, []);

  const clearAuth = useCallback(() => {
    applyToken(null);
    setMe(null);
  }, [applyToken]);

  const logout = useCallback(async () => {
    loggingOutRef.current = true;
    clearAuth();
    loggingOutRef.current = false;
    window.location.href = "/login";
  }, [clearAuth]);

  // Registrar handler de 401 al montar
  useEffect(() => {
    registerUnauthorizedHandler(() => {
      if (!loggingOutRef.current) {
        clearAuth();
        window.location.href = "/login";
      }
    });
  }, [clearAuth]);

  // Restaurar sesión desde localStorage al cargar
  useEffect(() => {
    let cancelled = false;

    async function init() {
      try {
        const stored = localStorage.getItem(JWT_KEY);
        if (!stored || !isTokenValid(stored)) {
          localStorage.removeItem(JWT_KEY);
          return;
        }
        setApiToken(stored);
        setBackendJwt(stored);

        // Intentar renovar el token si tiene < 2h de vida
        const payload = decodeJwtPayload(stored);
        const expiresIn = ((payload?.exp as number) || 0) * 1000 - Date.now();
        if (expiresIn < 2 * 60 * 60 * 1000) {
          try {
            const resp = await refreshBackendToken(stored);
            if (!cancelled) applyToken(resp.access_token);
          } catch { /* sigue con el token actual */ }
        }

        const meData = await getMe();
        if (!cancelled) setMe(meData);
      } catch {
        clearAuth();
      } finally {
        if (!cancelled) setInitializing(false);
      }
    }

    init();
    return () => { cancelled = true; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  /** Login explícito con email + password */
  const login = useCallback(async (email: string, password: string) => {
    const tokenResp = await loginToBackend(email, password);
    applyToken(tokenResp.access_token);
    const meData = await getMe();
    setMe(meData);
  }, [applyToken]);

  /** signup: en el nuevo sistema redirige al register completo */
  const signup = useCallback(async (email: string, password: string): Promise<'verify-email' | 'authenticated'> => {
    // No hay verify-email — el registro es inmediato via /auth/register
    // Esta función queda como stub; el flujo real usa register()
    return 'verify-email';
  }, []);

  /** Registro completo: crea usuario + workspace en el backend. */
  const register = useCallback(async (email: string, password: string, workspaceName: string): Promise<void> => {
    const slug = workspaceName
      .toLowerCase()
      .normalize("NFD").replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "") || "mi-negocio";

    const tokenResp = await registerToBackend(email, password, workspaceName, slug);
    applyToken(tokenResp.access_token);
    const meData = await getMe();
    setMe(meData);
  }, [applyToken]);

  const signInWithGoogle = useCallback(async (intent: 'login' | 'signup') => {
    const { url } = await getGoogleLoginUrl(intent);
    window.location.href = url;
  }, []);

  const refreshMe = useCallback(async () => { setMe(await getMe()); }, []);

  const completeOAuthSignIn = useCallback(async (ticket: string) => {
    const tokenResp = await exchangeGoogleTicket(ticket);
    applyToken(tokenResp.access_token);
    setMe(await getMe());
    return { isNew: !!tokenResp.is_new };
  }, [applyToken]);

  const completeOAuthLink = useCallback(async (ticket: string, password: string) => {
    const tokenResp = await linkOAuthAccount(ticket, password);
    applyToken(tokenResp.access_token);
    setMe(await getMe());
  }, [applyToken]);

  const signInWithFacebook = useCallback(async () => {
    const { url } = await getFacebookLoginUrl();
    window.location.href = url;
  }, []);

  const value = useMemo<AuthContextType>(() => ({
    backendJwt,
    me,
    isAuthenticated: !!backendJwt && !!me,
    initializing,
    workspaceId: me?.workspace_id ?? null,
    role: me?.role ?? null,
    login,
    signup,
    register,
    signInWithGoogle,
    signInWithFacebook,
    completeOAuthSignIn,
    completeOAuthLink,
    refreshMe,
    logout,
  }), [backendJwt, me, initializing, login, signup, register, signInWithGoogle, signInWithFacebook, completeOAuthSignIn, completeOAuthLink, refreshMe, logout]);

  if (initializing) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="h-6 w-6 rounded-full border-2 border-primary/30 border-t-primary animate-spin" />
      </div>
    );
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// ── Hook ──────────────────────────────────────────────────────────────────────

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
