'use client';

import { useEffect } from 'react';
import { initAttribution } from '@/lib/consent';

export default function AttributionCapture() {
  useEffect(() => {
    try {
      initAttribution();
    } catch {
      return;
    }
  }, []);

  return null;
}
