<script lang="ts">
	import { page } from '$app/state';

	let { admin, attention, groupCount, tokenCount, userCount, sso, onfollow }: {
		admin: boolean; attention?: number; groupCount?: number; tokenCount?: number; userCount?: number; sso: boolean; onfollow?: () => void
	} = $props();
	type Link = { label: string; href: string; admin?: boolean };
	const sections: { label: string; items: Link[] }[] = [
		{ label: 'Workloads', items: [
			{ label: 'Servers', href: '/' },
			{ label: 'Groups', href: '/groups', admin: true },
			{ label: 'Catalog', href: '/catalog' }
		] },
		{ label: 'Access', items: [
			{ label: 'Tokens', href: '/tokens' },
			{ label: 'Users', href: '/users', admin: true },
			{ label: 'Single sign-on', href: '/sso', admin: true }
		] },
		{ label: 'Observability', items: [
			{ label: 'Usage', href: '/usage' },
			{ label: 'Activity', href: '/usage#activity' }
		] },
		{ label: 'Instance', items: [
			{ label: 'Network', href: '/settings?tab=network', admin: true },
			{ label: 'Server auth', href: '/settings?tab=auth', admin: true },
			{ label: 'Runtime', href: '/settings?tab=runtime', admin: true },
			{ label: 'Plugins', href: '/settings?tab=plugins', admin: true }
		] }
	];
	const visible = $derived(sections.map(section => ({
		label: section.label, items: section.items.filter(link => admin || !link.admin)
	})).filter(section => section.items.length));
	const reference = [{ label: 'Help', href: '/settings?tab=help' }, { label: 'About', href: '/settings?tab=about' }];

	function active(href: string) {
		const { pathname, searchParams, hash } = page.url;
		if (pathname === '/settings') {
			const tab = '/settings?tab=' + searchParams.get('tab');
			const known = [...visible.flatMap(section => section.items), ...reference];
			return href === (known.some(link => link.href === tab) ? tab : '/tokens');
		}
		if (pathname === '/usage') return href === (hash === '#activity' ? '/usage#activity' : '/usage');
		if (pathname === '/settings/plugin-oauth') return href === '/settings?tab=plugins';
		if (pathname.startsWith('/catalog')) return href === '/catalog';
		if (pathname.startsWith('/server/') || pathname === '/add') return href === '/';
		return pathname === href;
	}
</script>

<nav aria-label="Main navigation" class="flex h-full flex-col gap-4 bg-surface p-4">
	{#snippet item(link: Link)}
		<a href={link.href} onclick={onfollow} aria-current={active(link.href) ? 'page' : undefined} class="shell-link">
			<span>{link.label}</span>
			{#if link.href === '/' && attention}
				<span class="text-xs text-state-unhealthy">{attention} {attention === 1 ? 'needs' : 'need'} attention</span>
			{:else if link.href === '/groups' && groupCount !== undefined}
				<span class="font-mono text-xs text-ink-dim tabular-nums">{groupCount}</span>
			{:else if link.href === '/tokens' && tokenCount !== undefined}
				<span class="font-mono text-xs text-ink-dim tabular-nums">{tokenCount}</span>
			{:else if link.href === '/users' && userCount !== undefined}
				<span class="font-mono text-xs text-ink-dim tabular-nums">{userCount}</span>
			{:else if link.href === '/sso'}
				<span class="text-xs text-ink-dim">SSO {sso ? 'On' : 'Off'}</span>
			{/if}
		</a>
	{/snippet}
	{#each visible as section (section.label)}
		<details open>
			<summary class="mb-1 cursor-pointer rounded-lg p-2 text-xs font-semibold text-ink-muted">{section.label}</summary>
			{#each section.items as link (link.href)}{@render item(link)}{/each}
		</details>
	{/each}
	<div class="mt-auto border-t border-line pt-3">
		{#each reference as link (link.href)}{@render item(link)}{/each}
	</div>
</nav>

<style>
	.shell-link {
		display: flex;
		align-items: center;
		justify-content: space-between;
		min-height: 2.25rem;
		padding: .35rem .75rem;
		border-radius: .5rem;
		color: var(--color-ink-muted);
		font-size: .875rem;
	}
	.shell-link:hover { background: var(--color-surface-2); color: var(--color-ink); }
	.shell-link[aria-current="page"] {
		background: color-mix(in srgb, var(--color-accent) 9%, var(--color-surface));
		color: var(--color-accent);
		font-weight: 600;
	}
</style>
