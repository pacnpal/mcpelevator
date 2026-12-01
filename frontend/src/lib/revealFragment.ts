// The router can finish its fragment scroll before an API-backed heading mounts.
export function revealFragment(node: HTMLElement) {
	const hash = window.location.hash.slice(1);
	if (!hash) return;
	let fragment: string;
	try { fragment = decodeURIComponent(hash); } catch { return; }
	if (node.id === fragment) node.scrollIntoView({ block: 'center' });
}
