import { randomBytes } from "node:crypto";
import {
  createSentinelAuthClient,
  readCurrentUser,
  signInWithEmail,
  signOutCurrentUser,
  signUpWithEmail,
} from "./auth.ts";

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) {
    throw new Error(`Assertion failed: ${message}`);
  }
}

async function main(): Promise<void> {
  const auth = createSentinelAuthClient();

  const suffix = `${Date.now()}-${randomBytes(3).toString("hex")}`;
  const testEmail = `sv-test-${suffix}@example.com`;
  const testName = `Sentinel Test ${suffix.slice(-6)}`;
  const testPassword = `Sv!${randomBytes(12).toString("base64url")}9A`;

  console.log(`1. Signing up test user via @neon/auth (${testEmail})...`);
  const signUpData = await signUpWithEmail(auth, {
    name: testName,
    email: testEmail,
    password: testPassword,
  });
  assert(signUpData?.user?.id, "signUp.email did not return a created user.");
  console.log("   Created user:", {
    id: signUpData.user.id,
    email: signUpData.user.email,
    name: signUpData.user.name,
  });

  console.log("2. Reading current user back from Neon Auth (forced server getSession)...");
  const sessionAfterSignUp = await readCurrentUser(auth, true);
  assert(sessionAfterSignUp?.user, "Expected active user session after sign-up.");
  assert(
    sessionAfterSignUp.user.email === testEmail,
    `Email mismatch: expected ${testEmail}, got ${sessionAfterSignUp.user.email}`,
  );
  console.log("   Read back current user:", {
    id: sessionAfterSignUp.user.id,
    email: sessionAfterSignUp.user.email,
    name: sessionAfterSignUp.user.name,
    emailVerified: sessionAfterSignUp.user.emailVerified,
    hasJwt: Boolean(sessionAfterSignUp.jwtToken),
  });

  console.log("3. Signing out and confirming session is cleared...");
  await signOutCurrentUser(auth);
  const sessionAfterSignOut = await readCurrentUser(auth, true);
  assert(sessionAfterSignOut === null, "Expected null session after sign-out.");
  console.log("   Session cleared on server.");

  console.log("4. Signing back in with email & password and reading current user...");
  await signInWithEmail(auth, { email: testEmail, password: testPassword });
  const sessionAfterSignIn = await readCurrentUser(auth, true);
  assert(
    sessionAfterSignIn?.user?.id === signUpData.user.id,
    "Signed-in user ID did not match signed-up user ID.",
  );
  console.log("   Verified signed-in current user:", {
    id: sessionAfterSignIn.user.id,
    email: sessionAfterSignIn.user.email,
    name: sessionAfterSignIn.user.name,
    hasJwt: Boolean(sessionAfterSignIn.jwtToken),
  });

  console.log("PASS: Neon Managed Better Auth email sign-up and getSession verified end-to-end.");
}

main().catch((err) => {
  console.error("FAIL:", err instanceof Error ? err.message : String(err));
  process.exit(1);
});
