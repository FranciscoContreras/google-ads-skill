'use client';

// components/LeadForm.tsx
//
// Lead form that fires Google conversions only after the server confirms the lead.
// Follows: https://developers.google.com/tag-platform/gtagjs/reference (event, set),
//          https://support.google.com/google-ads/answer/13258081 (enhanced conversions user_data).
// Pairs with app/api/leads/route.ts, which returns { id } on success.

import { useEffect, useRef, useState, type FormEvent } from 'react';
import { captureClickIds, readClickCapturedAt, readClickIds, type ClickIds } from '@/lib/click-ids';
import { storedConsent, trackCallClick, trackConfirmedLead } from '@/lib/gtag';

type Status = 'idle' | 'sending' | 'done' | 'error';

export default function LeadForm() {
  const [status, setStatus] = useState<Status>('idle');
  const clickIds = useRef<ClickIds>({});
  const sending = useRef(false);

  useEffect(() => {
    clickIds.current = captureClickIds();
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending.current) return; // block double submits
    sending.current = true;
    setStatus('sending');

    const form = new FormData(event.currentTarget);
    const email = String(form.get('email') ?? '');
    const phone = String(form.get('phone') ?? '');
    const consent = storedConsent();

    try {
      const response = await fetch('/api/leads', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: String(form.get('name') ?? ''),
          email,
          phone,
          ...readClickIds(),
          click_captured_at: readClickCapturedAt(),
          landing_page_url: window.location.href,
          consent_ad_user_data: consent,
          consent_ad_personalization: consent,
        }),
      });
      const body: unknown = response.ok ? await response.json().catch(() => null) : null;
      const leadId =
        typeof body === 'object' && body !== null && 'id' in body ? String((body as { id: unknown }).id) : '';

      if (response.ok && leadId) {
        trackConfirmedLead(leadId, email, phone); // only here, after a 2xx with a lead id
        setStatus('done');
      } else {
        setStatus('error');
      }
    } catch {
      setStatus('error');
    } finally {
      sending.current = false;
    }
  }

  return (
    <form onSubmit={onSubmit}>
      <label>
        Name <input name="name" autoComplete="name" required />
      </label>
      <label>
        Email <input name="email" type="email" autoComplete="email" required />
      </label>
      <label>
        Phone <input name="phone" type="tel" autoComplete="tel" />
      </label>
      <button type="submit" disabled={status === 'sending'}>
        Send
      </button>
      <p role="status">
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
