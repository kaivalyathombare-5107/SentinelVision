import React, { useState } from "react";
import { Image, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { Visitor } from "../types";

interface Props {
  visitor: Visitor;
  snapshotUrl: string | null;
  onRename: (id: number, newName: string) => Promise<void>;
  onPress?: () => void;
}

export const VisitorCard: React.FC<Props> = ({ visitor, snapshotUrl, onRename, onPress }) => {
  const [editing, setEditing] = useState(false);
  const [nameInput, setNameInput] = useState(visitor.name);

  const handleSave = async () => {
    if (!nameInput.trim()) return;
    await onRename(visitor.id, nameInput.trim());
    setEditing(false);
  };

  return (
    <TouchableOpacity
      style={styles.card}
      activeOpacity={onPress && !editing ? 0.75 : 1}
      onPress={() => {
        if (!editing && onPress) {
          onPress();
        }
      }}
    >
      {snapshotUrl ? (
        <Image source={{ uri: snapshotUrl }} style={styles.avatar} />
      ) : (
        <View style={[styles.avatar, styles.placeholderAvatar]}>
          <Text style={styles.placeholderText}>#{visitor.id}</Text>
        </View>
      )}

      <View style={styles.info}>
        {editing ? (
          <View style={styles.editRow}>
            <TextInput
              style={styles.input}
              value={nameInput}
              onChangeText={setNameInput}
              placeholder="Enter name"
              placeholderTextColor="#7A869A"
            />
            <TouchableOpacity style={styles.saveBtn} onPress={handleSave}>
              <Text style={styles.saveBtnText}>Save</Text>
            </TouchableOpacity>
          </View>
        ) : (
          <View style={styles.titleRow}>
            <Text style={styles.name}>{visitor.name}</Text>
            <TouchableOpacity onPress={() => setEditing(true)}>
              <Text style={styles.editLink}>Rename</Text>
            </TouchableOpacity>
          </View>
        )}

        <View style={styles.metaRow}>
          <View style={[styles.tag, visitor.is_recurring ? styles.recurringTag : styles.newTag]}>
            <Text style={styles.tagText}>
              {visitor.is_recurring ? `RECURRING (${visitor.visit_count}x)` : "NEW VISITOR"}
            </Text>
          </View>
          <Text style={styles.time}>
            Last seen: {new Date(visitor.last_seen).toLocaleTimeString()}
          </Text>
        </View>

        {onPress && !editing && (
          <View style={styles.historyLinkRow}>
            <Text style={styles.historyLinkText}>View All Timings & Photos ›</Text>
          </View>
        )}
      </View>
    </TouchableOpacity>
  );
};

const styles = StyleSheet.create({
  card: {
    flexDirection: "row",
    backgroundColor: "#161B26",
    borderRadius: 14,
    padding: 12,
    marginBottom: 10,
    borderWidth: 1,
    borderColor: "#232B3B",
    alignItems: "center",
  },
  avatar: { width: 58, height: 58, borderRadius: 12, marginRight: 12, backgroundColor: "#0D1117" },
  placeholderAvatar: { justifyContent: "center", alignItems: "center" },
  placeholderText: { color: "#00BFFF", fontWeight: "700" },
  info: { flex: 1 },
  titleRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  name: { color: "#F1F5F9", fontSize: 16, fontWeight: "700" },
  editLink: { color: "#38BDF8", fontSize: 12, fontWeight: "600" },
  editRow: { flexDirection: "row", alignItems: "center", gap: 8 },
  input: {
    flex: 1,
    backgroundColor: "#0D1117",
    color: "#FFFFFF",
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderWidth: 1,
    borderColor: "#334155",
  },
  saveBtn: { backgroundColor: "#00E676", paddingHorizontal: 12, paddingVertical: 6, borderRadius: 8 },
  saveBtnText: { color: "#0B0F17", fontWeight: "700", fontSize: 12 },
  metaRow: { flexDirection: "row", alignItems: "center", marginTop: 8, justifyContent: "space-between" },
  tag: { paddingHorizontal: 8, paddingVertical: 3, borderRadius: 6 },
  recurringTag: { backgroundColor: "rgba(0, 230, 118, 0.18)" },
  newTag: { backgroundColor: "rgba(56, 189, 248, 0.18)" },
  tagText: { color: "#E2E8F0", fontSize: 10, fontWeight: "700" },
  time: { color: "#94A3B8", fontSize: 11 },
  historyLinkRow: { marginTop: 6 },
  historyLinkText: { color: "#38BDF8", fontSize: 11, fontWeight: "700" },
});
