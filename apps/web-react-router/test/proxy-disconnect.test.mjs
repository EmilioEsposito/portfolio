import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import test from "node:test";
import { proxyToBackend } from "../server.js";

function request(path) {
  return Object.assign(new EventEmitter(), { method: "POST", originalUrl: path, headers: {} });
}
function response() {
  return Object.assign(new EventEmitter(), {
    destroyed: false, writableEnded: false, headersSent: false,
    setHeader() {}, status() { return this; },
    flushHeaders() { this.headersSent = true; },
    write() { return true; }, end() { this.writableEnded = true; },
    disconnect() { this.destroyed = true; this.emit("close"); },
  });
}

test("operational conversations still drain upstream after browser disconnect", async (t) => {
  let upstream;
  let cancelled = false;
  let signal;
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    signal = options.signal;
    return new Response(new ReadableStream({
      start(controller) { upstream = controller; },
      cancel() { cancelled = true; },
    }));
  });
  const res = response();
  const proxy = proxyToBackend(request("/api/sernia-ai/chat"), res, "https://backend.test", "test");
  res.disconnect();
  upstream.enqueue(new TextEncoder().encode("persist me"));
  upstream.close();
  await proxy;
  assert.equal(signal, undefined);
  assert.equal(cancelled, false);
});
