// =============================================================================
// Blog Monetization Worker — single Worker, six concerns.
//  - fetch()     : routes API endpoints + proxies/injects into Pages HTML
//  - scheduled() : Cron-triggered abandoned-cart scan (Task 6)
// =============================================================================
import { CONFIG } from "../config.js";
import { detectCountry, detectRegion } from "./lib/geo.js";
import { getVisitor, buildCookie } from "./lib/session.js";
import { bump, bumpDim } from "./lib/kv.js";
import { readSecret, isConfigured, tokensMatch, bearerToken } from "./lib/secrets.js";

import { pickProduct, renderProductCard, shopifyUrl } from "./handlers/products.js";
import { renderPopup, classifyCategory, handleLead } from "./handlers/popup.js";
import { pickNetwork, renderAdSlot } from "./handlers/ads.js";
import { handleVideoPage, handleVideoUpsert } from "./handlers/videoPage.js";
import { handleTrack, handleDashboard } from "./handlers/analytics.js";
import { scanAbandonedCarts, markCartView, markPurchased } from "./handlers/cart.js";
import { PRODUCTS } from "../config.js";

export default {
  async fetch(request, env, ctx) {
    try {
      return await route(request, env, ctx);
    } catch (err) {
      console.log(`unhandled error: ${err && err.stack ? err.stack : err}`);
      // On any failure, fall back to the raw origin so the site never breaks.
      return proxyRaw(request);
    }
  },

  // Cron trigger -> abandoned cart scan.
  async scheduled(event, env, ctx) {
    ctx.waitUntil(scanAbandonedCarts(env));
  },
};

// Last-resort passthrough. Preserves the query string (the old version dropped
// it) and never throws, so a single bad cookie cannot take the page down.
async function proxyRaw(request) {
  try {
    const url = new URL(request.url);
    const target = CONFIG.ORIGIN + url.pathname + url.search;
    const method = request.method;
    const headers = new Headers(request.headers);
    headers.delete("Host");
    const init = { method, headers, redirect: "manual" };
    if (method !== "GET" && method !== "HEAD") {
      // The body may already be consumed by the failed route; cloning is safe
      // only if it has not been read.
      try {
        init.body = request.clone().body;
      } catch {
        return new Response("Bad gateway", { status: 502, headers: { "Cache-Control": "no-store" } });
      }
    }
    return await fetch(target, init);
  } catch (err) {
    console.log(`origin fallback failed: ${err}`);
    return new Response("Bad gateway", { status: 502, headers: { "Cache-Control": "no-store" } });
  }
}

async function route(request, env, ctx) {
  const url = new URL(request.url);
  const path = url.pathname;
  const { visitorId, isNew } = getVisitor(request);

  // ---- API endpoints -------------------------------------------------------
  if (path === "/mz/track") return withVid(await handleTrack(request, env, ctx, visitorId), visitorId, isNew);
  if (path === "/mz/lead") {
    if (request.method !== "POST") return methodNotAllowed(["POST"]);
    const resp = await handleLead(request, env, visitorId); // also attaches email to cart
    if (resp.status === 200) ctx.waitUntil(bump(env, "lead"));
    return withVid(resp, visitorId, isNew);
  }
  if (path === "/mz/click") return handleClickRedirect(request, env, ctx, visitorId, isNew);
  if (path === "/mz/purchased") return handlePurchased(request, env, ctx, url, visitorId);
  if (path === "/analytics/dashboard") return handleDashboard(request, env);
  if (path === "/mz/video-upsert") return handleVideoUpsert(request, env);

  // ---- Video landing pages (Task 3) ---------------------------------------
  if (path.startsWith("/video/")) {
    const videoId = path.slice("/video/".length).split("/")[0];
    if (videoId) return withVid(await handleVideoPage(request, env, ctx, videoId), visitorId, isNew);
  }

  // ---- Everything else: proxy origin + inject (Tasks 1, 2, 4) --------------
  return proxyAndInject(request, env, ctx, visitorId, isNew);
}

// Redirect /mz/click -> real Shopify URL, logging the click + starting a cart timer.
async function handleClickRedirect(request, env, ctx, visitorId, isNew) {
  const url = new URL(request.url);
  const pid = url.searchParams.get("pid");
  const ctxLabel = url.searchParams.get("ctx") || "page";
  const product = PRODUCTS.find((p) => p.id === pid);
  const dest = product ? shopifyUrl(product) : `https://${CONFIG.SHOPIFY_STORE}`;

  ctx.waitUntil(
    Promise.all([
      bump(env, "product_click"),
      pid ? bumpDim(env, "product", pid) : Promise.resolve(),
      pid ? bumpDim(env, "product_ctx", `${pid}:${ctxLabel}`) : Promise.resolve(),
      pid ? markCartView(env, visitorId, pid) : Promise.resolve(),
    ])
  );

  const resp = Response.redirect(dest, 302);
  return withVid(resp, visitorId, isNew);
}

