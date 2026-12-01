<script lang="ts">
	import { getConsole } from '#lib/consoleAuth.js';
	import GroupsEditor from './GroupsEditor.svelte';

	const shell = getConsole();
	const role = $derived(shell?.readUser()?.role);
</script>

<svelte:head>
	<title>Groups — mcpelevator</title>
</svelte:head>

<section class="flex flex-col gap-5" aria-labelledby="groups-title">
	<h1 id="groups-title" class="text-2xl font-semibold tracking-tight text-ink">Groups</h1>
	{#if role === 'admin'}
		<p class="max-w-prose text-sm text-ink-muted">
			Serve the tools of several servers at one MCP URL. Tool names start with the member's slug.
			Groups use the default provider in <a href="/instance/server-auth#default-auth" class="underline underline-offset-2">Server auth</a>.
			Protected members join only when they use that provider.
		</p>
		<GroupsEditor onRegistryChange={shell?.refreshSummary} />
	{:else if role === 'member'}
		<p class="text-sm text-ink-muted">Only admins can manage groups.</p>
	{:else}
		<p role="status" class="text-sm text-ink-muted">Loading groups…</p>
	{/if}
</section>
