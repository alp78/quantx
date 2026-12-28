<!--
  Meter — one ratio against a limit.

  The fill carries severity and the unfilled track is a lighter step of the
  same hue, so the state reads across the whole bar rather than only where the
  fill happens to end. Thresholds are drawn as ticks and each is named: a line
  with no label is a line the reader has to guess at. The names alternate below
  and above the bar, because the last two levels of a kill switch sit close
  together and side by side they would print on top of each other.
-->
<script>
	/** @type {{value?: number, max?: number, tone?: 'accent'|'warning'|'negative',
	 *   ticks?: {at: number, label: string}[], label?: string, class?: string}} */
	let {
		value = 0,
		max = 1,
		tone = 'accent',
		ticks = [],
		label = '',
		class: className = ''
	} = $props();

	const tones = {
		accent: ['var(--accent-primary)', 'var(--accent-track)'],
		warning: ['var(--color-warning)', 'var(--color-warning-bg)'],
		negative: ['var(--color-negative)', 'var(--color-negative-bg)']
	};

	let share = $derived(max > 0 ? Math.min(1, Math.max(0, value / max)) : 0);
	let [fill, track] = $derived(tones[tone] ?? tones.accent);
</script>

<div class={className}>
	{#if ticks.length > 1}
		<div class="relative mb-2 h-4 text-[length:var(--text-xs)] text-muted tnum">
			{#each ticks as tick, i (tick.label)}
				{#if i % 2 === 1}
					<span class="absolute -translate-x-1/2 whitespace-nowrap"
						style="left: {Math.min(100, (tick.at / max) * 100)}%">{tick.label}</span>
				{/if}
			{/each}
		</div>
	{/if}
	<div
		class="relative h-2 rounded-full"
		style="background: {track}"
		role="meter"
		aria-valuemin="0"
		aria-valuemax={max}
		aria-valuenow={value}
		aria-label={label}
	>
		<div
			class="h-full rounded-full transition-[width] duration-300"
			style="width: {share * 100}%; min-width: {value > 0 ? '6px' : '0'}; background: {fill}"
		></div>
		{#each ticks as tick (tick.label)}
			<i
				class="absolute -top-1 h-4 w-px bg-[var(--text-secondary)]"
				style="left: {Math.min(100, (tick.at / max) * 100)}%"
				aria-hidden="true"
			></i>
		{/each}
	</div>
	{#if ticks.length}
		<div class="relative mt-2 h-4 text-[length:var(--text-xs)] text-muted tnum">
			{#each ticks as tick, i (tick.label)}
				{#if i % 2 === 0}
					<span
						class="absolute whitespace-nowrap {tick.at >= max ? '-translate-x-full' : '-translate-x-1/2'}"
						style="left: {Math.min(100, (tick.at / max) * 100)}%"
					>
						{tick.label}
					</span>
				{/if}
			{/each}
		</div>
	{/if}
</div>
