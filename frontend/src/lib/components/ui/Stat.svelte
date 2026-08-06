<!--
  Stat — a labelled number, optionally with a change beside it.

  The value uses proportional figures: tabular-nums gives every digit the width
  of a zero, which makes a number like 121 look loose at display size. Columns
  of figures get .tnum; a standalone value does not.
-->
<script>
	import { arrow } from '$lib/format.js';

	/** @type {{label?: string, value?: string|number, change?: number|string|null,
	 *   changeSuffix?: string, hint?: string, size?: string, tone?: string|null, class?: string}} */
	let {
		label = '',
		value = '—',
		change = null,
		changeSuffix = '%',
		hint = '',
		size = 'md',
		tone = null,
		class: className = ''
	} = $props();

	/** @type {Record<string, string>} */
	const sizes = { sm: 'text-[15px]', md: 'text-[20px]', lg: 'text-[28px]' };

	let changeTone = $derived(
		change === null || !Number.isFinite(Number(change))
			? 'text-muted'
			: Number(change) > 0
				? 'text-positive'
				: Number(change) < 0
					? 'text-negative'
					: 'text-muted'
	);
</script>

<div class="flex flex-col gap-0.5 {className}">
	{#if label}
		<span class="text-[10px] font-medium uppercase tracking-[0.06em] text-muted">{label}</span>
	{/if}
	<div class="flex items-baseline gap-2">
		<span class="{sizes[size] ?? sizes.md} font-semibold leading-tight {tone ?? 'text-primary'}">
			{value}
		</span>
		{#if change !== null && Number.isFinite(Number(change))}
			<span class="text-[12px] font-medium tnum {changeTone}">
				{arrow(change)}
				{Number(change) > 0 ? '+' : ''}{Number(change).toFixed(2)}{changeSuffix}
			</span>
		{/if}
	</div>
	{#if hint}
		<span class="text-[11px] text-muted">{hint}</span>
	{/if}
</div>
