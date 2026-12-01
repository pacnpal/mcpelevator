import type { FirstClientSetup } from './types';

const storageKey = 'mcpelevator.first-client-setup';
type Saved = { serverId?: string; progress?: number; hidden?: boolean };

function restore(): Saved {
	try {
		const value: Saved = JSON.parse(localStorage.getItem(storageKey) ?? '{}');
		return value && typeof value === 'object' ? value : {};
	} catch {
		return {};
	}
}

export class FirstClientProgress {
	private saved = $state<Saved>(restore());
	get setup() { return this.readSetup(); }
	readonly progress = $derived.by(() => {
		if (!this.setup || this.saved.hidden) return undefined;
		if (!this.setup.server_id) return 0;
		if (!this.setup.started) return 1;
		const manual = this.saved.serverId === this.setup.server_id ? this.saved.progress : undefined;
		return manual === 3 || manual === 4 ? manual : 2;
	});

	constructor(private readSetup: () => FirstClientSetup | undefined) {}

	advance(serverId: string, from: number) {
		if (this.setup?.server_id !== serverId || this.progress !== from) return;
		this.save(from === 4 ? { hidden: true } : { serverId, progress: from + 1 });
	}

	hide() { this.save({ hidden: true }); }

	private save(value: Saved) {
		this.saved = value;
		try { localStorage.setItem(storageKey, JSON.stringify(value)); } catch { /* Session only. */ }
	}

	onstorage(event: StorageEvent) {
		if (event.key === storageKey || event.key === null) this.saved = restore();
	}
}
