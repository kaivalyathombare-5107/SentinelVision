import "./cryptoPolyfill";
import { createAuthClient, type ReactBetterAuthClient } from "@neon/auth";
import { BetterAuthReactAdapter } from "@neon/auth/react/adapters";

export interface NeonEmailSignUpParams {
  authUrl: string;
  name: string;
  email: string;
  password: string;
}

export interface NeonEmailSignInParams {
  authUrl: string;
  email: string;
  password: string;
}

export interface NeonCurrentUserResult {
  id: string;
  email: string;
  name?: string | null;
  jwtToken: string;
}

interface ManagedClientEntry {
  client: ReactBetterAuthClient;
  clearCookies: () => void;
  getLatestJwt: () => string | null;
}

const clientsByUrl = new Map<string, ManagedClientEntry>();

function splitSetCookieHeader(header: string): string[] {
  return header.split(/,(?=\s*[^;=,\s]+=[^;]*)/g);
}

function updateCookieJar(jar: Map<string, string>, headers: Headers): void {
  const maybeGetSetCookie = (headers as unknown as { getSetCookie?: () => string[] }).getSetCookie;
  const entries =
    typeof maybeGetSetCookie === "function"
      ? maybeGetSetCookie.call(headers)
      : (() => {
          const raw = headers.get("set-cookie");
          return raw ? splitSetCookieHeader(raw) : [];
        })();

  for (const entry of entries) {
    const parts = entry.split(";").map((part) => part.trim());
    const nameValue = parts[0];
    if (!nameValue) continue;
    const eqIdx = nameValue.indexOf("=");
    if (eqIdx <= 0) continue;
    const name = nameValue.slice(0, eqIdx).trim();
    const value = nameValue.slice(eqIdx + 1).trim();
    const cleared = parts.some((p) => p.toLowerCase() === "max-age=0") || value === "";
    if (cleared) jar.delete(name);
    else jar.set(name, value);
  }
}

export function getNeonAuthClient(authUrl: string): ManagedClientEntry {
  const normalizedUrl = authUrl.trim().replace(/\/+$/, "");
  if (!normalizedUrl) {
    throw new Error("Neon Auth URL is not configured.");
  }
  const existing = clientsByUrl.get(normalizedUrl);
  if (existing) return existing;

  const cookieJar = new Map<string, string>();
  const isBrowser = typeof document !== "undefined";
  let latestJwt: string | null = null;

  const client = createAuthClient(normalizedUrl, {
    adapter: BetterAuthReactAdapter({
      fetchOptions: {
        onRequest(ctx) {
          if (!isBrowser) {
            const headers = new Headers(ctx.headers);
            if (!headers.has("origin")) {
              headers.set("origin", "http://localhost:8081");
            }
            if (cookieJar.size > 0 && !headers.has("cookie")) {
              headers.set(
                "cookie",
                Array.from(cookieJar.entries())
                  .map(([k, v]) => `${k}=${v}`)
                  .join("; "),
              );
            }
            ctx.headers = headers;
          }
        },
        onSuccess(ctx) {
          if (!isBrowser && ctx.response?.headers) {
            updateCookieJar(cookieJar, ctx.response.headers);
          }
          const jwt = ctx.response?.headers?.get("set-auth-jwt");
          if (jwt) {
            latestJwt = jwt;
          }
        },
      },
    }),
  });

  const entry: ManagedClientEntry = {
    client,
    clearCookies: () => {
      cookieJar.clear();
      latestJwt = null;
    },
    getLatestJwt: () => latestJwt,
  };
  clientsByUrl.set(normalizedUrl, entry);
  return entry;
}

export async function readCurrentNeonUser(authUrl: string): Promise<NeonCurrentUserResult> {
  const entry = getNeonAuthClient(authUrl);
  const sessionRes = await entry.client.getSession({
    fetchOptions: { headers: { "X-Force-Fetch": "true" } },
  });
  if (sessionRes.error) {
    throw new Error(sessionRes.error.message || "Could not read Neon Auth session.");
  }

  const sessionData = sessionRes.data as
    | { user?: { id?: string; email?: string; name?: string | null }; session?: { token?: string } }
    | null
    | undefined;
  const user = sessionData?.user;
  const session = sessionData?.session;
  if (!user?.id || !user.email || !session) {
    throw new Error("No active Neon Auth session found.");
  }

  let jwtToken = typeof session.token === "string" ? session.token : entry.getLatestJwt();
  if (!jwtToken) {
    const tokenRes = await entry.client.$fetch<{ token?: string }>("/token", { method: "GET" });
    jwtToken = tokenRes.data?.token ?? null;
  }
  if (!jwtToken) {
    throw new Error("Neon Auth session did not issue a JWT token.");
  }

  return {
    id: user.id,
    email: user.email,
    name: user.name ?? null,
    jwtToken,
  };
}

export async function signUpWithNeonEmail(
  params: NeonEmailSignUpParams,
): Promise<NeonCurrentUserResult> {
  const entry = getNeonAuthClient(params.authUrl);
  const res = await entry.client.signUp.email({
    name: params.name.trim(),
    email: params.email.trim().toLowerCase(),
    password: params.password,
  });
  if (res.error) {
    throw new Error(res.error.message || "Email sign-up failed.");
  }
  return readCurrentNeonUser(params.authUrl);
}

export async function signInWithNeonEmail(
  params: NeonEmailSignInParams,
): Promise<NeonCurrentUserResult> {
  const entry = getNeonAuthClient(params.authUrl);
  const res = await entry.client.signIn.email({
    email: params.email.trim().toLowerCase(),
    password: params.password,
  });
  if (res.error) {
    throw new Error(res.error.message || "Email sign-in failed.");
  }
  return readCurrentNeonUser(params.authUrl);
}

export async function signOutAllNeonSessions(): Promise<void> {
  for (const entry of clientsByUrl.values()) {
    try {
      await entry.client.signOut();
    } catch {
      // ignore offline sign-out errors
    } finally {
      entry.clearCookies();
    }
  }
}
