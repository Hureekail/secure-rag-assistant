# 0012. Login through the backend, with server-side sessions

- Status: Accepted
- Date: 2026-12-03

## Context

The design's first checkpoint is the SSO login: it alone decides a user's venues and tools.
Later, tools call the existing systems with temporary user tokens. A single-page app could run
the OpenID Connect flow itself, but then access and refresh tokens live in the browser, where any
script running in the page can read them. The assistant renders text written by a model from
documents anyone could upload, so the browser is the last place for credentials.

## Decision

The backend runs the login as a backend-for-frontend, and the browser never holds a token.

- **Login:** authorization code flow with PKCE (S256), as a confidential client, with `state` and
  `nonce`. The three values are bound to the browser in a sealed, HttpOnly cookie that expires
  after 10 minutes, so no server state exists before a login completes. The ID token's signature,
  issuer, audience, authorized party, expiry and nonce are checked.
- **Sessions:** the session cookie carries a random 256-bit ID. It is HttpOnly, SameSite=Strict,
  scoped to `/`, and in production Secure with the `__Host-` prefix. Every login gets a new ID.
  Postgres keeps only the ID's SHA-256 hash, the user's venues and tools, a CSRF token and the SSO
  tokens, sealed with AES-256-GCM. The sealing keys come from one master key secret through HKDF,
  one key per purpose, and the session's hash is authenticated with the tokens, so sealed tokens
  cannot be moved to another session.
- **Venues and tools** come from the ID token's `groups` claim, at login and again at every token
  refresh. A group change therefore applies within one access token lifetime (5 minutes in the
  stand-in realm). Unknown groups and tools are ignored.
- **Limits:** a session ends after 30 idle minutes, after 8 hours, or when the SSO refuses to
  refresh it. If the SSO is unreachable when a refresh is due, the request gets 503 and the
  session is kept.
- **CSRF:** besides SameSite=Strict, every state-changing request must come from the assistant's
  own origin (the `Origin` header, or `Sec-Fetch-Site: same-origin`) and carry the session's
  CSRF token in the `X-CSRF-Token` header.
- **Logout** deletes the session, then ends the SSO session server to server with the refresh
  token. The browser needs no redirect to the SSO, and the page's `form-action 'self'` policy
  stays as it is.
- The backend calls the SSO on its internal address and checks that discovery names the
  configured public issuer.

## Consequences

- Tokens cannot leak through the browser. A script injected into the page could still act in
  the session while the page is open; the content security policy and plain-text answers make
  that hard.
- Each request reads its session from Postgres: one primary-key lookup.
- A copy of the sessions table alone yields no usable token or session ID. Rotating the master
  key signs everyone out.
- The local stack serves plain HTTP on localhost, so its cookies are not Secure. Production
  settings refuse a public URL without HTTPS at startup.
- Sessions need the first table, so Alembic migrations arrive in M2 instead of M3. A one-shot
  `migrate` service applies them before the API starts.
- Deferred: a separate least-privilege database role for the running API (M7), and OpenID
  back-channel logout. Without it, an SSO session ended elsewhere ends the assistant's session at
  the next refresh, within 5 minutes.
