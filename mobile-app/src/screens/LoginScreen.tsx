import React, { useEffect, useState } from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import * as WebBrowser from "expo-web-browser";
import * as Google from "expo-auth-session/providers/google";
import { SurveillanceAPI } from "../services/api";
import { AuthConfig } from "../types";

declare const process: { env?: Record<string, string | undefined> } | undefined;

WebBrowser.maybeCompleteAuthSession();

interface GoogleBtnProps {
  webClientId?: string;
  androidClientId?: string;
  iosClientId?: string;
  disabled: boolean;
  onIdToken: (token: string) => Promise<void>;
  onError: (msg: string) => void;
}

const GoogleSignInButton: React.FC<GoogleBtnProps> = ({
  webClientId,
  androidClientId,
  iosClientId,
  disabled,
  onIdToken,
  onError,
}) => {
  const [request, response, promptAsync] = Google.useIdTokenAuthRequest({
    webClientId: webClientId || undefined,
    androidClientId: androidClientId || undefined,
    iosClientId: iosClientId || undefined,
    selectAccount: true,
  });

  useEffect(() => {
    if (!response) return;
    if (response.type === "success") {
      const idToken = response.params?.id_token;
      if (idToken) {
        onIdToken(idToken).catch((err: any) =>
          onError(err?.message ?? "Google verification failed.")
        );
      } else {
        onError("Google Sign-In did not return an ID token.");
      }
    } else if (response.type === "error") {
      onError(response.error?.description || "Google Sign-In was interrupted.");
    }
  }, [response]);

  return (
    <TouchableOpacity
      style={[styles.googleBtn, (!request || disabled) && styles.btnDisabled]}
      onPress={() => promptAsync()}
      disabled={!request || disabled}
      activeOpacity={0.85}
    >
      <Text style={styles.googleLogo}>G</Text>
      <Text style={styles.googleBtnText}>Continue with Google</Text>
    </TouchableOpacity>
  );
};

interface Props {
  serverUrl: string;
  onLogin: (username: string, password: string) => Promise<void>;
  onGoogleLogin: (idToken: string) => Promise<void>;
  onNeonEmailSignUp: (neonAuthUrl: string, name: string, email: string, password: string) => Promise<void>;
  onNeonEmailSignIn: (neonAuthUrl: string, email: string, password: string) => Promise<void>;
  onUpdateServerUrl: (url: string) => void;
}

