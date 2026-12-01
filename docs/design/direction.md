# Control plane redesign

The Servers home uses a sectioned admin console. The server page opens with the endpoint, client connection snippets, and token controls together. A first-run activation checklist guides the operator to their first connected server. These are the three directions selected in [issue #451](https://github.com/mcpelevator/mcpelevator/issues/451).

The [implementation studies](reference.html) illustrate the six specified desktop and phone views with example data. They were drawn from the written direction. The original gallery artwork remains unavailable.

## Theme and type

The user menu offers System, Light and Dark. System follows the OS as it changes. A browser remembers its explicit choice. Both themes share the semantic tokens in [app.css](../../frontend/src/app.css).

| Surface | Light | Dark |
| --- | --- | --- |
| Page | Cool grey `#F4F6F8` | Green charcoal `#0E1211` |
| Panel | White `#FFFFFF` | Charcoal `#151A19` |
| Primary action | Teal `#0F766E`, white text | Jade `#2DD4A4`, `#04231B` text |

Use a deep teal `#0C3A37` top bar in light mode. Separate surfaces with borders. Controls have an 8px radius and panels have a 12px radius. Use Inter for UI text, JetBrains Mono for slugs, URLs, commands and code, and tabular figures for changing counts. Functional type starts at 11px.

Pair every state colour with the state word. State text must pass WCAG AA on the panel and on its own tinted background in both themes.

## Navigation

The top bar holds the instance switcher, command search (⌘K), auth posture chip, Help and the user menu. A 256px left navigation has collapsible sections.

| Section | Items |
| --- | --- |
| Workloads | Servers, Groups, Catalog |
| Access | Tokens, Users, Single sign-on |
| Observability | Usage, Activity |
| Instance | Network, Server auth, Runtime |

Help and About sit at the bottom. Live flags communicate attention counts, SSO status and failing servers. Use [the glossary](../../GLOSSARY.md) for product terms, count unhealthy servers separately from running servers, display only recorded data, and name the exact scope of each protection.

### Destinations during the rollout

The instance menu shows the current origin and running version. Opening another instance navigates to its origin. ⌘K (Ctrl-K on other keyboards) opens command search for the current user’s pages, settings, and workloads. Use the arrow keys and Enter to select a result, or Alt plus its displayed number. A slash outside an editor focuses the current page’s search field.

| Navigation item | Working destination |
| --- | --- |
| Servers, Catalog, Usage | Existing dashboard, catalog and usage pages |
| Groups, Users, Single sign-on | Dedicated administrator pages |
| Tokens | `/tokens`, scoped to the current user |
| Network, Server auth, Runtime | First-class administrator pages under `/instance` |
| Plugins | `/instance/plugins`, for administrators |
| Activity | Activity by hour on Usage until the lifecycle event page lands |
| Help, About | `/help` and `/about`, for all roles |

The posture chip covers control-plane enforcement and direct server URLs. The warning counts enabled, directly accessible MCP or REST configurations in the current user's scope, including servers that can wake or recover. Personal-account owner checks and the built-in server’s control-plane gate still apply. The off-host flag reflects configured Host/Origin and LAN allowances. Groups and controller-managed routes have separate policies.

## Elevator details

1. **Startup floor indicator.** Show the phases a server actually runs, in order. Checkout, setup, bridge, readiness and health are possible phases. Mark the current one with ▲ and use R for ready. A Docker server shows bridge, readiness, R.
2. **Doors part on ready.** Reveal the Ready strip once with two sliding panels whose inner edges form the logo’s up arrow. The transition lasts about 600ms. Show the final state immediately under reduced motion.
3. **Parked.** The state remains “idle”. Show a small car resting at the bottom of its shaft with “parked · wakes on the next request”.

These three interactions are the full set of elevator motifs.
