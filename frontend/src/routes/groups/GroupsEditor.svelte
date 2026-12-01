<script lang="ts">
	import { page } from '$app/state';
	import { tick } from 'svelte';
	import { deleteGroup, errorMessage, getSettings, listGroups, listServers, putGroup } from '#lib/api.js';
	import CopyButton from '#lib/components/CopyButton.svelte';
	import CopyMenu from '#lib/components/CopyMenu.svelte';
	import RestartButton from '#lib/components/RestartButton.svelte';
	import ServerActionButton from '#lib/components/ServerActionButton.svelte';
	import StatePill from '#lib/components/StatePill.svelte';
	import { serverLabel } from '#lib/serverLabel.js';
	import { pollingInterval } from '#lib/startup.js';
	import { flashToast } from '#lib/toast.svelte.js';
	import type { AuthProvider, GroupInfo, GroupMembers, ServerSummary } from '#lib/types.js';

	let { onRegistryChange }: { onRegistryChange?: () => void } = $props();

	let groups = $state<GroupInfo[]>([]);
	let servers = $state<ServerSummary[]>([]);
	let defaultAuth = $state<AuthProvider>('none');
	let loading = $state(true);
	let loadError = $state('');

	async function load() {
		loading = true;
		loadError = '';
		try {
			const [registry, summaries, settings] = await Promise.all([listGroups(), listServers(), getSettings()]);
			groups = registry;
			servers = summaries;
			defaultAuth = settings.default_auth_provider;
			scheduleMemberRefresh();
		} catch (err) {
			loadError = errorMessage(err);
		} finally {
			loading = false;
		}
	}

	$effect(() => { void load(); });

	$effect(() => {
		const anchor = page.url.hash.slice(1);
		// The router can look for the fragment before the group list has loaded.
		if (!loading && !loadError && anchor.startsWith('group-')) {
			document.getElementById(anchor)?.scrollIntoView();
		}
	});

	// ---- Groups (the /g/<name> registry) ----------------------------------------
	// A group is a named bundle served at /g/<name>/mcp — the union of its running
	// members' tools, namespaced by slug. Membership is "*" (every registered server,
	// present and future, except the built-in mcpelevator one) or an explicit list of
	// server ids. There is no special-case name; add a group named "all" with members
	// "*" for a bundle of every server.
	let newGroupName = $state('');
	let newGroupMode = $state<'all' | 'selected'>('all');
	let newGroupSelection = $state<string[]>([]);
	let savingGroup = $state(false);
	let deletingGroup = $state<string | null>(null);

	// A group name is the URL routing key, so mirror the backend grammar (lowercase
	// alphanumerics + single hyphens) — reject anything that couldn't be routed.
	const groupNameValid = $derived(/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(newGroupName.trim()));

	/** Human label for a group's membership: "all servers" for the wildcard (which
	 * leaves out the built-in one), else a count. */
	function membersLabel(members: GroupMembers): string {
		if (members === '*') return 'all servers except mcpelevator';
		return members.length === 1 ? '1 server' : `${members.length} servers`;
	}

	/** Synthetic summary so the existing CopyMenu (client-config snippets) works for a
	 * group's /g/<name>/mcp URL without any changes to install.ts. */
	function groupSummary(group: GroupInfo): ServerSummary {
		return {
			id: `group:${group.name}`,
			slug: group.name,
			name: `Group: ${group.name}`,
			runner: 'remote',
			enabled: true,
			state: 'running',
			startup_status: null,
			transports: { mcp_http: true, rest_openapi: false },
			urls: { mcp: group.url, rest: null },
			auth: defaultAuth,
			last_error: null,
			pid: null,
			port: null,
			tools_count: 0
		} satisfies ServerSummary;
	}

	/** A group's member servers, resolved the way the backend resolves them: the wildcard
	 *  is every registered server except the built-in mcpelevator one (it joins only when
	 *  named), an explicit list keeps its registry order. An id with no
	 *  server row is dropped — a deleted server is pruned from the registry, so this only
	 *  shows up in the window between the delete and the next groups fetch. */
	function groupMembers(group: GroupInfo): ServerSummary[] {
		if (group.members === '*') return servers.filter((s) => s.runner !== 'mcpelevator');
		return group.members
			.map((id) => servers.find((s) => s.id === id))
			.filter((s): s is ServerSummary => s !== undefined);
	}

	/** Bumped whenever a lifecycle action installs a summary fresher than any list read
	 *  already in flight can carry. A poll that started before the bump observed the row
	 *  as it was BEFORE the action — landing it would put `running` + Stop back over a
	 *  just-returned `stopping`, and with nothing transitional left the follow would then
	 *  stop, stranding the page on that stale state until a reload. */
	let serversRevision = 0;
	/** Distinguishes concurrent list reads from each other, which `serversRevision` can't:
	 *  a group restart's refresh and a poll tick can be in flight at once, and the slower
	 *  one landing last would install the older snapshot — and then, if nothing in it is
	 *  transitional, stop the follow on that stale state. Only the newest read applies. */
	let serversSequence = 0;

	/** Fold one server's refreshed summary back into the list, so a member acted on from
	 *  a group row updates its own pill and button label. */
	function applyServerUpdate(next: ServerSummary) {
		serversRevision += 1;
		servers = servers.map((s) => (s.id === next.id ? { ...s, ...next } : s));
		scheduleMemberRefresh();
	}

	/** Re-read every server summary. A GROUP restart bounces many members at once and
	 *  answers with ids, so refresh the member rows immediately. A transient poll
	 *  failure is retried on the next tick. */
	async function refreshServers(silent = false) {
		const revision = serversRevision;
		const sequence = ++serversSequence;
		try {
			const next = await listServers();
			// Superseded while this was in flight — by a lifecycle action, or by a later
			// read that already landed. Drop it rather than undo the newer state; the
			// follow still runs below, since that state may itself be transitional.
			if (revision !== serversRevision || sequence !== serversSequence) return;
			servers = next;
		} catch (err) {
			if (!silent) flashToast(errorMessage(err));
		} finally {
			scheduleMemberRefresh();
		}
	}

	// Use the dashboard's cadence so running counts stay current and active
	// transitions refresh faster.
	let memberPollTimer: ReturnType<typeof setTimeout> | undefined;
	// Cleared on teardown: clearing the timer alone isn't enough, because a refresh still
	// in flight when the page is destroyed reaches its `finally` afterwards and would
	// schedule the next tick from an abandoned page — forever, while the states it last
	// saw stay transitional.
	let memberPollingLive = true;

	function scheduleMemberRefresh() {
		clearTimeout(memberPollTimer);
		if (!memberPollingLive) return;
		memberPollTimer = setTimeout(() => {
			void refreshGroups(true);
			void refreshServers(true);
		}, pollingInterval(servers));
	}

	$effect(() => () => {
		memberPollingLive = false;
		clearTimeout(memberPollTimer);
	});

	function toggleNewGroupServer(id: string, included: boolean) {
		newGroupSelection = included
			? [...newGroupSelection, id]
			: newGroupSelection.filter((x) => x !== id);
	}

	let pendingGroups: Promise<GroupInfo[]> | undefined;
	async function refreshGroups(silent = false) {
		// Polls share the pending read. A completed edit starts a fresh authoritative read.
		if (silent && pendingGroups) return;
		const read = listGroups();
		pendingGroups = read;
		try {
			const next = await read;
			if (pendingGroups === read) groups = next;
		} catch (err) {
			if (!silent && pendingGroups === read) flashToast(errorMessage(err));
		} finally {
			if (pendingGroups === read) pendingGroups = undefined;
		}
	}

	// A pending replace: set when the entered name matches an existing group, so the
	// create form doubles as an in-place editor (putGroup replaces membership) WITHOUT
	// silently overwriting — the operator confirms first. Cleared automatically once the
	// name no longer matches (the banner's condition re-checks it).
	let confirmReplaceName = $state<string | null>(null);

	async function submitGroup() {
		const name = newGroupName.trim();
		const members: GroupMembers = newGroupMode === 'all' ? '*' : newGroupSelection;
		savingGroup = true;
		try {
			await putGroup(name, members);
			onRegistryChange?.();
			await refreshGroups();
			newGroupName = '';
			newGroupMode = 'all';
			newGroupSelection = [];
			confirmReplaceName = null;
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			savingGroup = false;
		}
	}

	// The existing group a submit would replace (name matches), or null for a create.
	const replaceTarget = $derived(
		groups.find((g) => g.name === newGroupName.trim()) ?? null
	);

	// Load an existing group's CURRENT membership into the form so the operator edits
	// from its real state — never from the default 'all'/[] — which would otherwise let
	// an in-place replace silently broaden a group's (and its tokens') authorization.
	function editGroup(group: GroupInfo) {
		newGroupName = group.name;
		newGroupMode = group.members === '*' ? 'all' : 'selected';
		newGroupSelection = group.members === '*' ? [] : [...group.members];
		confirmReplaceName = null;
		confirmDeleteGroup = null;
		// The form sits under the list, which can be long: bring it into view.
		void tick().then(() => {
			const input = document.getElementById('group-name');
			input?.scrollIntoView({ block: 'center', behavior: 'smooth' });
			input?.focus({ preventScroll: true });
		});
	}

	function handleCreateGroup(e: SubmitEvent) {
		e.preventDefault();
		if (savingGroup || !groupNameValid) return;
		const name = newGroupName.trim();
		// putGroup has replace semantics. If the name is taken, require an explicit
		// confirm so membership is never *silently* overwritten — but still allow editing
		// an existing group in place, rather than forcing a delete+recreate that would
		// take /g/<name>/mcp offline and revoke its group:<name> tokens.
		if (replaceTarget) {
			confirmReplaceName = name;
			return;
		}
		void submitGroup();
	}

	// Keep each group restart busy if the operator opens and closes its delete prompt.
	let restartingGroups = $state<Record<string, boolean>>({});

	// Delete needs an explicit confirm (it takes a live /g/<name>/mcp endpoint offline),
	// mirroring the per-row token-revoke gate.
	let confirmDeleteGroup = $state<string | null>(null);

	async function handleDeleteGroup(name: string) {
		if (deletingGroup) return;
		deletingGroup = name;
		try {
			await deleteGroup(name);
			pendingGroups = undefined; // Discard reads started before the deletion.
			onRegistryChange?.();
			groups = groups.filter((g) => g.name !== name);
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			deletingGroup = null;
			confirmDeleteGroup = null;
		}
	}
