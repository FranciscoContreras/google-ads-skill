export type ForwarderEnv = { LEAD_WEBHOOK_URL?: string; LEAD_WEBHOOK_SECRET?: string };

const MIN_SECRET_LENGTH = 16;
const SECRET_PATTERN = /^[\x21-\x7e]{16,}$/;
const MAX_RESPONSE_BYTES = 65536;
const MAX_ID_LENGTH = 200;
const TOO_LARGE = 'lead webhook answer is too large';

async function readCapped(response: Response): Promise<string> {
  const reader = response.body?.getReader?.();
  if (!reader) {
    const text = await response.text();
    if (new TextEncoder().encode(text).length > MAX_RESPONSE_BYTES) throw new Error(TOO_LARGE);
    return text;
  }
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.length;
    if (total > MAX_RESPONSE_BYTES) {
      await reader.cancel().catch(() => undefined);
      throw new Error(TOO_LARGE);
    }
    chunks.push(value);
  }
  const joined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    joined.set(chunk, offset);
    offset += chunk.length;
  }
  return new TextDecoder().decode(joined);
}

function readEnv(): ForwarderEnv {
  if (typeof process === 'undefined' || !process.env) return {};
  return {
    LEAD_WEBHOOK_URL: process.env.LEAD_WEBHOOK_URL,
    LEAD_WEBHOOK_SECRET: process.env.LEAD_WEBHOOK_SECRET,
  };
}

export async function forwardLead(
  lead: Record<string, unknown>,
  env: ForwarderEnv = readEnv(),
  fetchImpl: typeof fetch = globalThis.fetch,
  timeoutMs: number = 10000,
): Promise<{ id: string } | null> {
  const rawUrl = typeof env.LEAD_WEBHOOK_URL === 'string' ? env.LEAD_WEBHOOK_URL.trim() : '';
  if (rawUrl === '') return null;

  let url: URL;
  try {
    url = new URL(rawUrl);
  } catch {
    throw new Error('lead webhook URL is not a valid URL');
  }
  if (url.protocol !== 'https:') throw new Error('lead webhook URL must use https');
  if (url.username !== '' || url.password !== '') throw new Error('lead webhook URL must not carry credentials');

  const secret = env.LEAD_WEBHOOK_SECRET;
  if (typeof secret !== 'string' || !SECRET_PATTERN.test(secret)) {
    throw new Error(`lead webhook secret must be at least ${MIN_SECRET_LENGTH} visible characters with no spaces`);
  }

  const controller = new AbortController();
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
      reject(new Error('lead webhook timed out'));
    }, timeoutMs);
  });

  const exchange = async (): Promise<unknown> => {
    let response: Response;
    try {
      response = await fetchImpl(url.toString(), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${secret}`,
        },
        body: JSON.stringify(lead),
        redirect: 'error',
        signal: controller.signal,
      });
    } catch {
      throw new Error(timedOut ? 'lead webhook timed out' : 'lead webhook request failed');
    }
    if (!(response.status >= 200 && response.status < 300)) {
      throw new Error(`lead webhook answered ${response.status}`);
    }
    const declared = Number(response.headers?.get('content-length'));
    if (Number.isFinite(declared) && declared > MAX_RESPONSE_BYTES) throw new Error(TOO_LARGE);
    let text: string;
    try {
      text = await readCapped(response);
    } catch (error) {
      if (error instanceof Error && error.message === TOO_LARGE) throw error;
      throw new Error('lead webhook response could not be read');
    }
    try {
      return JSON.parse(text);
    } catch {
      throw new Error('lead webhook answered with a body that is not JSON');
    }
  };

  let body: unknown;
  try {
    body = await Promise.race([exchange(), deadline]);
  } finally {
    clearTimeout(timer);
  }

  const id = typeof body === 'object' && body !== null ? (body as Record<string, unknown>).id : undefined;
  const trimmed = typeof id === 'string' ? id.trim() : '';
  if (trimmed.length < 1 || trimmed.length > MAX_ID_LENGTH || /[\u0000-\u001f\u007f]/.test(trimmed)) {
    throw new Error('lead webhook answered without a lead id');
  }
  return { id: trimmed };
}
