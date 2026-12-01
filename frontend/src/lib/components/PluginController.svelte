<script lang="ts">
	import { connectAccount, callbackPath } from '#lib/pluginOAuth.js';
	import { onDestroy, onMount } from 'svelte';
	import { request, errorMessage } from '#lib/api.js';

	let { id }: { id: string } = $props();
	type Field = { key: string; kind: 'text' | 'lines' | 'secret'; stage: string; label: string; hint: string; dependsOn?: string };
	type Panel = {
		form: { title: string; fields: Field[]; hostnameOptionsFrom?: string; modes: Record<string, string>; oauth?: {label: string; scopes: string[]; optionalScopes: string[]} };
		oauthConnected?: boolean;
		registry: Record<string, { name: string; path: string }>;
		hostname?: string; config?: Record<string,string>; targets?: Record<string,string>;
		status?: string; message?: string; review?: string; revision?: string;
		verified?: number; preview?: string[]; next?: number; attempts?: number; outputs?: string[]; bound?: string[];
		choices?: Record<string, Record<string,string>>; recipes?: Record<string,unknown>;
	};
	let panel = $state<Panel>();
	type Options = NonNullable<Panel['choices']>;
	let options = $state<Options>({});
	let manual = $state<Record<string, boolean>>({});
	let discoveryMessage = $state('');
	let progressive = $derived(panel?.form.hostnameOptionsFrom || panel?.form.fields.some(f => f.dependsOn));
	let hasSecret = $derived(panel?.form.fields.some(f => f.kind === 'secret'));
	let canDiscover = $derived(panel?.oauthConnected || panel?.bound?.length || (!panel?.form.oauth && !hasSecret));
	let hostname = $state('');
	let config = $state<Record<string,string>>({});
	let targets = $state<Record<string,string>>({});
	let credentials = $state<Record<string,string>>({});
	let busy = $state(false);
	let stage = $state('connection');
	let error = $state('');
	let issued = $state('');
	let revision = $state('');
	let conflict = $state(false);
	let clientId = $state('');
	let optionalScopes = $state<string[]>([]);
	let copied = $state('');
	let timer: ReturnType<typeof setInterval> | undefined;
	const base = $derived('/settings/plugins/' + id + '/controller');

	let latest = 0;
	function formConfig(form: Panel['form'], values: Record<string,string> = {}) {
		return Object.fromEntries(form.fields.filter(f => f.kind !== 'secret' && Object.hasOwn(values, f.key))
			.map(f => [f.key, values[f.key]]));
	}
	function currentTargets(panel: Panel, values: Record<string,string> = {}) {
		return Object.fromEntries(Object.entries(values).filter(([key, mode]) =>
			Object.hasOwn(panel.registry, key) && Object.hasOwn(panel.form.modes, mode)));
	}
	async function refresh(reset = false) {
		const ticket = ++latest;
		let current: Panel;
		try {
			current = await request<Panel>(base);
		} catch (e) {
			if (ticket === latest) throw e;
			return;
		}
		if (ticket !== latest) return;
		if (!panel || reset) {
			hostname = current.hostname ?? '';
			stage = current.hostname ? 'status' : 'connection';
			options = {};
			manual = {};
			discoveryMessage = '';
			revision = current.revision ?? '';
			config = formConfig(current.form, current.config);
			targets = currentTargets(current, current.targets);
			credentials = {};
			conflict = false;
		}
		panel = current;
	}

	async function discover() {
		if (!panel) return;
		options = {};
		discoveryMessage = '';
		const result = await request<{choices: Options; message: string}>(
			base+'/discovery/options', {method:'POST', headers:{'Content-Type':'application/json'},
			body:JSON.stringify({revision, config:formConfig(panel.form, config)})});
		options = result.choices;
		discoveryMessage = result.message;
	}

	function choose(field: Field, value: string) {
		if (!panel || config[field.key] === value) return;
		config[field.key] = value;
		const cleared = new Set([field.key]);
		for (const key of cleared) {
			for (const child of panel.form.fields.filter(f => f.dependsOn === key)) {
				delete config[child.key];
				delete manual[child.key];
				cleared.add(child.key);
			}
		}
		const resetHost = !!panel.form.hostnameOptionsFrom && cleared.has(panel.form.hostnameOptionsFrom);
		if (resetHost && !panel.hostname) hostname = '';
		if ((cleared.size > 1 || resetHost) && (revision || canDiscover)) void operate('options');
	}

	async function operate(action: string) {
		if (busy) return;
		busy = true;
		latest++;
		error = '';
		try {
			if (action === 'open') {
				await refresh();
				if (progressive && canDiscover && revision && (stage === 'connection' || new URLSearchParams(window.location.search).get('integration') === id)) {
					stage = 'connection';
					await discover();
				}
				timer ??= setInterval(() => { if (!busy) void refresh().catch(e => error = errorMessage(e)); }, 5000);
			} else if (action === 'reload') {
				await refresh(true);
			} else if (action === 'options' && revision) {
				await discover();
			} else if (['save','connect','credential','options'].includes(action) && panel) {
				const selected = currentTargets(panel, targets);
				// Discovery on a fresh installation needs a hostname-free draft revision.
				const setup = progressive && action !== 'save'
					? {hostname:panel.hostname || null, config:formConfig(panel.form, panel.config),
						credentials:action === 'credential' ? credentials : {}, targets:currentTargets(panel, panel.targets), revision}
					: {hostname, config:formConfig(panel.form, config), credentials, targets:selected, revision};
				panel = await request<Panel>(base, {method:'PUT', headers:{'Content-Type':'application/json'},
					body:JSON.stringify(setup)});
				credentials = {};
				revision = panel.revision ?? '';
				if (action === 'connect') {
					await connectAccount(id, revision, clientId.trim(), optionalScopes);
				} else if (action === 'credential' || action === 'options') {
					await discover();
				} else stage = 'status';
			} else if (action.startsWith('outputs/')) {
				const result = await request<{value:string}>(base+'/'+action, {method:'POST'});
				issued = result.value;
				await refresh();
			} else {
				panel = await request<Panel>(base+'/'+action, {method:'POST', headers:{'Content-Type':'application/json'},
					body:JSON.stringify(action === 'approve' ? {approval:panel?.review} : {})});
			}
		} catch (e) {
			error = errorMessage(e);
			if (['save','connect','credential','options'].includes(action) && (e as {status?: number})?.status === 409) conflict = true;
		}
		finally { busy = false; }
	}
	async function copy(name: string, value: unknown) {
		try { await navigator.clipboard.writeText(JSON.stringify(value, null, 2)); copied = name; }
		catch { error = 'Select and copy the configuration shown below.'; }
	}
	onMount(() => {
		if (new URLSearchParams(window.location.search).get('integration') === id) void operate('open');
	});
	onDestroy(() => { latest++; clearInterval(timer); });
