'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const TEMPLATE = path.resolve(
  __dirname,
  '..',
  '..',
  'skills',
  'google-ads',
  'assets',
  'tracking',
  'landing-page.html',
);

function parseAttrs(raw) {
  const attrs = {};
  const re = /([a-zA-Z_:][-\w:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
  let m;
  while ((m = re.exec(raw))) {
    const value = m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : m[4] !== undefined ? m[4] : '';
    attrs[m[1].toLowerCase()] = value;
  }
  return attrs;
}

function readTemplate(replacements) {
  let html = fs.readFileSync(TEMPLATE, 'utf8').replace(/<!--[\s\S]*?-->/g, '');
  for (const [from, to] of replacements) {
    if (!html.includes(from)) {
      throw new Error('replacement target not found: ' + from);
    }
    html = html.split(from).join(to);
  }
  return html;
}

function parseMarkup(html) {
  const formMatch = /<form\b([^>]*)>([\s\S]*?)<\/form>/i.exec(html);
  if (!formMatch) {
    throw new Error('no form in the template');
  }
  const formAttrs = parseAttrs(formMatch[1]);
  const inputs = [];
  const inputRe = /<input\b([^>]*)>/gi;
  let m;
  while ((m = inputRe.exec(formMatch[2]))) {
    const attrs = parseAttrs(m[1]);
    inputs.push({ name: attrs.name || '', type: (attrs.type || 'text').toLowerCase(), defaultValue: attrs.value || '' });
  }
  const buttonMatch = /<button\b([^>]*)>/i.exec(formMatch[2]);
  const links = [];
  const linkRe = /<a\b([^>]*)>/gi;
  while ((m = linkRe.exec(html))) {
    const attrs = parseAttrs(m[1]);
    if ((attrs.href || '').startsWith('tel:')) {
      links.push(attrs.href);
    }
  }
  const scripts = [];
  const scriptRe = /<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi;
  while ((m = scriptRe.exec(html))) {
    if (!('src' in parseAttrs(m[1]))) {
      scripts.push(m[2]);
    }
  }
  return {
    formId: formAttrs.id || '',
    action: formAttrs.action || '',
    inputs,
    hasButton: Boolean(buttonMatch),
    links,
    scripts,
  };
}

function makeStorage(map, throws) {
  if (throws) {
    return {
      get length() {
        throw new Error('storage blocked');
      },
      getItem() {
        throw new Error('storage blocked');
      },
      setItem() {
        throw new Error('storage blocked');
      },
      removeItem() {
        throw new Error('storage blocked');
      },
    };
  }
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => {
      map.set(key, String(value));
    },
    removeItem: (key) => {
      map.delete(key);
    },
  };
}

function makeDateClass(clock) {
  const RealDate = Date;
  return class PageDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) {
        super(clock.ms);
      } else {
        super(...args);
      }
    }

    static now() {
      return clock.ms;
    }
  };
}

function makeJar(initial) {
  const jar = new Map();
  for (const part of String(initial || '').split('; ')) {
    const eq = part.indexOf('=');
    if (part && eq > 0) {
      jar.set(part.slice(0, eq), part.slice(eq + 1));
    }
  }
  return jar;
}

function loadPage(definition, markup, shared, throwsStorage) {
  const clock = { ms: Date.parse(definition.now) };
  const url = new URL(definition.url);
  const page = {
    clock,
    uncaught: [],
    fetchCalls: [],
    nextResponse: null,
    submitListeners: [],
    clickListeners: [],
  };

  const inputs = markup.inputs.map((input) => ({ ...input, value: input.defaultValue }));
  const button = { type: 'submit', disabled: false };
  const statusEl = { textContent: '' };
  const form = {
    id: markup.formId,
    action: markup.action,
    elements: { namedItem: (name) => inputs.find((input) => input.name === name) || null },
    addEventListener: (type, fn) => {
      if (type === 'submit') {
        page.submitListeners.push(fn);
      }
    },
    querySelector: () => (markup.hasButton ? button : null),
    reset: () => {
      for (const input of inputs) {
        if (input.type !== 'hidden') {
          input.value = input.defaultValue;
        }
      }
    },
  };
  const links = markup.links.map((href) => ({
    href,
    addEventListener: (type, fn) => {
      if (type === 'click') {
        page.clickListeners.push(fn);
      }
    },
  }));

  const document = {
    getElementById: (id) => (id === markup.formId ? form : id === 'lead-status' ? statusEl : null),
    querySelector: () => null,
    querySelectorAll: (selector) => (selector.includes('tel:') ? links : []),
    addEventListener: () => {},
  };
  Object.defineProperty(document, 'cookie', {
    get: () => [...shared.jar].map(([name, value]) => name + '=' + value).join('; '),
    set: (raw) => {
      const parts = String(raw)
        .split(';')
        .map((part) => part.trim());
      const eq = parts[0].indexOf('=');
      const name = parts[0].slice(0, eq);
      const value = parts[0].slice(eq + 1);
      let maxAge = null;
      for (const attr of parts.slice(1)) {
        const match = /^max-age=(-?\d+)$/i.exec(attr);
        if (match) {
          maxAge = Number(match[1]);
        }
      }
      shared.cookieWrites.push({ name, value, max_age: maxAge, raw: String(raw) });
      if (maxAge !== null && maxAge <= 0) {
        shared.jar.delete(name);
      } else {
        shared.jar.set(name, value);
      }
    },
  });

  const location = {
    href: url.href,
    origin: url.origin,
    protocol: url.protocol,
    host: url.host,
    hostname: url.hostname,
    pathname: url.pathname,
    search: url.search,
    hash: url.hash,
  };

  const fetchStub = (target, options) => {
    page.fetchCalls.push({
      url: String(target),
      method: options && options.method,
      body: options && options.body ? JSON.parse(options.body) : null,
    });
    const spec = page.nextResponse || { status: 200, json: {} };
    if (spec.reject) {
      return Promise.reject(new Error('network down'));
    }
    const status = spec.status === undefined ? 200 : spec.status;
    return Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: () => {
        if (spec.text !== undefined) {
          return Promise.resolve().then(() => JSON.parse(spec.text));
        }
        return Promise.resolve(JSON.parse(JSON.stringify(spec.json === undefined ? null : spec.json)));
      },
      text: () => Promise.resolve(spec.text !== undefined ? spec.text : JSON.stringify(spec.json)),
    });
  };

  const sandbox = {
    URLSearchParams,
    URL,
    setTimeout,
    clearTimeout,
    console,
    Date: makeDateClass(clock),
    fetch: fetchStub,
    location,
    document,
  };
  Object.defineProperty(sandbox, 'localStorage', {
    configurable: true,
    get: () => {
      if (throwsStorage) {
        throw new Error('storage blocked');
      }
      return shared.localStorage;
    },
  });
  Object.defineProperty(sandbox, 'sessionStorage', {
    configurable: true,
    get: () => {
      if (throwsStorage) {
        throw new Error('storage blocked');
      }
      return page.sessionStorage;
    },
  });
  page.sessionStorage = makeStorage(new Map(), false);

  const context = vm.createContext(sandbox);
  sandbox.window = vm.runInContext('globalThis', context);
  page.context = context;
  page.sandbox = sandbox;
  page.inputs = inputs;
  page.button = button;
  page.statusEl = statusEl;
  page.links = links;
  return page;
}

