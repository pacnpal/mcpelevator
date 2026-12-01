<script lang="ts">
	import { tick, untrack } from 'svelte';
	import { createToken } from '#lib/api.js';
	import { getConsole } from '#lib/consoleAuth.js';
	import { BEARER_TOKEN_PLACEHOLDER, bearerCredential, installOptions, type InstallOption } from '#lib/install.js';
	import { recipesFor, recipeInstallOption, type ClientRecipe } from '#lib/plugins.js';
	import type { ServerSummary } from '#lib/types.js';
	import CopyButton from './CopyButton.svelte';

	let { server }: { server: Pick<ServerSummary, 'id' | 'slug' | 'urls' | 'auth' | 'runner' | 'owner_id' | 'requires_owner_token'> } = $props();
	const uid = $props.id();
	const shell = getConsole();
	const controlPlaneEnforced = $derived(shell?.readControlPlaneEnforced());

	// A routine server poll leaves these connection inputs, and the current recipes, intact.
	const endpoint = $derived(server.urls.mcp);
	const serverId = $derived(server.id);
	const auth = $derived(server.auth);
	const recipeContext = $derived({ endpoint, serverId, auth });
	type RecipeResult = { context: typeof recipeContext; recipes: ClientRecipe[]; failed?: boolean };
	let pluginResult = $state.raw<RecipeResult>();
	let pendingContext = $state.raw<typeof recipeContext>();
	const viewer = $derived(shell?.readUser());
	const isOwner = $derived(!!viewer?.id && viewer.id === server.owner_id);
	const canMint = $derived(!!endpoint && auth === 'bearer' && !!viewer &&
		(isOwner || (viewer.role === 'admin' && server.requires_owner_token === false)) &&
		(server.runner !== 'mcpelevator' || controlPlaneEnforced === false));
	// A poll can replace the user or server object without changing this view.
	const mintScope = $derived(canMint
		? JSON.stringify([serverId, endpoint, server.owner_id, server.requires_owner_token, server.runner, viewer?.id, viewer?.role])
		: null);
	let pendingMint = $state.raw<AbortController>();
	let minted = $state('');
	let mintError = $state('');

	function forgetToken() {
		pendingMint?.abort();
		pendingMint = undefined;
		minted = '';
		mintError = '';
	}

	$effect.pre(() => {
		void mintScope;
		return forgetToken;
	});

	async function mint() {
		if (!canMint || pendingMint || minted) return;
		const controller = new AbortController();
		pendingMint = controller;
		mintError = '';
		try {
			const result = await createToken(server.slug + ' client', serverId, controller.signal);
			if (controller.signal.aborted) return;
			minted = result.token;
			shell?.refreshSummary();
		} catch {
			if (!controller.signal.aborted) mintError = 'Could not confirm token creation. Check Tokens before trying again.';
		} finally {
			if (pendingMint === controller) pendingMint = undefined;
		}
	}
	let retryButton = $state<HTMLButtonElement>();
	const pluginOptions = $derived(pluginResult?.context === recipeContext
		? pluginResult.recipes.map(recipe => recipeInstallOption(recipe, minted)) : []);
	const pluginsUnavailable = $derived(pluginResult?.context === recipeContext && pluginResult.failed);
	const pluginsLoading = $derived(pendingContext === recipeContext);

	$effect(() => {
		const context = recipeContext;
		untrack(() => { void refreshPlugins(context); });
		return () => {
			if (pendingContext === context) pendingContext = undefined;
		};
	});

	async function refreshPlugins(context = recipeContext) {
		if (!context.endpoint || pendingContext === context) return;
		pendingContext = context;
		let result: RecipeResult;
		try {
			result = { context, recipes: await recipesFor(context.serverId, context.endpoint) };
		} catch {
			result = { context, recipes: [], failed: true };
		}
		if (pendingContext !== context || recipeContext !== context) return;
		pendingContext = undefined;
		const focused = document.activeElement;
		const selectedPluginRemoved = active?.key.startsWith('plugin:') &&
			!result.recipes.some(recipe => 'plugin:' + recipe.id === active.key);
		const restoreFocus = (!result.failed && focused === retryButton) ||
			(selectedPluginRemoved && tabOrPanelContainsFocus(activeIndex, focused));
		if (selectedPluginRemoved) chosen = undefined;
		pluginResult = result;
		if (!restoreFocus) return;
		await tick();
		if (context === recipeContext && document.activeElement === document.body) {
			focusTab(activeIndex);
		}
	}

	const builtIn = $derived.by(() => {
		const grouped = new Map<string, InstallOption[]>();
		for (const option of installOptions(server, controlPlaneEnforced, minted ? {token: minted, serverId} : undefined)) {
			const matched = grouped.get(option.label);
			if (matched) matched.push(option);
			else grouped.set(option.label, [option]);
		}
		return Array.from(grouped, ([label, options]) => ({ key: 'builtin:' + label, label, options }));
	});
	const pluginKey = (option: InstallOption) => 'plugin:' + option.label;
	const clients = $derived([
		...builtIn,
		...pluginOptions.map(option => ({ key: pluginKey(option), label: option.label, options: [option] }))
	]);
	let chosen = $state<{ serverId: string; key: string }>();
	const active = $derived(
		(chosen?.serverId === serverId && clients.find((client) => client.key === chosen?.key))
		|| clients[0]
	);
	const activeIndex = $derived(clients.findIndex(client => client.key === active?.key));
	const kindLabels = { cmd: 'command', json: 'configuration', url: 'URL' } as const;

	const tabId = (index: number) => uid + '-tab-' + index;
	const panelId = (index: number) => uid + '-client-' + index;
	function tabOrPanelContainsFocus(index: number, focused: Element | null) {
		return document.getElementById(tabId(index)) === focused ||
			document.getElementById(panelId(index))?.contains(focused);
	}
	function focusTab(index: number) {
		document.getElementById(tabId(index))?.focus();
	}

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
		focusTab(next);
	}
