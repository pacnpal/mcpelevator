<script lang="ts">
	import BlueprintWizard from './BlueprintWizard.svelte';
	import { errorMessage } from '#lib/api.js';
	import { history, type Definition, type Revision } from '#lib/publication.js';

	let { saved, serverId }: { saved: Definition; serverId: string } = $props();
	let upgrading = $state(false);
	let edit = $derived({ server_id: serverId, revision: saved.revision });
	let candidateInput = $derived(Object.fromEntries(Object.entries(saved.input).filter(([name]) =>
		JSON.stringify(saved.inputSchema.properties[name]) === JSON.stringify(saved.upgrade?.inputSchema.properties[name])
	)));
	let revisions = $state<Revision[] | null>(null);
	let more = $state(false);
	let busy = $state(false);
	let error = $state('');
	let selected = $state('');
	let offset = 0;

	async function loadHistory() {
		busy = true;
		error = '';
		try {
			const rows = await history(saved.id, serverId, offset);
			revisions = [...(revisions ?? []), ...rows.filter(row => row.revision !== (saved.binding_revision ?? saved.revision))];
			offset += rows.length;
			more = rows.length === 50;
			selected ||= revisions[0]?.revision ?? '';
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

{#if saved.version}<p>Pinned version {saved.version}</p>{/if}
{#if saved.upgrade}
	{#if upgrading}
		<h2>Upgrade to {saved.upgrade.version}</h2>
		<BlueprintWizard blueprint={saved.upgrade} initial={candidateInput} edit={{ ...edit, upgrade: true }} />
	{:else}
		<button class="rounded border px-3 py-2" onclick={() => upgrading = true}>Upgrade to {saved.upgrade.version}</button>
	{/if}
{:else}
	<BlueprintWizard blueprint={saved} initial={saved.input} {edit} />
{/if}

{#if !revisions}
	<button disabled={busy} onclick={loadHistory}>Revision history</button>
{:else}
	{#if revisions.length}
		<label>Previous revision
			<select bind:value={selected}>
				{#each revisions as row (row.revision)}
					<option value={row.revision}>{row.title} · {row.version ?? 'Unknown version'} · {row.revision}</option>
				{/each}
			</select>
		</label>
		{#key selected}
			<BlueprintWizard blueprint={{ id: saved.id, inputSchema: { required: [], properties: {} } }}
				edit={{ ...edit, restore: selected }} />
		{/key}
	{:else}
		<p>No previous revisions.</p>
	{/if}
	{#if more}<button disabled={busy} onclick={loadHistory}>Load more revisions</button>{/if}
{/if}
{#if error}<p role="alert">{error}</p>{/if}
