<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, callServerTool, errorMessage } from '#lib/api.js';
	import type { ToolCallResult } from '#lib/types.js';
	import ToolResult from './ToolResult.svelte';

	let { serverId, name, scope, runnable }: {
		serverId: string; name: string; scope: string; runnable: boolean;
	} = $props();

	const prefix = 'mcpe.comparison.';
	const lifetime = 24 * 60 * 60 * 1000;
	const scopePrefix = $derived(prefix + scope + '.');
	type Bookmark = { id: string; expires: number };
	let bookmarks = $state<Bookmark[]>([]);
	let id = $state('');
	let deadline = 0;
	let storageAvailable = $state(true);

	function select(bookmark?: Bookmark) {
		id = bookmark?.id ?? '';
		deadline = bookmark?.expires ?? 0;
		result = null;
		message = '';
	}

	function loadBookmarks() {
		try {
			const saved: Bookmark[] = [];
			for (let i = localStorage.length - 1; i >= 0; i--) {
				const key = localStorage.key(i);
				if (!key?.startsWith(prefix)) continue;
				const expires = Number(localStorage.getItem(key));
				const job = key.slice(key.lastIndexOf('.') + 1);
				if (!Number.isSafeInteger(expires) || expires <= Date.now() || !/^[a-f0-9]{32}$/.test(job)) {
					localStorage.removeItem(key);
					if (key.startsWith(scopePrefix)) message = 'Saved comparison expired.';
				} else if (key === scopePrefix + job) {
					saved.push({ id: job, expires });
				}
			}
			bookmarks = saved.sort((a, b) => a.expires - b.expires || a.id.localeCompare(b.id));
		} catch {
			storageAvailable = false;
		}
	}

	onMount(() => {
		loadBookmarks();
		if (bookmarks.length === 1) select(bookmarks[0]);
		function storageChanged(event: StorageEvent) {
			if (event.key === null || event.key.startsWith(scopePrefix)) loadBookmarks();
		}
		window.addEventListener('storage', storageChanged);
		return () => window.removeEventListener('storage', storageChanged);
	});

	function forget() {
		try {
			localStorage.removeItem(scopePrefix + id);
		} catch {
			storageAvailable = false;
		}
		select();
		loadBookmarks();
		if (bookmarks.length === 1) select(bookmarks[0]);
	}

	function unavailable() {
		forget();
		message = 'Saved comparison unavailable. Start a new comparison to continue.';
	}

	let busy = $state(false);
	let message = $state('');
	let result = $state<ToolCallResult | null>(null);
	const status = $derived(result?.structured_content?.status);
	const choices = $derived(status === 'input_required' &&
		Array.isArray(result?.structured_content?.choices) ? result.structured_content.choices : []);

	async function call(action: 'start' | 'answer' | 'status' | 'decline' | 'cancel', units?: string) {
		if (busy || !runnable) return;
		if (action !== 'start' && deadline <= Date.now()) {
			forget();
			message = 'Saved comparison expired.';
			return;
		}
		if (action === 'start') {
			deadline = Date.now() + lifetime;
			// getRandomValues also works on plain HTTP LAN dashboards.
			id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
				byte => byte.toString(16).padStart(2, '0')).join('');
			try {
				localStorage.setItem(scopePrefix + id, String(deadline));
				loadBookmarks();
			} catch {
				storageAvailable = false;
			}
		}
		busy = true;
		result = null;
		message = '';
		try {
			result = await callServerTool(serverId, name, {
				request_id: id, job_action: action, ...(units ? { units } : {})
			}, scope);
			if (result.is_error && result.content.some(block =>
				typeof block.text === 'string' && block.text.includes('Comparison job lost or unavailable'))) {
				unavailable();
			}
		} catch (error) {
			if (error instanceof ApiError && error.status === 401) {
				message = 'Sign in again to reopen your saved comparison.';
			} else if (error instanceof ApiError && ([403, 404, 410].includes(error.status) ||
				(error.status === 409 && errorMessage(error).includes('Saved comparison unavailable')))) {
				unavailable();
			} else {
				message = errorMessage(error);
			}
		} finally {
			busy = false;
		}
	}
</script>

<section aria-label="Notebook comparison" class="flex min-w-0 flex-col gap-2 text-xs">
	{#if bookmarks.length > 1 || (bookmarks.length && !id)}
		<select aria-label="Saved comparisons" value={id} disabled={busy}
			onchange={(event) => select(bookmarks.find(b => b.id === event.currentTarget.value))}>
			<option value="">Choose a saved comparison</option>
			{#each bookmarks as bookmark, i (bookmark.id)}
				<option value={bookmark.id}>Comparison {i + 1} · {new Date(bookmark.expires - lifetime).toLocaleString()}</option>
			{/each}
		</select>
	{/if}
	<div class="flex flex-wrap gap-2">
		{#if id}
			<button type="button" disabled={busy || !runnable} onclick={() => call('status')}>Reopen saved comparison</button>
			<button type="button" disabled={busy} onclick={forget}>Forget comparison</button>
		{:else}
			<button type="button" disabled={busy || !runnable} onclick={() => call('start')}>Start comparison</button>
		{/if}
		{#each ['ms', 's'] as units}
			{#if choices.includes(units)}
				<button type="button" disabled={busy || !runnable} onclick={() => call('answer', units)}>Answer in {units}</button>
			{/if}
		{/each}
		{#if status === 'input_required'}
			<button type="button" disabled={busy || !runnable} onclick={() => call('decline')}>Decline comparison</button>
		{/if}
		{#if status === 'input_required' || status === 'working'}
			<button type="button" disabled={busy || !runnable} onclick={() => call('cancel')}>Cancel comparison</button>
		{/if}
	</div>
	{#if !storageAvailable}<p role="status">Browser storage is unavailable. Keep this page open to return to the comparison.</p>{/if}
	{#if message}<p role="status">{message}</p>{/if}
	{#if result}
		{#key result}<ToolResult {serverId} {result} />{/key}
	{/if}
</section>

<style>
	button { border: 1px solid var(--color-line); border-radius: .375rem; padding: .6rem .8rem; }
	button:disabled { opacity: .5; }
</style>
