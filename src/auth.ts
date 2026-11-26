import { createAuthClient } from "@neon/auth";
import { BetterAuthVanillaAdapter } from "@neon/auth/vanilla/adapters";

export interface EmailSignUpInput {
  name: string;
  email: string;
  password: string;
}

export interface EmailSignInInput {
  email: string;
  password: string;
}

export interface NeonAuthUser {
  id: string;
  email: string;
  name?: string | null;
  image?: string | null;
  emailVerified?: boolean;
  createdAt?: string | Date;
  updatedAt?: string | Date;
}

export interface NeonSessionSnapshot {
  user: NeonAuthUser;
  session: Record<string, unknown>;
  jwtToken: string | null;
}

function splitSetCookieHeader(header: string): string[] {
  // Split multiple Set-Cookie values while ignoring commas inside Expires=... dates
  return header.split(/,(?=\s*[^;=,\s]+=[^;]*)/g);
}

function extractSetCookies(headers: Headers): string[] {
  const maybeGetSetCookie = (headers as unknown as { getSetCookie?: () => string[] }).getSetCookie;
  if (typeof maybeGetSetCookie === "function") {
    return maybeGetSetCookie.call(headers);
  }
  const raw = headers.get("set-cookie");
  return raw ? splitSetCookieHeader(raw) : [];
}

function updateCookieJar(jar: Map<string, string>, headers: Headers): void {
  for (const entry of extractSetCookies(headers)) {
    const parts = entry.split(";").map((part) => part.trim());
    const nameValue = parts[0];
    if (!nameValue) continue;
    const eqIdx = nameValue.indexOf("=");
    if (eqIdx <= 0) continue;
    const name = nameValue.slice(0, eqIdx).trim();
    const value = nameValue.slice(eqIdx + 1).trim();
    const cleared = parts.some((p) => p.toLowerCase() === "max-age=0") || value === "";
    if (cleared) {
      jar.delete(name);
    } else {
      jar.set(name, value);
    }
  }
}

function formatCookieHeader(jar: Map<string, string>): string {
  return Array.from(jar.entries())
    .map(([name, value]) => `${name}=${value}`)
    .join("; ");
}

/**
 * Create a Managed Better Auth client via `@neon/auth`.
 * Uses browser cookies automatically on web and maintains an in-memory cookie
 * jar in Node.js / non-browser environments so `getSession()` reads back the
 * authenticated user from the Neon Auth server.
 */
export function createSentinelAuthClient(
  baseUrl = process.env.NEON_AUTH_BASE_URL,
  defaultOrigin = "http://localhost:8081",
) {
  if (!baseUrl) {
    throw new Error(
      "NEON_AUTH_BASE_URL is not set. Run `neon deploy` or load `.env.local` first.",
    );
  }

  const cookieJar = new Map<string, string>();
  const isBrowser = typeof document !== "undefined";
  let latestJwt: string | null = null;

  const client = createAuthClient(baseUrl, {
    adapter: BetterAuthVanillaAdapter({
      fetchOptions: {
        onRequest(ctx) {
          if (!isBrowser) {
            const headers = new Headers(ctx.headers);
            if (!headers.has("origin")) {
              headers.set("origin", defaultOrigin);
            }
            if (cookieJar.size > 0 && !headers.has("cookie")) {
              headers.set("cookie", formatCookieHeader(cookieJar));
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

  return {
    client,
    clearLocalCookies: () => {
      cookieJar.clear();
      latestJwt = null;
    },
    getLatestJwt: () => latestJwt,
  };
}

export async function signUpWithEmail(
  auth: ReturnType<typeof createSentinelAuthClient>,
  input: EmailSignUpInput,
) {
  const result = await auth.client.signUp.email({
    name: input.name.trim(),
    email: input.email.trim().toLowerCase(),
    password: input.password,
  });

  if (result.error) {
    throw new Error(result.error.message || "Email sign-up failed.");
  }
  return result.data;
}

export async function signInWithEmail(
  auth: ReturnType<typeof createSentinelAuthClient>,
  input: EmailSignInInput,
) {
  const result = await auth.client.signIn.email({
    email: input.email.trim().toLowerCase(),
    password: input.password,
  });

  if (result.error) {
    throw new Error(result.error.message || "Email sign-in failed.");
  }
  return result.data;
}

export async function readCurrentUser(
  auth: ReturnType<typeof createSentinelAuthClient>,
  forceServerFetch = true,
): Promise<NeonSessionSnapshot | null> {
  const result = await auth.client.getSession(
    forceServerFetch
      ? { fetchOptions: { headers: { "X-Force-Fetch": "true" } } }
      : undefined,
  );

  if (result.error) {
    throw new Error(result.error.message || "Failed to read current Neon Auth session.");
  }

  const session = result.data?.session as (Record<string, unknown> & { token?: string }) | undefined;
  const user = result.data?.user as NeonAuthUser | undefined;
  if (!session || !user) {
    return null;
  }

  let jwtToken = typeof session.token === "string" ? session.token : auth.getLatestJwt();
  if (!jwtToken) {
    const tokenRes = await auth.client.$fetch<{ token?: string }>("/token", {
      method: "GET",
    });
    jwtToken = tokenRes.data?.token ?? null;
  }

  return { user, session, jwtToken };
}

export async function signOutCurrentUser(
  auth: ReturnType<typeof createSentinelAuthClient>,
): Promise<void> {
  try {
    await auth.client.signOut();
  } finally {
    auth.clearLocalCookies();
  }
}
