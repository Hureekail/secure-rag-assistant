# 0024. A cleaner page: a sidebar that closes to a rail, venues chosen under the question box, icon buttons, a light and dark theme, and answer ratings

- Status: Accepted (amends [ADR-0018](0018-minimal-chat-page.md),
  [ADR-0020](0020-own-metrics-and-admin-page.md) and
  [ADR-0023](0023-chat-history-venue-choice-and-own-stats.md)), amended by
  [ADR-0032](0032-judges-and-ratings-in-langfuse.md): a rating may also become a score in Langfuse
- Date: 2026-12-14

## Context

The owner found the signed-in page cluttered and asked for three changes: a sidebar that opens
and closes like those of common chat assistants, with the account and "Sign out" at its bottom;
the admin's venue choice moved out of the chat into a "Select venues" button under the question
box; and icon buttons with labels on hover in place of text buttons.

The owner drew the new page as a design (desktop and phone, light and dark, chat, sidebar, "My
stats" and the dashboard) and settled these questions before the build:

1. The design's colours, with the Inter typeface.
2. Three additions: a button that copies an answer, a switch between light and dark, and a
   thumb up or down on each answer.
3. A closed sidebar becomes a slim rail of icons, not nothing.
4. Icons come from an icon library, lucide-react.
5. Only answers can be rated, with a thumb and no reason. The page offers no way to delete a
   chat, so a rating stays with its answer; a chat deleted through the API takes its ratings
   with it.
6. The dashboard gets a card with the ratings.

## Decision

1. **Sidebar.** Open, it is 264 px wide: the product name, "New chat", "My stats", "Dashboard"
   (admins only), the user's chats grouped as today, the previous 7 days, the previous 30 days
   and older, and at the bottom the account (initial, name, role and venues), the theme switch
   and "Sign out". Closed, it is a 60 px rail of the same actions as icons. The choice is kept
   in the browser (`localStorage` key `sidebar`, `rail` or `open`); it holds nothing personal.
   On screens narrower than 48rem the sidebar is a drawer: each page's top bar has a menu
   button, the drawer opens over a dimmed page, the page underneath is `inert`, and Escape, the
   dimmed page or opening a page closes it, with focus back on the menu button. Moving focus
   follows the open and close buttons as they swap places.
2. **Icons and tooltips.** Icons come from lucide-react (ISC licence; each icon is an inline SVG
   bundled with the page, so the browser fetches nothing more). A button that shows only an
   icon has an `aria-label`, and a tooltip drawn by CSS from a `data-tip` attribute, shown on
   hover and on keyboard focus. Escape hides it until the pointer or the focus moves (WCAG
   1.4.13). No tooltip library.
3. **Type, colour and theme.** Inter comes from `@fontsource-variable/inter`, served from our own
   origin, so the Content Security Policy's `font-src 'self'` holds. The colours are CSS tokens
   with `light-dark()`. The page follows the system's light or dark setting until the user
   picks one with the switch; the choice is kept in `localStorage` (`theme`) and applied before
   the page paints by `public/theme-init.js`, a script file of our own origin, because the
   policy allows no inline scripts. Chart colours keep their validated order; failed questions
   are drawn in a neutral grey.
4. **Chat.** A top bar names the chat (its first question) and the venues it searches. The
   question box has a two-line field, the keyboard hint, the character count and a round send
   button. For a new chat an admin opens "Venues: All" under the question box: a button that
   shows and hides a list of checkboxes, all checked at first, which closes on Escape, a click
   outside or focus moving on. The chat keeps its venues once the first question is sent, as
   before. The source text under each part of an answer folds away under "Original source
   text". Under each answer sit three icon buttons: copy the answer (its parts, without
   citations), good answer and bad answer.
5. **Ratings.** `PUT /api/chats/{chat_id}/messages/{message_id}/rating` with
   `{"rating": "up"}`, `"down"` or `null` (taken back) answers 204. It needs the session's CSRF
   token, rates only the user's own chats (another user's chat or another chat's message is
   404) and only answers: "I don't know" and blocked replies answer 409. The rating is a column
   of `app.chat_messages` (migration 0007, `-1` or `1`), checked by the database to sit only on
   answers. Messages carry their `rating` when a chat is read. The page shows a new rating at
   once and takes it back, with a message, if it is not saved.
6. **The dashboard's ratings.** The admin report gains `ratings`: the answers in the range, and
   how many of them were rated helpful or not, under the same venue filter; an outcome filter
   other than "answered" leaves none. The counts come from the chats, like "My stats"
   ([ADR-0023](0023-chat-history-venue-choice-and-own-stats.md)); the metrics tables stay
   without users ([ADR-0020](0020-own-metrics-and-admin-page.md)). The card shows the helpful
   and not-helpful counts, the helpful share and how many answers were rated. Never who rated,
   and never the question or the answer.

## Consequences

- The design's monitoring signal "staff thumbs-down"
  ([design §8](../design.md#8-release-gates-monitoring-and-rollback)), left out by
  [ADR-0018](0018-minimal-chat-page.md), is back as thumbs up and down, as counts on the
  dashboard. Without a reason, a bad rating says that an answer missed, not why; the admin
  finds the slow or failed questions on the dashboard but cannot open a rated answer.
- Ratings live as long as their chats: the retention of chats removes them too, and a chat
  deleted through the API takes its ratings out of the counts.
- Two dependencies more on the page, lucide-react and the Inter font; both are bundled at build
  time, so the page still loads only from its own origin.
- The page keeps two harmless settings in the browser: whether the sidebar is closed, and the
  chosen theme.
- Component tests cover the names and roles of the new controls, the rail, the drawer with its
  focus and Escape, the theme switch, the venue menu, copying and rating. How the page looks in
  light and dark, open and closed, and on a phone is checked by hand.
