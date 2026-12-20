import {
  captureAttribution,
  clearClickIdCookies,
  persistAttribution,
  type Attribution,
} from './click-ids';
import { gtag } from './gtag';

export type ConsentSignal = 'granted' | 'denied' | '';
export type ConsentState = {
  ad_storage: ConsentSignal;
  analytics_storage: ConsentSignal;
  ad_user_data: ConsentSignal;
  ad_personalization: ConsentSignal;
};
export type ConsentChoice = {
  ad_storage: boolean;
  analytics_storage: boolean;
  ad_user_data: boolean;
  ad_personalization: boolean;
};

export const CONSENT_STORAGE_KEY = 'consent_state';

const SIGNALS = ['ad_storage', 'analytics_storage', 'ad_user_data', 'ad_personalization'] as const;

let memory: ConsentState = emptyState();
let initialised = false;

function emptyState(): ConsentState {
  return { ad_storage: '', analytics_storage: '', ad_user_data: '', ad_personalization: '' };
}

function asSignal(value: unknown): ConsentSignal {
  return value === 'granted' || value === 'denied' ? value : '';
}

function readStored(): ConsentState | null {
  try {
    const raw = localStorage.getItem(CONSENT_STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null) return null;
    const record = parsed as Record<string, unknown>;
    const state: ConsentState = {
      ad_storage: asSignal(record.ad_storage),
      analytics_storage: asSignal(record.analytics_storage),
      ad_user_data: asSignal(record.ad_user_data),
      ad_personalization: asSignal(record.ad_personalization),
    };
    return SIGNALS.some((signal) => state[signal] !== '') ? state : null;
  } catch {
    return null;
  }
}

export function readConsent(): ConsentState {
  const stored = readStored();
  if (stored) memory = stored;
  return { ...memory };
}

export function applyConsent(choice: ConsentChoice): void {
  try {
    const state: ConsentState = {
      ad_storage: choice.ad_storage === true ? 'granted' : 'denied',
      analytics_storage: choice.analytics_storage === true ? 'granted' : 'denied',
      ad_user_data: choice.ad_user_data === true ? 'granted' : 'denied',
      ad_personalization: choice.ad_personalization === true ? 'granted' : 'denied',
    };
    memory = state;
    gtag('consent', 'update', { ...state });
    try {
      localStorage.setItem(CONSENT_STORAGE_KEY, JSON.stringify(state));
    } catch {
      memory = state;
    }
    if (state.ad_storage === 'granted') persistAttribution();
    else clearClickIdCookies();
  } catch {
    return;
  }
}

export function leadConsentValue(signal: ConsentSignal): 'GRANTED' | 'DENIED' | 'UNSPECIFIED' {
  if (signal === 'granted') return 'GRANTED';
  if (signal === 'denied') return 'DENIED';
  return 'UNSPECIFIED';
}

export function initAttribution(): Attribution {
  if (initialised) return captureAttribution(false);
  initialised = true;
  const consent = readConsent();
  const attribution = captureAttribution(consent.ad_storage === 'granted');
  if (consent.ad_storage === 'denied') clearClickIdCookies();
  return attribution;
}