</script>

{#if loading}
	<p role="status" class="text-sm text-ink-muted">Loading groups…</p>
{:else if loadError}
	<div class="flex flex-wrap items-center gap-3 rounded-card border border-line bg-surface p-4">
		<p role="alert" class="text-sm text-state-failed">{loadError}</p>
		<button type="button" class="rounded-lg border border-line px-3 py-1.5 text-sm" onclick={load}>Retry</button>
	</div>
{:else}
	<div class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
		<!-- Existing groups -->
		{#if groups.length === 0}
			<p
				class="rounded-lg border border-dashed border-[var(--color-line)] px-3 py-4 text-center text-xs text-[var(--color-ink-dim)]"
			>
				No groups yet. Create one below to serve a bundle at
				<code class="font-mono">/g/&lt;name&gt;/mcp</code>.
			</p>
		{:else}
			<ul class="flex flex-col gap-2">
				{#each groups as group (group.name)}
					{@const members = groupMembers(group)}
					<li
						id={`group-row-${group.name}`}
						class="flex scroll-mt-28 flex-col gap-2 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5"
					>
						<div class="flex flex-wrap items-center justify-between gap-2">
							<div class="flex min-w-0 flex-col gap-0.5">
								<h2 class="break-all font-mono text-sm font-semibold text-[var(--color-ink)]">
									{group.name}
								</h2>
								<span class="text-[11px] text-[var(--color-ink-dim)]">
									{members.filter((member) => member.state === 'running').length} running · {membersLabel(group.members)}
								</span>
							</div>
							<div class="flex flex-wrap items-center gap-1.5">
								<CopyMenu server={groupSummary(group)} />
								{#if confirmDeleteGroup !== group.name}
									<!-- A group owns no process: restarting it bounces each enabled
									     member through the same per-server restart, so the bundle
									     re-reads their tools. Same component as the server pages. -->
									<RestartButton
										target={{ kind: 'group', name: group.name }}
										bind:busy={
											() => restartingGroups[group.name] === true,
											(v) => (restartingGroups[group.name] = v)
										}
										size="sm"
										onrestarted={() => void refreshServers()}
									/>
									<button
										type="button"
										onclick={() => editGroup(group)}
										aria-label={`Edit group ${group.name}`}
										class="shrink-0 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
									>
										Edit
									</button>
								{/if}
								{#if confirmDeleteGroup === group.name}
									<button
										type="button"
										onclick={() => handleDeleteGroup(group.name)}
										disabled={deletingGroup === group.name}
										aria-busy={deletingGroup === group.name}
										class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
										style="background-color: var(--color-state-failed);"
									>
										Delete
									</button>
									<button
										type="button"
										onclick={() => (confirmDeleteGroup = null)}
										disabled={deletingGroup === group.name}
										class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:opacity-50"
									>
										Cancel
									</button>
								{:else}
									<button
										type="button"
										onclick={() => (confirmDeleteGroup = group.name)}
										aria-label={`Delete group ${group.name}`}
										class="shrink-0 rounded-lg border px-3 py-1.5 text-xs font-medium transition active:translate-y-px"
										style="border-color: color-mix(in oklab, var(--color-state-failed) 35%, transparent); color: var(--color-state-failed);"
									>
										Delete
									</button>
								{/if}
							</div>
						</div>
						{#if confirmDeleteGroup === group.name}
							<p class="text-xs leading-normal text-[var(--color-state-failed)]">
								This takes <code class="break-all font-mono">{group.url}</code> offline and revokes tokens
								scoped to this group.
							</p>
						{/if}
						<div class="flex flex-wrap items-center gap-2">
							<code class="min-w-0 select-all break-all font-mono text-xs text-[var(--color-ink-muted)]">
								{group.url}
							</code>
							<CopyButton value={group.url} label={`${group.name} MCP`} text="Copy URL" />
						</div>

						<!-- Members, each with its own controls. A group is only a view over its
						     servers: what it serves is exactly what its RUNNING members expose, so
						     starting, stopping, or restarting one from here is the same action as
						     on its own page — same components, same endpoints. -->
						{#if members.length === 0}
							<p class="text-[11px] text-[var(--color-ink-dim)]">
								No members yet — this group serves an empty bundle.
							</p>
						{:else}
							<details class="mt-0.5">
								<summary
									class="cursor-pointer text-[11px] font-medium text-[var(--color-ink-muted)] transition hover:text-[var(--color-ink)]"
								>
									Members ({members.length})
								</summary>
								<ul class="mt-1.5 flex flex-col divide-y divide-[var(--color-line)]">
									{#each members as member (member.id)}
										<li class="flex flex-wrap items-center justify-between gap-2 py-1.5">
											<a
												href={`/server/${member.id}`}
												class="flex min-w-0 flex-1 basis-40 items-center gap-2 rounded-md outline-offset-4 transition-opacity hover:opacity-80"
											>
												<StatePill
													state={member.state}
													startupStatus={member.startup_status}
												/>
												<span class="min-w-0 truncate text-xs text-[var(--color-ink)]">
													{member.name}
												</span>
												<span
													class="min-w-0 truncate font-mono text-[11px] text-[var(--color-ink-dim)]"
												>
													{member.slug}
												</span>
											</a>
											<div class="flex shrink-0 items-center gap-1.5">
												<ServerActionButton
													server={member}
													size="sm"
													onchange={applyServerUpdate}
													onerror={flashToast}
												/>
												{#if member.enabled}
													<RestartButton
														target={{ kind: 'server', id: member.id }}
														size="sm"
														onrestarted={(next) => next && applyServerUpdate(next)}
													/>
												{/if}
											</div>
										</li>
									{/each}
								</ul>
							</details>
						{/if}
					</li>
				{/each}
			</ul>
		{/if}

		<!-- New group -->
		<form
			onsubmit={handleCreateGroup}
			class="flex flex-col gap-2 rounded-lg border border-dashed border-[var(--color-line)] p-3"
		>
			<div class="flex flex-wrap items-end gap-2">
				<div class="flex min-w-0 flex-1 basis-40 flex-col gap-1.5">
					<label for="group-name" class="text-xs font-medium text-[var(--color-ink-muted)]">
						New group
					</label>
					<input
						id="group-name"
						type="text"
						bind:value={newGroupName}
						autocomplete="off"
						spellcheck="false"
						placeholder="e.g. all, dev-tools"
						class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
					/>
				</div>
				<button
					type="submit"
					disabled={!groupNameValid || savingGroup}
					aria-busy={savingGroup}
					class="inline-flex shrink-0 items-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-not-allowed disabled:opacity-50"
				>
					{groups.some((g) => g.name === newGroupName.trim()) ? 'Update group' : 'Create group'}
				</button>
			</div>
			{#if newGroupName.trim().length > 0 && !groupNameValid}
				<p class="text-[11px] text-[var(--color-state-failed)]">
					Use lowercase letters, digits, and single hyphens (the URL routing key).
				</p>
			{/if}
			{#if confirmReplaceName !== null && confirmReplaceName === newGroupName.trim()}
				<div
					role="alert"
					class="flex flex-col gap-2.5 rounded-lg border p-3"
					style="border-color: color-mix(in oklab, var(--color-state-starting) 45%, transparent); background-color: color-mix(in oklab, var(--color-state-starting) 8%, transparent);"
				>
					<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-muted)]">
						A group named <code class="font-mono text-[var(--color-ink)]">{confirmReplaceName}</code>
						already exists{#if replaceTarget} (currently <strong>{membersLabel(replaceTarget.members)}</strong>){/if}.
						Replace its members with your selection above? Its
						<code class="font-mono">/g/{confirmReplaceName}/mcp</code> endpoint stays up and its
						tokens keep working — only the membership changes. Use <strong>Edit</strong> on the
						group above to start from its current members.
					</p>
					<div class="flex items-center gap-1.5">
						<button
							type="button"
							onclick={() => submitGroup()}
							disabled={savingGroup}
							aria-busy={savingGroup}
							class="inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-accent)] px-3 py-1.5 text-xs font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-wait disabled:opacity-70"
						>
							Replace members
						</button>
						<button
							type="button"
							onclick={() => (confirmReplaceName = null)}
							disabled={savingGroup}
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:opacity-50"
						>
							Cancel
						</button>
					</div>
				</div>
			{/if}

			<div class="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Group members">
				{#each [
					{ value: 'all', label: 'All servers', hint: 'every registered server, including future ones, except the built-in mcpelevator server' },
					{ value: 'selected', label: 'Selected servers', hint: 'only the servers you pick below' }
				] as const as choice (choice.value)}
					<label
						class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
						style={newGroupMode === choice.value
							? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
							: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
					>
						<span class="flex items-center gap-2">
							<input
								type="radio"
								name="new-group-mode"
								value={choice.value}
								checked={newGroupMode === choice.value}
								onchange={() => (newGroupMode = choice.value)}
								class="sr-only"
							/>
							<span
								class="text-sm font-semibold"
								style={newGroupMode === choice.value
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
			{#if newGroupMode === 'selected'}
				{#if servers.length === 0}
					<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">No servers yet — add one first.</p>
				{:else}
					<div
						class="flex flex-col gap-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-2"
					>
						{#each servers as server (server.id)}
							<label
								class="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 transition hover:bg-[var(--color-surface)]"
								class:opacity-60={!server.enabled}
							>
								<input
									type="checkbox"
									checked={newGroupSelection.includes(server.id)}
									onchange={(e) => toggleNewGroupServer(server.id, e.currentTarget.checked)}
									class="size-4 shrink-0 accent-[var(--color-accent)]"
								/>
								<span class="min-w-0 flex-1 truncate text-sm text-[var(--color-ink)]">
									{serverLabel(server, servers)}
								</span>
								{#if !server.enabled}
									<span class="text-[11px] text-[var(--color-ink-dim)]">disabled</span>
								{/if}
							</label>
						{/each}
					</div>
					<p class="max-w-prose text-xs text-[var(--color-ink-dim)]">
						Only running members appear in the bundle; a disabled pick joins when it starts.
					</p>
				{/if}
			{/if}
		</form>
	</div>
{/if}
