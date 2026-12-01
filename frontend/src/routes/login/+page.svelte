<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { errorMessage, getAuthStatus } from '#lib/api.js';
	import { clearToken, setToken, startSsoSignIn } from '#lib/auth.js';
	import type { AuthStatus } from '#lib/types.js';

	// Everything below is derived from the current URL: SvelteKit reuses this component
	// when only the query changes.
	const params = $derived(page.url.searchParams);

	// The identity claim a missing_claim failure names: one of the setting's values only.
	const claimName = $derived.by(() => {
		const claim = params.get('claim') ?? '';
		return ['email', 'preferred_username', 'sub'].includes(claim) ? claim : 'identity';
	});

	// One plain sentence per reason code the SSO callback sends back (app.auth.oidc).
	const SSO_ERRORS: Record<string, string> = $derived({
		provider_denied: 'The identity provider did not let you sign in. Try again, or ask your admin.',
		provider_unavailable: 'The identity provider could not be reached. Try again in a moment.',
		provider_rejected:
			"The identity provider's answer could not be verified, or it refused the request. Ask your admin to check the SSO settings.",
		no_match: 'No user here matches your identity provider account. Ask an admin to add you.',
		ambiguous_match:
			'More than one user here matches your identity provider account. Ask an admin to sort it out.',
		missing_claim: `Your identity provider did not send the ${claimName} claim this instance matches users on. Ask your admin to set the identity claim to preferred_username, or to have the provider send ${claimName}.`,
		tenant_not_allowed:
			'Your organization (Microsoft Entra tenant) is not allowed to sign in here. Ask your admin to add it.',
		unverified_email:
			'Your identity provider says your email address is not verified. Verify it at the provider, or ask your admin to match users by preferred_username or to turn off the verified email requirement.',
		identity_conflict:
			'The user that matches your account here is already linked to a different identity provider account. Ask an admin to unlink it, then sign in again.',
		identity_blocked:
			'An admin blocked your identity provider account from signing in as the user that matches it here. Ask an admin.',
		not_allowed:
			'Your identity provider account is not in a group allowed to sign in here. Ask your admin to add you to one.',
		groups_overage:
			'Your identity provider left your groups out of the sign-in because there are too many of them, so they could not be checked. Ask your admin to limit the groups sent to this app.',
		domain_not_allowed:
			'Your email domain is not allowed to sign in here, or your email is not verified. Ask your admin.',
		last_admin_demoted:
			'Your identity provider no longer puts you in an admin group, and this is the last admin account. Another admin login or MCPE_ADMIN_TOKEN must exist before this account can sign in through SSO.',
		deactivated:
			'Your account here is deactivated, so it cannot sign in even though your identity provider let you in. Ask an admin to reactivate it.',
		expired: 'That sign-in took too long or was already used. Start it again.',
		sso_disabled: 'SSO sign-in is turned off on this instance.'
	});

	// A same-origin path only, as the backend checks it too.
	const next = $derived.by(() => {
		const raw = params.get('next') ?? '/';
		return raw.startsWith('/') && !raw.startsWith('//') && !raw.startsWith('/\\') ? raw : '/';
	});
	const ssoError = $derived(
		params.get('sso') === 'error'
			? (SSO_ERRORS[params.get('reason') ?? ''] ?? 'SSO sign-in failed.')
			: null
	);

	let authStatus = $state<AuthStatus | null>(null);
	const sso = $derived(authStatus?.sso);
	$effect(() => {
		getAuthStatus()
			.then((status) => (authStatus = status))
			.catch(() => {
				// best effort: the token form works without it
			});
	});

	let token = $state('');
	let busy = $state(false);
	let error = $state<string | null>(null);

	const valid = $derived(token.trim().length > 0);

	async function submit(e: SubmitEvent) {
		e.preventDefault();
		if (busy || !valid) return;
		busy = true;
		error = null;
		// Store it, then ask the backend whether it's a valid control token. Clear it
		// again if not, so a bad value doesn't linger and 401 every later request.
		setToken(token.trim());
		try {
			const status = await getAuthStatus();
			if (status.authenticated) {
				await goto(next);
			} else {
				clearToken();
				error = 'That token was not accepted. Check the value and try again.';
			}
		} catch (err) {
			clearToken();
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<svelte:head>
	<title>Sign in · mcpelevator</title>
</svelte:head>

<section class="mx-auto flex w-full max-w-md flex-col gap-6 py-8">
	<div class="flex flex-col gap-2">
		<h1 class="text-2xl font-semibold tracking-tight text-[var(--color-ink)]">Sign in</h1>
		{#if authStatus}
			<p class="text-sm text-[var(--color-ink-muted)]">
				{authStatus.enforced
					? 'Sign in to access the control plane.'
					: 'You can access the control plane without signing in.'}
			</p>
		{/if}
	</div>

	{#if ssoError}
		<p class="text-sm" role="alert" style="color: var(--color-state-failed);">{ssoError}</p>
	{/if}

	{#if sso?.enabled}
		<button
			type="button"
			onclick={() => startSsoSignIn(next)}
			class="inline-flex items-center justify-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)]"
		>
			Sign in with {sso.label}
		</button>
	{/if}

	<form
		onsubmit={submit}
		class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5"
	>
		<label for="login-token" class="text-xs font-medium text-[var(--color-ink-muted)]">
			Login token
		</label>
		<input
			id="login-token"
			type="password"
			bind:value={token}
			autocomplete="off"
			spellcheck="false"
			placeholder="mcpe_…"
			class="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 font-mono text-sm text-[var(--color-ink)] outline-none transition placeholder:text-[var(--color-ink-dim)] focus:border-[var(--color-line-strong)]"
		/>
		{#if error}
			<p class="text-xs" style="color: var(--color-state-failed);">{error}</p>
		{/if}
		<button
			type="submit"
			disabled={!valid || busy}
			aria-busy={busy}
			class="inline-flex items-center justify-center gap-2 rounded-lg bg-[var(--color-accent)] px-4 py-2 text-sm font-semibold text-[var(--color-accent-ink)] transition active:translate-y-px hover:bg-[var(--color-accent-strong)] disabled:cursor-not-allowed disabled:opacity-50"
		>
			{#if busy}
				<svg class="size-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
					<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
					<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
				</svg>
			{/if}
			Sign in
		</button>
		{#if authStatus?.enforced}
			<details class="text-xs leading-relaxed text-[var(--color-ink-muted)]">
				<summary class="cursor-pointer font-medium">Signing in as the instance administrator?</summary>
				<p class="mt-2">
					If you set <code class="font-mono">MCPE_ADMIN_TOKEN</code>, enter its value.
					Otherwise, use your saved Login token. A generated Login token is printed once
					under <code class="font-mono">control-plane auth is ON</code> in the startup logs.
				</p>
			</details>
		{/if}
	</form>
</section>
