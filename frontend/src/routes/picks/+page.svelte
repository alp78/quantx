<!--
  Picks — what you chose, and what Claude suggests.

  The one page about a person's decisions rather than the system's. It reads
  two files and can change neither: choosing is `quantx picks add`, in a
  terminal, by the person whose account it is. A dashboard that could put a
  symbol on the list the cycle trades would be a way to place orders from a
  browser tab, on a server that has no login because it cannot change anything.
-->
<script>
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api } from '#lib/api.js';
	import { day, ticker, signed } from '#lib/format.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';

	/** @type {import('#lib/types.js').Picks} */
	let data = $state({ picks: [], recommendation: null });
	let loading = $state(true);

	onMount(async () => {
		data = await api.picks().catch(() => ({ picks: [], recommendation: null }));
		loading = false;
	});

	let open = $derived(data.picks.filter((p) => p.status !== 'closed'));
	let out = $derived(data.picks.filter((p) => p.status === 'closed'));
	let held = $derived(open.filter((p) => p.held).length);
	let run = $derived(data.recommendation);
	// The demo ships a shortlist nobody generated, and says so wherever a
	// model's name would otherwise appear.
	let sample = $derived(run?.model === 'demo');
	let picked = $derived(new Set(open.map((p) => ticker(p.symbol))));

	/**
	 * Where a pick stands, in words. The badge carries the text, so the state
	 * does not depend on its colour.
	 * @param {import('#lib/types.js').Pick} p
	 */
	function standing(p) {
		if (p.status === 'closed') return { label: `out: ${p.closed_reason ?? 'closed'}`, variant: 'neutral' };
		if (p.status === 'selling') return { label: 'selling at the next cycle', variant: 'warning' };
		if (p.held) return { label: 'held', variant: 'positive' };
		return { label: 'waiting to be bought', variant: 'info' };
	}

	/** @param {number|null} usd */
	function traded(usd) {
		if (usd == null) return '—';
		return usd >= 1e9 ? `$${(usd / 1e9).toFixed(1)}B` : `$${Math.round(usd / 1e6)}M`;
	}
</script>

