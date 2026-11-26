import { attachDatabasePool } from "@neon/functions";
import { parseTriggerDelivery } from "@neon/functions/triggers";
import {
  DeleteObjectsCommand,
  ListObjectsV2Command,
  S3Client,
} from "@aws-sdk/client-s3";
import { Pool } from "pg";

const RETENTION_HOURS = 72;
const BUCKET_NAME = process.env.S3_BUCKET_NAME || "assets";
const PARTITION_RE = /^occurrences_(\d{4})_(\d{2})_(\d{2})$/;

const connectionString =
  process.env.DATABASE_URL_UNPOOLED || process.env.DATABASE_URL;

const pool = connectionString
  ? new Pool({ connectionString, max: 3 })
  : null;

if (pool) {
  attachDatabasePool(pool);
}

const s3 = new S3Client({
  forcePathStyle: true,
  region: process.env.AWS_REGION || "ap-southeast-1",
  ...(process.env.AWS_ENDPOINT_URL_S3
    ? { endpoint: process.env.AWS_ENDPOINT_URL_S3 }
    : {}),
});

function partitionInfo(utcDay: Date): { name: string; startIso: string; endIso: string } {
  const y = utcDay.getUTCFullYear();
  const m = String(utcDay.getUTCMonth() + 1).padStart(2, "0");
  const d = String(utcDay.getUTCDate()).padStart(2, "0");
  const start = new Date(Date.UTC(y, utcDay.getUTCMonth(), utcDay.getUTCDate()));
  const end = new Date(start.getTime() + 86_400_000);
  return {
    name: `occurrences_${y}_${m}_${d}`,
    startIso: start.toISOString(),
    endIso: end.toISOString(),
  };
}

async function deleteS3Keys(keys: string[]): Promise<number> {
  if (keys.length === 0) return 0;
  let deleted = 0;
  for (let i = 0; i < keys.length; i += 500) {
    const batch = keys.slice(i, i + 500);
    await s3.send(
      new DeleteObjectsCommand({
        Bucket: BUCKET_NAME,
        Delete: {
          Objects: batch.map((Key) => ({ Key })),
          Quiet: true,
        },
      }),
    );
    deleted += batch.length;
  }
  return deleted;
}

async function purgeExpiredS3Objects(cutoff: Date): Promise<number> {
  const keysToDelete: string[] = [];
  let continuationToken: string | undefined;

  do {
    const page = await s3.send(
      new ListObjectsV2Command({
        Bucket: BUCKET_NAME,
        MaxKeys: 1000,
        ContinuationToken: continuationToken,
      }),
    );
    for (const obj of page.Contents ?? []) {
      if (obj.Key && obj.LastModified && obj.LastModified < cutoff) {
        keysToDelete.push(obj.Key);
      }
    }
    continuationToken = page.IsTruncated ? page.NextContinuationToken : undefined;
  } while (continuationToken && keysToDelete.length < 5000);

  return deleteS3Keys(keysToDelete);
}

async function run72hPurge(): Promise<{
  partitionsEnsured: string[];
  partitionsDropped: string[];
  s3ObjectsDeleted: number;
}> {
  if (!pool) {
    throw new Error("DATABASE_URL is not injected in runtime environment.");
  }

  const now = new Date();
  const cutoff = new Date(now.getTime() - RETENTION_HOURS * 3_600_000);
  const ensured: string[] = [];
  const dropped: string[] = [];
  let s3Deleted = 0;

  const client = await pool.connect();
  try {
    // 1. Ensure today +/- window partitions exist so writes never hit unpartitioned misses
    for (let offset = -1; offset <= 2; offset += 1) {
      const target = new Date(now.getTime() + offset * 86_400_000);
      const { name, startIso, endIso } = partitionInfo(target);
      await client.query(
        `CREATE TABLE IF NOT EXISTS ${name} PARTITION OF occurrences FOR VALUES FROM ('${startIso}') TO ('${endIso}')`,
      );
      ensured.push(name);
    }

    // 2. Drop daily partitions completely expired past 72h
    const childrenRes = await client.query<{ relname: string }>(`
      SELECT c.relname
      FROM pg_inherits i
      JOIN pg_class parent ON parent.oid = i.inhparent
      JOIN pg_class c ON c.oid = i.inhrelid
      WHERE parent.relname = 'occurrences'
    `);

    for (const row of childrenRes.rows) {
      const m = PARTITION_RE.exec(row.relname);
      if (!m) continue;
      const year = Number(m[1]);
      const month = Number(m[2]) - 1;
      const day = Number(m[3]);
      const partEnd = new Date(Date.UTC(year, month, day) + 86_400_000);
      if (partEnd < cutoff) {
        const keyRows = await client.query<{
          snapshot_key: string | null;
          thumbnail_key: string | null;
        }>(
          `SELECT snapshot_key, thumbnail_key FROM ${row.relname} WHERE snapshot_key IS NOT NULL OR thumbnail_key IS NOT NULL`,
        );
        const partKeys: string[] = [];
        for (const kr of keyRows.rows) {
          if (kr.snapshot_key) partKeys.push(kr.snapshot_key);
          if (kr.thumbnail_key) partKeys.push(kr.thumbnail_key);
        }
        if (partKeys.length > 0) {
          s3Deleted += await deleteS3Keys(partKeys);
        }
        await client.query(`DROP TABLE IF EXISTS ${row.relname}`);
        dropped.push(row.relname);
      }
    }

    // 3. Remove any outlier rows older than 72h in default partition
    await client.query(`DELETE FROM occurrences_default WHERE timestamp < $1`, [
      cutoff.toISOString(),
    ]);
  } finally {
    client.release();
  }

  // 4. Sweep any orphaned S3 files older than 72h
  s3Deleted += await purgeExpiredS3Objects(cutoff);

  return {
    partitionsEnsured: ensured,
    partitionsDropped: dropped,
    s3ObjectsDeleted: s3Deleted,
  };
}

export default {
  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return Response.json({
        ok: true,
        service: "sentinelvision-72h-purge",
        retentionHours: RETENTION_HOURS,
      });
    }

    const parsed = await parseTriggerDelivery(request);
    if (!parsed.ok) {
      const status = parsed.error === "invalid_body" ? 400 : 401;
      return Response.json({ ok: false, error: parsed.error }, { status });
    }

    try {
      const summary = await run72hPurge();
      return Response.json({ ok: true, ...summary });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      return Response.json({ ok: false, error: msg }, { status: 500 });
    }
  },
};
