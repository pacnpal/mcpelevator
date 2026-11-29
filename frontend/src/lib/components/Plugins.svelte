<script lang="ts">
	import { onMount } from 'svelte';
	import { errorMessage } from '#lib/api.js';
	import { inventory, setApproval, type PluginReview } from '#lib/plugins.js';

	let rows = $state<PluginReview[]>([]);
	let busy = $state(true);
	let error = $state('');

	async function load() {
		try {
			rows = await inventory();
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function toggle(row: PluginReview) {
		busy = true;
		error = '';
		try {
			await setApproval(row);
		} catch (err) {
			error = errorMessage(err);
		}
		await load();
	}

	onMount(() => { void load(); });
</script>

<section class="space-y-3 rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<h2 class="font-semibold">Plugins</h2>
	{#if error}<p role="alert" class="text-sm">{error}</p>{/if}
	{#each rows as row (row.namespace + '/' + row.name)}
		<div class="space-y-2 border-t border-[var(--color-line)] pt-3 text-sm">
			<h3 class="font-medium">{row.namespace}/{row.name} · {row.version}</h3>
			<p class="break-all">SHA-256 <code>{row.digest}</code></p>
			<p>Requested grants · {row.grants.join(', ')}</p>
			<button class="rounded-lg border border-[var(--color-line)] px-3 py-1.5"
				disabled={busy} onclick={() => toggle(row)}>{row.enabled ? 'Disable' : 'Approve and enable'}</button>
		</div>
	{:else}
		{#if !error}
			<p class="text-sm text-[var(--color-ink-muted)]">{busy ? 'Loading plugins…' : 'No static client recipes installed.'}</p>
		{/if}
	{/each}
</section>
