<script lang="ts">
	import { errorMessage, getAuthStatus, getSettings, listServers } from '#lib/api.js';
	import type { AuthUser, ServerSummary, SettingsInfo } from '#lib/types.js';
	import Plugins from '#lib/components/Plugins.svelte';
	import { page } from '$app/state';
	import SettingsAbout from '#lib/components/SettingsAbout.svelte';
	import SettingsHelp from '#lib/components/SettingsHelp.svelte';

	type LoadState = 'loading' | 'ready' | 'error';

	// ---- Load -----------------------------------------------------------------
	let loadState = $state<LoadState>('loading');
	let loadError = $state<string | null>(null);

	let settings = $state<SettingsInfo | null>(null);
	let servers = $state<ServerSummary[]>([]);
	let authUser = $state<AuthUser | null>(null);
	const isAdmin = $derived(authUser?.role !== 'member');
	// The instance's public base (the SCIM URL is `<base>/scim/v2`).
	const baseUrl = $derived(settings?.scim_base_url.replace(/\/scim\/v2\/?$/, '') ?? '');

	async function load() {
		loadState = 'loading';
		loadError = null;
		try {
			const auth = await getAuthStatus();
			authUser = auth.user;
			const [s, srv] = await Promise.all([getSettings(), listServers()]);
			settings = s;
			servers = srv;
			loadState = 'ready';
		} catch (err) {
			loadState = 'error';
			loadError = errorMessage(err);
		}
	}

	$effect(() => {
		load();
	});

	// ---- Sections -------------------------------------------------------------
	// Remaining instance settings and reference pages retain their existing deep links.
	type SettingsTab = 'plugins' | 'help' | 'about';
	// `divider` starts the nav's second block: reference pages rather than settings.
	const TABS: { id: SettingsTab; label: string; adminOnly: boolean; divider?: boolean }[] = [
		{ id: 'plugins', label: 'Plugins', adminOnly: true },
		{ id: 'help', label: 'Help', adminOnly: false, divider: true },
		{ id: 'about', label: 'About', adminOnly: false }
	];
	const visibleTabs = $derived(TABS.filter((t) => isAdmin || !t.adminOnly));
	const activeTab = $derived<SettingsTab>(
		visibleTabs.find((t) => t.id === page.url.searchParams.get('tab'))?.id ?? (isAdmin ? 'plugins' : 'help')
	);

	function tabHref(id: SettingsTab): string {
		return `/settings?tab=${id}`;
	}

	// The nav links keep focus and scroll (data-sveltekit-reset="false"), so a keyboard
	// user stays on the nav. On a phone the nav is a sideways-scrolling strip: keep the
	// open section's link in view, and bring the section's top back on screen when the
	// switch came from further down a long section.
	let sectionNav = $state<HTMLElement | null>(null);
	let sectionContent = $state<HTMLElement | null>(null);
	$effect(() => {
		void activeTab;
		sectionNav
			?.querySelector('[aria-current="page"]')
			?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
		const top = sectionContent?.getBoundingClientRect().top;
		// 72px clears the sticky site header.
		if (top !== undefined && top < 72) window.scrollTo({ top: window.scrollY + top - 72 });
	});
</script>

<svelte:head>
	<title>Settings — mcpelevator</title>
</svelte:head>

<section class="mx-auto flex w-full max-w-5xl flex-col gap-6">
	<!-- Heading -->
	<div>
		<h1 class="text-2xl font-semibold tracking-tight text-[var(--color-ink)]">Settings</h1>
		<p class="mt-1 text-sm text-[var(--color-ink-muted)]">
			{isAdmin ? 'Plugins, help and information about this instance.' : 'Help and information about this instance.'}
		</p>
	</div>

	{#if loadState === 'loading'}
		<div class="flex flex-col gap-4">
			{#each Array(2) as _, i (i)}
				<div
					class="h-40 animate-pulse rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)]"
				></div>
			{/each}
		</div>
	{:else if loadState === 'error'}
		<div
			class="flex flex-col items-center justify-center gap-4 rounded-[var(--radius-card)] border border-dashed border-[var(--color-line-strong)] px-6 py-16 text-center"
		>
			<p class="text-base font-semibold text-[var(--color-ink)]">Couldn't load settings</p>
			<p class="mx-auto max-w-sm text-sm text-[var(--color-ink-muted)]">{loadError}</p>
			<button
				type="button"
				onclick={load}
				class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-2 text-sm font-medium text-[var(--color-ink)] transition active:translate-y-px hover:border-[var(--color-line-strong)]"
			>
				Retry
			</button>
		</div>
	{:else if settings}
		<div class="flex flex-col gap-6 md:flex-row md:items-start md:gap-8">
			{#if visibleTabs.length > 1}
				<!-- Section nav: a scrolling strip on phones, a sticky sidebar from md up. Plain
				     links (?tab=…), so a section is linkable and survives a reload. -->
				<nav bind:this={sectionNav} aria-label="Settings sections" class="md:sticky md:top-20 md:w-48 md:shrink-0">
					<ul
						class="-mx-4 flex gap-1 overflow-x-auto px-4 pb-1 md:mx-0 md:flex-col md:overflow-visible md:px-0 md:pb-0"
					>
						{#each visibleTabs as t (t.id)}
							{@const current = activeTab === t.id}
							<li
					class="shrink-0"
					class:md:mt-3={t.divider}
					class:md:border-t={t.divider}
					class:md:pt-3={t.divider}
					class:md:border-[var(--color-line)]={t.divider}
				>
								<a
									href={tabHref(t.id)}
									data-sveltekit-reset="false"
									data-sveltekit-replacestate
									aria-current={current ? 'page' : undefined}
									class="flex items-center justify-between gap-3 rounded-lg px-3 py-2 text-sm whitespace-nowrap transition"
									style={current
										? 'background-color: var(--color-elevated); color: var(--color-ink); font-weight: 600;'
										: 'color: var(--color-ink-muted);'}
								>
									{t.label}
								</a>
							</li>
						{/each}
					</ul>
				</nav>
			{/if}
			<div bind:this={sectionContent} class="flex min-w-0 max-w-3xl flex-1 flex-col gap-5">
				{#if activeTab === 'plugins'}
					<Plugins />
				{:else if activeTab === 'help'}
					<div class="flex flex-col gap-1">
						<h2 class="text-lg font-semibold tracking-tight text-[var(--color-ink)]">Help</h2>
						<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
							Connecting a client, where common jobs live, and first steps when something breaks.
						</p>
					</div>
					<SettingsHelp
						{baseUrl}
						{isAdmin}
						controlSlug={servers.find((s) => s.runner === 'mcpelevator')?.slug ?? null}
					/>
				{:else if activeTab === 'about'}
					<div class="flex flex-col gap-1">
						<h2 class="text-lg font-semibold tracking-tight text-[var(--color-ink)]">About</h2>
						<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
							This build, this instance, and where the project lives.
						</p>
					</div>
					<SettingsAbout user={authUser} {baseUrl} serverCount={servers.length} />
				{/if}
			</div>
		</div>
	{/if}
</section>
