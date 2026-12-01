<script lang="ts">
	import { goto } from '$app/navigation';
	import { guardServerDraft } from '#lib/serverEditGuard.js';
	import { page } from '$app/state';
	import { errorMessage, getAuthStatus, getServer, listUsers, updateServer } from '#lib/api.js';
	import type { ServerCreate, ServerDetail, ServerUpdate, UserInfo } from '#lib/types.js';
	import PublicationEditor from '#lib/components/PublicationEditor.svelte';
	import { definition } from '#lib/publication.js';
	import ServerForm from '#lib/components/ServerForm.svelte';

	type LoadState = 'loading' | 'ready' | 'error';

	const id = $derived(page.params.id ?? '');

	let server = $state<ServerDetail | null>(null);
	let loadState = $state<LoadState>('loading');
	let loadError = $state<string | null>(null);

	let saving = $state(false);
	let saveError = $state<string | null>(null);

	// Owner reassignment (admin-only). '' encodes admin-owned (null on the wire).
	// The users list loads best-effort: a member (or a pre-multi-user backend)
	// simply doesn't get the control.
	let usersList = $state<UserInfo[]>([]);
	let canReassign = $state(false);
	let ownerChoice = $state('');

	let form = $state<ReturnType<typeof ServerForm>>();
	guardServerDraft({
		leaving: (to) => (to?.origin !== page.url.origin || to.pathname !== page.url.pathname) &&
			(Boolean(form?.hasUnsavedChanges()) || (canReassign && ownerChoice !== (server?.owner_id ?? '')))
	});

	async function load() {
		loadState = 'loading';
		try {
			server = await getServer(id, true);
			ownerChoice = server.owner_id ?? '';
			loadState = 'ready';
			try {
				const auth = await getAuthStatus();
				// The built-in server stays admin-owned (its enabled flag is a global setting).
				if (auth.user?.role !== 'member' && server.runner !== 'mcpelevator') {
					usersList = await listUsers();
					canReassign = true;
				}
			} catch {
				canReassign = false;
			}
		} catch (err) {
			loadState = 'error';
			loadError = errorMessage(err);
		}
	}

	// Map the detail response into the form's initial (ServerCreate-shaped) values.
	const initial = $derived<(Partial<ServerCreate> & { slug?: string }) | null>(
		server
			? {
					name: server.name,
					slug: server.slug,
					runner: server.runner,
					command: server.command,
					args: server.args,
					run_args: server.run_args,
					setup_script: server.setup_script,
					repo_url: server.repo_url,
					repo_ref: server.repo_ref,
					post_clone_script: server.post_clone_script,
					openapi_document: server.openapi_document,
					graphql_schema: server.graphql_schema,
					env: {
						...server.env,
						...Object.fromEntries((server.missing_bindings ?? []).map(key => [key, '']))
					},
					secret_env: [...new Set([...(server.secret_env ?? []), ...(server.missing_bindings ?? [])])],
					cwd: server.cwd,
					pin_mcp1: server.pin_mcp1,
					mcp_http: server.transports.mcp_http,
					rest_openapi: server.transports.rest_openapi,
					normalize_schema_dialect: server.normalize_schema_dialect,
					serialize_client_requests: server.serialize_client_requests,
					attach_stderr_on_error: server.attach_stderr_on_error,
					auth_provider: server.auth_provider,
					idle_timeout_s: server.idle_timeout_s,
					start_timeout_s: server.start_timeout_s,
					repo_build_timeout_s: server.repo_build_timeout_s,
					health_check_tool: server.health_check_tool,
					health_check_arguments: server.health_check_arguments,
					health_check_command: server.health_check_command,
					health_check_interval_s: server.health_check_interval_s,
					oauth: server.oauth,
					oauth_scopes: server.oauth_scopes,
					oauth_client_id: server.oauth_client_id,
					oauth_client_mode: server.oauth_client_mode
					// oauth_client_secret is write-only (never returned); see oauthHasSecret below.
				}
			: null
	);

	async function handleSave(payload: ServerCreate & { slug?: string }) {
		if (!server || !form || saving) return;
		const snapshot = form.draftSnapshot();
		saving = true;
		saveError = null;
		// PATCH accepts any subset of create fields except `enabled` (plus an optional
		// `slug` rename). The form in edit mode never emits `enabled`, but strip it
		// defensively.
		const { enabled: _enabled, ...rest } = payload;
		void _enabled;
		const body: ServerUpdate = rest;
		// Only admins may send owner_id, and only when it actually changed — a
		// member's PATCH must not carry the field at all (the backend 403s it).
		if (canReassign && (ownerChoice || null) !== (server.owner_id ?? null)) {
			body.owner_id = ownerChoice || null;
		}
		try {
			await updateServer(server.id, body);
			form.markSaved(snapshot);
			if ('owner_id' in body) server.owner_id = body.owner_id;
			await goto(`/server/${server.id}`);
			saving = false;
		} catch (err) {
			saveError = errorMessage(err);
			saving = false;
		}
	}

	$effect(() => {
		void id;
		load();
	});
