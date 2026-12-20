/**
 * Custom Express server for React Router v8.
 *
 * API Proxy: Forwards /api/* requests to FastAPI backend.
 * - Docker Compose: LOCAL_DOCKER_COMPOSE=true → http://fastapi:8000 (checked first)
 * - Railway: CUSTOM_RAILWAY_BACKEND_URL
 * - Local: http://127.0.0.1:${BACKEND_PORT} (default: 8000)
 *
 * On a Sernia host (serniacapital.com) the proxy forwards only the public
 * showing-bookings API and the API paths the team's pages (/team) call
 * (TEAM_API_PATHS); see app/sites/site.ts.
 *
 * Environment variables:
 *   BACKEND_PORT - FastAPI backend port for local dev (default: 8000)
 *   SERNIA_PUBLIC_HOSTS - comma-separated hosts that replace the default Sernia hosts
 *   SERNIA_PUBLIC_PAGES_ENABLED - read by the app; see app/sites/site.ts
 *
 * See also: vite.config.ts (dev proxy), README.md, docker-compose.yml
 */
import { createRequestHandler } from "@react-router/express";
import express from "express";
import compression from "compression";
import { pathToFileURL } from "node:url";
// Node strips this module's types at load time (Node 22.18+). The Dockerfile
// copies it next to server.js.
import { isApiProxyAllowed } from "./app/sites/site.ts";

const app = express();

// Compression for all responses
app.use(compression());

// Serve static assets from the client build. A folder there is not a page:
// /team is the team's home page, while build/client/team/ holds its service
// worker and manifest, so a folder never redirects to its trailing slash.
app.use(express.static("build/client", { maxAge: "1h", redirect: false }));

/**
 * Wait until a downstream response can accept more data.
 * Returns false if the browser disconnects while backpressure is active.
 * @param {import("express").Response} res
 */
function waitForDrain(res) {
  if (res.destroyed || res.writableEnded) return Promise.resolve(false);

  return new Promise((resolve) => {
    const cleanup = () => {
      res.off("drain", onDrain);
      res.off("close", onClose);
      res.off("error", onClose);
    };
    const settle = (drained) => {
      cleanup();
      resolve(drained);
    };
    const onDrain = () => settle(true);
    const onClose = () => settle(false);

    res.once("drain", onDrain);
    res.once("close", onClose);
    res.once("error", onClose);

    // Close may have raced with listener registration.
    if (res.destroyed || res.writableEnded) settle(false);
  });
}

/**
 * A request target without its query or fragment, for logs. A query can carry
 * private values, such as the one-time code and state Google sends to the
 * calendar callback, so logs name the path only.
 * @param {string} url
 */
