import "./src/services/cryptoPolyfill";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ActivityIndicator, Platform, SafeAreaView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { StatusBar } from "expo-status-bar";
import * as SecureStore from "expo-secure-store";
import { CameraSetupScreen } from "./src/screens/CameraSetupScreen";
import { DashboardScreen } from "./src/screens/DashboardScreen";
import { LiveFeedScreen } from "./src/screens/LiveFeedScreen";
import { LoginScreen } from "./src/screens/LoginScreen";
import { PhoneCameraScreen } from "./src/screens/PhoneCameraScreen";
import { SettingsScreen } from "./src/screens/SettingsScreen";
import { VisitorsScreen } from "./src/screens/VisitorsScreen";
import { SurveillanceAPI } from "./src/services/api";
import { signInWithNeonEmail, signOutAllNeonSessions, signUpWithNeonEmail } from "./src/services/neonAuth";
import { AuthUser, DashboardStats, VisitEvent, Visitor } from "./src/types";

declare const process: { env?: Record<string, string | undefined> } | undefined;

type TabKey = "live" | "camera" | "dashboard" | "visitors" | "settings";
type AppScreen = "login" | "camera_setup" | "main" | "hydrating";

// No hardcoded default - user must configure backend URL on first launch
// Can be set via EXPO_PUBLIC_API_URL env var at build time
const DEFAULT_SERVER_URL = (
  process?.env?.EXPO_PUBLIC_API_URL || ""
).replace(/\/+$/, "");
const SESSION_STORAGE_KEY = "sentinelvision_auth_session";

async function saveSession(user: AuthUser | null, serverUrl: string): Promise<void> {
  const payload = JSON.stringify({ user, serverUrl });
  try {
    if (Platform.OS === "web" && typeof localStorage !== "undefined") {
      if (user) localStorage.setItem(SESSION_STORAGE_KEY, payload);
      else localStorage.removeItem(SESSION_STORAGE_KEY);
      return;
    }
    if (user) {
      await SecureStore.setItemAsync(SESSION_STORAGE_KEY, payload);
    } else {
      await SecureStore.deleteItemAsync(SESSION_STORAGE_KEY);
    }
  } catch {
    // non-fatal on unsupported environments
  }
}

