<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { InstallOption } from '#lib/install.js';
	import { recipesFor } from '#lib/plugins.js';

	let { target, item }: { target: string; item: Snippet<[InstallOption]> } = $props();
	const recipes = $derived(recipesFor(target));
</script>

{#await recipes then rows}
	{#if rows.length}
		<p class="mt-1 px-3 pt-1.5 text-xs font-semibold text-[var(--color-ink-dim)]">Plugin recipes</p>
	{/if}
	{#each rows as row (row.id)}
		{@render item({ kind: 'json', group: 'Generic', label: row.id, value: JSON.stringify(row.config, null, 2) })}
	{/each}
{:catch}
	<p class="px-3 py-2 text-xs text-[var(--color-ink-dim)]">Plugin recipes unavailable.</p>
{/await}
