<script lang="ts">
	import { beforeNavigate } from '$app/navigation';
	import { provideServerDrafts } from '#lib/serverEditGuard.js';

	let { children } = $props();
	const drafts = provideServerDrafts();
	beforeNavigate((navigation) => {
		const dirty = [...drafts].filter(draft => draft.leaving(navigation.to?.url ?? null));
		if (!dirty.length) return;
		if (navigation.type === 'leave' || !window.confirm('Discard your unsaved changes?')) {
			navigation.cancel();
		} else {
			for (const draft of dirty) draft.discard?.();
		}
	});
</script>

{@render children()}
