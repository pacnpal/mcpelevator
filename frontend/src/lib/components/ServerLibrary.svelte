<script lang="ts">
	import { untrack } from 'svelte';
	import { errorMessage } from '#lib/api.js';
	import { listLibrary, readPrompt, readResource } from '#lib/library.js';
	import type { Library, Preview, Prompt } from '#lib/library.js';
	import CopyButton from './CopyButton.svelte';

	let { serverId, running, url }: { serverId: string; running: boolean; url: Pick<URL, 'origin' | 'pathname' | 'hash'> } = $props();
	let library = $state<Library | null>(null);
	let listError = $state('');
	let listing = $state<AbortController | null>(null);
	let reading = $state<AbortController | null>(null);
	let preview = $state<Preview | null>(null);
	let previewError = $state('');
	let selected = $state<{ title: string; uri?: string } | null>(null);
	let templateUri = $state('');
	let prompt = $state<Prompt | null>(null);
	let args = $state<Record<string, string>>({});

	const citation = $derived.by(() => {
		if (!selected?.uri || !preview) return null;
		const link = new URL(url.origin + url.pathname);
		link.hash = new URLSearchParams({ resource: selected.uri }).toString();
		return link.href;
	});

	const actionClass = 'rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] enabled:hover:border-[var(--color-line-strong)] disabled:opacity-50';

	const inputClass = 'min-w-0 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)]';

	async function browse() {
		const controller = new AbortController();
		listing = controller;
		listError = '';
		try {
			const result = await listLibrary(serverId, controller.signal);
			if (!controller.signal.aborted) library = result;
		} catch (error) {
			if (!controller.signal.aborted) listError = errorMessage(error);
		} finally {
			if (listing === controller) listing = null;
		}
	}

	async function open(
		entry: { title: string; uri?: string },
		load: (signal: AbortSignal) => Promise<Preview>
	) {
		reading?.abort();
		const controller = new AbortController();
		reading = controller;
		selected = entry;
		preview = null;
		previewError = '';
		try {
			const result = await load(controller.signal);
			if (!controller.signal.aborted) preview = result;
		} catch (error) {
			if (!controller.signal.aborted) previewError = errorMessage(error);
		} finally {
			if (reading === controller) reading = null;
		}
	}

	function openResource(uri: string, title = 'Passage') {
		void open({ title, uri }, (signal) => readResource(serverId, uri, signal));
	}

	$effect(() => {
		const reference = new URLSearchParams(url.hash.slice(1)).get('resource');
		if (running && reference) untrack(() => openResource(reference));
	});

	$effect(() => {
		if (running) return;
		untrack(() => {
			listing?.abort();
			reading?.abort();
			library = null;
			selected = null;
			preview = null;
			prompt = null;
		});
	});

	$effect(() => () => {
		listing?.abort();
		reading?.abort();
	});
</script>

