<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { InstallOption } from '#lib/install.js';
	import { recipeInstallOptions } from '#lib/plugins.js';

	let { target, item }: { target: string; item: Snippet<[InstallOption]> } = $props();
	const recipes = $derived(recipeInstallOptions(target));
</script>

{#await recipes then rows}
	{#if rows.length}
		<p class="mt-1 px-3 pt-1.5 text-xs font-semibold text-[var(--color-ink-dim)]">Plugin recipes</p>
	{/if}
	{#each rows as row (row.label)}
		{@render item(row)}
	{/each}
{:catch}
	<p class="px-3 py-2 text-xs text-[var(--color-ink-dim)]">Plugin recipes unavailable.</p>
{/await}
