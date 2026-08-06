<script>
	import { base } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '$lib/api.js';
	import { money, ratio, units, ticker } from '$lib/format.js';
	import Card from '$lib/components/ui/Card.svelte';
	import Badge from '$lib/components/ui/Badge.svelte';
	import EmptyState from '$lib/components/ui/EmptyState.svelte';

	/** @type {import('$lib/types.js').PositionRow[]} */
	let positions = $state([]);
	let loading = $state(true);

	onMount(async () => {
		positions = await api.positions().catch(() => []);
		loading = false;
	});

	let sorted = $derived([...positions].sort((a, b) => a.stop_distance - b.stop_distance));
	let widest = $derived(Math.max(0.01, ...positions.map((p) => p.stop_distance)));
</script>

<h1 class="mb-[var(--space-lg)] text-[15px] font-semibold text-primary">Book</h1>

<Card title="How close each stop is"
	subtitle="distance from the mark down to the stop, tightest first — the only view here that says what might happen tomorrow">
	{#if loading}
		<p class="text-[12px] text-muted">Loading…</p>
	{:else if !sorted.length}
		<EmptyState title="Nothing held" />
	{:else}
		<div class="flex flex-col gap-2">
			{#each sorted as p (p.symbol)}
				<div class="flex items-center gap-3">
					<a href="{base}/inspect?symbol={p.symbol}"
						class="w-16 shrink-0 text-[12px] font-medium text-primary hover:text-accent">
						{ticker(p.symbol)}
					</a>
					<div class="h-5 flex-1 overflow-hidden rounded-[var(--radius-sm)] bg-surface-2">
						<div class="h-full rounded-[var(--radius-sm)] transition-all"
							style="width: {Math.max(2, (p.stop_distance / widest) * 100)}%;
								background: {p.stop_distance < 0.03 ? 'var(--color-negative)' : 'var(--series-1)'}"
						></div>
					</div>
					<span class="w-14 shrink-0 text-right text-[12px] tnum text-secondary">
						{ratio(p.stop_distance)}
					</span>
					{#if p.stop_distance < 0.03}
						<Badge variant="negative">near stop</Badge>
					{:else}
						<span class="w-[74px]"></span>
					{/if}
				</div>
			{/each}
		</div>
		<p class="mt-4 text-[11px] text-muted">
			The bar past which a position is cut is drawn in the reserved critical colour and
			labelled — never colour alone.
		</p>
	{/if}
</Card>

<Card class="mt-[var(--space-lg)]" title="Positions" padding={false}>
	{#if sorted.length}
		<div class="overflow-x-auto">
			<table class="w-full text-[12px]">
				<thead>
					<tr class="border-b border-border-subtle text-[10px] uppercase tracking-[0.06em] text-muted">
						<th class="px-4 py-2 text-left font-medium">Symbol</th>
						<th class="px-4 py-2 text-right font-medium">Units</th>
						<th class="px-4 py-2 text-right font-medium">Entry</th>
						<th class="px-4 py-2 text-right font-medium">Stop</th>
						<th class="px-4 py-2 text-right font-medium">High water</th>
						<th class="px-4 py-2 text-right font-medium">Room</th>
						<th class="px-4 py-2 text-right font-medium">Held</th>
					</tr>
				</thead>
				<tbody>
					{#each sorted as p (p.symbol)}
						<tr class="border-b border-border-subtle last:border-0 hover:bg-surface-2">
							<td class="px-4 py-2">
								<a class="font-medium text-primary hover:text-accent"
									href="{base}/inspect?symbol={p.symbol}">{ticker(p.symbol)}</a>
							</td>
							<td class="px-4 py-2 text-right tnum text-muted">{units(p.units)}</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{money(p.entry_price)}</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{money(p.stop)}</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{money(p.high_water)}</td>
							<td class="px-4 py-2 text-right tnum {p.stop_distance < 0.03 ? 'text-negative' : 'text-secondary'}">
								{ratio(p.stop_distance)}
							</td>
							<td class="px-4 py-2 text-right tnum text-muted">{p.days_held}d</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{:else}
		<EmptyState title="Nothing held" />
	{/if}
</Card>