export const LoginScreen: React.FC<Props> = ({
  serverUrl,
  onLogin,
  onGoogleLogin,
  onNeonEmailSignUp,
  onNeonEmailSignIn,
  onUpdateServerUrl,
}) => {
  const [urlInput, setUrlInput] = useState(serverUrl);
  const [authMode, setAuthMode] = useState<"signup" | "signin">("signup");
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [emailPassword, setEmailPassword] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [authConfig, setAuthConfig] = useState<AuthConfig>({
    google_enabled: false,
    google_client_ids: [],
    local_login_enabled: true,
    neon_auth_enabled: true,
    neon_auth_url: null,
    retention_hours: 72,
  });
  const [showLocalForm, setShowLocalForm] = useState(false);

  useEffect(() => {
    let active = true;
    const probeApi = new SurveillanceAPI(urlInput.trim() || serverUrl);
    probeApi.getAuthConfig().then((cfg) => {
      if (active) {
        setAuthConfig(cfg);
      }
    });
    return () => {
      active = false;
    };
  }, [serverUrl, urlInput]);

  const envWebId = process?.env?.EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID || "";
  const envAndroidId = process?.env?.EXPO_PUBLIC_GOOGLE_ANDROID_CLIENT_ID || "";
  const envIosId = process?.env?.EXPO_PUBLIC_GOOGLE_IOS_CLIENT_ID || "";
  const neonAuthUrl = authConfig.neon_auth_url || process?.env?.EXPO_PUBLIC_NEON_AUTH_URL || "";

  const webClientId = envWebId || authConfig.google_client_ids[0] || "";
  const androidClientId = envAndroidId || authConfig.google_client_ids[1] || "";
  const iosClientId = envIosId || authConfig.google_client_ids[2] || "";
  const hasGoogleConfig = Boolean(webClientId || androidClientId || iosClientId);

  const handleEmailAuth = async () => {
    setError(null);
    if (!neonAuthUrl) {
      setError("Neon Auth URL not detected yet. Check backend server URL or set EXPO_PUBLIC_NEON_AUTH_URL.");
      return;
    }
    if (authMode === "signup" && !fullName.trim()) {
      setError("Name is required to create an account.");
      return;
    }
    if (!email.trim() || !emailPassword) {
      setError("Email and password are required.");
      return;
    }
    onUpdateServerUrl(urlInput.trim());
    setLoading(true);
    try {
      if (authMode === "signup") {
        await onNeonEmailSignUp(neonAuthUrl, fullName.trim(), email.trim(), emailPassword);
      } else {
        await onNeonEmailSignIn(neonAuthUrl, email.trim(), emailPassword);
      }
    } catch (err: any) {
      setError(err?.message ?? "Email authentication failed.");
    } finally {
      setLoading(false);
    }
  };

  const handleGoogleIdToken = async (idToken: string) => {
    setError(null);
    onUpdateServerUrl(urlInput.trim());
    setLoading(true);
    try {
      await onGoogleLogin(idToken);
    } catch (err: any) {
      setError(err?.message ?? "Google sign-in failed.");
    } finally {
      setLoading(false);
    }
  };

  const handleLocalLogin = async () => {
    setError(null);
    if (!username.trim() || !password.trim()) {
      setError("Username and password are required.");
      return;
    }
    onUpdateServerUrl(urlInput.trim());
    setLoading(true);
    try {
      await onLogin(username.trim(), password.trim());
    } catch (err: any) {
      setError(err?.message ?? "Login failed. Check credentials and server URL.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === "ios" ? "padding" : "height"}
    >
      <View style={styles.card}>
        <View style={styles.logoWrap}>
          <Text style={styles.logoEmoji}>🛡️</Text>
          <Text style={styles.logoTitle}>SentinelVision</Text>
          <Text style={styles.logoSub}>
            Private 24/7 AI Surveillance · {authConfig.retention_hours}h Ephemeral Vault
          </Text>
        </View>

        <Text style={styles.label}>Backend Server URL</Text>
        <TextInput
          style={styles.input}
          value={urlInput}
          onChangeText={setUrlInput}
          placeholder="http://192.168.1.10:8000"
          placeholderTextColor="#64748B"
          autoCapitalize="none"
          autoCorrect={false}
        />

        {/* Email & Password Sign-Up / Sign-In via Neon Auth */}
        <View style={styles.modeTabs}>
          <TouchableOpacity
            style={[styles.modeTab, authMode === "signup" && styles.modeTabActive]}
            onPress={() => {
              setAuthMode("signup");
              setError(null);
            }}
          >
            <Text style={[styles.modeTabText, authMode === "signup" && styles.modeTabTextActive]}>
              Email Sign Up
            </Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={[styles.modeTab, authMode === "signin" && styles.modeTabActive]}
            onPress={() => {
              setAuthMode("signin");
              setError(null);
            }}
          >
            <Text style={[styles.modeTabText, authMode === "signin" && styles.modeTabTextActive]}>
              Email Sign In
            </Text>
          </TouchableOpacity>
        </View>

        {authMode === "signup" && (
          <>
            <Text style={styles.label}>Full Name</Text>
            <TextInput
              style={styles.input}
              value={fullName}
              onChangeText={setFullName}
              placeholder="Jane Doe"
              placeholderTextColor="#64748B"
              autoCapitalize="words"
            />
          </>
        )}

        <Text style={styles.label}>Email</Text>
        <TextInput
          style={styles.input}
          value={email}
          onChangeText={setEmail}
          placeholder="you@example.com"
          placeholderTextColor="#64748B"
          autoCapitalize="none"
          autoCorrect={false}
          keyboardType="email-address"
        />

        <Text style={styles.label}>Password</Text>
        <TextInput
          style={styles.input}
          value={emailPassword}
          onChangeText={setEmailPassword}
          placeholder="Minimum 8 characters"
          placeholderTextColor="#64748B"
          secureTextEntry
        />

        <TouchableOpacity
          style={[styles.btn, loading && styles.btnDisabled, { marginBottom: 14 }]}
          onPress={handleEmailAuth}
          disabled={loading}
        >
          {loading ? (
            <ActivityIndicator color="#0B0F17" />
          ) : (
            <Text style={styles.btnText}>
              {authMode === "signup" ? "Create Account" : "Sign In with Email"}
            </Text>
          )}
        </TouchableOpacity>

        {/* Primary Google OAuth Login */}
        {hasGoogleConfig ? (
          <GoogleSignInButton
            webClientId={webClientId}
            androidClientId={androidClientId}
            iosClientId={iosClientId}
            disabled={loading}
            onIdToken={handleGoogleIdToken}
            onError={setError}
          />
        ) : (
          <View style={styles.googleHintBox}>
            <Text style={styles.googleHintTitle}>Google Sign-In Ready</Text>
            <Text style={styles.googleHintText}>
              Set GOOGLE_CLIENT_IDS in backend .env (or EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID) to enable one-tap Google isolation.
            </Text>
          </View>
        )}

        {/* Collapsible Admin Local Sign-In */}
        {authConfig.local_login_enabled && (
          <>
            <TouchableOpacity
              style={styles.toggleRow}
              onPress={() => setShowLocalForm((prev) => !prev)}
            >
              <Text style={styles.toggleText}>
                {showLocalForm ? "Hide Local Operator Login ▲" : "Use Local Admin Credentials ▼"}
              </Text>
            </TouchableOpacity>

            {showLocalForm && (
              <View>
                <Text style={styles.label}>Username</Text>
                <TextInput
                  style={styles.input}
                  value={username}
                  onChangeText={setUsername}
                  placeholder="Admin"
                  placeholderTextColor="#64748B"
                  autoCapitalize="none"
                  autoCorrect={false}
                />

                <Text style={styles.label}>Password</Text>
                <TextInput
                  style={styles.input}
                  value={password}
                  onChangeText={setPassword}
                  placeholder="••••••••"
                  placeholderTextColor="#64748B"
                  secureTextEntry
                />

                <TouchableOpacity
                  style={[styles.btn, loading && styles.btnDisabled]}
                  onPress={handleLocalLogin}
                  disabled={loading}
                >
                  {loading ? (
                    <ActivityIndicator color="#0B0F17" />
                  ) : (
                    <Text style={styles.btnText}>Sign In as Operator</Text>
                  )}
                </TouchableOpacity>
              </View>
            )}
          </>
        )}

        {loading && !showLocalForm && (
          <View style={{ marginTop: 12 }}>
            <ActivityIndicator color="#38BDF8" />
          </View>
        )}

        {error && <Text style={styles.error}>{error}</Text>}
      </View>
    </KeyboardAvoidingView>
  );
};

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: "#0B0F17",
    justifyContent: "center",
    padding: 24,
  },
  card: {
    backgroundColor: "#161B26",
    borderRadius: 20,
    padding: 24,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  logoWrap: {
    alignItems: "center",
    marginBottom: 24,
  },
  logoEmoji: {
    fontSize: 44,
    marginBottom: 8,
  },
  logoTitle: {
    color: "#F8FAFC",
    fontSize: 24,
    fontWeight: "900",
    letterSpacing: 0.5,
  },
  logoSub: {
    color: "#38BDF8",
    fontSize: 12,
    fontWeight: "600",
    marginTop: 4,
    textAlign: "center",
  },
  label: {
    color: "#CBD5E1",
    fontSize: 12,
    fontWeight: "700",
    marginBottom: 6,
    textTransform: "uppercase",
    letterSpacing: 0.5,
  },
  input: {
    backgroundColor: "#0D1117",
    color: "#FFFFFF",
    borderRadius: 10,
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderWidth: 1,
    borderColor: "#334155",
    marginBottom: 14,
    fontSize: 15,
  },
  googleBtn: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "#F8FAFC",
    paddingVertical: 14,
    borderRadius: 12,
    gap: 10,
    marginTop: 4,
  },
  googleLogo: {
    color: "#2563EB",
    fontSize: 18,
    fontWeight: "900",
  },
  googleBtnText: {
    color: "#0B0F17",
    fontWeight: "800",
    fontSize: 15,
  },
  googleHintBox: {
    backgroundColor: "rgba(56, 189, 248, 0.08)",
    borderWidth: 1,
    borderColor: "rgba(56, 189, 248, 0.25)",
    borderRadius: 10,
    padding: 12,
    marginBottom: 10,
  },
  googleHintTitle: {
    color: "#38BDF8",
    fontSize: 12,
    fontWeight: "700",
    marginBottom: 3,
  },
  googleHintText: {
    color: "#94A3B8",
    fontSize: 11,
    lineHeight: 16,
  },
  toggleRow: {
    alignItems: "center",
    paddingVertical: 12,
  },
  toggleText: {
    color: "#94A3B8",
    fontSize: 12,
    fontWeight: "600",
  },
  error: {
    color: "#EF4444",
    fontSize: 13,
    marginTop: 12,
    textAlign: "center",
  },
  btn: {
    backgroundColor: "#38BDF8",
    paddingVertical: 14,
    borderRadius: 12,
    alignItems: "center",
    marginTop: 4,
  },
  btnDisabled: {
    opacity: 0.6,
  },
  btnText: {
    color: "#0B0F17",
    fontWeight: "900",
    fontSize: 15,
  },
  modeTabs: {
    flexDirection: "row",
    backgroundColor: "#0D1117",
    borderRadius: 10,
    padding: 4,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  modeTab: {
    flex: 1,
    alignItems: "center",
    paddingVertical: 8,
    borderRadius: 8,
  },
  modeTabActive: {
    backgroundColor: "rgba(56, 189, 248, 0.16)",
  },
  modeTabText: {
    color: "#94A3B8",
    fontSize: 13,
    fontWeight: "700",
  },
  modeTabTextActive: {
    color: "#38BDF8",
  },
});
