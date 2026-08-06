<script>
	import '$lib/styles/global.css';
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { base } from '$app/paths';
	import { api } from '$lib/api.js';
	import { restore, toggle, current } from '$lib/theme.js';
	import { money, ratio } from '$lib/format.js';
	import Badge from '$lib/components/ui/Badge.svelte';

	let { children } = $props();

	let summary = $state(/** @type {import('$lib/types.js').Summary|null} */ (null));
	let stale = $state(false);
	let theme = $state('dark');

	const nav = [
		{ href: '/', label: 'Overview' },
		{ href: '/book', label: 'Book' },
		{ href: '/inspect', label: 'Inspect' },
		{ href: '/trades', label: 'Trades' },
		{ href: '/system', label: 'System' }
	];

	async function poll() {
		try {
			summary = await api.summary(true);
			stale = false;
		} catch {
			// A failed poll must LOOK failed. Holding the last good numbers on
			// screen with no warning is how a dead dashboard passes for a
			// healthy one.
			stale = true;
		}
	}

	onMount(() => {
		restore();
		theme = current();
		poll();
		const id = setInterval(poll, 30_000);
		return () => clearInterval(id);
	});

	function flip() {
		toggle();
		theme = current();
	}

	// Compared against the route paths in `nav`, so the mount point has to come
	// back off. `|| '/'` because stripping `/app` from `/app` leaves nothing.
	let active = $derived(page.url.pathname.slice(base.length) || '/');
</script>

<div class="flex min-h-screen">
	<aside
		class="hidden md:flex w-[var(--sidebar-width)] shrink-0 flex-col border-r border-border-subtle
			bg-surface-1"
	>
		<div class="flex h-[var(--topbar-height)] items-center gap-2 px-[var(--space-xl)]">
			<span class="text-[13px] font-semibold tracking-tight text-primary">quant</span>
			<span class="text-[10px] text-muted">System 4</span>
		</div>

		<nav class="flex flex-col gap-0.5 px-[var(--space-md)] py-[var(--space-md)]">
			{#each nav as item (item.href)}
				<a
					href="{base}{item.href}"
					class="rounded-[var(--radius-md)] px-3 py-1.5 text-[12px] font-medium transition-colors
						{active === item.href
							? 'bg-surface-3 text-primary'
							: 'text-muted hover:bg-surface-2 hover:text-secondary'}"
				>
					{item.label}
				</a>
			{/each}
		</nav>

		<div class="mt-auto border-t border-border-subtle p-[var(--space-lg)]">
			{#if summary}
				<div class="flex flex-col gap-1">
					<span class="text-[10px] uppercase tracking-[0.06em] text-muted">Equity</span>
					<span class="text-[18px] font-semibold text-primary">{money(summary.equity)}</span>
					<span class="text-[11px] text-muted tnum">
						drawdown {ratio(summary.drawdown)} · {summary.positions} held
					</span>
				</div>
			{/if}
			<button
				onclick={flip}
				class="mt-3 w-full rounded-[var(--radius-md)] border border-border-default px-2 py-1
					text-[11px] text-muted hover:text-secondary hover:border-border-strong"
			>
				{theme === 'dark' ? 'Light' : 'Dark'} theme
			</button>
		</div>
	</aside>

	<div class="flex min-w-0 flex-1 flex-col">
		<header
			class="sticky top-0 z-[var(--z-sticky)] flex h-[var(--topbar-height)] items-center gap-3
				border-b border-border-subtle bg-surface-0/90 px-[var(--space-xl)] backdrop-blur"
		>
			<nav class="flex gap-3 md:hidden">
				{#each nav as item (item.href)}
					<a
						href="{base}{item.href}"
						class="text-[12px] {active === item.href ? 'text-primary' : 'text-muted'}"
					>{item.label}</a>
				{/each}
			</nav>

			<div class="ml-auto flex items-center gap-3">
				{#if stale}
					<Badge variant="warning">Lost contact with the server</Badge>
				{:else if summary}
					{#if summary.ok}
						<Badge variant="positive">Nothing needs attention</Badge>
					{:else}
						<Badge variant="negative">
							{summary.problems.length} need{summary.problems.length === 1 ? 's' : ''} attention
						</Badge>
					{/if}
					<span class="hidden text-[11px] text-muted sm:inline">
						{summary.state} · cycle {summary.last_cycle ?? '—'}
					</span>
				{/if}
			</div>
		</header>

		{#if summary && !summary.ok && summary.problems.length}
			<div
				class="border-b border-[var(--color-negative)] bg-[var(--color-negative-bg)]
					px-[var(--space-xl)] py-2"
			>
				<ul class="list-disc pl-4 text-[12px] text-negative">
					{#each summary.problems as problem (problem)}<li>{problem}</li>{/each}
				</ul>
			</div>
		{/if}

		<main class="flex-1 p-[var(--space-xl)]">
			{@render children()}
		</main>
	</div>
</div>
