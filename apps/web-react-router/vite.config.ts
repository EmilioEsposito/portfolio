/**
 * Vite config with API proxy for development.
 *
 * Dev: This proxy handles /api/* requests during `pnpm dev`.
 * Prod: server.js handles /api/* requests in production.
 *
 * Process environment:
 *   BACKEND_PORT - FastAPI backend port (default: 8000)
 *   VITE_PORT - Vite dev server port (default: 5173)
 *
 * See also: server.js (production proxy), README.md (API proxy docs)
 */
import { reactRouter } from "@react-router/dev/vite";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";
import tsconfigPaths from "vite-tsconfig-paths";

import { isApiProxyAllowed } from "./app/sites/site";

export default defineConfig(() => {
  const env = process.env;
  const backendPort = env.BACKEND_PORT || "8000";
  const vitePort = env.VITE_PORT ? parseInt(env.VITE_PORT, 10) : 5173;

  return {
    envDir: false,
    plugins: [tailwindcss(), reactRouter(), tsconfigPaths()],
    server: {
      port: vitePort,
      proxy: {
        "/api": {
          target: `http://127.0.0.1:${backendPort}`,
          changeOrigin: true,
          secure: false,
          ws: true,
          // Same rule as server.js: a Sernia host reaches only the public
          // showing-bookings API and the team's API paths. Returning false
          // answers 404.
          bypass: (req) => (isApiProxyAllowed(req.headers.host, req.url ?? "") ? undefined : false),
        },
      },
    },
  };
});
