/** Build a self-contained component test page. No sign-in bypass in the deployed app. */
import { readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import { build } from "vite";
import { WEB_DIR } from "./setup.ts";

export async function previewHtml(fixture = "handbook-fixture.tsx", signedIn = false) {
  const output = await build({
    configFile: false,
    envFile: false,
    logLevel: "error",
    root: WEB_DIR,
    publicDir: false,
    define: { "process.env.NODE_ENV": JSON.stringify("production") },
    esbuild: { jsx: "automatic" },
    resolve: { alias: { "~": resolve(WEB_DIR, "app") } },
    plugins: [
      {
        name: "offline-only",
        enforce: "pre",
        resolveId(id) {
          if (id === "@clerk/react-router") return "\0offline-auth";
        },
        load(id) {
          if (id === "\0offline-auth") return `
            const getToken = async () => null;
            export const useAuth = () => ({ getToken, isSignedIn: ${JSON.stringify(signedIn)} });
            export const useUser = () => ({ user: null });
            export const UserButton = () => null;
          `;
        },
      },
    ],
    build: {
      write: false,
      lib: { entry: resolve(WEB_DIR, "test/e2e", fixture), formats: ["iife"], name: "Screens" },
    },
  });
  const built = Array.isArray(output) ? output[0] : output;
  if (!("output" in built)) throw new Error("Expected Vite output");
  const js = built.output.find((item) => item.type === "chunk");
  const assets = resolve(WEB_DIR, "build/client/assets");
  const css = readFileSync(
    resolve(
      assets,
      readdirSync(assets).find((name) => /^root-.*\.css$/.test(name))!,
    ),
    "utf8",
  );
  if (!js) throw new Error("Missing fixture bundle");
  return (
    '<!DOCTYPE html><meta name="viewport" content="width=device-width,initial-scale=1"><meta charset="utf-8"><style>' +
    css +
    '</style><main id="app" class="mx-auto max-w-4xl p-3"></main><script>' +
    js.code.replace(/<\/script/gi, "<\\/script") +
    "</script>"
  );
}
