<script lang="ts">
	import { beforeNavigate, goto } from '$app/navigation';
	import { page } from '$app/state';
	import { SvelteSet } from 'svelte/reactivity';
	import {
		disableServer, enableServer, errorMessage, getAuthStatus, getInstanceUsage, listServers, restartServer
	} from '#lib/api.js';
	import { getConsoleUser } from '#lib/consoleAuth.js';
	import { serverLabel } from '#lib/serverLabel.js';
	import {
		PROBLEM_STATES,
		RUNNER_LABEL,
		RUNNERS,
		STATE_FILTERS,
		filterServers,
		filterState,
		isFiltered,
		ownerOptions,
		parseQuery,
		serializeQuery,
		sortServers,
		type ServerQuery,
		type SortKey,
		type StateFilter
	} from '#lib/serverFilter.js';
	import { pollingInterval } from '#lib/startup.js';
	import type { AuthUser, Runner, ServerSummary } from '#lib/types.js';
	import NotebookReview from '#lib/components/NotebookReview.svelte';
	import ServerRow from '#lib/components/ServerRow.svelte';
	import { flashToast } from '#lib/toast.svelte.js';

	type LoadState = 'loading' | 'ready' | 'error';

	const reviewId = $derived(page.url.searchParams.get('review'));
	let servers = $state<ServerSummary[]>([]);
	let loadState = $state<LoadState>('loading');

	// Search, filter and sort live in the URL query, so a filtered view can be
	// linked and survives a reload, and every control reads it from there. The
	// search box keeps its own copy so the landing of an older keystroke's
	// navigation can't rewrite what's being typed; it adopts the URL's text
	// whenever none of its own navigations are in flight (the logo, back/forward,
	// a link).
	const query = $derived(parseQuery(page.url.searchParams));
	let search = $state(parseQuery(page.url.searchParams).q);
	let ownNavigations = 0;
	$effect(() => {
		const q = query.q;
		if (ownNavigations === 0) search = q;
	});
	const readUser = getConsoleUser();
	let initialUser = $state<AuthUser | null>(null);
	const me = $derived(readUser ? readUser() : initialUser);
	const isAdmin = $derived(me?.role === 'admin');
	// Offered to admins only, and only when there's more than one owner to pick.
	const owners = $derived(isAdmin ? ownerOptions(servers, me?.id ?? null) : []);
	// Members only see their own servers, and an owner that isn't on offer is ignored.
	const owner = $derived(owners.some((o) => o.value === query.owner) ? query.owner : '');
	const effective = $derived<ServerQuery>({ ...query, q: search, owner });
	const filtering = $derived(isFiltered(effective));

	// "Most used" needs the instance usage rollup: one request, made only when picked.
	let weeklyCalls = $state<Record<string, number> | null>(null);
	$effect(() => {
		if (query.sort !== 'used' || weeklyCalls !== null) return;
		weeklyCalls = {};
		getInstanceUsage(7)
			.then((u) => (weeklyCalls = Object.fromEntries(u.servers.map((r) => [r.server_id, r.tool_calls]))))
			.catch(() => flashToast('Could not load usage, so most used falls back to name.'));
	});

	// The one-day rollup is scoped to the viewer and includes quiet servers. Refresh
	// it independently so an expensive aggregation cannot hold up lifecycle polling.
	let dailyCalls = $state<Record<string, number>>({});
	const hasServers = $derived(servers.length > 0);
	$effect(() => {
		if (!hasServers) return;
		let cancelled = false;
		let timer: ReturnType<typeof setTimeout>;
		async function refresh() {
			try {
				const usage = await getInstanceUsage(1);
				if (!cancelled) dailyCalls = Object.fromEntries(usage.servers.map((s) => [s.server_id, s.tool_calls]));
			} catch {
				if (!cancelled) dailyCalls = {};
			} finally {
				if (!cancelled) timer = setTimeout(refresh, 60_000);
			}
		}
		void refresh();
		return () => {
			cancelled = true;
			clearTimeout(timer);
		};
	});

	const visible = $derived(
		sortServers(filterServers(servers, effective, me?.id ?? null), query.sort, weeklyCalls ?? {})
	);
	const scope = $derived(me ? JSON.stringify([me.id, me.role]) : null);
	const selectable = $derived(visible.filter((server) =>
		isAdmin || (me?.id != null && server.owner_id === me.id)
	));
	const selectableIds = $derived(new Set(selectable.map((server) => server.id)));
	let selection = $state<{ scope: string | null; ids: string[]; anchor: string | null }>({
		scope: null, ids: [], anchor: null
	});
	const checkedIds = $derived(new Set(selection.scope === scope ? selection.ids : []));
	const selected = $derived(selectable.filter((server) => checkedIds.has(server.id)));
	const operations = [
		{ label: 'Start', enabled: false, request: enableServer },
		{ label: 'Stop', enabled: true, request: disableServer },
		{ label: 'Restart', enabled: true, request: restartServer }
	] as const;
	const available = $derived(selected.length
		? operations.filter((operation) => selected.every((server) => server.enabled === operation.enabled))
		: []);
	type Operation = (typeof operations)[number];
	type Outcome = 'pending' | 'accepted' | 'failed' | 'skipped';
	type BatchReport = {
		scope: string;
		label: Operation['label'];
		rows: { id: string; name: string; outcome: Outcome; detail?: string }[];
	};

	const rowPending = new SvelteSet<string>();
	let pending = $state(new Set<string>());
	const bulkBusy = $derived(pending.size > 0);
	let report = $state<BatchReport>();
	const visibleReport = $derived(report?.scope === scope ? report : undefined);

	beforeNavigate((navigation) => {
		if (!bulkBusy || !visibleReport) return;
		// Same-page filters stay usable, and an expired session still reaches sign-in.
		const destination = navigation.to?.url.pathname;
		if (!navigation.willUnload && destination === page.url.pathname) return;
		if (navigation.type === 'goto' && destination === '/login') return;
		navigation.cancel();
		if (navigation.type !== 'leave') {
			flashToast('Wait for the bulk server actions to finish before leaving.', 'info');
		}
	});

	async function runBulk(operation: Operation) {
		if (bulkBusy || !scope || !available.includes(operation)) return;
		const actor = scope;
		const targets: BatchReport['rows'] = selected.map((server) => {
			const name = serverLabel(server, selectable);
			return rowPending.has(server.id)
				? { id: server.id, name, outcome: 'skipped', detail: 'A server action is already in progress.' }
				: { id: server.id, name, outcome: 'pending' };
		});
		report = { scope: actor, label: operation.label, rows: targets };
		pending = new Set(targets.filter(row => row.outcome === 'pending').map(row => row.id));
		try {
			for (const row of report.rows) {
				if (pollingStopped || scope !== actor) break;
				if (row.outcome === 'skipped') continue;
				// An earlier request may have waited while the view or the server changed.
				const current = selectable.find((server) => server.id === row.id);
				const checked = checkedIds.has(row.id);
				if (!current || !checked || current.enabled !== operation.enabled) {
					row.outcome = 'skipped';
					if (!current) row.detail = 'Server left the current view.';
					else if (!checked) row.detail = 'Selection changed.';
					else row.detail = 'Server state changed.';
					continue;
				}
				try {
					const next = await operation.request(row.id);
					if (pollingStopped || scope !== actor) break;
					applyUpdate(next);
					row.outcome = 'accepted';
				} catch (error) {
					if (pollingStopped || scope !== actor) break;
					row.outcome = 'failed';
					row.detail = errorMessage(error);
				}
			}
		} finally {
			pending = new Set();
		}
	}

	function clearSelection() {
		selection = { scope, ids: [], anchor: null };
	}

	$effect(() => {
		if (selection.scope !== scope) {
			report = undefined;
			clearSelection();
			return;
		}
		const ids = selection.ids.filter((id) => selectableIds.has(id));
		const anchor = selection.anchor && selectableIds.has(selection.anchor) ? selection.anchor : null;
		if (ids.length !== selection.ids.length || anchor !== selection.anchor) {
			selection = { scope, ids, anchor };
		}
	});

	function selectRow(id: string, checked: boolean, range: boolean) {
		const end = selectable.findIndex((server) => server.id === id);
		if (end < 0) return;
		const anchor = selection.scope === scope ? selection.anchor : null;
		const start = range ? selectable.findIndex((server) => server.id === anchor) : -1;
		const from = start < 0 ? end : Math.min(start, end);
		const until = start < 0 ? end : Math.max(start, end);
		const ids = new Set(checkedIds);
		for (const server of selectable.slice(from, until + 1)) {
			if (checked) ids.add(server.id);
			else ids.delete(server.id);
		}
		selection = { scope, ids: [...ids], anchor: start < 0 ? id : anchor };
	}

	// Each state's count under every other filter, so a chip says what picking it shows.
	const stateCounts = $derived.by(() => {
		const counts = Object.fromEntries(STATE_FILTERS.map((st) => [st, 0])) as Record<
			StateFilter,
			number
		>;
		for (const s of filterServers(servers, { ...effective, states: [] }, me?.id ?? null)) {
			counts[filterState(s)] += 1;
		}
		return counts;
	});
	const runnerChoices = $derived.by(() => {
		const matching = filterServers(servers, { ...effective, runners: [] }, me?.id ?? null);
		const runners = new Set(matching.map((s) => s.runner));
		return RUNNERS.filter((r) => runners.has(r));
	});
	const problemsOn = $derived(PROBLEM_STATES.every((st) => query.states.includes(st)));

	const STATE_LABEL: Record<StateFilter, string> = {
		running: 'Running',
		idle: 'Idle',
		starting: 'Starting',
		unhealthy: 'Unhealthy',
		failed: 'Failed',
		stopped: 'Stopped'
	};
	const SORT_LABEL: Record<SortKey, string> = {
		name: 'Name',
		state: 'State, problems first',
		tools: 'Tool count',
		added: 'Recently added',
		used: 'Most used (7 days)'
	};

	function setQuery(next: Partial<ServerQuery>) {
		const url = `${page.url.pathname}${serializeQuery({ ...query, q: search, ...next })}`;
		// SvelteKit 3: `replace` is the old replaceState, `reset: false` keeps focus and scroll.
		ownNavigations += 1;
		void goto(url, { replace: true, reset: false }).finally(() => {
			ownNavigations -= 1;
			if (ownNavigations === 0) search = parseQuery(page.url.searchParams).q;
		});
	}

	function toggle<T>(list: T[], items: readonly T[], on: boolean): T[] {
		const rest = list.filter((v) => !items.includes(v));
		return on ? rest : [...rest, ...items];
	}

	function clearFilters() {
		search = '';
		setQuery({ q: '', states: [], runners: [], owner: '' });
	}

	const runningCount = $derived(
		servers.filter((s) => filterState(s) === 'running').length
	);

	const attentionCount = $derived(servers.filter((s) => PROBLEM_STATES.includes(filterState(s))).length);

	let loadInFlight = false;
	let mutationRevision = 0;
	let pollTimer: ReturnType<typeof setTimeout> | undefined;
	let pollingStopped = false;

	async function load(silent = false) {
		if (loadInFlight) return;
		loadInFlight = true;
		const revision = mutationRevision;
		if (!silent) loadState = 'loading';
		try {
			const result = await listServers();
			if (revision !== mutationRevision) return;
			servers = result;
			loadState = 'ready';
		} catch (err) {
			if (!silent) {
				loadState = 'error';
				const detail = err instanceof Error ? err.message : 'Unknown error';
				flashToast(`Could not reach the backend — ${detail}`);
			}
		} finally {
			loadInFlight = false;
		}
	}

	function schedulePoll() {
		clearTimeout(pollTimer);
		if (pollingStopped) return;
		pollTimer = setTimeout(async () => {
			await load(true);
			schedulePoll();
		}, pollingInterval(servers));
	}

	// Replace a single server in-place after a toggle returns its fresh state.
	function applyUpdate(next: ServerSummary) {
		mutationRevision += 1;
		servers = servers.map((s) => (s.id === next.id ? next : s));
		schedulePoll();
	}

	// Drop a server from the list after it's deleted from a row's menu.
	function removeServer(id: string) {
		mutationRevision += 1;
		const removed = servers.find((s) => s.id === id);
		servers = servers.filter((s) => s.id !== id);
		flashToast(removed ? `Deleted ${removed.name}` : 'Server deleted');
		schedulePoll();
	}

	$effect(() => {
		if (!readUser) {
			getAuthStatus()
				.then((status) => (initialUser = status.user))
				.catch(() => undefined);
		}
	});

	$effect(() => {
		pollingStopped = false;
		void load().finally(schedulePoll);
		return () => {
			pollingStopped = true;
			clearTimeout(pollTimer);
		};
	});

	// The OAuth callback's failure redirect lands HERE (`/?oauth=error` — a fixed,
	// literal target; see backend/app/api/auth.py). The popup flow consumes it via the
	// root layout before this page ever shows, but the full-tab fallback (popup blocked,
	// or a cross-origin callback) arrives as a regular navigation — surface the failure
	// instead of silently dumping the operator on the server list, then strip the query
	// so a refresh doesn't re-toast.
	$effect(() => {
		void page.url.search;
		if (page.url.searchParams.get('oauth') !== 'error') return;
		const reason = page.url.searchParams.get('reason');
		flashToast(reason ? `OAuth failed: ${reason}` : 'OAuth sign-in failed.');
		void goto('/', { replaceState: true, reset: false });
	});
