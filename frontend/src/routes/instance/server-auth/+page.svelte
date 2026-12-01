<script lang="ts">
	import { InstanceForm } from '#lib/components/instance/InstanceForm.svelte.js';
	import InstancePage from '#lib/components/instance/InstancePage.svelte';
	import InstanceSwitch from '#lib/components/instance/InstanceSwitch.svelte';
	import type { AuthProvider, UpstreamOauthClientMode } from '#lib/types.js';

	const csv = (text: string) => text.split(',').map(item => item.trim()).filter(Boolean);
	const form = new InstanceForm(
		s => ({ default_auth_provider: s.default_auth_provider, oauth_config_url: s.oauth_config_url,
			oauth_audience: s.oauth_audience, oauth_allowed_subjects: s.oauth_allowed_subjects.join(', '),
			oauth_scopes: s.oauth_scopes.join(', '), oauth_accept_bearer: s.oauth_accept_bearer,
			oauth_member_access: s.oauth_member_access, upstream_oauth_client_mode: s.upstream_oauth_client_mode }),
		d => ({ ...d, oauth_config_url: d.oauth_config_url.trim(), oauth_audience: d.oauth_audience.trim(),
			oauth_allowed_subjects: csv(d.oauth_allowed_subjects), oauth_scopes: csv(d.oauth_scopes) })
	);
	const input = 'mt-1.5 block w-full rounded-lg border border-line bg-surface-2 px-3 py-2 text-sm font-normal text-ink';
</script>
<InstancePage {form} title="Server auth" description="Set the default for server endpoints and configure inbound and upstream OAuth.">
	{#if form.draft}
		<div id="default-auth" class="space-y-2 p-5">
			<fieldset><legend class="text-sm font-semibold">Default auth</legend>
				<p class="my-2 text-sm text-ink-muted">Applies to servers that inherit authentication and to group endpoints. A server with an explicit provider keeps it.</p>
				<div class="flex flex-wrap gap-2">
					{#each ['none', 'bearer', 'oauth'] as choice}
						<label class="flex items-center gap-2 rounded-lg border border-line bg-surface-2 px-3 py-2 text-sm has-checked:border-accent">
							<input name="default-auth" type="radio" value={choice} checked={form.draft.default_auth_provider === choice}
								onchange={() => form.draft!.default_auth_provider = choice as AuthProvider} class="accent-accent" />
							{choice === 'none' ? 'None' : choice === 'bearer' ? 'Bearer' : 'OAuth'}
						</label>
					{/each}
				</div>
			</fieldset>
		</div>
		<div id="oauth-resource-server" class="space-y-4 p-5">
			<div><h2 class="text-sm font-semibold">OAuth resource server</h2>
				<p class="mt-1 text-sm text-ink-muted">OAuth endpoints need a discovery URL or issuer and the audience those endpoints expect.</p></div>
			<div class="grid gap-4 sm:grid-cols-2">
				<label class="text-sm font-medium">Discovery URL or issuer
					<input type="url" bind:value={form.draft.oauth_config_url} placeholder="https://auth.example.com/" class={input} /></label>
				<label class="text-sm font-medium">Audience
					<input id="audience" bind:value={form.draft.oauth_audience} placeholder="mcp-production-api" class={input} /></label>
				<label class="text-sm font-medium">Allowed identities <span class="text-xs font-normal text-ink-muted">(comma-separated)</span>
					<input bind:value={form.draft.oauth_allowed_subjects} placeholder="alice, bob@example.com" class={input} /></label>
				<label class="text-sm font-medium">Advertised scopes <span class="text-xs font-normal text-ink-muted">(comma-separated)</span>
					<input bind:value={form.draft.oauth_scopes} placeholder="openid, profile, email" class={input} /></label>
			</div>
			<InstanceSwitch label="Also accept local bearer tokens" detail="Local bearer tokens can use OAuth endpoints with their normal server or group scope."
				checked={form.draft.oauth_accept_bearer} onchange={value => form.draft!.oauth_accept_bearer = value} />
			<InstanceSwitch label="Members reach only their own servers" detail="A linked Member’s provider token can reach their own servers only, including when the allowlist names them. Admins and unlinked tokens keep their existing access."
				checked={form.draft.oauth_member_access === 'owner_only'} onchange={value => form.draft!.oauth_member_access = value ? 'owner_only' : 'additive'} />
		</div>
		<div id="upstream-oauth" class="p-5">
			<fieldset><legend class="text-sm font-semibold">Upstream OAuth client identity</legend>
				<p class="my-2 text-sm text-ink-muted">Controls OAuth sign-in to remote servers without a static client ID.</p>
				<div class="grid gap-2 sm:grid-cols-3">
					{#each [{ value: 'auto', label: 'Auto', hint: 'Probe and fall back to DCR.' },
						{ value: 'cimd', label: 'CIMD', hint: 'Use the client metadata URL.' },
						{ value: 'dcr', label: 'DCR', hint: 'Register a client dynamically.' }] as item}
						<label class="flex items-start gap-2 rounded-lg border border-line bg-surface-2 p-3 has-checked:border-accent">
							<input name="upstream-mode" type="radio" value={item.value} checked={form.draft.upstream_oauth_client_mode === item.value}
								onchange={() => form.draft!.upstream_oauth_client_mode = item.value as UpstreamOauthClientMode} class="mt-1 accent-accent" />
							<span><strong class="block text-sm">{item.label}</strong><span class="text-sm text-ink-muted">{item.hint}</span></span>
						</label>
					{/each}
				</div>
			</fieldset>
		</div>
	{/if}
</InstancePage>
