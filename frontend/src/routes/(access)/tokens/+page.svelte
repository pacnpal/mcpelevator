<script lang="ts">
	import { clearToken, setToken } from '#lib/auth.js';
	import { createToken, deleteToken, errorMessage, getAuthStatus, listGroups, listServers, listTokens } from '#lib/api.js';
	import { serverLabel } from '#lib/serverLabel.js';
	import type { GroupInfo, ServerSummary, TokenCreated, TokenInfo } from '#lib/types.js';
	import AccessPanel from '../AccessPanel.svelte';
	import { getConsole } from '#lib/consoleAuth.js';
	import { flashToast } from '#lib/toast.svelte.js';
	import CopyButton from '#lib/components/CopyButton.svelte';

	const shell = getConsole();
	const authUser = $derived(shell?.readUser());
	const isAdmin = $derived(authUser?.role === 'admin');
	let servers = $state<ServerSummary[]>([]);
	let groups = $state<GroupInfo[]>([]);
	let tokens = $state<TokenInfo[]>([]);
	const needsServer = $derived(authUser?.role === 'member' && servers.length === 0);
	async function load() {
		[tokens, servers, groups] = await Promise.all([
			listTokens(), listServers(), isAdmin ? listGroups() : Promise.resolve([])
		]);
	}
	let pending = $state.raw(load());

	// New-token flow: name entry → scope choice → POST → one-time plaintext reveal.
	let newTokenName = $state('');
	let newTokenScope = $state('all');
	let creating = $state(false);
	let createdToken = $state<TokenCreated | null>(null);

	// Members can't mint 'all'-scoped tokens — default their scope to the first
	// server they own (the select below only offers their servers).
	$effect(() => {
		if (authUser?.role === 'member' && (newTokenScope === 'all' || !newTokenScope)) {
			newTokenScope = servers[0]?.id ?? '';
		}
	});

	const newNameValid = $derived(newTokenName.trim().length > 0 && newTokenScope !== '');

	async function handleCreateToken(e: SubmitEvent) {
		e.preventDefault();
		if (creating || !newNameValid) return;
		creating = true;
		try {
			const created = await createToken(newTokenName.trim(), newTokenScope);
			createdToken = created;
			// List it (by prefix) immediately; the reveal box holds the plaintext.
			const { token: _token, ...info } = created;
			void _token;
			tokens = [info, ...tokens];
			shell?.refreshSummary();
			newTokenName = '';
			newTokenScope = 'all';
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			creating = false;
		}
	}

	/** Human label for a token's scope: 'All servers', a group, the server's label, or
	 * a fallback when the scoped server/group no longer exists. */
	function scopeLabel(scope: string): string {
		if (scope === 'all') return 'All servers & groups';
		if (scope === 'scim') return 'SCIM provisioning';
		if (scope.startsWith('group:')) {
			const name = scope.slice('group:'.length);
			return groups.some((g) => g.name === name) ? `Group: ${name}` : 'Unknown group';
		}
		const server = servers.find((s) => s.id === scope);
		return server ? serverLabel(server, servers) : 'Unknown server';
	}

	function dismissReveal() {
		createdToken = null;
	}

	// Mint a control-scope admin token, reveal it once, and log in immediately so
	// the operator stays signed in after turning enforcement on.
	let generatingAdmin = $state(false);
	async function handleGenerateAdmin() {
		if (generatingAdmin) return;
		generatingAdmin = true;
		try {
			const created = await createToken('admin', 'control');
			createdToken = created;
			const { token: _token, ...info } = created;
			void _token;
			tokens = [info, ...tokens];
			shell?.refreshSummary();
			setToken(created.token);
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			generatingAdmin = false;
		}
	}

	// Revoke flow: a per-row confirm gate, then DELETE.
	let confirmRevokeId = $state<string | null>(null);
	let revokingId = $state<string | null>(null);

	async function handleRevoke(id: string) {
		if (revokingId) return;
		revokingId = id;
		try {
			await deleteToken(id);
			tokens = tokens.filter((t) => t.id !== id);
			// If the revealed token was the one revoked, drop the reveal too.
			if (createdToken?.id === id) createdToken = null;
			// Revoking may have invalidated this browser's stored admin token, so re-check
			// rather than leaving expose/always enabled on a now-dead credential.
			const auth = await getAuthStatus();
			shell?.refreshSummary();
			if (!auth.authenticated) clearToken();
			flashToast('Token revoked', 'info');
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			revokingId = null;
			confirmRevokeId = null;
		}
	}

	function formatDate(iso: string): string {
		const d = new Date(iso);
		if (Number.isNaN(d.getTime())) return iso;
		return d.toLocaleDateString(undefined, {
			year: 'numeric',
			month: 'short',
			day: 'numeric'
		});
	}
