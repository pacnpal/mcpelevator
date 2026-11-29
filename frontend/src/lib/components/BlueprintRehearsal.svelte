<script lang="ts">
	import { enableServer, errorMessage, request } from '#lib/api.js';
	import { listCases, runCase, type SavedCase, type CaseResult } from '#lib/playground-cases.js';

	let { blueprint, serverId, previewId }: { blueprint: string; serverId: string; previewId: string } = $props();
	let cases = $state<SavedCase[] | null>(null);
	let selected = $state('');
	let fixture = $state<{ id: string; slug: string } | null>(null);
	let group = $state('');
	let token = $state('');
	let result = $state<CaseResult | null>(null);
	let busy = $state(false);
	let error = $state('');

	function choose(id: string) {
		selected = id;
		group = cases?.find(item => item.id === id)?.publication_group ?? '';
		token = '';
		result = null;
	}

	async function act(fn: () => Promise<void>) {
		busy = true;
		error = '';
		try { await fn(); } catch (cause) { error = errorMessage(cause); }
		finally { busy = false; }
	}
	async function load() {
		cases = await listCases(serverId);
		choose(cases.find(item => item.id === selected)?.id ?? cases[0]?.id ?? '');
	}
	async function start() {
		const key = blueprint.split('/').map(encodeURIComponent).join('/');
		fixture = await request(`/blueprints/${key}/previews/${encodeURIComponent(previewId)}/fixture`, { method: 'POST' });
		await enableServer(fixture!.id);
	}
	async function run() {
		result = null;
		const credential = token.trim();
		token = '';
		result = await runCase(serverId, selected, credential, group.trim() || undefined, previewId);
	}
</script>

<section aria-label="Candidate rehearsal" class="grid justify-items-start gap-2 text-sm">
	{#if !cases}
		<button disabled={busy} onclick={() => act(load)}>Rehearse candidate</button>
	{:else}
		<h3>Candidate rehearsal</h3>
		{#if cases.length}
			<label>Saved case
				<select value={selected} onchange={(e) => choose(e.currentTarget.value)} disabled={busy}>
					{#each cases as item}
						<option value={item.id}>{item.label} · {item.required_for_publication ? 'Required' : 'Exploratory'}</option>
					{/each}
				</select>
			</label>
			{#if fixture}
				<p>Wait for <a target="_blank" rel="noreferrer" href={'/server/' + fixture.id}>{fixture.slug}</a> to start.
					For a group run, include the fixture in the group. Delete the fixture from its Server page when finished.</p>
				<label>Group (leave blank for direct) <input bind:value={group} disabled={busy} /></label>
				<label>Endpoint token <input type="password" autocomplete="off" bind:value={token} disabled={busy} /></label>
				<button disabled={busy} onclick={() => act(run)}>Run candidate case</button>
			{:else}
				<button disabled={busy} onclick={() => act(start)}>Start disposable fixture</button>
			{/if}
		{:else}
			<p>Save a verification case in the Server Playground to rehearse it here.</p>
		{/if}
		<button disabled={busy} onclick={() => act(load)}>Reload cases</button>
	{/if}
	{#if result}
		<p role="status">{result.status} {result.failure ?? ''} {result.pointer ?? ''} {result.detail ?? ''}
			{#if result.target} · {result.target.route} · {result.target.tool_name}{/if}
		</p>
	{/if}
	{#if error}<p role="alert">{error}</p>{/if}
</section>
