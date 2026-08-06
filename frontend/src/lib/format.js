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

/** @param {string|null|undefined} iso */
export function when(iso) {
	if (!iso) return '—';
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return String(iso);
	return d.toLocaleString(undefined, {
		year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit'
	});
}

/** @param {string|null|undefined} iso */
export function day(iso) {
	if (!iso) return '—';
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return String(iso);
	return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: '2-digit' });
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

export function arrow(/** @type {number|string|null|undefined} */ v) {
	const n = Number(v);
	if (!Number.isFinite(n) || n === 0) return '';
	return n > 0 ? '▲' : '▼';
}
