<script lang="ts">
	import { request, errorMessage } from '#lib/api.js';
	import { pluginPath, pluginPost, type Release } from '#lib/plugins.js';

	let { staged, installed }: { staged: () => Promise<void>; installed: Set<string> } = $props();
	let mode = $state<'browse' | 'direct' | 'add'>();
	let busy = $state(false);
	let error = $state('');
	let message = $state('');
	let url = $state('');
	let search = $state('');
	let source = $state('');
	let sources = $state<{ repository: string }[]>([]);
	let snapshot = $state<{ repository: string; synced_at: string | null; commit?: string; entries: Release[] }>();
	let selectedDigests = $state<Record<string,string>>({});
	let listings = $derived.by(() => {
		const groups = new Map<string, Release[]>();
		const term = search.trim().toLowerCase();
		for (const release of snapshot?.entries ?? []) {
			if (![release.id, release.summary, release.repository, release.version, ...release.contributions]
				.join(' ').toLowerCase().includes(term)) continue;
			const versions = groups.get(release.id) ?? [];
			versions.push(release);
			groups.set(release.id, versions);
		}
		for (const versions of groups.values()) {
			versions.sort((a,b) => b.version.localeCompare(a.version, 'en', {numeric: true}));
		}
		return groups;
	});
	type Choice = { tag?: string; version?: string; digest: string; id?: string; summary?: string; path?: string };
	let versions = $state<Choice[]>([]);
	let chosen = $derived(versions.find(v => (v.id ?? v.tag) === tag));
	let tag = $state('');
	const button = 'rounded border border-[var(--color-line)] px-3 py-1.5 disabled:opacity-50';
	const field = 'rounded border border-[var(--color-line)] bg-[var(--color-surface)] px-2 py-1.5';

	async function run(action: () => Promise<void>) {
		busy = true;
		error = message = '';
		try { await action(); } catch (err) { error = errorMessage(err); }
		finally { busy = false; }
	}

	async function browse() {
		snapshot = await request(pluginPath + '/registry?registry=' + encodeURIComponent(source));
		snapshot = await pluginPost('/registry/refresh', { url: source });
		await staged();
	}

	function open(value: typeof mode) {
		mode = value;
		url = tag = '';
		versions = [];
		snapshot = undefined;
		error = message = '';
		if (mode === 'browse') void run(async () => {
			sources = await request(pluginPath + '/registries');
			source = sources[0]?.repository;
			if (source) await browse();
		});
	}

	async function stage(release?: Release) {
		await pluginPost('/stage', release ? {
			registry: source, id: release.id, url: release.repository, tag: release.tag, version: release.version, digest: release.digest
		} : { url, tag: chosen?.tag, version: chosen?.version, id: chosen?.id, digest: chosen?.digest });
		await staged();
		message = 'Verified bytes are ready for local review.';
	}
</script>

