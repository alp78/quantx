<script>
	import { base } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '$lib/api.js';
	import { money, ratio, ticker, tone, day, units } from '$lib/format.js';
	import Card from '$lib/components/ui/Card.svelte';
	import Stat from '$lib/components/ui/Stat.svelte';
	import Badge from '$lib/components/ui/Badge.svelte';
	import EmptyState from '$lib/components/ui/EmptyState.svelte';

	/** @type {import('$lib/types.js').TradeRow[]} */
	let trades = $state([]);
	/** @type {import('$lib/types.js').ExitReasonRow[]} */
	let reasons = $state([]);
	let summary = $state(/** @type {import('$lib/types.js').Summary|null} */ (null));
	let loading = $state(true);

	onMount(async () => {
		[trades, reasons, summary] = await Promise.all([
			api.trades().catch(() => []),
			api.exitReasons().catch(() => []),
			api.summary().catch(() => null)
		]);
		loading = false;
	});

	// `stop` is the system working; the others are worth noticing. Deliberately
	// not green/red — an exit is not a good or bad outcome, it is a category.
	/** @type {Record<string, 'info'|'warning'|'neutral'>} */
	const variants = { stop: 'info', delisted: 'warning', unrecorded: 'neutral' };

	/** @param {string|null} reason */
	const variant = (reason) => variants[reason ?? 'unrecorded'] ?? 'neutral';

	let totalReasons = $derived(reasons.reduce((sum, r) => sum + r.n, 0));
</script>

<h1 class="mb-[var(--space-lg)] text-[15px] font-semibold text-primary">Trades</h1>

{#if summary}
	<div class="grid gap-[var(--space-lg)] sm:grid-cols-2 lg:grid-cols-4">
		<Card><Stat label="Closed" value={summary.trades.n} size="lg" /></Card>
		<Card>
			<Stat label="Win rate" value={ratio(summary.trades.win_rate)}
				hint={summary.trades.enough_to_infer ? '' : 'too few to infer from'} />
		</Card>
		<Card>
			<Stat label="Realised P/L" value={money(summary.trades.total_pnl)}
				tone={tone(summary.trades.total_pnl)} />
		</Card>
		<Card><Stat label="Mean hold" value="{summary.trades.mean_days.toFixed(0)}d" /></Card>
	</div>
{/if}

{#if totalReasons > 0}
	<Card class="mt-[var(--space-lg)]" title="How they ended"
		subtitle="the shape of this is the diagnostic — a book exiting mostly on `delisted` is a universe problem, not a trading one">
		<div class="flex h-2 overflow-hidden rounded-full">
			{#each reasons as r, i (r.reason)}
				<div
					class="h-full {i === 0 ? '' : 'ml-[2px]'}"
					style="width: {(r.n / totalReasons) * 100}%;
						background: var(--series-{Math.min(i + 1, 3)})"
					title="{r.reason}: {r.n}"
				></div>
			{/each}
		</div>
		<div class="mt-3 flex flex-wrap gap-x-5 gap-y-2">
			{#each reasons as r (r.reason)}
				<div class="flex items-baseline gap-2">
					<Badge variant={variant(r.reason)}>{r.reason}</Badge>
					<span class="text-[13px] font-semibold tnum text-primary">{r.n}</span>
					<span class="text-[11px] tnum text-muted">
						{((r.n / totalReasons) * 100).toFixed(0)}%
					</span>
				</div>
			{/each}
		</div>
	</Card>
{/if}

<Card class="mt-[var(--space-lg)]" title="Closed round trips"
	subtitle="matched FIFO from the journal's own fills — MFE and MAE are the best and worst the trade ever looked while open"
	padding={false}>
	{#if loading}
		<p class="p-4 text-[12px] text-muted">Loading…</p>
	{:else if !trades.length}
		<EmptyState title="Nothing has closed yet"
			detail="A ten-slot system holding for months produces a few dozen closed trades a year.
				The first row here will take a while, and that is the system working." />
	{:else}
		<div class="overflow-x-auto">
			<table class="w-full text-[12px]">
				<thead>
					<tr class="border-b border-border-subtle text-[10px] uppercase tracking-[0.06em] text-muted">
						<th class="px-4 py-2 text-left font-medium">Symbol</th>
						<th class="px-4 py-2 text-left font-medium">Exit</th>
						<th class="px-4 py-2 text-right font-medium">Units</th>
						<th class="px-4 py-2 text-right font-medium">Entry</th>
						<th class="px-4 py-2 text-right font-medium">Exit</th>
						<th class="px-4 py-2 text-right font-medium">P/L</th>
						<th class="px-4 py-2 text-right font-medium">Return</th>
						<th class="px-4 py-2 text-right font-medium">Held</th>
						<th class="px-4 py-2 text-right font-medium">MFE</th>
						<th class="px-4 py-2 text-right font-medium">MAE</th>
						<th class="px-4 py-2 text-right font-medium">Closed</th>
					</tr>
				</thead>
				<tbody>
					{#each trades as t (t.symbol + t.exit_at + t.entry_price)}
						<tr class="border-b border-border-subtle last:border-0 hover:bg-surface-2">
							<td class="px-4 py-2">
								<a class="font-medium text-primary hover:text-accent"
									href="{base}/inspect?symbol={t.symbol}">{ticker(t.symbol)}</a>
							</td>
							<td class="px-4 py-2">
								<Badge variant={variant(t.exit_reason)}>{t.exit_reason ?? 'unrecorded'}</Badge>
							</td>
							<td class="px-4 py-2 text-right tnum text-muted">{units(t.quantity)}</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{money(t.entry_price)}</td>
							<td class="px-4 py-2 text-right tnum text-secondary">{money(t.exit_price)}</td>
							<td class="px-4 py-2 text-right tnum {tone(t.pnl)}">{money(t.pnl)}</td>
							<td class="px-4 py-2 text-right tnum {tone(t.return_pct)}">{ratio(t.return_pct)}</td>
							<td class="px-4 py-2 text-right tnum text-muted">{t.days_held}d</td>
							<td class="px-4 py-2 text-right tnum text-positive">{ratio(t.mfe)}</td>
							<td class="px-4 py-2 text-right tnum text-negative">{ratio(t.mae)}</td>
							<td class="px-4 py-2 text-right text-muted">{day(t.exit_at)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</Card>
