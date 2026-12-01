<script lang="ts">
	import { BEARER_TOKEN_PLACEHOLDER, installOptions, type InstallOption } from '#lib/install.js';
	import { recipeInstallOptions } from '#lib/plugins.js';
	import type { ServerSummary } from '#lib/types.js';
	import CopyButton from './CopyButton.svelte';

	let { server }: { server: Pick<ServerSummary, 'id' | 'slug' | 'urls' | 'auth'> } = $props();
	const uid = $props.id();

	// The summary object is replaced by polling; only connection inputs reload recipes.
	const endpoint = $derived(server.urls.mcp);
	const serverId = $derived(server.id);
	const auth = $derived(server.auth);
	const recipeContext = $derived({ endpoint, serverId, auth });
	let pluginResult = $state.raw<{ context: typeof recipeContext; options: InstallOption[]; failed?: boolean }>();
	const pluginOptions = $derived(pluginResult?.context === recipeContext ? pluginResult.options : []);
	const pluginsUnavailable = $derived(pluginResult?.context === recipeContext && pluginResult.failed);

	$effect(() => {
		const context = recipeContext;
		if (!context.endpoint) return;
		let active = true;
		recipeInstallOptions(context.serverId).then(
			(options) => { if (active) pluginResult = { context, options }; },
			() => { if (active) pluginResult = { context, options: [], failed: true }; }
		);
		return () => { active = false; };
	});

	const builtIn = $derived.by(() => {
		const grouped = new Map<string, InstallOption[]>();
		for (const option of installOptions(server)) {
			const matched = grouped.get(option.label);
			if (matched) matched.push(option);
			else grouped.set(option.label, [option]);
		}
		return Array.from(grouped, ([label, options]) => ({ key: 'builtin:' + label, label, options }));
	});
	const clients = $derived([
		...builtIn,
		...pluginOptions.map(option => ({ key: 'plugin:' + option.label, label: option.label, options: [option] }))
	]);
	let chosen = $state<{ serverId: string; key: string }>();
	const active = $derived(
		(chosen?.serverId === serverId && clients.find((client) => client.key === chosen?.key))
		|| clients[0]
	);
	const kindLabels = { cmd: 'command', json: 'configuration', url: 'URL' } as const;

	function select(index: number) {
		chosen = { serverId, key: clients[index].key };
	}

	function onTabKey(event: KeyboardEvent, index: number) {
		const last = clients.length - 1;
		let next: number;
		switch (event.key) {
			case 'ArrowLeft': next = index === 0 ? last : index - 1; break;
			case 'ArrowRight': next = index === last ? 0 : index + 1; break;
			case 'Home': next = 0; break;
			case 'End': next = last; break;
			default: return;
		}
		event.preventDefault();
		select(next);
		document.getElementById(uid + '-tab-' + next)?.focus();
	}
</script>

<section aria-labelledby={uid + '-title'} class="flex min-w-0 flex-col gap-3">
	<h2 id={uid + '-title'} class="text-sm font-semibold text-ink">Connect a client</h2>
	{#if !active}
		<p class="text-sm text-ink-muted">An MCP URL is required to connect a client.</p>
	{:else}
		<div role="tablist" aria-label="Clients" class="flex flex-wrap gap-1 border-b border-line pb-2">
			{#each clients as client, index (client.key)}
				<button
					type="button"
					role="tab"
					id={uid + '-tab-' + index}
					aria-controls={uid + '-client-' + index}
					aria-selected={active.key === client.key}
					tabindex={active.key === client.key ? 0 : -1}
					onclick={() => select(index)}
					onkeydown={(event) => onTabKey(event, index)}
					class="max-w-full rounded-lg px-3 py-2 text-xs text-ink-muted [overflow-wrap:anywhere] hover:bg-surface-2 aria-selected:bg-surface-2 aria-selected:font-semibold aria-selected:text-accent"
				>{client.label}</button>
			{/each}
		</div>
		{#if auth === 'bearer'}
			<p class="text-xs text-ink-muted">
				Replace <code class="font-mono text-ink">{BEARER_TOKEN_PLACEHOLDER}</code> where shown with a token scoped to this server.
			</p>
		{/if}
		{#each clients as client, index (client.key)}
			<div
				role="tabpanel"
				id={uid + '-client-' + index}
				aria-labelledby={uid + '-tab-' + index}
				tabindex="0"
				hidden={active.key !== client.key}
			>
				{#if active.key === client.key}
					<div class="flex min-w-0 flex-col gap-3">
						{#each client.options as option}
							<div class="flex min-w-0 flex-col items-start gap-2">
								{#if option.hint}<p class="text-xs text-ink-muted">{option.hint}</p>{/if}
								<pre class="w-full rounded-lg border border-line bg-surface-2 px-3 py-2 font-mono text-xs whitespace-pre-wrap text-ink [overflow-wrap:anywhere]"><code>{option.value}</code></pre>
								{#key option.value}
									<CopyButton value={option.value} label={option.label} kind={kindLabels[option.kind]} text="Copy" />
								{/key}
							</div>
						{/each}
					</div>
				{/if}
			</div>
		{/each}
		{#if pluginsUnavailable}
			<p role="status" class="text-xs text-ink-muted">Plugin recipes unavailable.</p>
		{/if}
	{/if}
</section>
