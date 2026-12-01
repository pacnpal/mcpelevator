// The code and tokens never go into browser storage. This tab keeps only the
// initiating installation and state while the administrator is away at consent.
import { request } from '#lib/api.js';

const pendingKey = 'mcpelevator:plugin-oauth';
export const callbackPath = '/settings/plugin-oauth';

export async function connectAccount(id: string, revision: string, clientId: string, optionalScopes: string[]) {
	const result = await request<{url: string; state: string}>('/settings/plugins/' + id + '/controller/oauth/start', {
		method: 'POST', headers: {'Content-Type': 'application/json'},
		body: JSON.stringify({revision, clientId, optionalScopes})
	});
	const redirect = new URL(result.url).searchParams.get('redirect_uri');
	if (redirect !== window.location.origin + callbackPath) {
		throw new Error('Open the management dashboard at the registered callback origin.');
	}
	sessionStorage.setItem(pendingKey, JSON.stringify({ id, state: result.state }));
	window.location.assign(result.url);
}

export async function finishAccount(fragment: string) {
	const response = new URLSearchParams(fragment.replace(/^#/, ''));
	const stored = sessionStorage.getItem(pendingKey);
	if (!stored) throw new Error('Start authorization from the integration on this browser tab.');
	const {id, state} = JSON.parse(stored);
	if (!state || state !== response.get('state') || !/^[a-z][a-z0-9.-]*\/[a-z][a-z0-9-]*$/.test(id)) {
		throw new Error('This authorization does not match the account connection you started.');
	}
	sessionStorage.removeItem(pendingKey);
	const code = response.get('code');
	if (response.has('error') || !code) throw new Error('Account authorization was declined or cancelled.');
	await request('/settings/plugins/' + id + '/controller/oauth/finish', {
		method: 'POST', headers: {'Content-Type': 'application/json'},
		body: JSON.stringify({state, code, issuer: response.get('iss')})
	});
	return id as string;
}
