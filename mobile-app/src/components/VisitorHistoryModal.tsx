import React, { useEffect, useState } from "react";
import {
  ActivityIndicator,
  FlatList,
  Image,
  Modal,
  SafeAreaView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from "react-native";
import { SurveillanceAPI } from "../services/api";
import { VisitEvent } from "../types";

interface Props {
  visible: boolean;
  visitorId: number | null;
  visitorName: string;
  totalVisits?: number;
  api: SurveillanceAPI;
  initialEvents?: VisitEvent[];
  onClose: () => void;
  onOpenImage: (url: string, title?: string, subtitle?: string) => void;
}

export const VisitorHistoryModal: React.FC<Props> = ({
  visible,
  visitorId,
  visitorName,
  totalVisits,
  api,
  initialEvents = [],
  onClose,
  onOpenImage,
}) => {
  const localMatching = initialEvents.filter((e) => e.visitor_id === visitorId);
  const [history, setHistory] = useState<VisitEvent[]>(localMatching);
  const [loading, setLoading] = useState<boolean>(localMatching.length === 0);
  const [error, setError] = useState<string | null>(null);

  const loadHistory = (vid: number) => {
    setError(null);
    const localFallback = initialEvents.filter((e) => e.visitor_id === vid);

    if (localFallback.length > 0) {
      setHistory(localFallback);
      setLoading(false);
    } else {
      setLoading(true);
    }

    api
      .getVisitorEvents(vid)
      .then((events) => {
        if (events && events.length > 0) {
          setHistory(events);
          setError(null);
        } else if (localFallback.length > 0) {
          setHistory(localFallback);
        }
      })
      .catch((err) => {
        console.warn("[VisitorHistoryModal] Failed to load visitor events:", err);
        if (localFallback.length === 0) {
          setError(
            err?.name === "AbortError"
              ? "Request timed out. Check your connection."
              : "Failed to load visit history. Tap to retry."
          );
        } else {
          setHistory(localFallback);
        }
      })
      .finally(() => {
        setLoading(false);
      });
  };

  useEffect(() => {
    if (!visible || visitorId === null) return;
    loadHistory(visitorId);
  }, [visible, visitorId]);

  // Keep local history updated if fresh sightings arrive while modal is open
  useEffect(() => {
    if (!visible || visitorId === null) return;
    const matching = initialEvents.filter((e) => e.visitor_id === visitorId);
    if (matching.length > 0) {
      setHistory((prev) => (prev.length === 0 ? matching : prev));
    }
  }, [initialEvents, visible, visitorId]);

  const formatTimestamp = (isoString: string) => {
    try {
      const date = new Date(isoString);
      const isToday = new Date().toDateString() === date.toDateString();
      const timeStr = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
      if (isToday) {
        return `Today at ${timeStr}`;
      }
      return `${date.toLocaleDateString([], { month: "short", day: "numeric" })} at ${timeStr}`;
    } catch {
      return isoString;
    }
  };

  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <SafeAreaView style={styles.root}>
        {/* Header Bar */}
        <View style={styles.header}>
          <View style={styles.headerTitleCol}>
            <View style={styles.titleRow}>
              <Text style={styles.title}>{visitorName}</Text>
              <View style={styles.countBadge}>
                <Text style={styles.countBadgeText}>
                  {totalVisits ? `${totalVisits} visits` : `${history.length} records`}
                </Text>
              </View>
            </View>
            <Text style={styles.subtitle}>All visit timings & captured camera snapshots</Text>
          </View>
          <TouchableOpacity style={styles.closeBtn} onPress={onClose} activeOpacity={0.7}>
            <Text style={styles.closeBtnText}>✕</Text>
          </TouchableOpacity>
        </View>

        {loading && history.length === 0 ? (
          <View style={styles.centerContainer}>
            <ActivityIndicator size="large" color="#38BDF8" />
            <Text style={styles.loadingText}>Loading visit history...</Text>
          </View>
        ) : error ? (
          <TouchableOpacity
            style={styles.centerContainer}
            activeOpacity={0.7}
            onPress={() => visitorId !== null && loadHistory(visitorId)}
          >
            <Text style={styles.errorIcon}>⚠️</Text>
            <Text style={styles.errorText}>{error}</Text>
            <View style={styles.retryBtn}>
              <Text style={styles.retryBtnText}>Retry</Text>
            </View>
          </TouchableOpacity>
        ) : (
          <FlatList
            data={history}
            keyExtractor={(item) => String(item.event_id)}
            contentContainerStyle={styles.listContent}
            renderItem={({ item, index }) => {
              const visitNumber = history.length - index;
              const thumbnailUrl = api.getThumbnailUrl(item);
              const fullSnapshotUrl = api.getFullSnapshotUrl(item);
              const isRecurring = item.is_recurring && (item.visit_count > 1 || visitNumber > 1);

              return (
                <View style={styles.card}>
                  {/* Left: Snapshot Thumbnail (Tap to open full photo) */}
                  <TouchableOpacity
                    style={styles.thumbnailWrapper}
                    activeOpacity={0.8}
                    disabled={!fullSnapshotUrl}
                    onPress={() => {
                      if (fullSnapshotUrl) {
                        onOpenImage(
                          fullSnapshotUrl,
                          `${visitorName} · Visit #${visitNumber}`,
                          formatTimestamp(item.timestamp)
                        );
                      }
                    }}
                  >
                    {thumbnailUrl ? (
                      <>
                        <Image source={{ uri: thumbnailUrl }} style={styles.thumbnail} />
                        <View style={styles.zoomBadge}>
                          <Text style={styles.zoomBadgeText}>🔍 Expand</Text>
                        </View>
                      </>
                    ) : (
                      <View style={[styles.thumbnail, styles.noThumb]}>
                        <Text style={styles.noThumbText}>No Photo</Text>
                      </View>
                    )}
                  </TouchableOpacity>

                  {/* Right: Visit Details */}
                  <View style={styles.detailsCol}>
                    <View style={styles.cardHeaderRow}>
                      <View
                        style={[
                          styles.badge,
                          isRecurring ? styles.recurringBadge : styles.firstBadge,
                        ]}
                      >
                        <Text style={styles.badgeText}>
                          {isRecurring ? `Visit #${visitNumber} · Recurring` : "Visit #1 · Initial Detection"}
                        </Text>
                      </View>
                    </View>

                    <Text style={styles.timeText}>{formatTimestamp(item.timestamp)}</Text>

                    {item.confidence > 0 && (
                      <Text style={styles.confidenceText}>
                        Confidence: {Math.round(item.confidence * 100)}%
                      </Text>
                    )}

                    {fullSnapshotUrl && (
                      <TouchableOpacity
                        style={styles.viewPhotoBtn}
                        onPress={() => {
                          onOpenImage(
                            fullSnapshotUrl,
                            `${visitorName} · Visit #${visitNumber}`,
                            formatTimestamp(item.timestamp)
                          );
                        }}
                      >
                        <Text style={styles.viewPhotoText}>View Full Snapshot ›</Text>
                      </TouchableOpacity>
                    )}
                  </View>
                </View>
              );
            }}
            ListEmptyComponent={
              <View style={styles.centerContainer}>
                <Text style={styles.emptyText}>No visit timings recorded yet for this visitor.</Text>
              </View>
            }
          />
        )}
      </SafeAreaView>
    </Modal>
  );
};

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: "#0B0F17",
  },
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingHorizontal: 16,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: "#1E293B",
  },
  headerTitleCol: {
    flex: 1,
    marginRight: 10,
  },
  titleRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
  },
  title: {
    color: "#F8FAFC",
    fontSize: 20,
    fontWeight: "800",
  },
  countBadge: {
    backgroundColor: "rgba(56, 189, 248, 0.15)",
    paddingHorizontal: 8,
    paddingVertical: 2,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "rgba(56, 189, 248, 0.3)",
  },
  countBadgeText: {
    color: "#38BDF8",
    fontSize: 12,
    fontWeight: "700",
  },
  subtitle: {
    color: "#94A3B8",
    fontSize: 12,
    marginTop: 4,
  },
  closeBtn: {
    width: 36,
    height: 36,
    borderRadius: 18,
    backgroundColor: "#161B26",
    justifyContent: "center",
    alignItems: "center",
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  closeBtnText: {
    color: "#F8FAFC",
    fontSize: 16,
    fontWeight: "700",
  },
  listContent: {
    padding: 16,
    paddingBottom: 32,
  },
  card: {
    flexDirection: "row",
    backgroundColor: "#161B26",
    borderRadius: 14,
    padding: 12,
    marginBottom: 12,
    borderWidth: 1,
    borderColor: "#232B3B",
    alignItems: "center",
  },
  thumbnailWrapper: {
    position: "relative",
    marginRight: 12,
  },
  thumbnail: {
    width: 72,
    height: 72,
    borderRadius: 10,
    backgroundColor: "#0D1117",
  },
  zoomBadge: {
    position: "absolute",
    bottom: 2,
    left: 2,
    right: 2,
    backgroundColor: "rgba(0, 0, 0, 0.65)",
    borderRadius: 4,
    paddingVertical: 1,
    alignItems: "center",
  },
  zoomBadgeText: {
    color: "#FFFFFF",
    fontSize: 9,
    fontWeight: "700",
  },
  noThumb: {
    justifyContent: "center",
    alignItems: "center",
    borderWidth: 1,
    borderColor: "#232B3B",
  },
  noThumbText: {
    color: "#64748B",
    fontSize: 10,
    fontWeight: "600",
  },
  detailsCol: {
    flex: 1,
    justifyContent: "center",
  },
  cardHeaderRow: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 4,
  },
  badge: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
  },
  firstBadge: {
    backgroundColor: "rgba(56, 189, 248, 0.15)",
  },
  recurringBadge: {
    backgroundColor: "rgba(0, 230, 118, 0.15)",
  },
  badgeText: {
    fontSize: 11,
    fontWeight: "700",
    color: "#F8FAFC",
  },
  timeText: {
    color: "#F8FAFC",
    fontSize: 14,
    fontWeight: "700",
    marginTop: 2,
  },
  confidenceText: {
    color: "#94A3B8",
    fontSize: 11,
    marginTop: 2,
  },
  viewPhotoBtn: {
    marginTop: 6,
    alignSelf: "flex-start",
  },
  viewPhotoText: {
    color: "#38BDF8",
    fontSize: 12,
    fontWeight: "700",
  },
  centerContainer: {
    flex: 1,
    justifyContent: "center",
    alignItems: "center",
    paddingTop: 60,
  },
  loadingText: {
    color: "#94A3B8",
    fontSize: 13,
    marginTop: 10,
  },
  emptyText: {
    color: "#64748B",
    fontSize: 14,
    textAlign: "center",
  },
  errorIcon: {
    fontSize: 32,
    marginBottom: 8,
  },
  errorText: {
    color: "#F87171",
    fontSize: 14,
    textAlign: "center",
    marginBottom: 12,
  },
  retryBtn: {
    backgroundColor: "rgba(56, 189, 248, 0.15)",
    paddingHorizontal: 20,
    paddingVertical: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "rgba(56, 189, 248, 0.3)",
  },
  retryBtnText: {
    color: "#38BDF8",
    fontSize: 14,
    fontWeight: "700",
  },
});
