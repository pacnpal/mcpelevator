<script lang="ts">
	import { InstanceForm } from '#lib/components/instance/InstanceForm.svelte.js';
	import InstancePage from '#lib/components/instance/InstancePage.svelte';
	import InstanceSwitch from '#lib/components/instance/InstanceSwitch.svelte';
	import { normalizeHost, isLoopbackHost, isPrivateIpHost } from '#lib/host.js';
	import type { BindMode, ControlPlaneAuth } from '#lib/types.js';
	import { updateSettings, errorMessage } from '#lib/api.js';

	function pendingHost(text: string) {
		const input = text.trim();
		if (!input.includes('://')) return normalizeHost(input);
		try { return normalizeHost(new URL(input).hostname); }
		catch { return null; }
	}
	function hostsWithInput(hosts: string[], name: string | null) {
		return name && !hosts.some(host => normalizeHost(host) === name) ? [...hosts, name] : hosts;
	}
	const form = new InstanceForm(
		s => ({ public_base_url: s.public_base_url ?? '', bind_mode: s.bind_mode, control_plane_auth: s.control_plane_auth,
			allow_private_lan: s.allow_private_lan, allowed_hosts: [...s.allowed_hosts], hostInput: '' }),
		({ hostInput, ...values }) => {
			const name = pendingHost(hostInput);
			if (name === null) throw Error('Enter a hostname or a valid URL.');
			return { ...values, allowed_hosts: hostsWithInput(values.allowed_hosts, name) };
		}, true
	);
	const hosts = $derived(form.draft ? hostsWithInput(form.draft.allowed_hosts, pendingHost(form.draft.hostInput)) : []);
	const exposed = $derived(form.draft?.bind_mode === 'expose' && form.settings?.bind_mode !== 'expose');
	const openServers = $derived(form.servers.filter(s => s.no_auth_when_exposed));
	const warning = $derived.by(() => {
		if (!form.settings || !form.draft) return '';
		const current = normalizeHost(window.location.hostname);
		if (isLoopbackHost(current)) return '';
		const effects = [];
		if (form.settings.public_base_url && pendingHost(form.settings.public_base_url) === current &&
			pendingHost(form.draft.public_base_url) !== current &&
			!(form.draft.bind_mode === 'expose' && hosts.some(h => normalizeHost(h) === current)) &&
			!(form.draft.allow_private_lan && isPrivateIpHost(current)))
			effects.push(`Changing the public URL can disconnect this browser from ${current}.`);
		if (form.settings.bind_mode !== 'local' && form.draft.bind_mode === 'local')
			effects.push('Local mode accepts loopback hostnames only.');
		if (form.settings.allowed_hosts.some(h => normalizeHost(h) === current) &&
			!hosts.some(h => normalizeHost(h) === current))
			effects.push(`You are removing the current host (${current}) from Allowed hosts.`);
		if (isPrivateIpHost(current) && form.settings.allow_private_lan && !form.draft.allow_private_lan)
			effects.push('Turning off LAN access can disconnect this private-IP connection.');
		const local = new URL(window.location.origin);
		local.hostname = 'localhost';
		return effects.length ? [...effects, `Open ${local.origin} first to keep access. Save these changes?`].join('\n\n') : '';
	});
	async function checkAgain() {
		if (form.dirty || form.saving || !form.settings?.public_base_url) return;
		form.saving = true;
		try {
			form.settings = await updateSettings({ public_base_url: form.settings.public_base_url });
			form.discard();
		} catch (error) {
			form.error = errorMessage(error);
		} finally {
			form.saving = false;
		}
	}
	function addHost() {
		if (!form.draft) return;
		if (pendingHost(form.draft.hostInput) === null) {
			form.error = 'Enter a hostname or a valid URL.';
			return;
		}
		form.draft.allowed_hosts = hosts;
		form.draft.hostInput = '';
		form.error = '';
	}
