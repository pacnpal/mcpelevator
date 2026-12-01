<script lang="ts">
	import { on } from 'svelte/events';
	import { goto } from '$app/navigation';
	import { guardServerDraft } from '#lib/serverEditGuard.js';
	import { page } from '$app/state';
	import {
		ApiError,
		clearServerCache,
		cloneServer,
		deleteServer,
		disconnectOauth,
		downloadMcpb,
		errorMessage,
		getServer,
		getServerUsage,
		startOauth,
		updateServer
	} from '#lib/api.js';
	import { listenForOauthResult, openOauthPopup, popupCanRelay } from '#lib/oauthPopup.js';
	import {
		formatCountdown,
		formatElapsed,
		hasActiveStartup,
		IDLE_SERVER_MESSAGE,
		pollingInterval,
		startupPhaseLabel,
		startupProgress
	} from '#lib/startup.js';
	import { HIDDEN_ENV } from '#lib/types.js';
	import type { ServerDetail, ServerTool, ServerUsage, ToolOverride } from '#lib/types.js';
	import { effectiveWindowDays, toolBadge } from '#lib/usage.js';
	import AccountSetup from '#lib/components/AccountSetup.svelte';
	import DashboardSlots from '#lib/components/DashboardSlots.svelte';
	import ConnectionCheck from '#lib/components/ConnectionCheck.svelte';
	import ConnectPanel from '#lib/components/ConnectPanel.svelte';
	import CopyButton from '#lib/components/CopyButton.svelte';
	import DetachedDefinitionActions from '#lib/components/DetachedDefinitionActions.svelte';
	import CopyMenu from '#lib/components/CopyMenu.svelte';
	import StartupFloors from '#lib/components/StartupFloors.svelte';
	import { getConsoleUser } from '#lib/consoleAuth.js';
	import { endpointReach } from '#lib/endpoint.js';
	import LogViewer from '#lib/components/LogViewer.svelte';
	import RestartButton from '#lib/components/RestartButton.svelte';
	import RunnerBadge from '#lib/components/RunnerBadge.svelte';
	import ServerActionButton from '#lib/components/ServerActionButton.svelte';
	import ServerLibrary from '#lib/components/ServerLibrary.svelte';
	import ServerSkills from '#lib/components/ServerSkills.svelte';
	import StatePill from '#lib/components/StatePill.svelte';
	import ToolLabelModal from '#lib/components/ToolLabelModal.svelte';
	import ToolRunner from '#lib/components/ToolRunner.svelte';
	import NotebookPlayground from '#lib/components/NotebookPlayground.svelte';
	import SavedPlaygroundCases from '#lib/components/SavedPlaygroundCases.svelte';
	import UsageChart from '#lib/components/UsageChart.svelte';
	import { flashToast } from '#lib/toast.svelte.js';
	import { quoteIfNeeded, withPin } from '#lib/uvxPin.js';

	type LoadState = 'loading' | 'ready' | 'error';

	const id = $derived(page.params.id ?? '');
	const sections = ['Overview', 'Tools', 'Skills', 'Usage', 'Logs', 'Settings'] as const;
	const section = $derived(
		sections.find(name => name.toLowerCase() === page.url.searchParams.get('tab')) ?? 'Overview'
	);
	// Lazily mount interactive panels and retain their results when a tab is hidden.
	let toolsFor = $state<string>();
	let diagnosisFor = $state<string>();
	$effect(() => {
		if (section === 'Tools') toolsFor = id;
		if (section === 'Overview') diagnosisFor = id;
	});

	function sectionHref(name: typeof sections[number], hash = '') {
		const url = new URL(page.url.href);
		if (name === 'Overview') url.searchParams.delete('tab');
		else url.searchParams.set('tab', name.toLowerCase());
		url.hash = hash;
		return url.pathname + url.search + url.hash;
	}

	let endpoints = $state<HTMLElement>();
	const connectRequested = $derived(page.url.hash === '#connect');
	$effect(() => {
		// A direct link loads server data after the router has looked for the fragment.
		if (connectRequested && endpoints) endpoints.scrollIntoView();
	});

	let server = $state<ServerDetail | null>(null);
	let loadState = $state<LoadState>('loading');
	let loadError = $state<string | null>(null);

	// Lifecycle ops in flight, owned by the buttons that run them (bound below). Tool
	// edits, a clone, and the status poll all gate on these: each bounces the bridge, so
	// they must not race one another.
	let busy = $state(false); // start/stop/retry
	let restarting = $state(false);
	// Declared with the other lifecycle flags, not with the OAuth block below, because
	// `toolEditsBlocked` reads it: a disconnect restarts the server like the rest.
	let oauthBusy = $state(false); // authorize / disconnect in flight
	let deleting = $state(false);
	let confirmDelete = $state(false);
	// Clearing the cache stops (and, if enabled, restarts) the server, so it sits in the
	// same interlock as the other bridge-bouncing ops.
	let clearingCache = $state(false);
	let confirmClearCache = $state(false);
	let cloning = $state(false);

	let pendingLoad: { id: string } | null = null;
	let mutationRevision = 0;

	async function load(silent = false) {
		// Capture the id this request is for. A clone navigates /server/[id] ->
		// /server/[id] (same route, reused component), so an in-flight request from
		// the source page (initial load or silent poll) can resolve *after* the
		// copy's load — drop it instead of clobbering `server` with the source.
		const requestedId = id;
		if (pendingLoad?.id === requestedId) return;
		const request = {id: requestedId};
		pendingLoad = request;
		const revision = mutationRevision;
		if (!silent) loadState = 'loading';
		try {
			const result = await getServer(requestedId);
			if (requestedId !== id || pendingLoad !== request) return;
			// An action returned newer state for THIS server; one for a server the page has
			// since left is no reason to drop it (that would strand the spinner).
			if (revision !== mutationRevision && server?.id === requestedId) {
				// That newer state is on screen already, so the page is ready: a discarded
				// non-silent load must not leave the spinner up (e.g. A -> B -> A while A's
				// cache clear was in flight, which then landed before A's reload).
				if (!silent) {
					loadState = 'ready';
					loadError = null;
				}
				return;
			}
			server = result;
			loadState = 'ready';
			loadError = null;
		} catch (err) {
			if (requestedId !== id || pendingLoad !== request) return;
			const lostAccess = err instanceof ApiError && [401, 403, 404].includes(err.status);
			if (lostAccess) server = null;
			if (!silent || lostAccess) {
				loadState = 'error';
				loadError = errorMessage(err);
			}
		} finally {
			if (pendingLoad === request) pendingLoad = null;
		}
	}

	const activeStartup = $derived(server ? hasActiveStartup(server) : false);
	const startup = $derived(server?.startup_status ?? null);
	const startupElapsed = $derived(startup ? formatElapsed(startup.activation_started_at) : null);
	const startupCountdown = $derived(
		startup ? formatCountdown(startup.next_retry_at ?? startup.deadline_at) : null
	);
	const terminalFailure = $derived(
		!!server && !activeStartup && (server.state === 'failed' || server.state === 'unhealthy')
	);
	const priorityLogs = $derived(activeStartup || terminalFailure);

	// The first readiness probes usually fail while the child is still booting, and
	// the backend reports each one as the startup message. Shown at once, a normal
	// start reads as a failure, so a readiness message waits until the phase has run
	// for a few seconds (or this is a retry) before it's worth the operator's eye.
	const PROBE_GRACE_MS = 8000;
	// A timer, not Date.now() in a $derived: elapsed time isn't a reactive
	// dependency, so the grace must end even when no poll lands to re-derive it.
	const phaseKey = $derived(startup ? `${server?.id}:${startup.attempt}:${startup.phase}` : '');
	let graceOver = $state(false);
	$effect(() => {
		void phaseKey;
		graceOver = false;
		const timer = setTimeout(() => (graceOver = true), PROBE_GRACE_MS);
		return () => clearTimeout(timer);
	});
	const startupMessageShown = $derived(
		!!startup?.message &&
			(startup.phase !== 'readiness' || startup.attempt > 1 || graceOver)
	);

	const ready = $derived(server?.state === 'running' && !activeStartup);
	let readyShown = $state(false);
	let revealDoors = $state(false);
	let visitedServer: string | undefined;
	let wasReady = false;
	let revealed = false;
	$effect(() => {
		// The router reuses this page. A late response from the previous Server
		// must not consume the first reveal for the one being opened.
		const nowReady = server?.id === id && ready;
		if (visitedServer !== id) {
			visitedServer = id;
			revealed = false;
		} else if (wasReady === nowReady) return;
		wasReady = nowReady;
		readyShown = nowReady;
		revealDoors = nowReady && !revealed && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
		if (nowReady) revealed = true;
	});
	const showReady = $derived(ready && readyShown);
	const readyUrl = $derived(server?.urls.mcp ?? server?.urls.rest);
	const toolCount = $derived(server?.tools_count ?? server?.tools.length ?? 0);
	const readUser = getConsoleUser();
	const isAdmin = $derived(readUser?.()?.role === 'admin');
	const reach = $derived(endpointReach(server?.urls.mcp));

	// One polite line for assistive tech: the visual state changes (pill, panel,
	// strip) are otherwise silent to a screen reader.
	const liveStatus = $derived.by(() => {
		if (!server) return '';
		if (activeStartup && startup) {
			const { position, attempt } = startupProgress(startup);
			return `${server.name}: ${[startupPhaseLabel(startup.phase), position, attempt].filter(Boolean).join(', ')}`;
		}
		if (showReady)
			return `${server.name} is ready, ${toolCount} tool${toolCount === 1 ? '' : 's'}.`;
		if (server.state === 'failed') return `${server.name} failed to start.`;
		return '';
	});

	let downloadingMcpb = $state(false);

	// Save the backend-generated .mcpb bundle (local stdio servers only). Fetched
	// with the bearer header, then handed to the browser as an object-URL download.
	async function saveMcpb() {
		if (!server || downloadingMcpb) return;
		// Capture the target before the await: clone reuses this component (same-route
		// nav), so `server` can change mid-download and must not rename the file.
		const { id: serverId, slug } = server;
		downloadingMcpb = true;
		try {
			const blob = await downloadMcpb(serverId);
			const url = URL.createObjectURL(blob);
			const a = document.createElement('a');
			a.href = url;
			a.download = `${slug}.mcpb`;
			a.click();
			URL.revokeObjectURL(url);
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			downloadingMcpb = false;
		}
	}

	// Per-tool policy: hiding (issue #105) and relabelling (issue #112). Both live on the
	// server row — `disabled_tools` and `tool_overrides` — and the bridge applies them to
	// every surface at once. Both are staged here as ONE bulk edit: `base*` is what's
	// persisted, `pending*` holds the operator's unsaved changes (null when in sync), and a
	// single **Apply** sends one PATCH → one bridge restart for the whole batch. That also
	// removes the concurrent-PATCH race a per-change apply had (only ever one write).
	//
	// A hidden tool drops out of discovery, and a renamed one is discovered under its NEW
	// name, so `server.tools` alone can't drive this list: rows are keyed by the UPSTREAM
	// name and reconciled with the discovered list in `toolRows`.
	const baseDisabled = $derived(new Set(server?.disabled_tools ?? []));
	let pendingDisabled = $state<Set<string> | null>(null);
	const effectiveDisabled = $derived(pendingDisabled ?? baseDisabled);

	// Null-prototype, for the same reason `setOverridePending` builds one: an upstream tool
	// may legally be named `constructor`, `toString` or `__proto__`, and on an ordinary
	// object a lookup for one of those answers from Object.prototype instead of missing —
	// so a tool named `constructor` with no override would read as renamed to "Object",
	// prefill the editor with it, and count toward collisions. Own properties only.
	const baseOverrides = $derived(
		Object.assign(
			Object.create(null) as Record<string, ToolOverride>,
			server?.tool_overrides ?? {}
		)
	);
	let pendingOverrides = $state<Record<string, ToolOverride> | null>(null);
	const effectiveOverrides = $derived(pendingOverrides ?? baseOverrides);

	let applyingTools = $state(false); // Apply PATCH + reload in flight
	// The tool the label dialog is open on, SNAPSHOT at open time — never re-derived from
	// live discovery. A background poll during a restart (another tab, a group action) can
	// answer with an empty tool list, and re-deriving would drop the row, unmount the
	// dialog, and take the operator's unsaved typing with it.
	let editing = $state<{ key: string; tool: ServerTool } | null>(null);
	const editingTool = $derived(editing?.key ?? null); // the open row, for the list's state

	function setsEqual(a: Set<string>, b: Set<string>): boolean {
		return a.size === b.size && [...a].every((x) => b.has(x));
	}

	// Compare a label field the way the backend normalizes it: trimmed, with blank and
	// absent treated alike — so clearing a field the server never had isn't a "change".
	function sameLabel(a: string | undefined, b: string | undefined): boolean {
		return (a ?? '').trim() === (b ?? '').trim();
	}

	function sameAliases(a: string[] | undefined, b: string[] | undefined): boolean {
		return [...(a ?? [])].sort().join('\n') === [...(b ?? [])].sort().join('\n');
	}

	function overridesEqual(
		a: Record<string, ToolOverride>,
		b: Record<string, ToolOverride>
	): boolean {
		const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
		return [...keys].every(
			(k) =>
				sameLabel(a[k]?.name, b[k]?.name) &&
				sameLabel(a[k]?.description, b[k]?.description) &&
				sameAliases(a[k]?.aliases, b[k]?.aliases)
		);
	}

	const toolChangesDirty = $derived(
		(pendingDisabled !== null && !setsEqual(pendingDisabled, baseDisabled)) ||
			(pendingOverrides !== null && !overridesEqual(pendingOverrides, baseOverrides))
	);

	guardServerDraft({
		leaving: (to) => toolChangesDirty && !(to?.origin === page.url.origin &&
			to.pathname === page.url.pathname && to.searchParams.get('tab') === 'tools'),
		discard: revertToolChanges
	});

	// Drop staged edits when the viewed server changes (this component is reused across
	// same-route navigations — clone, sidebar). Guarded so it doesn't loop on its own write.
	let toolFilter = $state('');
	let stagedForServerId: string | null = null;
	$effect(() => {
		const sid = server?.id ?? null;
		if (sid !== stagedForServerId) {
			stagedForServerId = sid;
			toolFilter = '';
			pendingDisabled = null;
			pendingOverrides = null;
			editing = null;
		}
	});

	type ToolRow = { key: string; tool: ServerTool; enabled: boolean; discovered: boolean };

	// One row per known tool, keyed by its UPSTREAM name: the discovered tools (in discovery
	// order) plus any name that is only known from the row — disabled, or overridden but not
	// currently discovered — appended, sorted. `enabled`/`override` reflect the STAGED state,
	// so the row shows where the operator has set things, while `tool` stays the live
	// discovered definition (description, schema, playground) as clients currently see it.
	//
	// Identity comes from `tool.upstream_name`, which the bridge stamps on a renamed tool —
	// NOT from reversing the rename map. An exposed name isn't unique: a stale override key
	// whose target happens to match a real upstream tool would re-identify that tool, and
	// the operator's edits would then be staged against the wrong one.
	//
	// `discovered` marks the rows backed by a live tool. The rest are names we only know
	// from the row, so nothing may treat them as tools that exist: no playground (every
	// call would fail as an unknown tool) and no claim on a name.
	const toolRows = $derived.by(() => {
		if (!server) return [] as ToolRow[];
		const seen = new Set<string>();
		const rows: ToolRow[] = [];
		for (const tool of server.tools) {
			const key = tool.upstream_name ?? tool.name;
			seen.add(key);
			rows.push({ key, tool, enabled: !effectiveDisabled.has(key), discovered: true });
		}
		const undiscovered = new Set([
			...baseDisabled,
			...(pendingDisabled ?? []),
			...Object.keys(baseOverrides),
			...Object.keys(pendingOverrides ?? {})
		]);
		for (const key of [...undiscovered].sort()) {
			if (seen.has(key)) continue;
			// Hidden (or a stale override key): synthesize a minimal row so it stays editable.
			rows.push({
				key,
				tool: { name: key, description: '' },
				enabled: !effectiveDisabled.has(key),
				discovered: false
			});
		}
		return rows;
	});

	const matchingToolKeys = $derived.by(() => {
		const query = toolFilter.trim().toLowerCase();
		return new Set(toolRows.filter(({key, tool}) => [key, tool.name, tool.description,
			effectiveOverrides[key]?.name, effectiveOverrides[key]?.description
		].some(value => value?.toLowerCase().includes(query))).map(row => row.key));
	});

	// The name each row would be served as once applied. A rename that lands on a name
	// another exposed tool already uses would silently shadow it upstream — one of the two
	// would stop working — and the backend can't catch that (it doesn't know the live tool
	// list), so block Apply here, where the discovered names are known.
	function exposedName(key: string): string {
		return effectiveOverrides[key]?.name?.trim() || key;
	}

	// Names two exposed tools would both answer to. ADVISORY only: the bridge decides name
	// ownership against the live tool list and refuses a rename onto a name already taken,
	// so a collision costs that rename, not the tool — nothing to protect the operator from
	// by blocking the write. It's counted over DISCOVERED tools only, since a row for a
	// hidden or stale key can't be confirmed to exist upstream at all; guessing there
	// produced false collisions that stuck Apply off on unrelated edits.
	const collidingNames = $derived.by(() => {
		const counts = new Map<string, number>();
		for (const { key, enabled, discovered } of toolRows) {
			if (!enabled || !discovered) continue; // hidden or unconfirmed: claims nothing
			const name = exposedName(key);
			counts.set(name, (counts.get(name) ?? 0) + 1);
		}
		return new Set([...counts].filter(([, n]) => n > 1).map(([name]) => name));
	});

	/** Exposed names OTHER live tools already answer to — what the dialog warns a rename
	 *  against. Same discovered-only rule as `collidingNames`: a hidden or unconfirmed row
	 *  can't be confirmed to exist upstream, so it claims no name. */
	function namesTakenExcluding(key: string): Set<string> {
		const taken = new Set<string>();
		for (const row of toolRows) {
			if (row.key === key || !row.enabled || !row.discovered) continue;
			taken.add(exposedName(row.key));
		}
		return taken;
	}

	/** True when a SAVED description override is staged for removal: the description the
	 *  bridge currently serves is the very text being cleared, and the upstream's own
	 *  wording isn't available here to show instead. */
	function isRestoringDescription(key: string): boolean {
		return !effectiveOverrides[key]?.description?.trim() && !!baseOverrides[key]?.description;
	}

	// Local-only edits: stage the change, don't touch the server until Apply. Skipped while
	// an Apply or a lifecycle op (start/stop/delete/clone) is in flight.
	const toolEditsBlocked = $derived(
		applyingTools || busy || restarting || deleting || cloning || oauthBusy || clearingCache
	);

	// Delete waits for every other op in flight. The one that bites is an OAuth
	// disconnect: it stops the bridge, clears the token store and re-activates, all
	// re-reading the row — so a delete landing mid-flight turns it into a 404 the
	// operator never asked for. The others (a start/stop, a restart, an Apply, a clone)
	// would likewise be acting on a server that is about to stop existing.
	const deleteBlocked = $derived(
		applyingTools || busy || restarting || cloning || oauthBusy || clearingCache
	);

	function toggleToolPending(key: string, enable: boolean) {
		if (!server || toolEditsBlocked) return;
		const next = new Set(pendingDisabled ?? baseDisabled);
		if (enable) next.delete(key);
		else next.add(key);
		// Back in sync with the server → clear the staged set so background polls flow through.
		pendingDisabled = setsEqual(next, baseDisabled) ? null : next;
	}

	/** Stage one tool's labels from the editor dialog (the only writer of this map).
	 *  `override` arrives already trimmed with blank fields dropped, so an entry with
	 *  nothing left removes the tool's override entirely — matching what the backend
	 *  would store, so clearing a field never reads as a pending change. */
	function saveOverride(key: string, override: ToolOverride) {
		if (!server || toolEditsBlocked) return;
		// Null-prototype: a tool named `__proto__` is a legal upstream name, and assigning it
		// into an ordinary object hits the prototype setter instead of creating an own
		// property — the entry would vanish from the staged map and from the PATCH body,
		// silently dropping that tool's override (and any existing one, since the map is
		// replaced wholesale).
		const next: Record<string, ToolOverride> = Object.create(null);
		for (const [k, v] of Object.entries(pendingOverrides ?? baseOverrides)) next[k] = { ...v };
		if (Object.keys(override).length > 0) next[key] = override;
		else delete next[key];
		pendingOverrides = overridesEqual(next, baseOverrides) ? null : next;
	}

	function revertToolChanges() {
		if (applyingTools) return;
		pendingDisabled = null;
		pendingOverrides = null;
		editing = null;
	}

	async function applyToolChanges() {
		if (!server || !toolChangesDirty || toolEditsBlocked) return;
		const requestedId = id;
		const disabled_tools = [...(pendingDisabled ?? baseDisabled)].sort();
		const tool_overrides = pendingOverrides ?? baseOverrides;
		applyingTools = true;
		// Bump now so an in-flight background poll can't resolve and clobber the staged state.
		mutationRevision += 1;
		try {
			// One PATCH for the whole batch → one bridge restart. The backend normalizes
			// (trim, drop blanks, sort), so the staged map goes over as-is.
			await updateServer(requestedId, { disabled_tools, tool_overrides });
			if (requestedId !== id) return; // navigated away mid-flight
			mutationRevision += 1;
			// Refresh through a DIRECT fetch, not load(): load() early-returns when a
			// background poll is already in flight for this id, and that poll's response is
			// then dropped by the revision guard — leaving `base*` stale until the next tick.
			// Staging another edit in that window would build the whole-map PATCH from the old
			// base and could delete the policy just saved. The PATCH response can't stand in
			// for this: it's a summary and carries neither map.
			const fresh = await getServer(requestedId);
			if (requestedId !== id) return;
			server = fresh;
			// Cleared only once `base*` really is what was saved.
			pendingDisabled = null;
			pendingOverrides = null;
			editing = null;
		} catch (err) {
			if (requestedId === id) flashToast(errorMessage(err));
		} finally {
			// Clear unconditionally (like busy/cloning): if the operator navigated to another
			// server mid-apply, the id guard would otherwise leave this true and freeze the
			// new view's controls + Apply. The route-change effect only resets the staged state.
			applyingTools = false;
		}
	}

	async function doClone() {
		// Don't start a clone while an enable/disable, delete, or tool-apply is still in
		// flight — the toggle response is id-guarded above, but blocking here keeps the source
		// page from kicking off conflicting actions right before it navigates away (and a
		// navigate mid-apply is exactly what would strand the apply flag on the next view).
		if (!server || cloning || busy || restarting || deleting || applyingTools || clearingCache)
			return;
		// Capture the route + target id: if the user leaves this page before the
		// clone resolves, don't navigate to the copy or toast on the wrong route.
		const requestedId = id;
		const sourceId = server.id;
		cloning = true;
		try {
			const copy = await cloneServer(sourceId);
			if (requestedId !== id) return; // navigated away mid-flight
			// Land on the copy so the operator can review/edit, then enable it.
			await goto(`/server/${copy.id}${server.execution === 'detached' ? '/edit' : ''}`);
		} catch (err) {
			if (requestedId === id) flashToast(errorMessage(err));
		} finally {
			// Same-route nav (/server/[id] -> /server/[id]) reuses this component, and
			// an aborted goto resolves false without throwing — always clear the flag
			// so the copy's page doesn't show the Clone button stuck disabled.
			cloning = false;
		}
	}

	let oauthPopupWatch: ReturnType<typeof setInterval> | undefined;
	let oauthGraceTimer: ReturnType<typeof setTimeout> | undefined;
	// Nonce of the flow THIS page started; broadcasts carrying any other nonce belong
	// to a different tab's sign-in and are ignored.
	let oauthNonce: string | null = null;

	// How long a COOP-severed flow (see watchOauthPopup) stays busy waiting for the
	// completion broadcast before giving up on an operator who abandoned the popup.
	const OAUTH_SEVERED_GRACE_MS = 90_000;

	function clearOauthTimers() {
		clearInterval(oauthPopupWatch);
		oauthPopupWatch = undefined;
		clearTimeout(oauthGraceTimer);
		oauthGraceTimer = undefined;
	}

	// While the popup is open, poll for the operator closing it mid-sign-in (there's no
	// event for that) so the Authorize button doesn't stay stuck busy. A completed flow
	// clears the watch via the broadcast listener before the popup closes itself.
	function watchOauthPopup(popup: Window) {
		clearOauthTimers();
		let polls = 0;
		oauthPopupWatch = setInterval(() => {
			polls += 1;
			if (!popup.closed) return;
			clearInterval(oauthPopupWatch);
			oauthPopupWatch = undefined;
			if (polls <= 2) {
				// `closed` flipped within ~a second of navigating to the provider: no
				// human dismisses a popup that fast — this is a provider serving its
				// auth pages with Cross-Origin-Opener-Policy, which severs our
				// WindowProxy (it reports closed=true while the popup is still open).
				// The flow is live, so STAY busy — re-enabling the button here would
				// invite a second click that cancels the in-flight grant server-side
				// (begin_authorization supersedes) — and let the completion broadcast
				// finish it. The grace timer catches an operator who abandons the
				// now-untrackable popup.
				oauthGraceTimer = setTimeout(() => {
					oauthGraceTimer = undefined;
					oauthBusy = false;
					void load(true);
				}, OAUTH_SEVERED_GRACE_MS);
				return;
			}
			// A real close (the operator dismissed the popup): re-enable the button
			// and refresh, but KEEP the nonce so a completion broadcast that raced
			// the close still lands.
			oauthBusy = false;
			void load(true);
		}, 500);
	}

	async function startOauthFlow() {
		if (!server || oauthBusy) return;
		oauthBusy = true;
		// Capture the initiating route id: a clone or sidebar navigation reuses this
		// component (see toggle()/doClone()), and a slow discovery must not drive the
		// PREVIOUS server's sign-in from the new page.
		const requestedId = id;
		// Open the popup synchronously in the click gesture — popup blockers only allow
		// window.open there — and point it at the provider once the URL arrives. The
		// provider redirects back to /api/oauth/callback inside the popup; the root
		// layout broadcasts the result here (same-origin channel) and closes it.
		const handle = openOauthPopup();
		try {
			const { authorize_url } = await startOauth(server.id);
			if (requestedId !== id) {
				// Route changed mid-flight: abandon this flow instead of navigating the
				// popup (or worse, this tab) to the old server's provider.
				handle?.popup.close();
				return;
			}
			if (handle === null) {
				// Popup blocked: fall back to the full-page navigation; the callback
				// bounces back to this page with ?oauth=….
				window.location.href = authorize_url;
			} else if (handle.popup.closed) {
				// The operator closed the popup while the URL was being fetched —
				// that's a cancel, not a blocker; don't yank the whole tab away.
				oauthBusy = false;
			} else if (!popupCanRelay(authorize_url)) {
				// The callback lands on a DIFFERENT origin (MCPE_PUBLIC_BASE_URL set
				// while browsing via LAN/localhost): the popup could never message us
				// back, so use the full-tab flow for this configuration.
				handle.popup.close();
				window.location.href = authorize_url;
			} else {
				oauthNonce = handle.nonce;
				handle.popup.location.href = authorize_url;
				watchOauthPopup(handle.popup);
			}
		} catch (err) {
			handle?.popup.close();
			if (requestedId === id) flashToast(errorMessage(err));
			oauthBusy = false;
		}
	}

	// Receive the sign-in result broadcast from the popup by the root layout.
	$effect(() => {
		const stop = listenForOauthResult(({ result, reason, nonce }) => {
			if (oauthNonce === null || nonce !== oauthNonce) return; // another tab's flow
			oauthNonce = null;
			clearOauthTimers();
			oauthBusy = false;
			if (result === 'connected') {
				flashToast('Connected — OAuth sign-in complete.');
				void load(true); // pick up the new oauth/bridge status without flicker
			} else {
				flashToast(reason ? `OAuth failed: ${reason}` : 'OAuth sign-in failed.');
			}
		});
		return () => {
			stop();
			clearOauthTimers();
		};
	});

	async function doDisconnect() {
		// Disconnecting RESTARTS the server, so it belongs in the same interlock as every
		// other bridge-bouncing action: a tool Apply, a start/stop/retry, a restart, a
		// delete. The gate runs both ways — the lifecycle controls below take `oauthBusy`
		// for the same reason.
		if (!server || oauthBusy || applyingTools || busy || restarting || deleting || clearingCache)
			return;
		oauthBusy = true;
		try {
			const updated = await disconnectOauth(server.id);
			mutationRevision += 1;
			server = { ...server, ...updated };
			flashToast(
				updated.enabled
					? 'Disconnected — the server was restarted and needs to re-authenticate to reconnect.'
					: 'Disconnected — re-authenticate to reconnect this server.'
			);
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			oauthBusy = false;
		}
	}

	// Surface the result of an OAuth round-trip (?oauth=connected|error&reason=…), then
	// strip the query so a refresh doesn't re-toast. Runs once per navigation.
	function consumeOauthResult() {
		const result = page.url.searchParams.get('oauth');
		if (!result) return;
		if (result === 'connected') flashToast('Connected — OAuth sign-in complete.');
		else if (result === 'error') {
			const reason = page.url.searchParams.get('reason');
			flashToast(reason ? `OAuth failed: ${reason}` : 'OAuth sign-in failed.');
		}
		void goto(`/server/${id}`, { replaceState: true, reset: false });
	}

	// Only local runners have a per-server cache directory (the backend 400s the rest):
	// docker keeps its own filesystem, and remote/openapi/built-in launch no child.
	const hasCache = $derived(
		server?.runner === 'npx' || server?.runner === 'uvx' || server?.runner === 'command'
	);

	function formatBytes(bytes: number): string {
		const units = ['B', 'KB', 'MB', 'GB', 'TB'];
		let value = bytes;
		let unit = 0;
		while (value >= 1024 && unit < units.length - 1) {
			value /= 1024;
			unit += 1;
		}
		return `${unit === 0 ? value : value.toFixed(1)} ${units[unit]}`;
	}

	async function doClearCache() {
		if (!server || clearingCache || deleting || deleteBlocked) return;
		const target = server.id;
		clearingCache = true;
		try {
			const result = await clearServerCache(target);
			// The page may have moved on: match the ROUTE too, since `server` still holds
			// the previous server until the new route's load returns.
			if (server && server.id === target && target === id) {
				mutationRevision += 1;
				server = { ...server, ...result.server };
			}
			flashToast(
				`Cache cleared — ${formatBytes(result.freed_bytes)} freed${result.restarted ? '; restarting' : ''}.`
			);
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			clearingCache = false;
			confirmClearCache = false;
		}
	}

	async function doDelete() {
		// Not while anything else is in flight (see `deleteBlocked`) — an Apply's PATCH
		// would land on a deleted server, and a disconnect would 404 mid-flight.
		if (!server || deleting || deleteBlocked) return;
		deleting = true;
		try {
			await deleteServer(server.id);
			await goto('/');
		} catch (err) {
			flashToast(errorMessage(err));
			deleting = false;
			confirmDelete = false;
		}
	}

	// Initial load and adaptive polling keep startup transitions current without
	// overlapping requests. Poll responses older than an action are dropped in load().
	// Consume the OAuth round-trip result in its OWN effect, keyed on the query string, so
	// it fires on the post-callback navigation to `/server/{id}?oauth=…` even when the
	// server id is unchanged (same page) — the load effect below only re-runs on id, and
	// would otherwise never surface the toast when you were already on this page.
	$effect(() => {
		void page.url.search;
		consumeOauthResult();
	});

	$effect(() => {
		// Re-run when the route id changes.
		void id;
		// A route change orphans any in-flight OAuth flow from the previous server —
		// stop watching its popup and drop its nonce so a late broadcast can't toast
		// or refresh on behalf of a server this page no longer shows.
		oauthNonce = null;
		clearOauthTimers();
		oauthBusy = false;
		// A confirmation opened for the previous server must not arm this one.
		confirmClearCache = false;
		confirmDelete = false;
		void load();
	});

	let pollTick = $state(0);
	$effect(() => {
		void pollTick;
		void busy;
		void restarting;
		void deleting;
		void oauthBusy;
		void clearingCache;
		if (loadState !== 'ready' || !server || server.id !== id) return;
		const timer = setTimeout(async () => {
			if (!busy && !restarting && !deleting && !oauthBusy && !clearingCache) await load(true);
			pollTick += 1;
		}, pollingInterval([server]));
		return () => clearTimeout(timer);
	});

	const envEntries = $derived(Object.entries(server?.env ?? {}));

	// OAuth banner state. `oauth` is the resolved status object on a remote server.
	const oauthState = $derived(server?.oauth_status ?? null);
	const oauthExpiry = $derived(
		oauthState?.expires_at ? new Date(oauthState.expires_at * 1000) : null
	);
	// The access token has lapsed by the clock — but that's only ALARMING when there's no
	// refresh token to renew it. With a refresh token the bridge refreshes silently on the
	// next call, so a lapsed access token is business as usual, not a red banner.
	const oauthLapsed = $derived(!!oauthExpiry && oauthExpiry.getTime() < Date.now());
	const oauthExpired = $derived(oauthLapsed && !oauthState?.has_refresh_token);

	// The summary's resolved auth stays current through the existing server poll.
	const effectiveAuth = $derived(server?.auth ?? null);

	// Render the EFFECTIVE launch command as a single shell-ish line, quoting any
	// token a shell would misparse bare so a copied line reproduces the real argv.
	// For a docker server the stored shape is (image, container args, run options)
	// and the backend synthesizes the real `docker run …` — mirror it honestly
	// (hardening flags elided as […], env passed by NAME only, run options before
	// `--` + image). For a uvx server with the mcp<2 compatibility pin on, the
	// runner injects the pin at launch without touching stored args — mirror that
	// too (shared #lib/uvxPin logic) so the card never shows an unpinned command
	// that would reproduce the failure the pin fixes.
	const commandLine = $derived.by(() => {
		// The built-in server has no stored launch line: its upstream is this instance.
		if (server?.runner === 'mcpelevator') return 'built-in: this instance’s control plane (/api/mcp)';
		// No launch line either: tools are translated from the document, calls go to the API.
		if (server?.runner === 'openapi') {
			const source = server.command || '(stored document)';
			return `openapi: ${source} → ${server.args?.[0] || '(document servers)'}`;
		}
		if (server?.runner === 'graphql') {
			const schema =
				server.args?.[0] || (server.document_stored ? 'stored schema' : 'introspection');
			return `graphql: ${server.command} (schema: ${schema})`;
		}
		if (server?.runner === 'docker') {
			return [
				'docker run -i --rm --init […]',
				...Object.keys(server.env ?? {}).flatMap((k) => ['-e', k]).map(quoteIfNeeded),
				...(server.run_args ?? []).map(quoteIfNeeded),
				'--',
				...[server.command, ...(server.args ?? [])]
					.filter((p) => p.length > 0)
					.map(quoteIfNeeded)
			].join(' ');
		}
		const args = withPin(
			server?.command ?? '',
			server?.args ?? [],
			server?.runner === 'uvx' && !!server?.pin_mcp1
		);
		return [server?.command ?? '', ...args]
			.filter((p) => p.length > 0)
			.map(quoteIfNeeded)
			.join(' ');
	});

	// ---- Usage (per-server / per-tool call counters) ----------------------------
	// Fetched when the viewed server changes and on an explicit range click — NOT on
	// the page's status poll, which runs every couple of seconds and would turn a
	// read-only panel into steady traffic of its own.
	const USAGE_RANGES = [
		{ days: 1, label: '24h' },
		{ days: 7, label: '7d' },
		{ days: 30, label: '30d' }
	];

	let usageStats = $state<ServerUsage | null>(null);
	let usageDays = $state(7);
	let usageLoading = $state(false);
	let usageError = $state<string | null>(null);

	// Both guards are needed, and neither covers the other. The GENERATION orders
	// overlapping loads: this component is reused across same-route navigations, so
	// A → B → A leaves two requests for A in flight, and an id check passes for both
	// — letting the slower one install over the newer one's data, at whatever window
	// was selected when it was issued. The ID check covers the case no generation is
	// minted at all: the effect below clears state without starting a load when the
	// server is absent, and a response still in flight from the previous server must
	// not land in that gap.
	let usageGeneration = 0;

	/** Fetch one window's usage for the server on screen. Every branch re-checks
	 * both guards before touching state, so a superseded request can neither install
	 * stale data nor clear the spinner a newer one is still using. */
	async function loadUsage(days: number) {
		const requestedId = id;
		const mine = ++usageGeneration;
		const current = () => mine === usageGeneration && requestedId === id;
		usageLoading = true;
		try {
			const result = await getServerUsage(requestedId, days);
			if (!current()) return;
			usageStats = result;
			usageError = null;
		} catch (err) {
			if (!current()) return;
			usageStats = null;
			usageError = errorMessage(err);
		} finally {
			if (current()) usageLoading = false;
		}
	}

	/** Switch the window. Refuses a no-op re-click and a click landing on an
	 * in-flight fetch, so the range buttons can't queue overlapping requests. */
	function selectUsageRange(days: number) {
		if (days === usageDays || usageLoading) return;
		usageDays = days;
		void loadUsage(days);
	}

	let usageForServerId: string | null = null;
	$effect(() => {
		const sid = section === 'Usage' ? server?.id ?? null : null;
		if (sid === usageForServerId) return;
		usageForServerId = sid;
		usageStats = null;
		usageError = null;
		if (sid) void loadUsage(usageDays);
	});

	// Every exposed tool joined with its call count. A tool NOTHING has called stays in
	// the table at zero rather than being absent — that row is the whole point of the
	// panel (it's the one whose name or description is worth rewriting).
	//
	// The backend CLAMPS the window to `usage_retention_days`, so a 30d button on a
	// 5-day retention charts 5 days while still reading "30d". Same rule and same
	// helper as the instance dashboard — this panel offers the same ranges against the
	// same retention, so it has to say the same thing when one shortens the other.
	const usageEffectiveDays = $derived(usageStats ? effectiveWindowDays(usageStats) : null);
	const usageClamped = $derived(usageEffectiveDays !== null && usageEffectiveDays < usageDays);

	// Keyed off the tool's DISCOVERED name — what the running bridge actually serves,
	// and therefore what usage was recorded under — not off `exposedName()`, which
	// reflects edits STAGED in the editor above. A staged rename doesn't reach the
	// bridge until Apply restarts it, so keying on it would relabel history the moment
	// you typed: existing traffic would read as `retired` and the new name as `never`.
	// The bridge also refuses a rename onto a name a live tool already holds, so the
	// configured target isn't always what gets served even after Apply.
	const usageRows = $derived.by(() => {
		if (!usageStats) return [];
		const counts = new Map(usageStats.tools.map((t) => [t.tool, t]));
		const rows = (server?.tools ?? []).map((tool) => {
			const hit = counts.get(tool.name);
			counts.delete(tool.name);
			return {
				name: tool.name,
				calls: hit?.calls ?? 0,
				lastCall: hit?.last_call_at ?? null,
				badge: null
			};
		});
		// What's left was called under a name this server no longer exposes (renamed,
		// hidden, or gone upstream). Still real traffic — show it, marked. The
		// overflow pool is in here too but is NOT retired: it never was a tool, so
		// `badge` distinguishes them (see toolBadge).
		const retired = [...counts.values()].map((t) => ({
			name: t.tool,
			calls: t.calls,
			lastCall: t.last_call_at,
			badge: toolBadge(t.tool, false)
		}));
		return [...rows, ...retired].sort(
			(a, b) => b.calls - a.calls || a.name.localeCompare(b.name)
		);
	});

	/** Last-call text for a tool row. "never" is a real answer — that row is what
	 * the panel is for — and an unparseable value is shown raw, not as "never". */
	function formatLastCall(iso: string | null): string {
		if (!iso) return 'never';
		const at = new Date(iso);
		if (Number.isNaN(at.getTime())) return iso;
		return at.toLocaleString(undefined, {
			month: 'short',
			day: 'numeric',
			hour: 'numeric',
			minute: '2-digit'
		});
	}

	// Browser tab title: reflect the server being viewed (the layout otherwise leaves it a
	// constant "mcpelevator" on every server page). Surface an OAuth server that still needs
	// authenticating so the tab flags it even before you scroll to the banner.
	const pageTitle = $derived(
		server
			? `${oauthState?.needs_auth ? '⚠ ' : ''}${server.name} · mcpelevator`
			: 'mcpelevator'
	);
