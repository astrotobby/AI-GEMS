// TASK 5 — Tracking beacon + analytics dashboard endpoint.
import { CONFIG } from "../../config.js";
import { bump, bumpDim, logEvent, sumMetric, topDim, safeSegment } from "../lib/kv.js";
import { readSecret, isConfigured, tokensMatch, bearerToken } from "../lib/secrets.js";
import { markCartView } from "./cart.js";

// Only these beacon types are counted. An open beacon endpoint that accepts any
// string lets a client mint unlimited KV keys and inflate the dashboard.
const BEACON_TYPES = new Set([
  "pageview",
  "ad_impression",
  "ad_fallback",
  "ad_click",
  "product_click",
  "cart_view",
  "video_view",
]);

const MAX_BEACON_BYTES = 2048;

function dashboardToken(env) {
  return readSecret(env, "DASHBOARD_TOKEN", CONFIG.DASHBOARD_TOKEN);
}

// POST /mz/track — generic beacon. Body: { type, ... }.
// Accepts the BEACON_TYPES above (plus optional pid/network/videoId).
export async function handleTrack(request, env, ctx, visitorId) {
  let body = {};
  try {
    const text = await request.text(); // sendBeacon sends text/plain
    if (text.length > MAX_BEACON_BYTES) return new Response("ok");
    body = text ? JSON.parse(text) : {};
  } catch {
    body = {};
  }
  const type = safeSegment(body.type, 40);
  if (!type || !BEACON_TYPES.has(type)) return new Response("ok"); // never error a beacon

  const jobs = [bump(env, type)];
  const network = safeSegment(body.network, 32);
  const pid = safeSegment(body.pid, 32);
  const videoId = safeSegment(body.videoId, 64);
  if (network) jobs.push(bumpDim(env, "network", `${network}:${type}`));
  if (pid) jobs.push(bumpDim(env, "product", pid));
  if (videoId) jobs.push(bumpDim(env, "video", videoId));
  jobs.push(
    logEvent(
      env,
      type,
      {
        visitorId,
        network: network || undefined,
        pid: pid || undefined,
        videoId: videoId || undefined,
      },
      CONFIG.EVENT_KV_TTL_SECONDS
    )
  );

  // A product view starts an abandoned-cart timer.
  if (type === "cart_view" && pid) {
    jobs.push(markCartView(env, visitorId, pid));
  }

  ctx.waitUntil(Promise.all(jobs));
  return new Response("ok", { headers: { "Cache-Control": "no-store" } });
}

// GET /analytics/dashboard?days=7  -> JSON metrics
// Auth: Authorization: Bearer <DASHBOARD_TOKEN> (also accepts ?token= for the
// existing make.com module). Fails closed when the token was never configured.
export async function handleDashboard(request, env) {
  const url = new URL(request.url);
  const expected = dashboardToken(env);
  if (!isConfigured(expected)) {
    return json(
      { ok: false, error: "dashboard_token_not_configured" },
      503
    );
  }
  const provided = bearerToken(request) || url.searchParams.get("token") || "";
  if (!tokensMatch(provided, expected)) {
    return json({ ok: false, error: "unauthorized" }, 401);
  }

  const requested = parseInt(url.searchParams.get("days") || "7", 10);
  const days = Math.min(Math.max(Number.isFinite(requested) ? requested : 7, 1), 90);

  const [pageviews, productClicks, leads, adClicks, adImpr, videoViews, cartViews, cartRecovered] =
    await Promise.all([
      sumMetric(env, "pageview", days),
      sumMetric(env, "product_click", days),
      sumMetric(env, "lead", days),
      sumMetric(env, "ad_click", days),
      sumMetric(env, "ad_impression", days),
      sumMetric(env, "video_view", days),
      sumMetric(env, "cart_view", days),
      sumMetric(env, "cart_recovered", days),
    ]);

  const [topProducts, topVideos, networkStats] = await Promise.all([
    topDim(env, "product", days, 10),
    topDim(env, "video", days, 10),
    topDim(env, "network", days, 20),
  ]);

  const pv = pageviews.total || 0;
  const rate = (n) => (pv ? +((n / pv) * 100).toFixed(2) : 0);

  return json({
    ok: true,
    window_days: days,
    generated_at: new Date().toISOString(),
    totals: {
      pageviews: pv,
      product_clicks: productClicks.total,
      email_signups: leads.total,
      ad_impressions: adImpr.total,
      ad_clicks: adClicks.total,
      video_views: videoViews.total,
      cart_views: cartViews.total,
      carts_recovered: cartRecovered.total,
    },
    conversion: {
      product_ctr_pct: rate(productClicks.total),
      signup_rate_pct: rate(leads.total),
      ad_ctr_pct: adImpr.total ? +((adClicks.total / adImpr.total) * 100).toFixed(2) : 0,
      cart_recovery_rate_pct: cartViews.total
        ? +((cartRecovered.total / cartViews.total) * 100).toFixed(2)
        : 0,
    },
    top_products: topProducts,
    top_videos: topVideos,
    ad_networks: networkStats,
    daily: { pageviews: pageviews.byDay, product_clicks: productClicks.byDay, signups: leads.byDay },
  });
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj, null, 2), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}
