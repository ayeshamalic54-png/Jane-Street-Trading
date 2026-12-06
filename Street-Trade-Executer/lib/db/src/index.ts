import { drizzle } from "drizzle-orm/node-postgres";
import pg from "pg";
import * as schema from "./schema";

export * from "./schema";

// Parse timestamp without timezone (type OID 1114) as UTC
pg.types.setTypeParser(1114, (str) => new Date(str + " UTC"));

const connectionString = process.env.DATABASE_URL;

export const pool = new pg.Pool({
  connectionString,
});

export const db = drizzle(pool, { schema });
