import { sql } from "drizzle-orm";
import { db } from "@workspace/db";

let signalTrackingEnsured = false;

/** Idempotently ensures TP1 partial tracking and exit-reason columns exist on signals. */
export async function ensureSignalTrackingColumns(): Promise<void> {
  if (signalTrackingEnsured) return;
  await db.execute(sql`
    ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1 NUMERIC(15, 5) DEFAULT NULL;
    ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit BOOLEAN DEFAULT FALSE;
    ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_profit NUMERIC(15, 2) DEFAULT NULL;
    ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit_at TIMESTAMP DEFAULT NULL;
    ALTER TABLE signals ADD COLUMN IF NOT EXISTS exit_reason VARCHAR(160) DEFAULT NULL;
  `);
  signalTrackingEnsured = true;
}
