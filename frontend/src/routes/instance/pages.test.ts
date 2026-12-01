// @vitest-environment jsdom
// @vitest-environment-options {"url":"http://192.168.1.24:8080/"}
import { mount, tick, unmount } from 'svelte';
import { beforeNavigate } from '$app/navigation';
import { afterEach, expect, it, vi } from 'vitest';
import Runtime from './runtime/+page.svelte';
import Network from './network/+page.svelte';
import ServerAuth from './server-auth/+page.svelte';

type BeforeNavigate = Parameters<Parameters<typeof beforeNavigate>[0]>[0];

const settings = {
	bind_mode: 'local', allowed_hosts: ['console.test'], allow_private_lan: false, public_base_url: '',
	control_plane_auth: 'auto', default_auth_provider: 'none',
	oauth_config_url: '', oauth_audience: '', oauth_allowed_subjects: [], oauth_scopes: [],
	oauth_accept_bearer: false, oauth_member_access: 'additive', upstream_oauth_client_mode: 'auto',
	docker_runner: false, control_mcp: false, idle_timeout_s: 30, usage_retention_days: 30
};
let component: Record<string, unknown> | undefined;
const target = document.createElement('div');
document.body.append(target);
vi.mock('$app/navigation', () => ({ beforeNavigate: vi.fn(), goto: vi.fn() }));

function fixture(options: { settings?: object; servers?: object[]; authenticated?: boolean; role?: string; rejectFirst?: boolean } = {}) {
	const patches: Record<string, unknown>[] = [];
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ authenticated: options.authenticated ?? true, user: { role: options.role ?? 'admin' } });
		if (url === '/api/servers') return Response.json(options.servers ?? []);
		if (url === '/api/settings' || (url === '/api/settings/public-url/check' && init.method === 'POST')) {
			if (init?.method === 'PATCH') {
				patches.push(JSON.parse(String(init.body)));
				if (options.rejectFirst && patches.length === 1) return Response.json({detail: 'Settings conflict'}, {status: 409});
			}
			return Response.json(Object.assign({}, settings, options.settings, ...patches));
		}
		throw Error('Unexpected request ' + url);
	});
	return patches;
}

function button(label: string) {
	return [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === label);
}

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	vi.clearAllMocks();
});

it('saves and clears the public URL through Network and explains the observed check', async () => {
	const patches = fixture({ settings: { public_url_check: { url: 'https://gateway.example/office', status: 'reachable',
		reason: 'This gateway reached its own health endpoint over HTTPS.', checked_at: '2026-12-01T10:00:00Z' } } });
	component = mount(Network, { target });
	const input = await vi.waitFor(() => {
		const field = target.querySelector<HTMLInputElement>('#public-base-url');
		expect(field).toBeTruthy(); return field!;
	});
	input.value = 'https://gateway.example/office'; input.dispatchEvent(new Event('input', { bubbles: true }));
	await tick(); button('Save changes')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('This gateway reached its own health endpoint'));
	expect(patches).toEqual([{ public_base_url: 'https://gateway.example/office' }]);
	input.value = ''; input.dispatchEvent(new Event('input', { bubbles: true }));
	await tick(); button('Save changes')!.click();
	await vi.waitFor(() => expect(patches[1]).toEqual({ public_base_url: '' }));
});

it('checks the currently saved URL after another admin changes it', async () => {
	const stored = { public_base_url: 'https://first.example' };
	const writes = fixture({ settings: stored });
	component = mount(Network, { target });
	const input = () => target.querySelector<HTMLInputElement>('#public-base-url')?.value;
	await vi.waitFor(() => expect(input()).toBe(stored.public_base_url));
	stored.public_base_url = 'https://second.example';
	button('Check again')!.click();
	await vi.waitFor(() => expect(input()).toBe('https://second.example'));
	expect(writes).toEqual([]);
});

it('saves binary and numeric runtime changes together only after Save', async () => {
	const patches = fixture();
	component = mount(Runtime, { target });
	const control = await vi.waitFor(() => {
		const toggle = target.querySelector<HTMLButtonElement>('[role=switch][aria-label="Serve the control plane as an MCP server"]');
		expect(toggle).toBeTruthy();
		return toggle!;
	});
	expect(button('Save changes')).toBeUndefined();
	control.click();
	const idle = target.querySelector<HTMLInputElement>('[aria-label="Default idle shutdown in seconds"]')!;
	idle.value = '600';
	idle.dispatchEvent(new Event('input', { bubbles: true }));
	await tick();
	expect(patches).toEqual([]);
	button('Save changes')!.click();
	await vi.waitFor(() => expect(patches).toEqual([{ control_mcp: true, idle_timeout_s: 600 }]));
	await vi.waitFor(() => expect(button('Save changes')).toBeUndefined());
});

