<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';

	const destinations = new Map(Object.entries({
		tokens: '/tokens', users: '/users', sso: '/sso', groups: '/groups',
		network: '/instance/network', auth: '/instance/server-auth', runtime: '/instance/runtime',
		plugins: '/instance/plugins', help: '/help', about: '/about'
	}));

	// Before Settings had tabs, bookmarks could point directly at these fields.
	function fragmentTab(hash: string) {
		if (hash === '#group-name') return 'groups';
		if (hash === '#user-name' || hash === '#user-role') return 'users';
		if (hash.startsWith('#help-')) return 'help';
		if (hash === '#plugins' || hash.startsWith('#plugin-')) return 'plugins';
		return 'tokens';
	}

	$effect(() => {
		// Fragments are available here on direct entry as well as in-app navigation.
		const url = page.url;
		const query = new URLSearchParams(url.search);
		const tab = query.get('tab') || fragmentTab(url.hash);
		query.delete('tab');
		const search = query.toString();
		void goto((destinations.get(tab) ?? '/tokens') + (search ? '?' + search : '') + url.hash,
			{ replace: true });
	});
</script>
