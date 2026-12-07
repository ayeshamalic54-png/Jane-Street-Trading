import { drizzle } from "drizzle-orm/node-postgres";
import pg from "pg";
import * as schema from "./schema";

export * from "./schema";

// Parse timestamp without timezone (type OID 1114) as UTC
pg.types.setTypeParser(1114, (str) => new Date(str + " UTC"));

const connectionString = process.env.DATABASE_URL;

export const pool = new pg.Pool({
  connectionString,
  max: 10,
  idleTimeoutMillis: 20_000,
  connectionTimeoutMillis: 10_000,
  keepAlive: true,
});

// Prevent Neon serverless idle socket resets from throwing unhandled EventEmitter errors and crashing Node
pool.on("error", (err) => {
  console.error("[PG Pool] Unexpected idle client error (auto-recovered):", err?.message || err);
});

export const db = drizzle(pool, { schema });
