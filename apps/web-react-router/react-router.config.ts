import type { Config } from "@react-router/dev/config";

export default {
  ssr: true,
  // Discover route imports before the first cold browser request invalidates Vite's cache.
  future: { unstable_optimizeDeps: true },
} satisfies Config;