<section aria-label="Library" class="flex flex-col gap-4 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h2 class="text-sm font-semibold text-[var(--color-ink)]">Library</h2>
		<button type="button" class={actionClass} disabled={!running || !!listing} onclick={browse}>
			{library ? 'Refresh library' : 'Browse library'}
		</button>
	</div>
	{#if !running}
		<p class="text-xs text-[var(--color-ink-dim)]">Start the Server to browse its library.</p>
	{:else if listing}
		<p role="status" class="text-xs text-[var(--color-ink-dim)]">Discovering library…</p>
	{/if}
	{#if running && listError}
		<p role="alert" class="text-sm">{listError}</p>
	{/if}
	{#if library}
		{#if library.unavailable.length}
			<p class="text-xs text-[var(--color-ink-muted)]">Could not list {library.unavailable.join(', ')}.</p>
		{/if}
		{#if !library.resources.length && !library.templates.length && !library.prompts.length}
			<p class="text-xs text-[var(--color-ink-dim)]">No resources, resource templates, or prompts found.</p>
		{/if}
		{#if library.resources.length}
			<h3 class="text-xs font-semibold text-[var(--color-ink-muted)]">Resources</h3>
			<ul class="divide-y divide-[var(--color-line)] border-y border-[var(--color-line)]">
				{#each library.resources as item}
					<li>
						<button
							type="button"
							aria-pressed={selected?.uri === item.uri}
							class="flex w-full flex-col gap-1 px-2 py-2 text-left hover:bg-[var(--color-surface-2)] aria-pressed:bg-[var(--color-surface-2)]"
							onclick={() => openResource(item.uri, item.title || item.name)}
						>
							<span class="text-sm font-medium text-[var(--color-ink)]">{item.title || item.name}</span>
							<code class="text-xs break-all text-[var(--color-ink-muted)]">{item.uri}</code>
							{#if item.description}
								<span class="text-xs text-[var(--color-ink-dim)]">{item.description}</span>
							{/if}
						</button>
					</li>
				{/each}
			</ul>
		{/if}
		{#if library.templates.length}
			<h3 class="text-xs font-semibold text-[var(--color-ink-muted)]">Resource templates</h3>
			<ul class="grid gap-2 text-xs text-[var(--color-ink-muted)]">
				{#each library.templates as item}
					<li>{item.title || item.name} <code class="break-all">{item.uriTemplate}</code></li>
				{/each}
			</ul>
			<form class="flex flex-wrap items-end gap-2" onsubmit={(event) => {
				event.preventDefault();
				if (templateUri.trim()) openResource(templateUri.trim());
			}}>
				<label class="grid min-w-0 flex-1 gap-1 text-xs text-[var(--color-ink-muted)]">
					Resolved resource URI
					<input required bind:value={templateUri} class={inputClass} />
				</label>
				<button class={actionClass}>Open passage</button>
			</form>
		{/if}
		{#if library.prompts.length}
			<h3 class="text-xs font-semibold text-[var(--color-ink-muted)]">Prompts</h3>
			<ul class="flex flex-wrap gap-2">
				{#each library.prompts as item}
					<li>
						<button type="button" class={actionClass} aria-pressed={prompt === item}
							onclick={() => { prompt = item; args = {}; }}>
							{item.title || item.name}
						</button>
					</li>
				{/each}
			</ul>
			{#if prompt}
				<form class="grid justify-items-start gap-2" onsubmit={(event) => {
					event.preventDefault();
					const current = prompt;
					if (current) void open({ title: current.title || current.name },
						(signal) => readPrompt(serverId, current.name, args, signal));
				}}>
					{#if prompt.description}<p class="text-xs">{prompt.description}</p>{/if}
					{#each prompt.arguments ?? [] as argument}
						<label class="grid w-full gap-1 text-xs text-[var(--color-ink-muted)]">
							{argument.description || argument.name}
							<input required={argument.required} bind:value={args[argument.name]} class={inputClass} />
						</label>
					{/each}
					<button class={actionClass}>Preview prompt</button>
				</form>
			{/if}
		{/if}
	{/if}
	{#if running && selected}
		<div class="grid min-w-0 gap-2 rounded-lg border border-[var(--color-line)] p-3">
			<div class="flex flex-wrap items-center justify-between gap-2">
				<h3 class="text-sm font-semibold text-[var(--color-ink)]">{selected.title}</h3>
				{#if citation}<CopyButton value={citation} label="passage" text="Copy citation" />{/if}
			</div>
			{#if selected.uri}<code class="text-xs break-all text-[var(--color-ink-muted)]">{selected.uri}</code>{/if}
			{#if reading}
				<p role="status" class="text-xs">Opening preview…</p>
			{:else if previewError}
				<p role="alert" class="text-sm">{previewError}</p>
			{:else if preview}
				{#each preview.contents as block}
					{#if block.role}<span class="text-xs font-medium">{block.role}</span>{/if}
					{#if block.text !== undefined}
						<pre class="max-h-96 overflow-auto text-sm break-words whitespace-pre-wrap">{block.text}</pre>
					{:else}
						<p class="text-xs text-[var(--color-ink-muted)]">Preview unavailable ({block.mime_type || 'unknown format'}). Open it in an MCP client that supports this format.</p>
					{/if}
				{/each}
				{#if preview.truncated}<p class="text-xs text-[var(--color-ink-muted)]">Preview truncated.</p>{/if}
			{/if}
		</div>
	{/if}
</section>
