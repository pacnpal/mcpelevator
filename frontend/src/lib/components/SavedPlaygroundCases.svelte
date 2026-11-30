<script lang="ts">
	import { onMount } from 'svelte';
	import { errorMessage } from '#lib/api.js';
	import CaseContractNotice from './CaseContractNotice.svelte';
	import {
		checkCaseContracts, deleteCase, listCases, reconcileCase, runCase, saveCase,
		type CaseContractComparison, type CaseInput, type CaseResult, type SavedCase
	} from '#lib/playground-cases.js';

	let { serverId, route, toolNames, runnable, requiresToken, publication = false }: {
		serverId: string;
		route: string;
		toolNames: string[];
		runnable: boolean;
		requiresToken: boolean;
		publication?: boolean;
	} = $props();

	const toolList = $props.id();
	let cases = $state<SavedCase[]>([]);
	let loading = $state(true);
	let busy = $state(false);
	let error = $state('');
	let token = $state('');
	let selectedRoute = $state<'direct' | 'group'>('direct');
	let groupName = $state('');
	let groupToken = $state('');
	let group = $derived(selectedRoute === 'group' ? groupName.trim() : undefined);
	let result = $state<{ id: string; run: CaseResult } | null>(null);
	let contracts = $state<Record<string, CaseContractComparison>>({});
	let draft = $state<{
		id: string; label: string; name: string; argumentsText: string; assertionsText: string; timeout: number; required: boolean; group: string;
	} | null>(null);

	const fieldClass = 'w-full rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1.5 text-[var(--color-ink)]';
	const buttonClass = 'rounded-md border border-[var(--color-line)] px-2.5 py-1.5 text-xs font-medium hover:border-[var(--color-line-strong)] disabled:opacity-50';

	async function refresh() {
		cases = await listCases(serverId);
	}

	onMount(() => {
		void refresh().catch((cause) => (error = errorMessage(cause))).finally(() => (loading = false));
	});

	function openDraft(saved?: SavedCase) {
		const bytes = saved ? null : crypto.getRandomValues(new Uint8Array(16));
		draft = {
			id: saved?.id ?? Array.from(bytes ?? [], (byte) => byte.toString(16).padStart(2, '0')).join(''),
			required: saved?.required_for_publication ?? false,
			group: saved?.publication_group ?? '',
			label: saved?.label ?? '',
			name: saved?.tool_name ?? toolNames[0] ?? '',
			argumentsText: JSON.stringify(saved?.arguments ?? {}, null, 2),
			assertionsText: JSON.stringify(saved?.assertions ?? [], null, 2),
			timeout: saved?.timeout_s ?? 60
		};
		error = '';
	}

	async function act(action: () => Promise<void>) {
		busy = true;
		error = '';
		try {
			await action();
			await refresh();
		} catch (cause) {
			error = errorMessage(cause);
			// The request can fail after the Server received a write. Reload its gate
			// before offering another run, and never automatically submit the run again.
			await refresh().catch(() => undefined);
		} finally {
			busy = false;
		}
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		const editing = draft;
		if (!editing) return;
		await act(async () => {
			const args = JSON.parse(editing.argumentsText);
			const assertions = JSON.parse(editing.assertionsText);
			if (!args || typeof args !== 'object' || Array.isArray(args)) {
				throw new Error('Synthetic arguments must be a JSON object.');
			}
			if (!Array.isArray(assertions) || !assertions.length) {
				throw new Error('Add at least one assertion with a JSON Pointer and an expected value.');
			}
			const input: CaseInput = {
				...(editing.required ? {
					required_for_publication: true, publication_group: editing.group.trim() || null
				} : {}),
				label: editing.label,
				tool_name: editing.name,
				arguments: args,
				assertions,
				timeout_s: editing.timeout
			};
			await saveCase(serverId, editing.id, input, token.trim());
			delete contracts[editing.id];
			draft = null;
		});
		token = '';
	}

	async function compareContracts() {
		contracts = {};
		await act(async () => {
			contracts = (await checkCaseContracts(serverId, token.trim())).cases;
		});
		token = '';
	}

	async function run(saved: SavedCase) {
		result = null;
		const selectedGroup = group;
		const credential = selectedGroup ? groupToken.trim() : token.trim();
		await act(async () => {
			result = { id: saved.id, run: await runCase(serverId, saved.id, credential, selectedGroup) };
		});
		if (selectedGroup) groupToken = '';
		else token = '';
	}