function runScripts(page, markup, skip) {
  for (const body of markup.scripts) {
    if (skip.some((fragment) => body.includes(fragment))) {
      continue;
    }
    try {
      vm.runInContext(body, page.context);
    } catch (error) {
      page.uncaught.push(String((error && error.stack) || error));
    }
  }
}

function tick() {
  return new Promise((resolve) => setImmediate(resolve));
}

async function runStep(step, page) {
  if (step.now) {
    page.clock.ms = Date.parse(step.now);
  }
  if (step.type === 'consent') {
    try {
      vm.runInContext('applyConsent(' + JSON.stringify(step.choice) + ')', page.context);
    } catch (error) {
      page.uncaught.push(String((error && error.stack) || error));
    }
    return {};
  }
  if (step.type === 'submit') {
    for (const [name, value] of Object.entries(step.fields || {})) {
      const input = page.inputs.find((candidate) => candidate.name === name);
      if (input) {
        input.value = value;
      }
    }
    page.nextResponse = {
      status: step.status,
      json: step.json,
      text: step.text,
      reject: step.reject,
    };
    if (step.gtag_throws && page.sandbox.dataLayer) {
      page.sandbox.dataLayer.push = () => {
        throw new Error('gtag unavailable');
      };
    }
    const event = {
      type: 'submit',
      cancelable: true,
      defaultPrevented: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
    };
    const pending = [];
    for (const listener of page.submitListeners) {
      try {
        pending.push(Promise.resolve(listener(event)));
      } catch (error) {
        page.uncaught.push(String((error && error.stack) || error));
      }
    }
    for (const promise of pending) {
      try {
        await promise;
      } catch (error) {
        page.uncaught.push(String((error && error.stack) || error));
      }
    }
    await tick();
    return { default_prevented: event.defaultPrevented };
  }
  if (step.type === 'click_tel') {
    for (const listener of page.clickListeners) {
      try {
        listener({ type: 'click' });
      } catch (error) {
        page.uncaught.push(String((error && error.stack) || error));
      }
    }
    return {};
  }
  throw new Error('unknown step type: ' + step.type);
}

function dump(value) {
  return JSON.parse(JSON.stringify(value === undefined ? null : value));
}

async function main() {
  const scenario = JSON.parse(fs.readFileSync(0, 'utf8'));
  const markup = parseMarkup(readTemplate(scenario.replacements || []));
  const skip = scenario.skip_scripts_containing || [];
  const throwsStorage = Boolean(scenario.storage_throws);
  const shared = {
    jar: makeJar(scenario.cookie),
    cookieWrites: [],
    localStorage: makeStorage(new Map(Object.entries(scenario.local_storage || {})), false),
  };

  const pages = (scenario.pages || []).map((definition) => {
    const page = loadPage(definition, markup, shared, throwsStorage);
    runScripts(page, markup, skip);
    return page;
  });

  const stepResults = [];
  for (const step of scenario.steps || []) {
    const page = pages[step.page || 0];
    stepResults.push(await runStep(step, page));
  }

  let toE164 = null;
  if (scenario.to_e164 && pages.length) {
    const fn = pages[0].sandbox.toE164;
    toE164 = scenario.to_e164.map(([input, countryCode]) => fn(input, countryCode));
  }

  const result = {
    pages: pages.map((page) => ({
      fetch_calls: page.fetchCalls,
      data_layer: Array.from(page.sandbox.dataLayer || []).map((entry) => dump(Array.from(entry))),
      status_text: page.statusEl.textContent,
      submit_disabled: page.button.disabled,
      hidden_inputs: Object.fromEntries(
        page.inputs.filter((input) => input.type === 'hidden').map((input) => [input.name, input.value]),
      ),
      uncaught: page.uncaught,
    })),
    steps: stepResults,
    cookie_jar: Object.fromEntries(shared.jar),
    cookie_writes: shared.cookieWrites,
    to_e164: toE164,
  };
  process.stdout.write(JSON.stringify(result));
}

main().catch((error) => {
  process.stderr.write(String((error && error.stack) || error) + '\n');
  process.exit(1);
});
