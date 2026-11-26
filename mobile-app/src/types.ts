export interface DashboardStats {
  total_unique_visitors: number;
  recurring_visitors: number;
  active_in_frame: number;
  sightings_today: number;
  camera_connected: boolean;
  fps: number;
  stream_fps?: number;
  cache_backend?: string;
  org_id?: string;
}

export interface Visitor {
  id: number;
  org_id?: string;
  name: string;
  /** S3 snapshot URL (/api/snapshots/...) */
  snapshot_url?: string | null;
  /** Fast S3 thumbnail URL (/api/snapshots/...) */
  thumbnail_url?: string | null;
  /** Short-lived direct S3 presigned URLs */
  presigned_snapshot_url?: string | null;
  presigned_thumbnail_url?: string | null;
  snapshot_key?: string | null;
  thumbnail_key?: string | null;
  /** Fallback for legacy fields */
  snapshot_data?: string | null;
  snapshot_path?: string | null;
  visit_count: number;
  is_recurring: boolean;
  first_seen: string;
  last_seen: string;
}

export interface VisitEvent {
  occurrence_id?: number;
  event_id: number;
  org_id?: string;
  camera_id?: string;
  visitor_id: number;
  visitor_name: string;
  visit_count: number;
  track_id: number;
  confidence: number;
  is_recurring: boolean;
  event_type?: string;
  /** S3 snapshot URL (/api/snapshots/...) */
  snapshot_url?: string | null;
  /** Fast S3 thumbnail URL (/api/snapshots/...) */
  thumbnail_url?: string | null;
  /** Short-lived direct S3 presigned URLs */
  presigned_snapshot_url?: string | null;
  presigned_thumbnail_url?: string | null;
  snapshot_key?: string | null;
  thumbnail_key?: string | null;
  tags?: string[];
  reviewed_flag?: boolean;
  /** Fallback for legacy fields */
  snapshot_data?: string | null;
  snapshot_path?: string | null;
  timestamp: string;
}

export interface AuthUser {
  user_id: number;
  username: string;
  email?: string | null;
  display_name?: string | null;
  avatar_url?: string | null;
  auth_provider?: string;
  org_id?: string;
  role?: string;
  access_token: string;
}

export interface AuthConfig {
  google_enabled: boolean;
  google_client_ids: string[];
  local_login_enabled: boolean;
  neon_auth_enabled?: boolean;
  neon_auth_url?: string | null;
  retention_hours: number;
}

export interface CameraInfo {
  camera_id: string;
  org_id: string;
  name: string;
  source_url: string;
  is_active: boolean;
  connected?: boolean;
  fps?: number;
}
