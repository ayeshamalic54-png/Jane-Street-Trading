import http from "http";
import app from "./app";
import { initWsServer } from "./lib/ws";
import { initDb } from "./lib/initDb";
import { logger } from "./lib/logger";

const rawPort = process.env["PORT"];

if (!rawPort) {
  throw new Error("PORT environment variable is required but was not provided.");
}

const port = Number(rawPort);

if (Number.isNaN(port) || port <= 0) {
  throw new Error(`Invalid PORT value: "${rawPort}"`);
}

process.on("unhandledRejection", (reason) => {
  logger.error({ reason }, "Unhandled Promise Rejection prevented server crash");
});

process.on("uncaughtException", (err) => {
  logger.error({ err }, "Uncaught Exception logged by runtime guard");
});

const server = http.createServer(app);
server.on("error", (err) => {
  logger.error({ err }, "HTTP server error");
});
initWsServer(server);

// Bind HTTP port immediately so Render healthchecks never time out waiting on remote DB migrations
server.listen(port, (err?: Error) => {
  if (err) {
    logger.error({ err }, "Error listening on port");
    process.exit(1);
  }
  logger.info({ port }, "Server listening");
  void initDb().catch((dbErr) => {
    logger.error({ err: dbErr }, "Background initDb check warning (continuing live serve)");
  });
});
