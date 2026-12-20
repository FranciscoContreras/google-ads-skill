// lib/gtag.ts
//
// Typed wrappers around the Google tag commands. Follows:
//  - gtag command reference: https://developers.google.com/tag-platform/gtagjs/reference
//  - Consent update on choice: https://developers.google.com/tag-platform/security/guides/consent
//  - Enhanced conversions user_data (plaintext, the tag hashes it): https://support.google.com/google-ads/answer/13258081
//
// Placeholders: AW-XXXXXXXXXX/LABEL is the form conversion. CALL_CONVERSION, PHONE_CONVERSION_NUMBER,
// CALL_CLICK_CONVERSION and PHONE_COUNTRY_CODE are empty until you set them; empty means off.
// A tap on a number and a forwarded call are different conversions: https://support.google.com/google-ads/answer/6100664

declare global {
  interface Window {
    dataLayer: unknown[];
    gtag?: (...args: unknown[]) => void;
  }
}

export const FORM_CONVERSION = 'AW-XXXXXXXXXX/LABEL';
export const CALL_CONVERSION: string = '';
export const PHONE_CONVERSION_NUMBER: string = '';
export const CALL_CLICK_CONVERSION: string = '';
export const PHONE_COUNTRY_CODE: string = '';

const PHONE_RULES = {
  "1": {"trunk": "", "idd": "", "nsn_min": 10, "nsn_max": 10, "reject_leading_zero": true},
  "31": {"trunk": "0", "idd": "00", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true},
  "33": {"trunk": "0", "idd": "00", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true},
  "34": {"trunk": "", "idd": "00", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true},
  "39": {"trunk": "", "idd": "00", "nsn_min": 6, "nsn_max": 12, "reject_leading_zero": false},
  "44": {"trunk": "0", "idd": "00", "nsn_min": 9, "nsn_max": 10, "reject_leading_zero": true},
  "49": {"trunk": "0", "idd": "00", "nsn_min": 5, "nsn_max": 13, "reject_leading_zero": true},
  "52": {"trunk": "", "idd": "00", "nsn_min": 10, "nsn_max": 10, "reject_leading_zero": true},
  "55": {"trunk": "", "idd": "", "nsn_min": 10, "nsn_max": 11, "reject_leading_zero": true},
  "61": {"trunk": "0", "idd": "", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true},
  "81": {"trunk": "0", "idd": "", "nsn_min": 9, "nsn_max": 10, "reject_leading_zero": true},
  "91": {"trunk": "0", "idd": "00", "nsn_min": 10, "nsn_max": 10, "reject_leading_zero": true}
};

type PhoneRule = {
  trunk: string;
  idd: string;
  nsn_min: number;
  nsn_max: number;
  reject_leading_zero: boolean;
};

const rules = PHONE_RULES as Record<string, PhoneRule>;

export function gtag(...args: unknown[]): void {
  try {
    if (typeof window !== 'undefined' && typeof window.gtag === 'function') window.gtag(...args);
  } catch {
    return;
  }
}

function validNational(national: string, row: PhoneRule): boolean {
  if (national.length < row.nsn_min || national.length > row.nsn_max) return false;
  return !(national[0] === '0' && (row.trunk === '0' || row.reject_leading_zero));
}

function international(digits: string): string {
  if (digits.length < 8 || digits.length > 15 || digits[0] === '0') return '';
  const key = Object.keys(rules).find((code) => digits.startsWith(code));
  if (key !== undefined && !validNational(digits.slice(key.length), rules[key])) return '';
  return `+${digits}`;
}

export function toE164(raw: string, countryCode: string = PHONE_COUNTRY_CODE): string {
  const text = String(raw ?? '').trim();
  if (!/^\+?[0-9 ().-]+$/.test(text)) return '';
  const digits = text.replace(/[^0-9]/g, '');
  if (text.startsWith('+')) return international(digits);

  let cc = String(countryCode ?? '').trim();
  if (cc.startsWith('+')) cc = cc.slice(1);
  if (!/^[0-9]{1,3}$/.test(cc) || !Object.prototype.hasOwnProperty.call(rules, cc)) return '';
  const row = rules[cc];

  if (digits.startsWith('00')) return row.idd === '00' ? international(digits.slice(2)) : '';

  const national = row.trunk === '0' && digits[0] === '0' ? digits.slice(1) : digits;
  const nationalValid = validNational(national, row);
  const rest = digits.startsWith(cc) ? digits.slice(cc.length) : '';
  const prefixedValid = digits.startsWith(cc) && validNational(rest, row);

  if (nationalValid === prefixedValid) return '';
  return `+${cc}${nationalValid ? national : rest}`;
}

/**
 * Fire the conversions for a lead the server has confirmed. Call it once per lead id; the
 * sessionStorage guard stops a re-render or reload from firing it again.
 */
export function trackConfirmedLead(
  leadId: string,
  email: string,
  phone: string,
  adUserDataGranted: boolean,
): void {
  try {
    const guardKey = `lead_fired_${leadId}`;
    let alreadyFired = false;
    try {
      alreadyFired = Boolean(sessionStorage.getItem(guardKey));
      if (!alreadyFired) sessionStorage.setItem(guardKey, '1');
    } catch {
      alreadyFired = false;
    }
    if (alreadyFired) return;

    if (adUserDataGranted) {
      const userData: { email: string; phone_number?: string } = { email: email.trim().toLowerCase() };
      const e164 = toE164(phone, PHONE_COUNTRY_CODE);
      if (e164) userData.phone_number = e164;
      gtag('set', 'user_data', userData);
    }
    gtag('event', 'conversion', { send_to: FORM_CONVERSION, transaction_id: leadId });
    gtag('event', 'generate_lead');
  } catch {
    return;
  }
}

export function trackCallClick(): void {
  if (CALL_CLICK_CONVERSION === '') return;
  gtag('event', 'conversion', { send_to: CALL_CLICK_CONVERSION });
}
