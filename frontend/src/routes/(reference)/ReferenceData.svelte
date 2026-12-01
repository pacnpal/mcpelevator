<script lang="ts">
	import type { Snippet } from 'svelte';
	import { getSettings, listServers, errorMessage } from '#lib/api.js';
	import { getConsoleUser } from '#lib/consoleAuth.js';
	import type { AuthUser, ServerSummary } from '#lib/types.js';

	let { children }: { children: Snippet<[AuthUser, string, ServerSummary[]]> } = $props();
	const readUser = getConsoleUser();
	const user = $derived(readUser?.());
	let attempt = $state(0);

	async function load() {
		const [settings, servers] = await Promise.all([getSettings(), listServers()]);
		return { baseUrl: settings.scim_base_url.replace(/\/scim\/v2\/?$/, ''), servers };
	}
</script>

{#if user}
	{#key JSON.stringify([user.id, user.role, attempt])}
		{#await load()}
			<p role="status" class="text-sm text-ink-muted">Loading…</p>
		{:then data}
			{@render children(user, data.baseUrl, data.servers)}
		{:catch reason}
			<p role="alert" class="text-sm text-state-failed">{errorMessage(reason)}</p>
			<button class="rounded-lg border border-line px-3 py-2" onclick={() => attempt++}>Retry</button>
		{/await}
	{/key}
{:else}
	<p role="status" class="text-sm text-ink-muted">Loading…</p>
{/if}
