<script lang="ts">
	import { onMount, tick, untrack, type Snippet } from 'svelte';
	import RunnerBadge from './RunnerBadge.svelte';
	import { getAuthStatus, getSettings, previewGraphql, previewOpenapi } from '#lib/api.js';
	import { REMOTE_TRANSPORTS, canonicalRemoteTransport } from '#lib/remote.js';
	import { quoteIfNeeded, withPin } from '#lib/uvxPin.js';
	import { nameFromPackage, parseLaunchLine } from '#lib/launchLine.js';
	import { HIDDEN_ENV } from '#lib/types.js';
	import type {
		GraphqlPreview,
		OpenapiPreview,
		Runner,
		ServerAuthProvider,
		ServerCreate,
		ServerOauthClientMode
	} from '#lib/types.js';

	type Mode = 'create' | 'edit';

	// `secret`: stored encrypted, never shown again. `hidden`: a stored secret the API
	// returned as HIDDEN_ENV; while its field stays blank the save sends HIDDEN_ENV
	// back, which keeps the stored value.
	type EnvRow = { id: number; key: string; value: string; secret: boolean; hidden: boolean };
	type HealthMode = 'none' | 'tool' | 'command';
	// Where a graphql server's schema comes from.
	type SchemaSource = 'introspect' | 'url' | 'pasted';
	const SCHEMA_SOURCES: { value: SchemaSource; title: string; hint: string }[] = [
		{ value: 'introspect', title: 'Introspect', hint: 'Asked of the endpoint on every start' },
		{ value: 'url', title: 'Schema URL', hint: 'SDL or introspection JSON, fetched on start' },
		{ value: 'pasted', title: 'Paste or upload', hint: 'Stored with the server' }
	];

	// Per-server auth options. `inherit` defers to the global default set on
	// the Server auth page.
	const AUTH_OPTIONS: { value: ServerAuthProvider; label: string }[] = [
		{ value: 'inherit', label: 'inherit' },
		{ value: 'none', label: 'none' },
		{ value: 'bearer', label: 'bearer' },
		{ value: 'oauth', label: 'oauth' }
	];

	let {
		mode = 'create',
		initial,
		oauthHasSecret = false,
		busy = false,
		error = null,
		submitLabel,
		onsubmit,
		oncancel,
		generalExtra
	}: {
		mode?: Mode;
		/** Prefill values (edit) or partial defaults (create). `slug` is only used
		 * in edit mode, where it's surfaced as an editable identity field. */
		initial?: (Partial<ServerCreate> & { slug?: string }) | null;
		/** Edit mode: whether a static OAuth client secret is already stored. The secret
		 * value is never returned, so the field starts blank and, if left blank, is omitted
		 * from the PATCH (kept) rather than cleared. */
		oauthHasSecret?: boolean;
		busy?: boolean;
		/** API error text to surface inline, if any. */
		error?: string | null;
		submitLabel?: string;
		/** Receives a fully-built ServerCreate-shaped payload. In edit mode it also
		 * carries `slug` when the operator renamed it. */
		onsubmit: (payload: ServerCreate & { slug?: string }) => void;
		oncancel?: () => void;
		/** Extra fields the page owns (e.g. the server's owner), shown at the end of General. */
		generalExtra?: Snippet;
	} = $props();

	// The runners offered in the form. For `docker` the stored shape is the OCI image ref
	// (command) + the container's own args; the backend synthesizes the hardened
	// `docker run …`. The docker runner is opt-in + root-equivalent — gated below.
	const RUNNERS: { value: Runner; label: string; hint: string }[] = [
		{ value: 'npx', label: 'npx', hint: 'Node package (npm)' },
		{ value: 'uvx', label: 'uvx', hint: 'Python package (uv)' },
		{ value: 'command', label: 'command', hint: 'Any local binary' },
		{ value: 'docker', label: 'docker', hint: 'Docker / OCI image' },
		{ value: 'remote', label: 'remote', hint: 'Remote HTTP/SSE URL' },
		{ value: 'openapi', label: 'openapi', hint: 'REST API from an OpenAPI spec' },
		{ value: 'graphql', label: 'graphql', hint: 'GraphQL API from its schema' }
	];

	// Runners that execute code on the box (mirrors the backend's policy.LOCAL_RUNNERS);
	// a restricted account may only use the rest, which just make HTTP calls.
	const LOCAL_RUNNERS: Runner[] = ['npx', 'uvx', 'command', 'docker'];
	const isLocalRunner = (r: Runner) => LOCAL_RUNNERS.includes(r);

	// Whether the (root-equivalent, opt-in) docker runner is enabled. Fetched once; when
	// off we surface a banner and block submitting a docker server. `null` = not yet known.
	let dockerEnabled = $state<boolean | null>(null);
	// Multi-user: whether this account may configure local runners (npx/uvx/command/
	// docker — code execution on the box). The backend enforces this regardless; the
	// form just hides what would only 403. Default true so a fetch failure (or a
	// pre-multi-user backend) keeps the full form.
	let localRunnersAllowed = $state(true);
	// What `inherit` resolves to, so the form can say it instead of making you recall it.
	let defaults = $state<{ auth: string; idle: number } | null>(null);
	onMount(() => {
		getSettings()
			.then((s) => {
				dockerEnabled = s.docker_runner;
				defaults = { auth: s.default_auth_provider, idle: s.idle_timeout_s };
			})
			.catch(() => (dockerEnabled = null));
		getAuthStatus()
			.then((a) => (localRunnersAllowed = a.user ? a.user.local_runners : true))
			.catch(() => (localRunnersAllowed = true));
	});

	// Restricted accounts get the HTTP-only runners (`remote`, `openapi`, `graphql`) plus whatever
	// the form is CURRENTLY set to:
	// in edit mode that keeps an admin-provisioned local server's runner visible
	// (the backend allows non-launch edits, so the form must still render/submit),
	// and in create mode the snap-to-remote effect below makes the extra entry moot.
	const offeredRunners = $derived(
		localRunnersAllowed
			? RUNNERS
			: RUNNERS.filter((r) => !isLocalRunner(r.value) || r.value === runner)
	);

	// A restricted account's CREATE form must not sit on the (default) npx runner
	// it can't submit — snap to remote once the permission resolves. Edit mode is
	// left alone: the seeded runner reflects a stored row, and the backend rejects
	// launch-affecting changes with a clear 403 if they're not allowed.
	$effect(() => {
		if (!localRunnersAllowed && mode === 'create' && isLocalRunner(runner)) {
			runner = 'remote';
			onRunnerChange();
		}
	});


	// ---- Form state -----------------------------------------------------------
	//
	// This is an *uncontrolled* form: `initial` seeds the fields once at mount and
	// the form owns its state thereafter (a later prop change won't clobber edits
	// in progress). We snapshot the seed in `untrack` so reading `initial` here
	// doesn't register a reactive dependency.

	function envToRows(env?: Record<string, string> | null, secrets?: string[]): EnvRow[] {
		return Object.entries(env ?? {}).map(([key, value], i) => {
			const hidden = value === HIDDEN_ENV;
			return {
				id: i,
				key,
				value: hidden ? '' : value,
				secret: hidden || (secrets ?? []).includes(key),
				hidden
			};
		});
	}

	// Reverse-engineer the friendly `pkg` + extra-args fields from a stored raw
	// command/args (edit / import), so the form reads naturally. `-y` (npx) is
	// treated as boilerplate.
	const seed = untrack(() => {
		const init = initial ?? {};
		const runner0: Runner = init.runner ?? 'npx';
		const args0 = init.args ?? [];
		let pkg0 = '';
		let extra0 = '';
		if (runner0 === 'npx') {
			const rest = args0[0] === '-y' ? args0.slice(1) : args0.slice(0);
			pkg0 = rest[0] ?? '';
			extra0 = rest.slice(1).join('\n');
		} else if (runner0 === 'uvx') {
			pkg0 = args0[0] ?? '';
			extra0 = args0.slice(1).join('\n');
		}
		// remote stores [transport] in args (command holds the upstream URL).
		// Canonicalize through the shared map so an imported/aliased transport (e.g.
		// 'http') resolves to a value the <select> actually offers — never blank.
		const transport0 =
			runner0 === 'remote'
				? (canonicalRemoteTransport(args0[0]) ?? 'streamable-http')
				: 'streamable-http';
		// openapi stores [] or [base URL override] in args (command holds the document URL).
		const baseUrl0 = runner0 === 'openapi' ? (args0[0] ?? '') : '';
		// graphql stores [] (introspect) or [schema URL] in args; a stored schema rides in
		// graphql_schema (command keeps the endpoint).
		const schemaUrl0 = runner0 === 'graphql' ? (args0[0] ?? '') : '';
		const schemaSource0: SchemaSource =
			runner0 === 'graphql' && init.graphql_schema
				? 'pasted'
				: schemaUrl0
					? 'url'
					: 'introspect';
		return {
			name: init.name ?? '',
			slug: init.slug ?? '',
			runner: runner0,
			command: init.command ?? '',
			argsText: args0.join('\n'),
			runArgsText: (init.run_args ?? []).join('\n'),
			pkg: pkg0,
			extraArgsText: extra0,
			transport: transport0,
			baseUrl: baseUrl0,
			schemaUrl: schemaUrl0,
			schemaSource: schemaSource0,
			openapiDocument: init.openapi_document ?? '',
			graphqlSchema: init.graphql_schema ?? '',
			setupScript: init.setup_script ?? '',
			repoUrl: init.repo_url ?? '',
			repoRef: init.repo_ref ?? '',
			postCloneScript: init.post_clone_script ?? '',
			cwd: init.cwd ?? '',
			pinMcp1: init.pin_mcp1 ?? false,
			mcpHttp: init.mcp_http ?? true,
			restOpenapi: init.rest_openapi ?? false,
			normalizeSchemaDialect: init.normalize_schema_dialect ?? false,
			serializeClientRequests: init.serialize_client_requests ?? false,
			attachStderrOnError: init.attach_stderr_on_error ?? false,
			// Blank = inherit the global default (null); "0" pins the server always-on.
			idleTimeoutText:
				init.idle_timeout_s === null || init.idle_timeout_s === undefined
					? ''
					: String(init.idle_timeout_s),
			// Blank = inherit MCPE_START_TIMEOUT_S / MCPE_REPO_BUILD_TIMEOUT_S (null).
			startTimeoutText: init.start_timeout_s == null ? '' : String(init.start_timeout_s),
			repoBuildTimeoutText:
				init.repo_build_timeout_s == null ? '' : String(init.repo_build_timeout_s),
			// Health check: one form (tool call or shell command), or none.
			healthMode: (init.health_check_tool
				? 'tool'
				: init.health_check_command
					? 'command'
					: 'none') as HealthMode,
			healthTool: init.health_check_tool ?? '',
			healthArgsText:
				init.health_check_arguments && Object.keys(init.health_check_arguments).length > 0
					? JSON.stringify(init.health_check_arguments, null, 2)
					: '',
			healthCommand: init.health_check_command ?? '',
			healthIntervalText:
				init.health_check_interval_s == null ? '' : String(init.health_check_interval_s),
			startAfter: init.enabled ?? true,
			authProvider: init.auth_provider ?? 'inherit',
			oauth: init.oauth ?? false,
			oauthScopes: init.oauth_scopes ?? '',
			oauthClientId: init.oauth_client_id ?? '',
			oauthClientSecret: init.oauth_client_secret ?? '',
			oauthClientMode: init.oauth_client_mode ?? 'inherit',
			envRows: envToRows(init.env, init.secret_env)
		};
	});

	let name = $state(seed.name);
	// Slug is the public routing identity (/s/<slug>/). Editable only in edit mode;
	// `originalSlug` lets us warn (and skip the PATCH field) only on an actual rename.
	const originalSlug = seed.slug;
	let slug = $state(seed.slug);
	let runner = $state<Runner>(seed.runner);

	// Raw command + args are what the backend stores. In friendly mode they are
	// derived from `pkg` + `extraArgs`; the Advanced disclosure edits them
	// directly. `command` (for runner=command) is edited there too.
	let command = $state(seed.command);
	let argsText = $state(seed.argsText);

	// Docker runner only: extra `docker run` options placed before the image
	// (--name, --shm-size=1g, …). The backend validates them and rejects the
	// few that would break the runner (-d, -e/--env/--env-file, '--').
	let runArgsText = $state(seed.runArgsText);

	// Friendly inputs (npx/uvx): the package/tool name, plus any extra args.
	let pkg = $state(seed.pkg);
	let extraArgsText = $state(seed.extraArgsText);

	// Remote runner: the upstream transport (command holds the URL; args = [transport]).
	let transport = $state(seed.transport);
	// OpenAPI runner: optional override for the API base URL (blank = the document's own
	// `servers` entry; command holds the document URL; args = [] or [baseUrl]).
	let baseUrl = $state(seed.baseUrl);
	// …or the document itself, pasted or loaded from a file (command blank then).
	let openapiDocument = $state(seed.openapiDocument);
	let specPasted = $state(seed.openapiDocument.length > 0);
	// GraphQL runner: command holds the endpoint; the schema comes from introspecting it,
	// a schema URL (args = [url]), or a pasted/uploaded schema (graphqlSchema).
	let schemaSource = $state<SchemaSource>(seed.schemaSource);
	let graphqlSchema = $state(seed.graphqlSchema);
	let schemaFileError = $state('');

	async function loadSchemaFile(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = ''; // picking the same file again still fires
		if (!file) return;
		try {
			graphqlSchema = await file.text();
			schemaFileError = '';
		} catch {
			schemaFileError = `Couldn't read ${file.name}.`;
		}
	}
	let schemaUrl = $state(seed.schemaUrl);
	let specFileError = $state('');

	async function loadSpecFile(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = ''; // picking the same file again still fires
		if (!file) return;
		try {
			openapiDocument = await file.text();
			specFileError = '';
		} catch {
			specFileError = `Couldn't read ${file.name}.`;
		}
	}
	let setupScript = $state(seed.setupScript);

	// Remote runner upstream auth: static Headers (the default) vs OAuth. When OAuth is
	// on, mcpelevator runs the provider sign-in and stores/refreshes tokens; scopes and
	// static client credentials are optional (empty client id = Dynamic Client Registration).
	let oauth = $state(seed.oauth);
	let oauthScopes = $state(seed.oauthScopes);
	let oauthClientId = $state(seed.oauthClientId);
	let oauthClientSecret = $state(seed.oauthClientSecret);
	// Client identity for sign-ins: inherit the instance-wide setting, or pin
	// auto/CIMD/DCR for this server. Moot when a static client id is set.
	let oauthClientMode = $state<ServerOauthClientMode>(seed.oauthClientMode);
	// Open the client-credentials disclosure when there's already an id or a stored secret.
	// Initial capture only (uncontrolled form), so untrack the prop read.
	let oauthClientOpen = $state(untrack(() => !!seed.oauthClientId || oauthHasSecret));
	// Edit mode only: explicitly remove a stored (write-only) secret while keeping the client id
	// — e.g. switching a confidential client to a public one. Blank alone means "keep".
	let oauthRemoveSecret = $state(false);

	let cwd = $state(seed.cwd);
	// Local runners: launch from a git checkout mcpelevator clones and keeps at repoRef,
	// running postCloneScript (install + build) there when the commit or script changes.
	let repoUrl = $state(seed.repoUrl);
	let repoRef = $state(seed.repoRef);
	let postCloneScript = $state(seed.postCloneScript);
	let repoOpen = $state(seed.repoUrl.trim().length > 0);
	// uvx only: launch with the Python mcp SDK pinned <2 (compatibility escape hatch).
	let pinMcp1 = $state(seed.pinMcp1);
	let mcpHttp = $state(seed.mcpHttp);
	let restOpenapi = $state(seed.restOpenapi);
	let normalizeSchemaDialect = $state(seed.normalizeSchemaDialect);
	// Stdio runners only: route the child's roots/sampling/elicitation to the caller.
	let serializeClientRequests = $state(seed.serializeClientRequests);
	// Needs serializeClientRequests: only then is a call's stderr its own (issue #227).
	let attachStderrOnError = $state(seed.attachStderrOnError);
	let idleTimeoutText = $state(seed.idleTimeoutText);
	let startTimeoutText = $state(seed.startTimeoutText);
	let repoBuildTimeoutText = $state(seed.repoBuildTimeoutText);
	let healthMode = $state<HealthMode>(seed.healthMode);
	let healthTool = $state(seed.healthTool);
	let healthArgsText = $state(seed.healthArgsText);
	let healthCommand = $state(seed.healthCommand);
	let healthIntervalText = $state(seed.healthIntervalText);
	let authProvider = $state<ServerAuthProvider>(seed.authProvider);
	let startAfter = $state(seed.startAfter);
	let advancedOpen = $state(seed.setupScript.trim().length > 0 || seed.cwd.trim().length > 0);
	// Exposure, auth and idle sit behind one disclosure: a first server needs none of
	// them changed. The built-in server's edit form is ONLY these, so it opens there.
	let accessOpen = $state(seed.runner === 'mcpelevator');

	let envRows = $state<EnvRow[]>(seed.envRows);

	// Compare editable values only, across all form tabs. A reverted change is clean.
	export function draftSnapshot() {
		return JSON.stringify([
			name, slug, runner, command, argsText, runArgsText, pkg, extraArgsText,
			transport, baseUrl, openapiDocument, specPasted, schemaSource, graphqlSchema, schemaUrl,
			setupScript, oauth, oauthScopes, oauthClientId, oauthClientSecret, oauthClientMode,
			oauthRemoveSecret, cwd, repoUrl, repoRef, postCloneScript, pinMcp1, mcpHttp,
			restOpenapi, normalizeSchemaDialect, serializeClientRequests, attachStderrOnError,
			idleTimeoutText, startTimeoutText, repoBuildTimeoutText, healthMode, healthTool,
			healthArgsText, healthCommand, healthIntervalText, authProvider,
			envRows.map(row => [row.key, submittedEnvValue(row), row.secret])
		]);
	}
	let baseline = untrack(draftSnapshot);
	export function hasUnsavedChanges() { return draftSnapshot() !== baseline; }
	export function markSaved(snapshot: string) { baseline = snapshot; }

	let envSeq = seed.envRows.length;

	// ---- Sync helpers ---------------------------------------------------------

	function splitLines(text: string): string[] {
		return text
			.split('\n')
			.map((l) => l.trim())
			.filter((l) => l.length > 0);
	}

	// Build the raw command + args from the friendly fields. Called on every
	// friendly-field edit and on runner change so Advanced always reflects them.
	function syncFromFriendly() {
		const extra = splitLines(extraArgsText);
		if (runner === 'npx') {
			command = 'npx';
			argsText = ['-y', ...(pkg ? [pkg] : []), ...extra].join('\n');
		} else if (runner === 'uvx') {
			command = 'uvx';
			argsText = [...(pkg ? [pkg] : []), ...extra].join('\n');
		}
		// runner === 'command': command + argsText are edited directly.
	}

	// A whole `npx …` / `uvx …` line pasted into the package field is split into the
	// runner, package and extra args (and names an unnamed server) instead of landing
	// as one long "package".
	let pasteNote = $state('');
	function applyLaunchLine(text: string): boolean {
		const parsed = parseLaunchLine(text);
		if (!parsed) return false;
		runner = parsed.runner;
		pkg = parsed.pkg;
		extraArgsText = parsed.extra.join('\n');
		if (!name.trim()) name = nameFromPackage(parsed.pkg);
		onRunnerChange();
		pasteNote = `Split the ${parsed.runner} command into package and arguments.`;
		return true;
	}
	function onPkgPaste(event: ClipboardEvent) {
		if (applyLaunchLine(event.clipboardData?.getData('text') ?? '')) event.preventDefault();
	}
	// Typed (or autofilled) rather than pasted: split it when the field is left, and
	// again on submit, so `npx -y npx -y @pkg` can never reach the launch line.
	function splitTypedLaunchLine() {
		if (friendly) applyLaunchLine(pkg);
	}

	function onRunnerChange() {
		// Re-derive raw config for the newly selected runner.
		if (runner === 'command' || runner === 'docker') {
			// command/docker edit command + args directly; nothing to derive.
		} else {
			syncFromFriendly();
		}
		if (
			(runner === 'docker' || runner === 'remote' || runner === 'openapi' || runner === 'graphql') &&
			setupScript.trim()
		) {
			advancedOpen = true;
		}
	}

	function onCommandInput(event: Event) {
		const value = (event.currentTarget as HTMLInputElement).value;
		if (setupScript.trim() && isDockerLauncher(value)) advancedOpen = true;
	}

	function addEnvRow() {
		envRows = [...envRows, { id: envSeq++, key: '', value: '', secret: false, hidden: false }];
	}

	function removeEnvRow(id: number) {
		envRows = envRows.filter((r) => r.id !== id);
	}

	// ---- Derived preview + validity ------------------------------------------

	const resolvedArgs = $derived(splitLines(argsText));

	// The pin is injected by the backend at launch, not stored in args — mirror
	// that here (shared #lib/uvxPin logic) so "Will run" shows the real argv.
	const previewArgs = $derived(withPin(command, resolvedArgs, runner === 'uvx' && pinMcp1));
	const previewCommand = $derived(
		[command, ...previewArgs].filter((p) => p.length > 0).map(quoteIfNeeded).join(' ')
	);

	const isRemote = $derived(runner === 'remote');
	const isOpenapi = $derived(runner === 'openapi');
	const isGraphql = $derived(runner === 'graphql');
	// No local process: the server is reached over HTTP, so it has headers instead of an
	// environment, and no working directory, setup script, or stdio-only options.
	const isHttpUpstream = $derived(isRemote || isOpenapi || isGraphql);
	const isDocker = $derived(runner === 'docker');
	const commandUsesDocker = $derived(
		(runner === 'npx' || runner === 'uvx' || runner === 'command') && isDockerLauncher(command)
	);
	const setupUsesDocker = $derived(isDocker || commandUsesDocker);
	const setupAllowed = $derived(!isHttpUpstream && !setupUsesDocker);
	const setupBlocked = $derived(!setupAllowed && setupScript.trim().length > 0);
	// A checkout needs a host process to run in, and a post-clone script needs a checkout.
	const repoAllowed = $derived(!isRemote && !isDocker && !isOpenapi && !isGraphql);
	// A server launched from a checkout: the only kind with a build deadline to set.
	const hasCheckout = $derived(repoAllowed && repoUrl.trim().length > 0);
	const repoBlocked = $derived(
		(!repoAllowed && (repoUrl.trim().length > 0 || postCloneScript.trim().length > 0)) ||
			(postCloneScript.trim().length > 0 && !repoUrl.trim())
	);
	// A docker server is only *started* when created with "Start after creating" on; editing
	// or saving a disabled docker server is always allowed (the backend gates on enable, not
	// on storing a disabled row) so an imported config can be reviewed first.
	const dockerDisabled = $derived(isDocker && dockerEnabled === false);
	const dockerBlocked = $derived(dockerDisabled && mode === 'create' && startAfter);
	const nameValid = $derived(name.trim().length > 0);
	// The built-in mcpelevator server has no stored launch line (its runner derives it).
	const isBuiltin = $derived(runner === 'mcpelevator');
	const specFromDocument = $derived(isOpenapi && specPasted);
	const commandValid = $derived(
		isBuiltin || (specFromDocument ? openapiDocument.trim() : command.trim()).length > 0
	);
	// Blank = inherit; otherwise a whole non-negative number of seconds.
	const idleTimeoutValid = $derived(
		idleTimeoutText.trim() === '' || /^\d+$/.test(idleTimeoutText.trim())
	);
	// Startup deadlines: blank = inherit; otherwise 1 second to a day (the backend's range).
	const MAX_STARTUP_TIMEOUT_S = 86400;
	const startupTimeoutValid = (text: string) => {
		const t = text.trim();
		if (t === '') return true;
		if (!/^\d+$/.test(t)) return false;
		const n = Number(t);
		return n >= 1 && n <= MAX_STARTUP_TIMEOUT_S;
	};
	const parseTimeout = (text: string) => (text.trim() === '' ? null : Number(text.trim()));
	const startTimeoutValid = $derived(startupTimeoutValid(startTimeoutText));
	const repoBuildTimeoutValid = $derived(startupTimeoutValid(repoBuildTimeoutText));

	// Health check. A shell command runs on this host like the setup script, so it is
	// offered where a setup script is (npx/uvx/command); a tool call works for any runner.
	const MIN_HEALTH_CHECK_INTERVAL_S = 10;
	const healthArgs = $derived.by((): { ok: boolean; value: Record<string, unknown> | null } => {
		const t = healthArgsText.trim();
		if (t === '') return { ok: true, value: null };
		try {
			const parsed: unknown = JSON.parse(t);
			if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
				return { ok: false, value: null };
			}
			const obj = parsed as Record<string, unknown>;
			return { ok: true, value: Object.keys(obj).length > 0 ? obj : null };
		} catch {
			return { ok: false, value: null };
		}
	});
	const healthIntervalValid = $derived.by(() => {
		const t = healthIntervalText.trim();
		if (t === '') return true;
		if (!/^\d+$/.test(t)) return false;
		const n = Number(t);
		return n >= MIN_HEALTH_CHECK_INTERVAL_S && n <= MAX_STARTUP_TIMEOUT_S;
	});
	const healthCommandBlocked = $derived(healthMode === 'command' && !setupAllowed);
	const healthValid = $derived(
		healthMode === 'none' ||
			(healthMode === 'tool' && healthTool.trim().length > 0 && healthArgs.ok && healthIntervalValid) ||
			(healthMode === 'command' &&
				!healthCommandBlocked &&
				healthCommand.trim().length > 0 &&
				healthIntervalValid)
	);

	// The hardened `docker run …` the backend will synthesize, live as the operator types
	// (an honest preview; the exact hardening flags are elided as […]). Mirrors the real
	// argv order: hardening defaults, `-e NAME` per env var (names only — values never
	// enter the command), the operator's run options (last, so a repeated flag overrides
	// the defaults), then `--` and the image + container args.
	const resolvedRunArgs = $derived(splitLines(runArgsText));
	const dockerEnvNames = $derived(
		envRows.map((r) => r.key.trim()).filter((k) => k.length > 0)
	);
	const dockerPreview = $derived(
		[
			// static prefix (kept verbatim — it isn't user input), then the user-provided
			// pieces, each quoted only if it contains whitespace.
			'docker run -i --rm --init […]',
			...dockerEnvNames.flatMap((k) => ['-e', k]).map(quoteIfNeeded),
			...resolvedRunArgs.map(quoteIfNeeded),
			'--',
			...[command.trim() || '<image>', ...resolvedArgs].filter((p) => p.length > 0).map(quoteIfNeeded)
		].join(' ')
	);
	// A remote server's "command" is an upstream URL. Parse it (rather than regex) so the
	// client-side rule matches the backend's normalize_remote: http(s) scheme + a real
	// hostname, no whitespace. This rejects hostless values like "https://:443/mcp" that
	// the regex let through and the backend would 400.
	function isValidRemoteUrl(value: string): boolean {
		const trimmed = value.trim();
		if (!trimmed || /\s/.test(trimmed)) return false;
		try {
			const url = new URL(trimmed);
			return (url.protocol === 'http:' || url.protocol === 'https:') && url.hostname.length > 0;
		} catch {
			return false;
		}
	}

	function isDockerLauncher(value: string): boolean {
		const command = value.trim();
		const normalized = command.replaceAll('\\', '/');
		const basename = normalized.split('/').at(-1)?.toLowerCase();
		if (basename !== 'docker' && basename !== 'docker.exe') return false;
		if (!normalized.includes('/')) return true;
		return /^[/.~]/.test(normalized) || /^[a-zA-Z]:/.test(command);
	}
	const remoteUrlValid = $derived(
		!isHttpUpstream || specFromDocument || isValidRemoteUrl(command)
	);
	const baseUrlValid = $derived(!isOpenapi || !baseUrl.trim() || isValidRemoteUrl(baseUrl));
	const schemaValid = $derived(
		!isGraphql ||
			(schemaSource === 'url'
				? isValidRemoteUrl(schemaUrl)
				: schemaSource === 'pasted'
					? graphqlSchema.trim().length > 0
					: true)
	);

	// What a GraphQL schema would serve (one tool per query and mutation field), read
	// without credentials. Debounced; a stale answer is dropped, as for the OpenAPI preview.
	let gqlPreview = $state<GraphqlPreview | null>(null);
	let gqlPreviewSeq = 0;
	$effect(() => {
		const source = !isGraphql
			? null
			: schemaSource === 'pasted'
				? graphqlSchema.trim() && { command: command.trim(), args: [], document: graphqlSchema }
				: schemaSource === 'url'
					? isValidRemoteUrl(schemaUrl) && {
							command: command.trim(),
							args: [schemaUrl.trim()],
							document: ''
						}
					: isValidRemoteUrl(command) && { command: command.trim(), args: [], document: '' };
		const seq = ++gqlPreviewSeq;
		gqlPreview = null;
		if (!source) return;
		const timer = setTimeout(() => {
			previewGraphql(source.command, source.args, source.document)
				.then((result) => {
					if (seq === gqlPreviewSeq) gqlPreview = result;
				})
				.catch(() => {
					if (seq === gqlPreviewSeq) gqlPreview = null;
				});
		}, 600);
		return () => clearTimeout(timer);
	});

	// What the document itself says to call, shown under the base URL field so an operator
	// sees (say) Coolify Cloud's URL before saving a server meant for their own instance.
	// Debounced; a stale answer (the field changed meanwhile) is dropped.
	let specPreview = $state<OpenapiPreview | null>(null);
	let previewSeq = 0;
	$effect(() => {
		const source = !isOpenapi
			? null
			: specPasted
				? openapiDocument.trim() && { command: '', document: openapiDocument }
				: isValidRemoteUrl(command) && { command: command.trim(), document: '' };
		const seq = ++previewSeq;
		// Cleared on every change, so the form never describes a document it isn't saving.
		specPreview = null;
		if (!source) return;
		const timer = setTimeout(() => {
			previewOpenapi(source.command, source.document)
				.then((result) => {
					if (seq === previewSeq) specPreview = result;
				})
				.catch(() => {
					if (seq === previewSeq) specPreview = null;
				});
		}, 600);
		return () => clearTimeout(timer);
	});

	// Mirror the backend's slugify so the operator sees the value that will actually
	// be stored (lowercased, non-alphanumerics collapsed to single dashes).
	function slugify(value: string): string {
		return (
			value
				.trim()
				.toLowerCase()
				.replace(/[^a-z0-9]+/g, '-')
				.replace(/^-+|-+$/g, '') || 'server'
		);
	}
	const normalizedSlug = $derived(slugify(slug));
	const slugChanged = $derived(mode === 'edit' && normalizedSlug !== originalSlug);

	// Every check that blocks Save for a field inside the collapsible "Exposure &
	// access" group. A closed group would hide the field and its message, leaving
	// Save dimmed with no reason, so any of these failing opens it.
	const startupTimeoutsValid = $derived(
		startTimeoutValid && (!hasCheckout || repoBuildTimeoutValid)
	);
	const accessGroupValid = $derived(
		idleTimeoutValid && startupTimeoutsValid && (isBuiltin || healthValid)
	);

	const canSubmit = $derived(
		nameValid &&
			commandValid &&
			remoteUrlValid &&
			baseUrlValid &&
			schemaValid &&
			accessGroupValid &&
			!dockerBlocked &&
			!setupBlocked &&
			!repoBlocked &&
			!busy
	);

	// What the collapsed "Exposure & access" row says, so closing it hides nothing.
	const accessSummary = $derived.by(() => {
		const surfaces =
			mcpHttp && restOpenapi ? 'MCP + REST' : mcpHttp ? 'MCP' : restOpenapi ? 'REST only' : 'not exposed';
		const auth =
			authProvider === 'inherit'
				? `auth: ${defaults ? `${defaults.auth} (default)` : 'instance default'}`
				: `auth: ${authProvider}`;
		const idle = idleTimeoutText.trim();
		const idleSecs = idle === '' ? (defaults?.idle ?? null) : Number(idle);
		const idleText =
			idleSecs === null
				? 'idle: default'
				: (idleSecs === 0 ? 'always on' : `idle: ${idleSecs}s`) + (idle === '' ? ' (default)' : '');
		return `${surfaces} · ${auth} · ${idleText}`;
	});
	$effect(() => {
		if (!accessGroupValid) accessOpen = true;
	});

	// Why Create is disabled, said next to it instead of a silently dimmed button.
	const COMMAND_MISSING: Record<string, string> = {
		npx: 'Add the npm package.',
		uvx: 'Add the Python package.',
		command: 'Add a command.',
		docker: 'Add an image.',
		remote: "Add the server's URL.",
		openapi: 'Add the OpenAPI document URL, or paste the document.',
		graphql: 'Add the GraphQL endpoint URL.'
	};
	const submitBlocker = $derived.by(() => {
		if (busy) return null;
		if (!nameValid) return 'Add a name.';
		if (!commandValid) return COMMAND_MISSING[runner] ?? 'Add a command.';
		if (!remoteUrlValid) return 'Enter a full http(s) URL.';
		if (!baseUrlValid) return 'The base URL must be a full http(s) URL.';
		if (!schemaValid)
			return schemaSource === 'url'
				? "The schema URL must be a full http(s) URL."
				: 'Paste the GraphQL schema, or choose another schema source.';
		if (!idleTimeoutValid) return 'Idle shutdown must be a whole number of seconds.';
		if (!startupTimeoutsValid) return 'Fix the startup timeout under Lifecycle.';
		if (!isBuiltin && !healthValid)
			return healthCommandBlocked
				? "This runner can't run a health-check command: call a tool instead."
				: 'Finish the health check under Lifecycle.';
		if (dockerBlocked) return 'The Docker runner is off: turn off “Start after creating” to save it.';
		if (setupBlocked) return "This runner can't run a setup script: clear it under Advanced.";
		if (repoBlocked) return 'Fix the source repository settings above.';
		return null;
	});
	const submitHintId = $props.id();

	// ---- Sections (edit mode) ------------------------------------------------
	// Editing an existing server shows the form as sections, one at a time; creating
	// keeps the single guided page with exposure, lifecycle and auth folded away.
	type FormTab = 'general' | 'launch' | 'env' | 'exposure' | 'lifecycle' | 'auth';
	const tabbed = $derived(mode === 'edit');
	let tab = $state<FormTab>('general');
	const formTabs = $derived(
		(
			[
				{ id: 'general', label: 'General' },
				{ id: 'launch', label: 'Launch' },
				{ id: 'env', label: isHttpUpstream ? 'Headers' : 'Environment' },
				{ id: 'exposure', label: 'Exposure' },
				{ id: 'lifecycle', label: 'Lifecycle' },
				{ id: 'auth', label: 'Auth' }
			] as { id: FormTab; label: string }[]
		).filter((t) => !isBuiltin || (t.id !== 'launch' && t.id !== 'env'))
	);
	function shown(id: FormTab): boolean {
		return !tabbed || tab === id;
	}
	// The ARIA tabs pattern's panel side, in edit mode only (create shows every section).
	function panel(id: FormTab) {
		return tabbed
			? { role: 'tabpanel', id: `srv-panel-${id}`, 'aria-labelledby': `srv-tab-${id}` }
			: {};
	}
	// Open a section from outside the tab bar (the Save hint's "Go to …"), and move focus
	// to its tab: the button that was clicked disappears once that section is open.
	function openTab(id: FormTab) {
		tab = id;
		void tick().then(() => document.getElementById(`srv-tab-${id}`)?.focus());
	}

	// The section holding the field that blocks Save, in the order submitBlocker checks.
	const blockerTab = $derived.by((): FormTab | null => {
		if (busy) return null;
		if (!nameValid) return 'general';
		if (!commandValid || !remoteUrlValid || !baseUrlValid || !schemaValid) return 'launch';
		if (!idleTimeoutValid || !startupTimeoutsValid) return 'lifecycle';
		if (!isBuiltin && !healthValid) return 'lifecycle';
		if (dockerBlocked || setupBlocked || repoBlocked) return 'launch';
		return null;
	});
	const blockerLabel = $derived(formTabs.find((t) => t.id === blockerTab)?.label ?? null);

	function onTabKey(e: KeyboardEvent) {
		const keys: Record<string, number> = { ArrowRight: 1, ArrowLeft: -1 };
		if (!(e.key in keys) && e.key !== 'Home' && e.key !== 'End') return;
		e.preventDefault();
		const ids = formTabs.map((t) => t.id);
		const at = ids.indexOf(tab);
		const next =
			e.key === 'Home'
				? 0
				: e.key === 'End'
					? ids.length - 1
					: (at + keys[e.key] + ids.length) % ids.length;
		tab = ids[next];
		document.getElementById(`srv-tab-${tab}`)?.focus();
	}

	function submittedEnvValue(row: EnvRow) {
		return row.hidden && row.value === '' ? HIDDEN_ENV : row.value;
	}

	function buildEnv(): Record<string, string> {
		const out: Record<string, string> = {};
		for (const row of envRows) {
			const k = row.key.trim();
			if (k) out[k] = submittedEnvValue(row);
		}
		return out;
	}

	// The client secret is write-only: not returned by the API, so the field starts blank.
	// A typed value is sent; blank in edit mode with an existing secret is OMITTED (kept),
	// otherwise null (no secret).
	function oauthSecretPayload(): string | null | undefined {
		if (!(isRemote && oauth)) return null;
		// A secret is only meaningful with a client id. If the id is cleared (switching a
		// static client back to Dynamic Client Registration), clear the secret too —
		// otherwise the PATCH would omit it, the backend would keep the old secret, and it
		// would reject the update as a secret-without-id.
		if (!oauthClientId.trim()) return null;
		// "Remove" wins over any typed value FIRST: the field is disabled while the box is
		// ticked, but a secret typed before ticking it would otherwise linger in state and
		// get sent — resurrecting the very secret the operator asked to drop.
		if (mode === 'edit' && oauthHasSecret && oauthRemoveSecret) return null;
		// Send the secret VERBATIM — it's an opaque credential, so don't .trim() the value
		// (a provider secret may legitimately carry edge whitespace); only use a trimmed
		// check to tell "typed something" from "left blank".
		if (oauthClientSecret.trim()) return oauthClientSecret;
		// Blank: keep the stored secret in edit mode; otherwise no secret.
		if (mode === 'edit' && oauthHasSecret) return undefined;
		return null;
	}

	function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		splitTypedLaunchLine();
		if (!canSubmit) return;
		const payload: ServerCreate & { slug?: string } = {
			name: name.trim(),
			runner,
			command: specFromDocument ? '' : command.trim(),
			// openapi: only when pasted ('' tells the backend to fetch `command`); graphql:
			// only when pasted ('' = introspect, or the schema URL).
			openapi_document: specFromDocument ? openapiDocument : '',
			// graphql only, and only when pasted ('' = introspect, or the schema URL).
			graphql_schema: isGraphql && schemaSource === 'pasted' ? graphqlSchema : '',
			// remote stores [transport] in args, openapi [] or [base URL]; neither has a
			// local process, so no cwd. docker stores command=image + args=container args,
			// and cwd is meaningless.
			args: isRemote
				? [transport]
				: isOpenapi
					? baseUrl.trim()
						? [baseUrl.trim()]
						: []
					: isGraphql
						? schemaSource === 'url'
							? [schemaUrl.trim()]
							: []
						: resolvedArgs,
			// docker only: extra `docker run` options before the image (empty elsewhere,
			// matching the backend's normalization).
			run_args: isDocker ? resolvedRunArgs : [],
			// Preserve executable text byte-for-byte; canonicalize whitespace-only input to blank.
			setup_script: setupScript.trim() ? setupScript : '',
			// Always sent (blank clears) so an edit can drop the checkout, and a runner
			// switch can't strand one the backend would refuse.
			repo_url: repoAllowed ? repoUrl.trim() : '',
			repo_ref: repoAllowed && repoUrl.trim() ? repoRef.trim() : '',
			post_clone_script:
				repoAllowed && repoUrl.trim() && postCloneScript.trim() ? postCloneScript : '',
			env: buildEnv(),
			secret_env: envRows.filter((r) => r.secret && r.key.trim()).map((r) => r.key.trim()),
			cwd: isHttpUpstream || isDocker ? null : cwd.trim() ? cwd.trim() : null,
			// uvx only; the backend forces it off elsewhere, but keep the payload
			// honest so a runner switch clears it client-side too.
			pin_mcp1: runner === 'uvx' && pinMcp1,
			mcp_http: mcpHttp,
			rest_openapi: restOpenapi,
			normalize_schema_dialect: normalizeSchemaDialect,
			// Stdio runners only; a remote upstream has its own session per request, so the
			// bridge ignores it there — keep the payload honest on a runner switch.
			serialize_client_requests: !isHttpUpstream && serializeClientRequests,
			attach_stderr_on_error: !isHttpUpstream && serializeClientRequests && attachStderrOnError,
			idle_timeout_s: idleTimeoutText.trim() === '' ? null : Number(idleTimeoutText.trim()),
			start_timeout_s: parseTimeout(startTimeoutText),
			// Only a checkout has a build to time; dropping the repo drops its override.
			repo_build_timeout_s: hasCheckout ? parseTimeout(repoBuildTimeoutText) : null,
			// One form or none; the unused fields are sent as null so a switch clears them.
			health_check_tool: !isBuiltin && healthMode === 'tool' ? healthTool.trim() : null,
			health_check_arguments:
				!isBuiltin && healthMode === 'tool' ? healthArgs.value : null,
			health_check_command:
				!isBuiltin && healthMode === 'command' && setupAllowed ? healthCommand : null,
			health_check_interval_s:
				!isBuiltin && healthMode !== 'none' ? parseTimeout(healthIntervalText) : null,
			auth_provider: authProvider,
			// Upstream OAuth only applies to remote; the backend forces it off elsewhere,
			// but keep the payload honest so a runner switch clears it client-side too.
			oauth: isRemote && oauth,
			oauth_scopes: isRemote && oauth ? oauthScopes.trim() : '',
			oauth_client_id: isRemote && oauth ? oauthClientId.trim() || null : null,
			oauth_client_secret: oauthSecretPayload(),
			oauth_client_mode: isRemote && oauth ? oauthClientMode : 'inherit'
		};
		if (mode === 'create') payload.enabled = startAfter;
		// Only send a slug when it's actually a rename, so an unchanged edit doesn't
		// touch identity.
		if (slugChanged) payload.slug = normalizedSlug;
		onsubmit(payload);
	}

	const friendly = $derived(runner === 'npx' || runner === 'uvx');
	const pkgLabel = $derived(runner === 'uvx' ? 'Package / tool' : 'npm package');
	const pkgPlaceholder = $derived(
		runner === 'uvx'
			? 'mcp-server-time'
			: '@modelcontextprotocol/server-memory'
	);
