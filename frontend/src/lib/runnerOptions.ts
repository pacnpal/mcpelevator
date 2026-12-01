import type { Runner } from './types';

// The runners offered in the form. For `docker` the stored shape is the OCI image ref
// (command) + the container's own args; the backend synthesizes the hardened
// `docker run …`. The docker runner is opt-in + root-equivalent — gated below.
export const RUNNERS: { value: Runner; label: string; hint: string }[] = [
	{ value: 'npx', label: 'npx', hint: 'Node package (npm)' },
	{ value: 'uvx', label: 'uvx', hint: 'Python package (uv)' },
	{ value: 'command', label: 'command', hint: 'Any local binary' },
	{ value: 'docker', label: 'docker', hint: 'Docker / OCI image' },
	{ value: 'remote', label: 'remote', hint: 'Remote HTTP/SSE URL' },
	{ value: 'openapi', label: 'openapi', hint: 'REST API from an OpenAPI spec' },
	{ value: 'graphql', label: 'graphql', hint: 'GraphQL API from its schema' }
];

// Runners that execute code on the box (mirrors the backend's policy.LOCAL_RUNNERS);
// a restricted account may only use the rest, which just make HTTP calls.
const LOCAL_RUNNERS: Runner[] = ['npx', 'uvx', 'command', 'docker'];
export const isLocalRunner = (runner: string) => LOCAL_RUNNERS.some(value => value === runner);
