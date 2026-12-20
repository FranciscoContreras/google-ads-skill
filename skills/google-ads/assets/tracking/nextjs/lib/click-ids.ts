// lib/click-ids.ts
//
// Client-side capture of Google click ids: URL -> first-party cookie (90 days) -> form payload.
// Follows: https://support.google.com/google-ads/answer/9744275 (auto-tagging and click ids).
// The cookie names and the 90-day lifetime are this template's choices; Google keeps click ids about 90 days.
// Cookies are read and written only once ad_storage is granted (applyConsent in lib/consent.ts); until then
// the click id is kept in memory for this page view and sent with the lead.

export const CLICK_ID_NAMES = ['gclid', 'gbraid', 'wbraid'] as const;
export type ClickIdName = (typeof CLICK_ID_NAMES)[number];
export type ClickIds = Partial<Record<ClickIdName, string>>;
export type Attribution = { clickIds: ClickIds; clickCapturedAt: string; landingPageUrl: string };

const MAX_AGE_SECONDS = 90 * 24 * 60 * 60;
const CAPTURED_AT_COOKIE = 'click_captured_at';
const KEPT_PARAMS = ['gclid', 'gbraid', 'wbraid', 'gad_source'];

let snapshot: Attribution | null = null;
let snapshotFromUrl = false;

function cookieSuffix(): string {
  const secure = window.location.protocol === 'https:' ? '; Secure' : '';
  return `; path=/; SameSite=Lax${secure}`;
}

function readCookie(name: string): string {
  try {
    const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
    if (!match) return '';
    try {
      return decodeURIComponent(match[1]);
    } catch {
      return '';
    }
  } catch {
    return '';
  }
}

function readStamp(): string {
  const value = readCookie(CAPTURED_AT_COOKIE);
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$/.test(value)) return '';
  const time = Date.parse(value);
  return Number.isFinite(time) && time <= Date.now() ? value : '';
}

function copyOf(value: Attribution): Attribution {
  return { clickIds: { ...value.clickIds }, clickCapturedAt: value.clickCapturedAt, landingPageUrl: value.landingPageUrl };
}

export function cleanLandingPageUrl(href: string): string {
  try {
    const url = new URL(href);
    const kept = new URLSearchParams();
    url.searchParams.forEach((value, key) => {
      if (key.startsWith('utm_') || KEPT_PARAMS.includes(key)) kept.append(key, value);
    });
    const query = kept.toString();
    return url.origin + url.pathname + (query ? `?${query}` : '');
  } catch {
    return '';
  }
}

export function clearClickIdCookies(): void {
  try {
    for (const name of [...CLICK_ID_NAMES, CAPTURED_AT_COOKIE]) {
      document.cookie = `${name}=; max-age=0${cookieSuffix()}`;
    }
  } catch {
    return;
  }
}

function writeSnapshot(value: Attribution): void {
  try {
    const stored = readStamp();
    if (stored && Date.parse(stored) >= Date.parse(value.clickCapturedAt)) return;
    for (const name of CLICK_ID_NAMES) {
      const id = value.clickIds[name];
      document.cookie = id
        ? `${name}=${encodeURIComponent(id)}; max-age=${MAX_AGE_SECONDS}${cookieSuffix()}`
        : `${name}=; max-age=0${cookieSuffix()}`;
    }
    document.cookie = `${CAPTURED_AT_COOKIE}=${encodeURIComponent(value.clickCapturedAt)}; max-age=${MAX_AGE_SECONDS}${cookieSuffix()}`;
  } catch {
    return;
  }
}

function readCookieIds(): ClickIds {
  const ids: ClickIds = {};
  for (const name of CLICK_ID_NAMES) {
    const value = readCookie(name);
    if (value) ids[name] = value;
  }
  return ids;
}

function readUrlIds(): ClickIds {
  const ids: ClickIds = {};
  try {
    const params = new URLSearchParams(window.location.search);
    for (const name of CLICK_ID_NAMES) {
      const value = params.get(name);
      if (value) ids[name] = value;
    }
  } catch {
    return {};
  }
  return ids;
}

function sameIds(a: ClickIds, b: ClickIds): boolean {
  return CLICK_ID_NAMES.every((name) => (a[name] ?? '') === (b[name] ?? ''));
}

export function captureAttribution(cookiesAllowed: boolean): Attribution {
  if (snapshot) return copyOf(snapshot);

  const urlIds = readUrlIds();
  const arrived = Object.keys(urlIds).length > 0;
  let clickIds: ClickIds = {};
  let clickCapturedAt = '';
  if (arrived) {
    clickIds = urlIds;
    clickCapturedAt = new Date().toISOString();
    if (cookiesAllowed) {
      const storedAt = readStamp();
      if (storedAt && sameIds(readCookieIds(), urlIds)) clickCapturedAt = storedAt;
    }
  } else if (cookiesAllowed) {
    clickIds = readCookieIds();
    if (Object.keys(clickIds).length > 0) clickCapturedAt = readStamp();
  }

  let landingPageUrl = '';
  try {
    landingPageUrl = cleanLandingPageUrl(window.location.href);
  } catch {
    landingPageUrl = '';
  }

  snapshot = { clickIds, clickCapturedAt, landingPageUrl };
  snapshotFromUrl = arrived;
  if (cookiesAllowed && arrived) writeSnapshot(snapshot);
  return copyOf(snapshot);
}

export function persistAttribution(): void {
  if (!snapshot) captureAttribution(true);
  if (snapshot && snapshotFromUrl) writeSnapshot(snapshot);
}
