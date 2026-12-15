# 0018. A minimal chat page for v1: English labels, no thumbs-down, no browser tests

- Status: Accepted, amended by [0022](0022-question-language-guess.md): fixed answers follow the
  question's language when it is clear; and by
  [0023](0023-chat-history-venue-choice-and-own-stats.md): a sidebar lists the user's chats; and
  by [0024](0024-cleaner-page-and-answer-ratings.md): answers get a thumb up or down
- Date: 2026-12-13

## Context

The roadmap planned M6 as login, chat, plain-text answers with source links, a thumbs-down on
each answer, and Playwright end-to-end tests. The design lists "staff thumbs-down" among the
monitoring signals ([design §8](../design.md#8-release-gates-monitoring-and-rollback)).

The owner asked for a minimal first chat instead:

- no thumbs-down;
- buttons and labels in English only;
- no browser tests unless they are necessary.

Browser tests are not necessary to try the chat or to keep it working: the page is small, its
behaviour is covered by component tests, and the stack smoke test already runs the whole API
path that the page uses. Playwright would also add a browser download of about 100 MB to every
machine and CI run.

## Decision

The page that the web server serves at `/` gets one chat area for signed-in users who have at
least one venue:

- It opens the user's most recently used chat (`GET /api/chats`, newest first, only chats whose
  venues the user still has), or an empty one.
- **New chat** starts over. The chat itself is created with the first question.
- A question box takes up to 2,000 characters of plain text. Enter sends, Shift+Enter adds a
  line. While the answer is written (no streaming, up to 25 seconds), the box is locked and the
  page counts the seconds.
- Answers render as text nodes only, line breaks kept, never as HTML or Markdown. Each answer
  lists its sources. A cited PDF opens in a new tab at its first cited page. The page builds this
  link only for the API's own document address
  (`/api/documents/{id}/versions/{v}/file`), with `rel="noopener noreferrer"`. A lookup shows its
  system and record IDs.
- Errors keep the question in the box. A busy chat, an unavailable model or an unreachable server
  asks the user to try again. A chat that cannot go on (venues lost, too much personal data, chat
  gone) offers a new chat. A session the API refuses (401, or 403 for a stale CSRF token) sends
  the page back to its session check.
- There is no chat list, renaming or deleting on the page. The API keeps those endpoints, and the
  30-day retention (M7) removes old chats.

Labels are English only. The fixed answers the server writes, such as "I don't know", still
follow the browser's `Accept-Language`, and model answers follow the language of the question.

There is no thumbs-down and no feedback storage in v1.

Tests: component tests (Vitest, Testing Library) run the page against a fake back end, and unit
tests check how API responses are parsed. A real-browser check of the stack is done by hand for
this milestone. No Playwright.

## Consequences

- The monitoring signal "staff thumbs-down" from design §8 is missing in v1. The others remain:
  flagged answers, blocked tool requests, answers without sources, the "I don't know" rate,
  provider errors, cost and response time (M7). Adding it later needs a column for the message's
  feedback, a CSRF-protected endpoint, a button and a metric.
- No automated test runs the page in a real browser against nginx, its Content Security Policy
  and the login cookies. The CSP smoke test, the API smoke test and the component tests each
  cover a part. A regression that only shows when all of them meet in a browser is found by hand.
  Playwright can be added later as its own step.
- Staff who want an older chat cannot pick it on the page; they see only their latest one.
- Staff whose browsers use Ukrainian, German or French see English buttons with answers in their
  own language.
