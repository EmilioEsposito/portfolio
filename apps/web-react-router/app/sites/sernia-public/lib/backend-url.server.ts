/**
 * Where a route loader on the server reaches the API: the same backend the
 * /api proxy in server.js forwards to. Use CUSTOM_RAILWAY_BACKEND_URL
 * on Railway and the local BACKEND_PORT in development.
 */
export function backendUrl(): string {
  if (process.env.CUSTOM_RAILWAY_BACKEND_URL) return process.env.CUSTOM_RAILWAY_BACKEND_URL.replace(/\/+$/, "");
  return `http://127.0.0.1:${process.env.BACKEND_PORT || "8000"}`;
}