{#if loading}
	<div class="grid gap-5 sm:grid-cols-3">
		{#each Array(3) as _, i (i)}<Card><Skeleton height="4rem" /></Card>{/each}
	</div>
{:else}
	<div class="grid gap-5 sm:grid-cols-3">
		<Card>
			<Stat label="Active picks" value={open.length} size="lg"
				hint={open.length > 10 ? 'ten are held at a time, in the order picked' : 'a tenth of the account each'} />
		</Card>
		<Card>
			<Stat label="Held now" value={held} size="lg"
				hint={open.length - held > 0
					? `${open.length - held} waiting for the next cycle, a slot or cash`
					: 'every active pick is in the book'} />
		</Card>
		<Card>
			<Stat label="Latest suggestion" value={run ? day(run.when) : 'none yet'} size="lg"
				hint={!run
					? 'quantx recommend asks Claude'
					: sample
						? `${run.choices.length} samples; no model was asked`
						: `${run.choices.length} suggested by ${run.model}`} />
		</Card>
	</div>

	<Card class="mt-5" title="Your picks" padding={false}
		subtitle="What the cycle trades with --strategy picks. Each gets a stop 20% below its highest close; a pick that is out is not bought again until you add it again.">
		{#if !data.picks.length}
			<EmptyState title="No picks yet"
				detail="Run quantx recommend for suggestions, then quantx picks add SYMBOL for the ones you choose. Nothing is bought that you did not pick." />
		{:else}
			<div class="overflow-x-auto">
				<table class="tbl">
					<thead>
						<tr>
							<th class="pin">Symbol</th>
							<th>Standing</th>
							<th>Picked</th>
							<th>Idea from</th>
							<th>Note</th>
						</tr>
					</thead>
					<tbody>
						{#each [...open, ...out] as p (p.symbol)}
							{const s = $derived(standing(p))}
							<tr class={p.status === 'closed' ? 'text-muted' : ''}>
								<td class="pin">
									<a class="link mono" href={resolve(`/inspect?symbol=${p.symbol}`)}>{ticker(p.symbol)}</a>
								</td>
								<td><Badge variant={s.variant} dot>{s.label}</Badge></td>
								<td class="mono whitespace-nowrap">{day(p.added)}{p.closed ? ` to ${day(p.closed)}` : ''}</td>
								<td>{p.source === 'ai' ? 'a Claude suggestion' : 'your own'}</td>
								<td class="text-secondary">{p.note || '—'}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	</Card>

	<Card class="mt-5" title="What Claude suggests"
		subtitle={!run
			? ''
			: sample
				? 'A sample from the built-in demo. No model was asked; the numbers are measured from the invented prices.'
				: `Asked of ${run.model} on ${day(run.when)}. The words are the model's; the numbers beside them are measured from prices.`}>
		{#if !run}
			<EmptyState title="No suggestion on record"
				detail="quantx recommend asks Claude for stocks that fit your brief, checks each against its price history, and saves the shortlist here. It picks nothing." />
		{:else}
			<p class="text-[length:var(--text-sm)] leading-relaxed text-secondary">
				<span class="label mr-2">Brief</span>{run.brief}
			</p>

			{#if run.choices.length}
				<ol class="mt-5 grid gap-4 min-[74rem]:grid-cols-2">
					{#each run.choices as c, i (c.symbol)}
						<li class="rounded-[var(--radius-md)] border border-border-subtle bg-surface-2 p-[var(--space-lg)]">
							<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
								<span class="mono text-[length:var(--text-sm)] text-muted">{i + 1}</span>
								<span class="mono text-[length:var(--text-md)] font-semibold text-primary">{c.symbol}</span>
								<span class="text-[length:var(--text-sm)] text-secondary">{c.name}</span>
								{#if picked.has(c.symbol)}
									<Badge variant="positive" class="ml-auto">picked</Badge>
								{/if}
							</div>
							<p class="mt-3 text-[length:var(--text-sm)] leading-relaxed text-primary">{c.why}</p>
							<p class="mt-2 text-[length:var(--text-sm)] leading-relaxed text-secondary">
								<span class="label mr-2">Risk</span>{c.risk}
							</p>
							<dl class="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-border-subtle pt-3 sm:grid-cols-4">
								<div>
									<dt class="label">12 months</dt>
									<dd class="mono text-[length:var(--text-sm)] text-primary">{c.facts.m12 == null ? '—' : signed(c.facts.m12, 1, '%')}</dd>
								</div>
								<div>
									<dt class="label">vs 200-day</dt>
									<dd class="mono text-[length:var(--text-sm)] text-primary">{c.facts.vs200 == null ? '—' : signed(c.facts.vs200, 1, '%')}</dd>
								</div>
								<div>
									<dt class="label">Volatility</dt>
									<dd class="mono text-[length:var(--text-sm)] text-primary">{c.facts.vol == null ? '—' : `${c.facts.vol.toFixed(1)}%`}</dd>
								</div>
								<div>
									<dt class="label">Traded a day</dt>
									<dd class="mono text-[length:var(--text-sm)] text-primary">{traded(c.facts.usd_day)}</dd>
								</div>
							</dl>
							{#if !picked.has(c.symbol)}
								<p class="mono mt-3 overflow-x-auto whitespace-nowrap text-[length:var(--text-xs)] text-muted">
									quantx picks add {c.symbol} --from-ai
								</p>
							{/if}
						</li>
					{/each}
				</ol>
			{/if}

			<p class="mt-5 text-[length:var(--text-sm)] leading-relaxed text-secondary">
				<span class="label mr-2">Summary</span>{run.summary}
			</p>
			{#if run.dropped.length}
				<p class="mt-3 text-[length:var(--text-sm)] leading-relaxed text-muted">
					<span class="label mr-2">Dropped before choosing</span>
					{run.dropped.map((d) => `${d.symbol} (${d.reason})`).join(', ')}
				</p>
			{/if}
			<p class="mt-5 border-t border-border-subtle pt-4 text-[length:var(--text-xs)] leading-relaxed text-muted">
				Suggestions from a language model, checked only against price history. What it knows about a
				company is as old as its training. Not investment advice. This page cannot place an order or
				change your picks.
			</p>
		{/if}
	</Card>
{/if}