</script>

<section class="flex flex-col gap-6">
	{#if reviewId}
		{#key reviewId}<NotebookReview operationId={reviewId} />{/key}
	{/if}
	<!-- Page heading -->
	<div class="flex flex-wrap items-end justify-between gap-4">
		<div>
			<h1 class="text-2xl font-semibold tracking-tight text-[var(--color-ink)]">
				Servers
			</h1>
			<p class="mt-1 text-sm text-[var(--color-ink-muted)]">
				{#if loadState === 'ready'}
					{servers.length} {servers.length === 1 ? 'server' : 'servers'} · {runningCount} running · {attentionCount} {attentionCount === 1 ? 'needs' : 'need'} attention
				{:else}
					Manage your MCP servers
				{/if}
			</p>
		</div>

		{#if hasServers}
			<a
				href="/add"
				class="inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-accent)] px-3 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)]"
			>
				<svg
					class="size-4"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2.5"
					stroke-linecap="round"
					aria-hidden="true"
				>
					<path d="M12 5v14M5 12h14" />
				</svg>
				Add server
			</a>
		{/if}
	</div>

	<!-- Content states -->
	{#if loadState === 'loading'}
		<div aria-label="Loading servers" class="grid gap-1">
			{#each Array(6) as _, i (i)}
				<div
					class="h-14 animate-pulse rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)]"
				></div>
			{/each}
		</div>
	{:else if loadState === 'error'}
		<div
			class="flex flex-col items-center justify-center gap-4 rounded-[var(--radius-card)] border border-dashed border-[var(--color-line-strong)] px-6 py-16 text-center"
		>
			<div
				class="flex size-12 items-center justify-center rounded-full border border-[color-mix(in_oklab,var(--color-state-failed)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-state-failed)_12%,transparent)]"
			>
				<svg
					class="size-5 text-[var(--color-state-failed)]"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M12 9v4M12 17h.01" />
					<path
						d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"
					/>
				</svg>
			</div>
			<div class="space-y-1">
				<p class="text-base font-semibold text-[var(--color-ink)]">
					Backend unreachable
				</p>
				<p class="mx-auto max-w-sm text-sm text-[var(--color-ink-muted)]">
					mcpelevator couldn't load your servers. The backend may not be running
					yet — start it and try again.
				</p>
			</div>
			<button
				type="button"
				onclick={() => load()}
				class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-2 text-sm font-medium text-[var(--color-ink)] transition active:translate-y-px hover:border-[var(--color-line-strong)]"
			>
				Retry
			</button>
		</div>
	{:else if servers.length === 0}
		<!-- Empty state -->
		<div
			class="flex flex-col items-center justify-center gap-5 rounded-[var(--radius-card)] border border-dashed border-[var(--color-line-strong)] bg-[var(--color-surface)] px-6 py-20 text-center"
		>
			<div class="space-y-2">
				<h2 class="text-lg font-semibold text-[var(--color-ink)]">
					No servers yet
				</h2>
				<p class="mx-auto max-w-md text-sm text-[var(--color-ink-muted)]">
					Add an MCP server and mcpelevator will run it for you, exposing it over
					MCP and REST with health monitoring built in.
				</p>
			</div>
			<div class="flex flex-col items-center gap-3 sm:flex-row">
				<a
					href="/catalog"
					class="inline-flex items-center gap-2 rounded-lg bg-[var(--color-accent)] px-5 py-2.5 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)]"
				>
					<svg
						class="size-4"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2.5"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<circle cx="11" cy="11" r="8" />
						<path d="m21 21-4.3-4.3" />
					</svg>
					Browse the catalog
				</a>
				<a
					href="/add"
					class="inline-flex items-center gap-2 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-5 py-2.5 text-sm font-semibold text-[var(--color-ink)] transition active:translate-y-px hover:border-[var(--color-line-strong)]"
				>
					<svg
						class="size-4"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2.5"
						stroke-linecap="round"
						aria-hidden="true"
					>
						<path d="M12 5v14M5 12h14" />
					</svg>
					Add manually
				</a>
			</div>
		</div>
	{:else}
		<!-- Search, filter and sort -->
		<div class="flex flex-col gap-3">
			<div class="flex flex-col gap-2 sm:flex-row">
				<label for="server-search" class="sr-only">Search servers</label>
				<input
					id="server-search"
					type="search"
					value={search}
					oninput={(e) => {
						search = e.currentTarget.value;
						setQuery({ q: search });
					}}
					placeholder="Search name, slug, runner or tool"
					autocomplete="off"
					spellcheck="false"
					class="min-w-0 flex-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				<div class="flex gap-2">
					{#if owners.length > 1}
						<label for="server-owner" class="sr-only">Owner</label>
						<select
							id="server-owner"
							value={owner}
							onchange={(e) => setQuery({ owner: e.currentTarget.value })}
							class="min-w-0 flex-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)] sm:flex-none"
						>
							<option value="">Any owner</option>
							{#each owners as o (o.value)}
								<option value={o.value}>{o.label}</option>
							{/each}
						</select>
					{/if}
					<label for="server-sort" class="sr-only">Sort by</label>
					<select
						id="server-sort"
						value={query.sort}
						onchange={(e) => setQuery({ sort: e.currentTarget.value as SortKey })}
						class="min-w-0 flex-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)] sm:flex-none"
					>
						{#each Object.entries(SORT_LABEL) as [value, label] (value)}
							<option {value}>Sort: {label}</option>
						{/each}
					</select>
				</div>
			</div>

			<div role="group" aria-label="Filter by state" class="flex flex-wrap gap-1.5">
				{#if stateCounts.failed + stateCounts.unhealthy > 0}
					<button
						type="button"
						aria-pressed={problemsOn}
						onclick={() => setQuery({ states: toggle(query.states, PROBLEM_STATES, problemsOn) })}
						class="nav-item h-8 px-2.5 text-xs"
					>
						Problems
						<span class="tabular-nums text-[var(--color-ink-dim)]"
							>{stateCounts.failed + stateCounts.unhealthy}</span
						>
					</button>
				{/if}
				{#each STATE_FILTERS.filter((st) => stateCounts[st] > 0) as st (st)}
					{@const on = query.states.includes(st)}
					<button
						type="button"
						aria-pressed={on}
						onclick={() => setQuery({ states: toggle(query.states, [st], on) })}
						class="nav-item h-8 px-2.5 text-xs"
					>
						<span
							class="size-1.5 rounded-full"
							style="background-color: var(--color-state-{st});"
							aria-hidden="true"
						></span>
						{STATE_LABEL[st]}
						<span class="tabular-nums text-[var(--color-ink-dim)]">{stateCounts[st]}</span>
					</button>
				{/each}
			</div>

			{#if runnerChoices.length > 1 || (runnerChoices.length && query.runners.length)}
				<div role="group" aria-label="Filter by runner" class="flex flex-wrap gap-1.5">
					{#each runnerChoices as r (r)}
						{@const on = query.runners.includes(r)}
						<button
							type="button"
							aria-pressed={on}
							onclick={() => setQuery({ runners: toggle<Runner>(query.runners, [r], on) })}
							class="nav-item h-8 px-2.5 font-mono text-[11px]"
						>
							{RUNNER_LABEL[r]}
						</button>
					{/each}
				</div>
			{/if}

			{#if filtering}
				<div
					class="flex min-h-8 items-center gap-3 text-xs text-[var(--color-ink-muted)]"
					aria-live="polite"
				>
					<span>{visible.length} of {servers.length} servers</span>
					<button
						type="button"
						onclick={clearFilters}
						class="rounded-md px-1.5 py-1 font-medium text-[var(--color-ink-muted)] underline-offset-2 transition hover:text-[var(--color-ink)] hover:underline"
					>
						Clear filters
					</button>
				</div>
			{/if}
		</div>

		<p class="sr-only" role="status">{selected.length ? `${selected.length} selected` : ''}</p>
		{#if selected.length}
			<div role="group" aria-label="Server selection" aria-busy={bulkBusy}
				class="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface p-3">
				<p class="text-sm font-semibold tabular-nums">{selected.length} selected</p>
				{#each available as operation (operation.label)}
					<button type="button" class="nav-item px-2.5 py-1.5 text-xs disabled:opacity-50"
						disabled={bulkBusy} onclick={() => runBulk(operation)}>{operation.label}</button>
				{:else}
					{#if !bulkBusy}
						<p class="text-xs text-ink-muted">Select either enabled or disabled servers for a shared action.</p>
					{/if}
				{/each}
				<button type="button" class="nav-item px-2.5 py-1.5 text-xs disabled:opacity-50"
					disabled={bulkBusy} onclick={clearSelection}>Clear selection</button>
			</div>
		{/if}

		{#if visibleReport}
			<section aria-label="Server action results" class="rounded-xl border border-line bg-surface">
				<div class="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
					<h2 class="text-sm font-semibold">{visibleReport.label} results</h2>
					<p role="status" class="text-xs text-ink-muted">
						{bulkBusy ? 'Applying requests…' : 'All requests processed.'}
					</p>
					<button type="button" class="nav-item px-2.5 py-1.5 text-xs disabled:opacity-50"
						disabled={bulkBusy} onclick={() => (report = undefined)}>Dismiss results</button>
				</div>
				<ul class="divide-y divide-line">
					{#each visibleReport.rows as row (row.id)}
						<li class="flex flex-wrap items-baseline gap-x-2 gap-y-1 px-4 py-2 text-xs">
							<span class="break-all font-semibold">{row.name}</span>
							{#if row.outcome === 'pending'}<span class="text-ink-muted">Pending</span>
							{:else if row.outcome === 'accepted'}<span class="text-state-running">Request accepted</span>
							{:else if row.outcome === 'failed'}<span class="text-state-failed">Failed</span>
							{:else}<span class="text-ink-muted">Skipped</span>
							{/if}
							{#if row.detail}<span class="break-words text-ink-muted">{row.detail}</span>{/if}
						</li>
					{/each}
				</ul>
			</section>
		{/if}

		<!-- Server table -->
		<h2 class="sr-only">{filtering ? 'Matching servers' : 'All servers'}</h2>
		{#if visible.length === 0}
			<div
				class="flex flex-col items-center justify-center gap-4 rounded-[var(--radius-card)] border border-dashed border-[var(--color-line-strong)] px-6 py-16 text-center"
			>
				<p class="text-sm text-[var(--color-ink-muted)]">No servers match these filters.</p>
				<button
					type="button"
					onclick={clearFilters}
					class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-2 text-sm font-medium text-[var(--color-ink)] transition active:translate-y-px hover:border-[var(--color-line-strong)]"
				>
					Clear filters
				</button>
			</div>
		{:else}
			<div class="server-list rounded-xl border border-line bg-surface">
				<table aria-label="Servers" class="w-full border-collapse text-left">
					<thead>
						<tr>
							<th scope="col">Server</th>
							<th scope="col">State</th>
							<th scope="col">Runner</th>
							<th scope="col">Tools</th>
							<th scope="col">Calls · 24h</th>
							<th scope="col">Auth</th>
							<th scope="col" class="text-right">Actions</th>
						</tr>
					</thead>
					<tbody>
						{#each visible as server (server.id)}
							<ServerRow
								{server}
								dailyCalls={dailyCalls[server.id]}
								lifecyclePending={pending.has(server.id) || rowPending.has(server.id)}
								onLifecyclePending={(busy) => {
									if (busy) rowPending.add(server.id);
									else rowPending.delete(server.id);
								}}
								onchange={applyUpdate}
								ondelete={removeServer}
								onerror={flashToast}
							>
								{#snippet selection()}
									{#if selectableIds.has(server.id)}
										<label class="flex size-9 shrink-0 items-center justify-center rounded-lg hover:bg-surface-2">
											<input
												type="checkbox"
												class="size-4 accent-accent"
												aria-label={`Select ${serverLabel(server, selectable)}`}
												checked={checkedIds.has(server.id)}
												disabled={bulkBusy}
												onclick={(event) => selectRow(server.id, event.currentTarget.checked, event.shiftKey)}
												onkeydown={(event) => {
													if (event.key !== ' ' || !event.shiftKey) return;
													event.preventDefault();
													if (!event.repeat) selectRow(server.id, !event.currentTarget.checked, true);
												}}
											/>
										</label>
									{/if}
								{/snippet}
							</ServerRow>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	{/if}
	<details class="text-sm">
		<summary class="cursor-pointer">Open a notebook edit review</summary>
		<form action="/" method="get" class="mt-2 flex flex-wrap items-end gap-2">
			<label>Operation ID
				<input name="review" required pattern="[A-Za-z0-9_\-]+" class="block rounded-lg border border-[var(--color-line)] px-3 py-2" />
			</label>
			<button class="rounded-lg border border-[var(--color-line)] px-3 py-2">Open review</button>
		</form>
	</details>
</section>

<style>
	.server-list { container: servers / inline-size; }
	th { padding: 0.65rem 0.5rem; font-size: 0.75rem; color: var(--color-ink-muted); font-weight: 600; }
	th:first-child { padding-inline-start: 1rem; }
	th:last-child { padding-inline-end: 1rem; }
	@container servers (max-width: 54rem) {
		table, tbody { display: block; }
		thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
	}
</style>
