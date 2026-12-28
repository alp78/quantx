<!--
  Trades — closed round trips, and how they ended.

  A trend system is judged by the shape of its results, not by any one of them:
  many small losses, a few large gains. So the distribution and the exit
  reasons come before the table, and the table is the record behind them.
-->
<script>
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '#lib/api.js';
	import { money, usdSigned, ratio, signedRatio, ticker, tone, day, units } from '#lib/format.js';
	import { createSort } from '#lib/sort.svelte.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Th from '#lib/components/ui/Th.svelte';
	import SegmentedBar from '#lib/components/ui/SegmentedBar.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';
	import ShowMore from '#lib/components/ui/ShowMore.svelte';
	import Histogram from '#lib/components/charts/Histogram.svelte';

	/** @type {import('#lib/types.js').TradeRow[]} */
	let trades = $state([]);
	/** @type {import('#lib/types.js').ExitReasonRow[]} */
	let reasons = $state([]);
	let summary = $state(/** @type {import('#lib/types.js').Summary|null} */ (null));
	let loading = $state(true);
	let limit = $state(20);

	const sort = createSort('exit_at', 'desc');

	onMount(async () => {
		[trades, reasons, summary] = await Promise.all([
			api.trades().catch(() => []),
			api.exitReasons().catch(() => []),
			api.summary().catch(() => null)
		]);
		loading = false;
	});

	// An exit reason is a category, not a good or bad outcome — so it takes the
	// categorical slots, not green and red; colouring `delisted` by sentiment
	// would assert something false about it. The colour belongs to the REASON,
	// not to its rank: `stop` stays blue whether it is the commonest or the
	// rarest, so the bar cannot repaint itself as the mix changes.
	/** @type {Record<string, {color: string, variant: string, means: string}>} */
	const kinds = {
		stop: { color: 'var(--series-1)', variant: 'info', means: 'the trailing stop was hit — the system working as designed' },
		delisted: { color: 'var(--series-2)', variant: 'warning', means: 'the symbol stopped trading — a universe problem, not a trading one' },
		unrecorded: { color: 'var(--series-3)', variant: 'neutral', means: 'closed by something other than this system — a manual sale or a flatten' }
	};
	const other = { color: 'var(--border-strong)', variant: 'neutral', means: '' };
	/** @param {string|null} reason */
	const kind = (reason) => kinds[reason ?? 'unrecorded'] ?? other;

	let totalReasons = $derived(reasons.reduce((sum, r) => sum + r.n, 0));
	let sorted = $derived(sort.apply(trades));
	let returns = $derived(trades.map((t) => t.return_pct * 100));
	let best = $derived(trades.length ? Math.max(...trades.map((t) => t.return_pct)) : null);
	let worst = $derived(trades.length ? Math.min(...trades.map((t) => t.return_pct)) : null);
</script>

