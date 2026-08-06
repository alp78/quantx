<script>
	import { onMount } from 'svelte';
	import { api } from '$lib/api.js';
	import { money, ratio, when } from '$lib/format.js';
	import Card from '$lib/components/ui/Card.svelte';
	import Badge from '$lib/components/ui/Badge.svelte';
	import EmptyState from '$lib/components/ui/EmptyState.svelte';

	/** @type {import('$lib/types.js').CycleRow[]} */
	let cycles = $state([]);
	let loading = $state(true);

	onMount(async () => {
		cycles = await api.cycles().catch(() => []);
		loading = false;
	});
</script>

<h1 class="mb-[var(--space-lg)] text-[15px] font-semibold text-primary">System</h1>

<Card title="Cycles"
	subtitle="every run, with the panel it decided on and how long it took" padding={false}>
	{#if loading}
		<p class="p-4 text-[12px] text-muted">Loading…</p>
	{:else if !cycles.length}
		<EmptyState title="No cycle has recorded metrics yet"
			detail="This fills from the next run. Nothing backfills — the prices a past
				decision saw are gone." />
	{:else}
		<div class="overflow-x-auto">
			<table class="w-full text-[12px]">
				<thead>
					<tr class="border-b border-border-subtle text-[10px] uppercase tracking-[0.06em] text-muted">
						<th class="px-4 py-2 text-left font-medium">Cycle</th>
						<th class="px-4 py-2 text-left font-medium">Ran</th>
						<th class="px-4 py-2 text-right font-medium">Equity</th>
						<th class="px-4 py-2 text-right font-medium">Drawdown</th>
						<th class="px-4 py-2 text-right font-medium">Held</th>
						<th class="px-4 py-2 text-right font-medium">In</th>
						<th class="px-4 py-2 text-right font-medium">Out</th>
						<th class="px-4 py-2 text-right font-medium">Sent</th>
						<th class="px-4 py-2 text-left font-medium">Last bar</th>
						<th class="px-4 py-2 text-right font-medium">Took</th>
						<th class="px-4 py-2 text-right font-medium">Outcome</th>
					</tr>
				</thead>
				<tbody>
					{#each cycles as c (c.cycle_id)}
						<tr class="border-b border-border-subtle last:border-0 hover:bg-surface-2">
							<td class="px-4 py-2 font-medium text-primary">{c.cycle_id}</td>
							<td class="px-4 py-2 text-muted">{when(c.at)}</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{money(c.equity)}</td>
							<td class="px-4 py-2 text-right tnum {c.drawdown > 0.05 ? 'text-negative' : 'text-secondary'}">
								{ratio(c.drawdown)}
							</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{c.positions}</td>
							<td class="px-4 py-2 text-right tnum text-muted">{c.entries}</td>
							<td class="px-4 py-2 text-right tnum text-muted">{c.exits}</td>
							<td class="px-4 py-2 text-right tnum text-muted">{c.submitted}</td>
							<td class="px-4 py-2 text-muted">{c.panel_last_bar ?? '—'}</td>
							<td class="px-4 py-2 text-right tnum text-muted">{(c.duration_ms / 1000).toFixed(1)}s</td>
							<td class="px-4 py-2 text-right">
								{#if c.halted}
									<Badge variant="negative">halted</Badge>
								{:else if c.outcome === 'ok'}
									<Badge variant="positive">ok</Badge>
								{:else}
									<Badge variant="warning">{c.outcome}</Badge>
								{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</Card>
