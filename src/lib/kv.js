// kv.js — analytics primitives over KV.
//
// NOTE ON CONSISTENCY: Workers KV is eventually consistent and has no atomic
// increment. The read-modify-write counter below is fine at blog scale
// (thousands of views/day). If you grow past that, move counters to
// Cloudflare Analytics Engine or a Durable Object — see README "Scaling".
//
// NOTE ON SUBREQUESTS: every KV get/list counts against the Worker subrequest
// limit (50 on the free plan). Read counters are therefore fetched in parallel
// and dimension scans are bounded, so one dashboard request cannot exhaust the
// budget or stall the isolate.

const MAX_DIMENSION_KEYS = 2000;
const READ_BATCH = 50;

const todayKey = () => new Date().toISOString().slice(0, 10); // YYYY-MM-DD
const DAY_MS = 86400000;

// KV keys are attacker-adjacent input on the tracking beacon, so every segment
// is normalised before it becomes part of a key.
export function safeSegment(value, maxLength = 64) {
  return String(value == null ? "" : value)
    .toLowerCase()
    .replace(/[^a-z0-9._:-]+/g, "-")
    .replace(/-{2,}/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "")
    .slice(0, maxLength);
}

// Increment a daily counter, e.g. bump(env, "pageview") -> stat:pageview:2026-06-15
export async function bump(env, metric, n = 1) {
  const name = safeSegment(metric, 40);
  if (!name) return;
  const key = `stat:${name}:${todayKey()}`;
  try {
    const cur = parseInt((await env.MZ_ANALYTICS.get(key)) || "0", 10);
    await env.MZ_ANALYTICS.put(key, String(cur + n), {
      expirationTtl: 60 * 60 * 24 * 90,
    });
  } catch (err) {
    console.log(`bump failed for ${metric}: ${err}`);
  }
}

// Increment a named dimension counter, e.g. dimension product clicks.
// bumpDim(env, "product", "p3") -> dim:product:p3:2026-06-15
export async function bumpDim(env, dim, value, n = 1) {
  const dimension = safeSegment(dim, 24);
  const segment = safeSegment(value, 48);
  if (!dimension || !segment) return;
  const key = `dim:${dimension}:${segment}:${todayKey()}`;
  try {
    const cur = parseInt((await env.MZ_ANALYTICS.get(key)) || "0", 10);
    await env.MZ_ANALYTICS.put(key, String(cur + n), {
      expirationTtl: 60 * 60 * 24 * 90,
    });
  } catch (err) {
    console.log(`bumpDim failed for ${dimension}:${segment}: ${err}`);
  }
}

// Store a raw event for audit/debug. Auto-expires.
export async function logEvent(env, type, data, ttl) {
  const name = safeSegment(type, 40);
  if (!name) return;
  const key = `evt:${name}:${Date.now()}:${crypto.randomUUID().slice(0, 8)}`;
  try {
    await env.MZ_ANALYTICS.put(
      key,
      JSON.stringify({ type: name, ts: Date.now(), ...data }),
      { expirationTtl: ttl || 60 * 60 * 24 * 30 }
    );
  } catch (err) {
    console.log(`logEvent failed for ${name}: ${err}`);
  }
}

// Aggregate every daily counter for a metric over the last N days.
// All reads are issued in parallel; the sequential version spent one subrequest
// per day per metric and blew the free-plan limit on the dashboard.
export async function sumMetric(env, metric, days = 7) {
  const name = safeSegment(metric, 40);
  const byDay = {};
  if (!name || days < 1) return { total: 0, byDay };
  const now = Date.now();
  const keys = [];
  for (let i = 0; i < days; i++) {
    const d = new Date(now - i * DAY_MS).toISOString().slice(0, 10);
    keys.push([d, `stat:${name}:${d}`]);
  }
  const values = await Promise.all(
    keys.map(async ([day, key]) => {
      try {
        return [day, parseInt((await env.MZ_ANALYTICS.get(key)) || "0", 10) || 0];
      } catch (err) {
        console.log(`sumMetric read failed for ${key}: ${err}`);
        return [day, 0];
      }
    })
  );
  let total = 0;
  for (const [day, value] of values) {
    byDay[day] = value;
    total += value;
  }
  return { total, byDay };
}

// Top values for a dimension (e.g. top products) over last N days.
export async function topDim(env, dim, days = 7, limit = 10) {
  const dimension = safeSegment(dim, 24);
  const totals = {};
  if (!dimension || days < 1) return [];

  const recentDays = new Set();
  for (let i = 0; i < days; i++) {
    recentDays.add(new Date(Date.now() - i * DAY_MS).toISOString().slice(0, 10));
  }

  // Pass 1: list keys and keep only the ones inside the requested window. No
  // get() happens for keys that fall outside it (the namespace retains 90 days).
  const matching = [];
  let cursor;
  let scanned = 0;
  do {
    const list = await env.MZ_ANALYTICS.list({ prefix: `dim:${dimension}:`, cursor });
    for (const k of list.keys) {
      scanned++;
      // key shape: dim:product:p3:2026-06-15
      const parts = k.name.split(":");
      const day = parts[parts.length - 1];
      if (!recentDays.has(day)) continue;
      const value = parts.slice(2, -1).join(":");
      if (!value) continue;
      matching.push({ key: k.name, value });
      if (matching.length >= MAX_DIMENSION_KEYS) break;
    }
    cursor = list.list_complete ? null : list.cursor;
    if (matching.length >= MAX_DIMENSION_KEYS || scanned >= MAX_DIMENSION_KEYS * 4) break;
  } while (cursor);

  if (scanned > MAX_DIMENSION_KEYS) {
    console.log(
      `topDim(${dimension}) scanned ${scanned} keys and capped at ${matching.length}; ` +
        `move counters to Analytics Engine if this is routine.`
    );
  }

  // Pass 2: batched parallel reads.
  for (let i = 0; i < matching.length; i += READ_BATCH) {
    const batch = matching.slice(i, i + READ_BATCH);
    const values = await Promise.all(
      batch.map(async (entry) => {
        try {
          return parseInt((await env.MZ_ANALYTICS.get(entry.key)) || "0", 10) || 0;
        } catch (err) {
          console.log(`topDim read failed for ${entry.key}: ${err}`);
          return 0;
        }
      })
    );
    values.forEach((value, index) => {
      totals[batch[index].value] = (totals[batch[index].value] || 0) + value;
    });
  }

  return Object.entries(totals)
    .map(([value, count]) => ({ value, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, limit);
}