export function pathForLog(url) {
  return String(url).split(/[?#]/, 1)[0];
}

/**
 * A proxy error as one log line: each error in its cause chain, with the
 * request's query taken out wherever the text quotes it.
 * @param {unknown} error
 * @param {string} requestUrl
 */
function describeProxyError(error, requestUrl) {
  const parts = [];
  for (let current = error, depth = 0; current && depth < 4; current = current.cause, depth += 1) {
    const code = typeof current.code === "string" ? ` (${current.code})` : "";
    parts.push(current instanceof Error ? `${current.name}: ${current.message}${code}` : String(current));
    if (!(current instanceof Error)) break;
  }
  const query = String(requestUrl).split("?").slice(1).join("?").split("#")[0];
  let line = parts.join(" <- ");
  if (!query) return line;
  let decoded = query;
  try {
    decoded = decodeURIComponent(query);
  } catch {
    // A malformed escape: the query as received is still taken out.
  }
  for (const form of new Set([query, decoded])) line = line.replaceAll(form, "[query]");
  return line;
}

/**
 * Stream-proxy a request to the backend. The request is forwarded whole; the
 * logs name its method and path only.
 * @param {import("express").Request} req
 * @param {import("express").Response} res
 * @param {string} targetUrl
 * @param {string} logTag
 */
export async function proxyToBackend(req, res, targetUrl, logTag) {
  const loggedRequest = `${req.method} ${pathForLog(req.originalUrl)}`;
  console.log(`[${logTag}] ${loggedRequest}`);

  // Keep aligned with PublicAIGuard.PUBLIC_PATHS. Operational conversations
  // deliberately keep draining after disconnect so persistence can finish.
  const publicInferencePaths = new Set([
    "/api/ai-demos/chat-emilio",
    "/api/ai-demos/chat-weather",
    "/api/ai-demos/multi-agent-chat",
  ]);
  const pathname = req.originalUrl.split("?")[0].replace(/\/+$/, "");
  const controller = req.method === "POST" && publicInferencePaths.has(pathname)
    ? new AbortController() : undefined;
  let reader;
  const cancelPublicInference = () => {
    if (!controller || res.writableEnded) return;
    controller.abort();
    void reader?.cancel().catch(() => {});
  };
  if (controller) {
    res.once("close", cancelPublicInference);
    res.once("error", cancelPublicInference);
    req.once("aborted", cancelPublicInference);
    if (res.destroyed || req.aborted) cancelPublicInference();
  }


  try {
    const headers = { ...req.headers };
    delete headers.host;

    const response = await fetch(targetUrl, {
      // The browser must return to team settings and drop its one-use OAuth cookie.
      ...(pathname === "/api/sernia-ai/agent-messaging/callback" ? { redirect: "manual" } : {}),
      method: req.method,
      headers,
      body: ["GET", "HEAD"].includes(req.method) ? undefined : req,
      duplex: "half",
      signal: controller?.signal,
    });

    for (const [key, value] of response.headers.entries()) {
      if (!["content-encoding", "transfer-encoding", "content-length"].includes(key.toLowerCase())) {
        res.setHeader(key, value);
      }
    }

    res.status(response.status);
    res.flushHeaders?.();

    if (response.body) {
      reader = response.body.getReader();
      if (controller?.signal.aborted) await reader.cancel();
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          // Public inference is cancelled by the close listener. Operational
          // requests keep draining so the backend can persist conversations.
          if (res.destroyed || res.writableEnded) continue;

          if (!res.write(value) && !(await waitForDrain(res))) continue;
          if (!res.destroyed && !res.writableEnded) res.flush?.();
        }

        if (!res.destroyed && !res.writableEnded) {
          res.end();
        }
      } finally {
        reader.releaseLock();
      }
    } else {
      res.end();
    }
  } catch (error) {
    if (controller?.signal.aborted) return;
    console.error(`[${logTag}] Error proxying ${loggedRequest}: ${describeProxyError(error, req.originalUrl)}`);
    if (!res.headersSent) {
      res.status(502).json({
        error: "Proxy Error",
        detail: error instanceof Error ? error.message : "Unknown error",
      });
    } else if (!res.destroyed && !res.writableEnded) {
      // Headers (and possibly part of an SSE response) are already on the
      // wire, so an HTTP error body is no longer valid. Terminate the socket
      // to make the browser's fetch fail instead of hanging indefinitely.
      res.destroy();
    }
  } finally {
    if (controller) {
      res.off("close", cancelPublicInference);
      res.off("error", cancelPublicInference);
      req.off("aborted", cancelPublicInference);
    }
  }
}

/**
 * A Sernia host reaches only the public showing-bookings API and the team's
 * API paths; other hosts reach every /api path, as before.
 * @param {import("express").Request} req
 * @param {import("express").Response} res
 * @param {import("express").NextFunction} next
 */
export function serniaApiGuard(req, res, next) {
  if (isApiProxyAllowed(req.headers.host, req.originalUrl)) {
    next();
    return;
  }
  res.status(404).json({ detail: "Not Found" });
}

// API Proxy: Forward /api/* requests to the backend
app.use("/api", serniaApiGuard, async (req, res) => {
  const backendUrl = getBackendUrl();
  const targetUrl = `${backendUrl}${req.originalUrl}`;
  await proxyToBackend(req, res, targetUrl, "API Proxy");
});

// React Router handler for all other requests
app.all(
  "*",
  createRequestHandler({
    build: () => import("./build/server/index.js"),
  })
);

function getBackendUrl() {
  // Docker Compose (set in docker-compose.yml) - check first to override env_file
  if (process.env.LOCAL_DOCKER_COMPOSE) {
    return "http://fastapi:8000";
  }

  // Railway
  if (process.env.CUSTOM_RAILWAY_BACKEND_URL) {
    return process.env.CUSTOM_RAILWAY_BACKEND_URL;
  }

  // Local development (supports worktree port isolation)
  const backendPort = process.env.BACKEND_PORT || "8000";
  return `http://127.0.0.1:${backendPort}`;
}

const port = process.env.PORT || 5173;

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  app.listen(port, () => {
    console.log(`Server listening on port ${port}`);
    console.log(`Backend URL: ${getBackendUrl()}`);
  });
}
