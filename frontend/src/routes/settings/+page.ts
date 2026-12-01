import { redirect } from '@sveltejs/kit';
import type { PageLoad } from './$types';

export const load: PageLoad = ({ url }) => {
	if (url.searchParams.get('tab') !== 'groups') return;

	const params = new URLSearchParams(url.searchParams);
	params.delete('tab');
	const query = params.toString();
	redirect(307, `/groups${query ? `?${query}` : ''}${url.hash}`);
};
