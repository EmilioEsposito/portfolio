const assert = require("node:assert/strict");
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

test("Expo ignores old files, selects only public settings, and requires explicit release inputs", t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "expo-config-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const app = path.join(root, "apps/my-expo-app");
  fs.mkdirSync(app, { recursive: true });
  fs.copyFileSync(path.resolve(__dirname, "../../apps/my-expo-app/app.config.js"), path.join(app, "app.config.js"));
  fs.writeFileSync(path.join(root, ".env"), "EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY=pk_test_stale\\nCUSTOM_RAILWAY_BACKEND_URL=https://stale.example\\n");
  fs.mkdirSync(path.join(root, ".local"));
  const expo = { EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY: "pk_test_dev", CUSTOM_RAILWAY_BACKEND_URL: "https://dev.example" };
  fs.writeFileSync(path.join(root, ".local/dev-settings.json"), JSON.stringify({
    expo: { ...expo, UNEXPECTED: "private" }, api: { CLERK_SECRET_KEY: "private" },
  }));
  const git = (...args) => execFileSync("git", args, { cwd: root, env: { PATH: process.env.PATH }, stdio: "ignore" });
  git("init", "-q");
  const config = env => spawnSync(process.execPath, ["-p", 'JSON.stringify(require("./app.config.js").expo.extra)'], {
    cwd: app, encoding: "utf8", env: { PATH: process.env.PATH, ...env },
  });
  assert.equal(config({}).status, 1);
  git("config", "--local", "portfolio.devConfigSource", "1password");
  const local = config({});
  assert.equal(local.status, 0);
  assert.equal(JSON.parse(local.stdout).clerkPublishableKey, expo.EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY);
  assert.equal(JSON.parse(local.stdout).apiBaseUrl, expo.CUSTOM_RAILWAY_BACKEND_URL);
  assert.doesNotMatch(local.stdout, /private|stale/);
  const release = { EAS_BUILD_PROFILE: "production" };
  assert.equal(config(release).status, 1);
  assert.equal(config({ ...release, ...expo }).status, 0);
  assert.equal(config({ DEV_CONFIG_SOURCE: "local" }).status, 1);
  assert.equal(config({ CODEX_CLOUD: "1", DEV_CONFIG_SOURCE: "1password" }).status, 1);
});

test("Metro watches only mobile sources and dependencies", () => {
  const root = path.resolve(__dirname, "../..");
  const app = path.join(root, "apps/my-expo-app");
  const config = require(path.join(app, "metro.config.js"));
  assert.equal(config.projectRoot, app);
  assert.deepEqual(new Set(config.watchFolders), new Set([
    path.join(root, "packages/ui"),
    path.join(root, "packages/features"),
    path.join(root, "node_modules"),
  ]));
  const blocked = file => [config.resolver.blockList].flat().some(pattern => pattern.test(file));
  assert.ok(blocked(path.join(app, ".local", "fixture.json")));
  assert.ok(blocked(path.join(app, "__tests__", "fixture.js")));
  assert.ok(!blocked(path.join(app, "app", "index.tsx")));
});
