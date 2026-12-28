<!--
  Execution — planned price against realised fill.

  The page with a number nobody else reports. The gap between the price a
  decision assumed and the price it actually paid is deducted from every trade
  before the strategy sees a cent, and it is not a parameter anyone can tune.
  If the mean climbs, the cause is upstream: stale bars, a late cycle, or a
  market that gaps.
-->
<script>
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '#lib/api.js';
	import { money, usd, usdSigned, ticker, day, units } from '#lib/format.js';
	import { createSort } from '#lib/sort.svelte.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Th from '#lib/components/ui/Th.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';
	import ShowMore from '#lib/components/ui/ShowMore.svelte';
	import Histogram from '#lib/components/charts/Histogram.svelte';

	let data = $state(/** @type {import('#lib/types.js').Execution|null} */ (null));
	let loading = $state(true);
	let limit = $state(20);

	// The stored backtests subtract 5 bps from every trade, so a *typical* fill
	// dearer than that means their returns overstate this account. Judged on
	// the median, as the weekly post-mortem does: one gapped open should not
	// trip it, a drift in the ordinary fill should.
	const ASSUMED_BPS = 5;
	const sort = createSort('planned_at', 'desc');

	onMount(async () => {
		data = await api.execution().catch(() => null);
		loading = false;
	});

	/** @param {number|null|undefined} v */
	const bps = (v) =>
		v === null || v === undefined ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(1)}`;

	let rows = $derived(data?.rows ?? []);
	let sorted = $derived(sort.apply(rows));
	let settled = $derived(rows.filter((r) => r.shortfall_bps !== null));
	let values = $derived(settled.map((r) => Number(r.shortfall_bps)));
	let median = $derived.by(() => {
		if (!values.length) return null;
		const v = [...values].sort((a, b) => a - b);
		const mid = Math.floor(v.length / 2);
		return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
	});
	let over = $derived(median !== null && median > ASSUMED_BPS);
</script>

{#if loading}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		{#each Array(4) as _, i (i)}<Card><Skeleton height="4rem" /></Card>{/each}
	</div>
{:else if !data || !rows.length}
	<Card>
		<EmptyState title="No order has been planned yet"
			detail="Every order records the price its decision assumed. Once it fills, the difference
				appears here — nothing backfills, because the prices a past decision saw are gone." />
	</Card>
{:else}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		<Card>
			<Stat label="Mean cost" value="{bps(data.summary.mean_bps)} bps" size="lg"
				hint="positive is money lost to execution" />
		</Card>
		<Card>
			<Stat label="Median cost" value="{bps(median)} bps" size="lg"
				tone={over ? 'text-negative' : 'text-primary'}
				hint="the typical fill · backtests assume {ASSUMED_BPS} bps" />
		</Card>
		<Card>
			<Stat label="Worst fill" value="{bps(data.summary.worst_bps)} bps" size="lg"
				hint="the dearest single order against its plan" />
		</Card>
		<Card>
			<Stat label="Total cost" value={usd(data.summary.total_cash)} size="lg"
				hint="{data.summary.settled} settled · {data.summary.open} still resting" />
		</Card>
	</div>

	<div class="mt-5 grid gap-5 lg:grid-cols-3">
		<Card class="lg:col-span-2" title="Cost per order"
			subtitle="Basis points between the decision price and the fill. Right of zero, the order paid more than planned.">
			<Histogram
				values={values}
				format={(v) => `${v > 0 ? '+' : ''}${v.toFixed(0)} bps`}
				lowLabel="better than planned"
				highLabel="worse than planned"
				unit="orders"
				height={208}
			/>
		</Card>

		<Card title="Reading this" subtitle="Why it is measured at all">
			<div class="flex flex-col gap-3 text-[length:var(--text-sm)] leading-relaxed text-secondary">
				<p class="m-0">
					The system decides on the closing price and fills at the next open. Whatever the
					market does overnight is paid by the trade, on both sides.
				</p>
				<p class="m-0">
					A buy that fills above its plan and a sell that fills below it both count as a cost,
					so a positive number is always money lost to execution.
				</p>
				<p class="m-0 text-muted">
					{#if over}
						The typical fill costs more than the {ASSUMED_BPS} bps the backtests subtract,
						so their returns overstate this account. Look upstream: stale bars, a late
						cycle, or a gapping market.
					{:else}
						The typical fill costs no more than the {ASSUMED_BPS} bps the backtests
						subtract, so their returns still describe this account.
					{/if}
				</p>
			</div>
		</Card>
	</div>

	<Card class="mt-5" title="Orders" subtitle="Every order, with the price its decision assumed" padding={false}>
		<div class="overflow-x-auto">
			<table class="tbl">
				<thead>
					<tr>
						<Th {sort} key="symbol" class="pin">Symbol</Th>
						<Th {sort} key="side">Side</Th>
						<Th {sort} key="quantity" num>Units</Th>
						<Th {sort} key="planned_price" num>Planned</Th>
						<Th {sort} key="fill_price" num>Filled</Th>
						<Th {sort} key="shortfall_bps" num>Cost, bps</Th>
						<Th {sort} key="shortfall_cash" num>Cost</Th>
						<Th {sort} key="planned_at" num>Decided</Th>
						<Th {sort} key="filled_at" num>Filled on</Th>
					</tr>
				</thead>
				<tbody>
					{#each sorted.slice(0, limit) as r (r.client_order_id)}
						{const side = $derived(r.side.toLowerCase().startsWith('b') ? 'buy' : 'sell')}
						<tr>
							<td class="pin">
								<a class="link mono" href={resolve(`/inspect?symbol=${r.symbol}`)}>{ticker(r.symbol)}</a>
							</td>
							<td><Badge variant="neutral">{side}</Badge></td>
							<td class="num dim">{units(r.quantity)}</td>
							<td class="num">{money(r.planned_price)}</td>
							<td class="num strong">{money(r.fill_price)}</td>
							<td class="num {r.shortfall_bps === null ? 'dim' : 'strong'}">{bps(r.shortfall_bps)}</td>
							<td class="num">
								{r.shortfall_cash === null ? '—' : usdSigned(Number(r.shortfall_cash))}
							</td>
							<td class="num dim">{day(r.planned_at)}</td>
							<td class="num dim">
								{#if r.filled_at}{day(r.filled_at)}{:else}<Badge variant="warning" dot>resting</Badge>{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		<ShowMore shown={Math.min(limit, sorted.length)} total={sorted.length} noun="orders"
			onall={() => (limit = Infinity)} />
	</Card>
{/if}