async function loadSession(): Promise<{ user: AuthUser | null; serverUrl?: string } | null> {
  try {
    let raw: string | null = null;
    if (Platform.OS === "web" && typeof localStorage !== "undefined") {
      raw = localStorage.getItem(SESSION_STORAGE_KEY);
    } else {
      raw = await SecureStore.getItemAsync(SESSION_STORAGE_KEY);
    }
    if (!raw) return null;
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export default function App() {
  const [activeTab, setActiveTab] = useState<TabKey>("live");
  const [serverUrl, setServerUrl] = useState(DEFAULT_SERVER_URL);
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [hydrating, setHydrating] = useState(true);
  const [wsConnected, setWsConnected] = useState(false);
  const [currentScreen, setCurrentScreen] = useState<AppScreen>("hydrating");

  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [visitors, setVisitors] = useState<Visitor[]>([]);
  const [events, setEvents] = useState<VisitEvent[]>([]);

  // Restore saved session securely on startup
  useEffect(() => {
    let mounted = true;
    loadSession()
      .then(async (saved) => {
        if (!mounted || !saved) return;
        const targetUrl = saved.serverUrl || DEFAULT_SERVER_URL;
        setServerUrl(targetUrl);
        if (saved.user?.access_token) {
          const checkApi = new SurveillanceAPI(targetUrl, saved.user.access_token);
          try {
            const freshUser = await checkApi.getMe();
            if (mounted) {
              setAuthUser(freshUser);
              setCurrentScreen("main");
            }
          } catch (err: any) {
            if (err?.message === "UNAUTHORIZED") {
              await saveSession(null, targetUrl);
              setCurrentScreen("login");
            } else if (mounted) {
              // Keep offline session if backend is temporarily unreachable
              setAuthUser(saved.user);
              setCurrentScreen("main");
            }
          }
        } else {
          setCurrentScreen("login");
        }
      })
      .finally(() => {
        if (mounted) setHydrating(false);
      });
    return () => {
      mounted = false;
    };
  }, []);

  const api = useMemo(
    () => new SurveillanceAPI(serverUrl, authUser?.access_token ?? undefined),
    [serverUrl, authUser]
  );

  const handleLogin = useCallback(
    async (username: string, password: string) => {
      const user = await api.login(username, password);
      setAuthUser(user);
      await saveSession(user, api.getBaseUrl());
      setCurrentScreen("main");
    },
    [api]
  );

  const handleGoogleLogin = useCallback(
    async (idToken: string) => {
      const user = await api.loginWithGoogle(idToken);
      setAuthUser(user);
      await saveSession(user, api.getBaseUrl());
      setCurrentScreen("main");
    },
    [api]
  );

  const handleNeonEmailSignUp = useCallback(
    async (neonAuthUrl: string, name: string, email: string, password: string) => {
      const neonUser = await signUpWithNeonEmail({ authUrl: neonAuthUrl, name, email, password });
      const user = await api.loginWithNeon(neonUser.jwtToken);
      setAuthUser(user);
      await saveSession(user, api.getBaseUrl());
      // After successful registration, show camera setup screen
      setCurrentScreen("camera_setup");
    },
    [api]
  );

  const handleNeonEmailSignIn = useCallback(
    async (neonAuthUrl: string, email: string, password: string) => {
      const neonUser = await signInWithNeonEmail({ authUrl: neonAuthUrl, email, password });
      const user = await api.loginWithNeon(neonUser.jwtToken);
      setAuthUser(user);
      await saveSession(user, api.getBaseUrl());
      setCurrentScreen("main");
    },
    [api]
  );

  const handleLogout = useCallback(async () => {
    setAuthUser(null);
    setWsConnected(false);
    setStats(null);
    setVisitors([]);
    setEvents([]);
    await signOutAllNeonSessions();
    await saveSession(null, serverUrl);
    setCurrentScreen("login");
  }, [serverUrl]);

  const handleUpdateServerUrl = useCallback(
    async (url: string) => {
      setServerUrl(url);
      if (authUser) {
        await saveSession(authUser, url);
      }
    },
    [authUser]
  );

  const refreshAll = useCallback(async () => {
    if (!authUser) return;
    try {
      const [s, v, e] = await Promise.all([
        api.getStats(),
        api.getVisitors(),
        api.getEvents(30),
      ]);
      setStats(s);
      setVisitors(v);
      setEvents(e);
    } catch (err: any) {
      if (err?.message === "UNAUTHORIZED") {
        await handleLogout();
        return;
      }
      console.warn(`[SentinelVision] Could not reach backend at ${serverUrl}:`, err);
    }
  }, [api, authUser, handleLogout, serverUrl]);

  // Adaptive polling: 60s background reconciliation when WebSocket is connected, 15s fallback otherwise
  useEffect(() => {
    if (!authUser) return;
    refreshAll();
    const pollMs = wsConnected ? 60000 : 15000;
    const interval = setInterval(refreshAll, pollMs);
    return () => clearInterval(interval);
  }, [refreshAll, authUser, wsConnected]);

  // Push-first authenticated WebSocket applying incremental events (avoids polling spikes)
  useEffect(() => {
    if (!authUser) return;
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(api.getWebSocketUrl());
      ws.onopen = () => setWsConnected(true);
      ws.onclose = () => setWsConnected(false);
      ws.onerror = () => setWsConnected(false);
      ws.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(msg.data);
          if (parsed.type === "visitor_event" && parsed.data) {
            const incoming = parsed.data as VisitEvent;
            setEvents((prev) => [incoming, ...prev].slice(0, 50));
            setStats((prev) =>
              prev
                ? {
                    ...prev,
                    sightings_today: (prev.sightings_today ?? 0) + 1,
                    total_unique_visitors: incoming.is_recurring
                      ? prev.total_unique_visitors
                      : prev.total_unique_visitors + 1,
                  }
                : prev
            );
            setVisitors((prev) => {
              const idx = prev.findIndex((v) => v.id === incoming.visitor_id);
              if (idx >= 0) {
                const updated = [...prev];
                updated[idx] = {
                  ...updated[idx],
                  name: incoming.visitor_name || updated[idx].name,
                  visit_count: incoming.visit_count || updated[idx].visit_count + 1,
                  is_recurring: incoming.is_recurring || updated[idx].is_recurring,
                  last_seen: incoming.timestamp,
                  thumbnail_url: incoming.thumbnail_url ?? updated[idx].thumbnail_url,
                  presigned_thumbnail_url:
                    incoming.presigned_thumbnail_url ?? updated[idx].presigned_thumbnail_url,
                };
                return updated;
              }
              return [
                {
                  id: incoming.visitor_id,
                  org_id: incoming.org_id,
                  name: incoming.visitor_name,
                  visit_count: incoming.visit_count || 1,
                  is_recurring: incoming.is_recurring,
                  thumbnail_url: incoming.thumbnail_url,
                  snapshot_url: incoming.snapshot_url,
                  presigned_thumbnail_url: incoming.presigned_thumbnail_url,
                  presigned_snapshot_url: incoming.presigned_snapshot_url,
                  first_seen: incoming.timestamp,
                  last_seen: incoming.timestamp,
                },
                ...prev,
              ];
            });
          }
        } catch {
          // ignore malformed messages
        }
      };
    } catch {
      setWsConnected(false);
    }
    return () => {
      setWsConnected(false);
      ws?.close();
    };
  }, [api, authUser]);

  const handleRenameVisitor = async (id: number, name: string) => {
    await api.renameVisitor(id, name);
    await refreshAll();
  };

  const handleSwitchCamera = async (source: string, name?: string) => {
    await api.switchCameraSource(source, "cam-01", name);
    await refreshAll();
  };

  const handleClearData = async () => {
    await api.clearAllData();
    await refreshAll();
  };

  const handleCameraSetupComplete = useCallback(() => {
    setCurrentScreen("main");
    refreshAll();
  }, [refreshAll]);

  // Render functions for each screen
  const renderHydrating = () => (
    <SafeAreaView style={[styles.root, { justifyContent: "center", alignItems: "center" }]}>
      <StatusBar style="light" />
      <ActivityIndicator size="large" color="#38BDF8" />
    </SafeAreaView>
  );

  const renderLogin = () => (
    <SafeAreaView style={styles.root}>
      <StatusBar style="light" />
      <LoginScreen
        serverUrl={serverUrl}
        onGoogleLogin={handleGoogleLogin}
        onNeonEmailSignUp={handleNeonEmailSignUp}
        onNeonEmailSignIn={handleNeonEmailSignIn}
        onUpdateServerUrl={handleUpdateServerUrl}
        onRegistrationSuccess={() => setCurrentScreen("camera_setup")}
      />
    </SafeAreaView>
  );

  const renderCameraSetup = () => {
    if (!authUser) return renderLogin();
    return (
      <SafeAreaView style={styles.root}>
        <StatusBar style="light" />
        <CameraSetupScreen api={api} onComplete={handleCameraSetupComplete} onBack={() => setCurrentScreen("main")} />
      </SafeAreaView>
    );
  };

  const renderMain = () => {
    if (!authUser) return renderLogin();
    const userLabel = authUser.display_name || authUser.email || authUser.username;

    return (
      <SafeAreaView style={styles.root}>
        <StatusBar style="light" />

        <View style={styles.topBar}>
          <Text style={styles.topBarTitle}>🛡️ SentinelVision</Text>
          <TouchableOpacity style={styles.logoutBtn} onPress={handleLogout}>
            <Text style={styles.logoutText} numberOfLines={1}>
              ⬤ {userLabel}  ✕
            </Text>
          </TouchableOpacity>
        </View>

        <View style={styles.content}>
          {activeTab === "live" && (
            <LiveFeedScreen api={api} stats={stats} latestEvent={events[0] ?? null} />
          )}
          {activeTab === "camera" && <PhoneCameraScreen api={api} />}
          {activeTab === "dashboard" && (
            <DashboardScreen api={api} stats={stats} events={events} visitors={visitors} />
          )}
          {activeTab === "visitors" && (
            <VisitorsScreen api={api} visitors={visitors} onRename={handleRenameVisitor} />
          )}
          {activeTab === "settings" && (
            <SettingsScreen
              api={api}
              serverUrl={serverUrl}
              onUpdateServerUrl={handleUpdateServerUrl}
              onSwitchCamera={handleSwitchCamera}
              onOpenPhoneCamera={() => setActiveTab("camera")}
              onClearData={handleClearData}
            />
          )}
        </View>

        <View style={styles.tabBar}>
          {(
            [
              { key: "live", label: "Live CCTV" },
              { key: "camera", label: "Phone Cam" },
              { key: "dashboard", label: "Analytics" },
              { key: "visitors", label: "Visitors" },
              { key: "settings", label: "Settings" },
            ] as { key: TabKey; label: string }[]
          ).map((tab) => (
            <TouchableOpacity
              key={tab.key}
              style={[styles.tabItem, activeTab === tab.key && styles.tabItemActive]}
              onPress={() => setActiveTab(tab.key)}
            >
              <Text style={[styles.tabText, activeTab === tab.key && styles.tabTextActive]}>
                {tab.label}
              </Text>
            </TouchableOpacity>
          ))}
        </View>
      </SafeAreaView>
    );
  };

  // Main render - single return with conditional rendering
  if (hydrating || currentScreen === "hydrating") {
    return renderHydrating();
  }

  switch (currentScreen) {
    case "login":
      return renderLogin();
    case "camera_setup":
      return renderCameraSetup();
    case "main":
      return renderMain();
    default:
      return renderLogin();
  }
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0B0F17" },
  topBar: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 14,
    paddingVertical: 8,
    backgroundColor: "#111827",
    borderBottomWidth: 1,
    borderBottomColor: "#1E293B",
  },
  topBarTitle: { color: "#F8FAFC", fontSize: 15, fontWeight: "900" },
  logoutBtn: {
    maxWidth: 190,
    backgroundColor: "rgba(239,68,68,0.12)",
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "rgba(239,68,68,0.3)",
  },
  logoutText: { color: "#EF4444", fontSize: 11, fontWeight: "700" },
  content: { flex: 1 },
  tabBar: {
    flexDirection: "row",
    backgroundColor: "#111827",
    borderTopWidth: 1,
    borderTopColor: "#1E293B",
    paddingVertical: 10,
    paddingHorizontal: 8,
  },
  tabItem: { flex: 1, alignItems: "center", paddingVertical: 6, borderRadius: 8 },
  tabItemActive: { backgroundColor: "rgba(56, 189, 248, 0.14)" },
  tabText: { color: "#94A3B8", fontSize: 12, fontWeight: "700" },
  tabTextActive: { color: "#38BDF8" },
});