<section class="space-y-3 border-t border-[var(--color-line)] pt-3 text-sm">
	<h3 class="font-medium">Find plugins</h3>
	<div class="flex flex-wrap gap-2">
		<button class={button} disabled={busy} onclick={() => open('browse')}>Browse registries</button>
		<button class={button} disabled={busy} onclick={() => open('direct')}>Install from GitHub</button>
		<button class={button} disabled={busy} onclick={() => open('add')}>Add registry</button>
	</div>
	{#if mode === 'browse'}
		<label>Registry <select class={field} disabled={busy} bind:value={source} onchange={() => run(async () => { snapshot = undefined; await browse(); })}>
			{#each sources as item}<option value={item.repository}>{item.repository}</option>{/each}
		</select></label>
		<button class={button} disabled={busy || !source} onclick={() => run(browse)}>Refresh</button>
		{#if source && source !== sources[0]?.repository}
			<button class={button} disabled={busy} onclick={() => run(async () => {
				await request(pluginPath + '/registry?registry=' + encodeURIComponent(source), {method: 'DELETE'});
				sources = sources.filter(s => s.repository !== source); source = sources[0].repository;
				snapshot = undefined; await browse();
			})}>Remove registry</button>
		{/if}
		{#if snapshot?.synced_at}
			<p>Last successful sync {new Date(snapshot.synced_at).toLocaleString()}</p>
			<label>Search listings <input class={field} bind:value={search} type="search" /></label>
			{#each listings as [id, releases] (id)}
				{@const entry = releases.find(r => r.digest === selectedDigests[id]) ?? releases.find(r => r.status === 'listed') ?? releases[0]}
				<div class="space-y-1 border-t border-[var(--color-line)] py-2">
					<strong>{id}</strong>
					{#if releases.length > 1}
						<label>Version <select class={field} aria-label={'Version of '+id} value={entry.digest}
							onchange={e => selectedDigests[id] = e.currentTarget.value}>
							{#each releases as release (release.digest)}
								<option value={release.digest}>{release.version}{release.status === 'withdrawn' ? ' · Withdrawn' : ''}</option>
							{/each}
						</select></label>
					{:else}<span> · {entry.version}</span>{/if}
					<p>{entry.summary}</p>
					<p>Published by {entry.repository} · {entry.publisher_trusted ? 'Trusted by this registry' : 'Reviewed by ' + entry.reviewed_by}</p>
					<p>Host API {entry.host_api} · {entry.runtime === 'static' ? 'Static package' : entry.runtime + ' · runs with the gateway OS identity'}</p>
					{#if entry.status === 'withdrawn'}<p>Withdrawn · {entry.reason} <a class="underline" href={entry.advisory}>Advisory</a></p>
					{/if}
					{#if installed.has(id)}
						<a class="underline" href={'#plugin-'+id}>Manage installation</a>
					{/if}
					{#if entry.status === 'listed'}
						<button class={button} disabled={busy} onclick={() => run(() => stage(entry))}>Stage {entry.version}</button>
					{/if}
				</div>
			{:else}<p>No matching plugins.</p>{/each}
		{/if}
	{:else if mode}
		<form class="flex flex-wrap items-end gap-2" onsubmit={(event) => { event.preventDefault(); void run(async () => {
			if (mode === 'add') {
				const added = await pluginPost<{repository: string}>('/registries', {url});
				mode = 'browse'; sources = await request(pluginPath + '/registries'); source = added.repository;
				await staged();
				snapshot = await request(pluginPath + '/registry?registry=' + encodeURIComponent(source));
			} else {
				versions = await pluginPost('/github/discover', {url}); tag = versions[0]?.id ?? versions[0]?.tag ?? '';
				if (!tag) message = 'No plugin YAML found in the repository’s top-level folders.';
			}
		}); }}>
			<label>{mode === 'direct' ? 'Publisher repository' : 'GitHub registry repository'}
				<input class={field} required disabled={busy} bind:value={url} oninput={() => { versions = []; tag = ''; }} placeholder="owner/repository" />
			</label>
			<button class={button} disabled={busy}>{mode === 'direct' ? 'Find plugins' : 'Add registry source'}</button>
		</form>
		{#if mode === 'direct' && versions.length}
			<p>Direct from publisher · {url}</p>
			<label>Plugin and version <select class={field} bind:value={tag}>{#each versions as version}<option value={version.id ?? version.tag}>{version.id ?? version.tag} {version.version ?? ''}</option>{/each}</select></label>
			{#if chosen?.id}<p>{chosen.id} · {chosen.summary}</p>{/if}
			<button class={button} disabled={busy || !chosen?.digest} onclick={() => run(() => stage())}>Stage for review</button>
		{/if}
	{/if}
	{#if busy}<p role="status">Contacting GitHub…</p>{/if}
	{#if error}<p role="alert">{error}</p>{/if}
	{#if message}<p role="status">{message}</p>{/if}
	<p><a class="underline" href="https://mcpelevator.github.io/plugin-registry/">Community directory</a> ·
		<a class="underline" href="https://github.com/mcpelevator/plugin-registry/blob/main/CONTRIBUTING.md">Submit a repository</a></p>
</section>
