/**
 * Theme selection, persisted.
 *
 * Dark is the default because this is a screen someone checks at night, and
 * because the chart palette was validated against the dark surface first.
 * The choice is stored on <html data-theme>, which is where the CSS looks.
 */

const KEY = 'quantx.theme';

/** @returns {'dark'|'light'} */
export function current() {
	if (typeof document === 'undefined') return 'dark';
	return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
}

/** @param {'dark'|'light'} theme */
export function apply(theme) {
	if (typeof document === 'undefined') return;
	document.documentElement.setAttribute('data-theme', theme);
	try {
		localStorage.setItem(KEY, theme);
	} catch {
		/* private browsing — the theme just will not persist */
	}
}

export function restore() {
	if (typeof document === 'undefined') return;
	let stored = null;
	try {
		stored = localStorage.getItem(KEY);
	} catch {
		/* ignore */
	}
	apply(stored === 'light' ? 'light' : 'dark');
}

export function toggle() {
	apply(current() === 'dark' ? 'light' : 'dark');
}

/** Read a CSS custom property, so chart code uses the same tokens as the CSS
 *  rather than a second copy of the palette that can drift. */
export function token(/** @type {string} */ name, fallback = '') {
	if (typeof document === 'undefined') return fallback;
	const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
	return value || fallback;
}