{#if loading}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		{#each Array(4) as _, i (i)}<Card><Skeleton height="4rem" /></Card>{/each}
	</div>
{:else if !trades.length}
	<Card>
		<EmptyState title="Nothing has closed yet"
			detail="A ten-slot system holding for months produces a few dozen closed trades a year.
				The first row here will take a while, and that is the system working." />
	</Card>
{:else}
	{#if summary}
		<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
			<Card>
				<Stat label="Closed trades" value={summary.trades.n} size="lg"
					hint={summary.trades.enough_to_infer
						? 'enough to read a win rate from'
						: 'fewer than 30 — too few to infer from'} />
			</Card>
			<Card>
				<Stat label="Win rate" value={ratio(summary.trades.win_rate, 0)} size="lg"
					hint="a trend system wins less than half the time and still pays" />
			</Card>
			<Card>
				<Stat label="Realised P/L" value={usdSigned(summary.trades.total_pnl)} size="lg"
					tone={tone(summary.trades.total_pnl)}
					hint="mean {signedRatio(summary.trades.mean_return)} a trade" />
			</Card>
			<Card>
				<Stat label="Mean hold" value="{summary.trades.mean_days.toFixed(0)} days" size="lg"
					hint={best !== null && worst !== null
						? `best ${signedRatio(best)} · worst ${signedRatio(worst)}`
						: ''} />
			</Card>
		</div>
	{/if}

	<div class="mt-5 grid gap-5 lg:grid-cols-3">
		<Card class="lg:col-span-2" title="Return per trade"
			subtitle="Each bar counts the closed trades whose return fell in that range">
			<Histogram
				values={returns}
				format={(v) => `${v > 0 ? '+' : ''}${v.toFixed(0)}%`}
				lowLabel="lost"
				highLabel="gained"
				unit="trades"
				height={208}
			/>
		</Card>

		<Card title="How they ended"
			subtitle="The shape is the diagnostic, not any single row">
			<SegmentedBar
				parts={reasons.map((r) => ({ label: r.reason, value: r.n, color: kind(r.reason).color }))}
			/>
			<dl class="m-0 mt-4 flex flex-col gap-3.5">
				{#each reasons as r (r.reason)}
					<div>
						<div class="flex items-center gap-2.5">
							<i class="h-2.5 w-2.5 shrink-0 rounded-[3px]" style="background: {kind(r.reason).color}"></i>
							<dt class="flex-1 text-[length:var(--text-sm)] font-medium text-primary">{r.reason}</dt>
							<dd class="m-0 text-[length:var(--text-sm)] font-medium text-primary tnum">{r.n}</dd>
							<dd class="m-0 w-10 text-right text-[length:var(--text-sm)] text-muted tnum">
								{((r.n / totalReasons) * 100).toFixed(0)}%
							</dd>
						</div>
						{#if kind(r.reason).means}
							<p class="m-0 mt-0.5 pl-5 text-[length:var(--text-xs)] leading-snug text-muted">
								{kind(r.reason).means}
							</p>
						{/if}
					</div>
				{/each}
			</dl>
		</Card>
	</div>

	<Card class="mt-5" title="Closed round trips"
		subtitle="Matched first-in-first-out from the journal's own fills. MFE and MAE are the best and worst the trade ever looked while it was open."
		padding={false}>
		<div class="overflow-x-auto">
			<table class="tbl">
				<thead>
					<tr>
						<Th {sort} key="symbol" class="pin">Symbol</Th>
						<Th {sort} key="exit_reason">Ended</Th>
						<Th {sort} key="quantity" num>Units</Th>
						<Th {sort} key="entry_price" num>Entry</Th>
						<Th {sort} key="exit_price" num>Exit</Th>
						<Th {sort} key="pnl" num>P/L</Th>
						<Th {sort} key="return_pct" num>Return</Th>
						<Th {sort} key="days_held" num>Held</Th>
						<Th {sort} key="mfe" num>MFE</Th>
						<Th {sort} key="mae" num>MAE</Th>
						<Th {sort} key="exit_at" num>Closed</Th>
					</tr>
				</thead>
				<tbody>
					{#each sorted.slice(0, limit) as t (t.symbol + t.exit_at + t.entry_price)}
						<tr>
							<td class="pin">
								<a class="link mono" href={resolve(`/inspect?symbol=${t.symbol}`)}>{ticker(t.symbol)}</a>
							</td>
							<td>
								<Badge variant={kind(t.exit_reason).variant}>{t.exit_reason ?? 'unrecorded'}</Badge>
							</td>
							<td class="num dim">{units(t.quantity)}</td>
							<td class="num">{money(t.entry_price)}</td>
							<td class="num">{money(t.exit_price)}</td>
							<td class="num {tone(t.pnl)}">{usdSigned(t.pnl)}</td>
							<td class="num {tone(t.return_pct)}">{signedRatio(t.return_pct)}</td>
							<td class="num dim">{t.days_held}d</td>
							<td class="num">{signedRatio(t.mfe)}</td>
							<td class="num">{signedRatio(t.mae)}</td>
							<td class="num dim">{day(t.exit_at)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		<ShowMore shown={Math.min(limit, sorted.length)} total={sorted.length} noun="trades"
			onall={() => (limit = Infinity)} />
	</Card>
{/if}
