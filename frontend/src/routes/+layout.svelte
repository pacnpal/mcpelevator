<script lang="ts">
	import '../app.css';
	import { flushSync } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { SLOW_POLL_MS } from '#lib/startup.js';
	import CommandPalette from '#lib/components/CommandPalette.svelte';
	import ShellNavigation from '#lib/components/ShellNavigation.svelte';
	import type { AuthStatus, ShellSummary } from '#lib/types.js';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { errorMessage, getAuthStatus, logout as endSession, request } from '#lib/api.js';
	import { adoptSsoLanding, clearToken } from '#lib/auth.js';
	import { completeOauthPopup } from '#lib/oauthPopup.js';
	import favicon from '#lib/assets/favicon.svg';
	import HealthDot from '#lib/components/HealthDot.svelte';
	import { FirstClientProgress } from '#lib/firstClient.svelte.js';
	import { setConsole } from '#lib/consoleAuth.js';
	import { build } from '#lib/build.svelte.js';
	import UserMenu from '#lib/components/UserMenu.svelte';
	import Logo from '#lib/components/Logo.svelte';
	import Toast from '#lib/components/Toast.svelte';
	import { toast, dismissToast, flashToast } from '#lib/toast.svelte.js';

	let { children } = $props();
	let main: HTMLElement;

	function skipNavigation(event: MouseEvent) {
		if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
		// Keep the page's fragment and show its heading below the sticky header.
		event.preventDefault();
		main.focus({ preventScroll: true });
		window.scrollTo(0, 0);
	}

	// Before the auth guard's first status check: a successful SSO callback just
	// landed here, so a stored login token must not shadow the new Sign-in session.
	adoptSsoLanding();

	// The OAuth callback can bounce to any page (`/server/{id}?oauth=connected` on
	// success, `/?oauth=error` on failure), so the popup hand-off lives here in the
	// root layout: when this document is the sign-in popup, broadcast the result to
	// the opener tab and close. No-op for regular tabs.
	$effect(() => {
		void page.url.search;
		completeOauthPopup(page.url);
	});

	let auth = $state<AuthStatus | null>(null);
	let summary = $state<ShellSummary | null>(null);
	let summaryRevision = $state(0);
	const firstClient = new FirstClientProgress(() => auth?.user?.role === 'admin' ? summary?.first_client_setup : undefined);
	const setupProgress = $derived(firstClient.progress);
	const homeViewer = $derived(auth?.user ? JSON.stringify([auth.user.id, auth.user.role]) : null);
	const pendingServerActions = $derived(homeViewer ? new SvelteSet<string>() : undefined);
	setConsole({
		get pendingServerActions() { return pendingServerActions; },
		firstClient,
		readUser: () => auth?.user ?? null,
		readControlPlaneEnforced: () => auth?.enforced,
		refreshSummary: () => { summaryRevision += 1; }
	});
	const loggedIn = $derived(auth?.authenticated ?? false);
	const inConsole = $derived(page.url.pathname !== '/login');
	let userMenu: UserMenu;
	let drawer = $state<HTMLDialogElement>();
	let drawerOpen = $state(false);
	function openDrawer() {
		flushSync(() => { drawerOpen = true; });
		drawer?.showModal();
	}

	$effect(() => {
		void summaryRevision;
		const { pathname, search } = page.url;
		if (pathname === '/login') {
			auth = null;
			summary = null;
			return;
		}
		let cancelled = false;
		let timer: ReturnType<typeof setTimeout>;
		async function refresh() {
			try {
				const status = await getAuthStatus().catch(() => null);
				if (cancelled) return;
				if (auth?.user?.id !== status?.user?.id || auth?.user?.role !== status?.user?.role) {
					summary = null;
				}
				auth = status;
				if (!status) {
					summary = null;
				} else if (status.enforced && !status.authenticated) {
					summary = null;
					void goto('/login?next=' + encodeURIComponent(pathname + search));
					return;
				} else if (status.user) {
					const result = await request<ShellSummary>('/shell/summary');
					if (!cancelled) summary = result;
				} else {
					summary = null;
				}
			} catch {
				if (!cancelled) summary = null;
			}
			if (!cancelled) timer = setTimeout(refresh, SLOW_POLL_MS);
		}
		void refresh();
		return () => {
			cancelled = true;
			clearTimeout(timer);
		};
	});

	let instanceMenu: HTMLDetailsElement;
	let instanceUrl = $state('');
	function switchInstance(event: SubmitEvent) {
		event.preventDefault();
		const url = new URL(instanceUrl);
		if (url.protocol === 'http:' || url.protocol === 'https:') window.location.assign(url.origin);
	}

	function reserveStickyHeader(height: number) {
		const viewport = document.documentElement;
		const previous = parseFloat(viewport.style.scrollPaddingTop) || 0;
		viewport.style.scrollPaddingTop = `${height}px`;
		// Posture can wrap after the router has already aligned an async fragment.
		const target = document.getElementById(location.hash.slice(1));
		if (height > previous && target && Math.abs(target.getBoundingClientRect().top - previous) <= 1) {
			target.scrollIntoView();
		}
	}

	async function logout() {
		clearToken();
		try {
			// Ends a Sign-in session, if this browser holds one, then leaves for the
			// provider's logout page or /login.
			await endSession();
		} catch (err) {
			// The session may still be live: stay put, with "Log out" there to retry.
			flashToast(`Log out failed: ${errorMessage(err)}. Try again.`);
			return;
		}
		auth = null;
		summary = null;
	}
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
	<title>mcpelevator</title>
