// secrets.js — secret lookup + comparison helpers.
//
// Secrets are read from the Worker environment first (`wrangler secret put NAME`),
// then from the placeholder values in config.js for local development. Anything
// that still looks like a REPLACE_ placeholder is treated as "not configured" so
// endpoints fail closed instead of comparing against a value committed to git.

const PLACEHOLDER_PREFIX = "REPLACE";

// Read a secret from env, falling back to config. Returns "" when unset.
export function readSecret(env, name, fallback = "") {
  const fromEnv = env && typeof env[name] === "string" ? env[name] : "";
  if (fromEnv) return fromEnv.trim();
  return String(fallback || "").trim();
}

// True only when the value is present and is not a committed placeholder.
export function isConfigured(value) {
  const text = String(value || "").trim();
  if (!text) return false;
  return !text.toUpperCase().startsWith(PLACEHOLDER_PREFIX);
}

// Length-independent comparison so a wrong token cannot be recovered by timing.
export function tokensMatch(provided, expected) {
  const a = String(provided || "");
  const b = String(expected || "");
  if (!a || !b) return false;
  const length = Math.max(a.length, b.length);
  let diff = a.length ^ b.length;
  for (let i = 0; i < length; i++) {
    diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  }
  return diff === 0;
}

// Pull a bearer token out of the Authorization header.
export function bearerToken(request) {
  const header = (request && request.headers && request.headers.get("Authorization")) || "";
  return header.replace(/^Bearer\s+/i, "").trim();
}
