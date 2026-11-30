// app/api/leads/route.ts
//
// Validates a lead, stores it with its click ids, consent and timestamp, and returns the lead id.
// The browser fires the Google conversion only after this route answers 2xx with { id }.
//
// Follows the Data Manager API events guide for what must be kept for a later upload:
//   https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events
// and assets/tracking/lead-schema.md in this skill.

import { NextResponse } from 'next/server';

type Consent = 'GRANTED' | 'DENIED' | 'UNSPECIFIED';

interface LeadInput {
  name: string;
  email: string;
  phone: string;
  gclid: string;
  gbraid: string;
  wbraid: string;
  click_captured_at: string;
  landing_page_url: string;
  consent_ad_user_data: Consent;
  consent_ad_personalization: Consent;
}

interface LeadRecord extends LeadInput {
  captured_at: string; // server clock, RFC 3339
  user_agent: string;
  stage: 'lead';
}

const CONSENT_VALUES: readonly Consent[] = ['GRANTED', 'DENIED', 'UNSPECIFIED'];

function str(value: unknown, max: number): string {
  return typeof value === 'string' ? value.trim().slice(0, max) : '';
}

function consent(value: unknown): Consent {
  return CONSENT_VALUES.includes(value as Consent) ? (value as Consent) : 'UNSPECIFIED';
}

function parseLead(raw: unknown): LeadInput | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const body = raw as Record<string, unknown>;
  const email = str(body.email, 254);
  const name = str(body.name, 200);
  if (!name || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return null;
  return {
    name,
    email,
    phone: str(body.phone, 40),
    gclid: str(body.gclid, 255),
    gbraid: str(body.gbraid, 255),
    wbraid: str(body.wbraid, 255),
    click_captured_at: str(body.click_captured_at, 40),
    landing_page_url: str(body.landing_page_url, 2000),
    consent_ad_user_data: consent(body.consent_ad_user_data),
    consent_ad_personalization: consent(body.consent_ad_personalization),
  };
}

/**
 * STUB: replace with your database or CRM write. It must return a unique lead id that is never reused.
 *
 * Offline import later: export rows from this store (one per stage change) with the columns listed in
 * assets/tracking/lead-schema.md, then run
 *   python3 skills/google-ads/scripts/conversions.py upload --input leads.csv ...
 * (validate-only first; add --send when the output is clean). transaction_id for the upload is
 * `${lead.id}:${stage}`.
 */
async function saveLead(lead: LeadRecord): Promise<{ id: string }> {
  void lead;
  throw new Error('saveLead is a stub: connect it to your database or CRM before use.');
}

export async function POST(request: Request): Promise<NextResponse> {
  let raw: unknown;
  try {
    raw = await request.json();
  } catch {
    return NextResponse.json({ ok: false, error: 'invalid_json' }, { status: 400 });
  }

  const input = parseLead(raw);
  if (!input) {
    return NextResponse.json({ ok: false, error: 'invalid_lead' }, { status: 400 });
  }

  try {
    const { id } = await saveLead({
      ...input,
      captured_at: new Date().toISOString(),
      user_agent: str(request.headers.get('user-agent'), 400),
      stage: 'lead',
    });
    return NextResponse.json({ ok: true, id }, { status: 201 });
  } catch {
    // No lead id means the browser fires nothing.
    return NextResponse.json({ ok: false, error: 'save_failed' }, { status: 500 });
  }
}
