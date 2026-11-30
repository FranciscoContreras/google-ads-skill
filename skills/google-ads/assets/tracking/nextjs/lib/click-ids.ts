// lib/click-ids.ts
//
// Client-side capture of Google click ids: URL -> first-party cookie (90 days) -> form payload.
// Follows: https://support.google.com/google-ads/answer/9744275 (auto-tagging and click ids).
// The cookie names and the 90-day lifetime are this template's choices; Google keeps click ids about 90 days.
// If your privacy policy requires consent before storing, call captureClickIds() only after consent is granted.

export const CLICK_ID_NAMES = ['gclid', 'gbraid', 'wbraid'] as const;
export type ClickIdName = (typeof CLICK_ID_NAMES)[number];
export type ClickIds = Partial<Record<ClickIdName, string>>;

const MAX_AGE_SECONDS = 90 * 24 * 60 * 60;

function cookieSuffix(): string {
  const secure = window.location.protocol === 'https:' ? '; Secure' : '';
  return `; path=/; SameSite=Lax${secure}`;
}

function readCookie(name: string): string {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : '';
}

/** Read the ids stored for this visitor. */
export function readClickIds(): ClickIds {
  const ids: ClickIds = {};
  for (const name of CLICK_ID_NAMES) {
    const value = readCookie(name);
    if (value) ids[name] = value;
  }
  return ids;
}

/**
 * Store the ids in the landing URL. A new click replaces the old one completely, so a stale gbraid
 * never travels with a new gclid. Returns the ids now stored.
 */
export function captureClickIds(): ClickIds {
  const params = new URLSearchParams(window.location.search);
  const arrived = CLICK_ID_NAMES.filter((name) => params.get(name));
  if (arrived.length > 0) {
    for (const name of CLICK_ID_NAMES) {
      const value = params.get(name);
      document.cookie = value
        ? `${name}=${encodeURIComponent(value)}; max-age=${MAX_AGE_SECONDS}${cookieSuffix()}`
        : `${name}=; max-age=0${cookieSuffix()}`;
    }
    document.cookie = `click_captured_at=${encodeURIComponent(new Date().toISOString())}; max-age=${MAX_AGE_SECONDS}${cookieSuffix()}`;
  }
  return readClickIds();
}

export function readClickCapturedAt(): string {
  return readCookie('click_captured_at');
}
