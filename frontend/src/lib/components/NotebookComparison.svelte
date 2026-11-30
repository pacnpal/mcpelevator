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
	const storageKey = $derived(prefix + scope);
	let deadline = 0;
	let id = $state('');
	let storageAvailable = $state(true);
	onMount(() => {
		try {
			// Drop retired bookmarks, including scopes no longer discoverable.
			for (let i = localStorage.length - 1; i >= 0; i--) {
				const key = localStorage.key(i);
				if (!key?.startsWith(prefix)) continue;
				const [until, savedId] = (localStorage.getItem(key) ?? '').split('.');
				const expires = Number(until);
				if (!Number.isSafeInteger(expires) || expires <= Date.now() || !/^[a-f0-9]{32}$/.test(savedId ?? '')) {
					localStorage.removeItem(key);
					if (key === storageKey) message = 'Saved comparison expired.';
				} else if (key === storageKey) {
					id = savedId;
					deadline = expires;
				}
			}
		} catch {
			storageAvailable = false;
		}
	});

	function forget() {
		try {
			if (localStorage.getItem(storageKey) === `${deadline}.${id}`) localStorage.removeItem(storageKey);
		} catch {
			storageAvailable = false;
		}
		id = '';
		result = null;
		message = '';
	}

	function unavailable() {
		forget();
		message = 'Saved comparison unavailable. Start a new comparison to continue.';
	}

	let busy = $state(false);
	let message = $state('');
	let result = $state<ToolCallResult | null>(null);
	const choices = $derived(result?.structured_content?.status === 'input_required' &&
		Array.isArray(result.structured_content.choices) ? result.structured_content.choices : []);

	async function call(action: 'start' | 'answer' | 'status', units?: string) {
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
				localStorage.setItem(storageKey, `${deadline}.${id}`);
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
			if (error instanceof ApiError && ([401, 403, 404, 410].includes(error.status) ||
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
