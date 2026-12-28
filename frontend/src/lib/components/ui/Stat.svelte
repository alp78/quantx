<!--
  Stat — a labelled number: label · value · optional delta · optional hint.

  The value uses proportional figures: tabular-nums gives every digit the width
  of a zero, which makes a number like 121 look loose at display size. Columns
  of figures get .tnum; a standalone value does not.

  `hero` is the one number a view leads with, and there is exactly one per page.
  It is set in the same sans as everything else — a display face on the headline
  figure reads as decoration, not as data.
-->
<script>
	import { arrow } from '#lib/format.js';

	/** @type {{label?: string, value?: string|number, change?: number|string|null,
	 *   changeSuffix?: string, changeLabel?: string, hint?: string, size?: string,
	 *   tone?: string|null, class?: string}} */
	let {
		label = '',
		value = '—',
		change = null,
		changeSuffix = '%',
		changeLabel = '',
		hint = '',
		size = 'md',
		tone = null,
		class: className = ''
	} = $props();

	/** @type {Record<string, string>} */
	const sizes = {
		sm: 'text-[length:var(--text-md)]',
		md: 'text-[length:var(--text-lg)]',
		lg: 'text-[length:var(--text-xl)]',
		hero: 'text-[40px] sm:text-[length:var(--text-hero)] tracking-[-0.035em]'
	};

	let n = $derived(Number(change));
	let hasChange = $derived(change !== null && change !== '' && Number.isFinite(n));
	let changeTone = $derived(
		!hasChange || n === 0 ? 'text-muted' : n > 0 ? 'text-positive' : 'text-negative'
	);
</script>

<div class="flex min-w-0 flex-col gap-1 {className}">
	{#if label}
		<span class="label">{label}</span>
	{/if}
	<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
		<span
			class="{sizes[size] ?? sizes.md} font-semibold leading-none tracking-[-0.02em]
				{tone ?? 'text-primary'}"
		>
			{value}
		</span>
		{#if hasChange}
			<span class="text-[length:var(--text-sm)] font-medium tnum {changeTone}">
				{arrow(n)}
				{n > 0 ? '+' : ''}{n.toFixed(2)}{changeSuffix}
				{#if changeLabel}<span class="font-normal text-muted">{changeLabel}</span>{/if}
			</span>
		{/if}
	</div>
	{#if hint}
		<span class="text-[length:var(--text-sm)] leading-snug text-muted">{hint}</span>
	{/if}
</div>
