// app/layout.tsx (Next.js App Router, TypeScript strict)
//
// Follows:
//  - Consent mode, default before the tag: https://developers.google.com/tag-platform/security/guides/consent
//  - Install the Google tag: https://developers.google.com/tag-platform/gtagjs/install
//  - next/script loading strategies: https://nextjs.org/docs/app/api-reference/components/script
//    (not re-fetched when this file was written; confirm the strategy names against your Next.js version)
//
// Placeholders: G-XXXXXXXXXX (GA4) and AW-XXXXXXXXXX (Google Ads conversion id).
//
// Order: the consent default uses `beforeInteractive`, so it runs before the Google tag, which uses
// `afterInteractive` so it does not delay hydration. Put both in the ROOT layout only.

import type { ReactNode } from 'react';
import Script from 'next/script';

const GA_ID = 'G-XXXXXXXXXX';
const ADS_ID = 'AW-XXXXXXXXXX';

const CONSENT_DEFAULT = `
window.dataLayer = window.dataLayer || [];
function gtag(){dataLayer.push(arguments);}
gtag('consent', 'default', {
  ad_storage: 'denied',
  analytics_storage: 'denied',
  ad_user_data: 'denied',
  ad_personalization: 'denied',
  wait_for_update: 500
});
try {
  var saved = localStorage.getItem('consent_choice');
  if (saved === 'granted' || saved === 'denied') {
    gtag('consent', 'update', {
      ad_storage: saved, analytics_storage: saved, ad_user_data: saved, ad_personalization: saved
    });
  }
} catch (e) {}
`;

const TAG_CONFIG = `
gtag('js', new Date());
gtag('config', '${GA_ID}');
gtag('config', '${ADS_ID}');
`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Script id="consent-default" strategy="beforeInteractive">
          {CONSENT_DEFAULT}
        </Script>
        <Script
          id="google-tag"
          src={`https://www.googletagmanager.com/gtag/js?id=${GA_ID}`}
          strategy="afterInteractive"
        />
        <Script id="google-tag-config" strategy="afterInteractive">
          {TAG_CONFIG}
        </Script>
        {children}
      </body>
    </html>
  );
}
