<script lang="ts">
	import { clearBlockedIdentities, createUser, deleteUser, errorMessage, getSettings, listUsers, mintUserCredential, updateUser } from '#lib/api.js';
	import type { SettingsInfo, UserInfo } from '#lib/types.js';
	import LinkedIdentity from '#lib/components/LinkedIdentity.svelte';
	import UserActivation from '#lib/components/UserActivation.svelte';
	import UserAccessButtons, { managedFields } from '#lib/components/UserAccessButtons.svelte';
	import AccessPanel from '../AccessPanel.svelte';
	import { getConsole } from '#lib/consoleAuth.js';
	import { flashToast } from '#lib/toast.svelte.js';
	import CopyButton from '#lib/components/CopyButton.svelte';

	const shell = getConsole();
	let users = $state<UserInfo[]>([]);
	let settings = $state<SettingsInfo | null>(null);
	const managed = $derived(managedFields(settings));
	async function load() {
		[users, settings] = await Promise.all([listUsers(), getSettings()]);
	}
	let pending = $state.raw(load());

	let newUserName = $state('');
	let newUserRole = $state<'admin' | 'member'>('member');
	let newUserLocal = $state(false);
	let creatingUser = $state(false);
	// One-time login-token reveal, keyed to the user it was minted for.
	let mintedFor = $state<{ userId: string; userName: string; token: string } | null>(null);
	let confirmDeleteUserId = $state<string | null>(null);
	let busyUserId = $state<string | null>(null);

	async function handleCreateUser(e: SubmitEvent) {
		e.preventDefault();
		if (creatingUser || !newUserName.trim()) return;
		creatingUser = true;
		try {
			const user = await createUser(newUserName.trim(), newUserRole, newUserLocal);
			users = [...users, user];
			shell?.refreshSummary();
			newUserName = '';
			newUserRole = 'member';
			newUserLocal = false;
			// A user without a credential can't log in — mint one right away so the
			// admin has something to hand over.
			const cred = await mintUserCredential(user.id);
			shell?.refreshSummary();
			mintedFor = { userId: user.id, userName: user.name, token: cred.token };
			users = users.map((u) => (u.id === user.id ? { ...u, tokens_count: u.tokens_count + 1 } : u));
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			creatingUser = false;
		}
	}

	async function handleMintCredential(user: UserInfo) {
		if (busyUserId) return;
		busyUserId = user.id;
		try {
			const cred = await mintUserCredential(user.id);
			mintedFor = { userId: user.id, userName: user.name, token: cred.token };
			users = users.map((u) => (u.id === user.id ? { ...u, tokens_count: u.tokens_count + 1 } : u));
			shell?.refreshSummary();
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			busyUserId = null;
		}
	}

	async function patchUser(user: UserInfo, patch: Parameters<typeof updateUser>[1]) {
		if (busyUserId) return;
		busyUserId = user.id;
		try {
			const updated = await updateUser(user.id, patch);
			users = users.map((u) => (u.id === user.id ? updated : u));
		} catch (err) {
			flashToast(errorMessage(err)); // e.g. the last-admin guard (409)
		} finally {
			busyUserId = null;
		}
	}

	async function handleClearBlocks(user: UserInfo) {
		if (busyUserId) return;
		busyUserId = user.id;
		try {
			await clearBlockedIdentities(user.id);
			users = users.map((u) => (u.id === user.id ? { ...u, blocked_identities_count: 0 } : u));
			flashToast('Blocked identities cleared', 'info');
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			busyUserId = null;
		}
	}

	async function handleDeleteUser(id: string) {
		if (busyUserId) return;
		busyUserId = id;
		try {
			await deleteUser(id);
			users = users.filter((u) => u.id !== id);
			if (mintedFor?.userId === id) mintedFor = null;
			shell?.refreshSummary();
			flashToast('User deleted', 'info');
		} catch (err) {
			flashToast(errorMessage(err)); // e.g. still owns servers (409)
		} finally {
			busyUserId = null;
			confirmDeleteUserId = null;
		}
	}
</script>

<svelte:head><title>Users — mcpelevator</title></svelte:head>

