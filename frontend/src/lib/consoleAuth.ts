import { getContext, setContext } from 'svelte';
import type { AuthUser } from './types';

// Expose the live principal so child routes can wait for auth before
// mounting privileged controls.
const key = Symbol('console');
type ConsoleContext = {
	readUser: () => AuthUser | null;
	readControlPlaneEnforced: () => boolean | undefined;
	refreshSummary: () => void;
};
export const setConsole = (context: ConsoleContext) => setContext(key, context);
export const getConsole = () => getContext<ConsoleContext | undefined>(key);
export const getConsoleUser = () => getConsole()?.readUser;
