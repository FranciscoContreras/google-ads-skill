'use client';

// components/LeadForm.tsx
//
// Lead form that fires Google conversions only after the server confirms the lead.
// Follows: https://developers.google.com/tag-platform/gtagjs/reference (event, set),
//          https://support.google.com/google-ads/answer/13258081 (enhanced conversions user_data).
// Pairs with app/api/leads/route.ts, which returns { id } on success.

import { useEffect, useRef, useState, type FormEvent } from 'react';
import { CLICK_ID_NAMES, type Attribution } from '@/lib/click-ids';
import { initAttribution, leadConsentValue, readConsent, type ConsentState } from '@/lib/consent';
import { trackCallClick, trackConfirmedLead } from '@/lib/gtag';

type Status = 'idle' | 'sending' | 'done' | 'error';

const NO_CONSENT: ConsentState = { ad_storage: '', analytics_storage: '', ad_user_data: '', ad_personalization: '' };

function leadIdFrom(body: unknown): string {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return '';
  const id = (body as { id?: unknown }).id;
  if (typeof id === 'string') return id.trim() ? id : '';
  if (typeof id === 'number' && Number.isFinite(id)) return String(id);
  return '';
}

export default function LeadForm() {
  const [status, setStatus] = useState<Status>('idle');
  const [hydrated, setHydrated] = useState(false);
  const attribution = useRef<Attribution | null>(null);
  const sending = useRef(false);
  const done = useRef(false);

  useEffect(() => {
    setHydrated(true);
    try {
      attribution.current = initAttribution();
    } catch {
      attribution.current = null;
    }
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (done.current || sending.current) return;
    sending.current = true;
    setStatus('sending');

    const form = new FormData(event.currentTarget);
    const email = String(form.get('email') ?? '');
    const phone = String(form.get('phone') ?? '');

    let consent = NO_CONSENT;
    try {
      consent = readConsent();
    } catch {
      consent = NO_CONSENT;
    }

    const tracking: Record<string, string> = {
      landing_page_url: '',
      consent_ad_user_data: 'UNSPECIFIED',
      consent_ad_personalization: 'UNSPECIFIED',
    };
    try {
      tracking.consent_ad_user_data = leadConsentValue(consent.ad_user_data);
      tracking.consent_ad_personalization = leadConsentValue(consent.ad_personalization);
    } catch {
      tracking.consent_ad_user_data = 'UNSPECIFIED';
    }
    try {
      const snapshot = attribution.current ?? initAttribution();
      attribution.current = snapshot;
      tracking.landing_page_url = snapshot.landingPageUrl;
      let hasId = false;
      for (const name of CLICK_ID_NAMES) {
        const id = snapshot.clickIds[name];
        if (id) {
          tracking[name] = id;
          hasId = true;
        }
      }
      if (hasId && snapshot.clickCapturedAt) tracking.click_captured_at = snapshot.clickCapturedAt;
    } catch {
      tracking.landing_page_url = '';
    }

    try {
      const response = await fetch('/api/leads', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: String(form.get('name') ?? ''),
          email,
          phone,
          ...tracking,
        }),
      });
      const body: unknown = response.ok ? await response.json().catch(() => null) : null;
      const leadId = leadIdFrom(body);

      if (leadId) {
        done.current = true;
        setStatus('done');
        try {
          trackConfirmedLead(leadId, email, phone, consent.ad_user_data === 'granted');
        } catch {
          return;
        }
      } else {
        setStatus('error');
      }
    } catch {
      if (!done.current) setStatus('error');
    } finally {
      sending.current = false;
    }
  }

  return (
    <form method="post" action="/api/leads" onSubmit={onSubmit}>
      <label>
        Name <input name="name" autoComplete="name" required />
      </label>
      <label>
        Email <input name="email" type="email" autoComplete="email" required />
      </label>
      <label>
        Phone <input name="phone" type="tel" autoComplete="tel" />
      </label>
      <button type="submit" disabled={!hydrated || status === 'sending' || status === 'done'}>
        Send
      </button>
      <p role="status">
        {status === 'sending' && 'Sending...'}
        {status === 'done' && 'Thanks. We will be in touch.'}
        {status === 'error' && 'Something went wrong. Please try again or call us.'}
      </p>
      <p>
        Or call{' '}
        <a href="tel:+15550100100" onClick={trackCallClick}>
          (555) 010-0100
        </a>
      </p>
    </form>
  );
}