</script>

<svelte:head><title>Tokens — mcpelevator</title></svelte:head>

<AccessPanel {pending} retry={() => pending = load()}>
	<div class="flex flex-col gap-1">
		<h1 class="text-2xl font-semibold tracking-tight text-ink">Access tokens</h1>
		<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
			Bearer tokens for servers and groups set to <code class="font-mono">bearer</code> auth,
			sent as <code class="font-mono">Authorization: Bearer &lt;token&gt;</code>.
		</p>
	</div>
	<div class="flex flex-col gap-5 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
		<!-- One-time plaintext reveal -->
		{#if createdToken}
			<div
				class="flex flex-col gap-3 rounded-lg border p-4"
				style="border-color: color-mix(in oklab, var(--color-accent) 45%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);"
			>
				<div class="flex items-start gap-2.5">
					<svg
						class="mt-0.5 size-4 shrink-0 text-[var(--color-accent)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<path d="M12 9v4M12 17h.01" />
						<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
					</svg>
					<div class="flex flex-col gap-0.5">
						<p class="text-sm font-semibold text-[var(--color-ink)]">
							Token created — <span class="font-mono">{createdToken.name}</span>
						</p>
						<p class="text-xs text-[var(--color-ink-muted)]">
							Copy this now — it won't be shown again.
						</p>
					</div>
				</div>
				<div class="flex items-center gap-2">
					<code
						class="min-w-0 flex-1 overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5 font-mono text-xs whitespace-nowrap text-[var(--color-accent)]"
					>
						{createdToken.token}
					</code>
					<CopyButton value={createdToken.token} label="Copy" />
				</div>
				<div class="flex justify-end">
					<button
						type="button"
						onclick={dismissReveal}
						class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
					>
						I've copied it — dismiss
					</button>
				</div>
			</div>
		{/if}

		<!-- New token -->
		{#if needsServer}
			<div id="create-token" class="scroll-mt-20 space-y-2 text-sm">
				<p>You need a server you own before you can create an access token.</p>
				<a href="/add" class="font-medium text-accent underline">Add a server</a>
			</div>
		{:else}
		<form id="create-token" onsubmit={handleCreateToken} class="scroll-mt-20 flex flex-wrap items-end gap-2">
			<div class="flex min-w-0 flex-1 basis-48 flex-col gap-1.5">
				<label for="token-name" class="text-xs font-medium text-[var(--color-ink-muted)]">
					New token
				</label>
				<input
					id="token-name"
					type="text"
					bind:value={newTokenName}
					autocomplete="off"
					spellcheck="false"
					placeholder="e.g. claude-desktop"
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
			</div>
			<div class="flex min-w-0 flex-col gap-1.5">
				<label for="token-scope" class="text-xs font-medium text-[var(--color-ink-muted)]">
					Scope
				</label>
				<select
					id="token-scope"
					bind:value={newTokenScope}
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)]"
				>
					{#if isAdmin}
						<option value="all">All servers &amp; groups</option>
					{/if}
					{#if isAdmin && groups.length > 0}
						<optgroup label="Groups">
							{#each groups as group (group.name)}
								<option value={`group:${group.name}`}>Group: {group.name}</option>
							{/each}
						</optgroup>
					{/if}
					<optgroup label="Servers">
						{#each servers as server (server.id)}
							<option value={server.id}>{serverLabel(server, servers)}</option>
						{/each}
					</optgroup>
				</select>
			</div>
			<button
				type="submit"
				disabled={!newNameValid || creating}
				aria-busy={creating}
				class="inline-flex shrink-0 items-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-not-allowed disabled:opacity-50"
			>
				{#if creating}
					<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
						<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
						<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
					</svg>
				{/if}
				Create
			</button>
		</form>
		{/if}

		<!-- Admin (control-plane) token: the credential the SPA logs in with.
		     Admin-only — members receive their login token from an admin. -->
		{#if isAdmin}
		<div
			class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-[var(--color-line)] px-3 py-2.5"
		>
			<p class="min-w-0 text-xs text-[var(--color-ink-muted)]">
				<span class="font-medium text-[var(--color-ink)]">Admin token.</span> The credential
				you log in with when the control plane enforces auth.
			</p>
			<button
				type="button"
				onclick={handleGenerateAdmin}
				disabled={generatingAdmin}
				aria-busy={generatingAdmin}
				class="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] transition hover:border-[var(--color-line-strong)] disabled:opacity-50"
			>
				Generate admin token
			</button>
		</div>
		{/if}

		<!-- Token list -->
		{#if tokens.length === 0 && !needsServer}
			<p
				class="rounded-lg border border-dashed border-[var(--color-line)] px-3 py-6 text-center text-xs text-[var(--color-ink-dim)]"
			>
				No tokens yet. Create one above to authenticate bearer-protected servers.
			</p>
		{:else if tokens.length > 0}
			<ul class="flex flex-col divide-y divide-[var(--color-line)]">
				{#each tokens as token (token.id)}
					<li class="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
						<div class="flex min-w-0 flex-col gap-1">
							<span class="flex min-w-0 items-center gap-2">
								<span class="truncate text-sm font-medium text-[var(--color-ink)]">
									{token.name}
								</span>
								{#if token.scope === 'control'}
									<span
										class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap"
										title="Control-plane admin token, authenticates /api"
										style="border: 1px solid color-mix(in oklab, var(--color-accent) 40%, transparent); color: var(--color-accent);"
									>
										control
									</span>
								{:else}
									<span
										class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap"
										title={token.scope === 'all'
											? 'Authorizes every bearer-protected server and group'
											: token.scope === 'scim'
												? 'Opens SCIM provisioning (/scim/v2) and nothing else'
												: token.scope.startsWith('group:')
													? 'Authorizes only this group'
													: 'Authorizes only this server'}
										style={token.scope === 'all'
											? 'border: 1px solid var(--color-line); color: var(--color-ink-muted);'
											: 'border: 1px solid color-mix(in oklab, var(--color-accent) 40%, transparent); color: var(--color-accent);'}
									>
										{scopeLabel(token.scope)}
									</span>
								{/if}
							</span>
							<span class="font-mono text-xs text-[var(--color-ink-dim)]">
								{token.prefix}…
								<span class="text-[var(--color-ink-dim)]">· {formatDate(token.created_at)}</span>
								{#if isAdmin && token.user_name}
									<span class="text-[var(--color-ink-dim)]">· {token.user_name}</span>
								{/if}
							</span>
						</div>
						{#if confirmRevokeId === token.id}
							<div class="flex shrink-0 items-center gap-1.5">
								<button
									type="button"
									onclick={() => handleRevoke(token.id)}
									disabled={revokingId === token.id}
									aria-busy={revokingId === token.id}
									class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
									style="background-color: var(--color-state-failed);"
								>
									{#if revokingId === token.id}
										<svg class="size-3.5 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
											<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
											<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
										</svg>
									{/if}
									Revoke
								</button>
								<button
									type="button"
									onclick={() => (confirmRevokeId = null)}
									disabled={revokingId === token.id}
									class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:opacity-50"
								>
									Cancel
								</button>
							</div>
						{:else}
							<button
								type="button"
								onclick={() => (confirmRevokeId = token.id)}
								class="shrink-0 rounded-lg border px-3 py-1.5 text-xs font-medium transition active:translate-y-px"
								style="border-color: color-mix(in oklab, var(--color-state-failed) 35%, transparent); color: var(--color-state-failed);"
							>
								Revoke
							</button>
						{/if}
					</li>
				{/each}
			</ul>
		{/if}
	</div>
</AccessPanel>
