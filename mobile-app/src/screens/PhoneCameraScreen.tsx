import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { CameraType, CameraView, useCameraPermissions } from "expo-camera";
import { SurveillanceAPI } from "../services/api";

interface Props {
  api: SurveillanceAPI;
}

export const PhoneCameraScreen: React.FC<Props> = ({ api }) => {
  const [permission, requestPermission] = useCameraPermissions();
  const [facing, setFacing] = useState<CameraType>("back");
  const [cameraReady, setCameraReady] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [statusText, setStatusText] = useState("Ready to stream this device's camera");
  const [framesSent, setFramesSent] = useState(0);

  const cameraRef = useRef<CameraView | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const loopTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const streamingRef = useRef(false);
  const sendingFrameRef = useRef(false);

  const stopStreaming = useCallback(() => {
    streamingRef.current = false;
    setStreaming(false);
    if (loopTimerRef.current) {
      clearTimeout(loopTimerRef.current);
      loopTimerRef.current = null;
    }
    if (wsRef.current) {
      try {
        wsRef.current.close();
      } catch {
        // ignore close errors
      }
      wsRef.current = null;
    }
    setStatusText("Camera stream stopped");
  }, []);

  useEffect(() => {
    return () => {
      stopStreaming();
    };
  }, [stopStreaming]);

  const scheduleNextCapture = useCallback(() => {
    if (!streamingRef.current) return;
    loopTimerRef.current = setTimeout(async () => {
      if (!streamingRef.current) return;
      const ws = wsRef.current;
      const cam = cameraRef.current;
      if (!ws || ws.readyState !== WebSocket.OPEN || !cam || sendingFrameRef.current) {
        scheduleNextCapture();
        return;
      }

      sendingFrameRef.current = true;
      try {
        const photo = await cam.takePictureAsync({
          quality: 0.45,
          base64: true,
          shutterSound: false,
          skipProcessing: false,
        });
        if (streamingRef.current && ws.readyState === WebSocket.OPEN && photo?.base64) {
          ws.send(photo.base64);
          setFramesSent((n) => n + 1);
        }
      } catch {
        // ignore transient capture drop and keep loop alive
      } finally {
        sendingFrameRef.current = false;
        scheduleNextCapture();
      }
    }, 220);
  }, []);

  const startStreaming = useCallback(() => {
    if (!cameraReady) {
      setStatusText("Waiting for camera preview...");
      return;
    }
    stopStreaming();
    setFramesSent(0);
    setStatusText("Connecting camera stream to backend...");

    const ws = new WebSocket(api.getCameraIngestWsUrl("cam-01"));
    wsRef.current = ws;

    ws.onopen = () => {
      streamingRef.current = true;
      setStreaming(true);
      setStatusText("Streaming live to AI detection pipeline");
      scheduleNextCapture();
    };
    ws.onerror = () => {
      setStatusText("WebSocket error — check Backend Server URL in Settings");
    };
    ws.onclose = () => {
      if (streamingRef.current) {
        streamingRef.current = false;
        setStreaming(false);
        setStatusText("Disconnected from backend");
      }
    };
  }, [api, cameraReady, scheduleNextCapture, stopStreaming]);

  if (!permission) {
    return (
      <View style={styles.center}>
        <ActivityIndicator color="#38BDF8" size="large" />
      </View>
    );
  }

  if (!permission.granted) {
    return (
      <View style={styles.center}>
        <Text style={styles.title}>Mobile Camera Access</Text>
        <Text style={styles.subtitle}>
          Grant camera permission to use this device as a live SentinelVision surveillance camera
          instead of a laptop webcam.
        </Text>
        <TouchableOpacity style={styles.primaryBtn} onPress={requestPermission}>
          <Text style={styles.primaryBtnText}>Allow Camera Access</Text>
        </TouchableOpacity>
      </View>
    );
  }

  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <Text style={styles.title}>Mobile Camera Node</Text>
        <View style={[styles.pill, streaming ? styles.pillLive : styles.pillIdle]}>
          <Text style={styles.pillText}>{streaming ? "STREAMING" : "STANDBY"}</Text>
        </View>
      </View>

      <View style={styles.previewWrap}>
        <CameraView
          ref={cameraRef}
          style={styles.preview}
          facing={facing}
          animateShutter={false}
          onCameraReady={() => setCameraReady(true)}
        />
      </View>

      <View style={styles.infoCard}>
        <Text style={styles.statusText}>{statusText}</Text>
        <Text style={styles.metaText}>
          Camera: {facing === "back" ? "Rear" : "Front"} • Frames sent: {framesSent}
        </Text>
      </View>

      <View style={styles.actionsRow}>
        <TouchableOpacity
          style={styles.secondaryBtn}
          onPress={() => setFacing((prev) => (prev === "back" ? "front" : "back"))}
        >
          <Text style={styles.secondaryBtnText}>Flip Camera</Text>
        </TouchableOpacity>

        <TouchableOpacity
          style={[styles.primaryBtn, streaming && styles.stopBtn, { flex: 1 }]}
          onPress={streaming ? stopStreaming : startStreaming}
        >
          <Text style={[styles.primaryBtnText, streaming && { color: "#FFFFFF" }]}>
            {streaming ? "Stop Streaming" : "Use This Phone Camera"}
          </Text>
        </TouchableOpacity>
      </View>
    </View>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, padding: 16, backgroundColor: "#0B0F17" },
  center: {
    flex: 1,
    padding: 24,
    backgroundColor: "#0B0F17",
    justifyContent: "center",
    alignItems: "center",
  },
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 12,
  },
  title: { color: "#F8FAFC", fontSize: 20, fontWeight: "800" },
  subtitle: {
    color: "#94A3B8",
    fontSize: 13,
    textAlign: "center",
    marginTop: 8,
    marginBottom: 18,
    lineHeight: 19,
  },
  pill: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 999 },
  pillLive: { backgroundColor: "rgba(0, 230, 118, 0.18)" },
  pillIdle: { backgroundColor: "rgba(148, 163, 184, 0.18)" },
  pillText: { color: "#F8FAFC", fontSize: 11, fontWeight: "800" },
  previewWrap: {
    flex: 1,
    minHeight: 240,
    borderRadius: 16,
    overflow: "hidden",
    backgroundColor: "#111827",
    borderWidth: 1,
    borderColor: "#1E293B",
  },
  preview: { flex: 1 },
  infoCard: {
    marginTop: 12,
    backgroundColor: "#161B26",
    borderRadius: 12,
    padding: 12,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  statusText: { color: "#38BDF8", fontSize: 13, fontWeight: "700" },
  metaText: { color: "#94A3B8", fontSize: 12, marginTop: 4 },
  actionsRow: { flexDirection: "row", gap: 10, marginTop: 12 },
  primaryBtn: {
    backgroundColor: "#00E676",
    paddingVertical: 14,
    paddingHorizontal: 16,
    borderRadius: 12,
    alignItems: "center",
  },
  stopBtn: { backgroundColor: "#EF4444" },
  primaryBtnText: { color: "#0B0F17", fontWeight: "900", fontSize: 14 },
  secondaryBtn: {
    backgroundColor: "#1E293B",
    paddingVertical: 14,
    paddingHorizontal: 16,
    borderRadius: 12,
    alignItems: "center",
    borderWidth: 1,
    borderColor: "#334155",
  },
  secondaryBtnText: { color: "#F8FAFC", fontWeight: "700", fontSize: 14 },
});
