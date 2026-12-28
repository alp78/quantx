<!-- Card — surface container. Elevation is tonal, not a shadow. -->
<script>
	/** @type {{title?: string, subtitle?: string, padding?: boolean, fill?: boolean,
	 *   class?: string, actions?: import('svelte').Snippet, children: import('svelte').Snippet}} */
	let {
		title = '',
		subtitle = '',
		padding = true,
		fill = false,
		class: className = '',
		/** @type {import('svelte').Snippet|undefined} */
		actions = undefined,
		children
	} = $props();
</script>

<section
	class="rounded-[var(--radius-lg)] border border-border-default bg-surface-1 overflow-hidden
		{fill ? 'h-full flex flex-col' : ''} {className}"
>
	{#if title || actions}
		<header
			class="flex flex-wrap items-start gap-x-4 gap-y-2 px-[var(--space-xl)] pt-[var(--space-xl)]
				{padding ? '' : 'pb-[var(--space-lg)]'}"
		>
			<div class="min-w-0 flex-1">
				{#if title}
					<h2 class="text-[length:var(--text-md)] font-semibold leading-snug text-primary">{title}</h2>
				{/if}
				{#if subtitle}
					<p class="mt-0.5 text-[length:var(--text-sm)] leading-snug text-muted">{subtitle}</p>
				{/if}
			</div>
			{#if actions}
				<div class="shrink-0">{@render actions()}</div>
			{/if}
		</header>
	{/if}
	<div class="{padding ? 'p-[var(--space-xl)]' : ''} {fill ? 'flex-1 min-h-0' : ''}">
		{@render children()}
	</div>
</section>