<AccessPanel {pending} retry={() => pending = load()}>
	<div class="flex flex-col gap-1">
		<h1 class="text-2xl font-semibold tracking-tight text-ink">Users</h1>
		<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
			Members see and manage only the servers and tokens they own. Users log in with
			a login token you mint here — shown once, like every token.
			<span class="font-medium text-[var(--color-ink)]">Local runners execute
			code on this box as the mcpelevator process user; grant that permission only to
			people you trust with the machine.</span>
		</p>
	</div>
	<div class="flex flex-col gap-5 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
		<!-- One-time login-token reveal -->
		{#if mintedFor}
			<div
				class="flex flex-col gap-2 rounded-lg border p-4"
				style="border-color: color-mix(in oklab, var(--color-accent) 45%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);"
			>
				<p class="text-xs text-[var(--color-ink-muted)]">
					Login token for
					<span class="font-medium text-[var(--color-ink)]">{mintedFor.userName}</span>
					— copy it now; it won't be shown again.
				</p>
				<div class="flex items-center gap-2">
					<code
						class="min-w-0 flex-1 truncate rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)]"
					>
						{mintedFor.token}
					</code>
					<CopyButton value={mintedFor.token} label="Copy login token" />
					<button
						type="button"
						onclick={() => (mintedFor = null)}
						class="shrink-0 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
					>
						Done
					</button>
				</div>
			</div>
		{/if}

		<!-- Create user -->
		<form id="create-user" class="scroll-mt-20 flex flex-wrap items-end gap-3" onsubmit={handleCreateUser}>
			<div class="flex min-w-0 grow flex-col gap-1.5">
				<label for="user-name" class="text-xs font-medium text-[var(--color-ink-muted)]">Name</label>
				<input
					id="user-name"
					type="text"
					bind:value={newUserName}
					autocomplete="off"
					spellcheck="false"
					placeholder="e.g. ada"
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
			</div>
			<div class="flex min-w-0 flex-col gap-1.5">
				<label for="user-role" class="text-xs font-medium text-[var(--color-ink-muted)]">Role</label>
				<select
					id="user-role"
					bind:value={newUserRole}
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)]"
				>
					<option value="member">member</option>
					<option value="admin">admin</option>
				</select>
			</div>
			<label
				class="flex items-center gap-2 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs font-medium text-[var(--color-ink-muted)]"
				title="Allow npx / uvx / command / docker servers (code execution on this box)"
			>
				<input type="checkbox" bind:checked={newUserLocal} class="accent-[var(--color-accent)]" />
				local runners
			</label>
			<button
				type="submit"
				disabled={!newUserName.trim() || creatingUser}
				aria-busy={creatingUser}
				class="inline-flex shrink-0 items-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-not-allowed disabled:opacity-50"
			>
				Add user
			</button>
		</form>

		<!-- User list -->
		{#if users.length === 0}
			<p
				class="rounded-lg border border-dashed border-[var(--color-line)] px-3 py-6 text-center text-xs text-[var(--color-ink-dim)]"
			>
				No users yet. You're operating as the built-in admin; add users to give
				teammates their own scoped access.
			</p>
		{:else}
			<ul class="flex flex-col divide-y divide-[var(--color-line)]">
				{#each users as user (user.id)}
		<li class="flex flex-col gap-3 py-4 first:pt-0 last:pb-0">
			<div class="flex flex-wrap items-start justify-between gap-3">
					<div class="flex min-w-0 flex-col gap-1">
						<span class="flex min-w-0 items-center gap-2">
							<span class="truncate text-sm font-medium text-[var(--color-ink)]">{user.name}</span>
							<span
								class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap"
								style={user.role === 'admin'
									? 'border: 1px solid color-mix(in oklab, var(--color-accent) 40%, transparent); color: var(--color-accent);'
									: 'border: 1px solid var(--color-line); color: var(--color-ink-muted);'}
							>
								{user.role}
							</span>
							{#if user.local_runners}
								<span
									class="shrink-0 rounded-full border border-[var(--color-line)] px-2 py-0.5 text-[11px] font-medium whitespace-nowrap text-[var(--color-ink-muted)]"
									title="May configure npx / uvx / command / docker servers (code execution on this box)"
								>
									local runners
								</span>
							{/if}
							{#if !user.control_mcp}
								<span
									class="shrink-0 rounded-full border border-[var(--color-line)] px-2 py-0.5 text-[11px] font-medium whitespace-nowrap text-[var(--color-ink-muted)]"
									title="Can't use the built-in mcpelevator MCP server"
								>
									no control MCP
								</span>
							{/if}
						</span>
						<span class="text-xs text-[var(--color-ink-dim)]">
							{user.servers_count} server{user.servers_count === 1 ? '' : 's'} ·
							{user.tokens_count} token{user.tokens_count === 1 ? '' : 's'}
						</span>
						{#if managed.role || managed.local_runners}
							<span class="text-xs text-[var(--color-ink-dim)]">
								{[managed.role && 'Role', managed.local_runners && 'Local runners']
									.filter(Boolean)
									.join(' and ')} set by SSO groups at sign-in
							</span>
						{/if}
						{#if user.linked_issuer}
							<LinkedIdentity
								userId={user.id}
								issuer={user.linked_issuer}
								disabled={busyUserId !== null}
								onunlinked={(blocked) => {
									users = users.map((u) =>
										u.id === user.id
											? {
													...u,
													linked_issuer: null,
													blocked_identities_count: u.blocked_identities_count + (blocked ? 1 : 0)
												}
											: u
									);
									flashToast('Identity unlinked', 'info');
								}}
							/>
						{/if}
						{#if user.blocked_identities_count > 0}
							<button
								type="button"
								onclick={() => handleClearBlocks(user)}
								disabled={busyUserId !== null}
								title="Let the identities an unlink blocked match this user by name again ({user.blocked_identities_count} blocked)"
								class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:opacity-50"
							>
								Clear blocked identities
							</button>
						{/if}
					</div>
				<div class="flex shrink-0 items-center gap-1.5">
					{#if confirmDeleteUserId === user.id}
							<button
								type="button"
								onclick={() => handleDeleteUser(user.id)}
								disabled={busyUserId === user.id}
								aria-busy={busyUserId === user.id}
								class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
								style="background-color: var(--color-state-failed);"
							>
								Delete
							</button>
							<button
								type="button"
								onclick={() => (confirmDeleteUserId = null)}
								disabled={busyUserId === user.id}
								class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:opacity-50"
							>
								Cancel
							</button>
					{:else}
							<button
								type="button"
								onclick={() => handleMintCredential(user)}
								disabled={busyUserId !== null}
								class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] transition hover:border-[var(--color-line-strong)] disabled:opacity-50"
							>
								Mint login token
							</button>
							<button
								type="button"
								onclick={() => (confirmDeleteUserId = user.id)}
								disabled={busyUserId !== null}
								class="rounded-lg border px-3 py-1.5 text-xs font-medium transition active:translate-y-px disabled:opacity-50"
								style="border-color: color-mix(in oklab, var(--color-state-failed) 35%, transparent); color: var(--color-state-failed);"
							>
								Delete
							</button>
					{/if}
				</div>
			</div>
			{#if confirmDeleteUserId !== user.id}
				<!-- What this user may do, apart from the row's identity actions above. -->
				<div
					class="flex flex-wrap items-center gap-1.5 border-t border-dashed border-[var(--color-line)] pt-3"
				>
					<span class="mr-1 text-[11px] font-medium tracking-wide text-[var(--color-ink-dim)] uppercase"
						>Access</span
					>
						<UserAccessButtons
							user={{ ...user, managed }}
							disabled={busyUserId !== null}
							onpatch={(patch) => patchUser(user, patch)}
						/>
						<button
							type="button"
							onclick={() => patchUser(user, { control_mcp: !user.control_mcp })}
							disabled={busyUserId !== null}
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:opacity-50"
						>
							{user.control_mcp ? 'Revoke control MCP' : 'Allow control MCP'}
						</button>
						<UserActivation
							userId={user.id}
							active={user.active}
							disabled={busyUserId !== null}
							onchanged={(updated) => {
								users = users.map((u) => (u.id === user.id ? updated : u));
								flashToast(updated.active ? 'User reactivated' : 'User deactivated', 'info');
							}}
						/>
				</div>
			{/if}
		</li>
				{/each}
			</ul>
		{/if}
	</div>
</AccessPanel>
