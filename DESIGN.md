---
name: mcpelevator
description: An operator console for supervising MCP servers and connecting clients in light and dark themes.
colors:
  canvas: "#f4f6f8"
  canvas-dark: "#0e1211"
  surface: "#ffffff"
  surface-dark: "#151a19"
  surface-2: "#edf2f1"
  surface-2-dark: "#1c2321"
  elevated: "#ffffff"
  elevated-dark: "#232c29"
  line: "#cdd7d4"
  line-dark: "#34413c"
  line-strong: "#9dada8"
  line-strong-dark: "#52635b"
  top-bar: "#0c3a37"
  top-bar-dark: "#151a19"
  on-bar: "#edf4f1"
  bar-warning: "#ffd18d"
  bar-accent: "#2dd4a4"
  ink: "#182320"
  ink-dark: "#edf4f1"
  ink-muted: "#465951"
  ink-muted-dark: "#b8c8c1"
  ink-dim: "#52625c"
  ink-dim-dark: "#9caea5"
  accent: "#0f766e"
  accent-dark: "#2dd4a4"
  accent-strong: "#0b615b"
  accent-strong-dark: "#53e4b6"
  accent-ink: "#ffffff"
  accent-ink-dark: "#04231b"
  state-running: "#09665e"
  state-running-dark: "#2dd4a4"
  state-starting: "#705000"
  state-starting-dark: "#f3c665"
  state-unhealthy: "#883d0d"
  state-unhealthy-dark: "#ffad75"
  state-failed: "#a1273c"
  state-failed-dark: "#ff98a7"
  state-stopped: "#52625c"
  state-stopped-dark: "#9caea5"
  state-idle: "#27558b"
  state-idle-dark: "#92bbef"
  on-failed: "#ffffff"
  on-failed-dark: "#2b0811"
typography:
  headline:
    fontFamily: "Inter, 'Inter var', ui-sans-serif, system-ui, sans-serif"
    fontSize: "24px"
    fontWeight: 600
    letterSpacing: "-0.025em"
  section:
    fontFamily: "Inter, 'Inter var', ui-sans-serif, system-ui, sans-serif"
    fontSize: "18px"
    fontWeight: 600
  body:
    fontFamily: "Inter, 'Inter var', ui-sans-serif, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 400
  label:
    fontFamily: "Inter, 'Inter var', ui-sans-serif, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 500
  machine:
    fontFamily: "'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace"
    fontSize: "12px"
    fontWeight: 400
  runner:
    fontFamily: "'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace"
    fontSize: "11px"
    fontWeight: 500
rounded:
  floor: "4px"
  badge: "6px"
  control: "8px"
  panel: "12px"
  pill: "9999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
    rounded: "{rounded.control}"
    padding: "8px 14px"
  button-quiet:
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.control}"
    padding: "8px 14px"
  button-secondary:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.control}"
    padding: "6px 10px"
  field:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "8px 12px"
  panel:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.panel}"
    padding: "16px"
  sidebar-link:
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.control}"
    height: "36px"
  state-pill:
    textColor: "{colors.state-running}"
    rounded: "{rounded.pill}"
    padding: "4px 10px"
  startup-floor:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
    rounded: "{rounded.floor}"
  ready-strip:
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
    padding: "12px 16px"
  parked-caption:
    textColor: "{colors.ink-muted}"
---

# Design System: mcpelevator

## Overview

**Creative North Star: “The operator console”**

An operator opens Servers to see what is running, what needs attention, and which endpoint to paste into a client. The header keeps the instance and authentication posture in view. The workspace gives most of its space to live data, with actions beside the rows and endpoints they affect.

- The same hierarchy works in System, Light and Dark. The user menu remembers an explicit choice on this browser. System follows the operating system.
- Status combines a word, a colored mark and, when available, an observed count or phase.
- The elevator details appear at startup, readiness and idle. Routine navigation and healthy rows stay still.

[Shipped screenshots](docs/screenshots/README.md) · [Design review](.impeccable/critique/2026-12-01T20-38-59Z__frontend-src-routes.md)

## Colors

The frontmatter records light values under the application's semantic names. A `-dark` partner records the dark value wherever it differs. Shared colors have one entry. The application resolves these pairs with CSS `light-dark()`. [Theme source](frontend/src/app.css)

