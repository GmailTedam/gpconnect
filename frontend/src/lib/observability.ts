/**
 * Symphonix-Health Frontend Observability Client (canonical, vendored to siblings)
 *
 * CANONICAL SOURCE: symphonix-health/workspace-tooling/frontend-shims/observability.ts
 * DO NOT EDIT directly in a sibling repo. Re-run
 *   `bash workspace-tooling/frontend-shims/vendor-into-sibling.sh <sibling>`
 * to refresh the vendored copy when this file changes.
 *
 * --------------------------------------------------------------------------- *
 *
 * Collects PHI-scrubbed Web Vitals (CLS, LCP, INP) and closed-enum JS errors,
 * batching them through BulletTrain api_gateway (`POST /api/observability/v1/telemetry`,
 * L-308 hub mediation) using authenticated `fetch(..., { credentials: 'include',
 * keepalive: true })` gated on session entitlement.
 *
 * Vite proxy rule the sibling needs (in `frontend/vite.config.ts`):
 *
 *   server: {
 *     proxy: {
 *       '/api/observability': {
 *         target: 'http://127.0.0.1:8000',
 *         changeOrigin: true,
 *       },
 *     },
 *   }
 */

export interface TelemetryEvent {
  name: string;
  type: 'gauge' | 'event' | 'error' | 'web-vital';
  value?: number;
  tags?: Record<string, string | number | boolean>;
  timestamp: string;
  requestId?: string;
  sessionId: string;
  url: string;
  userAgent: string;
}

export interface TelemetryOptions {
  app?: string;
  env?: 'local_dev' | 'ci' | 'staging' | 'prod' | 'unknown';
  trackRoutes?: boolean;
  trackApiErrors?: boolean;
}

const FLUSH_INTERVAL_MS = 5_000;
const FLUSH_THRESHOLD = 50;
const MAX_BATCH_BYTES = 32_768; // Strictly below browser 64 KB keepalive cap
const ENDPOINT = '/api/observability/v1/telemetry';

const CLOSED_ERROR_NAMES = new Set([
  'TypeError',
  'ReferenceError',
  'SyntaxError',
  'RangeError',
  'NetworkError',
  'AbortError',
]);

let _sessionId = '';
let _lastRequestId: string | undefined;
let _buffer: TelemetryEvent[] = [];
let _flushTimer: ReturnType<typeof setInterval> | null = null;
let _initialized = false;
let _entitled = false;
let _appSlug = 'other';
let _envName: 'local_dev' | 'ci' | 'staging' | 'prod' | 'unknown' = 'unknown';
let _authHeaderProvider: (() => Record<string, string>) | null = null;
let _lastRouteTemplate = '';
let _routeCleanup: (() => void) | null = null;

function isKillSwitched(): boolean {
  const g = globalThis as {
    __SYMPHONIX_TELEMETRY_DISABLED__?: boolean;
    process?: { env?: { VITE_TELEMETRY_DISABLED?: string; NODE_ENV?: string } };
  };
  if (g.__SYMPHONIX_TELEMETRY_DISABLED__ === true) return true;
  if (g.process?.env?.VITE_TELEMETRY_DISABLED === '1') return true;
  return false;
}

function isSyntheticDemoDom(): boolean {
  if (typeof document === 'undefined') return false;
  const root = document.documentElement;
  if (root?.getAttribute('data-mode') === 'simulation') return true;
  if (root?.getAttribute('data-stageshow-synthetic') === 'true') return true;
  if (root?.getAttribute('data-evidence-eligible') === 'false') return true;
  return Boolean(
    document.querySelector(
      '[data-mode="simulation"],[data-stageshow-synthetic="true"],[data-evidence-eligible="false"]',
    ),
  );
}