</script>
<InstancePage {form} {warning} title="Network" description="Control which hosts can reach this instance and when the control plane requires a login.">
	{#if form.draft}
		<div class="space-y-2 p-5">
			<label for="public-base-url" class="block text-sm font-semibold">Public base URL</label>
			<p id="public-base-url-help" class="text-sm text-ink-muted">Use the address clients reach through your reverse proxy. Leave it blank to use the request host for links. Changes apply immediately.</p>
			<input id="public-base-url" type="url" aria-describedby="public-base-url-help" placeholder="https://mcp.example.com"
				bind:value={form.draft.public_base_url} disabled={!form.authenticated} spellcheck="false" autocomplete="off"
				class="w-full rounded-lg border border-line bg-surface-2 px-3 py-2 text-sm" />
			{#if !form.authenticated}<p class="text-sm text-ink-muted"><a class="text-accent underline" href="/tokens">Sign in with an admin token</a> to set the public URL.</p>{/if}
			{#if form.settings?.public_base_url}
				<div class="space-y-2 text-sm" aria-live="polite">
					{#if form.settings.public_url_check?.url === form.settings.public_base_url && form.settings.public_url_check.reason}
						<p>{form.settings.public_url_check.reason}
							{#if form.settings.public_url_check.checked_at}<time datetime={form.settings.public_url_check.checked_at}>{new Date(form.settings.public_url_check.checked_at).toLocaleString()}</time>{/if}
						</p>
					{:else}<p>This gateway has not checked the saved URL yet.</p>{/if}
					<button type="button" disabled={form.dirty || form.saving} onclick={checkAgain} class="rounded-lg border border-line px-3 py-1.5 disabled:opacity-50">Check again</button>
				</div>
			{/if}
		</div>
		<div id="bind-mode" class="space-y-3 p-5">
			<fieldset><legend class="mb-2 text-sm font-semibold">Bind mode</legend>
				<div class="grid gap-2 sm:grid-cols-2">
					{#each [{value: 'local', label: 'Local', hint: 'Accept loopback hostnames.'}, {value: 'expose', label: 'Expose', hint: 'Also accept the allowed hosts below.'}] as item}
						<label class="flex items-start gap-3 rounded-lg border border-line bg-surface-2 p-3 has-checked:border-accent">
							<input type="radio" name="bind-mode" value={item.value} checked={form.draft.bind_mode === item.value}
								disabled={item.value === 'expose' && !form.authenticated}
								onchange={() => form.draft!.bind_mode = item.value as BindMode} class="mt-1 accent-accent" />
							<span><strong class="block text-sm">{item.label}</strong><span class="text-sm text-ink-muted">{item.hint}</span></span>
						</label>
					{/each}
				</div>
			</fieldset>
			{#if exposed}
				<section aria-label="Exposure preview" class="rounded-lg border border-line bg-surface-2 p-3 text-sm">
					<h2 class="font-semibold">Exposure preview</h2>
					{#if hosts.length}
						<p class="mt-1 break-words">Allowed hosts after saving: {hosts.join(', ')}.</p>
					{:else}<p class="mt-1">No additional hostnames are allowed yet.</p>{/if}
					<p class="mt-2">{openServers.length ? 'Enabled servers that accept requests without server authentication:' : 'All enabled public server endpoints require authentication, or none are enabled.'}</p>
					{#if openServers.length}<ul class="ml-5 list-disc">{#each openServers as server}<li>{server.name}</li>{/each}</ul>{/if}
					<p class="mt-2 text-ink-muted">The control plane will require a login. Network reachability also depends on your proxy and firewall.</p>
				</section>
			{/if}
			{#if !form.authenticated}<p class="text-sm text-ink-muted"><a class="text-accent underline" href="/tokens">Generate a login token</a> before enabling Expose, LAN access, or Always.</p>{/if}
		</div>
		<div id="local-network" class="p-5">
			<InstanceSwitch label="Allow access from devices on your local network" detail="Accept private IP addresses from local network peers. Enabling this requires control-plane authentication even in Local mode."
				checked={form.draft.allow_private_lan} disabled={!form.draft.allow_private_lan && !form.authenticated}
				onchange={value => form.draft!.allow_private_lan = value} />
		</div>
		<div id="control-plane-auth" class="p-5">
			<fieldset><legend class="mb-2 text-sm font-semibold">Control-plane auth</legend>
				<div class="grid gap-2 sm:grid-cols-2">
					{#each [{value: 'auto', label: 'Auto', hint: 'Require a login when exposed.'}, {value: 'always', label: 'Always', hint: 'Require a login on loopback too.'}] as item}
						<label class="flex items-start gap-3 rounded-lg border border-line bg-surface-2 p-3 has-checked:border-accent">
							<input type="radio" name="control-plane-auth" value={item.value} checked={form.draft.control_plane_auth === item.value}
								disabled={item.value === 'always' && !form.authenticated} onchange={() => form.draft!.control_plane_auth = item.value as ControlPlaneAuth} class="mt-1 accent-accent" />
							<span><strong class="block text-sm">{item.label}</strong><span class="text-sm text-ink-muted">{item.hint}</span></span>
						</label>
					{/each}
				</div>
			</fieldset>
		</div>
		<div id="allowed-hosts" class="space-y-2 p-5">
			<label for="new-host" class="block text-sm font-semibold">Allowed hosts</label>
			<p class="text-sm text-ink-muted">Additional hostnames accepted in Expose mode. Loopback is always allowed.</p>
			<div class="flex flex-wrap gap-2">
				<input id="new-host" aria-label="Add allowed host" bind:value={form.draft.hostInput} placeholder="mcp.example.com" spellcheck="false" autocomplete="off"
					onkeydown={e => { if (e.key === 'Enter') { e.preventDefault(); addHost(); } }}
					class="min-w-0 flex-1 rounded-lg border border-line bg-surface-2 px-3 py-2 text-sm" />
				<button type="button" disabled={!form.draft.hostInput.trim()} onclick={addHost} class="rounded-lg border border-line px-4 py-2 text-sm disabled:opacity-50">Add</button>
			</div>
			{#if form.draft.allowed_hosts.length}
				<ul class="divide-y divide-line">{#each form.draft.allowed_hosts as name (name)}
					<li class="flex items-center justify-between gap-3 py-2"><code class="break-all text-sm">{name}</code>
						<button type="button" aria-label={'Remove ' + name} onclick={() => form.draft!.allowed_hosts = form.draft!.allowed_hosts.filter(h => h !== name)} class="rounded-lg px-2 py-1 text-sm text-accent">Remove</button></li>
				{/each}</ul>
			{/if}
		</div>
	{/if}
</InstancePage>
