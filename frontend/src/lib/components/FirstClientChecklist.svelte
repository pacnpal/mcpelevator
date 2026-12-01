<script lang="ts">
	import type { ServerSummary } from '#lib/types.js';
	import { flashToast } from '#lib/toast.svelte.js';
	import ServerActionButton from './ServerActionButton.svelte';
	import type { FirstClientProgress } from '#lib/firstClient.svelte.js';
	import ConnectPanel from './ConnectPanel.svelte';
	import CopyButton from './CopyButton.svelte';

	let { firstClient, progress, server, onupdated }: {
		firstClient: FirstClientProgress;
		progress: number; server?: ServerSummary; onupdated: (server: ServerSummary) => void;
	} = $props();
	const steps = ['Add a server', 'Start it', 'Copy its URL', 'Connect a client', 'Protect it with a token'];
</script>

<section aria-labelledby="first-client-title" class="rounded-xl border border-line bg-surface p-4 sm:p-6">
	<div class="flex flex-wrap items-center gap-3">
		<h2 id="first-client-title" class="text-lg font-semibold text-ink">Get your first client connected</h2>
		<span aria-live="polite" class="text-sm tabular-nums text-ink-muted">{progress} of 5</span>
		<button type="button" class="ml-auto rounded-lg px-3 py-2 text-sm text-ink-muted hover:bg-surface-2" onclick={() => firstClient.hide()}>Hide checklist</button>
	</div>
	<ol class="mt-4 divide-y divide-line">
		{#each steps as step, index}
			<li class="flex gap-3 py-3" aria-current={index === progress ? 'step' : undefined}>
				<span class="grid size-6 shrink-0 place-items-center rounded-full border border-line text-xs tabular-nums"
					class:text-accent={index <= progress} aria-hidden="true">{index < progress ? '✓' : index + 1}</span>
				<div class="min-w-0 flex-1">
					<strong class="text-sm font-medium text-ink">{step}</strong>
					{#if index < progress}<span class="sr-only"> complete</span>{/if}
					{#if index === progress}
						<div class="mt-2 flex flex-wrap items-center gap-2 text-sm text-ink-muted">
							{#if index === 0}
								<a class="font-medium text-accent underline" href="/add">Add server</a>
							{:else if !server}
								<span>Loading server details…</span>
							{:else if index === 1}
								<a class="text-accent underline" href={'/server/' + server.id}>{server.name}</a>
								{#if !server.enabled || server.state === 'failed' || server.state === 'unhealthy'}
									<ServerActionButton {server} onchange={onupdated} onerror={message => flashToast(message, 'error')} size="sm" />
								{:else}
									<span>{server.state}</span>
								{/if}
							{:else if (index === 2 || index === 3) && !server.urls.mcp}
								<a class="text-accent underline" href={'/server/' + server.id + '/edit'}>Enable MCP HTTP for {server.name}</a>
							{:else if index === 2 && server.urls.mcp}
								<code class="font-mono text-xs text-ink [overflow-wrap:anywhere]">{server.urls.mcp}</code>
								<CopyButton value={server.urls.mcp} label="MCP" text="Copy URL" oncopied={url => {
									if (server?.urls.mcp === url) firstClient.advance(server.id, 2);
								}} />
							{:else if index === 3}
								<div class="w-full"><ConnectPanel {server} /></div>
							{:else if index === 4}
								<p class="w-full">
									<a class="text-accent underline" href={'/server/' + server.id + '/edit'}>Set {server.name}’s authentication to Bearer</a>
									and add a <a class="text-accent underline" href="/tokens">server-scoped token</a> to your client.
								</p>
							{/if}
							{#if index >= 2 && server}
								<button type="button" class="rounded-lg border border-line px-3 py-1.5 text-sm text-ink hover:bg-surface-2"
									onclick={() => server && firstClient.advance(server.id, index)}>Mark done</button>
							{/if}
						</div>
					{/if}
				</div>
			</li>
		{/each}
	</ol>
</section>
