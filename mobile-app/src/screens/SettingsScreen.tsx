import React, { useState } from "react";
import { Alert, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";

interface Props {
  serverUrl: string;
  onUpdateServerUrl: (url: string) => void;
  onSwitchCamera: (source: string) => Promise<void>;
  onClearData?: () => Promise<void>;
}

export const SettingsScreen: React.FC<Props> = ({
  serverUrl,
  onUpdateServerUrl,
  onSwitchCamera,
  onClearData,
}) => {
  const [urlInput, setUrlInput] = useState(serverUrl);
  const [rtspInput, setRtspInput] = useState("0");
  const [clearing, setClearing] = useState(false);

  const handleSaveServer = () => {
    if (!urlInput.trim()) return;
    onUpdateServerUrl(urlInput.trim());
    Alert.alert("Saved", "Backend server URL updated.");
  };

  const handleApplyCamera = async () => {
    try {
      await onSwitchCamera(rtspInput.trim());
      Alert.alert("Camera Updated", `Switched CCTV source to: ${rtspInput.trim()}`);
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
    <View style={styles.container}>
      <Text style={styles.title}>Connection Settings</Text>

      <View style={styles.card}>
        <Text style={styles.label}>Backend Server URL (PC / Edge Server IP)</Text>
        <TextInput
          style={styles.input}
          value={urlInput}
          onChangeText={setUrlInput}
          placeholder="http://192.168.1.10:8000"
          placeholderTextColor="#64748B"
          autoCapitalize="none"
        />
        <TouchableOpacity style={styles.btn} onPress={handleSaveServer}>
          <Text style={styles.btnText}>Save Server URL</Text>
        </TouchableOpacity>
      </View>

      <View style={styles.card}>
        <Text style={styles.label}>CCTV RTSP Stream URL (or "0" for Webcam)</Text>
        <TextInput
          style={styles.input}
          value={rtspInput}
          onChangeText={setRtspInput}
          placeholder="rtsp://user:pass@192.168.1.50:554/stream1"
          placeholderTextColor="#64748B"
          autoCapitalize="none"
        />
        <TouchableOpacity style={[styles.btn, { backgroundColor: "#00E676" }]} onPress={handleApplyCamera}>
          <Text style={styles.btnText}>Connect CCTV Camera</Text>
        </TouchableOpacity>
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
    </View>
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
