/**
 * The team's pages, signed in, on this machine:
 *
 *   pnpm --filter web-react-router signed-in <pull request number>
 *
 * Runs this checkout's web app with that pull request's preview behind it: its
 * API and its sample data. A one-time sign-in link from the Clerk connector
 * only opens an app on this machine, so it cannot open the preview's address.
 *
 * It needs no secret. The web server checks a session with Clerk's signing
 * keys, which it normally fetches from Clerk's API with the app's secret key.
 * They are public, so a small server here hands them out, and the secret key is
 * made up. The preview's API still checks every request on its own.
 */
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { setTimeout as wait } from "node:timers/promises";

import { WEB_DIR, WEB_PORT, webEnvironment } from "./e2e/setup.ts";

function stop(message: string): never {
  console.error(message);
  process.exit(1);
}

/** Waits up to 90 seconds. The API of a preview that was asleep takes about 20. */
async function untilItAnswers(url: string) {
  for (const start = Date.now(); Date.now() - start < 90_000; await wait(1000)) {
    if (await fetch(url).then((response) => response.ok, () => false)) return;
  }
  stop(`${url} does not answer.`);
}

const pullRequest = process.argv[2] ?? "";
if (!/^[1-9]\d*$/.test(pullRequest)) stop("Usage: pnpm --filter web-react-router signed-in <pull request number>");
const preview = `https://react-router-portfolio-pr-${pullRequest}.up.railway.app`;
const site = `http://localhost:${WEB_PORT}`;
// Another copy would answer in place of this one, with another pull request's data.
if (await fetch(site).then(() => true, () => false)) {
  stop(`Another program answers at ${site}. Stop it, or set E2E_WEB_PORT to a free port.`);
}

// The page names the Clerk application it signs in to. Production's key starts with pk_live_.
const publishableKey = (await (await fetch(`${preview}/team`)).text()).match(/pk_test_[\w+/=]+/)?.[0];
if (!publishableKey) stop(`${preview}/team has no test sign-in. Is the pull request open, and its preview deployed?`);
const clerkHost = Buffer.from(publishableKey.slice("pk_test_".length), "base64").toString().replace(/\$$/, "");
const signingKeys = await (await fetch(`https://${clerkHost}/.well-known/jwks.json`)).text();

const clerkApi = createServer((request, response) => {
  const found = request.url?.split("?")[0] === "/v1/jwks";
  response.writeHead(found ? 200 : 404, { "content-type": "application/json" }).end(found ? signingKeys : "{}");
}).listen(0, "127.0.0.1");
await once(clerkApi, "listening");

await untilItAnswers(`${preview}/api/health`);
/** A cloud session reaches the internet through a proxy with a certificate of its own. */
const proxySettings = Object.fromEntries(
  Object.entries(process.env).filter(([name]) => /^(https?_proxy|no_proxy|node_extra_ca_certs)$/i.test(name)),
);
const web = spawn(process.execPath, ["--use-env-proxy", "server.js"], {
  cwd: WEB_DIR,
  env: {
    ...webEnvironment(), // Not the shell's, which can hold secrets.
    ...proxySettings,
    CLERK_PUBLISHABLE_KEY: publishableKey,
    CLERK_SECRET_KEY: "sk_test_made-up-for-a-look-at-a-preview",
    CLERK_API_URL: `http://127.0.0.1:${(clerkApi.address() as AddressInfo).port}`,
    CUSTOM_RAILWAY_BACKEND_URL: preview,
  },
  stdio: "inherit",
});
for (const signal of ["SIGINT", "SIGTERM"] as const) process.on(signal, () => web.kill(signal));
web.on("exit", (code, signal) => process.exit(code ?? (signal ? 1 : 0)));
process.on("exit", () => web.kill());

await untilItAnswers(`${site}/api/health`);

console.log(`
${site}/team is ready, with the API and sample data of pull request ${pullRequest}.

To sign in, ask the Clerk connector for a test session (create_test_session):
  application   Portfolio PR Previews, development
  user          Preview Tester
  redirect_url  ${site}/team
Open its link in a browser on this machine. It works once and signs in whoever opens it,
so do not print or save it. Stop this command when you are done.
`);
