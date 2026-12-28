<!--
  StopRoom — how far each position is from being sold, as a meter list.

  One row per position: a name, a bar, a figure, bars on a common scale so the
  eye can run down them. This is the only view in the dashboard that says what
  might happen *tomorrow* — everything else is history.

  The 3% line is the threshold past which a position is flagged. It runs down
  every row and is named once; a row inside it switches to the reserved
  critical colour AND says "near stop" in words, because hue alone would not
  survive a colour-vision deficiency or a greyscale print.
-->
<script>
	import { resolve } from '$app/paths';
	import { ratio, ticker } from '#lib/format.js';
	import Badge from '#lib/components/ui/Badge.svelte';

	/** @type {{rows?: {symbol: string, room: number|null}[], threshold?: number, limit?: number}} */
	let { rows = [], threshold = 0.03, limit = 0 } = $props();

	let sorted = $derived(
		[...rows]
			.filter((r) => r.room !== null && Number.isFinite(Number(r.room)))
			.sort((a, b) => Number(a.room) - Number(b.room))
	);
	let shown = $derived(limit > 0 ? sorted.slice(0, limit) : sorted);
	// A common scale for every bar, with headroom so the widest one is not
	// flush against the edge and the threshold never sits at the far right.
	let scale = $derived(Math.max(threshold * 3, ...sorted.map((r) => Number(r.room))) * 1.08);
	let mark = $derived((threshold / scale) * 100);
</script>

<div
	class="grid items-center gap-x-3 gap-y-3"
	style="grid-template-columns: 4rem minmax(0, 1fr) 3.25rem minmax(0, auto)"
>
	<span></span>
	<div class="relative h-4" aria-hidden="true">
		<span
			class="absolute whitespace-nowrap pl-1.5 text-[length:var(--text-xs)] text-muted tnum"
			style="left: {mark}%"
		>
			flagged below {ratio(threshold, 0)}
		</span>
	</div>
	<span></span>
	<span></span>

	{#each shown as row (row.symbol)}
		{const room = $derived(Number(row.room))}
		{const near = $derived(room < threshold)}
		<a href={resolve(`/inspect?symbol=${row.symbol}`)} class="link mono text-[length:var(--text-sm)]">
			{ticker(row.symbol)}
		</a>
		<div
			class="relative h-2 rounded-full"
			style="background: {near ? 'var(--color-negative-bg)' : 'var(--accent-track)'}"
		>
			<div
				class="h-full rounded-full transition-[width] duration-300"
				style="width: {Math.max(1.5, (Math.max(0, room) / scale) * 100)}%;
					background: {near ? 'var(--color-negative)' : 'var(--accent-primary)'}"
			></div>
			<!-- Overshoots the bar by half the row gap each way, so the ticks of
			     consecutive rows meet and read as one line down the list. -->
			<i
				class="absolute -top-[8px] -bottom-[8px] border-l border-dashed border-[var(--text-secondary)]"
				style="left: {mark}%"
				aria-hidden="true"
			></i>
		</div>
		<span class="text-right text-[length:var(--text-sm)] font-medium text-primary tnum">
			{ratio(room)}
		</span>
		<span class="flex justify-end">
			{#if near}<Badge variant="negative" dot>near stop</Badge>{/if}
		</span>
	{/each}
</div>