| Role | Use in the console |
| --- | --- |
| Canvas, surface, surface-2, elevated | Cool grey page, white panels, recessed fields and menus in Light. Green-charcoal steps distinguish the same surfaces in Dark. |
| Top bar, on-bar, bar-accent, bar-warning | Both headers are dark. Light text, jade controls and amber warnings remain legible as the surrounding workspace changes. |
| Ink, ink-muted, ink-dim | Names and headings lead. Labels, metadata and units recede in two steps. |
| Accent, accent-strong, accent-ink | Teal in Light and jade in Dark identify the primary action, active destination, and selected controls. The foreground changes with the fill. |
| State-running, starting, unhealthy, failed, stopped, idle | Green, amber, orange, red, grey and blue have distinct meanings. Starting and Stopping share amber. Idle servers can wake on the next request. |

**The label rule.** Keep the state word beside the colored dot. The pill uses the state color at 12% for its fill and 35% for its border. The Ready strip uses an 8% running tint.

## Typography

The UI requests Inter followed by system sans-serif fallbacks. Technical values request JetBrains Mono followed by platform monospace fonts. The console uses installed faces. In the reviewed macOS Chromium build, the heading resolved to the system sans and URL text to Menlo. Tabular numerals keep counts, attempt numbers and times aligned as they change.

Server names and section titles use semibold sans serif. Endpoints, slugs, commands, runner badges and client configuration use mono. Small badges use 11px, supporting labels and code commonly use 12px, controls and body copy use 14px, and server page headings use 24px.

## Layout

A sticky top bar holds the instance switcher, posture summary, command search, Help and the user menu. From 768px a 256px sidebar groups Workloads, Access, Observability and Instance, with Help and About at the foot. Smaller screens open the same navigation in a dialog. The main column is capped at 72rem, with 16px side gutters that grow to 24px at 640px.

The Servers overview groups lifecycle counts, calls and security posture above filters and a selectable table. On populated views below 80rem, **Server state, usage and security** opens the overview, and wider screens show its three panels side by side. When the table container is at most 54rem wide, the rows stack their fields and retain endpoint and lifecycle controls. The first-client checklist leads a fresh administrator through setup. Members see their own workload and token scope. Server detail keeps the endpoint and Connect action near the title, followed by Overview, Tools, Skills, Usage, Logs and Settings.

## Elevation & Depth

One-pixel borders separate panels, fields and rows. Raised surfaces mark menus and dialogs. The command palette and mobile navigation use a modal backdrop. The header stays visible as the page scrolls. The base keyboard focus style uses a 2px accent outline with a 2px offset. Servers search and sort currently override it with a border change.

## Shapes

Controls and links use an 8px radius. Panels and the Ready strip use 12px. Runner badges and startup floor markers use smaller corners so their edges remain distinct at compact sizes. State pills have fully rounded ends.

## Components

| Component | Shipped behavior |
| --- | --- |
| Primary and secondary actions | Start and Retry use an accent fill. Stop, Restart, Copy and Export use quieter controls. Pending actions reserve the affected server across the table, first-client checklist and palette. |
| Navigation and search | A tinted sidebar link marks the current page. Command search opens with Ctrl-K or ⌘K, supports arrows and Enter, and gives lifecycle actions their own confirmation. Slash focuses the page search when focus is outside an editor. |
| Server table and bulk actions | Checkboxes select visible rows. Shift extends a range in the current order. The selection bar offers the actions all selected rows support and reports each result. |
| Connect a client | Endpoint and recipe controls stay next to the server identity. Client tabs show the selected recipe, Copy confirms completion, and token controls reflect the user's access. |
| First-client checklist | The current step expands. The sidebar mirrors progress while setup is active. The operator can hide the checklist. |
| Access, Instance and Activity | Tokens, Users and Single sign-on have distinct destinations. Network, Server auth, Runtime and Plugins group related settings. Activity presents timestamped events and links to the affected workload. |

### Three elevator details

1. **Startup floors.** The ordered markers come from the server's actual activation phases. The current marker carries ▲ and exposes the current step to assistive technology. The compact row uses floor numbers, the detail uses phase names, and the final marker reads R. Retries show the attempt count.
2. **Ready doors.** When the detail view reaches Ready, two panels part along an arrow-shaped seam over 600ms. The strip shows the tool count, endpoint and copy action. Returning polls do not repeat the reveal. Reduced motion shows the final strip immediately.
3. **Parked car.** An idle row shows a small car resting low in its shaft beside “parked · wakes on the next request”. The state pill continues to read Idle. The icon is decorative and stays still.

## Do's and Don'ts

- Do keep state labels, phases and request outcomes readable without color or motion.
- Do show the real server URL and scope next to the action that uses them.
- Do preserve the same navigation groups, labels and semantic color roles across both themes.
- Don't use the failure color for ordinary Stop or an idle server.
- Don't loop the Ready animation or add movement to a healthy row.