</script>

<section aria-label="Saved verification cases"
	class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h2 class="text-sm font-semibold text-[var(--color-ink)]">Saved verification cases</h2>
		<div class="flex flex-wrap gap-1.5">
			{#if cases.length}
				<button type="button" class={buttonClass} onclick={compareContracts}
					disabled={loading || busy || !runnable}>Check contracts</button>
			{/if}
			<button type="button" class={buttonClass} onclick={() => openDraft()}
				disabled={loading || busy || !runnable || !toolNames.length}>New case</button>
		</div>
	</div>
	{#if error}<p role="alert" class="text-xs text-[var(--color-state-failed)]">{error}</p>{/if}
	{#if loading}
		<p class="text-xs text-[var(--color-ink-dim)]">Loading cases…</p>
	{:else if !runnable}
		<p class="text-xs text-[var(--color-ink-dim)]">Start the Server with direct MCP exposure to save or run a case.</p>
	{/if}
	{#if runnable && cases.length}
		<div class="grid gap-2 sm:grid-cols-2">
			<label class="grid gap-1 text-xs text-[var(--color-ink-muted)]">
				Verification route
				<select aria-label="Verification route" class={fieldClass} bind:value={selectedRoute} disabled={busy}>
					<option value="direct">Direct Server</option>
					<option value="group">Group</option>
				</select>
			</label>
			{#if selectedRoute === 'group'}
				<label class="grid gap-1 text-xs text-[var(--color-ink-muted)]">
					Group name
					<input class={fieldClass} bind:value={groupName} disabled={busy} />
				</label>
				<label class="grid gap-1 text-xs text-[var(--color-ink-muted)]">
					Group endpoint token
					<input type="password" autocomplete="off" class={fieldClass} bind:value={groupToken}
						placeholder="Use the current bearer credential if left blank" disabled={busy} />
				</label>
			{/if}
		</div>
		<p class="text-xs text-[var(--color-ink-dim)]">Use a disposable fixture for tools that write.</p>
	{/if}
	{#if requiresToken && runnable && (draft || (cases.length && selectedRoute === 'direct'))}
		<label class="flex max-w-md flex-col gap-1 text-xs text-[var(--color-ink-muted)]">
			Direct endpoint token
			<input type="password" autocomplete="off" class={fieldClass} bind:value={token}
				placeholder="Use the current bearer credential if left blank" />
		</label>
	{/if}
	{#if draft}
		<form class="grid gap-2.5 rounded-md border border-[var(--color-line)] p-3 text-xs" onsubmit={save}>
			<p class="text-[var(--color-ink-dim)]">Use synthetic data. Running a case invokes the tool on <code>{route}</code>.</p>
			<div class="grid gap-2 sm:grid-cols-2">
				<label class="grid gap-1">Case name
					<input class={fieldClass} required maxlength="120" bind:value={draft.label} />
				</label>
				<label class="grid gap-1">Exact tool name
					<input class={fieldClass} required list={toolList} bind:value={draft.name} />
					<datalist id={toolList}>
						{#each toolNames as name}<option value={name}></option>{/each}
					</datalist>
				</label>
			</div>
			<label class="grid gap-1">Synthetic arguments (JSON)
				<textarea class={fieldClass + ' font-mono'} rows="3" required bind:value={draft.argumentsText}></textarea>
			</label>
			<label class="grid gap-1">Assertions (JSON Pointer and expected value)
				<textarea class={fieldClass + ' font-mono'} rows="3" required bind:value={draft.assertionsText}
					placeholder={'[{"pointer":"/structuredContent/result","equals":42}]'}></textarea>
			</label>
			{#if publication}
				<label><input type="checkbox" bind:checked={draft.required} /> Required for publication</label>
				{#if draft.required}
					<label class="grid gap-1">Required group (leave blank for direct)
						<input class={fieldClass} bind:value={draft.group} />
					</label>
				{/if}
			{/if}
			<label class="flex items-center gap-2">Deadline (seconds)
				<input type="number" min="1" max="300" step="any" required class={fieldClass + ' max-w-24'} bind:value={draft.timeout} />
			</label>
			<div class="flex gap-2">
				<button class={buttonClass} type="submit" disabled={busy || !runnable}>Save case</button>
				<button class={buttonClass} type="button" disabled={busy} onclick={() => (draft = null)}>Cancel</button>
			</div>
		</form>
	{/if}
	{#if cases.length}
		<ul class="divide-y divide-[var(--color-line)]">
			{#each cases as saved (saved.id)}
				<li class="grid gap-2 py-2 text-xs">
					<div class="flex flex-wrap items-start justify-between gap-2">
						<div class="min-w-0 break-all">
							<p class="font-semibold text-[var(--color-ink)]">{saved.label}</p>
							{#if saved.required_for_publication}<p>Required for publication · {saved.publication_group || 'Direct'}</p>{/if}
							<p class="font-mono text-[var(--color-ink-muted)]">{saved.tool_name} · {saved.route}</p>
							<p class="text-[var(--color-ink-dim)]" title={saved.contract_revision}>
								Contract revision {saved.contract_revision.slice(0, 12)}
							</p>
						</div>
						<div class="flex flex-wrap gap-1.5">
						<button type="button" class={buttonClass}
							disabled={busy || !runnable || group === '' || !!saved.pending_run_id}
								onclick={() => run(saved)}>Run case</button>
							<button type="button" class={buttonClass} disabled={busy || !!saved.pending_run_id}
								onclick={() => openDraft(saved)}>Edit case</button>
							<button type="button" class={buttonClass} disabled={busy || !!saved.pending_run_id}
								onclick={() => window.confirm(`Delete ${saved.label}?`) && act(() => deleteCase(serverId, saved.id))}>Delete</button>
						</div>
					</div>
				{#if contracts[saved.id]}
					<CaseContractNotice report={contracts[saved.id]} />
				{/if}
				{#if result?.id === saved.id}
						<p role="status" class="text-[var(--color-ink-muted)]">
							{result.run.status === 'unknown' ? 'Unknown outcome' : result.run.status === 'passed' ? 'Passed' : 'Failed'}
							{#if result.run.failure} · {result.run.failure}{/if}
							{#if result.run.pointer} · <code>{result.run.pointer}</code>{/if}
							{#if result.run.detail} · {result.run.detail}{/if}
						{#if result.run.target}
							<span class="mt-1 block break-all">
								<code>{result.run.target.route}</code> · Member {result.run.target.server_slug}
								· <code>{result.run.target.tool_name}</code>
							</span>
						{/if}
						</p>
					{/if}
					{#if saved.pending_run_id}
						{@const attempt = saved.pending_run_id}
						<div class="flex flex-wrap items-center gap-2">
							<p class="text-[var(--color-ink-muted)]">Check the target for changes before reconciling this run.</p>
							<button type="button" class={buttonClass} disabled={busy}
								onclick={() => window.confirm('Have you checked the target for changes from the prior run?') &&
									act(() => reconcileCase(serverId, saved.id, attempt))}>Mark reconciled</button>
						</div>
					{/if}
				</li>
			{/each}
		</ul>
	{/if}
</section>
