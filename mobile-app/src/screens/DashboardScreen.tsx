import React, { useMemo, useState } from "react";
import {
  FlatList,
  Image,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from "react-native";
import { ImageViewerModal } from "../components/ImageViewerModal";
import { VisitorHistoryModal } from "../components/VisitorHistoryModal";
import { SurveillanceAPI } from "../services/api";
import { DashboardStats, VisitEvent, Visitor } from "../types";

interface Props {
  api: SurveillanceAPI;
  stats: DashboardStats | null;
  events: VisitEvent[];
  visitors?: Visitor[];
}

interface VisitorSummary {
  visitorId: number;
  visitorName: string;
  visitCount: number;
  isRecurring: boolean;
  latestTimestamp: string;
  latestSnapshotPath: string | null;
  events: VisitEvent[];
}

export const DashboardScreen: React.FC<Props> = ({ api, stats, events, visitors }) => {
  const [selectedVisitor, setSelectedVisitor] = useState<VisitorSummary | null>(null);
  const [previewImage, setPreviewImage] = useState<{
    url: string;
    title?: string;
    subtitle?: string;
  } | null>(null);

  // Group and deduplicate by visitor_id so each visitor appears exactly ONCE
  const uniqueVisitors = useMemo(() => {
    const map = new Map<number, VisitorSummary>();

    // 1. Process recent events
    for (const ev of events) {
      const existing = map.get(ev.visitor_id);
      if (!existing) {
        map.set(ev.visitor_id, {
          visitorId: ev.visitor_id,
          visitorName: ev.visitor_name,
          visitCount: ev.visit_count,
          isRecurring: ev.is_recurring && ev.visit_count > 1,
          latestTimestamp: ev.timestamp,
          latestSnapshotPath:
            ev.presigned_thumbnail_url ??
            ev.thumbnail_url ??
            ev.presigned_snapshot_url ??
            ev.snapshot_url ??
            ev.snapshot_data ??
            ev.snapshot_path ??
            null,
          events: [ev],
        });
      } else {
        existing.events.push(ev);
        if (ev.visit_count > existing.visitCount) {
          existing.visitCount = ev.visit_count;
          existing.isRecurring = ev.is_recurring && ev.visit_count > 1;
        }
        if (new Date(ev.timestamp) > new Date(existing.latestTimestamp)) {
          existing.latestTimestamp = ev.timestamp;
          const snap =
            ev.presigned_thumbnail_url ??
            ev.thumbnail_url ??
            ev.presigned_snapshot_url ??
            ev.snapshot_url ??
            ev.snapshot_data ??
            ev.snapshot_path ??
            null;
          if (snap) {
            existing.latestSnapshotPath = snap;
          }
        }
      }
    }

    // 2. Supplement with registered visitors if available
    if (visitors) {
      for (const v of visitors) {
        const existing = map.get(v.id);
        if (!existing) {
          map.set(v.id, {
            visitorId: v.id,
            visitorName: v.name,
            visitCount: v.visit_count,
            isRecurring: v.is_recurring,
            latestTimestamp: v.last_seen,
            latestSnapshotPath:
              v.presigned_thumbnail_url ??
              v.thumbnail_url ??
              v.presigned_snapshot_url ??
              v.snapshot_url ??
              v.snapshot_data ??
              v.snapshot_path ??
              null,
            events: [],
          });
        } else {
          // Use officially stored name & count if higher
          if (v.name) existing.visitorName = v.name;
          if (v.visit_count > existing.visitCount) {
            existing.visitCount = v.visit_count;
            existing.isRecurring = v.is_recurring;
          }
          const snap =
            v.presigned_thumbnail_url ??
            v.thumbnail_url ??
            v.presigned_snapshot_url ??
            v.snapshot_url ??
            v.snapshot_data ??
            v.snapshot_path ??
            null;
          if (snap && !existing.latestSnapshotPath) {
            existing.latestSnapshotPath = snap;
          }
        }
      }
    }

    // Sort by latest seen time descending (most recently active on top)
    return Array.from(map.values()).sort(
      (a, b) => new Date(b.latestTimestamp).getTime() - new Date(a.latestTimestamp).getTime()
    );
  }, [events, visitors]);

  const handleOpenPhoto = (url: string, title?: string, subtitle?: string) => {
    setPreviewImage({ url, title, subtitle });
  };

  return (
    <View style={styles.container}>
      <Text style={styles.title}>Surveillance Analytics</Text>

      {/* Metric Cards Grid */}
      <View style={styles.grid}>
        <View style={styles.statCard}>
          <Text style={styles.statNumber}>{stats?.total_unique_visitors ?? 0}</Text>
          <Text style={styles.statLabel}>Unique Visitors</Text>
        </View>
        <View style={styles.statCard}>
          <Text style={[styles.statNumber, { color: "#00E676" }]}>
            {stats?.recurring_visitors ?? 0}
          </Text>
          <Text style={styles.statLabel}>Recurring Individuals</Text>
        </View>
        <View style={styles.statCard}>
          <Text style={[styles.statNumber, { color: "#F59E0B" }]}>
            {stats?.sightings_today ?? 0}
          </Text>
          <Text style={styles.statLabel}>Sightings Today</Text>
        </View>
        <View style={styles.statCard}>
          <Text style={[styles.statNumber, { color: "#38BDF8" }]}>
            {stats?.active_in_frame ?? 0}
          </Text>
          <Text style={styles.statLabel}>Currently Tracked</Text>
        </View>
      </View>

      {/* Visitor List - Each visitor shown ONCE */}
      <View style={styles.sectionHeaderRow}>
        <View>
          <Text style={styles.sectionTitle}>Visitors List</Text>
          <Text style={styles.sectionSubtitle}>Tap any visitor to view all timings & snapshots</Text>
        </View>
        <View style={styles.uniquePill}>
          <Text style={styles.uniquePillText}>{uniqueVisitors.length} Unique</Text>
        </View>
      </View>

      <FlatList
        data={uniqueVisitors}
        keyExtractor={(item) => String(item.visitorId)}
        contentContainerStyle={styles.listContent}
        renderItem={({ item }) => {
          const snapshotUrl = api.getSnapshotUrl(item.latestSnapshotPath ?? null);

          return (
            <TouchableOpacity
              style={styles.visitorCard}
              activeOpacity={0.7}
              onPress={() => setSelectedVisitor(item)}
            >
              {/* Avatar thumbnail */}
              {snapshotUrl ? (
                <Image source={{ uri: snapshotUrl }} style={styles.avatar} />
              ) : (
                <View style={[styles.avatar, styles.placeholderAvatar]}>
                  <Text style={styles.placeholderText}>#{item.visitorId}</Text>
                </View>
              )}

              {/* Center Info */}
              <View style={styles.infoCol}>
                <View style={styles.nameRow}>
                  <Text style={styles.visitorName}>{item.visitorName}</Text>
                  <View
                    style={[
                      styles.tagBadge,
                      item.isRecurring ? styles.recurringTag : styles.newTag,
                    ]}
                  >
                    <Text
                      style={[
                        styles.tagText,
                        item.isRecurring ? styles.recurringTagText : styles.newTagText,
                      ]}
                    >
                      {item.isRecurring ? `Recurring (${item.visitCount}x)` : "New Visitor"}
                    </Text>
                  </View>
                </View>

                <Text style={styles.hintText}>
                  Tap to view all {item.visitCount} visits & photos ›
                </Text>
              </View>

              {/* Right Side: Timestamp & Count */}
              <View style={styles.timeCol}>
                <Text style={styles.eventTime}>
                  {new Date(item.latestTimestamp).toLocaleTimeString([], {
                    hour: "numeric",
                    minute: "2-digit",
                    second: "2-digit",
                  })}
                </Text>
                <View style={styles.chevronWrap}>
                  <Text style={styles.chevron}>›</Text>
                </View>
              </View>
            </TouchableOpacity>
          );
        }}
        ListEmptyComponent={<Text style={styles.empty}>No visitors detected yet.</Text>}
      />

      {/* Visitor Visit Timings & Screenshots Modal */}
      {selectedVisitor && (
        <VisitorHistoryModal
          visible={Boolean(selectedVisitor)}
          visitorId={selectedVisitor.visitorId}
          visitorName={selectedVisitor.visitorName}
          totalVisits={selectedVisitor.visitCount}
          api={api}
          initialEvents={selectedVisitor.events}
          onClose={() => setSelectedVisitor(null)}
          onOpenImage={handleOpenPhoto}
        />
      )}

      {/* Fullscreen Photo Lightbox Modal */}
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
  grid: { flexDirection: "row", flexWrap: "wrap", gap: 10, marginBottom: 18 },
  statCard: {
    width: "48%",
    backgroundColor: "#161B26",
    borderRadius: 14,
    padding: 14,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  statNumber: { color: "#F8FAFC", fontSize: 26, fontWeight: "800" },
  statLabel: { color: "#94A3B8", fontSize: 12, marginTop: 4 },
  sectionHeaderRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 12,
  },
  sectionTitle: { color: "#F8FAFC", fontSize: 16, fontWeight: "800" },
  sectionSubtitle: { color: "#94A3B8", fontSize: 11, marginTop: 2 },
  uniquePill: {
    backgroundColor: "rgba(56, 189, 248, 0.12)",
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: "rgba(56, 189, 248, 0.25)",
  },
  uniquePillText: { color: "#38BDF8", fontSize: 11, fontWeight: "700" },
  listContent: {
    paddingBottom: 24,
  },
  visitorCard: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: "#161B26",
    padding: 12,
    borderRadius: 14,
    marginBottom: 10,
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  avatar: {
    width: 48,
    height: 48,
    borderRadius: 10,
    marginRight: 12,
    backgroundColor: "#0D1117",
  },
  placeholderAvatar: {
    justifyContent: "center",
    alignItems: "center",
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  placeholderText: {
    color: "#38BDF8",
    fontSize: 13,
    fontWeight: "700",
  },
  infoCol: {
    flex: 1,
    justifyContent: "center",
  },
  nameRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    flexWrap: "wrap",
  },
  visitorName: {
    color: "#F8FAFC",
    fontSize: 15,
    fontWeight: "700",
  },
  tagBadge: {
    paddingHorizontal: 7,
    paddingVertical: 2,
    borderRadius: 6,
  },
  newTag: {
    backgroundColor: "rgba(56, 189, 248, 0.15)",
  },
  newTagText: {
    color: "#38BDF8",
    fontSize: 10,
    fontWeight: "700",
  },
  recurringTag: {
    backgroundColor: "rgba(0, 230, 118, 0.15)",
  },
  recurringTagText: {
    color: "#00E676",
    fontSize: 10,
    fontWeight: "700",
  },
  tagText: {
    fontSize: 10,
    fontWeight: "700",
  },
  hintText: {
    color: "#64748B",
    fontSize: 11,
    fontWeight: "500",
    marginTop: 4,
  },
  timeCol: {
    alignItems: "flex-end",
    marginLeft: 8,
  },
  eventTime: {
    color: "#38BDF8",
    fontSize: 12,
    fontWeight: "600",
  },
  chevronWrap: {
    marginTop: 4,
  },
  chevron: {
    color: "#64748B",
    fontSize: 18,
    fontWeight: "700",
  },
  empty: { color: "#64748B", textAlign: "center", marginTop: 24 },
});
