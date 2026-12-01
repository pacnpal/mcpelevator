export type Link = { label: string; href: string; admin?: boolean; settings?: string[] };
export const groupsHref = '/settings?tab=groups';
const sections: { label: string; items: Link[] }[] = [
	{ label: 'Workloads', items: [
		{ label: 'Servers', href: '/' },
		{ label: 'Groups', href: groupsHref, admin: true },
		{ label: 'Catalog', href: '/catalog' }
	] },
	{ label: 'Access', items: [
		{ label: 'Tokens', href: '/settings' },
		{ label: 'Users', href: '/settings?tab=users', admin: true },
		{ label: 'Single sign-on', href: '/settings?tab=sso', admin: true, settings: [
				'Provider', 'Discovery URL or issuer', 'Client id',
				'Client secret', 'Extra scopes', 'Allowed tenants',
				'Identity claim', 'Button label', 'Longest session',
				'Require a verified email', 'Create users on first sign-in', 'Groups claim',
				'Allowed groups', 'Admin groups', 'Local runner groups',
				'Allowed email domains', 'SCIM provisioning'
			] }
	] },
	{ label: 'Observability', items: [
		{ label: 'Usage', href: '/usage' },
		{ label: 'Activity', href: '/usage#activity' }
	] },
	{ label: 'Instance', items: [
		{ label: 'Network', href: '/settings?tab=network', admin: true, settings: [
				'Bind mode', 'Local network access', 'Control-plane auth',
				'Allowed hosts'
			] },
		{ label: 'Server auth', href: '/settings?tab=auth', admin: true, settings: [
				'Default auth', 'OAuth resource server', 'Discovery URL or issuer',
				'Audience', 'Allowed identities', 'Advertised scopes',
				'Also accept local bearer tokens', 'Members reach only their own servers', 'Upstream OAuth client identity'
			] },
		{ label: 'Runtime', href: '/settings?tab=runtime', admin: true, settings: [
				'Docker runner', 'mcpelevator MCP server', 'Idle shutdown',
				'Usage retention'
			] },
		{ label: 'Plugins', href: '/settings?tab=plugins', admin: true, settings: [
				'Find plugins', 'Browse registries', 'Install from GitHub',
				'Add registry'
			] }
	] }
];
export const navigationSections = (admin: boolean) => sections.map(section => ({
	label: section.label, items: section.items.filter(link => admin || !link.admin)
})).filter(section => section.items.length);
export const reference = [{ label: 'Help', href: '/settings?tab=help' }, { label: 'About', href: '/settings?tab=about' }];
