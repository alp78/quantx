/**
 * Shared formatters. One definition per number shape, so a price rendered in a
 * table and the same price in a tooltip cannot disagree about decimals.
 */

export function money(/** @type {number|string|null|undefined} */ v, dp = 2) {
	if (v === null || v === undefined || v === '') return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	return n.toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp });
}

/**
 * An account-level amount in dollars. The sign goes before the symbol
 * ("−$12.40", not "$-12.40"), and it is a real minus, not a hyphen.
 */
export function usd(/** @type {number|string|null|undefined} */ v, dp = 2) {
	if (v === null || v === undefined || v === '') return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	const body = Math.abs(n).toLocaleString('en-US', {
		minimumFractionDigits: dp,
		maximumFractionDigits: dp
	});
	return `${n < 0 ? '−' : ''}$${body}`;
}

/** As `usd`, but always signed — for P/L, where the sign is the information. */
export function usdSigned(/** @type {number|string|null|undefined} */ v, dp = 2) {
	const n = Number(v);
	if (v === null || v === undefined || v === '' || !Number.isFinite(n)) return '—';
	return n > 0 ? `+${usd(n, dp)}` : usd(n, dp);
}

/** How long ago, in the coarsest unit that is still honest. */
export function ago(/** @type {string|null|undefined} */ iso) {
	if (!iso) return '—';
	const then = new Date(iso).getTime();
	if (Number.isNaN(then)) return '—';
	const minutes = Math.max(0, Math.round((Date.now() - then) / 60_000));
	if (minutes < 60) return `${minutes} min ago`;
	const hours = Math.round(minutes / 60);
	if (hours < 36) return `${hours} h ago`;
	return `${Math.round(hours / 24)} days ago`;
}

/** A percentage already expressed in percent (12.3 -> "12.3%"). */
export function pct(/** @type {number|string|null|undefined} */ v, dp = 2) {
	if (v === null || v === undefined) return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	return `${n.toFixed(dp)}%`;
}

/** A fraction expressed as a ratio (0.123 -> "12.3%"). */
export function ratio(/** @type {number|string|null|undefined} */ v, dp = 1) {
	if (v === null || v === undefined) return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	return `${(n * 100).toFixed(dp)}%`;
}

/** Always carries its sign, because the sign is the information. */
export function signed(/** @type {number|string|null|undefined} */ v, dp = 2, suffix = '') {
	if (v === null || v === undefined) return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	return `${n > 0 ? '+' : ''}${n.toFixed(dp)}${suffix}`;
}

/** Fractional share counts: enough places to be exact, no trailing noise. */
export function units(/** @type {number|string|null|undefined} */ v) {
	if (v === null || v === undefined) return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	return n.toFixed(9).replace(/0+$/, '').replace(/\.$/, '');
}

/**
 * Dates and times are shown in UTC, and say so where a time is involved.
 *
 * Everything this system does is keyed to a trading session: cycle 20261225
 * decided on the bar of 25 December. Rendered in the viewer's own zone, a run
 * at 23:45 UTC lands on the 26th anywhere east of London, and the table then
 * disagrees with the cycle id printed beside it.
 *
 * @param {string|null|undefined} iso
 */
export function when(iso) {
	if (!iso) return '—';
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return String(iso);
	const stamp = d.toLocaleString('en-GB', {
		timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric',
		hour: '2-digit', minute: '2-digit', hour12: false
	});
	return `${stamp} UTC`;
}

/** @param {string|null|undefined} iso */
export function day(iso) {
	if (!iso) return '—';
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return String(iso);
	return d.toLocaleDateString('en-GB', {
		timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric'
	});
}

/** Ticker without the exchange suffix, for display only. */
export function ticker(/** @type {string|null|undefined} */ symbol) {
	return String(symbol ?? '').replace(/\.[A-Z]+$/, '');
}

/** Direction class for a signed value. Paired with a sign or arrow everywhere
 *  it is used — hue never carries the direction alone. */
export function tone(/** @type {number|string|null|undefined} */ v) {
	if (v === null || v === undefined || !Number.isFinite(Number(v))) return 'text-muted';
	const n = Number(v);
	return n > 0 ? 'text-positive' : n < 0 ? 'text-negative' : 'text-muted';
}

/** A fraction as a signed percentage (0.123 -> "+12.3%"), never "+-0.0%". */
export function signedRatio(/** @type {number|string|null|undefined} */ v, dp = 1) {
	if (v === null || v === undefined) return '—';
	const n = Number(v);
	if (!Number.isFinite(n)) return '—';
	const body = (Math.abs(n) * 100).toFixed(dp);
	if (Number(body) === 0) return `${body}%`;
	return `${n > 0 ? '+' : '−'}${body}%`;
}

export function arrow(/** @type {number|string|null|undefined} */ v) {
	const n = Number(v);
	if (!Number.isFinite(n) || n === 0) return '';
	return n > 0 ? '▲' : '▼';
}