it('keeps Docker disabled on the host when its root-equivalent confirmation is cancelled', async () => {
	const patches = fixture();
	const consent = vi.spyOn(window, 'confirm').mockReturnValue(false);
	component = mount(Runtime, { target });
	await vi.waitFor(() => expect(target.querySelector('[aria-label="Enable the Docker runner"]')).toBeTruthy());
	target.querySelector<HTMLButtonElement>('[aria-label="Enable the Docker runner"]')!.click();
	await tick();
	button('Save changes')!.click();
	await tick();
	expect(consent).toHaveBeenCalledWith(expect.stringContaining('root-equivalent'));
	expect(patches).toEqual([]);
	expect(button('Discard')).toBeTruthy();
	consent.mockReturnValue(true);
	button('Save changes')!.click();
	await vi.waitFor(() => expect(patches).toEqual([{ docker_runner: true }]));
});

it('previews which enabled endpoints will accept requests without authentication before exposing them', async () => {
	const patches = fixture({ servers: [
		{ name: 'Public notes', enabled: true, auth: 'none', no_auth_when_exposed: true, transports: { mcp_http: false } },
		{ name: 'Personal mail', enabled: true, auth: 'none', no_auth_when_exposed: false, transports: { mcp_http: true } },
		{ name: 'Protected payroll', enabled: true, auth: 'bearer', transports: { mcp_http: true } },
		{ name: 'Disabled example', enabled: false, auth: 'none', transports: { mcp_http: true } }
	] });
	component = mount(Network, { target });
	await vi.waitFor(() => expect(target.querySelector('input[value="expose"]')).toBeTruthy());
	target.querySelector<HTMLInputElement>('input[value="expose"]')!.click();
	await tick();
	const preview = target.querySelector('[aria-label="Exposure preview"]')!;
	expect(preview.textContent).toContain('Public notes');
	expect(preview.textContent).not.toContain('Personal mail');
	expect(preview.textContent).not.toContain('Protected payroll');
	expect(preview.textContent).not.toContain('Disabled example');
	expect(patches).toEqual([]);
	button('Discard')!.click();
	await tick();
	expect(target.querySelector('[aria-label="Exposure preview"]')).toBeNull();
	expect(patches).toEqual([]);
});

it('confirms every pending Network lockout before a single write and leaves the draft on cancellation', async () => {
	const patches = fixture({ settings: { bind_mode: 'expose', allowed_hosts: ['192.168.1.24'], allow_private_lan: true } });
	const consent = vi.spyOn(window, 'confirm').mockReturnValue(false);
	component = mount(Network, { target });
	await vi.waitFor(() => expect(target.querySelector('[aria-label="Remove 192.168.1.24"]')).toBeTruthy());
	target.querySelector<HTMLInputElement>('input[value="local"]')!.click();
	target.querySelector<HTMLButtonElement>('[aria-label="Remove 192.168.1.24"]')!.click();
	target.querySelector<HTMLButtonElement>('[role=switch]')!.click();
	await tick();
	button('Save changes')!.click();
	await tick();
	expect(consent).toHaveBeenCalledOnce();
	const warning = consent.mock.calls[0][0];
	for (const cause of ['Local mode', '192.168.1.24', 'LAN access', 'localhost:8080']) expect(warning).toContain(cause);
	expect(patches).toEqual([]);
	consent.mockReturnValue(true);
	button('Save changes')!.click();
	await vi.waitFor(() => expect(patches).toEqual([{ bind_mode: 'local', allowed_hosts: [], allow_private_lan: false }]));
});

it('retains the complete Server auth draft on rejection and retries the same settings patch', async () => {
	const patches = fixture({ rejectFirst: true });
	component = mount(ServerAuth, { target });
	await vi.waitFor(() => expect(target.querySelector('input[value="bearer"]')).toBeTruthy());
	target.querySelector<HTMLInputElement>('input[value="bearer"]')!.click();
	const audience = target.querySelector<HTMLInputElement>('#audience')!;
	audience.value = 'production';
	audience.dispatchEvent(new Event('input', { bubbles: true }));
	await tick();
	expect(patches).toEqual([]);
	button('Save changes')!.click();
	await vi.waitFor(() => expect(target.querySelector('[role="alert"]')?.textContent).toContain('Settings conflict'));
	expect(audience.value).toBe('production');
	button('Save changes')!.click();
	await vi.waitFor(() => expect(patches).toEqual(Array(2).fill({ default_auth_provider: 'bearer', oauth_audience: 'production' })));
	await vi.waitFor(() => expect(button('Save changes')).toBeUndefined());
});

