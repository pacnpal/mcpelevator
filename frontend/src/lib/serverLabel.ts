import type { ServerSummary } from './types.js';

/** A server's display label. Names aren't unique (the backend only makes slugs
 * unique), so append the slug to disambiguate when another server shares the
 * name — otherwise a scope choice could point at the wrong server. */
export function serverLabel(server: ServerSummary, servers: ServerSummary[]): string {
	const collides = servers.some((s) => s.id !== server.id && s.name === server.name);
	return collides ? `${server.name} (${server.slug})` : server.name;
}
