<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, errorMessage, request } from '#lib/api.js';

	interface Slot {
		id: string;
		title: string;
		binding: string;
		control: { type: 'text'; field: 'query'; label: string };
		action: { command: string; label: string };
	}

	let { serverId }: { serverId: string } = $props();
	const path = $derived('/blueprints/servers/' + encodeURIComponent(serverId) + '/dashboard');
	type Panel = Slot & { query: string; pending: boolean; resources: string[] | null };
	let slots = $state<Panel[]>([]);
	let problem = $state('');

	async function load() {
		try {
			const definitions = await request<Slot[]>(path);
			slots = definitions.map(slot => ({ ...slot, query: '', pending: false, resources: null }));
		} catch (error) {
			slots = [];
			if (!(error instanceof ApiError && error.status === 404)) problem = errorMessage(error);
		}
	}

	async function invoke(slot: Panel) {
		if (slot.pending) return;
		slot.pending = true;
		slot.resources = null;
		problem = '';
		const command = slot.action.command.split('/').map(encodeURIComponent).join('/');
		try {
			const result = await request<{ resources: string[] }>(path + '/commands/' + command, {
				method: 'POST',
				headers: { 'content-type': 'application/json' },
				body: JSON.stringify({ binding: slot.binding, arguments: { [slot.control.field]: slot.query } })
			});
			slot.resources = result.resources;
		} catch (error) {
			problem = errorMessage(error);
			if (error instanceof ApiError && [401, 403, 404, 409].includes(error.status)) await load();
		} finally {
			slot.pending = false;
		}
	}

	onMount(() => { void load(); });
</script>

{#each slots as slot (slot.id)}
	<section class="grid gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
		<h2 class="text-sm font-semibold">{slot.title}</h2>
		<label class="grid gap-1 text-sm">
			{slot.control.label}
			<input type="text" name={slot.control.field} bind:value={slot.query} maxlength="256" class="rounded border border-[var(--color-line)] p-2" />
		</label>
		<button type="button" disabled={slot.pending} onclick={() => invoke(slot)} class="justify-self-start rounded border border-[var(--color-line)] px-3 py-1.5 text-sm disabled:opacity-60">{slot.action.label}</button>
		{#if slot.resources}
			<div aria-live="polite">
				{#if slot.resources.length}
					<ul>{#each slot.resources as uri}<li><code>{uri}</code></li>{/each}</ul>
				{:else}
					<p>No matching resource URIs.</p>
				{/if}
			</div>
		{/if}
	</section>
{/each}
{#if problem}<p role="alert">{problem}</p>{/if}
