<script lang="ts">
	import { onMount } from 'svelte';
	import { errorMessage, request } from '#lib/api.js';

	let { serverId, name }: { serverId: string; name: string } = $props();
	type Skill = {
		uri: string;
		frontmatter: { name: string; description: string };
		resources: 'dynamic' | { uri: string; digest: string; size: number }[];
	};
	type Page = { skills: Skill[]; protocol: string; directoryRead?: boolean; nextCursor?: string };
	type Inspection = { skill: Skill; revision: string | null };
	let page = $state<Page | null>(null);
	let inspection = $state<Inspection | null>(null);
	let rootUri = $state('');
	let preview = $state('');
	let error = $state('');
	let busy = $state(false);
	const controller = new AbortController();
	const path = $derived('/servers/' + encodeURIComponent(serverId) + '/library/skills');

	async function perform(action: () => Promise<void>) {
		busy = true;
		preview = '';
		error = '';
		try { await action(); }
		catch (cause) { if (!controller.signal.aborted) error = errorMessage(cause); }
		finally { busy = false; }
	}

	async function browse(cursor?: string) {
		await perform(async () => {
			page = await request<Page>(path + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''), { signal: controller.signal });
			inspection = null;
		});
	}

	function post<T>(operation: string, payload: object) {
		return request<T>(path + '/' + operation, {
			method: 'POST', headers: { 'content-type': 'application/json' },
			body: JSON.stringify(payload), signal: controller.signal
		});
	}

	async function inspect(uri: string) {
		await perform(async () => {
			inspection = null;
			inspection = await post<Inspection>('inspect', { uri });
		});
	}

	type Contents = { text?: string; blob?: string };

	function display(block: Contents) {
		if (block.text !== undefined) return block.text.slice(0, 50_000);
		const blob = block.blob ?? '';
		const prefix = blob.slice(0, 66_668);
		const bytes = Uint8Array.from(atob(prefix), c => c.charCodeAt(0));
		try {
			return new TextDecoder('utf-8', { fatal: true }).decode(bytes, { stream: prefix.length < blob.length });
		} catch {
			return 'Binary file · base64 preview\n' + blob.slice(0, 50_000);
		}
	}

	async function read(file: string) {
		if (!inspection) return;
		const { skill, revision } = inspection;
		await perform(async () => {
			preview = display(await post<Contents>('read', { uri: skill.uri, file, revision }));
		});
	}

	async function approveAndLoad() {
		if (!inspection?.revision) return;
		const { skill, revision } = inspection;
		await perform(async () => {
			await post('approve', { uri: skill.uri, revision });
			preview = display(await post<Contents>('load', { uri: skill.uri }));
		});
	}

	onMount(() => {
		void browse();
		return () => controller.abort();
	});
</script>

<section aria-label="Live skills" class="grid gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5 text-sm">
	<h2 class="font-semibold">Skills from {name}</h2>
	{#if busy}<p role="status">Reading from Server…</p>{/if}
	{#if error}<p role="alert">{error}</p>{/if}
	{#if page}
		<p class="text-xs text-[var(--color-ink-muted)]">MCP {page.protocol} · Resources · Skills{page.directoryRead ? ' · Directory reads' : ''}</p>
		<form class="flex flex-wrap gap-2" onsubmit={(event) => { event.preventDefault(); if (rootUri.trim()) void inspect(rootUri.trim()); }}>
			<input aria-label="Skill root URI" class="min-w-48 grow rounded border border-[var(--color-line)] px-2 py-1 font-mono text-xs" placeholder="skill://…/SKILL.md" bind:value={rootUri} required />
			<button disabled={busy || !rootUri.trim()}>Inspect URI</button>
		</form>
		{#each page.skills as item}
			<button disabled={busy} class="text-left" onclick={() => inspect(item.uri)}>
				<strong>{item.frontmatter.name}</strong> · {item.frontmatter.description}<br />
				<code class="break-all text-xs">{item.uri}</code>
			</button>
		{:else}<p>No skills listed on this page.</p>{/each}
		{#if page.nextCursor}<button disabled={busy} onclick={() => browse(page?.nextCursor)}>Next page</button>{/if}
	{/if}
	{#if inspection}
		<h3 class="font-semibold">{inspection.skill.frontmatter.name}</h3>
		<p>{inspection.skill.frontmatter.description}</p>
		{#if inspection.skill.resources === 'dynamic'}
			<p>Dynamic files · No content-bound approval available.</p>
			<button disabled={busy} onclick={() => read(inspection!.skill.uri)}>Preview SKILL.md</button>
		{:else}
			{#each inspection.skill.resources as file}
				<div><button disabled={busy} class="break-all font-mono text-xs" onclick={() => read(file.uri)}>{file.uri}</button>
					<p class="break-all text-xs text-[var(--color-ink-muted)]">{file.size} bytes · {file.digest}</p>
				</div>
			{/each}
			<button disabled={busy} onclick={approveAndLoad}>Approve and load SKILL.md</button>
		{/if}
	{/if}
	{#if preview}<pre class="max-h-80 overflow-auto whitespace-pre-wrap break-words">{preview}</pre>{/if}
</section>
