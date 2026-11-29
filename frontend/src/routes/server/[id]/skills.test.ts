import { mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost/server/lab'), params: { id: 'lab' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const root = 'skill://lab/review/SKILL.md';
const file = 'skill://lab/review/units.txt';
const skill = {
	uri: root, frontmatter: { name: 'review', description: 'Review notebook units' },
	resources: [{ uri: file, digest: 'sha256:example', size: 12 }]
};
const target = document.createElement('div');
let detail: ReturnType<typeof mount>;
const button = (label: string) => [...target.querySelectorAll('button')].find(
	(item) => item.textContent?.includes(label)
);

async function openSkills(contents: { text?: string; blob?: string } = { text: 'Use milligrams' }) {
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({});
		if (url === '/api/servers/lab') return Response.json({
			id: 'lab', name: 'Notebook lab', slug: 'lab', state: 'running', enabled: true,
			command: 'research', runner: 'command', args: [], env: {}, auth: 'none',
			tools: [], tools_count: 0, urls: {}, transports: {}
		});
		const path = '/api/servers/lab/library/skills';
		if (url === path) return Response.json({ skills: [skill], protocol: '2026-07-28' });
		if (url === path + '/inspect' && JSON.parse(String(init?.body)).uri === root)
			return Response.json({ skill, revision: 'reviewed' });
		if (url === path + '/inspect' && JSON.parse(String(init?.body)).uri.includes('unlisted'))
			return Response.json({ skill: { ...skill, frontmatter: { name: 'notes', description: 'Unlisted lab notes' } }, revision: null });
		if (url === path + '/approve' && JSON.parse(String(init?.body)).revision === 'reviewed')
			return Response.json({ approved: true });
		if (url === path + '/load') return Response.json({ text: 'Reviewed instructions' });
		if (url === path + '/read' && JSON.parse(String(init?.body)).revision === 'reviewed')
			return Response.json({ uri: file, ...contents });
		return new Response(null, { status: 404 });
	});
	document.body.append(target);
	detail = mount(Detail, { target });
	await vi.waitFor(() => expect(button('Skills')).toBeDefined());
	button('Skills')!.click();
	await vi.waitFor(() => expect(button(root)).toBeDefined());
	button(root)!.click();
}

afterEach(async () => {
	if (detail) await unmount(detail);
	target.remove();
	vi.unstubAllGlobals();
});

it('inspects the live skill manifest from Server detail', async () => {
	await openSkills();
	await vi.waitFor(() => expect(target.textContent).toContain('sha256:example'));
	expect(target.textContent).toContain('Review notebook units');
	expect(target.textContent).toContain('2026-07-28');
	expect(button(file)).toBeDefined();
});

it('previews a selected file before granting approval', async () => {
	await openSkills();
	await vi.waitFor(() => expect(button(file)).toBeDefined());
	button(file)!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('Use milligrams'));
});

it('loads instructions after explicit content approval', async () => {
	await openSkills();
	await vi.waitFor(() => expect(button('Approve and load')).toBeDefined());
	button('Approve and load')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('Reviewed instructions'));
});

it('can inspect a root URI supplied outside the catalog', async () => {
	await openSkills();
	const input = target.querySelector<HTMLInputElement>('input[aria-label="Skill root URI"]');
	expect(input).toBeTruthy();
	input!.value = 'skill://lab/unlisted/SKILL.md';
	input!.dispatchEvent(new Event('input', { bubbles: true }));
	await vi.waitFor(() => expect(button('Inspect URI')!.disabled).toBe(false));
	button('Inspect URI')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('Unlisted lab notes'));
});

it('shows whole UTF-8 characters when a blob preview ends mid-character', async () => {
	const blob = btoa('\xc3\xa9'.repeat(30_000));
	await openSkills({ blob });
	await vi.waitFor(() => expect(button(file)).toBeDefined());
	button(file)!.click();
	await vi.waitFor(() => expect(target.querySelector('pre')).toBeTruthy());
	const preview = target.querySelector('pre')!.textContent ?? '';
	expect([...new Set(preview)]).toEqual(['é']);
	expect(preview).toHaveLength(25_000);
});
