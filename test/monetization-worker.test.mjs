// test/monetization-worker.test.mjs
//
// Dependency-free Worker tests: `npm test` (node --test).
// Covers the security/correctness paths that used to be manual-only:
//   * dashboard + ingest auth fail closed on placeholders
//   * JSON-LD cannot be broken out of with an ingested </script> title
//   * malformed cookies do not disable injection
//   * the origin fallback keeps the query string
//   * analytics reads are parallel and dimension keys are sanitised
//   * cart recovery links point at the product, not the store root
import test from "node:test";
import assert from "node:assert/strict";

import { parseCookies, getVisitor, isValidVisitorId } from "../src/lib/session.js";
import { sumMetric, bumpDim } from "../src/lib/kv.js";
import { handleDashboard } from "../src/handlers/analytics.js";
import { handleVideoPage, handleVideoUpsert, jsonForScript } from "../src/handlers/videoPage.js";
import { handleLead } from "../src/handlers/popup.js";
import { cartProductUrl } from "../src/handlers/cart.js";
import worker from "../src/index.js";

function fakeKV(seed = {}) {
  const store = new Map(Object.entries(seed));
  return {
    store,
    async get(key) {
      return store.has(key) ? store.get(key) : null;
    },
    async put(key, value) {
      store.set(key, String(value));
    },
    async list({ prefix = "" } = {}) {
      return {
        keys: [...store.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })),
        list_complete: true,
      };
    },
  };
}

function makeEnv(overrides = {}) {
  return {
    MZ_ANALYTICS: fakeKV(),
    MZ_SESSIONS: fakeKV(),
    MZ_CARTS: fakeKV(),
    MZ_VIDEOS: fakeKV(),
    MZ_LEADS: fakeKV(),
    ...overrides,
  };
}

const ctx = { waitUntil() {} };

// ---------------------------------------------------------------- dashboard

test("dashboard fails closed while the token is still a committed placeholder", async () => {
  const env = makeEnv();
  const res = await handleDashboard(
    new Request("https://example.com/analytics/dashboard?token=REPLACE_WITH_LONG_RANDOM_STRING"),
    env
  );
  assert.equal(res.status, 503);
  assert.equal((await res.json()).error, "dashboard_token_not_configured");
});

test("dashboard rejects a wrong token and accepts the configured one", async () => {
  const env = makeEnv({ DASHBOARD_TOKEN: "s3cret-token" });
  const denied = await handleDashboard(
    new Request("https://example.com/analytics/dashboard?token=nope"),
    env
  );
  assert.equal(denied.status, 401);

  const viaQuery = await handleDashboard(
    new Request("https://example.com/analytics/dashboard?token=s3cret-token&days=2"),
    env
  );
  assert.equal(viaQuery.status, 200);

  const viaHeader = await handleDashboard(
    new Request("https://example.com/analytics/dashboard", {
      headers: { Authorization: "Bearer s3cret-token" },
    }),
    env
  );
  assert.equal(viaHeader.status, 200);
});

test("dashboard clamps an out-of-range window to something readable", async () => {
  const env = makeEnv({ DASHBOARD_TOKEN: "t" });
  const res = await handleDashboard(
    new Request("https://example.com/analytics/dashboard?token=t&days=9999"),
    env
  );
  assert.equal((await res.json()).window_days, 90);
});

// ---------------------------------------------------------------- analytics

test("sumMetric reads every day in parallel and totalises", async () => {
  const kv = fakeKV();
  let inFlight = 0;
  let maxInFlight = 0;
  const original = kv.get;
  const today = new Date().toISOString().slice(0, 10);
  kv.get = async (key) => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise((resolve) => setTimeout(resolve, 1));
    inFlight -= 1;
    return original(key);
  };
  kv.store.set(`stat:pageview:${today}`, "4");

  const result = await sumMetric({ MZ_ANALYTICS: kv }, "pageview", 5);
  assert.equal(result.total, 4);
  assert.equal(Object.keys(result.byDay).length, 5);
  assert.ok(maxInFlight > 1, "reads should be issued concurrently, not sequentially");
});

test("bumpDim sanitises the dimension before it becomes a KV key", async () => {
  const kv = fakeKV();
  await bumpDim({ MZ_ANALYTICS: kv }, "network", "adsterra:ad click/%20<script>");
  const keys = [...kv.store.keys()];
  assert.equal(keys.length, 1);
  assert.match(keys[0], /^dim:network:adsterra:ad-click-20-script:[0-9-]+$/);
});

// ---------------------------------------------------------------- video pages

test("jsonForScript cannot be broken out of a script element", () => {
  const payload = jsonForScript({ name: "</script><img src=x onerror=alert(1)>" });
  assert.ok(!payload.includes("</script>"));
  assert.ok(payload.includes("\\u003c/script"));
});

test("an ingested title containing a closing script tag is escaped in the page", async () => {
  const env = makeEnv({
    MZ_VIDEOS: fakeKV({
      "video:evil": JSON.stringify({
        youtubeId: "dQw4w9WgXcQ",
        title: "</script><img src=x onerror=alert(1)>",
        summary: "ok",
        productIds: [],
      }),
    }),
  });
  const res = await handleVideoPage(
    new Request("https://example.com/video/evil"),
    env,
    ctx,
    "evil"
  );
  const html = await res.text();
  assert.ok(!html.includes("</script><img src=x"), "raw breakout must not survive");
  assert.ok(html.includes("\\u003c/script"));
});

