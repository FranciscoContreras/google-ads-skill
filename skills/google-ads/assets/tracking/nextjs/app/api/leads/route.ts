// app/api/leads/route.ts
//
// Validates a lead, stores it with its click ids, consent and timestamp, and returns the lead id.
// The browser fires the Google conversion only after this route answers 2xx with { id }.
//
// Follows the Data Manager API events guide for what must be kept for a later upload:
//   https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events
// and assets/tracking/lead-schema.md in this skill.

import { NextResponse } from 'next/server';
import { forwardLead } from '@/lib/lead-forwarder';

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
  dropped_fields: string[];
  captured_at: string; // server clock, RFC 3339
  user_agent: string;
  stage: 'lead';
}

const CONSENT_VALUES: readonly Consent[] = ['GRANTED', 'DENIED', 'UNSPECIFIED'];
const CLICK_ID_PATTERN = /^[A-Za-z0-9._~-]{1,1024}$/;

function str(value: unknown, max: number): string {
  if (typeof value !== 'string') return '';
  const text = value.trim();
  return text.length <= max ? text : '';
}

function consent(value: unknown): Consent {
  return CONSENT_VALUES.includes(value as Consent) ? (value as Consent) : 'UNSPECIFIED';
}

function keep(value: unknown, field: string, accept: (text: string) => boolean, dropped: string[]): string {
  if (value === undefined || value === null) return '';
  const text = typeof value === 'string' ? value.trim() : null;
  if (text === '') return '';
  if (text !== null && accept(text)) return text;
  dropped.push(field);
  return '';
}

function parseLead(raw: unknown): { lead: LeadInput; dropped: string[] } | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const body = raw as Record<string, unknown>;
  const email = str(body.email, 254);
  const name = str(body.name, 200);
  if (!name || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return null;
  const dropped: string[] = [];
  const clickId = (text: string) => CLICK_ID_PATTERN.test(text);
  const lead: LeadInput = {
    name,
    email,
    phone: keep(body.phone, 'phone', (text) => text.length <= 40, dropped),
    gclid: keep(body.gclid, 'gclid', clickId, dropped),
    gbraid: keep(body.gbraid, 'gbraid', clickId, dropped),
    wbraid: keep(body.wbraid, 'wbraid', clickId, dropped),
    click_captured_at: keep(
      body.click_captured_at,
      'click_captured_at',
      (text) => text.length <= 40 && !Number.isNaN(Date.parse(text)),
      dropped,
    ),
    landing_page_url: keep(body.landing_page_url, 'landing_page_url', (text) => text.length <= 2000, dropped),
    consent_ad_user_data: consent(body.consent_ad_user_data),
    consent_ad_personalization: consent(body.consent_ad_personalization),
  };
  return { lead, dropped };
}

/**
 * STUB: replace with your database or CRM write. It must return a unique lead id that is never reused.
 *
 * Offline import later: export rows from this store (one per stage change) with the columns listed in
 * assets/tracking/lead-schema.md, then run
 *   python3 skills/google-ads/scripts/conversions.py upload --input leads.csv --operating-account <CID> --conversion-action-id <ID> [--country-code 44] [--event-source WEB]
 * (a dry run that prints the plan and a checksum), then the same command with `--send --confirm <checksum>`
 * when the plan is clean. transaction_id for the upload is `${lead.id}:${stage}`.
 */
async function saveLead(lead: LeadRecord): Promise<{ id: string }> {
  const forwarded = await forwardLead(lead);
  if (forwarded) return forwarded;
  throw new Error('saveLead is a stub: connect it to your database or CRM, or set LEAD_WEBHOOK_URL, before use.');
}

export async function POST(request: Request): Promise<NextResponse> {
  let raw: unknown;
  try {
    raw = await request.json();
  } catch {
    return NextResponse.json({ ok: false, error: 'invalid_json' }, { status: 400 });
  }

  const parsed = parseLead(raw);
  if (!parsed) {
    return NextResponse.json({ ok: false, error: 'invalid_lead' }, { status: 400 });
  }

  try {
    const { id } = await saveLead({
      ...parsed.lead,
      dropped_fields: parsed.dropped,
      captured_at: new Date().toISOString(),
      user_agent: str(request.headers.get('user-agent'), 400),
      stage: 'lead',
    });
    if (typeof id !== 'string' || id.trim() === '') throw new Error('saveLead returned no lead id');
    return NextResponse.json({ ok: true, id }, { status: 201 });
  } catch {
    // No lead id means the browser fires nothing.
    return NextResponse.json({ ok: false, error: 'save_failed' }, { status: 500 });
  }
}
