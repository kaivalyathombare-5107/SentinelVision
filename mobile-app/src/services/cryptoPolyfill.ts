import * as ExpoCrypto from "expo-crypto";

// @neon/auth initializes CURRENT_TAB_CLIENT_ID via crypto.randomUUID() at module load.
// Ensure it exists on React Native Hermes before @neon/auth is evaluated.
const g = globalThis as unknown as { crypto?: { randomUUID?: () => string } };
if (!g.crypto) {
  g.crypto = {};
}
if (typeof g.crypto.randomUUID !== "function") {
  g.crypto.randomUUID = () => ExpoCrypto.randomUUID();
}
