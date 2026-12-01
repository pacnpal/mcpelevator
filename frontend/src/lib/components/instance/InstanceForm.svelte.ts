import { errorMessage, getAuthStatus, getSettings, listServers, updateSettings } from '#lib/api.js';
import type { ServerSummary, SettingsInfo } from '#lib/types.js';

export class InstanceForm<Draft extends object> {
	settings = $state.raw<SettingsInfo | null>(null);
	draft = $state<Draft | null>(null);
	servers = $state.raw<ServerSummary[]>([]);
	authenticated = $state(false);
	denied = $state(false);
	saving = $state(false);
	error = $state('');
	saved = $state(false);
	private baseline = $state('');
	dirty = $derived(this.draft !== null && JSON.stringify(this.draft) !== this.baseline);

	constructor(
		private project: (settings: SettingsInfo) => Draft,
		private encode: (draft: Draft) => Partial<SettingsInfo>,
		private needsServers = false
	) {}

	async load() {
		this.error = '';
		try {
			const auth = await getAuthStatus();
			this.authenticated = auth.authenticated;
			this.denied = auth.user?.role !== 'admin' || (auth.enforced && !auth.authenticated);
			if (this.denied) return;
			const [settings, servers] = await Promise.all([
				getSettings(), this.needsServers ? listServers() : Promise.resolve([])
			]);
			this.servers = servers;
			this.settings = settings;
			this.discard();
		} catch (error) {
			this.error = errorMessage(error);
		}
	}

	discard() {
		if (!this.settings) return;
		this.draft = this.project(this.settings);
		this.baseline = JSON.stringify(this.draft);
		this.error = '';
		this.saved = false;
	}

	async save(warning = '') {
		if (!this.draft || !this.settings || !this.dirty || this.saving) return;
		if (warning && !window.confirm(warning)) return;
		this.saving = true;
		this.error = '';
		try {
			const values = this.encode(this.draft);
			const patch = Object.fromEntries(Object.entries(values).filter(([key, value]) =>
				JSON.stringify(value) !== JSON.stringify(this.settings![key as keyof SettingsInfo])
			));
			if (Object.keys(patch).length) this.settings = await updateSettings(patch);
			this.discard();
			this.saved = true;
		} catch (error) {
			this.error = errorMessage(error);
		} finally {
			this.saving = false;
		}
	}
}
