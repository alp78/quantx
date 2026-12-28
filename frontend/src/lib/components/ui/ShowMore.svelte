<!--
  ShowMore — the footer of a long table.

  A year of daily cycles is 250 rows, and the question the page answers is
  almost always about the last few. The table opens on those and says how many
  more there are; one click shows everything, so nothing is hidden, only folded.
-->
<script>
	/** @type {{shown: number, total: number, onall: () => void, noun?: string}} */
	let { shown, total, onall, noun = 'rows' } = $props();
</script>

{#if total > shown}
	<div class="flex items-center justify-between gap-3 border-t border-border-subtle px-[var(--space-xl)] py-3">
		<span class="text-[length:var(--text-xs)] text-muted tnum">Showing {shown} of {total} {noun}</span>
		<button
			type="button"
			onclick={onall}
			class="cursor-pointer rounded-[var(--radius-md)] border border-border-default bg-transparent px-3
				py-1 text-[length:var(--text-xs)] font-medium text-secondary transition-colors
				hover:border-border-strong hover:text-primary"
		>
			Show all {total}
		</button>
	</div>
{/if}
