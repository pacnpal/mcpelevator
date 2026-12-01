<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';

	let { children } = $props();

	const destinations = new Map(Object.entries({
		groups: '/groups', tokens: '/tokens', users: '/users', sso: '/sso',
		network: '/instance/network', auth: '/instance/server-auth', runtime: '/instance/runtime'
	}));

	// Fragments are available on the client page URL, including on an in-app
	// navigation. SvelteKit's load URL deliberately excludes that information.
	const destination = $derived.by(() => {
		const url = page.url;
		if (url.pathname !== '/settings') return null;
		const tab = url.searchParams.get('tab') || 'tokens';
		const path = destinations.get(tab);
		if (!path) return null;
		const params = new URLSearchParams(url.search);
		params.delete('tab');
		const query = params.toString();
		return path + (query ? '?' + query : '') + url.hash;
	});

	$effect(() => {
		if (destination) void goto(destination, { replace: true });
	});
</script>

{#if !destination}
	{@render children()}
{/if}