</script>

<section class="mx-auto flex w-full max-w-2xl flex-col gap-7">
	<!-- Back -->
	<a
		href={`/server/${id}`}
		class="inline-flex items-center gap-1.5 self-start text-sm text-[var(--color-ink-muted)] transition hover:text-[var(--color-ink)]"
	>
		<svg
			class="size-4"
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			stroke-width="2"
			stroke-linecap="round"
			stroke-linejoin="round"
			aria-hidden="true"
		>
			<path d="M19 12H5M12 19l-7-7 7-7" />
		</svg>
		Back to server
	</a>

	{#if loadState === 'loading'}
		<div
			class="flex items-center justify-center gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] px-6 py-20 text-sm text-[var(--color-ink-muted)]"
		>
			<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
				<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
				<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
			</svg>
			Loading…
		</div>
	{:else if loadState === 'error'}
		<div
			class="flex flex-col items-center gap-4 rounded-[var(--radius-card)] border border-dashed border-[var(--color-line-strong)] bg-[var(--color-surface)] px-6 py-16 text-center"
		>
			<p class="text-base font-semibold text-[var(--color-ink)]">Couldn't load this server</p>
			<p class="max-w-sm font-mono text-xs text-[var(--color-state-failed)]">{loadError}</p>
			<button
				type="button"
				onclick={load}
				class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-2 text-sm font-medium text-[var(--color-ink)] transition hover:border-[var(--color-line-strong)]"
			>
				Retry
			</button>
		</div>
	{:else if server && initial}
		{@const sid = server.id}
		<div>
			<h1 class="text-2xl font-semibold tracking-tight text-[var(--color-ink)]">
				Edit {server.name}
			</h1>
			{#if server.enabled}
				<p class="mt-1 text-sm text-[var(--color-ink-muted)]">
					Saving restarts the server when you change its launch configuration.
				</p>
			{/if}
		</div>

		{#if server.execution === 'detached'}
			<div class="space-y-1 text-sm">
				<p class="font-medium">Detached execution · {server.runner}</p>
				{#if server.missing_bindings?.length}
					<p role="status">Missing bindings: {server.missing_bindings.join(', ')}. Enter values under
						{['remote', 'openapi', 'graphql'].includes(server.runner) ? 'Headers' : 'Environment'} before starting this Server.</p>
				{/if}
			</div>
		{/if}

		{#if server.runner === 'publication'}
			{#await definition(server.source, sid)}
				<p>Loading authored content…</p>
			{:then saved}
				<p class="text-sm font-medium">Plugin-backed execution · {saved.id}</p>
				{#if saved.missing_dependencies?.length}
					<p role="status">Missing pinned dependencies: {saved.missing_dependencies.join(', ')}.
						{#if saved.upgrade}
							Preview the approved upgrade or restore the pinned versions to start this revision.
						{:else}
							Restore their approved versions to preview or start this Server.
						{/if}
					</p>
				{/if}
				{#if saved.unavailable_steps?.length}
					<p role="status">Unavailable workflow steps: {saved.unavailable_steps.join(', ')}</p>
				{/if}
				{#key saved.revision}<PublicationEditor {saved} serverId={sid} />{/key}
			{:catch err}
				<p role="alert">{errorMessage(err)}</p>
			{/await}
		{/if}

		<ServerForm
			bind:this={form}
			mode="edit"
			{initial}
			oauthHasSecret={server.oauth_has_client_secret}
			busy={saving}
			error={saveError}
			submitLabel="Save changes"
			onsubmit={handleSave}
			oncancel={() => goto(`/server/${sid}`)}
		>
			{#snippet generalExtra()}
				<!-- Owner: page-owned (admins only), shown with the identity fields. -->
				{#if canReassign && (usersList.length > 0 || server?.owner_id)}
					<div class="flex flex-col gap-2">
						<label for="server-owner" class="text-sm font-medium text-[var(--color-ink)]">
							Owner
						</label>
						<select
							id="server-owner"
							bind:value={ownerChoice}
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)] sm:self-start"
						>
							<option value="">Admin-owned</option>
							{#each usersList as u (u.id)}
								<option value={u.id}>{u.name} ({u.role})</option>
							{/each}
						</select>
						<p class="text-xs text-[var(--color-ink-dim)]">
							Who sees and manages this server. Reassigning revokes the former owner's tokens
							for it. Applied when you save.
						</p>
					</div>
				{/if}
			{/snippet}
		</ServerForm>
	{/if}
</section>
