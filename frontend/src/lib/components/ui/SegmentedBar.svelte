<!--
  SegmentedBar — one whole, split into parts. The thin form: no text on the bar,
  because the list underneath already gives each part's name, amount and share.

  Parts are separated by a 2px gap in the surface colour rather than a stroke —
  a border around a mark is ink that is not data. A part at zero draws nothing.
-->
<script>
	/** @type {{parts?: {label: string, value: number, color: string}[], class?: string}} */
	let { parts = [], class: className = '' } = $props();

	let live = $derived(parts.filter((p) => p.value > 0));
	let total = $derived(live.reduce((sum, p) => sum + p.value, 0));
	let summary = $derived(
		live.map((p) => `${p.label} ${((p.value / total) * 100).toFixed(0)}%`).join(', ')
	);
</script>

{#if total > 0}
	<div class="flex h-2 gap-[2px] {className}" role="img" aria-label={summary}>
		{#each live as part, i (part.label)}
			<div
				class="h-full {i === 0 ? 'rounded-l-full' : ''} {i === live.length - 1 ? 'rounded-r-full' : ''}"
				style="width: {(part.value / total) * 100}%; background: {part.color}"
				title="{part.label}: {((part.value / total) * 100).toFixed(0)}%"
			></div>
		{/each}
	</div>
{/if}
