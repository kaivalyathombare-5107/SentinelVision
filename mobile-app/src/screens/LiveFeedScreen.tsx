import React, { useMemo } from "react";
import { StyleSheet, Text, View } from "react-native";
import { WebView } from "react-native-webview";
import { StatusBadge } from "../components/StatusBadge";
import { SurveillanceAPI } from "../services/api";
import { DashboardStats, VisitEvent } from "../types";

interface Props {
  api: SurveillanceAPI;
  stats: DashboardStats | null;
  latestEvent: VisitEvent | null;
}

export const LiveFeedScreen: React.FC<Props> = ({ api, stats, latestEvent }) => {
  const streamUrl = api.getStreamUrl();

  // Memoize source object so periodic stats updates do not reload the MJPEG WebView stream
  const webViewSource = useMemo(() => {
    const safeUrl = JSON.stringify(streamUrl);
    const html = `
      <!DOCTYPE html>
      <html>
        <head>
          <meta name="viewport" content="width=device-width, initial-scale=1.0" />
          <style>
            body { margin: 0; background: #0B0F17; display: flex; align-items: center; justify-content: center; height: 100vh; overflow: hidden; }
            img { width: 100%; height: auto; max-height: 100vh; object-fit: contain; will-change: contents; }
          </style>
        </head>
        <body>
          <img id="feed" decoding="async" alt="Live CCTV Stream" />
          <script>
            (function () {
              var base = ${safeUrl};
              var img = document.getElementById('feed');
              function connect() {
                var sep = base.indexOf('?') >= 0 ? '&' : '?';
                img.src = base + sep + '_ts=' + Date.now();
              }
              img.onerror = function () {
                setTimeout(connect, 1500);
              };
              connect();
            })();
          </script>
        </body>
      </html>
    `;
    return { html };
  }, [streamUrl]);

  const displayFps = stats?.stream_fps ?? stats?.fps ?? 0;

  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <Text style={styles.title}>24/7 CCTV Surveillance</Text>
        <StatusBadge online={Boolean(stats?.camera_connected)} />
      </View>

      <View style={styles.videoBox}>
        <WebView
          source={webViewSource}
          style={styles.webview}
          scrollEnabled={false}
          // Security: no mixed content, no wildcard origin
          // Backend MUST serve MJPEG over HTTPS in production
          javaScriptEnabled={true}
          domStorageEnabled={true}
        />
      </View>

      <View style={styles.metricsRow}>
        <View style={styles.metricCard}>
          <Text style={styles.metricValue}>{stats?.active_in_frame ?? 0}</Text>
          <Text style={styles.metricLabel}>In Frame</Text>
        </View>
        <View style={styles.metricCard}>
          <Text style={styles.metricValue}>{displayFps.toFixed(1)}</Text>
          <Text style={styles.metricLabel}>Live FPS</Text>
        </View>
        <View style={styles.metricCard}>
          <Text style={styles.metricValue}>{stats?.recurring_visitors ?? 0}</Text>
          <Text style={styles.metricLabel}>Recurring</Text>
        </View>
      </View>

      <View style={styles.alertBox}>
        <Text style={styles.alertTitle}>Latest Real-Time Detection</Text>
        {latestEvent ? (
          <Text style={styles.alertText}>
            {latestEvent.visitor_name} •{" "}
            {latestEvent.is_recurring && latestEvent.visit_count > 1
              ? `Returning (${latestEvent.visit_count}x)`
              : "First Visit"}{" "}
            • {new Date(latestEvent.timestamp).toLocaleTimeString()}
          </Text>
        ) : (
          <Text style={styles.alertMuted}>Monitoring stream... No visitor events yet.</Text>
        )}
      </View>
    </View>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, padding: 16, backgroundColor: "#0B0F17" },
  header: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 14 },
  title: { color: "#F8FAFC", fontSize: 20, fontWeight: "800" },
  videoBox: {
    height: 250,
    borderRadius: 16,
    overflow: "hidden",
    backgroundColor: "#111827",
    borderWidth: 1,
    borderColor: "#1E293B",
  },
  webview: { flex: 1, backgroundColor: "#0B0F17" },
  metricsRow: { flexDirection: "row", gap: 10, marginTop: 14 },
  metricCard: {
    flex: 1,
    backgroundColor: "#161B26",
    borderRadius: 12,
    padding: 12,
    alignItems: "center",
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  metricValue: { color: "#38BDF8", fontSize: 22, fontWeight: "800" },
  metricLabel: { color: "#94A3B8", fontSize: 12, marginTop: 4 },
  alertBox: {
    marginTop: 14,
    backgroundColor: "#161B26",
    borderRadius: 12,
    padding: 14,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  alertTitle: { color: "#94A3B8", fontSize: 11, fontWeight: "700", textTransform: "uppercase", marginBottom: 6 },
  alertText: { color: "#00E676", fontSize: 14, fontWeight: "600" },
  alertMuted: { color: "#64748B", fontSize: 13 },
});