</script>

<svelte:window onpagehide={forgetToken} onfocus={() => void refreshPlugins()} />
<svelte:document onvisibilitychange={() => {
	if (document.visibilityState === 'visible') void refreshPlugins();
}} />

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
					id={tabId(index)}
					aria-controls={panelId(index)}
					aria-selected={active.key === client.key}
					tabindex={active.key === client.key ? 0 : -1}
					onclick={() => select(index)}
					onkeydown={(event) => onTabKey(event, index)}
					class="max-w-full rounded-lg px-3 py-2 text-xs text-ink-muted [overflow-wrap:anywhere] hover:bg-surface-2 aria-selected:bg-surface-2 aria-selected:font-semibold aria-selected:text-accent"
				>{client.label}</button>
			{/each}
		</div>
		{#if minted}
			<div class="flex min-w-0 flex-col items-start gap-2">
				<p class="text-xs text-ink-muted">This token is shown once. Save it before leaving this view.</p>
				<code class="max-w-full select-all font-mono text-xs text-ink [overflow-wrap:anywhere]">{minted}</code>
				<div class="flex flex-wrap items-center gap-2">
					<CopyButton value={minted} label="server" kind="token" text="Copy token" />
					<button type="button" class="nav-item px-2.5 py-1.5 text-xs" onclick={forgetToken}>Hide token</button>
				</div>
			</div>
		{:else if auth === 'bearer'}
			<p class="text-xs text-ink-muted">
				Replace <code class="font-mono text-ink">{BEARER_TOKEN_PLACEHOLDER}</code> where shown with {bearerCredential(server.runner, controlPlaneEnforced, server.requires_owner_token)}.
			</p>
			{#if canMint}
				<button type="button" class="nav-item self-start px-2.5 py-1.5 text-xs" disabled={!!pendingMint} onclick={mint}>
					{pendingMint ? 'Creating token…' : 'Create a token for this server'}
				</button>
			{/if}
			{#if mintError}<p role="alert" class="text-xs">{mintError} <a class="underline" href="/tokens">Tokens</a></p>{/if}
		{:else if auth === 'oauth'}
			<p class="text-xs text-ink-muted">Connect with an OAuth-capable client and sign in with your identity provider when prompted.</p>
		{/if}
		{#each clients as client, index (client.key)}
			<div
				role="tabpanel"
				id={panelId(index)}
				aria-labelledby={tabId(index)}
				tabindex="0"
				hidden={active.key !== client.key}
			>
				{#if active.key === client.key}
					<div class="flex min-w-0 flex-col gap-3">
						{#each client.options as option}
							<div class="flex min-w-0 flex-col items-start gap-2">
								{#if option.hint}<p class="text-xs text-ink-muted [overflow-wrap:anywhere]">{option.hint}</p>{/if}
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
			<div class="flex flex-wrap items-center gap-2">
				<p role="status" class="text-xs text-ink-muted">Plugin recipes unavailable.</p>
				<button
					type="button"
					bind:this={retryButton}
					aria-disabled={pluginsLoading}
					onclick={() => void refreshPlugins()}
					class="nav-item px-2.5 py-1.5 text-xs aria-disabled:opacity-70"
				>{pluginsLoading ? 'Retrying…' : 'Retry plugin recipes'}</button>
			</div>
		{/if}
	{/if}
</section>
