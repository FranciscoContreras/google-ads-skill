// lib/gtag.ts
//
// Typed wrappers around the Google tag commands. Follows:
//  - gtag command reference: https://developers.google.com/tag-platform/gtagjs/reference
//  - Consent update on choice: https://developers.google.com/tag-platform/security/guides/consent
//  - Enhanced conversions user_data (plaintext, the tag hashes it): https://support.google.com/google-ads/answer/13258081
//
// Placeholders: AW-XXXXXXXXXX/LABEL is the form conversion, AW-XXXXXXXXXX/CALL_CLICK_LABEL the tel: click.

declare global {
  interface Window {
    dataLayer: unknown[];
    gtag?: (...args: unknown[]) => void;
  }
}

export const FORM_CONVERSION = 'AW-XXXXXXXXXX/LABEL';
export const CALL_CLICK_CONVERSION = 'AW-XXXXXXXXXX/CALL_CLICK_LABEL';
const DEFAULT_COUNTRY_CODE = '+1'; // used when a visitor types a national number

export type ConsentChoice = 'granted' | 'denied';

export function gtag(...args: unknown[]): void {
  window.gtag?.(...args);
}

/** Call from the consent banner. Stores the choice and tells the Google tag. */
export function applyConsent(choice: ConsentChoice): void {
  gtag('consent', 'update', {
    ad_storage: choice,
    analytics_storage: choice,
    ad_user_data: choice,
    ad_personalization: choice,
  });
  try {
    localStorage.setItem('consent_choice', choice);
  } catch {
    // storage blocked
  }
}

/** The stored choice in the vocabulary the lead API and conversions.py expect. */
export function storedConsent(): 'GRANTED' | 'DENIED' | 'UNSPECIFIED' {
  try {
    const choice = localStorage.getItem('consent_choice');
    if (choice === 'granted') return 'GRANTED';
    if (choice === 'denied') return 'DENIED';
  } catch {
    // storage blocked
  }
  return 'UNSPECIFIED';
}

export function toE164(raw: string): string {
  const digits = raw.replace(/\D/g, '');
  if (!digits) return '';
  return raw.trim().startsWith('+') ? `+${digits}` : `${DEFAULT_COUNTRY_CODE}${digits}`;
}

/**
 * Fire the conversions for a lead the server has confirmed. Call it once per lead id; the
 * sessionStorage guard stops a re-render or reload from firing it again.
 */
export function trackConfirmedLead(leadId: string, email: string, phone: string): void {
  const guardKey = `lead_fired_${leadId}`;
  try {
    if (sessionStorage.getItem(guardKey)) return;
    sessionStorage.setItem(guardKey, '1');
  } catch {
    // storage blocked: transaction_id still de-duplicates inside Google Ads
  }

  const userData: { email: string; phone_number?: string } = { email: email.trim().toLowerCase() };
  const e164 = toE164(phone);
  if (e164) userData.phone_number = e164;

  gtag('set', 'user_data', userData);
  gtag('event', 'conversion', { send_to: FORM_CONVERSION, transaction_id: leadId });
  gtag('event', 'generate_lead');
}

export function trackCallClick(): void {
  gtag('event', 'conversion', { send_to: CALL_CLICK_CONVERSION });
}
