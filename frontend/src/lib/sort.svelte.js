/**
 * Column sorting for a table, as a small piece of reactive state.
 *
 * Blanks sink in BOTH directions: a missing value is not "smallest", it is
 * absent, and a biggest-first view must not open with a screen of dashes.
 * Numbers compare as numbers — including numeric strings, which is how the API
 * sends decimals — so 100 does not land before 9.
 *
 * @template T
 * @param {string} initialKey
 * @param {'asc'|'desc'} [initialDir]
 */
export function createSort(initialKey, initialDir = 'asc') {
	let key = $state(initialKey);
	let dir = $state(initialDir);

	/** @param {unknown} v */
	const blank = (v) => v === null || v === undefined || v === '';

	return {
		get key() {
			return key;
		},
		get dir() {
			return dir;
		},
		/** @param {string} next */
		toggle(next) {
			if (key === next) dir = dir === 'asc' ? 'desc' : 'asc';
			else {
				key = next;
				// A fresh column opens largest-first: that is the end of a column
				// of figures people are nearly always looking for.
				dir = 'desc';
			}
		},
		/** @param {string} k @returns {'ascending'|'descending'|'none'} */
		aria(k) {
			return key === k ? (dir === 'asc' ? 'ascending' : 'descending') : 'none';
		},
		/**
		 * @param {T[]} rows
		 * @returns {T[]}
		 */
		apply(rows) {
			const sign = dir === 'asc' ? 1 : -1;
			return [...rows].sort((x, y) => {
				const a = /** @type {any} */ (x)[key];
				const b = /** @type {any} */ (y)[key];
				if (blank(a) || blank(b)) return blank(a) && blank(b) ? 0 : blank(a) ? 1 : -1;
				const na = Number(a);
				const nb = Number(b);
				if (Number.isFinite(na) && Number.isFinite(nb)) return (na - nb) * sign;
				return String(a).localeCompare(String(b)) * sign;
			});
		}
	};
}
