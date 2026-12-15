# 0023. A chat list beside the chat, admins who chat over chosen venues, and each user's own numbers

- Status: Accepted (amends [ADR-0018](0018-minimal-chat-page.md) and [ADR-0020](0020-own-metrics-and-admin-page.md)),
  amended by [ADR-0024](0024-cleaner-page-and-answer-ratings.md): the sidebar closes to a rail,
  and admins choose venues under the question box
- Date: 2026-12-14

## Context

The chat page opened the user's latest chat. Older chats were stored but could not be found
again on the page. The admin user had the admin role only, no venues and no tools, so an admin
could read the metrics but could not use the assistant, nor check what users of a venue get.
Users had no numbers of their own: the metrics page is for admins, and its tables hold no user
by design ([ADR-0020](0020-own-metrics-and-admin-page.md)).

The owner asked for three things: a sidebar that lists each user's chats so any of them can be
read again; a dashboard button in that sidebar for admins only, and an admin who can work with
the assistant; and a simplified dashboard for every user that shows only their own numbers.

The owner settled four questions before the build:

1. The admin gets every venue and both lookups, and chooses some of those venues for a chat,
   to test what each venue's users see.
2. A user's numbers come from that user's own stored chats. A user ID in the metrics tables
   was offered and not taken.
3. The sidebar opens chats and starts new ones. No rename and no delete on the page.
4. The user's page shows questions per day by outcome, the "I don't know" rate, answer times
   (average and 95th percentile) and tokens.

## Decision

1. **Pages with addresses.** The signed-in app has a sidebar and three pages: a chat (`/` for a
   new one, `/chats/<id>` for a stored one), "My stats" (`/stats`) and, for admins, the dashboard
   (`/dashboard`). The app keeps the address in step with the browser's history, so a page can be
   reloaded, opened in a new tab or reached with the back button. nginx already answers every
   path with the app. A tiny router of our own, about 40 lines; no router library.
2. **The sidebar** has a "New chat" button, the user's chats (title from the first question,
   date of the last change, newest first, from `GET /api/chats`), "My stats", "Dashboard" for
   admins only, and the account: name, venues, lookups and "Sign out". On narrow screens it
   stacks above the page. A new chat takes its address once the first question starts it, in
   place of the empty chat's in the history, and the list is read again after each answer.
3. **Each opened chat starts fresh.** The app gives every opened chat its own component
   instance, so a late answer to a chat the user has left never reaches the chat on screen. The
   question still gets its answer and is stored; the chat shows it when opened again.
4. **Admins have venues through SSO groups, like everyone.** The demo realm's `admin` user is
   now in `/venues/A`, `/venues/B`, `/venues/C`, `/tools/get_exhibit` and `/tools/get_transport`
   as well as `/roles/admin`. The admin role still grants no venue and no tool by itself; it
   only opens the metrics endpoints.
5. **A chat may search some of its user's venues.** `POST /api/chats` takes an optional body
   `{"venues": [...]}`. Each venue must be one of the session's, and at least one is needed
   (else 403; a malformed list is 422). Without a body the chat searches all the user's venues,
   as before. The chat keeps its venues, and from then on search, the lookup's caller and the
   metrics of each question use the chat's venues, not the session's. Choosing can only narrow
   access. A chat still stops at the first venue the user loses
   ([ADR-0018](0018-minimal-chat-page.md)'s 409). The API accepts the body from any user, so
   the rule is one rule; the page offers the choice to admins only, as checkboxes above a new
   chat, all checked at first. Chats now carry their `venues` in the list and when read.
6. **Each user's own numbers.** `GET /api/me/stats?days=7` (1 to 90 days, signed in, never
   cached) counts the signed-in user's stored questions: by outcome, the "I don't know" rate
   (no answer or blocked, as a share of replies, as on the admin page), the average and 95th
   percentile of the answer time, and input and output tokens, in total and per hour (last 24
   hours) or day in UTC. The subject comes from the session, never from the request. The counts
   come from `app.chat_messages` joined to `app.chats`, which already hold each reply's outcome,
   time and tokens; the metrics tables stay without users. The page reuses the admin page's
   tiles and chart, with a table of the same numbers.

## Consequences

- Users find every chat they still have access to, and can share a chat's address with
  themselves, never with others: another user gets "chat not found".
- An admin tests what venue B's users see by starting a chat over venue B only. The admin's
  questions appear in the metrics like anyone's, under the venues of the chat.
- Counting from chats is not the same as the admin page's counting. A question that failed
  (no reply was stored) is not in the user's numbers, and deleting a chat through the API takes
  its questions out of them. The admin page keeps both. The user's page says it counts the
  user's chats.
- The page has no rename and no delete; `DELETE /api/chats/{id}` stays for the API only.
- Only the API decides which venues a chat may use. A changed page or a hand-made request can
  narrow a chat, never widen it; tests and the smoke test check a venue outside the user's
  groups is refused.