it('asks before in-app navigation or unloading a dirty page and stops asking after discard', async () => {
	fixture();
	component = mount(Runtime, { target });
	await vi.waitFor(() => expect(target.querySelector('[aria-label="Enable the Docker runner"]')).toBeTruthy());
	const navigate = vi.mocked(beforeNavigate).mock.lastCall?.[0];
	expect(navigate).toBeTypeOf('function');
	const cancel = vi.fn();
	const consent = vi.spyOn(window, 'confirm').mockReturnValue(false);
	const navigation = { shallow: false, from: null, to: null, complete: Promise.resolve(), cancel };
	const link: BeforeNavigate = { ...navigation, type: 'link', event: new PointerEvent('click'), willUnload: false };
	const leave: BeforeNavigate = { ...navigation, type: 'leave', willUnload: true };
	target.querySelector<HTMLButtonElement>('[aria-label="Enable the Docker runner"]')!.click();
	await tick();
	navigate!(link);
	expect(cancel).toHaveBeenCalledOnce();
	consent.mockReturnValue(true);
	navigate!(link);
	expect(cancel).toHaveBeenCalledTimes(1);
	navigate!(leave);
	expect(cancel).toHaveBeenCalledTimes(2);
	expect(consent).toHaveBeenCalledTimes(2);
	button('Discard')!.click();
	await tick();
	navigate!(leave);
	expect(cancel).toHaveBeenCalledTimes(2);
});

it('does not load settings or server inventory for a member opening an instance URL directly', async () => {
	const requests: string[] = [];
	vi.stubGlobal('fetch', async (url: string) => {
		requests.push(url);
		return Response.json({ authenticated: true, user: { role: 'member' } });
	});
	component = mount(Network, { target });
	await vi.waitFor(() => expect(target.querySelector('[role="alert"]')?.textContent).toContain('Only an admin'));
	expect(requests).toEqual(['/api/auth/status']);
	expect(target.querySelector('form')).toBeNull();
});

it('keeps Expose, LAN access and Always gated until this browser has a usable credential', async () => {
	fixture({ authenticated: false });
	component = mount(Network, { target });
	await vi.waitFor(() => expect(target.querySelector('input[value="expose"]')).toBeTruthy());
	for (const selector of ['input[value="expose"]','input[value="always"]','[role="switch"]'])
		expect(target.querySelector<HTMLButtonElement>(selector)?.disabled).toBe(true);
	expect(button('Save changes')).toBeUndefined();
});

it('includes a typed hostname in the page draft so Discard and Save handle it', async () => {
	const patches = fixture();
	component = mount(Network, { target });
	await vi.waitFor(() => expect(target.querySelector('#new-host')).toBeTruthy());
	const host = target.querySelector<HTMLInputElement>('#new-host')!;
	const enter = async () => {
		host.value = 'https://second.example.test:8080/';
		host.dispatchEvent(new Event('input', { bubbles: true }));
		await tick();
	};
	await enter();
	expect(button('Discard')).toBeTruthy();
	button('Discard')!.click();
	await tick();
	expect(host.value).toBe('');
	await enter();
	button('Save changes')!.click();
	await vi.waitFor(() => expect(patches).toEqual([{ allowed_hosts: ['console.test', 'second.example.test'] }]));
});

it('preserves the whole draft when a duration is outside the supported integer range', async () => {
	const patches = fixture();
	component = mount(Runtime, { target });
	const idle = await vi.waitFor(() => {
		const input = target.querySelector<HTMLInputElement>('#idle');
		expect(input).toBeTruthy();
		return input!;
	});
	idle.value = '9007199254740993';
	idle.dispatchEvent(new Event('input', { bubbles: true }));
	target.querySelector<HTMLButtonElement>('[aria-label="Serve the control plane as an MCP server"]')!.click();
	await tick();
	button('Save changes')!.click();
	await vi.waitFor(() => expect(target.querySelector('[role="alert"]')?.textContent).toContain('Idle shutdown'));
	expect(patches).toEqual([]);
	expect(idle.value).toBe('9007199254740993');
});
