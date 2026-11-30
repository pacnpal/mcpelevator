import { mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost/server/shift'), params: { id: 'shift' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const path = '/api/blueprints/servers/shift/dashboard';
const slot = {
	id: 'org.shift/guides', title: 'Published guides', order: 10, binding: 'a'.repeat(64),
	control: { type: 'text', field: 'query', label: 'Filter guide URIs' },
	action: { command: 'org.shift/find-guides', label: 'Find guides' }
};

function renderDetail(command?: (init: RequestInit) => Response) {
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/servers/shift') return Response.json({
			id: 'shift', name: 'Shift handbook', slug: 'shift', state: 'stopped',
			enabled: false, runner: 'publication', command: 'reviewed', args: [], env: {},
			auth: 'bearer', tools: [], tools_count: 0, urls: {}, transports: {}
		});
		if (url === '/api/auth/status') return Response.json({});
		if (url === path) return Response.json([slot]);
		if (url === path + '/commands/org.shift/find-guides' && command) return command(init);
		return new Response(null, { status: 404 });
	});
	const target = document.createElement('div');
	const component = mount(Detail, { target });
	return { target, component };
}

afterEach(() => vi.unstubAllGlobals());

it('renders the contributed text control and action on Server detail', async () => {
	const { target, component } = renderDetail();
	try {
		await vi.waitFor(() => expect(target.textContent).toContain(slot.title));
		const label = [...target.querySelectorAll('label')].find(el => el.textContent?.includes(slot.control.label));
		expect(label?.control).toBeInstanceOf(HTMLInputElement);
		expect([...target.querySelectorAll('button')].some(el => el.textContent?.trim() === slot.action.label)).toBe(true);
	} finally {
		await unmount(component);
	}
});

it('submits the entered filter with the displayed binding and renders returned URIs', async () => {
	const dispatch = vi.fn((_init: RequestInit) => Response.json({ resources: ['runbook://guides/on-call'] }));
	const { target, component } = renderDetail(dispatch);
	try {
		await vi.waitFor(() => expect(target.querySelector('input[name=query]')).toBeTruthy());
		const input = target.querySelector<HTMLInputElement>('input[name=query]')!;
		input.value = 'ON-CALL';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		const button = [...target.querySelectorAll('button')].find(el => el.textContent?.trim() === slot.action.label)!;
		button.click();
		await vi.waitFor(() => expect(dispatch).toHaveBeenCalledOnce());
		const [init] = dispatch.mock.calls[0];
		expect(init.method).toBe('POST');
		expect(JSON.parse(String(init.body))).toEqual({ binding: slot.binding, arguments: { query: 'ON-CALL' } });
		await vi.waitFor(() => expect(target.textContent).toContain('runbook://guides/on-call'));
	} finally {
		await unmount(component);
	}
});
