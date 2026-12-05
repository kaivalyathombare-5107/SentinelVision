import React, { useEffect, useState } from "react";
import { Alert, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { SurveillanceAPI } from "../services/api";

interface CameraInfo {
  camera_id: string;
  name: string;
  source_url: string;
  is_active: boolean;
}

interface Props {
  api: SurveillanceAPI;
  serverUrl: string;
  onUpdateServerUrl: (url: string) => void;
  onSwitchCamera: (source: string, name?: string) => Promise<void>;
  onOpenPhoneCamera?: () => void;
  onClearData?: () => Promise<void>;
}

const CAMERA_PRESETS = [
  {
    key: "cctv",
    label: "CCTV (RTSP)",
    sample: "rtsp://admin:password@192.168.1.50:554/stream1",
    hint: "Standard IP/CCTV NVR RTSP stream URL.",
  },
  {
    key: "mobile_ip",
    label: "Phone IP Cam",
    sample: "http://192.168.1.25:8080/video",
    hint: "URL from IP Webcam (Android) or IP Camera Lite (iOS) on another phone.",
  },
  {
    key: "webcam",
    label: "Server Cam",
    sample: "0",
    hint: "Device index 0 attached to the backend host.",
  },
] as const;

export const SettingsScreen: React.FC<Props> = ({
  api,
  serverUrl,
  onUpdateServerUrl,
  onSwitchCamera,
  onOpenPhoneCamera,
  onClearData,
}) => {
  const [urlInput, setUrlInput] = useState(serverUrl);
  const [cameraInput, setCameraInput] = useState("");
  const [cameraName, setCameraName] = useState("Primary Camera");
  const [activeHint, setActiveHint] = useState<string>(CAMERA_PRESETS[0].hint);
  const [clearing, setClearing] = useState(false);

  useEffect(() => {
    let active = true;
    api
      .getCameras()
      .then((cams) => {
        if (!active || cams.length === 0) return;
        const primary = cams.find((c) => c.camera_id === "cam-01") ?? cams[0];
        if (primary?.source_url && primary.source_url !== "none") {
          setCameraInput(primary.source_url);
        }
        if (primary?.name) {
          setCameraName(primary.name);
        }
      })
      .catch(() => {
        // non-fatal if offline
      });
    return () => {
      active = false;
    };
  }, [api]);

  const handleSaveServer = () => {
    if (!urlInput.trim()) return;
    onUpdateServerUrl(urlInput.trim());
    Alert.alert("Saved", "Backend server URL updated.");
  };

  const handleApplyCamera = async () => {
    const src = cameraInput.trim();
    const name = cameraName.trim() || "Primary Camera";
    if (!src) {
      Alert.alert("Camera URL Required", "Enter a CCTV RTSP URL, Mobile IP Cam URL, or pick Phone Cam.");
      return;
    }
    try {
      await onSwitchCamera(src, name);
      Alert.alert("Camera Updated", `Connected "${name}" (${src})`);
    } catch {
      Alert.alert("Error", "Could not reach backend server.");
    }
  };

  const handleClearData = () => {
    Alert.alert(
      "Clear All Data",
      "Are you sure you want to clear all visitors, sightings, and saved snapshot images? This will reset the surveillance database.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Wipe All Data",
          style: "destructive",
          onPress: async () => {
            if (!onClearData) return;
            try {
              setClearing(true);
              await onClearData();
              Alert.alert("Success", "All surveillance data and snapshots have been cleared.");
            } catch {
              Alert.alert("Error", "Could not reach backend server to clear data.");
            } finally {
              setClearing(false);
            }
          },
        },
      ]
    );
  };

  return (
    <ScrollView style={styles.container} contentContainerStyle={{ paddingBottom: 24 }}>
      <Text style={styles.title}>Connection Settings</Text>

      <View style={styles.card}>
        <Text style={styles.label}>Backend Server URL (Cloud HTTPS or Local IP)</Text>
        <TextInput
          style={styles.input}
          value={urlInput}
          onChangeText={setUrlInput}
          placeholder="https://your-backend.example.com"
          placeholderTextColor="#64748B"
          autoCapitalize="none"
          autoCorrect={false}
        />
        <TouchableOpacity style={styles.btn} onPress={handleSaveServer}>
          <Text style={styles.btnText}>Save Server URL</Text>
        </TouchableOpacity>
      </View>

      <View style={styles.card}>
        <Text style={styles.label}>Camera Source (CCTV / Mobile Camera)</Text>
        <View style={styles.presetRow}>
          {CAMERA_PRESETS.map((p) => (
            <TouchableOpacity
              key={p.key}
              style={styles.presetBtn}
              onPress={() => {
                setCameraInput(p.sample);
                setActiveHint(p.hint);
              }}
            >
              <Text style={styles.presetText}>{p.label}</Text>
            </TouchableOpacity>
          ))}
        </View>
        <Text style={styles.hint}>{activeHint}</Text>

        <Text style={styles.label}>Camera Name</Text>
        <TextInput
          style={styles.input}
          value={cameraName}
          onChangeText={setCameraName}
          placeholder="Primary Camera, Front Door, Warehouse..."
          placeholderTextColor="#64748B"
          autoCapitalize="words"
          autoCorrect={false}
        />

        <Text style={styles.label}>Camera URL / Device Index</Text>
        <TextInput
          style={styles.input}
          value={cameraInput}
          onChangeText={setCameraInput}
          placeholder="rtsp://user:pass@192.168.1.50:554/stream1"
          placeholderTextColor="#64748B"
          autoCapitalize="none"
          autoCorrect={false}
        />
        <TouchableOpacity style={[styles.btn, { backgroundColor: "#00E676" }]} onPress={handleApplyCamera}>
          <Text style={styles.btnText}>Connect CCTV / IP Camera</Text>
        </TouchableOpacity>

        {onOpenPhoneCamera && (
          <TouchableOpacity
            style={[styles.btn, { backgroundColor: "#1E293B", marginTop: 10, borderWidth: 1, borderColor: "#38BDF8" }]}
            onPress={onOpenPhoneCamera}
          >
            <Text style={[styles.btnText, { color: "#38BDF8" }]}>
              Or Stream This Phone&apos;s Own Camera
            </Text>
          </TouchableOpacity>
        )}
      </View>

      <View style={[styles.card, { borderColor: "#EF4444" }]}>
        <Text style={[styles.label, { color: "#EF4444" }]}>Surveillance Data Management</Text>
        <Text style={{ color: "#94A3B8", fontSize: 12, marginBottom: 12 }}>
          Wipe all visitor profiles, visit logs, and snapshot images to start fresh.
        </Text>
        <TouchableOpacity
          style={[styles.btn, { backgroundColor: "#EF4444" }]}
          onPress={handleClearData}
          disabled={clearing}
        >
          <Text style={[styles.btnText, { color: "#FFFFFF" }]}>
            {clearing ? "Clearing Data..." : "Clear All Previous Data"}
          </Text>
        </TouchableOpacity>
      </View>
    </ScrollView>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, padding: 16, backgroundColor: "#0B0F17" },
  title: { color: "#F8FAFC", fontSize: 20, fontWeight: "800", marginBottom: 16 },
  card: {
    backgroundColor: "#161B26",
    borderRadius: 14,
    padding: 14,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  label: { color: "#CBD5E1", fontSize: 13, fontWeight: "600", marginBottom: 8 },
  presetRow: { flexDirection: "row", gap: 8, marginBottom: 8 },
  presetBtn: {
    flex: 1,
    backgroundColor: "#0D1117",
    borderWidth: 1,
    borderColor: "#334155",
    borderRadius: 8,
    paddingVertical: 8,
    alignItems: "center",
  },
  presetText: { color: "#38BDF8", fontSize: 11, fontWeight: "700" },
  hint: { color: "#94A3B8", fontSize: 11, marginBottom: 8 },
  input: {
    backgroundColor: "#0D1117",
    color: "#FFFFFF",
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderWidth: 1,
    borderColor: "#334155",
    marginBottom: 12,
  },
  btn: { backgroundColor: "#38BDF8", paddingVertical: 12, borderRadius: 10, alignItems: "center" },
  btnText: { color: "#0B0F17", fontWeight: "800", fontSize: 14 },
});
