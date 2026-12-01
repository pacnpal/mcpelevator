<script lang="ts">
	import { beforeNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import { createToken, errorMessage, getSettings, updateSettings } from '#lib/api.js';
	import type { OidcIdentityClaim, SettingsInfo } from '#lib/types.js';
	import { fromLines, toLines } from '#lib/lines.js';
	import AccessPanel from '../AccessPanel.svelte';
	import { getConsole } from '#lib/consoleAuth.js';
	import { flashToast } from '#lib/toast.svelte.js';
	import CopyButton from '#lib/components/CopyButton.svelte';

	const shell = getConsole();
	let settings = $state<SettingsInfo>();
	const postLogoutUri = $derived(settings?.oidc_redirect_uri.replace(/\/api\/auth\/oidc\/callback$/, '/login') ?? '');
	async function load() {
		settings = await getSettings();
		draft = oidcDraft(settings);
	}
	let pending = $state.raw(load());

	const HIDDEN = '<hidden>';
	const OIDC_CLAIMS: { value: OidcIdentityClaim; hint: string }[] = [
		{ value: 'email', hint: 'The user named by their email' },
		{ value: 'preferred_username', hint: 'The provider username' },
		{ value: 'sub', hint: 'The stable subject id' }
	];
	let savingOidc = $state(false);
	let draft = $state<ReturnType<typeof oidcDraft>>();
	const baseline = $derived(settings && oidcDraft(settings));
	const dirty = $derived(draft !== undefined && JSON.stringify(draft) !== JSON.stringify(baseline));
	const oidcSecretStored = $derived(settings?.oidc_client_secret === HIDDEN);

	beforeNavigate(navigation => {
		if (!dirty || (!navigation.willUnload && navigation.to?.url.pathname === page.url.pathname)) return;
		if (navigation.type === 'leave' || !window.confirm('Discard unsaved changes and leave this page?')) {
			navigation.cancel();
		}
	});

	function discard() {
		if (settings) draft = oidcDraft(settings);
	}

	function oidcDraft(s: SettingsInfo) {
		return {
			enabled: s.oidc_enabled,
			discoveryUrl: s.oidc_discovery_url,
			clientId: s.oidc_client_id,
			clientSecret: '',
			label: s.oidc_label,
			scopes: s.oidc_scopes.join(', '),
			identityClaim: s.oidc_identity_claim,
			allowedTenants: toLines(s.oidc_allowed_tenants),
			requireVerifiedEmail: s.oidc_require_verified_email,
			provisioning: s.oidc_provisioning,
			sessionMaxAge: s.oidc_session_max_age_s,
			groupsClaim: s.oidc_groups_claim,
			allowedGroups: toLines(s.oidc_allowed_groups),
			adminGroups: toLines(s.oidc_admin_groups),
			localRunnerGroups: toLines(s.oidc_local_runner_groups),
			allowedDomains: toLines(s.oidc_allowed_domains)
		};
	}

	async function saveOidc(patch: Partial<SettingsInfo>, action: 'save' | 'remove-secret') {
		if (!settings || !draft || !baseline || savingOidc) return;
		// Removing the stored credential saves just that field. Carry local edits over
		// the fresh response so other settings can still reflect an external change.
		const original = baseline;
		const edits = action === 'remove-secret'
			? Object.fromEntries(Object.entries(draft).filter(([key, value]) => value !== original[key as keyof typeof original]))
			: {};
		savingOidc = true;
		try {
			settings = await updateSettings(patch);
			draft = { ...oidcDraft(settings), ...edits };
			shell?.refreshSummary();
			flashToast(action === 'save' ? 'SSO settings saved' : 'Client secret removed', 'info');
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			savingOidc = false;
		}
	}

	function saveOidcSettings(e: SubmitEvent) {
		e.preventDefault();
		if (!draft) return;
		saveOidc(
			{
				oidc_enabled: draft.enabled,
				oidc_discovery_url: draft.discoveryUrl.trim(),
				oidc_client_id: draft.clientId.trim(),
				// A typed value replaces the secret; nothing typed keeps the stored one.
				oidc_client_secret: draft.clientSecret || (oidcSecretStored ? HIDDEN : ''),
				oidc_label: draft.label.trim(),
				oidc_scopes: splitCommaList(draft.scopes),
				oidc_identity_claim: draft.identityClaim,
				oidc_allowed_tenants: fromLines(draft.allowedTenants),
				oidc_require_verified_email: draft.requireVerifiedEmail,
				oidc_provisioning: draft.provisioning,
				oidc_session_max_age_s: draft.sessionMaxAge ?? settings?.oidc_session_max_age_s ?? 43200,
				oidc_groups_claim: draft.groupsClaim.trim() || 'groups',
				oidc_allowed_groups: fromLines(draft.allowedGroups),
				oidc_admin_groups: fromLines(draft.adminGroups),
				oidc_local_runner_groups: fromLines(draft.localRunnerGroups),
				oidc_allowed_domains: fromLines(draft.allowedDomains)
			},
			'save'
		);
	}

	function splitCommaList(value: string): string[] {
		return value
			.split(',')
			.map((item) => item.trim())
			.filter(Boolean);
	}

	// A scim token, revealed once in the SCIM card: it opens /scim/v2 and nothing else.
	let scimToken = $state<string | null>(null);
	let mintingScim = $state(false);
	async function handleCreateScimToken() {
		if (mintingScim) return;
		mintingScim = true;
		try {
			const created = await createToken('SCIM', 'scim');
			scimToken = created.token;
			shell?.refreshSummary();
		} catch (err) {
			flashToast(errorMessage(err));
		} finally {
			mintingScim = false;
		}
	}
</script>

<svelte:head><title>Single sign-on — mcpelevator</title></svelte:head>

<AccessPanel {pending} retry={() => pending = load()}>
	{#if settings && draft}
		{@const fields = draft}
		<div class="flex flex-col gap-1">
			<h1 class="text-2xl font-semibold tracking-tight text-ink">Single sign-on</h1>
			<p class="max-w-prose text-sm text-[var(--color-ink-muted)]">
				Let people sign in to this control plane through one OpenID Connect provider, and let it provision users over SCIM.
			</p>
		</div>
		<form id="enable"
			class="scroll-mt-20 flex flex-col divide-y divide-[var(--color-line)] rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)]"
			onsubmit={saveOidcSettings}
		>
			<!-- On/off first: it decides whether anything below is live. -->
			<div class="p-5">
				<label
					class="flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2.5 transition focus-within:ring-2 focus-within:ring-[var(--color-accent)]"
					style={fields.enabled
						? 'border-color: color-mix(in oklab, var(--color-accent) 50%, transparent); background-color: color-mix(in oklab, var(--color-accent) 8%, transparent);'
						: 'border-color: var(--color-line); background-color: var(--color-surface-2);'}
				>
					<input
						type="checkbox"
						bind:checked={fields.enabled}
						disabled={savingOidc}
						class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
					/>
					<span class="flex flex-col gap-0.5">
						<span class="text-sm font-medium text-[var(--color-ink)]">Enable single sign-on</span>
						<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
							Shows a sign-in button for this provider on the login screen. Saving while enabled
							fetches the provider's discovery document and refuses the save with the reason if
							it can't.
						</span>
					</span>
				</label>
			</div>

			<!-- What to register at the provider -->
			<div class="flex flex-col gap-3 p-5">
				<div class="flex flex-col gap-1">
					<h3 id="register" class="scroll-mt-20 text-sm font-semibold text-[var(--color-ink)]">Register at the provider</h3>
					<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-dim)]">
						Add both to the provider's application. Log out also ends the provider session
						when its discovery document lists an <code class="font-mono">end_session_endpoint</code>,
						then the provider sends the browser back to the post-logout URI.
					</p>
				</div>
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-[var(--color-ink-muted)]">Redirect URI</span>
					<div class="flex items-center gap-2">
						<code
							class="min-w-0 flex-1 truncate rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)]"
							title={settings.oidc_redirect_uri}>{settings.oidc_redirect_uri}</code
						>
						<CopyButton value={settings.oidc_redirect_uri} label="Copy redirect URI" text="Copy" />
					</div>
				</div>
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-[var(--color-ink-muted)]">
						Post-logout redirect URI <span class="font-normal leading-normal text-[var(--color-ink-dim)]">(where the provider supports logout)</span>
					</span>
					<div class="flex items-center gap-2">
						<code
							class="min-w-0 flex-1 truncate rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)]"
							title={postLogoutUri}>{postLogoutUri}</code
						>
						<CopyButton value={postLogoutUri} label="Copy post-logout redirect URI" text="Copy" />
					</div>
				</div>
			</div>

			<!-- Provider connection -->
			<div class="flex flex-col gap-3 p-5">
				<h3 id="provider" class="scroll-mt-20 text-sm font-semibold text-[var(--color-ink)]">Provider</h3>
				<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
					Discovery URL or issuer
					<input
						type="url"
						bind:value={fields.discoveryUrl}
						disabled={savingOidc}
						placeholder="https://idp.example.com"
						class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)] font-mono "
					/>
				</label>
				<div class="grid grid-cols-1 items-start gap-3 sm:grid-cols-2">
					<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
						Client id
						<input
							type="text"
							bind:value={fields.clientId}
							disabled={savingOidc}
							autocomplete="off"
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)] font-mono "
						/>
					</label>
					<div class="flex flex-col gap-1.5">
						<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
							Client secret
							<input
								type="password"
								bind:value={fields.clientSecret}
								disabled={savingOidc}
								autocomplete="new-password"
								placeholder={oidcSecretStored ? `${HIDDEN} (type to replace)` : 'Not set'}
								class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)] font-mono "
							/>
						</label>
						{#if oidcSecretStored}
							<p class="flex items-center gap-2 text-xs text-[var(--color-ink-dim)]">
								A secret is saved and stays hidden.
								<button
									type="button"
									disabled={savingOidc}
									onclick={() => saveOidc({ oidc_client_secret: '' }, 'remove-secret')}
									class="font-medium text-[var(--color-ink-muted)] underline transition hover:text-[var(--color-ink)] disabled:opacity-50"
								>
									Remove
								</button>
							</p>
						{/if}
					</div>
					<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
						Extra scopes
						<input
							type="text"
							bind:value={fields.scopes}
							disabled={savingOidc}
							placeholder="groups"
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
						/>
						<span class="font-normal leading-normal text-[var(--color-ink-dim)]">Optional, comma-separated, beyond <code class="font-mono">openid email profile</code>.</span>
					</label>
					<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
						Allowed tenants
						<textarea
							rows="2"
							bind:value={fields.allowedTenants}
							disabled={savingOidc}
							placeholder="9188040d-6c67-4c5b-b112-36a304b66dad"
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)] font-mono "
						></textarea>
						<span class="font-normal leading-normal text-[var(--color-ink-dim)]">Entra ID tenant GUIDs, one per line; required for a multi-tenant issuer such as <code class="font-mono">/common</code>.</span>
					</label>
				</div>
			</div>

			<!-- Who a sign-in becomes, and for how long -->
			<div class="flex flex-col gap-3 p-5">
				<h3 id="sign-in" class="scroll-mt-20 text-sm font-semibold text-[var(--color-ink)]">Sign-in</h3>
				<div class="grid grid-cols-1 items-start gap-3 sm:grid-cols-2">
					<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
						Identity claim
						<select
							bind:value={fields.identityClaim}
							disabled={savingOidc}
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)]"
						>
							{#each OIDC_CLAIMS as claim (claim.value)}
								<option value={claim.value}>{claim.value}: {claim.hint}</option>
							{/each}
						</select>
						<span class="font-normal leading-normal text-[var(--color-ink-dim)]">Matched against user names, case-insensitively.</span>
					</label>
					<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
						Button label
						<input
							type="text"
							bind:value={fields.label}
							disabled={savingOidc}
							placeholder="Company SSO"
							class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
						/>
					</label>
					<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
						Longest session
						<span class="flex items-center gap-2">
							<input
								type="number"
								min="300"
								max="2592000"
								step="1"
								bind:value={fields.sessionMaxAge}
								disabled={savingOidc}
								class="w-32 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)] outline-hidden transition focus:border-[var(--color-line-strong)]"
							/>
							<span class="font-normal leading-normal text-[var(--color-ink-dim)]">seconds</span>
						</span>
						<span class="font-normal leading-normal text-[var(--color-ink-dim)]">
							A sign-in ends after this long even while the provider keeps refreshing it. At
							least 300; applies to new sessions.
						</span>
					</label>
				</div>
				<label class="flex cursor-pointer items-start gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5">
					<input
						type="checkbox"
						bind:checked={fields.requireVerifiedEmail}
						disabled={savingOidc}
						class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
					/>
					<span class="flex flex-col gap-0.5">
						<span class="text-sm font-medium text-[var(--color-ink)]">Require a verified email</span>
						<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
							With the email identity claim, refuses a sign-in whose provider says the email is not verified.
						</span>
					</span>
				</label>
				<label class="flex cursor-pointer items-start gap-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5">
					<input
						type="checkbox"
						bind:checked={fields.provisioning}
						disabled={savingOidc}
						class="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
					/>
					<span class="flex flex-col gap-0.5">
						<span class="text-sm font-medium text-[var(--color-ink)]">Create users on first sign-in</span>
						<span class="text-xs leading-normal text-[var(--color-ink-dim)]">
							A person who matches no user gets one, named by the identity claim. New users start as Members with local runners off. Limit who gets an account with allowed groups or domains.
						</span>
					</span>
				</label>
			</div>

			<!-- Group mapping -->
			<div class="flex flex-col gap-3 p-5">
				<div class="flex flex-col gap-1">
					<h3 id="access-rules" class="scroll-mt-20 text-sm font-semibold text-[var(--color-ink)]">Access rules</h3>
					<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-dim)]">
						Applied at every sign-in. Leave a list empty to keep that field manual. A filled admin
						or local-runner list sets the field for everyone who signs in and locks it on the
						Users list.
					</p>
				</div>
				<div class="grid grid-cols-1 items-start gap-3 sm:grid-cols-2">
					{#each [
						{ label: 'Groups claim', hint: 'Literal name first, then a dotted path such as realm_access.roles.', placeholder: 'groups', lines: false, get: () => fields.groupsClaim, set: (v: string) => (fields.groupsClaim = v) },
						{ label: 'Allowed groups', hint: 'One per line; anyone in none of them is refused.', placeholder: 'staff', lines: true, get: () => fields.allowedGroups, set: (v: string) => (fields.allowedGroups = v) },
						{ label: 'Admin groups', hint: 'One per line; Admin when in one, else Member.', placeholder: 'mcp-admins', lines: true, get: () => fields.adminGroups, set: (v: string) => (fields.adminGroups = v) },
						{ label: 'Local runner groups', hint: 'One per line; grants the local-runner permission.', placeholder: 'mcp-builders', lines: true, get: () => fields.localRunnerGroups, set: (v: string) => (fields.localRunnerGroups = v) },
						{ label: 'Allowed email domains', hint: "One per line; a verified email's domain or Google's hd must be listed.", placeholder: 'example.com', lines: true, get: () => fields.allowedDomains, set: (v: string) => (fields.allowedDomains = v) }
					] as field (field.label)}
						<label class="flex min-w-0 flex-col gap-1.5 text-xs font-medium text-[var(--color-ink-muted)]">
							{field.label}
							{#if field.lines}
								<textarea
									rows="3"
									bind:value={field.get, field.set}
									disabled={savingOidc}
									placeholder={field.placeholder}
									class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)] font-mono "
								></textarea>
							{:else}
								<input
									type="text"
									bind:value={field.get, field.set}
									disabled={savingOidc}
									placeholder={field.placeholder}
									class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-xs text-[var(--color-ink)] outline-hidden transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)] font-mono "
								/>
							{/if}
							<span class="font-normal leading-normal text-[var(--color-ink-dim)]">{field.hint}</span>
						</label>
					{/each}
				</div>
			</div>

			<!-- Save: pinned to the bottom of the viewport while the form is on screen. -->
			<div
				class="sticky bottom-0 flex flex-wrap items-center justify-end gap-3 rounded-b-[var(--radius-card)] bg-[color-mix(in_oklab,var(--color-surface)_92%,transparent)] px-5 py-3 backdrop-blur-md"
			>
				{#if dirty}
					<p role="status" class="mr-auto text-sm font-medium text-ink">Unsaved changes</p>
					<button type="button" disabled={savingOidc} onclick={discard}
						class="rounded-lg border border-line px-3 py-2 text-sm">Discard</button>
				{/if}
				<button
					type="submit"
					disabled={savingOidc}
					aria-busy={savingOidc}
					class="inline-flex items-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-wait disabled:opacity-50"
				>
					{savingOidc ? 'Saving…' : 'Save SSO settings'}
				</button>
			</div>
		</form>
		<div class="flex flex-col gap-4 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
			<div class="flex flex-col gap-1">
				<h3 id="scim" class="scroll-mt-20 text-sm font-semibold text-[var(--color-ink)]">SCIM provisioning</h3>
				<p class="max-w-prose text-xs leading-relaxed text-[var(--color-ink-dim)]">
					Let the identity provider create, update and deactivate users. Give its SCIM client
					this URL and a SCIM token as the Bearer secret. The token opens SCIM and nothing else.
					Deactivating a user ends their sessions and revokes their tokens; their servers keep
					running.
				</p>
			</div>
			<div class="flex flex-col gap-1.5">
				<span class="text-xs font-medium text-[var(--color-ink-muted)]">SCIM base URL</span>
				<div class="flex items-center gap-2">
					<code
						class="min-w-0 flex-1 truncate rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)]"
						title={settings.scim_base_url}>{settings.scim_base_url}</code
					>
					<CopyButton value={settings.scim_base_url} label="Copy SCIM base URL" text="Copy" />
				</div>
			</div>
			{#if scimToken}
				<div class="flex flex-col gap-1.5">
					<span class="text-xs font-medium text-[var(--color-ink-muted)]">
						SCIM token <span class="font-normal text-[var(--color-ink-dim)]">(copy it now, it won't be shown again)</span>
					</span>
					<div class="flex items-center gap-2">
						<code
							class="min-w-0 flex-1 truncate rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-xs text-[var(--color-ink)]"
							>{scimToken}</code
						>
						<CopyButton value={scimToken} label="Copy SCIM token" text="Copy" />
						<button
							type="button"
							onclick={() => (scimToken = null)}
							class="rounded-lg border border-[var(--color-line)] px-3 py-2 text-xs text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
						>
							Done
						</button>
					</div>
				</div>
			{/if}
			<div class="flex justify-end">
				<button
					type="button"
					onclick={handleCreateScimToken}
					disabled={mintingScim}
					aria-busy={mintingScim}
					class="inline-flex items-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-wait disabled:opacity-50"
				>
					{mintingScim ? 'Creating…' : 'Create SCIM token'}
				</button>
			</div>
		</div>
	{/if}
</AccessPanel>
