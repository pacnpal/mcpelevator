export type Link = { label: string; href: string; admin?: boolean; settings?: Record<string, string[]> };
export const groupsHref = '/groups';
const sections: { label: string; items: Link[] }[] = [
	{ label: 'Workloads', items: [
		{ label: 'Servers', href: '/' },
		{ label: 'Groups', href: groupsHref, admin: true },
		{ label: 'Catalog', href: '/catalog' }
	] },
	{ label: 'Access', items: [
		{ label: 'Tokens', href: '/tokens' },
		{ label: 'Users', href: '/users', admin: true },
		{ label: 'Single sign-on', href: '/sso', admin: true, settings: {
			enable: ['Enable single sign-on'],
			register: ['Register at the provider'],
			provider: ['Provider', 'Discovery URL or issuer', 'Client id', 'Client secret', 'Extra scopes', 'Allowed tenants'],
			'sign-in': ['Identity claim', 'Button label', 'Longest session', 'Require a verified email', 'Create users on first sign-in'],
			'access-rules': ['Groups claim', 'Allowed groups', 'Admin groups', 'Local runner groups', 'Allowed email domains'],
			scim: ['SCIM provisioning']
		} }
	] },
	{ label: 'Observability', items: [
		{ label: 'Usage', href: '/usage' },
		{ label: 'Activity', href: '/activity' }
	] },
	{ label: 'Instance', items: [
		{ label: 'Network', href: '/instance/network', admin: true, settings: {
			'public-base-url': ['Public base URL'],
			'bind-mode': ['Bind mode'],
			'local-network': ['Allow access from devices on your local network'],
			'control-plane-auth': ['Control-plane auth'],
			'allowed-hosts': ['Allowed hosts']
		} },
		{ label: 'Server auth', href: '/instance/server-auth', admin: true, settings: {
			'default-auth': ['Default auth'],
			'oauth-resource-server': ['OAuth resource server', 'Discovery URL or issuer', 'Allowed identities', 'Advertised scopes',
				'Also accept local bearer tokens', 'Members reach only their own servers'],
			audience: ['Audience'],
			'upstream-oauth': ['Upstream OAuth client identity']
		} },
		{ label: 'Runtime', href: '/instance/runtime', admin: true, settings: {
			'docker-runner': ['Enable the Docker runner'],
			'control-mcp': ['Serve the control plane as an MCP server (mcpelevator)'],
			'idle-shutdown': ['Idle shutdown'],
			'usage-retention': ['Usage retention']
		} },
		{ label: 'Plugins', href: '/instance/plugins', admin: true, settings: {
			plugins: ['Find plugins', 'Browse registries', 'Install from GitHub', 'Add registry']
		} }
	] }
];
export const navigationSections = (admin: boolean) => sections.map(section => ({
	label: section.label, items: section.items.filter(link => admin || !link.admin)
})).filter(section => section.items.length);
export const reference = [{ label: 'Help', href: '/help' }, { label: 'About', href: '/about' }];
