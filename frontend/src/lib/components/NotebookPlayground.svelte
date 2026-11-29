<script lang="ts">
	import { onMount } from 'svelte';
	import { blueprints, type Blueprint } from '#lib/publication.js';
	import BlueprintWizard from './BlueprintWizard.svelte';

	let { serverId }: { serverId: string } = $props();
	let choices = $state<Blueprint[]>([]);
	let open = $state(false);
	let selected = $state('');
	onMount(async () => {
		choices = (await blueprints().catch(() => [])).filter(b => b.notebookProvider);
		selected = choices[0]?.id ?? '';
	});
</script>

{#if choices.length}
	<section class="grid gap-3 rounded-xl border border-[var(--color-line)] p-5">
		<button class="justify-self-start font-semibold" aria-expanded={open} onclick={() => open = !open}>Notebook Playground</button>
		{#if open}
			{#if choices.length > 1}
				<label>Blueprint
					<select bind:value={selected}>{#each choices as b}<option value={b.id}>{b.id}</option>{/each}</select>
				</label>
			{/if}
			{#each choices.filter(b => b.id === selected) as blueprint (blueprint.id)}
				<BlueprintWizard {blueprint} workspace={serverId} />
			{/each}
		{/if}
	</section>
{/if}
