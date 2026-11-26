import React, { useState } from "react";
import { FlatList, StyleSheet, Text, View } from "react-native";
import { ImageViewerModal } from "../components/ImageViewerModal";
import { VisitorCard } from "../components/VisitorCard";
import { VisitorHistoryModal } from "../components/VisitorHistoryModal";
import { SurveillanceAPI } from "../services/api";
import { Visitor } from "../types";

interface Props {
  api: SurveillanceAPI;
  visitors: Visitor[];
  onRename: (id: number, name: string) => Promise<void>;
}

export const VisitorsScreen: React.FC<Props> = ({ api, visitors, onRename }) => {
  const [selectedVisitor, setSelectedVisitor] = useState<Visitor | null>(null);
  const [previewImage, setPreviewImage] = useState<{
    url: string;
    title?: string;
    subtitle?: string;
  } | null>(null);

  return (
    <View style={styles.container}>
      <Text style={styles.title}>Recognized Visitors ({visitors.length})</Text>
      <FlatList
        data={visitors}
        keyExtractor={(item) => String(item.id)}
        renderItem={({ item }) => (
          <VisitorCard
            visitor={item}
            snapshotUrl={api.getThumbnailUrl(item)}
            onRename={onRename}
            onPress={() => setSelectedVisitor(item)}
          />
        )}
        ListEmptyComponent={
          <Text style={styles.empty}>
            No visitors detected yet. Point your CCTV camera to begin tracking.
          </Text>
        }
      />

      {selectedVisitor && (
        <VisitorHistoryModal
          visible={Boolean(selectedVisitor)}
          visitorId={selectedVisitor.id}
          visitorName={selectedVisitor.name}
          totalVisits={selectedVisitor.visit_count}
          api={api}
          onClose={() => setSelectedVisitor(null)}
          onOpenImage={(url, title, subtitle) => setPreviewImage({ url, title, subtitle })}
        />
      )}

      {previewImage && (
        <ImageViewerModal
          visible={Boolean(previewImage)}
          imageUrl={previewImage.url}
          title={previewImage.title}
          subtitle={previewImage.subtitle}
          onClose={() => setPreviewImage(null)}
        />
      )}
    </View>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, padding: 16, backgroundColor: "#0B0F17" },
  title: { color: "#F8FAFC", fontSize: 20, fontWeight: "800", marginBottom: 14 },
  empty: { color: "#64748B", textAlign: "center", marginTop: 30 },
});