function resolveTheme(): 'light' | 'dark' | 'high-contrast' | 'unknown' {
  if (typeof document === 'undefined') return 'unknown';
  const raw = (document.documentElement?.getAttribute('data-theme') || '').toLowerCase();
  if (raw === 'light' || raw === 'dark' || raw === 'high-contrast') return raw;
  if (raw === 'system' && typeof window !== 'undefined' && window.matchMedia) {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  return 'unknown';
}

/** Synchronously scrub URL into a PHI-free route template (strips query/hash/UUID/NHS/numeric IDs). */
export function scrubUrlToRouteTemplate(rawUrl: string): string {
  if (!rawUrl) return '/';
  let pathname = rawUrl;
  try {
    const parsed = new URL(rawUrl, 'http://localhost');
    pathname = parsed.pathname || '/';
  } catch {
    pathname = rawUrl.split('?')[0].split('#')[0] || '/';
  }
  const segments = pathname.split('/').map((seg) => {
    if (!seg) return '';
    // UUID v1-v5
    if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(seg)) {
      return ':id';
    }
    // 10-digit NHS number (with or without hyphens) or numeric IDs
    if (/^\d{3}-?\d{3}-?\d{4}$/.test(seg) || /^\d+$/.test(seg)) {
      return ':id';
    }
    return seg;
  });
  return segments.join('/') || '/';
}

function normalizeErrorName(err: unknown): string {
  const raw = err instanceof Error ? err.name : 'Other';
  return CLOSED_ERROR_NAMES.has(raw) ? raw : 'Other';
}