</script>

<form class="flex flex-col gap-7" onsubmit={handleSubmit} novalidate>
	{#if tabbed}
		<!-- Sections of the edit form. Every field stays mounted (a hidden section is only
		     display:none), so values and validation survive switching. -->
		<div
			class="sticky top-14 z-20 -mx-4 border-b border-[var(--color-line)] bg-[color-mix(in_oklab,var(--color-canvas)_92%,transparent)] px-4 backdrop-blur-md sm:mx-0 sm:px-0"
		>
			<div
				role="tablist"
				aria-label="Server settings sections"
				tabindex="-1"
				onkeydown={onTabKey}
				class="-mb-px flex gap-1 overflow-x-auto"
			>
				{#each formTabs as t (t.id)}
					<button
						type="button"
						role="tab"
						id={`srv-tab-${t.id}`}
						aria-selected={tab === t.id}
						aria-controls={`srv-panel-${t.id}`}
						tabindex={tab === t.id ? 0 : -1}
						onclick={() => (tab = t.id)}
						class="relative flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-sm whitespace-nowrap transition"
						style={tab === t.id
							? 'border-color: var(--color-accent); color: var(--color-ink); font-weight: 600;'
							: 'border-color: transparent; color: var(--color-ink-muted);'}
					>
						{t.label}
						{#if blockerTab === t.id}
							<span
								class="size-1.5 rounded-full"
								style="background-color: var(--color-state-failed);"
								title="Needs a fix before you can save"
							></span>
						{/if}
					</button>
				{/each}
			</div>
		</div>
	{/if}

	<div class="contents" hidden={!shown('general')} {...panel('general')}>
	<!-- Name -->
	<div class="flex flex-col gap-2">
		<label for="srv-name" class="text-sm font-medium text-[var(--color-ink)]">
			Name
		</label>
		<input
			id="srv-name"
			type="text"
			bind:value={name}
			required
			autocomplete="off"
			spellcheck="false"
			placeholder="memory"
			class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
		/>
		<p class="text-xs text-[var(--color-ink-dim)]">
			A human label. The slug is derived from it automatically.
		</p>
	</div>

	<!-- Slug (edit only): the public routing identity -->
	{#if mode === 'edit'}
		<div class="flex flex-col gap-2">
			<label for="srv-slug" class="text-sm font-medium text-[var(--color-ink)]">
				Slug
			</label>
			<input
				id="srv-slug"
				type="text"
				bind:value={slug}
				autocomplete="off"
				spellcheck="false"
				placeholder="memory"
				class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
			/>
			<p class="text-xs text-[var(--color-ink-dim)]">
				Identifies the server in its URLs:
				<code class="font-mono text-[var(--color-ink-muted)]">/s/{normalizedSlug}/mcp</code>.
			</p>
			{#if slugChanged}
				<p
					class="flex items-start gap-2 rounded-lg border px-3 py-2.5 text-xs leading-relaxed"
					style="border-color: color-mix(in oklab, var(--color-state-failed) 30%, transparent); background-color: color-mix(in oklab, var(--color-state-failed) 8%, transparent); color: var(--color-ink-muted);"
				>
					<svg
						class="mt-0.5 size-4 shrink-0 text-[var(--color-state-failed)]"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
						<path d="M12 9v4M12 17h.01" />
					</svg>
					<span>
						Changing the slug from
						<code class="font-mono text-[var(--color-ink)]">{originalSlug}</code> to
						<code class="font-mono text-[var(--color-ink)]">{normalizedSlug}</code>
						changes this server's MCP URL. Any client already pointed at the
						old address (Claude Desktop, etc.) will need to be re-pointed.
					</span>
				</p>
			{/if}
		</div>
	{/if}
	{#if isBuiltin}
		<p
			class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3 text-xs leading-relaxed text-[var(--color-ink-muted)]"
		>
			The built-in <span class="font-mono">mcpelevator</span> server is the control plane
			itself, so it has no launch command. Each tool call runs with the caller's own
			permissions. Turn it off for everyone in
			<a href="/instance/runtime#control-mcp" class="underline decoration-dotted underline-offset-2">Runtime</a>,
			or for individual accounts in <a href="/users" class="underline decoration-dotted underline-offset-2">Users</a>.
		</p>
	{/if}
	{@render generalExtra?.()}
	</div>

	{#if !isBuiltin}
		<div class="contents" hidden={!shown('launch')} {...panel('launch')}>
		<!-- Runner -->
		<fieldset class="flex flex-col gap-2 border-0 p-0">
			<legend class="mb-1 text-sm font-medium text-[var(--color-ink)]">Runner</legend>
			<div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
				{#each offeredRunners as r (r.value)}
					<label
						class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-[var(--color-accent)]"
						style={runner === r.value
							? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
							: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
					>
						<span class="flex items-center gap-2">
							<input
								type="radio"
								name="runner"
								value={r.value}
								checked={runner === r.value}
								onchange={() => {
									runner = r.value;
									onRunnerChange();
								}}
								class="sr-only"
							/>
							<span
								class="font-mono text-sm font-semibold"
								style={runner === r.value
									? 'color: var(--color-accent);'
									: 'color: var(--color-ink);'}
							>
								{r.label}
							</span>
						</span>
						<span class="text-[11px] leading-tight text-[var(--color-ink-dim)]">
							{r.hint}
						</span>
					</label>
				{/each}
			</div>
		</fieldset>

		<!-- Friendly per-runner input -->
		{#if friendly}
			<div class="flex flex-col gap-2">
				<label
					for="srv-pkg"
					class="text-sm font-medium text-[var(--color-ink)]"
				>
					{pkgLabel}
				</label>
				<input
					id="srv-pkg"
					type="text"
					bind:value={pkg}
					oninput={() => {
						pasteNote = '';
						syncFromFriendly();
					}}
					onpaste={onPkgPaste}
					onchange={splitTypedLaunchLine}
					autocomplete="off"
					spellcheck="false"
					placeholder={pkgPlaceholder}
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				<p class="text-xs text-[var(--color-ink-dim)]" aria-live="polite">
					{pasteNote ||
						`Or paste the whole ${runner} command; it's split into package and arguments.`}
				</p>
				<label
					for="srv-extra-args"
					class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]"
				>
					Extra arguments <span class="text-[var(--color-ink-dim)]">(optional, one per line)</span>
				</label>
				<textarea
					id="srv-extra-args"
					bind:value={extraArgsText}
					oninput={syncFromFriendly}
					rows="2"
					spellcheck="false"
					placeholder="--port&#10;8000"
					class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				></textarea>
				{#if runner === 'uvx'}
					<!-- Compatibility escape hatch: hold the Python mcp SDK on 1.x for
					     packages the 2.x line broke. Injected at launch, not into args. -->
					<label
						class="mt-1 flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3"
					>
						<span class="flex flex-col gap-0.5">
							<span class="text-sm font-medium text-[var(--color-ink)]">
								Pin mcp SDK &lt; 2 <span class="font-normal text-[var(--color-ink-dim)]">(compatibility)</span>
							</span>
							<span class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
								Launch with <code class="font-mono text-[var(--color-ink-muted)]">--with "mcp&lt;2"</code>
								so the package resolves the 1.x Python mcp SDK. Turn this on if the server
								fails at startup with an mcp import error (the failure message will suggest
								it); turn it off once the package supports mcp 2.x.
							</span>
						</span>
						<input type="checkbox" bind:checked={pinMcp1} class="peer sr-only" />
						<span
							class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
							style="background-color: {pinMcp1 ? '' : 'var(--color-line-strong)'};"
						>
							<span
								class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
								style={pinMcp1 ? 'transform: translateX(16px);' : ''}
							></span>
						</span>
					</label>
				{/if}
			</div>
		{:else if isRemote}
			<!-- runner === remote: an already-remote MCP URL we proxy. command = URL,
			     args = [transport], env = upstream headers. No local process. -->
			<div class="flex flex-col gap-2">
				<label for="srv-url" class="text-sm font-medium text-[var(--color-ink)]">
					Upstream URL
				</label>
				<input
					id="srv-url"
					type="url"
					inputmode="url"
					bind:value={command}
					autocomplete="off"
					spellcheck="false"
					placeholder="https://example.com/mcp"
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				{#if command.trim() && !remoteUrlValid}
					<p class="text-xs text-[var(--color-state-failed)]">
						Enter an http(s):// URL to the remote MCP endpoint.
					</p>
				{/if}
				<label for="srv-transport" class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]">
					Transport
				</label>
				<div class="relative inline-flex items-center">
					<select
						id="srv-transport"
						bind:value={transport}
						class="w-full cursor-pointer appearance-none rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 pr-9 text-sm text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
					>
						{#each REMOTE_TRANSPORTS as t (t.value)}
							<option value={t.value}>{t.label}</option>
						{/each}
					</select>
					<svg class="pointer-events-none absolute right-3 size-4 text-[var(--color-ink-dim)]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
						<path d="m6 9 6 6 6-6" />
					</svg>
				</div>
				<p class="text-xs text-[var(--color-ink-dim)]">
					mcpelevator proxies this endpoint and fronts it with its own auth. Choose how it
					authenticates <span class="font-medium">to the upstream</span> below.
				</p>

				<!-- Upstream authentication: static Headers vs OAuth sign-in. -->
				<span class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]">
					Upstream authentication
				</span>
				<div class="grid grid-cols-2 gap-2">
					<label
						class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition"
						style={!oauth
							? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
							: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
					>
						<span class="flex items-center gap-2">
							<input type="radio" name="upstream-auth" checked={!oauth} onchange={() => (oauth = false)} />
							<span class="text-sm font-medium text-[var(--color-ink)]">Headers</span>
						</span>
						<span class="text-xs text-[var(--color-ink-dim)]">API key / static bearer token</span>
					</label>
					<label
						class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition"
						style={oauth
							? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
							: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
					>
						<span class="flex items-center gap-2">
							<input type="radio" name="upstream-auth" checked={oauth} onchange={() => (oauth = true)} />
							<span class="text-sm font-medium text-[var(--color-ink)]">OAuth</span>
						</span>
						<span class="text-xs text-[var(--color-ink-dim)]">Sign in with the provider</span>
					</label>
				</div>

				<!-- Which to pick: most servers support both, but not all. -->
				<p class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
					Most remote MCP servers accept <span class="font-medium">both</span> a static token
					header and OAuth, but some support only one — check the server's docs to be sure. A
					long-lived <span class="font-medium">token/API key</span> (under Headers) is the more
					permanent option; <span class="font-medium">OAuth</span> is best when the provider
					requires it or doesn't issue static tokens.
				</p>

				{#if oauth}
					<div class="mt-1 flex flex-col gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-3">
						<p class="text-xs leading-relaxed text-[var(--color-ink-muted)]">
							{#if mode === 'create'}
								After you create this server, open it and click
								<span class="font-medium text-[var(--color-ink)]">Authenticate with provider</span>
								to sign in — mcpelevator stores the tokens and refreshes them automatically.
							{:else}
								Use <span class="font-medium text-[var(--color-ink)]">Authenticate with provider</span>
								on the server page to sign in — mcpelevator stores the tokens and refreshes them
								automatically.
							{/if}
						</p>
						<p
							class="flex items-start gap-2 text-xs leading-relaxed text-[var(--color-ink-muted)]"
						>
							<svg class="mt-0.5 size-4 shrink-0 text-[var(--color-ink-dim)]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
								<circle cx="12" cy="12" r="10" /><path d="M12 8v4M12 16h.01" />
							</svg>
							<span>
								OAuth sessions can expire. Refresh is automatic, but if the provider's refresh
								window lapses you'll need to re-authenticate here to keep the server working —
								check on it periodically.
							</span>
						</p>

						<div class="flex flex-col gap-2">
							<label for="srv-oauth-scopes" class="text-xs font-medium text-[var(--color-ink-muted)]">
								Scopes <span class="text-[var(--color-ink-dim)]">(optional, space-separated)</span>
							</label>
							<p id="srv-oauth-scopes-help" class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
								Usually leave this blank: at sign-in mcpelevator discovers the provider's
								scopes automatically and requests
								<span class="font-mono text-[var(--color-ink-muted)]">offline_access</span>
								so it issues a refresh token (renewed in the background). Add a scope here
								only if the provider needs one it doesn't advertise — e.g. its own scope for
								offline/refresh access, or a resource it won't grant unless asked.
							</p>
							<input
								id="srv-oauth-scopes"
								aria-describedby="srv-oauth-scopes-help"
								type="text"
								bind:value={oauthScopes}
								autocomplete="off"
								spellcheck="false"
								placeholder="read write"
								class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							/>
						</div>

						<!-- Static client credentials: optional. Blank = Dynamic Client Registration. -->
						<div class="flex flex-col gap-2">
							<button
								type="button"
								onclick={() => (oauthClientOpen = !oauthClientOpen)}
								class="flex w-fit items-center gap-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:text-[var(--color-ink)]"
							>
								<svg class="size-3.5 transition-transform" style={oauthClientOpen ? 'transform: rotate(90deg);' : ''} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
									<path d="m9 18 6-6-6-6" />
								</svg>
								Client credentials (advanced)
							</button>
							{#if oauthClientOpen}
								<div class="flex flex-col gap-2">
									<input
										type="text"
										aria-label="OAuth client ID"
										bind:value={oauthClientId}
										autocomplete="off"
										spellcheck="false"
										placeholder="Client ID — optional, blank auto-registers"
										class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
									/>
									<input
										type="password"
										aria-label="OAuth client secret"
										bind:value={oauthClientSecret}
										disabled={mode === 'edit' && oauthHasSecret && oauthRemoveSecret}
										autocomplete="off"
										spellcheck="false"
										placeholder={oauthHasSecret ? 'Set — leave blank to keep current' : 'Client secret — optional'}
										class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
									/>
									<p class="text-xs text-[var(--color-ink-dim)]">
										Leave blank to register automatically (Dynamic Client Registration). Fill these
										in only if the provider issued you a pre-registered client.
									</p>
									<label class="flex items-center gap-2 text-xs text-[var(--color-ink-muted)]">
										<span class="shrink-0 font-medium">Client identity</span>
										<select
											bind:value={oauthClientMode}
											aria-label="OAuth client identity mode"
											class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
										>
											<option value="inherit">inherit (Server auth)</option>
											<option value="auto">auto — probe, fall back to DCR</option>
											<option value="cimd">CIMD — always offer the URL client id</option>
											<option value="dcr">DCR — always register a client</option>
										</select>
									</label>
									<p class="text-xs text-[var(--color-ink-dim)]">
										How the sign-in identifies this instance when no client ID is set above.
										<span class="font-mono">inherit</span> follows the instance-wide choice on the
										Server auth page. Pick one here to override it for this server only.
									</p>
									{#if mode === 'edit' && oauthHasSecret}
										<label class="flex items-center gap-2 text-xs text-[var(--color-ink-muted)]">
											<input type="checkbox" bind:checked={oauthRemoveSecret} />
											Remove the stored client secret (switch to a public client)
										</label>
									{/if}
								</div>
							{/if}
						</div>
					</div>
				{/if}
			</div>
		{:else if isOpenapi}
			<!-- runner === openapi: a plain REST API, served as MCP tools translated from its
			     OpenAPI document. command = document URL, args = [] or [base URL override],
			     env = headers sent to the API. No local process. -->
			<div class="flex flex-col gap-2">
				<span class="text-sm font-medium text-[var(--color-ink)]">OpenAPI document <span class="text-xs font-normal text-[var(--color-ink-dim)]">(OpenAPI 3, JSON or YAML)</span></span>
				<div class="grid grid-cols-2 gap-2">
					{#each [{ pasted: false, title: 'URL', hint: 'Fetched on every start' }, { pasted: true, title: 'Paste or upload', hint: 'Stored with the server' }] as opt (opt.title)}
						<label
							class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition"
							style={specPasted === opt.pasted
								? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
								: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
						>
							<span class="flex items-center gap-2">
								<input type="radio" name="spec-source" checked={specPasted === opt.pasted} onchange={() => (specPasted = opt.pasted)} />
								<span class="text-sm font-medium text-[var(--color-ink)]">{opt.title}</span>
							</span>
							<span class="text-xs text-[var(--color-ink-dim)]">{opt.hint}</span>
						</label>
					{/each}
				</div>
				{#if specPasted}
					<textarea
						id="srv-spec-document"
						aria-label="OpenAPI document"
						bind:value={openapiDocument}
						rows="8"
						spellcheck="false"
						placeholder={'{"openapi": "3.1.0", …}  or  openapi: 3.1.0 …'}
						class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
					></textarea>
					<label class="flex items-center gap-2 text-xs text-[var(--color-ink-muted)]">
						Or load a file:
						<input
							type="file"
							accept=".json,.yaml,.yml,application/json,application/yaml,text/yaml"
							onchange={loadSpecFile}
							class="text-xs file:mr-2 file:rounded-md file:border file:border-[var(--color-line)] file:bg-[var(--color-surface-2)] file:px-2 file:py-1 file:text-xs file:text-[var(--color-ink)]"
						/>
					</label>
					{#if specFileError}
						<p class="text-xs text-[var(--color-state-failed)]">{specFileError}</p>
					{/if}
				{:else}
					<input
						id="srv-spec-url"
						type="url"
						inputmode="url"
						aria-label="OpenAPI document URL"
						bind:value={command}
						autocomplete="off"
						spellcheck="false"
						placeholder="https://api.example.com/openapi.json"
						class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
					/>
					{#if command.trim() && !remoteUrlValid}
						<p class="text-xs text-[var(--color-state-failed)]">
							Enter the http(s):// URL of the API's OpenAPI 3 document (JSON or YAML).
						</p>
					{/if}
				{/if}
				<p class="text-xs text-[var(--color-ink-dim)]">
					Authenticate with the API's own credential under <span class="font-medium">Headers</span> below,
					as its <span class="font-mono">securitySchemes</span> asks (e.g.
					<span class="font-mono">Authorization: Bearer &lt;token&gt;</span>). It is sent on every API
					call; your clients' headers never are.
				</p>
				<label for="srv-base-url" class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]">
					API base URL <span class="text-[var(--color-ink-dim)]">(optional)</span>
				</label>
				<input
					id="srv-base-url"
					type="url"
					inputmode="url"
					bind:value={baseUrl}
					autocomplete="off"
					spellcheck="false"
					placeholder={specPreview?.base_url ?? "From the document's servers entry"}
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				{#if baseUrl.trim() && !baseUrlValid}
					<p class="text-xs text-[var(--color-state-failed)]">
						Enter an http(s):// URL, or leave blank to use the document's own.
					</p>
				{/if}
				{#if specPreview && !baseUrl.trim()}
					{#if specPreview.base_url}
						<p class="text-xs text-[var(--color-ink-muted)]">
							Left blank, calls go to
							<code class="font-mono text-[var(--color-ink)]">{specPreview.base_url}</code>
							{#if specPreview.title}({specPreview.title}, {specPreview.operations}
								{specPreview.operations === 1 ? 'operation' : 'operations'}){/if}. Set a base
							URL if that isn't your instance.
						</p>
					{:else if specPreview.error}
						<p class="text-xs text-[var(--color-ink-dim)]">
							Couldn't read the base URL from the document: {specPreview.error}
						</p>
					{/if}
				{/if}
				<p class="text-xs text-[var(--color-ink-dim)]">
					{#if specPasted}
						mcpelevator serves every operation in the stored document as an MCP tool,
						calling the API with the headers below. A pasted document has no URL of its
						own, so if its <code class="font-mono">servers</code> entry is relative (or
						missing), set the API base URL. Edit the document here to pick up a changed API;
						hide operations you don't want exposed from its tool list.
					{:else}
						mcpelevator reads the document each time the server starts and serves every
						operation as an MCP tool, calling the API with the headers below. Restart the
						server to pick up a changed API; hide operations you don't want exposed from
						its tool list.
					{/if}
				</p>
			</div>
		{:else if isGraphql}
			<!-- runner === graphql: a GraphQL API, served as one MCP tool per query and mutation
			     field. command = endpoint, args = [] (introspect) or [schema URL], a pasted
			     schema in graphql_schema, env = headers sent to the API. No local process. -->
			<div class="flex flex-col gap-2">
				<label for="srv-gql-endpoint" class="text-sm font-medium text-[var(--color-ink)]">
					GraphQL endpoint
				</label>
				<input
					id="srv-gql-endpoint"
					type="url"
					inputmode="url"
					bind:value={command}
					autocomplete="off"
					spellcheck="false"
					placeholder="https://api.example.com/graphql"
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				{#if command.trim() && !remoteUrlValid}
					<p class="text-xs text-[var(--color-state-failed)]">
						Enter the http(s):// URL the API takes GraphQL requests on.
					</p>
				{/if}
				<span class="mt-1 text-sm font-medium text-[var(--color-ink)]">Schema</span>
				<div class="grid grid-cols-1 gap-2 sm:grid-cols-3">
					{#each SCHEMA_SOURCES as opt (opt.value)}
						<label
							class="flex cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 transition"
							style={schemaSource === opt.value
								? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
								: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
						>
							<span class="flex items-center gap-2">
								<input
									type="radio"
									name="schema-source"
									checked={schemaSource === opt.value}
									onchange={() => (schemaSource = opt.value)}
								/>
								<span class="text-sm font-medium text-[var(--color-ink)]">{opt.title}</span>
							</span>
							<span class="text-xs text-[var(--color-ink-dim)]">{opt.hint}</span>
						</label>
					{/each}
				</div>
				{#if schemaSource === 'url'}
					<input
						id="srv-gql-schema-url"
						type="url"
						inputmode="url"
						aria-label="Schema URL"
						bind:value={schemaUrl}
						autocomplete="off"
						spellcheck="false"
						placeholder="https://api.example.com/schema.graphql"
						class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
					/>
					{#if schemaUrl.trim() && !isValidRemoteUrl(schemaUrl)}
						<p class="text-xs text-[var(--color-state-failed)]">
							Enter the http(s):// URL of the schema (SDL or an introspection result).
						</p>
					{/if}
				{:else if schemaSource === 'pasted'}
					<textarea
						id="srv-gql-schema"
						aria-label="GraphQL schema"
						bind:value={graphqlSchema}
						rows="8"
						spellcheck="false"
						placeholder={'type Query { … }   or   {"data": {"__schema": …}}'}
						class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
					></textarea>
					<label class="flex items-center gap-2 text-xs text-[var(--color-ink-muted)]">
						Or load a file:
						<input
							type="file"
							accept=".graphql,.graphqls,.gql,.json,application/json,application/graphql"
							onchange={loadSchemaFile}
							class="text-xs file:mr-2 file:rounded-md file:border file:border-[var(--color-line)] file:bg-[var(--color-surface-2)] file:px-2 file:py-1 file:text-xs file:text-[var(--color-ink)]"
						/>
					</label>
					{#if schemaFileError}
						<p class="text-xs text-[var(--color-state-failed)]">{schemaFileError}</p>
					{/if}
				{/if}
				{#if gqlPreview}
					{#if gqlPreview.error}
						<p class="text-xs text-[var(--color-ink-dim)]">
							Couldn't read the schema: {gqlPreview.error}
						</p>
					{:else}
						<p class="text-xs text-[var(--color-ink-muted)]">
							{gqlPreview.queries.length}
							{gqlPreview.queries.length === 1 ? 'query' : 'queries'} and {gqlPreview.mutations.length}
							{gqlPreview.mutations.length === 1 ? 'mutation' : 'mutations'}, one tool each, plus
							<code class="font-mono">graphql_query</code> for any operation{gqlPreview.subscriptions
								? ` (${gqlPreview.subscriptions} subscription${gqlPreview.subscriptions === 1 ? '' : 's'} not served)`
								: ''}.
						</p>
					{/if}
				{/if}
				<p class="text-xs text-[var(--color-ink-dim)]">
					Each query and mutation field becomes an MCP tool: its arguments are the tool's
					arguments (sent as GraphQL variables), and the result's fields come from a default
					selection the caller can replace with a <code class="font-mono">selection_set</code>
					argument. Put the API's credential under <span class="font-medium">Headers</span> below
					(e.g. <span class="font-mono">Authorization: Bearer &lt;token&gt;</span>); it is sent
					with every request, your clients' headers never are. {schemaSource === 'pasted'
						? 'Edit the schema here to pick up a changed API.'
						: 'Restart the server to pick up a changed API.'} Hide fields you don't want exposed
					from its tool list.
				</p>
			</div>
		{:else if isDocker}
			<!-- runner === docker: command = OCI image ref, args = the container's own args.
			     The backend synthesizes the hardened `docker run …` (see dockerPreview). -->
			<div class="flex flex-col gap-2">
				{#if dockerDisabled}
					<p
						class="flex items-start gap-2 rounded-lg border px-3 py-2.5 text-xs leading-relaxed"
						style="border-color: color-mix(in oklab, var(--color-state-failed) 30%, transparent); background-color: color-mix(in oklab, var(--color-state-failed) 8%, transparent); color: var(--color-ink-muted);"
					>
						<svg class="mt-0.5 size-4 shrink-0 text-[var(--color-state-failed)]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
							<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
							<path d="M12 9v4M12 17h.01" />
						</svg>
						<span>
							The Docker runner is disabled (it's root-equivalent). You can still
							{mode === 'create' ? 'save this server disabled' : 'edit and save it'} for review — but
							enable the runner on the
							<a href="/instance/runtime#docker-runner" class="font-medium text-[var(--color-ink)] underline decoration-dotted underline-offset-2">Runtime</a>
							page before starting it.
							{#if dockerBlocked}
								<span class="font-medium text-[var(--color-ink)]">Turn off “Start after creating” below to save it now.</span>
							{/if}
						</span>
					</p>
				{/if}
				<label for="srv-image" class="text-sm font-medium text-[var(--color-ink)]">
					Image
				</label>
				<input
					id="srv-image"
					type="text"
					bind:value={command}
					autocomplete="off"
					spellcheck="false"
					placeholder="ghcr.io/github/github-mcp-server"
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				<label for="srv-docker-run-args" class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]">
					Docker run options <span class="text-[var(--color-ink-dim)]">(optional, one per line — before the image)</span>
				</label>
				<textarea
					id="srv-docker-run-args"
					bind:value={runArgsText}
					rows="2"
					spellcheck="false"
					placeholder="--name&#10;my-mcp&#10;--shm-size=1g"
					class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				></textarea>
				<p class="text-xs text-[var(--color-ink-dim)]">
					Extra <code class="font-mono text-[var(--color-ink-muted)]">docker run</code> flags
					placed before the image (e.g.
					<code class="font-mono text-[var(--color-ink-muted)]">--name</code>,
					<code class="font-mono text-[var(--color-ink-muted)]">--shm-size=1g</code>). They come
					after mcpelevator's defaults, so repeating a flag (e.g.
					<code class="font-mono text-[var(--color-ink-muted)]">--memory 2g</code>) overrides it.
					<code class="font-mono text-[var(--color-ink-muted)]">-e</code>/<code class="font-mono text-[var(--color-ink-muted)]">--env-file</code>
					and <code class="font-mono text-[var(--color-ink-muted)]">-d</code> aren't allowed here —
					use <span class="font-medium">Environment</span> below for variables. Note a fixed
					<code class="font-mono text-[var(--color-ink-muted)]">--name</code> can collide if two
					sessions of this server overlap (docker rejects duplicate container names).
				</p>
				<label for="srv-docker-args" class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]">
					Container arguments <span class="text-[var(--color-ink-dim)]">(optional, one per line — after the image)</span>
				</label>
				<textarea
					id="srv-docker-args"
					bind:value={argsText}
					rows="2"
					spellcheck="false"
					placeholder="--toolsets&#10;repos"
					class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				></textarea>
				<p class="text-xs text-[var(--color-ink-dim)]">
					Arguments for the MCP server inside the container. mcpelevator adds the hardening,
					cleanup and secret-passing flags. Put env/API keys under
					<span class="font-medium">Environment</span> below — they're passed to the
					container by name (never embedded in the command).
				</p>
			</div>
		{:else}
			<!-- runner === command: command + args are the friendly fields -->
			<div class="flex flex-col gap-2">
				<label
					for="srv-command"
					class="text-sm font-medium text-[var(--color-ink)]"
				>
					Command
				</label>
				<input
					id="srv-command"
					type="text"
					bind:value={command}
					oninput={onCommandInput}
					autocomplete="off"
					spellcheck="false"
					placeholder="/usr/local/bin/my-mcp-server"
					class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				/>
				<label
					for="srv-args"
					class="mt-1 text-xs font-medium text-[var(--color-ink-muted)]"
				>
					Arguments <span class="text-[var(--color-ink-dim)]">(one per line)</span>
				</label>
				<textarea
					id="srv-args"
					bind:value={argsText}
					rows="3"
					spellcheck="false"
					placeholder="--config&#10;/etc/server.toml"
					class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				></textarea>
			</div>
		{/if}

		{#if repoAllowed || repoBlocked}
			<!-- Source repository: for servers distributed as source ("clone, build, run"). -->
			<div
				class="overflow-hidden rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)]"
			>
				<button
					type="button"
					onclick={() => (repoOpen = !repoOpen)}
					aria-expanded={repoOpen}
					class="flex w-full items-center justify-between gap-3 px-3.5 py-3 text-left transition hover:bg-[var(--color-surface-2)]"
				>
					<span class="flex min-w-0 flex-col gap-0.5">
						<span class="text-sm font-medium text-[var(--color-ink)]">
							Source repository <span class="font-normal text-[var(--color-ink-dim)]">(optional)</span>
						</span>
						<span class="truncate text-xs text-[var(--color-ink-dim)]">
							{repoUrl.trim()
								? `${repoUrl.trim()}${repoRef.trim() ? ` @ ${repoRef.trim()}` : ''}`
								: 'Clone a git repository, build it, and run the command inside it'}
						</span>
					</span>
					<svg
						class="size-4 shrink-0 text-[var(--color-ink-muted)] transition-transform"
						style={repoOpen ? 'transform: rotate(180deg);' : ''}
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<path d="m6 9 6 6 6-6" />
					</svg>
				</button>

				{#if repoOpen || repoBlocked}
					<div class="flex flex-col gap-3 border-t border-[var(--color-line)] px-3.5 py-3.5">
						<div class="flex flex-col gap-1.5 sm:flex-row sm:gap-2">
							<div class="flex min-w-0 flex-1 flex-col gap-1.5">
								<label for="srv-repo-url" class="text-xs font-medium text-[var(--color-ink-muted)]">
									Repository URL
								</label>
								<input
									id="srv-repo-url"
									type="text"
									bind:value={repoUrl}
									autocomplete="off"
									spellcheck="false"
									placeholder="https://github.com/owner/repo"
									class="rounded-md border border-[var(--color-line)] bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
								/>
							</div>
							<div class="flex flex-col gap-1.5 sm:w-40">
								<label for="srv-repo-ref" class="text-xs font-medium text-[var(--color-ink-muted)]">
									Branch, tag or commit
								</label>
								<input
									id="srv-repo-ref"
									type="text"
									bind:value={repoRef}
									autocomplete="off"
									spellcheck="false"
									placeholder="default branch"
									class="rounded-md border border-[var(--color-line)] bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
								/>
							</div>
						</div>
						<div class="flex flex-col gap-1.5">
							<label for="srv-post-clone" class="text-xs font-medium text-[var(--color-ink-muted)]">
								Post-clone script <span class="text-[var(--color-ink-dim)]">(install and build)</span>
							</label>
							<textarea
								id="srv-post-clone"
								bind:value={postCloneScript}
								rows="3"
								spellcheck="false"
								placeholder="npm ci&#10;npm run build"
								class="resize-y rounded-md border border-[var(--color-line)] bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							></textarea>
						</div>
						{#if repoBlocked}
							<p role="alert" class="text-xs text-[var(--color-state-failed)]">
								{repoAllowed
									? 'A post-clone script needs a repository URL.'
									: 'Remote and Docker servers can’t run from a repository checkout. Clear these fields.'}
							</p>
						{/if}
						<p class="text-[11px] leading-relaxed text-[var(--color-ink-dim)]">
							mcpelevator clones the repository into its data directory and fetches the branch,
							tag or commit on every start (keeping the last checkout if the fetch fails). The
							post-clone script runs there with <code class="font-mono text-[var(--color-ink-muted)]">/bin/sh -e -c</code>
							only when the commit or the script changes, then the command above runs with the
							checkout as its working directory (a relative working directory below is taken
							inside it).
						</p>
					</div>
				{/if}
			</div>
		{/if}

		{#if isRemote}
			<!-- Remote endpoint preview (no local process to spawn) -->
			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Proxies</span>
				<div class="overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5">
					{#if command.trim()}
						<code class="font-mono text-xs whitespace-nowrap text-[var(--color-accent)]">
							{transport} → {command.trim()}
						</code>
					{:else}
						<code class="font-mono text-xs text-[var(--color-ink-dim)]">(URL not set)</code>
					{/if}
				</div>
			</div>
		{:else if isOpenapi}
			<!-- OpenAPI preview: where the tools come from (no local process to spawn) -->
			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Translates</span>
				<div class="overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5">
					{#if specFromDocument ? openapiDocument.trim() : command.trim()}
						<code class="font-mono text-xs whitespace-nowrap text-[var(--color-accent)]">
							{specFromDocument ? '(stored document)' : command.trim()} → {baseUrl.trim() || '(document servers)'}
						</code>
					{:else}
						<code class="font-mono text-xs text-[var(--color-ink-dim)]">
							{specFromDocument ? '(document not set)' : '(URL not set)'}
						</code>
					{/if}
				</div>
			</div>
		{:else if isGraphql}
			<!-- GraphQL preview: where the tools come from (no local process to spawn) -->
			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Translates</span>
				<div class="overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5">
					{#if command.trim()}
						<code class="font-mono text-xs whitespace-nowrap text-[var(--color-accent)]">
							{schemaSource === 'pasted'
								? '(stored schema)'
								: schemaSource === 'url'
									? schemaUrl.trim() || '(schema URL not set)'
									: 'introspection'} → {command.trim()}
						</code>
					{:else}
						<code class="font-mono text-xs text-[var(--color-ink-dim)]">(endpoint not set)</code>
					{/if}
				</div>
			</div>
		{:else if isDocker}
			<!-- Docker: show the hardened `docker run …` the backend synthesizes. -->
			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Will run</span>
				<div class="overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5">
					<code class="font-mono text-xs whitespace-nowrap text-[var(--color-accent)]">
						{dockerPreview}
					</code>
				</div>
			</div>
		{:else}
			<!-- Resolved command preview -->
			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">Will run</span>
				<div
					class="overflow-x-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-canvas)] px-3 py-2.5"
				>
					{#if previewCommand}
						<code class="font-mono text-xs whitespace-nowrap text-[var(--color-accent)]">
							{previewCommand}
						</code>
					{:else}
						<code class="font-mono text-xs text-[var(--color-ink-dim)]">
							(command not set)
						</code>
					{/if}
				</div>
			</div>
		{/if}

		<!-- Advanced disclosure: raw launch config + optional pre-start setup. -->
		<div
			class="overflow-hidden rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)]"
		>
			<button
				id="srv-advanced-toggle"
				type="button"
				onclick={() => (advancedOpen = !advancedOpen)}
				aria-expanded={advancedOpen}
				class="flex w-full items-center justify-between gap-3 px-3.5 py-3 text-left transition hover:bg-[var(--color-surface-2)]"
			>
				<span class="flex flex-col gap-0.5">
					<span class="text-sm font-medium text-[var(--color-ink)]">Advanced</span>
					<span class="text-xs text-[var(--color-ink-dim)]">
						{[
							!isHttpUpstream && !isDocker ? 'Working directory' : null,
							'setup script',
							setupAllowed ? 'raw launch configuration' : null
						]
							.filter(Boolean)
							.join(', ')
							.replace(/^./, (c) => c.toUpperCase())}
					</span>
				</span>
				<svg
					class="size-4 shrink-0 text-[var(--color-ink-muted)] transition-transform"
					style={advancedOpen ? 'transform: rotate(180deg);' : ''}
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="m6 9 6 6 6-6" />
				</svg>
			</button>

			{#if advancedOpen}
				<div
					class="flex flex-col gap-3 border-t border-[var(--color-line)] px-3.5 py-3.5"
				>
					<!-- Working directory (not applicable to an HTTP upstream or a docker container) -->
					{#if !isHttpUpstream && !isDocker}
						<div class="flex flex-col gap-1.5">
							<label for="srv-cwd" class="text-xs font-medium text-[var(--color-ink-muted)]">
								Working directory <span class="text-[var(--color-ink-dim)]">(optional)</span>
							</label>
							<input
								id="srv-cwd"
								type="text"
								bind:value={cwd}
								autocomplete="off"
								spellcheck="false"
								placeholder={repoUrl.trim()
									? 'relative to the checkout, e.g. packages/server'
									: '/path/to/project'}
								class="rounded-md border border-[var(--color-line)] bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							/>
						</div>
					{/if}
					<div class="flex flex-col gap-1.5">
						<label for="srv-setup-script" class="text-xs font-medium text-[var(--color-ink-muted)]">
							Setup script <span class="text-[var(--color-ink-dim)]">(optional)</span>
						</label>
						<textarea
							id="srv-setup-script"
							bind:value={setupScript}
							rows="5"
							spellcheck="false"
							placeholder="npm install @playwright/test&#10;npx playwright install"
							aria-describedby={setupBlocked ? 'setup-warning setup-validation' : 'setup-warning'}
							aria-invalid={setupBlocked}
							class="resize-y rounded-md border bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
							style={setupBlocked
								? 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'
								: 'border-color: var(--color-line);'}
						></textarea>
						{#if setupBlocked}
							<p id="setup-validation" role="alert" class="text-xs text-[var(--color-state-failed)]">
								{setupUsesDocker
									? 'Setup scripts are not supported for Docker servers. Put setup in the image, or clear this field.'
									: `Setup scripts are not supported for ${runner} servers. Clear this field.`}
							</p>
						{/if}
						<p id="setup-warning" class="text-[11px] leading-relaxed text-[var(--color-ink-dim)]">
							Scripts run with <code class="font-mono text-[var(--color-ink-muted)]">/bin/sh -e -c</code>
							as the mcpelevator process user. They receive the effective server environment and
							working directory, are stored as plain config, can modify mounted data, may
							rerun during recovery, and output appears in logs. Shell-local changes do not carry
							into the MCP process.
						</p>
					</div>

					{#if setupAllowed}
						<div class="flex flex-col gap-1.5 border-t border-[var(--color-line)] pt-3">
							<label
								for="adv-command"
								class="text-xs font-medium text-[var(--color-ink-muted)]"
							>
								command
							</label>
							<input
								id="adv-command"
								type="text"
								bind:value={command}
								oninput={onCommandInput}
								autocomplete="off"
								spellcheck="false"
								class="rounded-md border border-[var(--color-line)] bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
							/>
						</div>
						<div class="flex flex-col gap-1.5">
							<label
								for="adv-args"
								class="text-xs font-medium text-[var(--color-ink-muted)]"
							>
								args <span class="text-[var(--color-ink-dim)]">(one per line)</span>
							</label>
							<textarea
								id="adv-args"
								bind:value={argsText}
								rows="4"
								spellcheck="false"
								class="resize-y rounded-md border border-[var(--color-line)] bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
							></textarea>
						</div>
						{#if friendly}
							<p class="text-[11px] leading-relaxed text-[var(--color-ink-dim)]">
								Editing here overrides the friendly fields above. Changing the
								package field again will rebuild these.
							</p>
						{/if}
					{/if}
				</div>
			{/if}
		</div>
		</div>

		<!-- Environment variables (upstream headers when remote/openapi/graphql) -->
		<fieldset class="flex flex-col gap-2 border-0 p-0" hidden={!shown('env')} {...panel('env')}>
			<div class="flex items-center justify-between">
				<legend class="text-sm font-medium text-[var(--color-ink)]">
					{isHttpUpstream ? (isRemote && oauth ? 'Extra headers' : 'Headers') : 'Environment'}
				</legend>
				<button
					type="button"
					onclick={addEnvRow}
					class="inline-flex items-center gap-1 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1 text-xs font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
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
			</div>
			{#if envRows.length === 0}
				<p
					class="rounded-lg border border-dashed border-[var(--color-line)] px-3 py-3 text-xs text-[var(--color-ink-dim)]"
				>
					{isOpenapi || isGraphql
						? 'No headers. Add the auth (e.g. Authorization, X-API-Key) the API needs; it is sent with every API call.'
						: isRemote
							? oauth
								? 'No extra headers. OAuth supplies the Authorization header; add others only if the upstream needs them.'
								: 'No headers. Add upstream auth (e.g. Authorization) the remote endpoint needs.'
							: 'No environment variables. Add API keys or config the server needs.'}
				</p>
			{:else}
				<div class="flex flex-col gap-2">
					{#each envRows as row (row.id)}
						<div class="flex items-center gap-2">
							<input
								type="text"
								bind:value={row.key}
								autocomplete="off"
								spellcheck="false"
								placeholder="KEY"
								aria-label="Environment variable name"
								class="w-2/5 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							/>
							<input
								type={row.secret ? 'password' : 'text'}
								bind:value={row.value}
								autocomplete={row.secret ? 'new-password' : 'off'}
								spellcheck="false"
								placeholder={row.hidden
									? row.secret
										? 'Hidden. Type to replace'
										: 'Type the value to make it visible'
									: 'value'}
								aria-label="Environment variable value"
								class="min-w-0 flex-1 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							/>
							<button
								type="button"
								onclick={() => (row.secret = !row.secret)}
								aria-pressed={row.secret}
								aria-label={row.secret ? 'Secret: stored encrypted, never shown again' : 'Make secret'}
								title={row.secret ? 'Secret: stored encrypted, never shown again' : 'Make secret'}
								class="shrink-0 rounded-md border p-1.5 transition"
								style={row.secret
									? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); color: var(--color-accent);'
									: 'border-color: var(--color-line); color: var(--color-ink-dim);'}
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
									<rect x="5" y="11" width="14" height="10" rx="2" />
									{#if row.secret}
										<path d="M8 11V7a4 4 0 0 1 8 0v4" />
									{:else}
										<path d="M8 11V7a4 4 0 0 1 7.5-2" />
									{/if}
								</svg>
							</button>
							<button
								type="button"
								onclick={() => removeEnvRow(row.id)}
								aria-label="Remove variable"
								class="shrink-0 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] p-1.5 text-[var(--color-ink-dim)] transition hover:border-[var(--color-state-failed)] hover:text-[var(--color-state-failed)]"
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
						</div>
						{#if row.secret && !row.hidden}
							<!-- A note, not a gate: making a value secret is one-way, so say so before
							     the save that locks it. -->
							<p
								data-testid="secret-warning"
								role="note"
								class="-mt-1 flex items-start gap-1.5 text-[11px] leading-relaxed"
								style="color: var(--color-state-starting);"
							>
								<svg
									class="mt-0.5 size-3 shrink-0"
									viewBox="0 0 24 24"
									fill="none"
									stroke="currentColor"
									stroke-width="2"
									stroke-linecap="round"
									stroke-linejoin="round"
									aria-hidden="true"
								>
									<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
									<path d="M12 9v4M12 17h.01" />
								</svg>
								<span>
									<span class="font-mono">{row.key.trim() || 'This value'}</span> is encrypted when
									you save and never shown again, here, in the API or in an export. You can replace
									it later but not read it back, so keep a copy if you'll need it.
								</span>
							</p>
						{/if}
					{/each}
				</div>
				<p class="text-xs text-[var(--color-ink-dim)]">
					The lock marks a value secret: it's stored encrypted and never shown again, in this
					form, the API, or a .mcpb export.
					{#if envRows.some((r) => r.hidden)}
						A locked value left blank keeps what's stored, whatever else you change. Type a new
						value to replace it; unlocking one needs a new value too, since the stored one is
						never shown.
					{/if}
				</p>
			{/if}
		</fieldset>

	{/if}

	<!-- Exposure, lifecycle and auth: everything a first server can leave at its defaults.
	     Create mode folds them into one <details> (a native one keeps the fields mounted,
	     so values and validation survive closing it); edit mode shows them as sections. -->
	{#snippet accessFields()}
	<!-- Exposure toggles -->
	<fieldset class="flex flex-col gap-3 border-0 p-0" hidden={!shown('exposure')} {...panel('exposure')}>
		<legend class="mb-1 text-sm font-medium text-[var(--color-ink)]">Exposure</legend>
		<label
			class="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3"
		>
			<span class="flex flex-col gap-0.5">
				<span class="text-sm font-medium text-[var(--color-ink)]">MCP over HTTP</span>
				<span class="text-xs text-[var(--color-ink-dim)]">
					Expose a streamable MCP endpoint.
				</span>
			</span>
			<input type="checkbox" bind:checked={mcpHttp} class="peer sr-only" />
			<span
				class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
				style="background-color: {mcpHttp ? '' : 'var(--color-line-strong)'};"
			>
				<span
					class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
					style={mcpHttp ? 'transform: translateX(16px);' : ''}
				></span>
			</span>
		</label>
		{#if !isBuiltin}
			<label
				class="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3"
			>
				<span class="flex flex-col gap-0.5">
					<span class="text-sm font-medium text-[var(--color-ink)]">REST / OpenAPI</span>
					<span class="text-xs text-[var(--color-ink-dim)]">
						Also serve each tool as plain REST
						(<code class="font-mono">POST /s/&lt;slug&gt;/rest/&lt;tool&gt;</code>) with a
						generated OpenAPI document — for curl, automation, and GPT Actions.
					</span>
				</span>
				<input type="checkbox" bind:checked={restOpenapi} class="peer sr-only" />
				<span
					class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
					style="background-color: {restOpenapi ? '' : 'var(--color-line-strong)'};"
				>
					<span
						class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
						style={restOpenapi ? 'transform: translateX(16px);' : ''}
					></span>
				</span>
			</label>
		{/if}
		<!-- Compatibility escape hatch: the MCP TypeScript SDK hardcodes a draft-07
		     $schema with no config option, which a strict client's 2020-12-only
		     validator refuses outright (issue #123). -->
		<label
			class="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3"
		>
			<span class="flex flex-col gap-0.5">
				<span class="text-sm font-medium text-[var(--color-ink)]">
					Normalize schema dialect <span class="font-normal text-[var(--color-ink-dim)]">(compatibility)</span>
				</span>
				<span class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
					Rewrite each tool's advertised <code class="font-mono text-[var(--color-ink-muted)]">$schema</code>
					from draft-07 to 2020-12 — common for servers built on the MCP TypeScript SDK, which
					always declares draft-07. Turn this on if a client rejects tools from this server
					with an "unsupported dialect" error. A schema using a construct that doesn't mean
					the same thing under 2020-12 is left as-is rather than rewritten wrong, so a
					handful of tools may still be refused. One deliberate exception:
					<code class="font-mono text-[var(--color-ink-muted)]">format</code> is annotation-only
					under 2020-12, so a client that enforced formats may stop doing so for rewritten
					tools.
				</span>
			</span>
			<input type="checkbox" bind:checked={normalizeSchemaDialect} class="peer sr-only" />
			<span
				class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
				style="background-color: {normalizeSchemaDialect ? '' : 'var(--color-line-strong)'};"
			>
				<span
					class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
					style={normalizeSchemaDialect ? 'transform: translateX(16px);' : ''}
				></span>
			</span>
		</label>
		<!-- A stdio child is one connection shared by every client, and a request it sends
		     back names no caller — so by default those are refused (issue #143). -->
		{#if !isHttpUpstream && !isBuiltin}
			<label
				class="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3"
			>
				<span class="flex flex-col gap-0.5">
					<span class="text-sm font-medium text-[var(--color-ink)]">
						Client requests <span class="font-normal text-[var(--color-ink-dim)]">(roots, sampling, elicitation)</span>
					</span>
					<span class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
						Let this server ask the connected client for roots, sampling and elicitation.
						Requests to this server are handled one at a time. Off, the server sees no
						roots and its sampling and elicitation requests are declined, because one
						process serves every client and couldn't otherwise tell whose request it is.
					</span>
				</span>
				<input type="checkbox" bind:checked={serializeClientRequests} class="peer sr-only" />
				<span
					class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
					style="background-color: {serializeClientRequests ? '' : 'var(--color-line-strong)'};"
				>
					<span
						class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
						style={serializeClientRequests ? 'transform: translateX(16px);' : ''}
					></span>
				</span>
			</label>
			<!-- One request at a time is what makes the child's stderr this call's (issue #227). -->
			{#if serializeClientRequests}
				<label
					class="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3.5 py-3"
				>
					<span class="flex flex-col gap-0.5">
						<span class="text-sm font-medium text-[var(--color-ink)]">
							Attach stderr to failed calls
						</span>
						<span class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
							When a tool call fails, add what this server wrote to stderr during that call (the
							last 20 lines, scrubbed of credentials) to the error the client sees. Only helps when
							the failure comes back as a failed call; the lines still go to the server's log.
						</span>
					</span>
					<input type="checkbox" bind:checked={attachStderrOnError} class="peer sr-only" />
					<span
						class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
						style="background-color: {attachStderrOnError ? '' : 'var(--color-line-strong)'};"
					>
						<span
							class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
							style={attachStderrOnError ? 'transform: translateX(16px);' : ''}
						></span>
					</span>
				</label>
			{/if}
		{/if}

	</fieldset>

	<!-- Lifecycle: when it stops, how long it may take to start, and how it proves it works. -->
	<fieldset class="flex flex-col gap-3 border-0 p-0" hidden={!shown('lifecycle')} {...panel('lifecycle')}>
		<legend class="mb-1 text-sm font-medium text-[var(--color-ink)]">Lifecycle</legend>
		<!-- Idle shutdown (wake-on-request) -->
		<div class="flex flex-col gap-1.5">
			<label for="srv-idle-timeout" class="text-xs font-medium text-[var(--color-ink-muted)]">
				Idle shutdown <span class="text-[var(--color-ink-dim)]">(seconds, optional)</span>
			</label>
			<input
				id="srv-idle-timeout"
				type="text"
				inputmode="numeric"
				bind:value={idleTimeoutText}
				autocomplete="off"
				spellcheck="false"
				placeholder="inherit global default"
				aria-invalid={!idleTimeoutValid}
				class="w-48 rounded-lg border bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
				style={idleTimeoutValid
					? 'border-color: var(--color-line);'
					: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
			/>
			{#if !idleTimeoutValid}
				<p class="text-xs text-[var(--color-state-failed)]" role="alert">
					Enter a whole number of seconds (or leave blank to inherit).
				</p>
			{/if}
			<p class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
				Overrides the global idle setting in
				<a href="/instance/runtime#idle-shutdown" class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]">Runtime</a>.
				The server becomes idle after this many seconds without traffic and loses anything it
				held in memory. The next request to its endpoint wakes it. Leave blank to inherit the
				global value. Enter <code class="font-mono text-[var(--color-ink-muted)]">0</code> to disable idle shutdown.
			</p>
		</div>

		{#if !isBuiltin}
			<!-- Startup deadlines -->
			<div class="flex flex-col gap-1.5">
				<div class="flex flex-wrap gap-4">
					<div class="flex flex-col gap-1.5">
						<label
							for="srv-start-timeout"
							class="text-xs font-medium text-[var(--color-ink-muted)]"
						>
							Startup timeout <span class="text-[var(--color-ink-dim)]">(seconds, optional)</span>
						</label>
						<input
							id="srv-start-timeout"
							type="text"
							inputmode="numeric"
							bind:value={startTimeoutText}
							autocomplete="off"
							spellcheck="false"
							placeholder="inherit default"
							aria-invalid={!startTimeoutValid}
							class="w-48 rounded-lg border bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							style={startTimeoutValid
								? 'border-color: var(--color-line);'
								: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
						/>
					</div>
					{#if hasCheckout}
						<div class="flex flex-col gap-1.5">
							<label
								for="srv-build-timeout"
								class="text-xs font-medium text-[var(--color-ink-muted)]"
							>
								Checkout &amp; build timeout <span class="text-[var(--color-ink-dim)]">(seconds, optional)</span>
							</label>
							<input
								id="srv-build-timeout"
								type="text"
								inputmode="numeric"
								bind:value={repoBuildTimeoutText}
								autocomplete="off"
								spellcheck="false"
								placeholder="inherit default"
								aria-invalid={!repoBuildTimeoutValid}
								class="w-48 rounded-lg border bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
								style={repoBuildTimeoutValid
									? 'border-color: var(--color-line);'
									: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
							/>
						</div>
					{/if}
				</div>
				{#if !startTimeoutValid || (hasCheckout && !repoBuildTimeoutValid)}
					<p class="text-xs text-[var(--color-state-failed)]" role="alert">
						Enter a whole number of seconds from 1 to {MAX_STARTUP_TIMEOUT_S} (or leave blank
						to inherit).
					</p>
				{/if}
				<p class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
					How long each start attempt may spend in the setup script, and again waiting for
					the server to answer{hasCheckout ? '; the checkout and its build get their own limit' : ''}.
					Raise it for a setup that installs system packages or downloads a browser, so it
					isn't cut off part-way. Blank inherits the instance default. Takes effect on the next
					start.
				</p>
			</div>

			<!-- Health check -->
			<div class="flex flex-col gap-1.5">
				<label for="srv-health-mode" class="text-xs font-medium text-[var(--color-ink-muted)]">
					Health check <span class="text-[var(--color-ink-dim)]">(optional)</span>
				</label>
				<select
					id="srv-health-mode"
					bind:value={healthMode}
					class="w-48 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
				>
					<option value="none">None</option>
					<option value="tool">Call a tool</option>
					{#if setupAllowed || healthMode === 'command'}
						<option value="command">Run a shell command</option>
					{/if}
				</select>

				{#if healthMode === 'tool'}
					<div class="flex flex-col gap-1.5">
						<label for="srv-health-tool" class="text-xs font-medium text-[var(--color-ink-muted)]">
							Tool name
						</label>
						<input
							id="srv-health-tool"
							type="text"
							bind:value={healthTool}
							maxlength={256}
							autocomplete="off"
							spellcheck="false"
							placeholder="e.g. ping"
							aria-invalid={healthTool.trim() === ''}
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
						/>
						<label for="srv-health-args" class="text-xs font-medium text-[var(--color-ink-muted)]">
							Arguments <span class="text-[var(--color-ink-dim)]">(JSON object, optional)</span>
						</label>
						<textarea
							id="srv-health-args"
							bind:value={healthArgsText}
							rows="3"
							spellcheck="false"
							placeholder={'{"url": "https://example.com"}'}
							aria-invalid={!healthArgs.ok}
							class="resize-y rounded-md border bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
							style={healthArgs.ok
								? 'border-color: var(--color-line);'
								: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
						></textarea>
						{#if !healthArgs.ok}
							<p class="text-xs text-[var(--color-state-failed)]" role="alert">
								Enter a JSON object (or leave blank for no arguments).
							</p>
						{/if}
					</div>
				{:else if healthMode === 'command'}
					<div class="flex flex-col gap-1.5">
						<label for="srv-health-command" class="text-xs font-medium text-[var(--color-ink-muted)]">
							Command
						</label>
						<textarea
							id="srv-health-command"
							bind:value={healthCommand}
							rows="3"
							spellcheck="false"
							placeholder="curl -fsS http://127.0.0.1:3000/health"
							aria-invalid={healthCommandBlocked || healthCommand.trim() === ''}
							class="resize-y rounded-md border bg-[var(--color-canvas)] px-2.5 py-1.5 font-mono text-xs text-[var(--color-ink)] outline-none transition focus:border-[var(--color-line-strong)]"
							style={healthCommandBlocked
								? 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'
								: 'border-color: var(--color-line);'}
						></textarea>
						{#if healthCommandBlocked}
							<p class="text-xs text-[var(--color-state-failed)]" role="alert">
								Health check commands run on this host, so they're supported only for npx, uvx and
								command servers. Call a tool instead.
							</p>
						{/if}
					</div>
				{/if}

				{#if healthMode !== 'none'}
					<div class="flex flex-col gap-1.5">
						<label for="srv-health-interval" class="text-xs font-medium text-[var(--color-ink-muted)]">
							Re-check every <span class="text-[var(--color-ink-dim)]">(seconds, optional)</span>
						</label>
						<input
							id="srv-health-interval"
							type="text"
							inputmode="numeric"
							bind:value={healthIntervalText}
							autocomplete="off"
							spellcheck="false"
							placeholder="only at startup"
							aria-invalid={!healthIntervalValid}
							class="w-48 rounded-lg border bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
							style={healthIntervalValid
								? 'border-color: var(--color-line);'
								: 'border-color: color-mix(in oklab, var(--color-state-failed) 55%, transparent);'}
						/>
						{#if !healthIntervalValid}
							<p class="text-xs text-[var(--color-state-failed)]" role="alert">
								Enter a whole number of seconds from {MIN_HEALTH_CHECK_INTERVAL_S} to
								{MAX_STARTUP_TIMEOUT_S} (or leave blank to check only at startup).
							</p>
						{/if}
					</div>
				{/if}
				<p class="text-xs leading-relaxed text-[var(--color-ink-dim)]">
					Proves the server actually works, not just that it lists its tools. It runs once the
					server answers, within the startup timeout — a failure fails that start attempt — and,
					with a re-check interval, while it runs: a failing check marks the server unhealthy
					until one passes. A tool check calls the tool as clients see it and fails on an error
					result; a command runs like the setup script and fails on a non-zero exit. Checks
					aren't counted as usage and never wake an idle server. Health check changes take
					effect on the next startup attempt or scheduled check, without a restart.
				</p>
			</div>
		{/if}
	</fieldset>

	<!-- Auth -->
	<fieldset class="flex flex-col gap-2 border-0 p-0" hidden={!shown('auth')} {...panel('auth')}>
		<legend class="mb-1 text-sm font-medium text-[var(--color-ink)]">Auth</legend>
		<div
			class="grid grid-cols-2 gap-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-1 sm:grid-cols-4"
		>
			{#each isBuiltin ? AUTH_OPTIONS.filter((o) => o.value !== 'inherit') : AUTH_OPTIONS as opt (opt.value)}
				<label
					class="flex cursor-pointer items-center justify-center rounded-md px-3 py-1.5 font-mono text-xs font-semibold transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
					style={authProvider === opt.value
						? 'background-color: color-mix(in oklab, var(--color-accent) 14%, transparent); color: var(--color-accent);'
						: 'color: var(--color-ink-muted);'}
				>
					<input
						type="radio"
						name="auth-provider"
						value={opt.value}
						checked={authProvider === opt.value}
						onchange={() => (authProvider = opt.value)}
						class="sr-only"
					/>
					{opt.label}
				</label>
			{/each}
		</div>
		<p class="text-xs text-[var(--color-ink-dim)]">
			<code class="font-mono">inherit</code> = use the global default. Configure bearer or
			OAuth resource-server settings on the
			<a
				href="/instance/server-auth#default-auth"
				class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]"
			>
				Server auth
			</a> page.
		</p>
	</fieldset>
	{/snippet}

	{#if tabbed}
		{@render accessFields()}
	{:else}
	<details
		bind:open={accessOpen}
		class="group overflow-hidden rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)]"
	>
		<summary
			class="flex cursor-pointer list-none items-center justify-between gap-3 px-3.5 py-3 transition hover:bg-[var(--color-surface-2)] [&::-webkit-details-marker]:hidden"
		>
			<span class="flex min-w-0 flex-col gap-0.5">
				<span class="text-sm font-medium text-[var(--color-ink)]">Exposure &amp; access</span>
				<span class="truncate font-mono text-xs text-[var(--color-ink-dim)]">{accessSummary}</span>
			</span>
			<svg
				class="size-4 shrink-0 text-[var(--color-ink-muted)] transition-transform group-open:rotate-180"
				viewBox="0 0 24 24"
				fill="none"
				stroke="currentColor"
				stroke-width="2"
				stroke-linecap="round"
				stroke-linejoin="round"
				aria-hidden="true"
			>
				<path d="m6 9 6 6 6-6" />
			</svg>
		</summary>
		<div class="flex flex-col gap-7 border-t border-[var(--color-line)] px-3.5 py-4">
			{@render accessFields()}
		</div>
	</details>
	{/if}

	<!-- Say the auth posture before the server exists, not only after it's live. -->
	{#if mode === 'create' && !isBuiltin && (authProvider === 'none' || (authProvider === 'inherit' && defaults?.auth === 'none'))}
		<p class="-mt-3 flex items-start gap-1.5 text-xs text-[var(--color-ink-dim)]">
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
				No auth: once it's running, anyone who can reach its URL can call its tools.
				<button
					type="button"
					onclick={() => (accessOpen = true)}
					class="text-[var(--color-ink-muted)] underline decoration-dotted underline-offset-2 transition hover:text-[var(--color-ink)]"
					>Require a token</button
				>.
			</span>
		</p>
	{/if}

	<!-- Start after creating (create only) -->
	{#if mode === 'create'}
		<label
			class="flex cursor-pointer items-start justify-between gap-3 rounded-lg border px-3.5 py-3"
			style={startAfter
				? 'border-color: color-mix(in oklab, var(--color-accent) 40%, transparent); background-color: color-mix(in oklab, var(--color-accent) 7%, transparent);'
				: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
		>
			<span class="flex flex-col gap-0.5">
				<span class="text-sm font-medium text-[var(--color-ink)]">
					Start after creating
				</span>
				<span class="text-xs text-[var(--color-ink-dim)]">
					Boot the server immediately once it's added.
				</span>
			</span>
			<input type="checkbox" bind:checked={startAfter} class="peer sr-only" />
			<span
				class="relative mt-0.5 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition peer-checked:bg-[var(--color-accent)] peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--color-accent)]"
				style="background-color: {startAfter ? '' : 'var(--color-line-strong)'};"
			>
				<span
					class="ml-0.5 inline-block size-4 rounded-full switch-thumb transition"
					style={startAfter ? 'transform: translateX(16px);' : ''}
				></span>
			</span>
		</label>
	{/if}

	<!-- Error -->
	{#if error}
		<p
			role="alert"
			class="rounded-lg border px-3.5 py-3 font-mono text-xs leading-relaxed"
			style="border-color: color-mix(in oklab, var(--color-state-failed) 35%, transparent); background-color: color-mix(in oklab, var(--color-state-failed) 10%, transparent); color: var(--color-state-failed);"
		>
			{error}
		</p>
	{/if}

	<!-- Actions: pinned to the bottom of the screen on phones, where the form is long. -->
	<div
		class="sticky bottom-0 z-10 -mx-4 flex flex-wrap items-center justify-end gap-x-3 gap-y-2 border-t border-[var(--color-line)] bg-[color-mix(in_oklab,var(--color-canvas)_92%,transparent)] px-4 py-3 backdrop-blur-sm sm:static sm:mx-0 sm:border-0 sm:bg-transparent sm:px-0 sm:pt-1 sm:pb-0 sm:backdrop-blur-none"
	>
		{#if submitBlocker}
			<p id={submitHintId} class="mr-auto text-xs text-[var(--color-ink-muted)]">
				{submitBlocker}
				{#if tabbed && blockerTab && blockerTab !== tab}
					<button
						type="button"
						onclick={() => blockerTab && openTab(blockerTab)}
						class="ml-1 font-medium text-[var(--color-ink)] underline decoration-dotted underline-offset-2"
					>
						Go to {blockerLabel}
					</button>
				{/if}
			</p>
		{/if}
		{#if oncancel}
			<button
				type="button"
				onclick={oncancel}
				class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-2 text-sm font-medium text-[var(--color-ink-muted)] transition hover:border-[var(--color-line-strong)] hover:text-[var(--color-ink)]"
			>
				Cancel
			</button>
		{/if}
		<button
			type="submit"
			disabled={!canSubmit}
			aria-describedby={submitBlocker ? submitHintId : undefined}
			aria-busy={busy}
			class="inline-flex items-center gap-2 rounded-lg bg-[var(--color-accent)] px-5 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-not-allowed disabled:opacity-50"
		>
			{#if busy}
				<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
					<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
					<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
				</svg>
			{:else}
				<RunnerBadge {runner} />
			{/if}
			{submitLabel ?? (mode === 'create' ? 'Create server' : 'Save changes')}
		</button>
	</div>
</form>