</script>

{#if !panel}
	<button class="rounded border px-3 py-1" disabled={busy} onclick={() => operate('open')}>Manage integration</button>
{:else}
	<section class="space-y-4 border-t pt-3" aria-label={panel.form.title}>
		<h4 class="font-semibold">{panel.form.title}</h4>
		<nav aria-label="Integration setup" class="flex flex-wrap gap-3">
			{#each [['connection','Connection'],['policy','Identity policy'],['targets','Endpoints'],['status','Synchronization']] as [value,label]}
				<button class:underline={stage === value} aria-current={stage === value ? 'step' : undefined} onclick={() => { stage = value; if (progressive && canDiscover && revision && !busy && ['policy','connection'].includes(value) && !discoveryMessage) void operate('options'); }}>{label}</button>
			{/each}
		</nav>
		{#if stage === 'connection' || stage === 'policy'}
		<fieldset class="grid gap-3 sm:grid-cols-2" disabled={busy}>
			<legend class="sr-only">{stage}</legend>
			{#if stage === 'connection' && (!progressive || canDiscover || panel.hostname)}
			<label>Public hostname<input class="block w-full rounded border p-2" bind:value={hostname} disabled={!!panel.hostname} placeholder="mcp.example.com" list={'hosts-'+id} />
				<datalist id={'hosts-'+id}>{#each Object.entries(options.publicHostname ?? {}) as [value,label]}<option {value}>{label}</option>{/each}</datalist>
			</label>{/if}
			{#each panel.form.fields.filter(f => f.stage === stage && (!progressive || canDiscover || panel?.hostname || f.kind === 'secret')) as field (field.key)}
				<label>{field.label}
					{#if field.kind === 'lines'}
						<textarea class="block w-full rounded border p-2" bind:value={config[field.key]} rows="2"></textarea>
					{:else if field.kind === 'secret'}
						<input class="block w-full rounded border p-2" type="password" autocomplete="new-password"
							bind:value={credentials[field.key]} placeholder={panel.bound?.includes(field.key) ? 'Credential saved' : ''} />
					{:else if progressive && Object.keys(options[field.key] ?? {}).length && !manual[field.key]}
						<select class="block w-full rounded border p-2" value={config[field.key] ?? ''}
							onchange={e => choose(field, e.currentTarget.value)}>
							<option value="">Select {field.label}</option>
							{#if config[field.key] && !Object.hasOwn(options[field.key], config[field.key])}
								<option value={config[field.key]}>{config[field.key]} (current value)</option>
							{/if}
							{#each Object.entries(options[field.key]) as [value,label]}
								<option {value}>{label} · {value}</option>
							{/each}
						</select>
					{:else if progressive}
						<input class="block w-full rounded border p-2" value={config[field.key] ?? ''}
							disabled={!!field.dependsOn && !config[field.dependsOn]}
							onchange={e => choose(field, e.currentTarget.value.trim())} />
					{:else}
						<input class="block w-full rounded border p-2" list={'options-'+field.key} bind:value={config[field.key]} />
						<datalist id={'options-'+field.key}>
							{#each Object.entries(panel.choices?.[field.key] ?? {}) as [value,label]}
								<option {value}>{label}</option>
							{/each}
						</datalist>
					{/if}
					{#if field.hint}<span class="text-xs text-[var(--color-ink-muted)]">{field.hint}</span>{/if}
				</label>
				{#if progressive && Object.keys(options[field.key] ?? {}).length}
					<button type="button" class="justify-self-start text-sm underline" onclick={() => manual[field.key] = !manual[field.key]}>
						{manual[field.key] ? 'Choose from list' : 'Enter manually'} · {field.label}
					</button>
				{/if}
			{/each}
		</fieldset>
		{#if progressive && hasSecret && stage === 'connection'}
			<button class="rounded border px-3 py-1" disabled={busy || !Object.values(credentials).some(Boolean)}
				onclick={() => operate('credential')}>Connect with credential</button>
		{/if}
		{#if stage === 'connection' && panel.form.oauth}
			<fieldset class="space-y-2" disabled={busy}>
				<legend class="font-medium">Account OAuth</legend>
				{#if panel.oauthConnected}<p role="status">Account connected with OAuth</p>{/if}
				<p>Register a PKCE client with this callback URL</p>
				<code class="break-all">{window.location.origin + callbackPath}</code>
				<label>OAuth client ID<input class="block rounded border p-2" bind:value={clientId} /></label>
				<p>Required permissions · {panel.form.oauth.scopes.join(', ')}</p>
				{#each panel.form.oauth.optionalScopes as scope}
					<label class="block"><input type="checkbox" value={scope} bind:group={optionalScopes} /> {scope}</label>
				{/each}
				<button class="rounded border px-3 py-1" disabled={(!progressive && !hostname) || !clientId.trim()}
					onclick={() => operate('connect')}>{panel.form.oauth.label}</button>
			</fieldset>
		{/if}
		{:else if stage === 'targets'}
		<fieldset class="space-y-2" disabled={busy}>
			<legend class="font-medium">Endpoint exposure</legend>
			{#each Object.entries(panel.registry) as [key,target]}
				<label class="flex flex-wrap items-center justify-between gap-2">{target.name} <code>{target.path}</code>
					<select class="rounded border p-1" bind:value={targets[key]}>
						<option value="">Private</option>
						{#each Object.entries(panel.form.modes) as [value,label]}<option {value}>{label}</option>{/each}
					</select>
				</label>
			{/each}
		</fieldset>
		{/if}
		<div class="flex flex-wrap gap-2">
			{#if stage === 'connection' || stage === 'policy'}<button class="rounded border px-3 py-1" onclick={() => stage = stage === 'connection' ? 'policy' : 'targets'}>Continue</button>{/if}
			<button class="rounded border px-3 py-1" disabled={busy || !hostname} onclick={() => operate('save')}>Save and reconcile</button>
			{#each [['discover','Discover resources'],['preview','Preview next change'],['sync','Resynchronize']] as [action,label]}
				<button class="rounded border px-3 py-1" disabled={busy || (action === 'discover' ? !(panel.revision || (progressive && canDiscover)) : !panel.hostname)} onclick={() => operate(progressive && action === 'discover' ? 'options' : action)}>{label}</button>
			{/each}
		</div>
		{#if discoveryMessage && (stage === 'connection' || stage === 'policy')}<p role="status">{discoveryMessage}</p>{/if}
		{#if panel.status}<p role="status"><strong>{panel.status}</strong> · {panel.message}</p>{/if}
		{#if stage === 'status'}
		{#if panel.preview?.length}
			<details open><summary>Proposed changes and public endpoints</summary><ul>{#each panel.preview as line}<li>{line}</li>{/each}</ul></details>
		{/if}
		{#if panel.verified}<p>Last verified {new Date(panel.verified*1000).toLocaleString()}</p>{/if}
		{#if panel.attempts}<p>Attempt {panel.attempts} · Next retry {new Date((panel.next ?? 0)*1000).toLocaleString()}</p>{/if}
		{#if panel.review}<button class="rounded border px-3 py-1" disabled={busy} onclick={() => operate('approve')}>Approve reviewed change</button>{/if}
		{#each panel.outputs ?? [] as key}
			<button class="rounded border px-3 py-1" disabled={busy} onclick={() => operate('outputs/'+key)}>Retrieve {key} once</button>
		{/each}
		{#if issued}<label>Save this issued credential now<textarea class="block w-full" readonly value={issued}></textarea></label>
			<button class="underline" onclick={() => issued = ''}>Hide credential</button>{/if}
		{#each Object.entries(panel.recipes ?? {}) as [name,value]}
			<details><summary>{name}</summary><pre class="overflow-auto">{JSON.stringify(value,null,2)}</pre>
				<button class="underline" onclick={() => copy(name,value)}>{copied === name ? 'Copied' : 'Copy configuration'}</button></details>
		{/each}
		{/if}
	</section>
{/if}
{#if error}<p role="alert">{error}</p>{/if}
{#if conflict}<button class="underline" disabled={busy} onclick={() => operate('reload')}>Discard edits and reload saved configuration</button>{/if}
