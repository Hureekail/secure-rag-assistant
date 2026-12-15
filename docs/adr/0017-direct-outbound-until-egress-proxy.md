# 0017. Direct outbound access for the API until the egress proxy (M7)

- Status: Accepted (interim; replaced by the egress proxy in M7)
- Date: 2026-12-12

## Context

The design allows outbound connections only to the AI provider, enforced by a server outbound
rule ([design §5](../design.md#5-where-controls-are-enforced)). The plan builds that rule in M7 as
an egress proxy that lets through only the provider's host. Until M5 nothing needed a way out:
every service sat on the `internal` Compose network, which has no route to the internet.

M5 adds real model calls. Two ways to give the API a way out now:

1. Build the allow-listed egress proxy in M5, ahead of the rest of M7.
2. Give the API a plain route out now, and keep the proxy in M7 as planned.

The owner chose the second.

## Decision

- A Compose network `outbound`, not internal, joined by the `api` service only. Every other
  service stays on `internal` alone: the worker, the databases, the SSO and the stand-in systems
  still have no route out.
- The model client has an optional proxy setting, `llm_proxy_url` (`APP_LLM_PROXY_URL`), unset by
  default. It ignores the proxy variables of the environment, so only this setting can route it.
  M7 adds the proxy and points the setting at it.
- The provider URL must be `https` without a query, fragment or trailing slash; the client posts
  only to that URL.

## Consequences

- Until M7, the API process can reach any host on the internet, not just the provider. This is a
  known gap in the outbound rule, listed as an interim risk in the
  [threat model](../threat-model.md). The paths the design worries about stay closed in code:
  - No tool takes a URL.
  - Lookups follow no redirects.
  - The output check blocks links and web addresses in answers.
  - The page renders plain text under a strict Content Security Policy.
  - What remains open is code running inside the API, such as a compromised dependency, which
    the M7 proxy and its egress test close.
- Keyless runs make no outbound connection at all: the simulated model answers.
- The egress test planned for M7 has to show that the API can reach the provider's host and
  nothing else, and the `outbound` network then joins the proxy instead of the API.
