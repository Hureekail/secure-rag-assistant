"""Login through the existing SSO (design checkpoint ①).

The back end runs the OpenID Connect authorization code flow with PKCE as a confidential client
(backend-for-frontend). Tokens stay on the server; the browser holds only an opaque session
cookie. Venues and tools come from the SSO groups and nothing else.
"""
