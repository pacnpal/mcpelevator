<script lang="ts">
	import {
		errorMessage,
		getAuthStatus,
		getSettings,
		listServers,
		updateSettings,
	} from '#lib/api.js';
	import type {
		AuthProvider,
		AuthUser,
		BindMode,
		ControlPlaneAuth,
		ServerSummary,
		SettingsInfo,
		UpstreamOauthClientMode,
	} from '#lib/types.js';
	import { isLoopbackHost, isPrivateIpHost, normalizeHost } from '#lib/host.js';
	import Plugins from '#lib/components/Plugins.svelte';
	import { flashToast } from '#lib/toast.svelte.js';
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
	// Whether THIS browser holds a working control token (not just whether one exists
	// in the backend). That's what decides if enabling enforcement would lock us out.
	let hasUsableAdminCredential = $state(false);

	async function load() {
		loadState = 'loading';
		loadError = null;
		try {
			const auth = await getAuthStatus();
			authUser = auth.user;
			const [s, srv] = await Promise.all([getSettings(), listServers()]);
			settings = s;
			oauthConfigUrl = s.oauth_config_url;
			oauthAudience = s.oauth_audience;
			oauthAllowedSubjects = s.oauth_allowed_subjects.join(', ');
			oauthScopes = s.oauth_scopes.join(', ');
			oauthAcceptBearer = s.oauth_accept_bearer;
			oauthOwnerOnly = s.oauth_member_access === 'owner_only';
			idleTimeoutText = String(s.idle_timeout_s);
			usageRetentionText = String(s.usage_retention_days);
			servers = srv;
			hasUsableAdminCredential = auth.authenticated;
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
	type SettingsTab =
		| 'network'
		| 'auth'
		| 'runtime'
		| 'plugins'
		| 'help'
		| 'about';
	// `divider` starts the nav's second block: reference pages rather than settings.
	const TABS: { id: SettingsTab; label: string; adminOnly: boolean; divider?: boolean }[] = [
		{ id: 'network', label: 'Network', adminOnly: true },
		{ id: 'auth', label: 'Server auth', adminOnly: true },
		{ id: 'runtime', label: 'Runtime', adminOnly: true },
		{ id: 'plugins', label: 'Plugins', adminOnly: true },
		{ id: 'help', label: 'Help', adminOnly: false, divider: true },
		{ id: 'about', label: 'About', adminOnly: false }
	];
	const visibleTabs = $derived(TABS.filter((t) => isAdmin || !t.adminOnly));
	const activeTab = $derived<SettingsTab>(
		visibleTabs.find((t) => t.id === page.url.searchParams.get('tab'))?.id ?? (isAdmin ? 'network' : 'help')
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

	// ---- Security settings ----------------------------------------------------

	const AUTH_CHOICES: { value: AuthProvider; label: string }[] = [
		{ value: 'none', label: 'none' },
		{ value: 'bearer', label: 'bearer' },
		{ value: 'oauth', label: 'oauth' }
	];
	const BIND_CHOICES: { value: BindMode; label: string; hint: string }[] = [
		{ value: 'local', label: 'local', hint: 'Loopback only' },
		{ value: 'expose', label: 'expose', hint: 'Reachable off-host' }
	];
	const CONTROL_AUTH_CHOICES: { value: ControlPlaneAuth; label: string; hint: string }[] = [
		{ value: 'auto', label: 'auto', hint: 'Required when exposed' },
		{ value: 'always', label: 'always', hint: 'Required even on loopback' }
	];
	const UPSTREAM_OAUTH_CLIENT_CHOICES: {
		value: UpstreamOauthClientMode;
		label: string;
		hint: string;
	}[] = [
		{ value: 'auto', label: 'auto', hint: 'Probe, fall back to DCR' },
		{ value: 'cimd', label: 'CIMD', hint: 'Always offer the URL client id' },
		{ value: 'dcr', label: 'DCR', hint: 'Always register a client' }
	];

	// Persist a settings patch (save-on-change), optimistically applying it and
	// rolling back on failure so the controls never drift from the backend.
	let savingField = $state<keyof SettingsInfo | null>(null);
	const savingOauth = $derived(savingField === 'oauth_config_url');
	let oauthConfigUrl = $state('');
	let oauthAudience = $state('');
	let oauthAllowedSubjects = $state('');
	let oauthScopes = $state('');
	let oauthAcceptBearer = $state(false);
	let oauthOwnerOnly = $state(false);

	function splitCommaList(value: string): string[] {
		return value
			.split(',')
			.map((item) => item.trim())
			.filter(Boolean);
	}

	async function saveOauthSettings(e: SubmitEvent) {
		e.preventDefault();
		if (!settings || savingField) return;
		savingField = 'oauth_config_url';
		try {
			settings = await updateSettings({
				oauth_config_url: oauthConfigUrl.trim(),
				oauth_audience: oauthAudience.trim(),
				oauth_allowed_subjects: splitCommaList(oauthAllowedSubjects),
				oauth_scopes: splitCommaList(oauthScopes),
				oauth_accept_bearer: oauthAcceptBearer,
				oauth_member_access: oauthOwnerOnly ? 'owner_only' : 'additive'
			});
			oauthConfigUrl = settings.oauth_config_url;
			oauthAudience = settings.oauth_audience;
			oauthAllowedSubjects = settings.oauth_allowed_subjects.join(', ');
			oauthScopes = settings.oauth_scopes.join(', ');
			oauthAcceptBearer = settings.oauth_accept_bearer;
			oauthOwnerOnly = settings.oauth_member_access === 'owner_only';
			flashToast('OAuth settings saved', 'info');
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			savingField = null;
		}
	}

	async function patchSettings(patch: Partial<SettingsInfo>, field: keyof SettingsInfo) {
		// Serialize saves: PATCH returns the full settings object, so an overlapping
		// save could clobber a newer field. Allow one in-flight save at a time.
		if (!settings || savingField) return;
		const previous = settings;
		settings = { ...settings, ...patch };
		savingField = field;
		try {
			settings = await updateSettings(patch);
		} catch (err) {
			settings = previous; // roll back
			flashToast(errorMessage(err));
		} finally {
			savingField = null;
		}
	}

	// ---- Self-lockout guard rails ---------------------------------------------
	// The control plane enforces a Host/Origin allowlist on EVERY request: loopback
	// (localhost/127.0.0.1/::1) always passes; a non-loopback host passes only in
	// `expose` mode while it's in `allowed_hosts`. So if this tab was reached via a
	// non-loopback host, two actions would 403 our own /api calls and brick the UI:
	// removing that host from the allowlist, or switching to `local` (which ignores
	// the allowlist entirely). Loopback always recovers, so we confirm — not block.
	// Browser-only SPA (ssr/prerender disabled), so `window` is defined in practice.
	// The `typeof window` guards keep this module import-safe in a non-browser context
	// too (a node test runner, or if SSR is ever turned on). When absent, browserHost
	// is empty so `onLoopback` is false — the fail-safe direction (guards armed).
	const browserHost =
		typeof window !== 'undefined' ? normalizeHost(window.location.hostname) : '';
	const onLoopback = isLoopbackHost(browserHost);
	// Reached through a private-IP literal (e.g. 192.168.1.50) but not loopback: this
	// tab relies on `allow_private_lan`, so turning it off would 403 our own /api.
	const onPrivateLan = !onLoopback && isPrivateIpHost(browserHost);
	const loopbackUrl =
		typeof window !== 'undefined'
			? `${window.location.protocol}//localhost${window.location.port ? `:${window.location.port}` : ''}`
			: '';

	let confirmBindLocal = $state(false);
	let confirmRemoveHost = $state<string | null>(null);
	let confirmDisableLan = $state(false);

	// The bind-mode radios are controlled by `settings.bind_mode`. When we intercept a
	// selection to confirm (without patching), Svelte won't re-assert the radios'
	// `checked` — the value it would write is unchanged — so the just-selected option
	// stays visually checked. Snap them back to the real value imperatively (covers
	// mouse and keyboard, both of which fire the change handler).
	function resetBindRadios() {
		if (!settings) return;
		for (const el of document.querySelectorAll<HTMLInputElement>('input[name="bind-mode"]')) {
			el.checked = el.value === settings.bind_mode;
		}
	}

	function setDefaultAuth(value: AuthProvider) {
		if (!settings || settings.default_auth_provider === value) return;
		patchSettings({ default_auth_provider: value }, 'default_auth_provider');
	}

	function setBindMode(value: BindMode) {
		if (!settings || settings.bind_mode === value) return;
		if (value === 'expose' && !hasUsableAdminCredential) {
			flashToast('Generate an admin token before exposing the control plane.');
			resetBindRadios();
			return;
		}
		// Switching to `local` from a non-loopback host locks this tab out (local
		// allows loopback only). Hold the change behind an explicit confirm.
		if (value === 'local' && !onLoopback) {
			confirmBindLocal = true;
			resetBindRadios(); // keep `expose` shown while the confirm is open
			return;
		}
		patchSettings({ bind_mode: value }, 'bind_mode');
	}

	function setControlPlaneAuth(value: ControlPlaneAuth) {
		if (!settings || settings.control_plane_auth === value) return;
		if (value === 'always' && !hasUsableAdminCredential) {
			flashToast('Generate an admin token before requiring control-plane auth.');
			return;
		}
		patchSettings({ control_plane_auth: value }, 'control_plane_auth');
	}

	function setUpstreamOauthClientMode(value: UpstreamOauthClientMode) {
		if (!settings || settings.upstream_oauth_client_mode === value) return;
		patchSettings({ upstream_oauth_client_mode: value }, 'upstream_oauth_client_mode');
	}

	function confirmSwitchToLocal() {
		confirmBindLocal = false;
		patchSettings({ bind_mode: 'local' }, 'bind_mode');
	}

	function cancelSwitchToLocal() {
		confirmBindLocal = false;
		resetBindRadios();
	}

	// allow_private_lan: opening to LAN devices makes the box reachable off-host, so
	// (under `auto`) it turns control-plane auth on — hence the admin-token gate when
	// enabling, mirroring `expose`. Turning it OFF while this tab is reached through a
	// private IP would lock the tab out, so confirm that direction.
	// A checkbox flips its own `checked` on click; when we intercept without patching,
	// Svelte won't re-assert it (the bound state is unchanged), so snap `el` back to the
	// real value imperatively — same idea as resetBindRadios() for the radios.
	function setAllowPrivateLan(value: boolean, el: HTMLInputElement) {
		if (!settings || settings.allow_private_lan === value) return;
		if (value && !hasUsableAdminCredential) {
			flashToast('Generate an admin token before opening the control plane to the LAN.');
			el.checked = settings.allow_private_lan;
			return;
		}
		if (!value && onPrivateLan) {
			confirmDisableLan = true;
			el.checked = settings.allow_private_lan; // keep it shown on while the confirm is open
			return;
		}
		patchSettings({ allow_private_lan: value }, 'allow_private_lan');
	}

	function confirmDisablePrivateLan() {
		confirmDisableLan = false;
		patchSettings({ allow_private_lan: false }, 'allow_private_lan');
	}

	// docker_runner: root-equivalent — enabling it lets servers run arbitrary Docker
	// images on the mounted daemon. Confirm before turning ON; turning off is always safe.
	let confirmEnableDocker = $state(false);

	function setDockerRunner(value: boolean, el: HTMLInputElement) {
		if (!settings || settings.docker_runner === value) return;
		if (value) {
			confirmEnableDocker = true;
			el.checked = settings.docker_runner; // keep it off until confirmed
			return;
		}
		patchSettings({ docker_runner: false }, 'docker_runner');
	}

	function confirmEnableDockerRunner() {
		confirmEnableDocker = false;
		patchSettings({ docker_runner: true }, 'docker_runner');
	}

	// ---- Idle shutdown (wake-on-request) ----------------------------------------
	// Global default for servers whose own idle timeout is unset. 0 = off (today's
	// always-running behavior). Edited as text, validated as a whole number.
	let idleTimeoutText = $state('0');
	const idleTimeoutValid = $derived(/^\d+$/.test(idleTimeoutText.trim()));
	const idleTimeoutDirty = $derived(
		settings !== null &&
			idleTimeoutValid &&
			Number(idleTimeoutText.trim()) !== settings.idle_timeout_s
	);

	async function saveIdleTimeout(e: SubmitEvent) {
		e.preventDefault();
		if (!settings || !idleTimeoutValid || savingField) return;
		await patchSettings({ idle_timeout_s: Number(idleTimeoutText.trim()) }, 'idle_timeout_s');
		if (settings) idleTimeoutText = String(settings.idle_timeout_s);
	}

	// ---- Usage retention ---------------------------------------------------------
	// How far back per-server / per-tool call counters are kept. 0 keeps them forever;
	// a usage view never reaches further back than this. Same text-then-validate shape
	// as the idle timeout above.
	let usageRetentionText = $state('30');
	const usageRetentionValid = $derived(/^\d+$/.test(usageRetentionText.trim()));
	const usageRetentionDirty = $derived(
		settings !== null &&
			usageRetentionValid &&
			Number(usageRetentionText.trim()) !== settings.usage_retention_days
	);

	/** Persist the retention window, then resync the field from the settings the
	 * server returned. The backend REJECTS an out-of-range value rather than
	 * clamping it, so on a rejected save this snaps the input back to the setting
	 * still in force instead of leaving a number that was never accepted. */
	async function saveUsageRetention(e: SubmitEvent) {
		e.preventDefault();
		if (!settings || !usageRetentionValid || savingField) return;
		await patchSettings(
			{ usage_retention_days: Number(usageRetentionText.trim()) },
			'usage_retention_days'
		);
		if (settings) usageRetentionText = String(settings.usage_retention_days);
	}

	// ---- Allowed hosts editor -------------------------------------------------
	let newHost = $state('');

	function addHost(e: SubmitEvent) {
		e.preventDefault();
		if (!settings) return;
		let host = newHost.trim();
		if (!host) return;
		// If a full URL is pasted, keep just the hostname — the backend compares
		// hostnames only, so a scheme/port would never match the allowlist.
		if (host.includes('://')) {
			try {
				host = new URL(host).hostname;
			} catch {
				// not a parseable URL — fall through with the raw input
			}
		}
		if (settings.allowed_hosts.includes(host)) {
			newHost = '';
			flashToast(`${host} is already allowed`, 'info');
			return;
		}
		const next = [...settings.allowed_hosts, host];
		newHost = '';
		patchSettings({ allowed_hosts: next }, 'allowed_hosts');
	}

	function performRemoveHost(host: string) {
		if (!settings) return;
		const next = settings.allowed_hosts.filter((h) => h !== host);
		patchSettings({ allowed_hosts: next }, 'allowed_hosts');
	}

	function removeHost(host: string) {
		if (!settings) return;
		// Removing the host this tab is reached through locks the UI out. Confirm
		// first; any other host removes immediately.
		if (!onLoopback && normalizeHost(host) === browserHost) {
			confirmRemoveHost = host;
			return;
		}
		performRemoveHost(host);
	}

	function confirmRemoveCurrentHost() {
		const host = confirmRemoveHost;
		confirmRemoveHost = null;
		if (host !== null) performRemoveHost(host);
	}
</script>

<svelte:head>
	<title>Settings — mcpelevator</title>
</svelte:head>

<section class="mx-auto flex w-full max-w-5xl flex-col gap-6">
	<!-- Heading -->
	<div>
		<h1 class="text-2xl font-semibold tracking-tight text-[var(--color-ink)]">Settings</h1>
		<p class="mt-1 text-sm text-[var(--color-ink-muted)]">
			{isAdmin ? 'Network, server auth, runtime and plugins for this instance.' : 'Help and information about this instance.'}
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
				{#if activeTab === 'network'}
					<div class="flex flex-col gap-1">
						<h2 class="text-lg font-semibold tracking-tight text-[var(--color-ink)]">Network</h2>
						<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
							Where this instance can be reached from, and what it takes to use the control plane.
						</p>
					</div>
					<div class="flex flex-col divide-y divide-[var(--color-line)] rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)]">
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Bind mode</legend>
								<div class="grid gap-2 sm:grid-cols-2">
									{#each BIND_CHOICES as choice (choice.value)}
										{@const locked = choice.value === 'expose' && !hasUsableAdminCredential}
										<label
											class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
											class:cursor-not-allowed={locked}
											class:opacity-60={locked}
											style={settings.bind_mode === choice.value
												? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
												: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
										>
											<span class="flex items-center gap-2">
												<input
													type="radio"
													name="bind-mode"
													value={choice.value}
													checked={settings.bind_mode === choice.value}
													onchange={() => setBindMode(choice.value)}
													disabled={savingField !== null}
													class="sr-only"
												/>
												<span
													class="font-mono text-sm font-semibold"
													style={settings.bind_mode === choice.value
														? 'color: var(--color-accent);'
														: 'color: var(--color-ink);'}
												>
													{choice.label}
												</span>
											</span>
											<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
												{choice.hint}
											</span>
										</label>
									{/each}
								</div>
								{#if confirmBindLocal}
									<div
										role="alert"
										class="flex flex-col gap-2.5 rounded-lg border p-3"
										style="border-color: color-mix(in oklab, var(--color-state-starting) 45%, transparent); background-color: color-mix(in oklab, var(--color-state-starting) 8%, transparent);"
									>
										<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-muted)]">
											This will lock this browser
											(<code class="font-mono text-[var(--color-ink)]">{browserHost}</code>)
											out of the control plane — <code class="font-mono">local</code> allows loopback
											only. Open
											<a
												class="font-mono text-[var(--color-accent)] underline"
												href={loopbackUrl}
												target="_blank"
												rel="noopener noreferrer">{loopbackUrl}</a
											>
											first, then switch.
										</p>
										<div class="flex items-center gap-1.5">
											<button
												type="button"
												onclick={confirmSwitchToLocal}
												disabled={savingField !== null}
												class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
												style="background-color: var(--color-state-failed);"
											>
												Switch to local anyway
											</button>
											<button
												type="button"
												onclick={cancelSwitchToLocal}
												class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
											>
												Cancel
											</button>
										</div>
									</div>
								{/if}
								<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">
									Host/Origin is always checked (DNS-rebinding defense): loopback is always
									allowed; <code class="font-mono">expose</code> also allows the hosts below.
								</p>
							</fieldset>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Local network access</legend>
								<label
									class="flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
									class:cursor-not-allowed={!settings.allow_private_lan && !hasUsableAdminCredential}
									class:opacity-60={!settings.allow_private_lan && !hasUsableAdminCredential}
									style={settings.allow_private_lan
										? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
										: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
								>
									<input
										type="checkbox"
										checked={settings.allow_private_lan}
										onchange={(e) => setAllowPrivateLan(e.currentTarget.checked, e.currentTarget)}
										disabled={savingField !== null}
										class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
									/>
									<span class="flex flex-col gap-0.5">
										<span class="text-sm font-medium text-[var(--color-ink)]">
											Allow access from devices on your local network
										</span>
										<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
											Reach this box at its private IP (e.g.
											<code class="font-mono">http://192.168.1.50:8080</code>) from other LAN devices —
											no per-host allowlisting. Private-IP literals only, from a private-network peer,
											so it stays DNS-rebinding-safe. Counts as exposed, so an admin token is required
											for <code class="font-mono">/api</code>.
										</span>
									</span>
								</label>
								{#if confirmDisableLan}
									<div
										role="alert"
										class="flex flex-col gap-2.5 rounded-lg border p-3"
										style="border-color: color-mix(in oklab, var(--color-state-starting) 45%, transparent); background-color: color-mix(in oklab, var(--color-state-starting) 8%, transparent);"
									>
										<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-muted)]">
											This will lock this browser
											(<code class="font-mono text-[var(--color-ink)]">{browserHost}</code>)
											out of the control plane — you're connected through a private IP. Open
											<a
												class="font-mono text-[var(--color-accent)] underline"
												href={loopbackUrl}
												target="_blank"
												rel="noopener noreferrer">{loopbackUrl}</a
											>
											first, then turn it off.
										</p>
										<div class="flex items-center gap-1.5">
											<button
												type="button"
												onclick={confirmDisablePrivateLan}
												disabled={savingField !== null}
												class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
												style="background-color: var(--color-state-failed);"
											>
												Turn off anyway
											</button>
											<button
												type="button"
												onclick={() => (confirmDisableLan = false)}
												class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
											>
												Cancel
											</button>
										</div>
									</div>
								{/if}
							</fieldset>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Control-plane auth</legend>
								<div class="grid gap-2 sm:grid-cols-2">
									{#each CONTROL_AUTH_CHOICES as choice (choice.value)}
										{@const locked = choice.value === 'always' && !hasUsableAdminCredential}
										<label
											class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
											class:cursor-not-allowed={locked}
											class:opacity-60={locked}
											style={settings.control_plane_auth === choice.value
												? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
												: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
										>
											<span class="flex items-center gap-2">
												<input
													type="radio"
													name="control-plane-auth"
													value={choice.value}
													checked={settings.control_plane_auth === choice.value}
													onchange={() => setControlPlaneAuth(choice.value)}
													disabled={savingField !== null}
													class="sr-only"
												/>
												<span
													class="font-mono text-sm font-semibold"
													style={settings.control_plane_auth === choice.value
														? 'color: var(--color-accent);'
														: 'color: var(--color-ink);'}
												>
													{choice.label}
												</span>
											</span>
											<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
												{choice.hint}
											</span>
										</label>
									{/each}
								</div>
								<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">
									When required, <code class="font-mono">/api</code> needs an admin (control-scope)
									token; the SPA logs in with it.
									{#if !hasUsableAdminCredential}
										<span class="text-[var(--color-accent)]">
											<a href="/tokens" class="underline decoration-dotted underline-offset-2">Generate an admin token</a> under Access tokens to enable
											<code class="font-mono">expose</code> / <code class="font-mono">always</code>.
										</span>
									{/if}
								</p>
							</fieldset>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">
									Allowed hosts
									<span class="font-normal text-[var(--color-ink-dim)]">
										({settings.bind_mode === 'expose' ? 'enforced' : 'inactive while local'})
									</span>
								</legend>

								<form onsubmit={addHost} class="flex items-center gap-2">
									<input
										type="text"
										bind:value={newHost}
										disabled={savingField !== null}
										autocomplete="off"
										spellcheck="false"
										placeholder="mcp.example.com"
										aria-label="Add allowed host"
										class="min-w-0 flex-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
									/>
									<button
										type="submit"
										disabled={newHost.trim().length === 0 || savingField !== null}
										class="inline-flex shrink-0 items-center gap-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-not-allowed disabled:opacity-50"
									>
										<svg
											class="size-3.5"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="2.5"
											stroke-linecap="round"
											aria-hidden="true"
										>
											<path d="M12 5v14M5 12h14" />
										</svg>
										Add
									</button>
								</form>

								{#if settings.allowed_hosts.length === 0}
									<p
										class="rounded-lg border border-dashed border-[var(--color-line)] px-3 py-3 text-xs text-[var(--color-ink-dim)]"
									>
										No hosts added. Only loopback is allowed when exposed.
									</p>
								{:else}
									<ul class="flex flex-wrap gap-2">
										{#each settings.allowed_hosts as host (host)}
											<li
												class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] py-1 pr-1 pl-2.5"
											>
												<span class="font-mono text-xs text-[var(--color-ink)]">{host}</span>
												<button
													type="button"
													onclick={() => removeHost(host)}
													disabled={savingField !== null}
													aria-label={`Remove ${host}`}
													class="rounded-md p-1 text-[var(--color-ink-dim)] transition hover:text-[var(--color-state-failed)] disabled:opacity-50"
												>
													<svg
														class="size-3.5"
														viewBox="0 0 24 24"
														fill="none"
														stroke="currentColor"
														stroke-width="2"
														stroke-linecap="round"
														aria-hidden="true"
													>
														<path d="M18 6 6 18M6 6l12 12" />
													</svg>
												</button>
											</li>
										{/each}
									</ul>
								{/if}

								{#if confirmRemoveHost !== null}
									<div
										role="alert"
										class="flex flex-col gap-2.5 rounded-lg border p-3"
										style="border-color: color-mix(in oklab, var(--color-state-starting) 45%, transparent); background-color: color-mix(in oklab, var(--color-state-starting) 8%, transparent);"
									>
										<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-muted)]">
											Removing
											<code class="font-mono text-[var(--color-ink)]">{confirmRemoveHost}</code>
											will lock this browser out of the control plane — it's the host you're
											connected through. Open
											<a
												class="font-mono text-[var(--color-accent)] underline"
												href={loopbackUrl}
												target="_blank"
												rel="noopener noreferrer">{loopbackUrl}</a
											>
											first.
										</p>
										<div class="flex items-center gap-1.5">
											<button
												type="button"
												onclick={confirmRemoveCurrentHost}
												disabled={savingField !== null}
												class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
												style="background-color: var(--color-state-failed);"
											>
												Remove anyway
											</button>
											<button
												type="button"
												onclick={() => (confirmRemoveHost = null)}
												class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
											>
												Cancel
											</button>
										</div>
									</div>
								{/if}
							</fieldset>
						</div>
					</div>
				{:else if activeTab === 'auth'}
					<div class="flex flex-col gap-1">
						<h2 class="text-lg font-semibold tracking-tight text-[var(--color-ink)]">Server auth</h2>
						<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
							How clients authenticate to servers and groups, and how this instance identifies itself to an OAuth upstream.
						</p>
					</div>
					<div class="flex flex-col divide-y divide-[var(--color-line)] rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)]">
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Default auth</legend>
								<div
									class="grid grid-cols-3 gap-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-1"
								>
									{#each AUTH_CHOICES as choice (choice.value)}
										<label
											class="flex cursor-pointer items-center justify-center rounded-md px-3 py-1.5 font-mono text-xs font-semibold transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
											style={settings.default_auth_provider === choice.value
												? 'background-color: color-mix(in oklab, var(--color-accent) 14%, transparent); color: var(--color-accent);'
												: 'color: var(--color-ink-muted);'}
										>
											<input
												type="radio"
												name="default-auth"
												value={choice.value}
												checked={settings.default_auth_provider === choice.value}
												onchange={() => setDefaultAuth(choice.value)}
												disabled={savingField !== null}
												class="sr-only"
											/>
											{choice.label}
										</label>
									{/each}
								</div>
								<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">
									Servers set to <code class="font-mono">inherit</code> use this.
									<code class="font-mono">bearer</code> requires a token in
									<code class="font-mono">Authorization: Bearer …</code>.
									<code class="font-mono">oauth</code> validates JWTs from the authorization server below.
								</p>
							</fieldset>
						</div>
						<div class="p-5">
							<form class="flex flex-col gap-3" onsubmit={saveOauthSettings}>
								<div class="flex flex-col gap-1">
									<h3 class="text-sm font-medium text-[var(--color-ink)]">OAuth resource server</h3>
									<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">
										Validates access tokens clients send to servers and groups using
										<code class="font-mono">oauth</code>. This is separate from OAuth used to reach a remote upstream.
									</p>
								</div>
								<div class="grid gap-3 sm:grid-cols-2">
									<label class="flex flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
										Discovery URL or issuer
										<input
											type="url"
											bind:value={oauthConfigUrl}
											disabled={savingField !== null}
											placeholder="https://auth.example.com/application/o/mcp/"
											class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
										/>
									</label>
									<label class="flex flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
										Audience
										<input
											type="text"
											bind:value={oauthAudience}
											disabled={savingField !== null}
											placeholder="mcp-production-api"
											class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
										/>
									</label>
								</div>
								<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-dim)]">
									Both fields are required before OAuth endpoints serve metadata or accept tokens. Audience validation prevents a token minted for another app from being reused here.
								</p>
								<div class="grid gap-3 sm:grid-cols-2">
									<label class="flex flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
										Allowed identities <span class="font-normal text-[var(--color-ink-dim)]">(optional, comma-separated)</span>
										<input
											type="text"
											bind:value={oauthAllowedSubjects}
											disabled={savingField !== null}
											placeholder="alice, bob@example.com"
											class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
										/>
									</label>
									<label class="flex flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
										Advertised scopes <span class="font-normal text-[var(--color-ink-dim)]">(optional, comma-separated)</span>
										<input
											type="text"
											bind:value={oauthScopes}
											disabled={savingField !== null}
											placeholder="openid, profile, email"
											class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
										/>
									</label>
								</div>
								<label class="flex cursor-pointer items-start gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5">
									<input
										type="checkbox"
										bind:checked={oauthAcceptBearer}
										disabled={savingField !== null}
										class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
									/>
									<span class="flex flex-col gap-0.5">
										<span class="text-sm font-medium text-[var(--color-ink)]">Also accept local bearer tokens</span>
										<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
											Lets <code class="font-mono">mcpe_…</code> automation tokens use OAuth-protected endpoints with their normal server or group scope checks.
										</span>
									</span>
								</label>
								<label class="flex cursor-pointer items-start gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5">
									<input
										type="checkbox"
										bind:checked={oauthOwnerOnly}
										disabled={savingField !== null}
										class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
									/>
									<span class="flex flex-col gap-0.5">
										<span class="text-sm font-medium text-[var(--color-ink)]">Members reach only their own servers</span>
										<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
											A token from a linked Member opens only the servers they own, even when the allowlist names them, and no group. Admins and unlinked tokens are unaffected.
										</span>
									</span>
								</label>
								<div class="flex justify-end">
									<button
										type="submit"
										disabled={savingOauth || savingField !== null}
										aria-busy={savingOauth}
										class="inline-flex items-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-wait disabled:opacity-50"
									>
										{savingOauth ? 'Saving…' : 'Save OAuth settings'}
									</button>
								</div>
							</form>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">
									Upstream OAuth client identity
								</legend>
								<div class="grid gap-2 sm:grid-cols-3">
									{#each UPSTREAM_OAUTH_CLIENT_CHOICES as choice (choice.value)}
										<label
											class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
											style={settings.upstream_oauth_client_mode === choice.value
												? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
												: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
										>
											<span class="flex items-center gap-2">
												<input
													type="radio"
													name="upstream-oauth-client-mode"
													value={choice.value}
													checked={settings.upstream_oauth_client_mode === choice.value}
													onchange={() => setUpstreamOauthClientMode(choice.value)}
													disabled={savingField !== null}
													class="sr-only"
												/>
												<span
													class="font-mono text-sm font-semibold"
													style={settings.upstream_oauth_client_mode === choice.value
														? 'color: var(--color-accent);'
														: 'color: var(--color-ink);'}
												>
													{choice.label}
												</span>
											</span>
											<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
												{choice.hint}
											</span>
										</label>
									{/each}
								</div>
								<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">
									How OAuth sign-ins to a remote server identify this instance when no static client
									id is set. <code class="font-mono">auto</code> offers the URL-based client id (CIMD)
									only after confirming
									<code class="font-mono">/api/oauth/client-metadata.json</code> is publicly fetchable,
									falling back to Dynamic Client Registration — e.g. when an auth-gating proxy such as
									Cloudflare Access blocks the provider's fetch. Pick
									<code class="font-mono">CIMD</code> or <code class="font-mono">DCR</code> to skip the
									probe and decide explicitly. A server with a static client id ignores this.
								</p>
							</fieldset>
						</div>
					</div>
				{:else if activeTab === 'runtime'}
					<div class="flex flex-col gap-1">
						<h2 class="text-lg font-semibold tracking-tight text-[var(--color-ink)]">Runtime</h2>
						<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
							What servers may run, when idle ones stop, and how long usage counts are kept.
						</p>
					</div>
					<div class="flex flex-col divide-y divide-[var(--color-line)] rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)]">
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Docker runner</legend>
								<label
									class="flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
									style={settings.docker_runner
										? 'border-color: color-mix(in oklab, var(--color-state-failed) 45%, transparent); background-color: color-mix(in oklab, var(--color-state-failed) 7%, transparent);'
										: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
								>
									<input
										type="checkbox"
										checked={settings.docker_runner}
										onchange={(e) => setDockerRunner(e.currentTarget.checked, e.currentTarget)}
										disabled={savingField !== null}
										class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
									/>
									<span class="flex flex-col gap-0.5">
										<span class="text-sm font-medium text-[var(--color-ink)]">
											Enable running MCP servers packaged as Docker images
										</span>
										<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
											<span class="font-semibold text-[var(--color-state-failed)]">Root-equivalent.</span>
											Launches arbitrary images on the mounted Docker daemon (a sibling container on
											the host, or an isolated dind sidecar). Only enable it if you trust every image
											you run and understand it can affect the host. Requires the Docker socket to be
											mounted into this container.
										</span>
									</span>
								</label>
								{#if confirmEnableDocker}
									<div
										role="alert"
										class="flex flex-col gap-2.5 rounded-lg border p-3"
										style="border-color: color-mix(in oklab, var(--color-state-failed) 45%, transparent); background-color: color-mix(in oklab, var(--color-state-failed) 8%, transparent);"
									>
										<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-muted)]">
											The docker runner is <span class="font-semibold text-[var(--color-ink)]">root-equivalent</span>:
											a server you run can execute any image on the host's Docker daemon. Enable it only
											if you trust the images you'll run.
										</p>
										<div class="flex items-center gap-1.5">
											<button
												type="button"
												onclick={confirmEnableDockerRunner}
												disabled={savingField !== null}
												class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
												style="background-color: var(--color-state-failed);"
											>
												Enable anyway
											</button>
											<button
												type="button"
												onclick={() => (confirmEnableDocker = false)}
												class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
											>
												Cancel
											</button>
										</div>
									</div>
								{/if}
							</fieldset>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">mcpelevator MCP server</legend>
								<label
									class="flex cursor-pointer items-start gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
								>
									<input
										type="checkbox"
										checked={settings.control_mcp}
										onchange={(e) =>
											patchSettings({ control_mcp: e.currentTarget.checked }, 'control_mcp')}
										disabled={savingField !== null}
										class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
									/>
									<span class="flex flex-col gap-0.5">
										<span class="text-sm font-medium text-[var(--color-ink)]">
											Serve the control plane as an MCP server
										</span>
										<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
											Lets an agent manage servers, groups, tokens, users and settings through the
											built-in <code class="font-mono">mcpelevator</code> server on the dashboard, where it
											is edited like any other server (hide or rename tools, auth, idle). Every tool call
											runs with the caller's own permissions; with control-plane auth on, connect with a
											login (control) token. Individual users can be excluded under Users.
										</span>
									</span>
								</label>
							</fieldset>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Idle shutdown</legend>
								<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-dim)]">
									<code class="font-mono text-[var(--color-ink-muted)]">0</code> (the default) keeps
									every server running. Above 0, a server with no traffic for that many seconds stops,
									and the next request wakes it, at the cost of a cold start and anything it held in
									memory. Each server can override this in its own settings, where
									<code class="font-mono text-[var(--color-ink-muted)]">0</code> means never idle.
								</p>
								<form class="flex items-center gap-2" onsubmit={saveIdleTimeout}>
									<input
										type="text"
										inputmode="numeric"
										bind:value={idleTimeoutText}
										autocomplete="off"
										spellcheck="false"
										aria-label="Default idle shutdown in seconds"
										aria-invalid={!idleTimeoutValid}
										class="w-32 rounded-lg border bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
										style={idleTimeoutValid
											? 'border-color: var(--color-line);'
											: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
									/>
									<span class="text-xs text-[var(--color-ink-dim)]">seconds</span>
									<button
										type="submit"
										disabled={!idleTimeoutValid || !idleTimeoutDirty || savingField !== null}
										class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-not-allowed disabled:opacity-50"
									>
										Save
									</button>
								</form>
								{#if !idleTimeoutValid}
									<p class="text-xs text-[var(--color-state-failed)]" role="alert">
										Enter a whole number of seconds (0 turns idling off).
									</p>
								{/if}
							</fieldset>
						</div>
						<div class="p-5">
							<fieldset class="flex flex-col gap-2 border-0 p-0">
								<legend class="text-sm font-medium text-[var(--color-ink)]">Usage retention</legend>
								<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-dim)]">
									How long to keep per-server and per-tool call counts, shown on each server's
									Usage panel — counts and when each was last seen, never arguments or results.
									<code class="font-mono text-[var(--color-ink-muted)]">0</code> keeps them forever;
									a usage window never reaches further back than this, so lowering it shortens what
									the charts can show.
								</p>
								<form class="flex items-center gap-2" onsubmit={saveUsageRetention}>
									<input
										type="text"
										inputmode="numeric"
										bind:value={usageRetentionText}
										autocomplete="off"
										spellcheck="false"
										aria-label="Usage retention in days"
										aria-invalid={!usageRetentionValid}
										class="w-32 rounded-lg border bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
										style={usageRetentionValid
											? 'border-color: var(--color-line);'
											: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
									/>
									<span class="text-xs text-[var(--color-ink-dim)]">days</span>
									<button
										type="submit"
										disabled={!usageRetentionValid || !usageRetentionDirty || savingField !== null}
										class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-not-allowed disabled:opacity-50"
									>
										Save
									</button>
								</form>
								{#if !usageRetentionValid}
									<p class="text-xs text-[var(--color-state-failed)]" role="alert">
										Enter a whole number of days (0 keeps counters forever).
									</p>
								{/if}
							</fieldset>
						</div>
					</div>
					<a class="text-sm underline" href={tabHref('plugins')}>Manage plugins</a>
				{:else if activeTab === 'plugins'}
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
