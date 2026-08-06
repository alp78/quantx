<!-- Skeleton — shown on first load only. A refetch holds the previous render
     at reduced opacity instead, so nothing jumps. -->
<script>
	/** @type {{height?: string, width?: string, class?: string}} */
	let { height = '1rem', width = '100%', class: className = '' } = $props();
</script>

<div
	class="animate-pulse rounded-[var(--radius-sm)] bg-surface-2 {className}"
	style="height: {height}; width: {width};"
></div>
