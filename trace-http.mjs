// Passive tracing of the Node client's own HTTP requests. Never record headers,
// request/response bodies, query strings, or credentials.
import { channel } from 'node:diagnostics_channel';
import { appendFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';

const requests = new WeakMap();
const output = process.env.BENCH_HTTP_TRACE;
if (output) {
  channel('undici:request:create').subscribe(({ request }) => {
    requests.set(request, { start: performance.now(), timestamp: new Date().toISOString() });
  });
  channel('undici:request:headers').subscribe(({ request, response }) => {
    const state = requests.get(request);
    if (state) Object.assign(state, { ttfbMs: performance.now() - state.start, status: response.statusCode });
  });
  const finish = (request, error) => {
    const state = requests.get(request);
    if (!state) return;
    requests.delete(request);
    appendFileSync(output, JSON.stringify({
      timestamp: state.timestamp,
      method: request.method,
      origin: String(request.origin),
      path: request.path.split('?')[0],
      status: state.status,
      ttfbMs: state.ttfbMs,
      totalMs: performance.now() - state.start,
      error: error?.code ?? (error ? error.name : undefined),
    }) + '\n');
  };
  channel('undici:request:trailers').subscribe(({ request }) => finish(request));
  channel('undici:request:error').subscribe(({ request, error }) => finish(request, error));
}