test("video page rejects a slug that is not slug-shaped", async () => {
  const res = await handleVideoPage(
    new Request("https://example.com/video/x"),
    makeEnv(),
    ctx,
    "../../etc/passwd"
  );
  assert.equal(res.status, 404);
});

test("video upsert requires the configured token and a real YouTube id", async () => {
  const unconfigured = await handleVideoUpsert(
    new Request("https://example.com/mz/video-upsert", {
      method: "POST",
      headers: { Authorization: "Bearer REPLACE_WITH_DIFFERENT_LONG_RANDOM_STRING" },
      body: JSON.stringify({ youtubeId: "dQw4w9WgXcQ", title: "T" }),
    }),
    makeEnv()
  );
  assert.equal(unconfigured.status, 401);

  const env = makeEnv({ INGEST_TOKEN: "ingest" });
  const badId = await handleVideoUpsert(
    new Request("https://example.com/mz/video-upsert", {
      method: "POST",
      headers: { Authorization: "Bearer ingest" },
      body: JSON.stringify({ youtubeId: '"><script>', title: "T" }),
    }),
    env
  );
  assert.equal(badId.status, 400);

  const ok = await handleVideoUpsert(
    new Request("https://example.com/mz/video-upsert", {
      method: "POST",
      headers: { Authorization: "Bearer ingest" },
      body: JSON.stringify({ youtubeId: "dQw4w9WgXcQ", title: "My Video", productIds: "p1,p3" }),
    }),
    env
  );
  assert.equal(ok.status, 200);
  assert.equal((await ok.json()).videoId, "my-video");
});

// ---------------------------------------------------------------- sessions

test("a malformed or junk cookie never breaks the request", () => {
  const cookies = parseCookies(
    new Request("https://example.com/", { headers: { Cookie: "mz_vid=%; other=1" } })
  );
  assert.equal(cookies.other, "1");
  assert.equal(cookies.mz_vid, undefined);

  const junk = getVisitor(new Request("https://example.com/", { headers: { Cookie: "mz_vid=../../x" } }));
  assert.equal(junk.isNew, true);
  assert.ok(isValidVisitorId(junk.visitorId));

  const reused = getVisitor(
    new Request("https://example.com/", {
      headers: { Cookie: "mz_vid=11111111-2222-3333-4444-555555555555" },
    })
  );
  assert.equal(reused.isNew, false);
  assert.equal(reused.visitorId, "11111111-2222-3333-4444-555555555555");
});

// ---------------------------------------------------------------- routing

test("the origin fallback preserves the query string", async () => {
  const seen = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (target) => {
    seen.push(typeof target === "string" ? target : target.url);
    return new Response("origin", { status: 200 });
  };
  try {
    // HTMLRewriter does not exist under Node, so the proxy path throws and the
    // request lands in the last-resort fallback.
    const res = await worker.fetch(
      new Request("https://astrotobby.site/posts/hello?utm_source=x&page=2"),
      makeEnv(),
      ctx
    );
    assert.equal(res.status, 200);
    assert.equal(seen.length, 1);
    assert.ok(seen[0].endsWith("/posts/hello?utm_source=x&page=2"), seen[0]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("/mz/purchased rejects unauthenticated callers and accepts the shared token", async () => {
  const unconfigured = await worker.fetch(
    new Request("https://astrotobby.site/mz/purchased?vid=abc"),
    makeEnv(),
    ctx
  );
  assert.equal(unconfigured.status, 503);

  const env = makeEnv({ INGEST_TOKEN: "ingest" });
  const denied = await worker.fetch(
    new Request("https://astrotobby.site/mz/purchased?vid=abc"),
    env,
    ctx
  );
  assert.equal(denied.status, 401);

  const allowed = await worker.fetch(
    new Request("https://astrotobby.site/mz/purchased?vid=abc&token=ingest"),
    env,
    ctx
  );
  assert.equal(allowed.status, 200);
});

// ---------------------------------------------------------------- cart

test("cart recovery points at the product page, not the store root", () => {
  const url = cartProductUrl("p1");
  assert.equal(url, "https://your-store.myshopify.com/products/crypto-starter-pack");
  assert.equal(cartProductUrl("does-not-exist"), "https://your-store.myshopify.com/");
});

// ---------------------------------------------------------------- leads

test("lead capture bounds and strips fields that reach the email template", async () => {
  const env = makeEnv();
  const res = await handleLead(
    new Request("https://example.com/mz/lead", {
      method: "POST",
      body: JSON.stringify({
        email: "Reader@Example.COM ",
        category: "blog\u0000\nAdmin: click here",
        path: "/posts/" + "x".repeat(1000),
      }),
    }),
    env,
    "11111111-2222-3333-4444-555555555555"
  );
  assert.equal(res.status, 200);
  const stored = JSON.parse(env.MZ_LEADS.store.get("lead:reader@example.com"));
  assert.equal(stored.email, "reader@example.com");
  assert.ok(!stored.category.includes("\u0000"));
  assert.ok(!stored.category.includes("\n"));
  assert.ok(stored.category.length <= 40);
  assert.ok(stored.path.length <= 300);
});

test("lead capture rejects a non-POST and an invalid address", async () => {
  const get = await handleLead(
    new Request("https://example.com/mz/lead", { method: "GET" }),
    makeEnv(),
    "vid"
  );
  assert.equal(get.status, 400);

  const bad = await handleLead(
    new Request("https://example.com/mz/lead", {
      method: "POST",
      body: JSON.stringify({ email: "not-an-email" }),
    }),
    makeEnv(),
    "vid"
  );
  assert.equal(bad.status, 400);
});
