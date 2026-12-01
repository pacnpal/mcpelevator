import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { page } from './fakePage.svelte';
import LoginPage from './+page.svelte';

const auth = vi.hoisted(() => ({ startSsoSignIn: vi.fn() }));

vi.mock('$app/state', async () => ({ page: (await import('./fakePage.svelte')).page }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('#lib/auth.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/auth.js')>()),
	startSsoSignIn: auth.startSsoSignIn
}));

let dispose: (() => void) | undefined;
const signedOut = {
	enforced: true,
	authenticated: false,
	user: null,
	sso: { enabled: true, label: 'Acme ID' },
	csrf: null
};

function mountLogin() {
	const target = document.body.appendChild(document.createElement('div'));
	const component = mount(LoginPage, { target });
	dispose = () => void unmount(component);
	return target;
}

beforeEach(() => {
	page.url = new URL('http://localhost/login');
	vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(signedOut)));
});
afterEach(() => {
	dispose?.();
	dispose = undefined;
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
});

describe('login page', () => {
	it('says sign-in is optional when control-plane enforcement is off', async () => {
		vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({
			...signedOut, enforced: false, user: { id: null, name: 'local operator', role: 'admin' }
		})));
		const target = mountLogin();
		await vi.waitFor(() => {
			expect(target.textContent).toContain('You can access the control plane without signing in.');
			expect(target.textContent).not.toContain('Control-plane access is protected.');
		});
	});
	it('uses Login token wording for a member', async () => {
		vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({
			...signedOut, authenticated: true,
			user: { id: 'member-1', name: 'Sam', role: 'member', local_runners: false, linked: false }
		})));
		const target = mountLogin();
		await vi.waitFor(() => {
			expect(target.textContent).toContain('Sign in to access the control plane.');
			expect(target.querySelector('h1')?.textContent).toBe('Sign in');
			expect(target.querySelector('label')?.textContent?.trim()).toBe('Login token');
		});
	});

	it('lets an instance administrator reveal bootstrap Login token help', async () => {
		const target = mountLogin();
		await vi.waitFor(() => {
			expect(target.querySelector('summary')?.textContent?.trim())
				.toBe('Signing in as the instance administrator?');
		});
		const help = target.querySelector('details')!;
		expect(help.open).toBe(false);
		help.querySelector('summary')!.click();
		expect(help.open).toBe(true);
		expect(help.textContent).toContain('MCPE_ADMIN_TOKEN');
		expect(help.textContent).toContain('control-plane auth is ON');
		expect(help.textContent).toContain('printed once');
	});

	it('follows URL changes without remounting', async () => {
		page.url = new URL('http://localhost/login?next=/a&sso=error&reason=missing_claim&claim=email');
		const target = mountLogin();
		await vi.waitFor(() => expect(target.textContent).toContain('Sign in to access the control plane.'));
		expect(target.querySelector('[role=alert]')?.textContent).toContain('the email claim');

		page.url = new URL('http://localhost/login?next=/b&sso=error&reason=missing_claim&claim=sub');
		flushSync();
		expect(target.querySelector('[role=alert]')?.textContent).toContain('the sub claim');
		target.querySelector<HTMLButtonElement>('button[type=button]')?.click();
		expect(auth.startSsoSignIn).toHaveBeenLastCalledWith('/b');

		page.url = new URL('http://localhost/login?next=/c');
		flushSync();
		expect(target.querySelector('[role=alert]')).toBeNull();
	});
});
