<!--
  Badge — a state, never colour alone.

  Every variant renders its own text, so the meaning survives greyscale, a
  colour-vision deficiency and forced-colors mode. That is the whole contract:
  a badge that needs its hue to be understood is a bug.
-->
<script>
	/** @type {{variant?: string, class?: string, children: import('svelte').Snippet}} */
	let { variant = 'neutral', class: className = '', children } = $props();

	/** @type {Record<string, string>} */
	const styles = {
		positive: 'text-positive bg-[var(--color-positive-bg)] border-[var(--color-positive)]',
		negative: 'text-negative bg-[var(--color-negative-bg)] border-[var(--color-negative)]',
		warning: 'text-warning bg-[var(--color-warning-bg)] border-[var(--color-warning)]',
		info: 'text-info bg-[var(--color-info-bg)] border-[var(--color-info)]',
		neutral: 'text-secondary bg-surface-2 border-border-default'
	};
</script>

<span
	class="inline-flex items-center gap-1 rounded-[var(--radius-sm)] border px-2 py-0.5
		text-[11px] font-medium whitespace-nowrap {styles[variant] ?? styles.neutral} {className}"
>
	{@render children()}
</span>
