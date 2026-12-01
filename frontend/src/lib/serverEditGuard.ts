import { getContext, onDestroy, setContext } from 'svelte';

// Several editors can share a server page (launch configuration and authored content).
type Draft = { leaving: (destination: URL | null) => boolean; discard?: () => void };
const context = Symbol('server edit guards');

export function provideServerDrafts() {
	const drafts = new Set<Draft>();
	setContext(context, drafts);
	return drafts;
}

export function guardServerDraft(draft: Draft) {
	const drafts = getContext<Set<Draft> | undefined>(context);
	drafts?.add(draft);
	onDestroy(() => drafts?.delete(draft));
}
