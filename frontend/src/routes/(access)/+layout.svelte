<script lang="ts">
	import { page } from '$app/state';
	import { getConsoleUser } from '#lib/consoleAuth.js';

	let { children } = $props();
	const readUser = getConsoleUser();
	const user = $derived(readUser?.());
</script>

{#if !user}
	<p role="status" class="text-sm text-ink-muted">Loading access…</p>
{:else if page.url.pathname.replace(/\/$/, '') !== '/tokens' && user.role !== 'admin'}
	<h1 class="text-2xl font-semibold text-ink">Administrator access required</h1>
	<a class="text-accent underline" href="/tokens">Go to your tokens</a>
{:else}
	{#key JSON.stringify([user.id, user.role])}{@render children()}{/key}
{/if}
