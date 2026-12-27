// session.js — cookie parsing + visitor identity helpers (no external deps).

// A visitor id we are willing to reuse as a KV key: the UUIDs we issue, nothing
// else. Anything else in the mz_vid cookie is discarded so a client cannot mint
// unbounded KV keys (or drive the analytics dimensions) by sending junk.
const VISITOR_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function safeDecode(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    // A malformed cookie (e.g. "mz_vid=%") must never break page rendering or
    // silently disable every injected component.
    return null;
  }
}

export function parseCookies(request) {
  const header = (request && request.headers && request.headers.get("Cookie")) || "";
  const out = {};
  header.split(";").forEach((part) => {
    const idx = part.indexOf("=");
    if (idx < 0) return;
    const key = part.slice(0, idx).trim();
    if (!key) return;
    const value = safeDecode(part.slice(idx + 1).trim());
    if (value !== null) out[key] = value;
  });
  return out;
}

export function isValidVisitorId(value) {
  return typeof value === "string" && VISITOR_ID.test(value);
}

// Returns { visitorId, isNew }. Stable per browser via the mz_vid cookie.
export function getVisitor(request) {
  const cookies = parseCookies(request);
  if (isValidVisitorId(cookies.mz_vid)) {
    return { visitorId: cookies.mz_vid.toLowerCase(), isNew: false };
  }
  return { visitorId: crypto.randomUUID(), isNew: true };
}

// Build a Set-Cookie value. maxAge in seconds.
export function buildCookie(name, value, maxAge, extra = {}) {
  const parts = [
    `${name}=${encodeURIComponent(value)}`,
    `Path=/`,
    `Max-Age=${maxAge}`,
    `SameSite=Lax`,
    `Secure`,
  ];
  if (extra.httpOnly) parts.push("HttpOnly");
  return parts.join("; ");
}
