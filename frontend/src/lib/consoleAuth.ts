import { getContext, setContext } from 'svelte';
import type { AuthUser } from './types';
import type { FirstClientProgress } from './firstClient.svelte';

// Expose the live principal so child routes can wait for auth before
// mounting privileged controls.
const key = Symbol('console');
type ConsoleContext = {
	readUser: () => AuthUser | null;
	readControlPlaneEnforced: () => boolean | undefined;
	refreshSummary: () => void;
	firstClient?: FirstClientProgress;
	readonly pendingServerActions?: Set<string>;
};
export const setConsole = (context: ConsoleContext) => setContext(key, context);
export const getConsole = () => getContext<ConsoleContext | undefined>(key);
export const getConsoleUser = () => getConsole()?.readUser;
