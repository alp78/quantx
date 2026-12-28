<!--
  Badge — a state, never colour alone.

  Every variant renders its own text, so the meaning survives greyscale, a
  colour-vision deficiency and forced-colors mode. That is the whole contract:
  a badge that needs its hue to be understood is a bug.

  `dot` adds a leading mark for states that are scanned down a column, where the
  eye is looking for the odd one out before it reads any of them.
-->
<script>
	/** @type {{variant?: string, dot?: boolean, class?: string, children: import('svelte').Snippet}} */
	let { variant = 'neutral', dot = false, class: className = '', children } = $props();

	/** @type {Record<string, string>} */
	const styles = {
		positive: 'text-positive bg-[var(--color-positive-bg)]',
		negative: 'text-negative bg-[var(--color-negative-bg)]',
		warning: 'text-warning bg-[var(--color-warning-bg)]',
		info: 'text-info bg-[var(--color-info-bg)]',
		accent: 'text-accent bg-[var(--accent-bg)]',
		neutral: 'text-secondary bg-surface-3'
	};
</script>

<span
	class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[length:var(--text-xs)]
		font-medium leading-5 whitespace-nowrap {styles[variant] ?? styles.neutral} {className}"
>
	{#if dot}<i class="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true"></i>{/if}
	{@render children()}
</span>