</script>

<svelte:head>
	<title>{pageTitle}</title>
</svelte:head>

<section
	class="mx-auto flex w-full max-w-3xl flex-col gap-6"
	class:pb-24={toolChangesDirty}
>
	<!-- Back -->
	<a
		href="/"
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
		Back to servers
	</a>

	{#if loadState === 'loading'}
		<div
			class="flex items-center justify-center gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] px-6 py-20 text-sm text-[var(--color-ink-muted)]"
		>
			<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
				<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
				<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
			</svg>
			Loading server…
		</div>
	{:else if loadState === 'error'}
		<div
			class="flex flex-col items-center gap-4 rounded-[var(--radius-card)] border border-dashed border-[var(--color-line-strong)] bg-[var(--color-surface)] px-6 py-16 text-center"
		>
			<p class="text-base font-semibold text-[var(--color-ink)]">
				Couldn't load this server
			</p>
			<p class="max-w-sm font-mono text-xs text-[var(--color-state-failed)]">
				{loadError}
			</p>
			<button
				type="button"
				onclick={() => load()}
				class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-2 text-sm font-medium text-[var(--color-ink)] transition hover:border-[var(--color-line-strong)]"
			>
				Retry
			</button>
		</div>
	{:else if server}
		<!-- Header -->
		<div class="flex flex-wrap items-start justify-between gap-4">
			<div class="min-w-0">
				<div class="flex flex-wrap items-center gap-2">
					<h1
						class="truncate text-2xl font-semibold tracking-tight text-[var(--color-ink)]"
					>
						{server.name}
					</h1>
					<StatePill state={startup ? 'starting' : server.state} />
					<RunnerBadge runner={server.runner} />
				</div>
				<div class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
					<span class="truncate font-mono text-ink-dim">{server.slug} · {server.owner_id ? `Owner ${server.owner_name || server.owner_id}` : 'Admin-owned'}</span>
					<a href={'/activity?server=' + encodeURIComponent(server.id)} class="text-accent underline">Activity</a>
				</div>
			</div>

			<div
				class="grid w-full grid-cols-2 gap-2 *:justify-center sm:flex sm:w-auto sm:flex-wrap sm:items-center sm:justify-end"
			>
				{#if server.enabled}
					<!-- Only for a DESIRED server: a stopped one has no bridge to bounce, and its
					     lifecycle control already offers Start. -->
					<RestartButton
						target={{ kind: 'server', id: server.id }}
						bind:busy={restarting}
						disabled={busy || cloning || deleting || applyingTools || oauthBusy || clearingCache}
						onrestarted={(next) => {
							// Same id guard as the action button: a summary that lands after a
							// same-route navigation belongs to the server we just left.
							if (!next || !server || next.id !== server.id) return;
							mutationRevision += 1;
							server = { ...server, ...next };
						}}
					/>
				{/if}

				<ServerActionButton
					{server}
					bind:busy
					disabled={cloning || deleting || applyingTools || restarting || oauthBusy || clearingCache}
					onchange={(next) => {
						// Match the response to the server on screen: this component is reused
						// across same-route navigations (clone, sidebar), so a summary that
						// arrives after the route changed belongs to the PREVIOUS server.
						if (!server || next.id !== server.id) return;
						mutationRevision += 1;
						server = { ...server, ...next };
					}}
					onerror={flashToast}
				/>

				<details class="relative">
					<summary aria-label="More server actions" class="list-none cursor-pointer rounded-lg border border-line bg-surface px-3.5 py-2 text-center text-sm font-medium">More <span aria-hidden="true">▾</span></summary>
					<div class="absolute right-0 z-40 mt-1 flex min-w-36 flex-col gap-1 rounded-lg border border-line bg-surface p-1 shadow-lg">
						{#if server.runner !== 'mcpelevator' && server.runner !== 'publication'}
							<button
								type="button"
								onclick={doClone}
								disabled={cloning || busy || restarting || deleting || applyingTools || clearingCache}
								aria-busy={cloning}
								class="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3.5 py-2 text-sm font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-wait disabled:opacity-70"
							>
								{#if cloning}
									<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
										<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
										<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
									</svg>
									Cloning
								{:else}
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
										<rect x="9" y="9" width="11" height="11" rx="2" />
										<path d="M5 15V5a2 2 0 0 1 2-2h10" />
									</svg>
									Clone
								{/if}
							</button>
						{/if}

						<a
							href={`/server/${server.id}/edit`}
							class="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3.5 py-2 text-sm font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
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
								<path d="M12 20h9" />
								<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
							</svg>
							Edit
						</a>
					</div>
				</details>
				<a href={sectionHref('Overview', 'connect')} class="inline-flex items-center justify-center rounded-lg bg-accent px-4 py-2 text-sm font-semibold text-accent-ink">Connect</a>
			</div>
		</div>

		{#if startup}
			<div
				class="flex flex-col gap-2 rounded-[var(--radius-card)] border px-4 py-3"
				style="border-color: color-mix(in oklab, var(--color-state-starting) 35%, transparent); background-color: color-mix(in oklab, var(--color-state-starting) 8%, transparent);"
			>
				<StartupFloors status={startup} />
				<div class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--color-ink-dim)]">
					{#if startupElapsed}<span>{startupElapsed} elapsed</span>{/if}
					{#if startupCountdown}
						<span>
							{startup.next_retry_at
								? `Retrying in ${startupCountdown}`
								: `Gives up in ${startupCountdown}`}
						</span>
					{/if}
				</div>
				{#if startupMessageShown}
					<p class="font-mono text-xs leading-relaxed text-[var(--color-ink-muted)]">
						{startup.message}
					</p>
				{:else if startup.phase === 'readiness'}
					<p class="text-xs text-[var(--color-ink-muted)]">Waiting for the server to answer…</p>
				{/if}
			</div>
		{:else if showReady}
			<!-- Same slot the startup panel held, so going live doesn't reflow the page. -->
			<div
				role="region" aria-label="Ready"
				class="relative z-20 flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-card)] border px-4 py-3"
				style="border-color: color-mix(in oklab, var(--color-state-running) 35%, transparent); background-color: color-mix(in oklab, var(--color-state-running) 8%, transparent);"
			>
				{#if revealDoors}
					<div class="ready-doors" aria-hidden="true"
						onanimationend={() => revealDoors = false}
						{@attach (node) => on(node, 'animationcancel', () => revealDoors = false)}></div>
				{/if}
				<div class="flex min-w-0 flex-col gap-0.5">
					<p class="text-sm font-semibold text-[var(--color-ink)]">
						Ready <span class="font-normal text-[var(--color-ink-muted)]"
							>· {toolCount} tool{toolCount === 1 ? '' : 's'}</span
						>
					</p>
					<p class="font-mono text-xs text-ink-muted [overflow-wrap:anywhere]">{readyUrl ?? 'No endpoint exposed.'}</p>
				</div>
				<div class="flex items-center gap-2">
					<CopyButton value={readyUrl ?? null} label={server.urls.mcp ? 'MCP' : 'REST'} text="Copy URL" />
					{#if server.urls.mcp}<CopyMenu {server} align="end" />{/if}
					<button
						type="button"
						onclick={() => (readyShown = false)}
						aria-label="Dismiss"
						class="rounded-md p-1.5 text-[var(--color-ink-dim)] transition hover:bg-[var(--color-surface-2)] hover:text-[var(--color-ink)]"
					>
						<svg
							class="size-4"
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
				</div>
			</div>
		{/if}
		<p class="sr-only" aria-live="polite">{liveStatus}</p>

		{#if !activeStartup && server.last_error}
			<p
				class="rounded-lg border px-3.5 py-3 font-mono text-xs leading-relaxed"
				style="border-color: color-mix(in oklab, var(--color-state-failed) 30%, transparent); background-color: color-mix(in oklab, var(--color-state-failed) 10%, transparent); color: var(--color-state-failed);"
			>
				{server.last_error}
			</p>
		{/if}


		<nav aria-label="Server sections" class="flex flex-wrap gap-1 border-b border-line pb-2">
			{#each sections as name}
				<a href={sectionHref(name)} aria-current={section === name ? 'page' : undefined}
					class="rounded-lg px-3 py-2 text-sm text-ink-muted hover:bg-surface-2 aria-[current=page]:bg-surface-2 aria-[current=page]:font-semibold aria-[current=page]:text-accent">{name}</a>
			{/each}
		</nav>

		{#if section === 'Overview'}
		<!-- Upstream OAuth: connect / status banner -->
		{#if oauthState?.enabled}
			{#if oauthState.needs_auth}
				<!-- Not yet connected: the primary call to action. -->
				<div
					class="flex flex-col gap-3 rounded-[var(--radius-card)] border px-4 py-4 sm:flex-row sm:items-center sm:justify-between"
					style="border-color: color-mix(in oklab, var(--color-accent) 45%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);"
				>
					<div class="flex items-start gap-3">
						<svg class="mt-0.5 size-5 shrink-0 text-[var(--color-accent)]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
							<rect x="3" y="11" width="18" height="11" rx="2" />
							<path d="M7 11V7a5 5 0 0 1 10 0v4" />
						</svg>
						<div class="min-w-0">
							<p class="text-sm font-semibold text-[var(--color-ink)]">
								This server uses OAuth to authenticate
							</p>
							<p class="mt-0.5 text-xs leading-relaxed text-[var(--color-ink-muted)]">
								Sign in with the provider to connect it. mcpelevator stores the tokens and
								refreshes them automatically.
							</p>
						</div>
					</div>
					<button
						type="button"
						onclick={startOauthFlow}
						disabled={oauthBusy}
						aria-busy={oauthBusy}
						class="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-lg px-3.5 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
						style="background-color: var(--color-accent);"
					>
						{#if oauthBusy}
							<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
								<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
								<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
							</svg>
							Starting…
						{:else}
							Authenticate with provider
						{/if}
					</button>
				</div>
			{:else}
				<!-- Connected: quiet status + re-auth / disconnect. -->
				<div
					class="flex flex-col gap-2 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-3"
				>
					<div class="flex flex-wrap items-center justify-between gap-2">
						<div class="flex items-center gap-2">
							<svg class="size-4 shrink-0 {oauthExpired ? 'text-[var(--color-state-failed)]' : 'text-[var(--color-state-running,var(--color-accent))]'}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
								{#if oauthExpired}
									<circle cx="12" cy="12" r="10" /><path d="M12 8v4M12 16h.01" />
								{:else}
									<path d="M20 6 9 17l-5-5" />
								{/if}
							</svg>
							<span class="text-sm font-medium text-[var(--color-ink)]">
								{oauthExpired ? 'OAuth token expired' : 'Authenticated via OAuth'}
							</span>
						</div>
						<div class="flex items-center gap-2">
							<button
								type="button"
								onclick={startOauthFlow}
								disabled={oauthBusy}
								aria-busy={oauthBusy}
								class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-wait disabled:opacity-70"
							>
								Re-authenticate
							</button>
							<button
								type="button"
								onclick={doDisconnect}
								disabled={oauthBusy || applyingTools}
								class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-wait disabled:opacity-70"
							>
								Disconnect
							</button>
						</div>
					</div>
					<p class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
						{#if oauthExpired}
							The access token has expired and there's no refresh token to renew it
							automatically. Re-authenticate to reconnect.
						{:else if oauthState?.has_refresh_token}
							Access token renews automatically.
						{:else if oauthExpiry}
							Access token valid until {oauthExpiry.toLocaleString()}. You'll need to
							re-authenticate here once it expires.
						{:else}
							Tokens renew automatically.
						{/if}
						OAuth sessions can lapse over time — if this server ever stops responding, re-authenticate here.
					</p>
				</div>
			{/if}
		{/if}

		<!-- Endpoints -->
		<div bind:this={endpoints} id="connect" tabindex="-1"
			class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5"
		>
			<h2 class="text-sm font-semibold text-[var(--color-ink)]">Endpoints</h2>
			<div class="flex flex-col gap-2.5">
				<!-- On a phone the URL takes its own full line: truncated, it can't be checked. -->
				<div class="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
					<div class="min-w-0 flex-1">
						<p class="text-xs font-medium text-[var(--color-ink-muted)]">MCP</p>
						<p class="font-mono text-xs [overflow-wrap:anywhere] text-[var(--color-ink)] sm:truncate">
							{#if server.urls.mcp}
								<!-- Break only after a slash, so no path segment splits mid-word. -->
								{#each server.urls.mcp.split('/') as part, i (i)}{#if i > 0}/<wbr />{/if}{part}{/each}
							{:else}
								— not exposed —
							{/if}
						</p>
					</div>
					<div class="flex shrink-0 items-center gap-2">
						<CopyButton value={server.urls.mcp} label="MCP" text="Copy URL" />
						<CopyMenu {server} align="end" />
					</div>
				</div>
				{#if server.transports.rest_openapi}
					<div class="flex items-center justify-between gap-3">
						<div class="min-w-0 flex-1">
							<p class="text-xs font-medium text-[var(--color-ink-muted)]">REST</p>
							<p class="truncate font-mono text-xs text-[var(--color-ink)]">
								{server.urls.rest ?? '— not exposed —'}
							</p>
							{#if server.urls.rest}
								<p class="mt-0.5 text-[11px] text-[var(--color-ink-dim)]">
									<code class="font-mono">POST {server.urls.rest}/&lt;tool&gt;</code> with the
									tool's JSON arguments · OpenAPI at
									<code class="font-mono">{server.urls.rest}/openapi.json</code>
								</p>
							{/if}
						</div>
						<CopyButton value={server.urls.rest} label="REST" text="Copy URL" />
					</div>
				{/if}
			</div>
			{#if effectiveAuth === 'bearer'}
				<p
					class="flex items-center gap-1.5 border-t border-[var(--color-line)] pt-2.5 text-xs text-[var(--color-ink-dim)]"
				>
					<svg
						class="size-3.5 shrink-0 text-[var(--color-accent)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<rect x="5" y="11" width="14" height="10" rx="2" />
						<path d="M8 11V7a4 4 0 0 1 8 0v4" />
					</svg>
					<span>
						Requests need <code class="font-mono text-[var(--color-ink-muted)]">Authorization: Bearer &lt;token&gt;</code>.
						Manage tokens in
						<a
							href="/tokens"
							class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]"
						>
							Tokens
						</a>.
					</span>
				</p>
			{:else if effectiveAuth === 'oauth'}
				<p
					class="flex items-center gap-1.5 border-t border-[var(--color-line)] pt-2.5 text-xs text-[var(--color-ink-dim)]"
				>
					<svg
						class="size-3.5 shrink-0 text-[var(--color-accent)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<rect x="5" y="11" width="14" height="10" rx="2" />
						<path d="M8 11V7a4 4 0 0 1 8 0v4" />
					</svg>
					<span>
						Requests need an access token from the OAuth authorization server configured in
						<a
							href="/instance/server-auth#oauth-resource-server"
							class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]"
						>
							Server auth
						</a>.
					</span>
				</p>
			{:else if effectiveAuth === 'none'}
				<p
					class="flex items-start gap-1.5 border-t border-[var(--color-line)] pt-2.5 text-xs text-[var(--color-ink-dim)]"
				>
					<svg
						class="mt-px size-3.5 shrink-0 text-[var(--color-ink-muted)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<rect x="5" y="11" width="14" height="10" rx="2" />
						<path d="M8 11V7a4 4 0 0 1 7.9-1" />
					</svg>
					<span>
						No auth: anyone who can reach this URL can call its tools. Require a token under
						<a
							href={`/server/${server.id}/edit`}
							class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]"
							>Edit</a
						>, or change the default in
						<a
							href="/instance/server-auth#default-auth"
							class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]"
							>Server auth</a
						>.
					</span>
				</p>
			{/if}
			{#if reach}
				<div class="space-y-1 text-xs text-ink-muted">
					<p class="font-semibold">Claude web and mobile</p>
					{#if reach === 'local'}
						<p>This address only works from this machine or network. Hosted clients need a public HTTPS URL.</p>
					{:else if reach === 'insecure'}
						<p>This endpoint uses plain HTTP. Hosted clients require HTTPS.</p>
					{:else if server.public_url_check?.url && server.urls.mcp?.startsWith(server.public_url_check.url + '/') && server.public_url_check.reason}
						<p>{server.public_url_check.reason}
							{#if server.public_url_check.checked_at}<time datetime={server.public_url_check.checked_at}>{new Date(server.public_url_check.checked_at).toLocaleString()}</time>{/if}
						</p>
						{#if server.public_url_check.status === 'reachable'}<p>Claude still needs network access to this MCP endpoint and any required credentials.</p>{/if}
					{:else}
						<p>This endpoint uses HTTPS. The gateway has not verified the public URL.</p>
					{/if}
					{#if isAdmin}<a href="/instance/network#public-base-url" class="text-accent underline">Public URL settings</a>{/if}
				</div>
			{:else}
				<p class="text-xs text-ink-muted">Claude web and mobile need an enabled MCP endpoint.</p>
			{/if}
			{#if !server.enabled}
				<p class="flex items-start gap-1.5 text-xs text-[var(--color-ink-dim)]">
					<svg
						class="mt-px size-3.5 shrink-0 text-[var(--color-ink-muted)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<circle cx="12" cy="12" r="9" />
						<path d="M12 11v5M12 8h.01" />
					</svg>
					<span>Stopped: this URL won't answer until you start the server.</span>
				</p>
			{:else if server.state === 'idle'}
				<p class="flex items-start gap-1.5 text-xs text-[var(--color-ink-dim)]">
					<svg
						class="mt-px size-3.5 shrink-0 text-[var(--color-ink-muted)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<circle cx="12" cy="12" r="9" />
						<path d="M12 11v5M12 8h.01" />
					</svg>
					<span>{IDLE_SERVER_MESSAGE}</span>
				</p>
			{/if}
			<div class="border-t border-line pt-3">
				<ConnectPanel {server} />
			</div>
			{#if server.execution === 'detached'}
				<DetachedDefinitionActions {server} onerror={flashToast} />
			{:else if server.execution === 'plugin-backed'}
				<p class="text-xs text-[var(--color-ink-muted)]">Plugin-backed execution · {server.source}</p>
			{/if}
			{#if server.mcpb_exportable}
				<!-- A different way to run it, not an endpoint: one quiet line, last. -->
				<p class="text-xs text-[var(--color-ink-dim)]">
					Rather run it on your own machine?
					<button
						type="button"
						onclick={saveMcpb}
						disabled={downloadingMcpb}
						class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)] disabled:cursor-wait disabled:opacity-70"
					>
						{downloadingMcpb ? 'Preparing .mcpb…' : 'Download a .mcpb bundle'}
					</button>
					for Claude Desktop.
				</p>
			{/if}
		</div>

		<!-- While starting or failed, logs sit right under the endpoint (which never moves). -->
		{#if priorityLogs}
			<LogViewer
				serverId={server.id}
				serverState={server.state}
				startupStatus={startup}
				slug={server.slug}
				compact
			/>
		{/if}

		{#key server.id}
			{#if server.runner === 'command'}<AccountSetup serverId={server.id} />{/if}
		{/key}
		{/if}

		{#if diagnosisFor === server.id}
			{#key server.id}
				<div hidden={section !== 'Overview'}>
					<ConnectionCheck serverId={server.id} endpoint={server.urls.mcp} />
				</div>
			{/key}
		{/if}

		{#if section === 'Overview'}
		{#if server.runner === 'publication'}
			{#key server.id + '/' + server.command}<DashboardSlots serverId={server.id} />{/key}
		{/if}

			{#key server.id}
				<ServerLibrary serverId={server.id} running={server.state === 'running'} url={page.url} />
			{/key}
		{/if}

		{#if section === 'Settings'}
		<!-- Configuration -->
		<div
			class="flex flex-col gap-4 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5"
		>
			<h2 class="text-sm font-semibold text-[var(--color-ink)]">Configuration</h2>

			<div class="flex flex-wrap items-center gap-2">
				<RunnerBadge runner={server.runner} />
				{#if !activeStartup && typeof server.pid === 'number'}
					<span class="font-mono text-xs text-[var(--color-ink-dim)]">pid {server.pid}</span>
				{/if}
				{#if !activeStartup && typeof server.port === 'number'}
					<span class="font-mono text-xs text-[var(--color-ink-dim)]">port {server.port}</span>
				{/if}
			</div>

			{#if server.repo_url}
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-[var(--color-ink-muted)]">Source repository</span>
					<code class="font-mono text-xs break-all text-[var(--color-ink)]">
						{server.repo_url}{server.repo_ref ? ` @ ${server.repo_ref}` : ' (default branch)'}
					</code>
				</div>
				{#if server.post_clone_script}
					<div class="flex flex-col gap-1.5">
						<span class="text-xs font-medium text-[var(--color-ink-muted)]">Post-clone script</span>
						<pre class="m-0 overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5 font-mono text-xs whitespace-pre-wrap text-[var(--color-ink)]">{server.post_clone_script}</pre>
					</div>
				{/if}
			{/if}

			{#if server.setup_script}
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-[var(--color-ink-muted)]">Setup script</span>
					<pre class="m-0 overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5 font-mono text-xs whitespace-pre-wrap text-[var(--color-ink)]">{server.setup_script}</pre>
				</div>
			{/if}

			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Command</span>
				<div
					class="overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5"
				>
					<code class="font-mono text-xs whitespace-pre text-[var(--color-ink)]">{commandLine}</code>
				</div>
			</div>

			{#if server.cwd}
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-[var(--color-ink-muted)]">Working directory</span>
					<code class="font-mono text-xs text-[var(--color-ink)]">{server.cwd}</code>
				</div>
			{/if}

			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Environment</span>
				{#if envEntries.length === 0}
					<p class="text-xs text-[var(--color-ink-dim)]">No environment variables.</p>
				{:else}
					<dl class="flex flex-col gap-1">
						{#each envEntries as [k, v] (k)}
							<div class="flex gap-2 font-mono text-xs">
								<dt class="shrink-0 text-[var(--color-accent)]">{k}</dt>
								{#if v === HIDDEN_ENV}
									<dd class="text-[var(--color-ink-dim)]">•••••• secret</dd>
								{:else}
									<dd class="truncate text-[var(--color-ink-muted)]">{v}</dd>
								{/if}
							</div>
						{/each}
					</dl>
				{/if}
			</div>

			<div class="flex flex-wrap gap-x-6 gap-y-1.5 border-t border-[var(--color-line)] pt-3 text-xs">
				<span class="text-[var(--color-ink-dim)]">
					Source <span class="font-mono text-[var(--color-ink-muted)]">{server.source}</span>
				</span>
				<span class="text-[var(--color-ink-dim)]">
					Auth <span class="font-mono text-[var(--color-ink-muted)]"
						>{server.auth}{server.auth_provider === 'inherit' ? ' (default)' : ''}</span
					>
				</span>
			</div>
		</div>

		{/if}

		{#if section === 'Skills'}
			{#if server.state === 'running'}
				{#key server.id}<ServerSkills serverId={server.id} name={server.name} />{/key}
			{:else}
				<p class="text-sm">Start the Server to browse its skills.</p>
			{/if}
		{/if}

		{#if toolsFor === server.id}
		{#key server.id}
		<div hidden={section !== 'Tools'} class="flex flex-col gap-6">
		<!-- Runtime tool data can belong to the previous process while startup is active. -->
		{#if !activeStartup}
			<div
				class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5"
			>
				<div class="flex items-center justify-between">
					<h2 class="text-sm font-semibold text-[var(--color-ink)]">Tools</h2>
					<span class="font-mono text-xs text-[var(--color-ink-dim)]">{server.tools_count}</span>
				</div>
				{#if toolRows.length === 0}
					<p class="text-xs text-[var(--color-ink-dim)]">
						{server.state === 'running'
							? 'No tools discovered.'
							: 'Tools are discovered once the server is running.'}
					</p>
				{:else}
					<p class="max-w-md text-xs text-[var(--color-ink-dim)]">
						Switch a tool off to hide it from every client and refuse calls to it.
						<strong>Edit</strong> renames a tool, rewrites its description, or gives it aliases
						(extra, unlisted names that still call it). Changes wait for
						<strong>Apply</strong>, which restarts the server once.
					</p>
					<input type="search" aria-label="Filter tools" placeholder="Filter tools by name or description"
						bind:value={toolFilter} class="w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm sm:max-w-md" />
					{#if matchingToolKeys.size === 0}<p class="text-sm text-ink-muted">No matching tools.</p>{/if}
					<ul class="flex flex-col divide-y divide-[var(--color-line)]">
						{#each toolRows as { key, tool, enabled, discovered } (key)}
							{@const override = effectiveOverrides[key] ?? {}}
							{@const renamedTo = override.name?.trim() ?? ''}
							<!-- The operator has staged CLEARING a saved description. `tool.description` is
							     what the bridge currently serves — i.e. the very override being cleared —
							     so falling back to it would show text that Apply removes, and the upstream's
							     own wording isn't available here to show instead (the bridge serves the
							     overridden one). Say what will happen rather than display a stale value.
							     Same predicate the editor dialog reads. -->
							{@const restoringDescription = isRestoringDescription(key)}
							{@const changed =
								baseDisabled.has(key) === enabled ||
								!sameLabel(override.name, baseOverrides[key]?.name) ||
								!sameLabel(override.description, baseOverrides[key]?.description) ||
								!sameAliases(override.aliases, baseOverrides[key]?.aliases)}
							<li hidden={!matchingToolKeys.has(key)} class="flex items-start justify-between gap-3 py-2 first:pt-0 last:pb-0">
								<div class="flex min-w-0 flex-1 flex-col gap-0.5" class:opacity-50={!enabled}>
									<span class="flex flex-wrap items-center gap-1.5">
										<span class="font-mono text-xs font-medium text-[var(--color-ink)]">
											{renamedTo || key}
										</span>
										{#if renamedTo && renamedTo !== key}
											<span
												class="font-mono text-[11px] text-[var(--color-ink-dim)]"
												title={`Upstream name: ${key}`}
											>
												was {key}
											</span>
										{/if}
										{#if override.aliases?.length}
											<span
												class="font-mono text-[11px] text-[var(--color-ink-dim)]"
												title={`Also answers to: ${override.aliases.join(', ')}`}
											>
												+{override.aliases.length}
												{override.aliases.length === 1 ? 'alias' : 'aliases'}
											</span>
										{/if}
										{#if !enabled}
											<span
												class="rounded-md border border-[var(--color-line)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-ink-dim)]"
											>
												disabled
											</span>
										{/if}
										{#if changed}
											<span
												class="rounded-md border border-[var(--color-accent)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-accent)]"
											>
												unsaved
											</span>
										{/if}
										{#if enabled && collidingNames.has(exposedName(key))}
											<span
												class="rounded-md border px-1.5 py-0.5 text-[11px] font-medium"
												style="border-color: var(--color-state-failed); color: var(--color-state-failed);"
												title="Another exposed tool already answers to this name, so this rename won't be applied."
											>
												name taken
											</span>
										{/if}
										{#if enabled && tool.has_output_schema === false}
											<!-- Mirrors the hint MCP clients show for schema-less tools. The
											     schema lives in the upstream server's tool definition and is
											     proxied through unchanged, so this is diagnostic only. -->
											<span
												class="rounded-md border border-[var(--color-line)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-ink-dim)]"
												title="This tool doesn't declare an outputSchema. MCP clients recommend adding one so models can better understand the tool's results. It comes from the upstream server's tool definition — mcpelevator proxies schemas through unchanged, so the fix belongs upstream."
											>
												no output schema
											</span>
										{/if}
									</span>
									{#if restoringDescription}
										<span class="text-xs leading-relaxed text-[var(--color-ink-dim)] italic">
											The upstream's description is restored on Apply.
										</span>
					{:else if override.description || tool.description}
										<!-- Clamped: some upstream descriptions run to paragraphs, and the list
										     is for scanning. The full text is in the editor dialog (and in the
										     title tooltip), so nothing is lost by not printing it here. -->
										<span
											class="line-clamp-2 text-xs leading-relaxed text-[var(--color-ink-muted)]"
											title={override.description || tool.description}
										>
											{override.description || tool.description}
										</span>
									{/if}

									<!-- Playground only for a tool that's actually there: a row synthesized
									     from a stale override key (or from a hidden tool staged back on but
									     not yet re-discovered) has no tool behind it, so every call would
									     come back as an unknown tool. -->
									{#if enabled && discovered}
										<div class="mt-1">
											<ToolRunner
												serverId={server.id}
												{tool}
												runnable={server.state === 'running'}
											/>
										</div>
									{/if}
								</div>
								<div class="flex shrink-0 items-center gap-1.5">
									<button
										type="button"
										aria-haspopup="dialog"
										aria-expanded={editingTool === key}
										aria-label={`Edit labels for ${key}`}
										title="Rename this tool or rewrite its description"
										disabled={toolEditsBlocked}
										onclick={() => (editing = { key, tool })}
										class="rounded-md border border-[var(--color-line)] p-1.5 text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)] disabled:cursor-not-allowed disabled:opacity-50 {editingTool ===
										key
											? 'border-[var(--color-accent)] text-[var(--color-accent)]'
											: ''}"
									>
										<svg
											class="size-3.5"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="2"
											stroke-linecap="round"
											stroke-linejoin="round"
											aria-hidden="true"
										>
											<path d="M12 20h9" />
											<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
										</svg>
									</button>
									<button
										type="button"
										role="switch"
										aria-checked={enabled}
										aria-label={`Expose ${key}`}
										title={enabled ? 'Exposed — click to hide from clients' : 'Hidden — click to expose'}
										disabled={toolEditsBlocked}
										onclick={() => toggleToolPending(key, !enabled)}
										class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition before:absolute before:-inset-2 before:content-[''] disabled:cursor-not-allowed disabled:opacity-50 {enabled
											? 'bg-[var(--color-accent)]'
											: 'bg-[var(--color-line)]'}"
									>
										<span
											class="inline-block size-4 rounded-full switch-thumb transition {enabled
												? 'translate-x-[18px]'
												: 'translate-x-0.5'}"
										></span>
									</button>
								</div>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		{/if}

			<NotebookPlayground serverId={server.id} />
			<SavedPlaygroundCases
				publication={server.runner === 'publication'}
				serverId={server.id}
				route={`/s/${server.slug}/mcp`}
				toolNames={server.tool_names ?? []}
				runnable={server.state === 'running' && server.transports.mcp_http && !activeStartup}
				requiresToken={server.auth !== 'none'}
			/>
		</div>
		{/key}
		{/if}

		{#if section === 'Usage'}
		<!-- Usage: what has actually been called, and what never has -->
		<div
			class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5"
		>
			<div class="flex flex-wrap items-center justify-between gap-2">
				<h2 class="flex items-baseline gap-2 text-sm font-semibold text-[var(--color-ink)]">
					Usage
					<a
						href="/usage"
						class="text-xs font-normal text-[var(--color-ink-dim)] underline-offset-2 hover:text-[var(--color-ink)] hover:underline"
					>
						all servers →
					</a>
				</h2>
				<div class="flex items-center gap-1" role="group" aria-label="Usage window">
					{#each USAGE_RANGES as range (range.days)}
						<button
							type="button"
							onclick={() => selectUsageRange(range.days)}
							aria-pressed={usageDays === range.days}
							disabled={usageLoading}
							class="rounded-lg border px-2.5 py-1 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-50"
							style={usageDays === range.days
								? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 10%, transparent); color: var(--color-ink);'
								: 'border-color: var(--color-line); background-color: var(--color-surface-2); color: var(--color-ink-muted);'}
						>
							{range.label}
						</button>
					{/each}
				</div>
			</div>

			{#if usageError}
				<p class="text-xs text-[var(--color-state-failed)]" role="alert">{usageError}</p>
			{:else if !usageStats}
				<p class="text-xs text-[var(--color-ink-dim)]">Loading usage…</p>
			{:else}
				<div class="flex flex-wrap gap-x-6 gap-y-1 text-xs text-[var(--color-ink-dim)]">
					<span>
						<span class="font-mono text-[var(--color-ink)]">{usageStats.tool_calls}</span>
						tool calls
					</span>
					<span>
						<span class="font-mono text-[var(--color-ink)]">{usageStats.other_requests}</span>
						other requests
					</span>
					<span>Last call {formatLastCall(usageStats.last_call_at)}</span>
					{#if usageClamped}
						<span
							title="Usage retention is shorter than the window you picked, so there is no older data to show. Change it in Runtime."
						>
							· showing {usageEffectiveDays}d — limited by retention
						</span>
					{/if}
				</div>

				<UsageChart series={usageStats.series} bucketSeconds={usageStats.bucket_seconds} />

				{#if usageRows.length === 0}
					<p class="text-xs text-[var(--color-ink-dim)]">
						{usageStats.other_requests > 0
							? 'Clients have connected, but no tool has been called yet.'
							: 'Nothing has reached this server in this window.'}
					</p>
				{:else}
					<table class="w-full text-xs">
						<thead>
							<tr class="text-left text-[var(--color-ink-dim)]">
								<th class="pb-1 font-medium">Tool</th>
								<th class="pb-1 text-right font-medium">Calls</th>
								<th class="pb-1 text-right font-medium">Last call</th>
							</tr>
						</thead>
						<tbody>
							{#each usageRows as row (row.name)}
								<tr class="border-t border-[var(--color-line)]">
									<td class="py-1.5 font-mono break-all text-[var(--color-ink)]">
										{row.name}
										{#if row.badge}
											<span
												class="ml-1 font-sans text-[11px] text-[var(--color-ink-dim)]"
												title={row.badge === 'unrecognised'
													? 'Calls to names this server does not expose, pooled past the per-hour budget'
													: 'Called under a name this server no longer exposes'}
											>
												{row.badge}
											</span>
										{/if}
									</td>
									<td
										class="py-1.5 text-right font-mono"
										style={row.calls === 0
											? 'color: var(--color-ink-dim);'
											: 'color: var(--color-ink);'}
									>
										{row.calls}
									</td>
									<td class="py-1.5 text-right text-[var(--color-ink-dim)]">
										{formatLastCall(row.lastCall)}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				{/if}
			{/if}
		</div>

		{/if}

		{#if section === 'Logs'}
			<LogViewer
				serverId={server.id}
				serverState={server.state}
				startupStatus={startup}
				slug={server.slug}
			/>
		{/if}

		{#if section === 'Settings' && server.runner !== 'mcpelevator'}
			{#if hasCache}
			<div
				class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-line bg-surface px-5 py-4"
			>
					{#if !confirmClearCache}
						<div class="flex flex-wrap items-center justify-between gap-3">
							<div>
								<p class="text-sm font-medium text-[var(--color-ink)]">Clear cache</p>
								<p class="text-xs text-[var(--color-ink-dim)]">
									Deletes this server's own cache (downloaded models, Playwright browsers,
									anything under its default <code class="font-mono">XDG_CACHE_HOME</code>).
									A location its env sets instead is not touched.
								</p>
							</div>
							<button
								type="button"
								onclick={() => (confirmClearCache = true)}
								disabled={deleteBlocked || deleting}
								class="shrink-0 rounded-lg border border-line bg-surface text-ink-muted px-3.5 py-2 text-sm font-medium transition active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50"
							>
								Clear cache
							</button>
						</div>
					{:else}
						<div class="flex flex-col gap-3">
							<p class="text-sm text-[var(--color-ink)]">
								Clear the cache of <span class="font-semibold">{server.name}</span>?
								{#if server.enabled}
									The server stops, its cache directory is deleted, and it restarts and
									downloads what it needs again.
								{:else}
									Its cache directory is deleted; it downloads what it needs again on its
									next start.
								{/if}
							</p>
							<div class="flex items-center gap-2">
								<button
									type="button"
									onclick={doClearCache}
									disabled={clearingCache || deleteBlocked || deleting}
									aria-busy={clearingCache}
									class="inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold border border-line-strong bg-surface-2 text-ink transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
								>
									{#if clearingCache}
										<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
											<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
											<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
										</svg>
										Clearing
									{:else}
										Yes, clear cache
									{/if}
								</button>
								<button
									type="button"
									onclick={() => (confirmClearCache = false)}
									disabled={clearingCache}
									class="rounded-lg border border-[var(--color-line)] px-4 py-2 text-sm font-medium text-[var(--color-ink-muted)] transition hover:text-[var(--color-ink)]"
								>
									Cancel
								</button>
							</div>
						</div>
					{/if}
					</div>
			{/if}
			<div class="flex flex-col gap-3 rounded-[var(--radius-card)] border px-5 py-4"
				style="border-color: color-mix(in oklab, var(--color-state-failed) 25%, var(--color-line));">
				{#if !confirmDelete}
					<div class="flex flex-wrap items-center justify-between gap-3">
						<div>
							<p class="text-sm font-medium text-[var(--color-ink)]">Delete server</p>
							<p class="text-xs text-[var(--color-ink-dim)]">
								Stops the server and removes it permanently.
							</p>
						</div>
						<button
							type="button"
							onclick={() => (confirmDelete = true)}
							disabled={deleteBlocked}
							class="shrink-0 rounded-lg border px-3.5 py-2 text-sm font-medium transition active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50"
							style="border-color: color-mix(in oklab, var(--color-state-failed) 40%, transparent); color: var(--color-state-failed);"
						>
							Delete
						</button>
					</div>
				{:else}
					<div class="flex flex-col gap-3">
						<p class="text-sm text-[var(--color-ink)]">
							Delete <span class="font-semibold">{server.name}</span>? This stops and
							removes it.
						</p>
						<div class="flex items-center gap-2">
							<button
								type="button"
								onclick={doDelete}
								disabled={deleting || deleteBlocked}
								aria-busy={deleting}
								class="inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold text-[var(--color-on-failed)] transition active:translate-y-px disabled:cursor-wait disabled:opacity-70"
								style="background-color: var(--color-state-failed);"
							>
								{#if deleting}
									<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
										<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
										<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
									</svg>
									Deleting
								{:else}
									Yes, delete
								{/if}
							</button>
							<button
								type="button"
								onclick={() => (confirmDelete = false)}
								disabled={deleting}
								class="rounded-lg border border-[var(--color-line)] px-4 py-2 text-sm font-medium text-[var(--color-ink-muted)] transition hover:text-[var(--color-ink)]"
							>
								Cancel
							</button>
						</div>
					</div>
				{/if}
			</div>
		{/if}

		<!-- Staged tool changes. The bar floats above the page rather than sitting under the
		     tool list: the list runs long, and toggling a tool at the top must not mean
		     scrolling back down to save. One bar for the whole staged batch — hides, renames,
		     and rewritten descriptions all apply in the same PATCH. -->
		{#if toolChangesDirty}
			<div class="pointer-events-none fixed inset-x-0 bottom-0 z-40 px-4 pb-4">
				<div
					class="pointer-events-auto mx-auto flex w-full max-w-3xl flex-wrap items-center justify-between gap-3 rounded-[var(--radius-card)] border border-[var(--color-accent)] bg-[var(--color-elevated)] px-4 py-3"
				>
					<p class="text-xs text-[var(--color-ink-dim)]">
						{#if collidingNames.size > 0}
							<span style="color: var(--color-state-failed);">
								Two exposed tools would share the same name — the second rename won't be
								applied until you change it.
							</span>
						{:else}
							Unsaved tool changes. Applying restarts the server once.
						{/if}
					</p>
					<div class="flex items-center gap-2">
						<button
							type="button"
							onclick={revertToolChanges}
							disabled={applyingTools}
							class="rounded-md border border-[var(--color-line)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] transition hover:bg-[var(--color-surface)] disabled:cursor-not-allowed disabled:opacity-50"
						>
							Revert
						</button>
						<button
							type="button"
							onclick={applyToolChanges}
							disabled={toolEditsBlocked}
							class="rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs font-medium text-[var(--color-accent-ink)] transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
						>
							{applyingTools ? 'Applying…' : 'Apply changes'}
						</button>
					</div>
				</div>
			</div>
		{/if}

		<!-- The one editor for a tool's exposed name and description. Keyed on the row so
		     opening a different tool remounts it with that tool's draft. -->
		{#if editing}
			{@const open = editing}
			{#key open.key}
				<ToolLabelModal
					upstreamName={open.key}
					override={effectiveOverrides[open.key] ?? {}}
					servedDescription={open.tool.description}
					restoringDescription={isRestoringDescription(open.key)}
					takenNames={namesTakenExcluding(open.key)}
					disabled={toolEditsBlocked}
					onsave={(next) => saveOverride(open.key, next)}
					onclose={() => (editing = null)}
				/>
			{/key}
		{/if}
	{/if}
</section>

<style>
	@media (prefers-reduced-motion: no-preference) {
		.ready-doors {
			position: absolute;
			inset: 0;
			z-index: 1;
			overflow: hidden;
			border-radius: inherit;
			pointer-events: none;
		}
		.ready-doors::before, .ready-doors::after {
			content: '';
			position: absolute;
			inset-block: 0;
			width: 50%;
			background: var(--color-surface-2);
			animation: open-door 600ms cubic-bezier(.32, 0, .2, 1) both;
		}
		.ready-doors::before {
			left: 0;
			--travel: -101%;
			clip-path: polygon(0 0, 100% 0, 100% 20%, calc(100% - 12px) 52%, calc(100% - 4px) 52%, calc(100% - 4px) 80%, 100% 80%, 100% 100%, 0 100%);
		}
		.ready-doors::after {
			right: 0;
			--travel: 101%;
			clip-path: polygon(0 0, 100% 0, 100% 100%, 0 100%, 0 80%, 4px 80%, 4px 52%, 12px 52%, 0 20%);
		}
		@keyframes open-door { to { transform: translateX(var(--travel)); } }
	}
</style>
