import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page as location } from '../../login/fakePage.svelte';
import Detail from './+page.svelte';

vi.mock('$app/state', async () => {
	const { page } = await import('../../login/fakePage.svelte');
	return { page: {
		get url() { return page.url; },
		get params() { return { id: page.url.pathname.split('/').pop() }; }
	} };
});
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('checks a selected group from Server detail and shows its effective exposure', async () => {
    location.url = new URL('http://localhost/server/fixture');
    let idle = false;
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
        if (url === '/api/auth/status') return Response.json({ user: { role: 'admin' } });
        if (url === '/api/groups') return Response.json([{ name: 'team', members: '*', url: '/g/team/mcp' }]);
        if (url === '/api/servers/fixture') return Response.json({
            id: 'fixture', slug: 'fixture', name: 'Fixture', enabled: true, state: 'running',
            runner: 'command', command: 'echo', args: [], env: {}, tools: [], urls: {}, transports: {}
        });
        const requested = new URL(url, 'http://localhost');
        if (requested.pathname === '/api/servers/fixture/diagnostics' && init?.method === 'POST'
            && requested.searchParams.get('group') === 'team'
            && requested.searchParams.get('protocol_revision') === '2025-11-25') {
            return Response.json({
                route: '/g/team/mcp', checked_at: '2026-11-29T12:00:00Z', probe_location: 'gateway',
                caller_role: 'admin', route_credential: 'anonymous', protocol_revision: '2025-11-25',
                can_wake: idle,
                stages: idle ? [{ stage: 'activation', status: 'skipped', reason: 'server_idle',
                    evidence: 'Observed Server state: idle.', elapsed_ms: 0 }] : [{ stage: 'discovery', status: 'pass', elapsed_ms: 1, reason: 'tools_listed',
                    evidence: '1 tool from fixture on the first group page.' }]
            });
        }
        return new Response('', { status: 503 });
    });
    const target = document.createElement('div');
    const component = mount(Detail, { target });
    try {
        const select = async (label: string, value: string) => {
            const field = await vi.waitFor(() => {
                const el = target.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`);
                expect(el).toBeTruthy();
                expect([...el!.options].some(o => o.value === value)).toBe(true);
                return el!;
            });
            field.value = value;
            field.dispatchEvent(new Event('change', { bubbles: true }));
        };
        await select('Connection route', 'team');
        await select('MCP revision', '2025-11-25');
        const button = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Check connection');
        button!.click();
        await vi.waitFor(() => expect(target.textContent).toContain('1 tool from fixture on the first group page.'));
        expect(target.textContent).toContain('/g/team/mcp');

        // Even a Server-level wake hint cannot retry a group check.
        idle = true;
        button!.click();
        await vi.waitFor(() => expect(target.textContent).toContain('server_idle'));
        expect(target.textContent).toContain('/g/team/mcp');
        expect(target.textContent).not.toContain('Wake and recheck');
    } finally {
        await unmount(component);
        vi.unstubAllGlobals();
    }
});
