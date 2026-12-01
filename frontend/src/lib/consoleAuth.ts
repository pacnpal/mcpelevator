import { getContext, setContext } from 'svelte';
import type { AuthUser } from './types';

// Scope the live principal to this shell; child routes can gate privileged
// controls before mounting them, including while the first auth read is pending.
const key = Symbol('console user');
type ReadUser = () => AuthUser | null;
export const setConsoleUser = (read: ReadUser) => setContext(key, read);
export const getConsoleUser = () => getContext<ReadUser | undefined>(key);
