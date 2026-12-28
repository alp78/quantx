/**
 * The only place that talks to the backend.
 *
 * Every endpoint here is read-only, and that is a property of the *server*, not
 * a convention this file keeps: the API opens both databases `mode=ro` and has
 * no route that writes. There is deliberately no `post` helper — if one is ever
 * needed, adding it should be a visible decision rather than a one-line import.
 *
 * Responses are cached briefly in memory. The underlying data changes once a
 * day, when the trading cycle runs, so re-fetching a 500-bar series because the
 * user switched tabs and switched back is pure waste. `bust` skips the cache
 * for the poll that keeps the header live.
 */

const cache = new Map();

/** How long a cached response stays usable. Shorter than a trading cycle by a
 *  wide margin, long enough to make navigation feel instant. */
const TTL_MS = 30_000;

class ApiError extends Error {
	/** @param {string} message @param {number} status */
	constructor(message, status) {
		super(message);
		this.name = 'ApiError';
		this.status = status;
	}
}

/**
 * @param {string} path
 * @param {{ bust?: boolean, signal?: AbortSignal }} [options]
 * @returns {Promise<any>}
 */
export async function get(path, options = {}) {
	const { bust = false, signal } = options;
	const hit = cache.get(path);
	if (!bust && hit && Date.now() - hit.at < TTL_MS) return hit.value;

	const response = await fetch(path, { signal, headers: { accept: 'application/json' } });
	if (!response.ok) {
		// 503 from /health is a *valid* answer meaning "something needs
		// attention", so it carries a body worth reading rather than being an
		// error to swallow.
		let detail = response.statusText;
		try {
			const body = await response.json();
			detail = body.detail ?? detail;
		} catch {
			/* not JSON — keep the status text */
		}
		throw new ApiError(detail, response.status);
	}
	const value = await response.json();
	cache.set(path, { at: Date.now(), value });
	return value;
}

export function clearCache() {
	cache.clear();
}

export const api = {
	/** Headline state: equity, drawdown, kill switch, open problems. */
	summary: (bust = false) => get('/api/summary', { bust }),
	equity: () => get('/api/equity'),
	positions: () => get('/api/positions'),
	trades: () => get('/api/trades'),
	/** How closed trades ended, commonest first. The distribution is the
	 *  diagnostic — an exit book that is all `delisted` is a data problem. */
	exitReasons: () => get('/api/exit-reasons'),
	cycles: () => get('/api/cycles'),
	/** The stocks the owner chose, and the latest shortlist Claude suggested.
	 *  Read-only like the rest: choosing happens in a terminal. */
	picks: () => get('/api/picks'),
	/** The book at the last cycle's marks: value, unrealised P/L and room to
	 *  the stop per position, plus invested against cash. */
	book: () => get('/api/book'),
	/** Planned price against realised fill, per order, with the aggregate. */
	execution: () => get('/api/execution'),
	/** Per cycle: how many candidates were ranked, and why the rest fell away. */
	funnel: () => get('/api/funnel'),
	/** Symbols this account has traded, with a last close each. */
	instruments: () => get('/api/instruments'),
	/**
	 * One symbol: OHLC, the strategy's own indicator series, its stop, and
	 * every fill against it.
	 * @param {string} symbol
	 * @param {number} bars
	 */
	instrument: (symbol, bars = 500) =>
		get(`/api/instrument/${encodeURIComponent(symbol)}?bars=${bars}`)
};

export { ApiError };