// GET/POST /mz/purchased?vid=<visitorId> — Shopify order webhook target.
// Requires the same shared secret as the ingest endpoint; without it anyone
// could clear another visitor's abandoned-cart recovery record.
async function handlePurchased(request, env, ctx, url, visitorId) {
  const expected = readSecret(env, "INGEST_TOKEN", CONFIG.INGEST_TOKEN);
  if (!isConfigured(expected)) {
    return new Response("purchase tracking is not configured", {
      status: 503,
      headers: { "Cache-Control": "no-store" },
    });
  }
  const provided = bearerToken(request) || url.searchParams.get("token") || "";
  if (!tokensMatch(provided, expected)) {
    return new Response("unauthorized", { status: 401, headers: { "Cache-Control": "no-store" } });
  }
  const vid = url.searchParams.get("vid") || visitorId;
  ctx.waitUntil(markPurchased(env, vid));
  return new Response("ok", { headers: { "Cache-Control": "no-store" } });
}

function methodNotAllowed(allowed) {
  return new Response("Method not allowed", {
    status: 405,
    headers: { Allow: allowed.join(", "), "Cache-Control": "no-store" },
  });
}

// Fetch the page from origin and inject components via HTMLRewriter.
async function proxyAndInject(request, env, ctx, visitorId, isNew) {
  const url = new URL(request.url);
  const originReq = new Request(CONFIG.ORIGIN + url.pathname + url.search, request);
  const originResp = await fetch(originReq);

  const ctype = originResp.headers.get("Content-Type") || "";
  if (!ctype.includes("text/html")) return originResp; // assets pass straight through

  const country = detectCountry(request);
  const region = detectRegion(country);
  const category = classifyCategory(url.pathname);

  // Per-visitor ad view counter (drives rotation).
  let viewCount = 0;
  try {
    viewCount = parseInt((await env.MZ_SESSIONS.get(`views:${visitorId}`)) || "0", 10) || 0;
    ctx.waitUntil(env.MZ_SESSIONS.put(`views:${visitorId}`, String(viewCount + 1), { expirationTtl: CONFIG.SESSION_TTL_SECONDS }));
  } catch (err) {
    console.log(`view counter failed: ${err}`);
  }

  const product = await pickProduct(env, region, visitorId);
  const network = pickNetwork(region, viewCount);

  ctx.waitUntil(Promise.all([bump(env, "pageview"), bumpDim(env, "country", country)]));

  const injection =
    `\n<!-- monetization -->\n` +
    `<div class="mz-injected">` +
    renderAdSlot(region, network) +
    renderProductCard(product, `page:${category}`) +
    `</div>` +
    renderPopup(category) +
    cartClickScript();

  const rewriter = new HTMLRewriter().on("body", {
    element(el) {
      el.append(injection, { html: true });
    },
  });

  const out = new Response(rewriter.transform(originResp).body, originResp);
  // Body length changed after injection — drop the stale length header.
  out.headers.delete("Content-Length");
  // Don't let the CDN cache a per-visitor injected page.
  out.headers.set("Cache-Control", "private, no-store");
  return withVid(out, visitorId, isNew);
}

// Client script: any click on a link to the Shopify store counts as a cart view.
function cartClickScript() {
  return `
<script>
(function(){
  document.addEventListener('click', function(e){
    var a=e.target.closest && e.target.closest('a');
    if(!a || !a.href) return;
    if(a.href.indexOf(${JSON.stringify(CONFIG.SHOPIFY_STORE)})>-1){
      try{ navigator.sendBeacon('/mz/track', JSON.stringify({type:'cart_view'})); }catch(_){}
    }
  }, true);
})();
</script>`;
}

// Attach the visitor-id cookie to any response when the visitor is new.
function withVid(resp, visitorId, isNew) {
  if (!isNew || !resp) return resp;
  const r = new Response(resp.body, resp);
  r.headers.append("Set-Cookie", buildCookie("mz_vid", visitorId, CONFIG.SESSION_TTL_SECONDS * 30));
  return r;
}
