import React, { useState } from "react";
import {
  Alert,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import { SurveillanceAPI } from "../services/api";

interface Props {
  api: SurveillanceAPI;
  onComplete: () => void;
  onBack: () => void;
}

type CameraTypeKey = "cctv" | "mobile_ip" | "webcam";

interface CameraPreset {
  key: CameraTypeKey;
  label: string;
  sample: string;
  hint: string;
}

const CAMERA_TYPE_PRESETS: CameraPreset[] = [
  {
    key: "cctv",
    label: "CCTV / NVR (RTSP)",
    sample: "rtsp://admin:password@192.168.1.50:554/stream1",
    hint: "Standard IP/CCTV NVR RTSP stream URL. Include credentials in URL.",
  },
  {
    key: "mobile_ip",
    label: "Mobile IP Camera (HTTP/MJPEG)",
    sample: "http://192.168.1.25:8080/video",
    hint: "URL from IP Webcam (Android) or IP Camera Lite (iOS) on another phone.",
  },
  {
    key: "webcam",
    label: "Server Webcam (Local Device)",
    sample: "0",
    hint: "Device index (0, 1, 2...) for USB/webcam attached to backend host.",
  },
];

export const CameraSetupScreen: React.FC<Props> = ({ api, onComplete, onBack }) => {
  const [cameraName, setCameraName] = useState("Primary Camera");
  const [cameraType, setCameraType] = useState<CameraTypeKey>("cctv");
  const [cameraUrl, setCameraUrl] = useState("");
  const [activeHint, setActiveHint] = useState(CAMERA_TYPE_PRESETS[0].hint);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedPreset = (CAMERA_TYPE_PRESETS.find((p) => p.key === cameraType) ?? CAMERA_TYPE_PRESETS[0]) as typeof CAMERA_TYPE_PRESETS[0];

  const handleSave = async () => {
    const name = cameraName.trim();
    const url = cameraUrl.trim();

    if (!name) {
      setError("Camera name is required.");
      return;
    }
    if (!url) {
      setError("Camera URL is required.");
      return;
    }

    // Basic URL validation
    if (cameraType !== "webcam") {
      const urlPattern = /^(rtsp|rtsps|http|https):\/\/.*/i;
      if (!urlPattern.test(url)) {
        setError("Invalid URL format. Use rtsp://, rtsps://, http://, or https://");
        return;
      }
    } else if (!/^\d+$/.test(url)) {
      setError("Webcam device index must be a number (e.g., 0, 1, 2).");
      return;
    }

    setError(null);
    setSaving(true);

    try {
      await api.switchCameraSource(url, "cam-01");
      // The backend will save the camera config with the name via upsert_camera
      Alert.alert(
        "Camera Configured",
        `Successfully connected "${name}" (${selectedPreset.label}).`,
        [{ text: "Continue to Dashboard", onPress: onComplete }],
        { cancelable: false }
      );
    } catch (err: any) {
      setError(err?.message ?? "Failed to connect camera. Check URL and network.");
    } finally {
      setSaving(false);
    }
  };

  const handlePresetSelect = (preset: typeof CAMERA_TYPE_PRESETS[0]) => {
    setCameraType(preset.key);
    setCameraUrl(preset.sample);
    setActiveHint(preset.hint);
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === "ios" ? "padding" : "height"}
    >
      <ScrollView
        contentContainerStyle={styles.scrollContent}
        keyboardShouldPersistTaps="handled"
        showsVerticalScrollIndicator={false}
      >
        <View style={styles.card}>
          <TouchableOpacity style={styles.backBtn} onPress={onBack} accessibilityLabel="Back">
            <Text style={styles.backBtnText}>← Back</Text>
          </TouchableOpacity>

          <View style={styles.logoWrap}>
            <Text style={styles.logoEmoji}>📷</Text>
            <Text style={styles.logoTitle}>Camera Setup</Text>
            <Text style={styles.logoSub}>
              Configure your first CCTV camera to start monitoring
            </Text>
          </View>

          <Text style={styles.label}>Camera Name</Text>
          <TextInput
            style={styles.input}
            value={cameraName}
            onChangeText={setCameraName}
            placeholder="Front Door, Lobby, Warehouse..."
            placeholderTextColor="#64748B"
            autoCapitalize="words"
            autoComplete="off"
            accessibilityLabel="Camera Name"
          />

          <Text style={styles.label}>Camera Type</Text>
          <View style={styles.presetRow}>
            {CAMERA_TYPE_PRESETS.map((p: typeof CAMERA_TYPE_PRESETS[0]) => (
              <TouchableOpacity
                key={p.key}
                style={[
                  styles.presetBtn,
                  cameraType === p.key && styles.presetBtnActive,
                ]}
                onPress={() => handlePresetSelect(p)}
              >
                <Text style={[
                  styles.presetText,
                  cameraType === p.key && styles.presetTextActive,
                ]}>
                  {p.label}
                </Text>
              </TouchableOpacity>
            ))}
          </View>

          <Text style={styles.hint}>{activeHint}</Text>

          <Text style={styles.label}>Camera URL / Device Index</Text>
          <TextInput
            style={styles.input}
            value={cameraUrl}
            onChangeText={setCameraUrl}
            placeholder={selectedPreset.sample}
            placeholderTextColor="#64748B"
            autoCapitalize="none"
            autoCorrect={false}
            spellCheck={false}
            keyboardType={cameraType === "webcam" ? "numeric" : "default"}
            accessibilityLabel="Camera URL"
          />

          {error && (
            <Text style={styles.error} accessibilityRole="alert">{error}</Text>
          )}

          <TouchableOpacity
            style={[styles.btn, saving && styles.btnDisabled]}
            onPress={handleSave}
            disabled={saving}
            accessibilityRole="button"
          >
            {saving ? (
              <ActivityIndicator color="#0B0F17" />
            ) : (
              <Text style={styles.btnText}>Connect & Continue</Text>
            )}
          </TouchableOpacity>

          <TouchableOpacity style={styles.skipBtn} onPress={onComplete} accessibilityRole="button">
            <Text style={styles.skipBtnText}>Skip for now (configure in Settings)</Text>
          </TouchableOpacity>
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
};

// Need to import ActivityIndicator
import { ActivityIndicator } from "react-native";

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: "#0B0F17",
  },
  scrollContent: {
    flexGrow: 1,
    justifyContent: "center",
    padding: 24,
    paddingBottom: 40,
  },
  card: {
    width: "100%",
    maxWidth: 460,
    alignSelf: "center",
    backgroundColor: "#161B26",
    borderRadius: 20,
    padding: 24,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  backBtn: {
    alignSelf: "flex-start",
    marginBottom: 16,
    paddingVertical: 4,
  },
  backBtnText: {
    color: "#38BDF8",
    fontSize: 14,
    fontWeight: "600",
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
    color: "#94A3B8",
    fontSize: 13,
    fontWeight: "500",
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
  presetRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 8,
    marginBottom: 8,
  },
  presetBtn: {
    flex: 1,
    minWidth: 130,
    backgroundColor: "#0D1117",
    borderWidth: 1,
    borderColor: "#334155",
    borderRadius: 8,
    paddingVertical: 10,
    paddingHorizontal: 12,
    alignItems: "center",
  },
  presetBtnActive: {
    backgroundColor: "rgba(56, 189, 248, 0.15)",
    borderColor: "#38BDF8",
  },
  presetText: {
    color: "#94A3B8",
    fontSize: 11,
    fontWeight: "700",
    textAlign: "center",
  },
  presetTextActive: {
    color: "#38BDF8",
  },
  hint: {
    color: "#94A3B8",
    fontSize: 11,
    marginBottom: 14,
    lineHeight: 16,
  },
  error: {
    color: "#EF4444",
    fontSize: 13,
    marginBottom: 12,
    textAlign: "center",
  },
  btn: {
    minHeight: 48,
    backgroundColor: "#38BDF8",
    paddingVertical: 14,
    borderRadius: 12,
    alignItems: "center",
    justifyContent: "center",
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
  skipBtn: {
    marginTop: 16,
    paddingVertical: 10,
    alignItems: "center",
  },
  skipBtnText: {
    color: "#64748B",
    fontSize: 13,
    fontWeight: "600",
    textDecorationLine: "underline",
  },
});