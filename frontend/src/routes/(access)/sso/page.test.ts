import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { beforeNavigate } from '$app/navigation';
import Sso from './+page.svelte';

vi.mock('$app/navigation', () => ({ beforeNavigate: vi.fn() }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/sso') } }));

const saved = {
	oidc_enabled: false, oidc_discovery_url: '', oidc_client_id: 'console', oidc_client_secret: '<hidden>',
	oidc_label: 'Company login', oidc_scopes: [], oidc_identity_claim: 'email', oidc_allowed_tenants: [],
	oidc_require_verified_email: true, oidc_provisioning: false, oidc_session_max_age_s: 43200,
	oidc_groups_claim: 'groups', oidc_allowed_groups: [], oidc_admin_groups: [], oidc_local_runner_groups: [],
	oidc_allowed_domains: [], oidc_redirect_uri: 'https://box.example/api/auth/oidc/callback',
	scim_base_url: 'https://box.example/scim/v2'
};
let component: ReturnType<typeof mount>;

async function openSso() {
	vi.stubGlobal('fetch', async () => Response.json(saved));
	component = mount(Sso, { target: document.body });
	await vi.waitFor(() => expect(document.querySelector('form')).toBeTruthy());
}
function field(label: string) {
	return [...document.querySelectorAll('label')].find(item => item.textContent.trim().startsWith(label))!.querySelector('input')!;
}
function edit(input: HTMLInputElement, value: string) {
	input.value = value;
	input.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
}
afterEach(async () => {
	await unmount(component);
	document.body.replaceChildren();
	vi.restoreAllMocks();
	vi.clearAllMocks();
	vi.unstubAllGlobals();
});

it('guards an edited Button label on a route change and browser unload', async () => {
	await openSso();
	const consent = vi.spyOn(window, 'confirm').mockReturnValue(false);
	const cancel = vi.fn();
	const leave = { type: 'leave', willUnload: true, cancel };
	const link = { type: 'link', willUnload: false, to: { url: new URL('http://localhost/activity') }, cancel };
	const navigate = vi.mocked(beforeNavigate).mock.lastCall?.[0] as ((event: typeof link | typeof leave) => void) | undefined;
	const label = field('Button label');
	navigate?.(link);
	expect(consent).not.toHaveBeenCalled();
	edit(label, 'Draft login');
	navigate?.({ ...link, to: { url: new URL('http://localhost/sso#provider') } });
	expect(consent).not.toHaveBeenCalled();
	navigate?.(link);
	expect(cancel).toHaveBeenCalledOnce();
	expect(label.value).toBe('Draft login');
	consent.mockReturnValue(true);
	navigate?.(link);
	expect(cancel).toHaveBeenCalledOnce();
	navigate?.(leave);
	expect(cancel).toHaveBeenCalledTimes(2);
	expect(consent).toHaveBeenCalledTimes(2);
	edit(label, 'Company login');
	navigate?.(leave);
	expect(cancel).toHaveBeenCalledTimes(2);
});

function button(name: string) {
	return [...document.querySelectorAll('button')].find(item => item.textContent.trim() === name);
}

it('discards edited fields and a typed replacement secret without sending a settings patch', async () => {
	await openSso();
	const label = field('Button label');
	const secret = field('Client secret');
	expect(secret.value).toBe('');
	expect(secret.placeholder).toContain('<hidden>');
	expect(button('Discard')).toBeUndefined();
	const fetch = vi.fn();
	vi.stubGlobal('fetch', fetch);
	edit(label, 'Draft login');
	edit(secret, 'fixture-replacement');
	expect(document.body.textContent).toContain('Unsaved changes');
	button('Discard')!.click();
	flushSync();
	expect(label.value).toBe('Company login');
	expect(secret.value).toBe('');
	expect(secret.placeholder).toContain('<hidden>');
	expect(button('Discard')).toBeUndefined();
	expect(fetch).not.toHaveBeenCalled();
});

it('removes the stored secret without saving or discarding an unrelated Button label draft', async () => {
	await openSso();
	const label = field('Button label');
	edit(label, 'Draft login');
	const patches: unknown[] = [];
	vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
		patches.push(JSON.parse(String(init.body)));
		return Response.json({ ...saved, oidc_client_secret: '', oidc_client_id: 'updated elsewhere' });
	});
	button('Remove')!.click();
	await vi.waitFor(() => expect(button('Remove')).toBeUndefined());
	expect(patches).toEqual([{ oidc_client_secret: '' }]);
	expect(label.value).toBe('Draft login');
	expect(field('Client secret').placeholder).toBe('Not set');
	expect(field('Client id').value).toBe('updated elsewhere');
	expect(button('Discard')).toBeTruthy();
	button('Discard')!.click();
	flushSync();
	expect(label.value).toBe('Company login');
	expect(field('Client secret').placeholder).toBe('Not set');
});

it('keeps failed edits for retry and accepts the saved values returned by the provider settings API', async () => {
	await openSso();
	const label = field('Button label');
	const secret = field('Client secret');
	edit(label, '  New login  ');
	edit(secret, 'fixture-new-secret');
	const patches: { oidc_label: string; oidc_client_secret: string }[] = [];
	vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
		patches.push(JSON.parse(String(init.body)));
		return patches.length === 1 ? Response.json({ detail: 'Settings conflict' }, { status: 409 })
			: Response.json({ ...saved, oidc_label: 'New login' });
	});
	button('Save SSO settings')!.click();
	flushSync();
	await vi.waitFor(() => expect(button('Save SSO settings')?.disabled).toBe(false));
	expect(label.value).toBe('  New login  ');
	expect(secret.value).toBe('fixture-new-secret');
	expect(button('Discard')).toBeTruthy();
	button('Save SSO settings')!.click();
	await vi.waitFor(() => expect(button('Discard')).toBeUndefined());
	expect(label.value).toBe('New login');
	expect(secret.value).toBe('');
	expect(secret.placeholder).toContain('<hidden>');
	expect(patches).toHaveLength(2);
	expect(patches[0]).toMatchObject({ oidc_label: 'New login', oidc_client_secret: 'fixture-new-secret' });
	expect(patches[1]).toEqual(patches[0]);
});

it('keeps a stored credential masked when saving only the Button label', async () => {
	await openSso();
	edit(field('Button label'), 'Work login');
	const patches: unknown[] = [];
	vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
		patches.push(JSON.parse(String(init.body)));
		return Response.json({ ...saved, oidc_label: 'Work login' });
	});
	button('Save SSO settings')!.click();
	await vi.waitFor(() => expect(button('Discard')).toBeUndefined());
	expect(patches).toEqual([expect.objectContaining({ oidc_label: 'Work login', oidc_client_secret: '<hidden>' })]);
	expect(field('Client secret').value).toBe('');
});