</svelte:head>

<svelte:window
	onstorage={event => firstClient.onstorage(event)}
	onkeydown={(event) => {
		if (event.key === 'Escape' && instanceMenu?.open) {
			instanceMenu.open = false;
			instanceMenu.querySelector('summary')?.focus();
		}
	}}
	onpointerdown={(event) => {
		if (instanceMenu?.open && !instanceMenu.contains(event.target as Node)) instanceMenu.open = false;
	}}
/>

<div class="flex min-h-[100dvh] flex-col">
	<a href="#main-content" onclick={skipNavigation} class="fixed left-2 top-2 z-50 rounded-lg bg-surface px-3 py-2 text-sm font-semibold text-ink not-focus:sr-only">
		Skip to main content
	</a>
	<header bind:offsetHeight={null, reserveStickyHeader} class="sticky top-0 z-40 flex min-h-14 flex-wrap items-center gap-2 border-b border-line bg-top-bar px-3 py-2 sm:gap-3 sm:px-5">
		{#if auth?.user}
			<button class="nav-item top-bar-control size-9 md:hidden" aria-label="Open navigation" onclick={openDrawer}>
				<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
			</button>
		{/if}
		<a href="/" class="top-bar-control shrink-0 rounded-lg" aria-label="mcpelevator home"><Logo compact /></a>
		<details bind:this={instanceMenu} class="relative">
			<summary class="nav-item top-bar-control max-w-44 cursor-pointer gap-1.5 px-2.5" aria-label="Switch instance">
				<span class="max-w-28 truncate">{page.url.hostname}</span>
				{#if build.version}<span class="hidden font-mono text-xs lg:inline">v{build.version}</span>{/if}
				<span aria-hidden="true">▾</span>
			</summary>
			<div class="absolute left-0 mt-2 w-56 rounded-card border border-line bg-surface p-3 text-sm text-ink">
				<strong>Current instance</strong>
				<p class="break-all font-mono text-xs">{page.url.origin}</p>
				{#if build.version}<p class="text-xs text-ink-muted">Version {build.version}</p>{/if}
				<HealthDot onhealth={(health) => (build.version = health.version)} />
				<form class="mt-3 grid gap-2 border-t border-line pt-3" onsubmit={switchInstance}>
					<label class="grid gap-1">Open another instance
						<input type="url" required pattern="https?://.+" placeholder="https://instance.example" bind:value={instanceUrl} class="min-w-0 rounded-lg border border-line bg-surface-2 p-2" />
					</label>
					<button class="rounded-lg border border-line py-1">Open instance</button>
				</form>
			</div>
		</details>
		<div class="ml-auto flex items-center gap-2">
			{#if auth?.user}
				{#key homeViewer}<CommandPalette admin={auth.user.role === 'admin'} ontheme={() => userMenu.openTheme()} />{/key}
				<a href="/help" class="nav-item top-bar-control px-2.5" aria-label="Help">Help</a>
			{/if}
			<UserMenu bind:this={userMenu} {loggedIn} {logout} />
		</div>
		{#if inConsole}
			<div aria-label="Authentication posture" role="status" class="posture">
				{#if auth}
					<span>Control-plane auth {auth.enforced ? 'enforced' : 'off'}</span>
					{#if summary}
						<span class:warning={summary.off_host_allowed && summary.no_auth > 0}>
							{#if !summary.off_host_allowed}
								No off-host access configured for direct server URLs
							{:else if summary.no_auth}
								{auth.user?.role === 'member' ? 'Your enabled direct URLs' : 'Enabled direct URLs'} off-host · {summary.no_auth} {summary.no_auth === 1 ? 'server' : 'servers'} without auth
							{:else}
								No {auth.user?.role === 'member' ? 'owned ' : ''}direct servers without auth off-host
							{/if}
						</span>
					{:else}
						<span>Direct server exposure unavailable</span>
					{/if}
				{:else}
					<span>Authentication posture unavailable</span>
				{/if}
			</div>
		{/if}
	</header>

	<div class="flex flex-1">
		{#if auth?.user}
			<aside class="hidden w-64 shrink-0 border-r border-line bg-surface md:block">
				<ShellNavigation {setupProgress} admin={auth.user.role === 'admin'} attention={summary?.attention} groupCount={summary?.group_count} tokenCount={summary?.token_count} userCount={summary?.user_count} sso={Boolean(auth.sso?.enabled)} />
			</aside>
			<dialog bind:this={drawer} onclose={() => (drawerOpen = false)} aria-label="Navigation" class="shell-drawer">
				{#if drawerOpen}
				<button type="button" class="m-3 rounded-lg border border-line px-3 py-1.5" onclick={() => drawer?.close()}>Close navigation</button>
				<ShellNavigation {setupProgress} admin={auth.user.role === 'admin'} attention={summary?.attention} groupCount={summary?.group_count} tokenCount={summary?.token_count} userCount={summary?.user_count} sso={Boolean(auth.sso?.enabled)} onfollow={() => drawer?.close()} />
				{/if}
			</dialog>
		{/if}
		<main bind:this={main} id="main-content" tabindex="-1" class="mx-auto w-full min-w-0 max-w-6xl flex-1 px-4 py-6 sm:px-6 sm:py-10">
			{#if page.url.pathname === '/'}
				{#if homeViewer}
					{#key homeViewer}{@render children()}{/key}
				{:else}
					<p role="status" class="text-sm text-ink-muted">Waiting for account information…</p>
				{/if}
			{:else}
				{@render children()}
			{/if}
		</main>
	</div>

	<footer class="border-t border-[var(--color-line)]">
		<div class="mx-auto flex w-full max-w-6xl items-center justify-center gap-2 px-4 py-5 sm:px-6">
			<a
				href="https://github.com/pacnpal/mcpelevator"
				target="_blank"
				rel="noopener noreferrer"
				aria-label="mcpelevator on GitHub"
				class="inline-flex items-center gap-2 rounded-lg text-sm text-[var(--color-ink-muted)] outline-offset-4 transition hover:text-[var(--color-ink)]"
			>
				<svg class="size-5" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
					<path
						d="M8 0C3.58 0 0 3.58 0 8a8 8 0 0 0 5.47 7.59c.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82a7.6 7.6 0 0 1 2-.27c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8 8 0 0 0 16 8c0-4.42-3.58-8-8-8Z"
					/>
				</svg>
				<span>GitHub</span>
			</a>
			{#if build.version}
				<span class="text-sm text-[var(--color-ink-muted)]" aria-hidden="true">·</span>
				<span class="text-sm text-[var(--color-ink-muted)]">v{build.version}</span>
			{/if}
		</div>
	</footer>
</div>

{#if toast.current}
	<div
		class="pointer-events-none fixed inset-x-0 bottom-0 z-50 flex justify-center px-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:justify-end sm:px-6"
	>
		<div class="w-full max-w-sm">
			<Toast message={toast.current.message} tone={toast.current.tone} onclose={dismissToast} />
		</div>
	</div>
{/if}

<style>
	.posture {
		display: flex;
		flex-wrap: wrap;
		gap: .15rem .65rem;
		width: fit-content;
		max-width: 100%;
		border: 1px solid color-mix(in srgb, var(--color-on-bar) 30%, transparent);
		border-radius: .5rem;
		padding: .2rem .5rem;
		color: var(--color-on-bar);
		font-size: .75rem;
	}
	.posture .warning { color: var(--color-bar-warning); }
	.shell-drawer {
		inset: 0 auto 0 0;
		margin: 0;
		width: min(18rem, 90vw);
		max-height: 100dvh;
		height: 100dvh;
		overflow-y: auto;
		background: var(--color-surface);
		color: var(--color-ink);
		border-right: 1px solid var(--color-line);
	}
	.shell-drawer::backdrop { background: var(--color-scrim); }
	@media (min-width: 72rem) {
		.posture { order: 0; width: auto; max-width: 40rem; }
		header > div.ml-auto { order: 1; }
	}
</style>
