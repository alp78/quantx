<!--
  Th — a table heading that sorts its column.

  A real button's worth of behaviour on a <th>: click, Enter or Space, with
  aria-sort saying which way it currently runs so a screen reader hears the
  same thing the arrow shows.
-->
<script>
	/** @type {{sort: {toggle: (k: string) => void, aria: (k: string) => 'ascending'|'descending'|'none'},
	 *   key: string, num?: boolean, class?: string, children: import('svelte').Snippet}} */
	let { sort, key, num = false, class: className = '', children } = $props();
</script>

<th
	class="sortable {num ? 'num' : ''} {className}"
	aria-sort={sort.aria(key)}
	tabindex="0"
	onclick={() => sort.toggle(key)}
	onkeydown={(event) => {
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			sort.toggle(key);
		}
	}}
>
	{@render children()}
</th>
