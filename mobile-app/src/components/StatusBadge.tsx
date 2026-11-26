import React from "react";
import { StyleSheet, Text, View } from "react-native";

interface Props {
  online: boolean;
  label?: string;
}

export const StatusBadge: React.FC<Props> = ({ online, label }) => (
  <View style={[styles.badge, online ? styles.onlineBg : styles.offlineBg]}>
    <View style={[styles.dot, online ? styles.onlineDot : styles.offlineDot]} />
    <Text style={styles.text}>{label ?? (online ? "LIVE 24/7" : "OFFLINE")}</Text>
  </View>
);

const styles = StyleSheet.create({
  badge: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 999,
  },
  onlineBg: { backgroundColor: "rgba(0, 230, 118, 0.16)" },
  offlineBg: { backgroundColor: "rgba(255, 82, 82, 0.16)" },
  dot: { width: 8, height: 8, borderRadius: 4, marginRight: 6 },
  onlineDot: { backgroundColor: "#00E676" },
  offlineDot: { backgroundColor: "#FF5252" },
  text: { color: "#FFFFFF", fontSize: 11, fontWeight: "700", letterSpacing: 0.5 },
});
