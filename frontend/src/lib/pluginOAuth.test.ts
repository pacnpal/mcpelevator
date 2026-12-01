import { afterEach, expect, it, vi } from 'vitest';
import { finishAccount } from './pluginOAuth';
import { request } from '#lib/api.js';
vi.mock('#lib/api.js', () => ({request: vi.fn()}));

const key = 'mcpelevator:plugin-oauth';
afterEach(() => { sessionStorage.clear(); vi.resetAllMocks(); });
it('redeems the fragment only for the initiating tab and consumes state once', async () => {
	sessionStorage.setItem(key, JSON.stringify({id:'org.example/ingress', state:'local-state'}));
	await expect(finishAccount('#code=code&state=unrelated')).rejects.toThrow('does not match');
	expect(request).not.toHaveBeenCalled();
	await finishAccount('#code=first-code&state=local-state&iss=https%3A%2F%2Fid.example');
	expect(request).toHaveBeenCalledWith('/settings/plugins/org.example/ingress/controller/oauth/finish',
		expect.objectContaining({method:'POST', body:JSON.stringify({state:'local-state',code:'first-code',issuer:'https://id.example'})}));
	await expect(finishAccount('#code=second-code&state=local-state')).rejects.toThrow('Start authorization');
});
it('consumes denial without submitting provider text or a code', async () => {
	sessionStorage.setItem(key, JSON.stringify({id:'org.example/ingress', state:'local-state'}));
	await expect(finishAccount('#error=access_denied&state=local-state')).rejects.toThrow('declined');
	expect(request).not.toHaveBeenCalled();
	expect(sessionStorage.getItem(key)).toBeNull();
});