function getSessionId(): string {
  if (!_sessionId) {
    _sessionId =
      typeof crypto !== 'undefined' && crypto.randomUUID
        ? crypto.randomUUID()
        : `sid-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }
  return _sessionId;
}

function buildEvent(
  name: string,
  type: TelemetryEvent['type'],
  value?: number,
  tags?: Record<string, string | number | boolean>,
): TelemetryEvent {
  const safeTags: Record<string, string | number | boolean> = {
    app: _appSlug,
    theme: resolveTheme(),
    env: _envName,
    ...(tags || {}),
  };
  return {
    name,
    type,
    value,
    tags: safeTags,
    timestamp: new Date().toISOString(),
    requestId: _lastRequestId,
    sessionId: getSessionId(),
    url: typeof window !== 'undefined' ? scrubUrlToRouteTemplate(window.location.href) : '/',
    userAgent: typeof navigator !== 'undefined' ? navigator.userAgent : '',
  };
}

function flush(): void {
  if (_buffer.length === 0) return;
  if (!_entitled || isKillSwitched() || isSyntheticDemoDom()) {
    _buffer = [];
    return;
  }

  const batch = _buffer;
  _buffer = [];

  let payload = JSON.stringify(batch);
  if (payload.length > MAX_BATCH_BYTES) {
    // Keep most recent events within the 32 KB keepalive cap
    const trimmed: TelemetryEvent[] = [];
    let size = 2;
    for (let i = batch.length - 1; i >= 0; i -= 1) {
      const itemStr = JSON.stringify(batch[i]);
      if (size + itemStr.length + 1 > MAX_BATCH_BYTES) break;
      trimmed.unshift(batch[i]);
      size += itemStr.length + 1;
    }
    payload = JSON.stringify(trimmed);
  }

  if (typeof fetch !== 'undefined') {
    const authHeaders = _authHeaderProvider ? _authHeaderProvider() : {};
    fetch(ENDPOINT, {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...authHeaders,
      },
      body: payload,
      keepalive: true,
    }).catch(() => {
      // Silently discard -- telemetry must never block or retry-storm clinical UIs
    });
  }
}

function enqueue(event: TelemetryEvent): void {
  if (!_initialized || !_entitled || isKillSwitched() || isSyntheticDemoDom()) return;
  _buffer.push(event);
  if (_buffer.length >= FLUSH_THRESHOLD) {
    flush();
  }
}

export function setTelemetryEntitled(enabled: boolean): void {
  _entitled = Boolean(enabled);
  if (!_entitled) {
    _buffer = [];
  }
}

export function setAuthHeaderProvider(provider: (() => Record<string, string>) | null): void {
  _authHeaderProvider = provider;
}

export function initTelemetry(options?: TelemetryOptions): void {
  if (options?.app) _appSlug = options.app;
  if (options?.env) _envName = options.env;
  if (_initialized) return;
  _initialized = true;

  const g = globalThis as { process?: { env?: { NODE_ENV?: string } } };
  if (g.process?.env?.NODE_ENV === 'test') return;

  _flushTimer = setInterval(flush, FLUSH_INTERVAL_MS);

  if (typeof window !== 'undefined') {
    window.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') flush();
    });
    window.addEventListener('pagehide', flush);

    if (options?.trackRoutes !== false && !_routeCleanup) {
      const recordRoute = () => {
        const nextRoute = scrubUrlToRouteTemplate(window.location.href);
        if (nextRoute === _lastRouteTemplate) return;
        const prevRoute = _lastRouteTemplate || '/';
        _lastRouteTemplate = nextRoute;
        logEvent('route_view', { path: nextRoute, from_path: prevRoute });
      };

      const origPush = window.history.pushState.bind(window.history);
      const origReplace = window.history.replaceState.bind(window.history);
      window.history.pushState = (...args: Parameters<History['pushState']>) => {
        origPush(...args);
        recordRoute();
      };
      window.history.replaceState = (...args: Parameters<History['replaceState']>) => {
        origReplace(...args);
        recordRoute();
      };
      window.addEventListener('popstate', recordRoute);
      window.addEventListener('hashchange', recordRoute);

      let origFetch: typeof window.fetch | null = null;
      if (options?.trackApiErrors !== false && typeof window.fetch === 'function') {
        origFetch = window.fetch.bind(window);
        window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
          const rawUrl = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
          const resp = await origFetch!(input, init);
          if (
            (resp.status >= 500 || resp.status === 404) &&
            rawUrl.includes('/api/') &&
            !rawUrl.includes('/api/observability/')
          ) {
            logEvent('route_api_error', {
              path: scrubUrlToRouteTemplate(window.location.href),
              api_path: scrubUrlToRouteTemplate(rawUrl),
              status: resp.status,
            });
          }
          return resp;
        };
      }

      _routeCleanup = () => {
        window.history.pushState = origPush;
        window.history.replaceState = origReplace;
        window.removeEventListener('popstate', recordRoute);
        window.removeEventListener('hashchange', recordRoute);
        if (origFetch) window.fetch = origFetch;
      };
      recordRoute();
    }
  }
}

export function setLastRequestId(id: string): void {
  _lastRequestId = id;
}

export function getLastRequestId(): string | undefined {
  return _lastRequestId;
}

export function logGauge(
  name: string,
  value: number,
  tags?: Record<string, string | number | boolean>,
): void {
  enqueue(buildEvent(name, 'gauge', value, tags));
}

export function logEvent(
  name: string,
  tags?: Record<string, string | number | boolean>,
): void {
  enqueue(buildEvent(name, 'event', undefined, tags));
}

/** Record a PHI-free error using closed-enum Error.name (raw message/stack stripped). */
export function logError(
  error: unknown,
  tags?: Record<string, string | number | boolean>,
): void {
  enqueue(
    buildEvent('error', 'error', undefined, {
      error_name: normalizeErrorName(error),
      ...(tags || {}),
    }),
  );
}

export function logWebVital(name: string, value: number, rating: string): void {
  enqueue(buildEvent(name, 'web-vital', value, { rating }));
}

export function flushTelemetry(): void {
  flush();
}

export function destroyTelemetry(): void {
  if (_routeCleanup) {
    _routeCleanup();
    _routeCleanup = null;
  }
  _lastRouteTemplate = '';
  if (_flushTimer) {
    clearInterval(_flushTimer);
    _flushTimer = null;
  }
  flush();
  _initialized = false;
  _buffer = [];
}
