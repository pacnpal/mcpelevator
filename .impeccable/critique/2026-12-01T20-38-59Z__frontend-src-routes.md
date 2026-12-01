---
target: Shipped control-plane console routes
total_score: 29
max_score: 40
na_heuristics: ""
p0_count: 0
p1_count: 2
timestamp: 2026-12-01T20-38-59Z
slug: frontend-src-routes
---
# Shipped console design review

Reviewed December 1, 2026, on the production SPA built from `3b1929dd0cc7e47748db8d9c3e47a1053f6e06dd`. The screenshot fixture supplied six servers and observed traffic on the populated instance. A separate fresh instance had zero servers. Two reviewers assessed the console independently using the product brief and Impeccable's Operate criteria.

## Operator experience

The status word, runner, tool count, ownership and copyable endpoint make a server row useful at a glance. On Memory, clipboard contents matched the address shown in the UI. In the client tablist, End selected MCP URL. The fresh administrator checklist exposed one current setup step. Activity paired relative and absolute times, and choosing a category updated the address. The Runtime form marked unsaved changes and offered Discard. Escape from the phone drawer restored focus to Open navigation.

## Open findings

| Priority | Observed behavior | Operator impact and follow-up |
| --- | --- | --- |
| P1 | On phone, Connect scrolled Memory's Endpoints heading and address underneath the 108px sticky header. At 390px the address occupied y=69–85. The Single sign-on provider anchor also landed under the header. | Make the heading, endpoint and Copy URL fully visible when following an anchor. [Issue #515](https://github.com/mcpelevator/mcpelevator/issues/515) |
| P1 | After editing the Single sign-on button label, following Activity and using Back returned the original value. Desktop and phone both discarded the draft silently. | Protect provider edits when the operator consults another screen, using the existing Runtime form guard. [Issue #516](https://github.com/mcpelevator/mcpelevator/issues/516) |
| P2 | A member with no owned servers saw an empty token Scope, disabled Create and an instruction to create a token above. | Explain the prerequisite and provide a usable route to obtaining a server. [Issue #517](https://github.com/mcpelevator/mcpelevator/issues/517) |
| P2 | On a direct visit to Tokens at desktop width, its first form field was the 24th Tab stop. | Give keyboard users a way to skip the repeated header and sidebar. [Issue #518](https://github.com/mcpelevator/mcpelevator/issues/518) |
| P2 | On the six-server phone dashboard, the summary panels occupied y≈266–934. Search began at y≈958 and the first server row at y≈1154. | Keep search or the working list within reach on populated narrow screens while preserving the fresh checklist. [Issue #519](https://github.com/mcpelevator/mcpelevator/issues/519) |
| P2 | On Servers, / focused search and Tab moved to sort. The only visible indication was a one-pixel border, measuring 2.07:1 against the field in Light and 2.51:1 in Dark. | Restore a clearly visible keyboard focus ring on both controls. [Issue #520](https://github.com/mcpelevator/mcpelevator/issues/520) |
| P2 | The enabled Allowed hosts example on Network measured 3.10:1 against its Light field background. In Dark it measured 4.61:1. | Give the example sufficient contrast using the existing text tokens. [Issue #521](https://github.com/mcpelevator/mcpelevator/issues/521) |

## Repair order

Start with the hidden endpoint and discarded SSO edits. Both interrupt a task immediately after a deliberate action. Then address the member's token prerequisite and the repeated navigation, working-list position, focus and placeholder issues. Verify fragment navigation on initial load and in-page jumps, edit-and-leave on desktop and phone, and keyboard focus in both themes. Recheck mobile Servers with a populated fleet and a fresh instance separately.

## Heuristic scores

| Heuristic | Score out of 4 |
| --- | ---: |
| Visibility of system status | 3 |
| Match with the operator's language | 4 |
| User control and freedom | 2 |
| Consistency and standards | 3 |
| Error prevention | 3 |
| Recognition over recall | 3 |
| Flexibility and efficiency | 3 |
| Aesthetic restraint | 3 |
| Error recovery | 2 |
| Contextual help | 3 |
| **Total** | **29/40 (72.5%, Good)** |

This is the first scored review for the console routes. The 29/40 baseline comes from the first independent assessment. All ten heuristics applied. The cognitive-load assessment found two of eight checks unmet, both at client choice. Nine client tabs wrapped into four lines at 390px. Only the selected client's instructions were visible.

## Review scope

Both reviewers used private Chromium contexts. The measured sweep covered 66 settled views across 11 pages, three viewport sizes (1440×960, 390×844 and 360×800 CSS pixels) and both themes. A targeted check covered the 768px sidebar breakpoint. The sample included the fleet, server detail, Activity, three Access pages, four Instance pages and fresh Servers. The phone table retained its accessible name and seven column headers. The document fit the viewport on all 66 views.

The second reviewer observed the Ready doors on a running server, gone after 700ms, and verified that reduced motion showed the final strip immediately. Startup floors and the idle car were confirmed from source because the settled seed was neither starting nor idle. Explicit theme choices persisted across reload, and System followed a simulated OS color change.

The static detector returned zero findings across 21 scoped markup targets. A rendered detector flagged nested surfaces on the phone Tokens page. The grouped explanation, secondary action and empty state were visually distinct, and the reviewers found no task failure associated with that warning. A separate rendered warning on the enabled Network placeholder was reproduced by measuring the composed foreground and background colors. Sampled normal text reached a minimum of 4.84:1 in Light and 6.12:1 in Dark. Field placeholders and focus indications were measured separately.

The member empty-state check used a browser-only role projection against the shipped UI. The review did not exercise server-side authorization, provider sign-in, external client connections, physical devices or a screen reader. No account or configuration changes were saved.
