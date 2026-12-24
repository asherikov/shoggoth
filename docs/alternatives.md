# Service Alternatives

Chosen and alternative services for the Shoggoth stack (see `shoggoth/docker-compose.yml`).

## Reverse proxy / API gateway

- **[Angie](https://docker.angie.software/angie:latest)** (selected)
- <https://github.com/apache/apisix> (Apache 2.0)
  - + full API gateway with dynamic routing, load balancing, circuit breaking, health checks
  - + ai-proxy plugin for LLM request normalization (8+ providers, LocalAI via openai-compatible)
  - + ai-rate-limiting (token-based), ai-prompt-decorator plugins
  - + mcp-bridge plugin converts stdio MCP servers to HTTP SSE
  - + can replace both Angie and LiteLLM as a single service
  - + Prometheus metrics (with llm_model labels) and OTel tracing
  - + Docker deployment, no database required (standalone mode)
  - - LLM proxy less feature-rich than LiteLLM (no virtual keys, no cost tracking, fewer providers)
  - - MCP bridge is stdio-to-SSE only, not a full MCP gateway (no OAuth2, no OpenAPI-to-MCP conversion)
  - - ai-proxy only routes to one provider per route (no multi-provider load balancing)
- <https://github.com/Kong/kong> (Apache 2.0 / Enterprise)
  - + one of the most mature API gateways, DB-less mode for simple deployments
  - + ai-proxy plugin for single-provider LLM routing (Enterprise for multi-provider)
  - + MCP governance features (Enterprise only)
  - + Prometheus metrics, OTel tracing
  - - multi-provider load balancing, fallback, and semantic routing require AI Proxy Advanced (Enterprise)
  - - MCP features are behind Kong Konnect paid tier
  - - OSS tier provides single-provider-per-route LLM proxy only, not a full LiteLLM replacement
- <https://github.com/alibaba/higress> (Apache 2.0, CNCF Sandbox)
  - + unified LLM gateway with multi-model load balancing, token rate limiting, caching
  - + MCP server hosting via plugin mechanism, openapi-to-mcp conversion tool
  - + full API gateway built on Istio/Envoy (routing, WAF, service discovery, JWT/OIDC)
  - + can replace both Angie and LiteLLM as a single service with the most complete feature coverage
  - + AI observability for LLM and MCP traffic, audit logging for MCP tool calls
  - + Docker deployment (single all-in-one image)
  - - primarily oriented toward Chinese market; documentation and community largely Chinese-language
  - - Istio/Envoy foundation adds operational complexity compared to nginx/APISIX
- <https://github.com/traefik/traefik> (MIT)
  - + automatic Docker service discovery, Let's Encrypt TLS, HTTP/3
  - + lazy DNS resolution (starts fine even if upstreams are down)
  - - no LLM or MCP capabilities, no static file serving, no WebDAV
- <https://github.com/caddyserver/caddy> (Apache 2.0)
  - + automatic HTTPS, static file serving, WebDAV module
  - + lazy DNS resolution
  - - no Docker service discovery, no LLM or MCP capabilities
- <https://github.com/haproxy/haproxy> (GPL-2.0)
  - + battle-tested L4/L7 proxy, lazy DNS resolution, health checks
  - - no static file serving, no WebDAV, manual Docker integration
- <https://github.com/envoyproxy/envoy> (Apache 2.0)
  - + high-performance L4/L7 proxy, dynamic xDS config, lazy DNS
  - - extremely complex config, no static serving/WebDAV, overkill for Docker Compose

## LLM proxy

- **[LiteLLM](https://github.com/BerriAI/litellm)** (selected)
  - OpenAI-compatible gateway for LocalAI with Prometheus metrics and OTel tracing
  - Also serves as MCP gateway for observability on MCP tool calls
- <https://github.com/Portkey-ai/gateway> (MIT / Enterprise)
  - + 250+ providers, automatic retries, weighted load balancing, fallbacks
  - + dedicated MCP gateway with auth, access control, and tool-call observability
  - + very lightweight (122kb, <1ms latency)
  - - no general reverse proxy capability (cannot serve Gitea/Redmine)
  - - no native Prometheus or OTel in OSS tier (enterprise/hosted only)
- <https://github.com/solo-io/gloo> (Apache 2.0 / Enterprise)
  - + AI gateway with LLM proxy (multiple providers), prompt guards, model failover
  - + MCP gateway support (Beta, enterprise only)
  - + general API gateway built on Envoy (routing, rate limiting, transformations)
  - - AI and MCP features are enterprise-only (Solo Enterprise subscription)
  - - primarily designed for Kubernetes, not Docker Compose
- <https://github.com/Maximhq/bifrost> (Apache 2.0 / Enterprise)
  - + 23+ providers, fallbacks, load balancing, semantic caching
  - + Go-based with very low overhead (~11us per request)
  - + MCP client/server/gateway listed as feature (enterprise-gated)
  - - no general reverse proxy capability (AI-only gateway)
  - - MCP gateway is enterprise-only

### nginx/OpenResty LLM Proxy Modules

- <https://github.com/z1o/openbridge> — SSE streaming, round-robin, model aliases, hot-reload config
- <https://github.com/hannes-sistemica/nginx-llm-proxy> — model routing, per-key token tracking, admin UI, health checks
- <https://github.com/onewesong/one-api-nginx> — decoupled auth, auto model routing from JSON body, Redis-backed
- <https://github.com/harryosmar/llm-ratelimit-gateway> — RPM/TPM/USD rate limiting, SSE tail buffer, circuit breaker (OpenResty + Redis)
- <https://github.com/BMMMM/gateii> — per-user proxy keys, token/cost tracking, provider extensibility (OpenResty)

### MCP Gateways

- <https://github.com/microsoft/mcp-gateway> — session-aware routing, tool gateway, Entra ID auth (C#/ASP.NET Core, K8s-native)
- <https://github.com/aiguicai/mcp-gateway> — unified MCP gateway, auth, management API (Rust)
- <https://github.com/loglux/authmcp-gateway> — JWT auth proxy for MCP servers (Python)

## SSO / Identity

- <https://github.com/authelia/authelia> — SSO / 2FA / OIDC provider; works with any reverse proxy via forward-auth
- <https://github.com/goauthentik/authentik> — full identity management with flows and policies
- <https://github.com/keycloak/keycloak> — enterprise SSO / IdP (heavy but feature-complete OIDC/SAML)
- <https://github.com/kanidm/kanidm> — identity management platform (Rust, MPL-2.0): OIDC provider, passkeys+TOTP, self-service WebUI, RADIUS, read-only LDAPS gateway, two-node replication
- <https://github.com/dexidp/dex> — federated OIDC IdP (CNCF, Apache-2.0): protocol translation only, not a user store; LDAP/OIDC/GitHub/SAML connectors; v2.46.x, 2026
- <https://github.com/glauth/glauth> — minimal Go LDAP server (MIT), dev/homelab: config-file/SQL/LDAP-proxy backends; no OIDC

### SSO under direct access

Constraint: CoreDNS rewrites the apex to web-internal and every `*.<domain>` to `<name>.<ns>.svc.cluster.local` (dns.yaml), so subdomains resolve straight to their own Service; `Service/grafana` and `Service/victoria-metrics` even shadow their angie vhosts. Only apex, `api`, `python-cache`, `build-cache` traverse a proxy — all public or machine-facing (`api` injects service tokens). SSO must be per-application OIDC; forward-auth protects nothing.

| Consumer | Today | SSO path |
|---|---|---|
| Gitea | LDAP bind | OIDC auth source (`add-oauth`, `openidConnect`), group claim |
| Grafana | anonymous + local admin | generic OAuth |
| Argo Workflows | none | OIDC SSO (upstream Makefile wires a dex issuer) |
| OpenBao | `auth/ldap` | JWT auth + OIDC discovery (optional) |
| LiteLLM | master key | UI SSO documented; agents keep keys |
| Zulip | generic OIDC via Authelia | email claim, automatic signup, closed registration |
| wg-easy | password + 2FA | generic OIDC (below) |
| Redmine, CDash, phpLDAPadmin | LDAP | stays LDAP (no OIDC in core) |

- Authelia (Apache-2.0): certified OIDC provider (open beta: code+PKCE, refresh tokens, LDAP-backed claims incl. groups) + forward-auth + passkeys/TOTP/WebAuthn; LDAP backend reads the existing OpenLDAP — no account migration, four wirings untouched; one Go binary, no DB/Redis; static clients in `configuration.yml` (no client admin UI); no federation (no GitHub/Google connectors); not a directory.
- Authentik: OIDC/SAML/LDAP/RADIUS, flows/policies; needs PostgreSQL (+Redis), ≥2 cores/2 GB; replaces or syncs OpenLDAP, moving auth logic out of the chart; nothing here needs SAML/SCIM/policies.
- Kanidm: OIDC-native, passkeys, self-service, RADIUS — but Redmine/CDash need every filter rewritten for its read-only LDAPS gateway (`spn=` DNs, compiled attribute map, `uid`/`mail`/`sn` exposure unguaranteed), phpLDAPadmin is lost, no official chart (community `kaniop` operator), provisioning moves to API/CLI; LDAP→Kanidm sync over `syncprov` is the migration path. Worth it only if identity becomes a managed service, not an auth source.
- Dex: OIDC bridge only, no MFA/portal; redundant behind Kanidm (second OIDC hop) and dominated by Authelia in front of OpenLDAP; earns its place only for federation (GitHub/Google) or kube-apiserver OIDC — neither needed.
- Glauth: LDAP-only, no memberOf generation in its sample config — not an SSO candidate.

wg-easy: `OAUTH_PROVIDERS=oidc` + `OAUTH_OIDC_SERVER/CLIENT_ID/CLIENT_SECRET/NAME`; PKCE, `client_secret_post`, scopes `openid email profile`; docs name Authelia/Authentik with a worked Authelia client (`authorization_policy: one_factor`, `require_pkce: true`). Redirect must be the web-external HTTPS URL (in-VPN UI is plain HTTP; outside access also needs the IdP exposed via web-external). `OAUTH_AUTO_REGISTER` off — auto-registered users get admin; use `OAUTH_ALLOWED_DOMAINS`. No LDAP.

Verdict: Authelia in front of the existing OpenLDAP — new `authelia` Deployment/Service (wildcard DNS resolves it), LDAP backend at `openldap:389`, passkeys + TOTP; clients for git (`/user/oauth2/authelia/callback`), grafana (`/login/generic_oauth`), argo (`/oauth2/callback`), litellm, wg-easy (web-external redirect), openbao-JWT optional; IdP origin HTTPS with the in-cluster CA (`setup-client.sh`); Redmine/CDash/phpLDAPadmin stay LDAP; forward-auth skipped (proxy-fronted names are public or machine-facing).

## LDAP directory

- **[OpenLDAP](https://www.openldap.org/)** (selected, via [osixia/openldap](https://hub.docker.com/r/osixia/openldap))
  - Full RFC 4511 LDAPv3 server with overlays (memberof, ppolicy, accesslog, syncprov)
  - openldap `postStart` hook creates OUs, users, and groups via `ldapadd`/`ldapmodify`; passwords as SSHA hashes from OpenBao
  - `slapo-memberof` overlay provides real (stored) `memberOf` attribute for group-based auth
  - Config admin (`cn=admin,cn=config`) for overlay and module management via `cn=config` tree
  - Used as auth source by Gitea (Admin API auth source), CDash (LdapRecord-Laravel env vars), Redmine (manual config), OpenBao (LDAP auth method with group→policy mapping)
  - + complete LDAP read/write — arbitrary schema, replication (syncrepl), access controls (ACLs), password policies
  - + largest ecosystem of tools, documentation, and client compatibility — everything works with OpenLDAP
  - + `slapo-memberof` overlay provides real (stored) `memberOf` attribute, not virtual
  - + Secrets mount as files; root passwords are hashed before bootstrap and account passwords are reapplied on start
  - - no built-in web UI — phpLDAPadmin deployed separately (see phpldapadmin service in docker-compose.yml)
  - - no REST/GraphQL API — all management via LDAP operations or `cn=config`
  - - complex configuration: overlay ordering, ACL syntax, index tuning
  - - ~50–150 MB RAM (smaller than enterprise options, but 3–5× lldap)
- <https://github.com/lldap/lldap> (Mozilla Public License 2.0)
  - Lightweight LDAP server in Rust with SQLite backend and built-in web UI
  - + ~20–50 MB RAM, ~30 MB Docker image (Rust + Alpine + SQLite) — lightest LDAP option by far
  - + built-in web UI for user/group management — no phpLDAPadmin or desktop client needed
  - + GraphQL API for scripted user/group operations (Terraform provider available)
  - + supports `_FILE` env vars for Docker secrets integration
  - + zero-knowledge proof password storage — password hashes never exposed via LDAP
  - - intentionally NOT a full LDAP server: no arbitrary schema, no LDAP browsing tools, no Synology compatibility
  - - group membership cannot be modified via LDAP Modify — must use GraphQL API
  - - no OAuth/OIDC provider — would need Authelia/Keycloak for SSO flows
  - - no Samba/Windows AD integration (WIP)
  - - `memberOf` attribute is virtual (computed at query time), not stored — some clients expect it to be persistent
  - - not compatible with some services.
- <https://www.port389.org/> (389 Directory Server, GPL-3.0)
  - Red Hat's enterprise LDAP server (basis for FreeIPA); multi-master replication, account lockout policies
  - + full LDAP compliance with replication, chaining, password policies, account policy plugin
  - + Cockpit web UI plugin available (separate install) for basic management
  - + `dsconf` CLI for scripted setup and configuration
  - - no built-in web UI — Cockpit plugin is a separate, heavier installation
  - - no native REST API
  - - ~150–400 MB RAM; enterprise-focused configuration complexity
  - - Docker images exist but setup involves `dscreate`/`dsconf` ceremony
- <https://directory.apache.org/apacheds/> (Apache License 2.0)
  - Java-based LDAP server with Kerberos and custom partition support
  - + Apache Directory Studio desktop client for management (not web-based)
  - + supports SASL, Kerberos, custom partitions
  - - Java overhead (~150–300 MB RAM); less actively maintained
  - - no web UI, no REST API
  - - weaker performance than native C/Rust implementations
- <https://github.com/389ds/freeipa> (GPL-3.0)
  - Full identity management: 389 DS + Kerberos + Dogtag CA + HBAC + sudo rules
  - + comprehensive web UI, JSON-RPC API, OTP, SSH key management, host-based access control
  - + full LDAP compliance backed by 389 Directory Server
  - - ~500 MB–1.5 GB RAM (389 DS + Kerberos + CA + Dogtag)
  - - not designed for Docker — community images exist but are complex and fragile
  - - requires FQDN + DNS; designed for enterprise Linux fleets, not self-hosted/homelab
  - - massive overkill when you only need centralized auth for 4–5 web services
- <https://github.com/samba-team/samba> (GPL-3.0)
  - Full Active Directory domain controller (Samba 4 AD DC)
  - + complete AD compatibility: GPOs, trust relationships, Kerberos, DNS
  - + full LDAP read/write with AD-compatible schema
  - - ~200–500 MB RAM; very resource-heavy for simple auth
  - - not designed for containerization; requires careful DNS/Kerberos setup
  - - Windows-centric; use RSAT or third-party tools for management (no web UI)
  - - DNS server requirement conflicts with existing Unbound setup
  - - overkill unless Windows domain integration is specifically needed
- Replacement path if the directory is ever swapped for Kanidm: LDAP→Kanidm sync over `syncprov` (overlay already loaded here) plus Kanidm's read-only LDAPS gateway for the consumers that stay on LDAP — see SSO under direct access.

## APT cache

- **[apt-cacher-ng](https://hub.docker.com/r/sameersbn/apt-cacher-ng)** (selected)
  - <https://github.com/sameersbn/docker-apt-cacher-ng>
  - <https://github.com/gnzsnz/apt-cacher-ng>

## PyPI cache

- ~~**[proxpi](https://github.com/EpicWink/proxpi)**~~ (replaced with Angie proxy_cache)
  - <https://hub.docker.com/r/epicwink/proxpi>
  - Periodically got stuck, required manual restart; no healthcheck or watchdog
- <https://github.com/EpicWink/proxpi#alternatives> — alternatives list maintained by proxpi author:
  - <https://github.com/your-tools/simpleindex> — URL router to multiple indices; no caching without custom plugins; no official Docker image
  - <https://github.com/pypa/bandersnatch> — full PyPI mirror (manual sync, not on-demand proxy); no official Docker image; disk-heavy (entire PyPI mirror)
  - <https://github.com/devpi/devpi> — full index server with on-demand mirroring, caching, user indexes, replication; heavyweight (DB backend); no official Docker image (30+ fragmented community images); overkill for simple cache
  - <https://github.com/pypiserver/pypiserver> — serves local packages, redirects to PyPI for missing packages (pip fetches directly — no bandwidth savings); actively maintained (v2.4.1, Feb 2026); official Docker image `pypiserver/pypiserver`; no caching of proxied packages
  - <https://github.com/anthraxx/dumb-pypi> — static site generator for package index; no proxy, no caching, no server; not applicable
  - <https://pypi.org/project/pypi-cloud/> — hosted/managed service; private index is paid; no clear proxying support; not self-hostable
  - <https://github.com/whoatemybutter/pypiprivate> — serves local/S3 packages only; no proxy to PyPI; not applicable
  - <https://github.com/pulp/pulpcore> — generic content repository (RPM/deb/Python/etc.); proxying but no caching; requires Redis + Postgres + API + workers; massively overkill
  - <https://github.com/wolever/pip2pi> — manual sync of specific packages; no proxy; not applicable
  - <https://github.com/danihodovic/nginx_pypi_cache> — nginx proxy_cache for PyPI; lightweight; repo appears defunct (404); approach is sound and can be implemented as custom nginx/Angie config
  - <https://github.com/jcsalterego/flask-pypi-proxy> — explicitly unmaintained; no cache size limit; not applicable
  - <https://docs.python.org/3/library/http.server.html> — stdlib static file server; no proxy; not applicable
  - Apache with mod_rewrite + mod_cache_disk — would work but adds Apache to the stack (not currently used)
  - <https://gemfury.com> — hosted/managed; private index is paid; unclear proxy support; not self-hostable
  - **[Angie proxy_cache](https://en.angie.software/angie/)** (selected) — reused existing Angie `web-internal` container with `proxy_cache` to pypi.org; eliminates proxpi container; nginx proxy_cache is battle-tested with no Python process to hang; `python-cache.${SHOGGOTH_DOMAIN}` network alias on `web-internal` service; `/index/` proxies to `https://pypi.org/simple/` with `sub_filter` rewriting file URLs to `/files/`; `/files/` proxies to `https://files.pythonhosted.org/` with 30-day cache; PEP 691 JSON content types handled via `sub_filter_types`
- Additional alternatives found via broader search (not on proxpi's list):
  - <https://github.com/SENYSENYSENY16/PROKKI> — lightweight PyPI reverse proxy cache written in Haskell; Docker image `ghcr.io/senysenyseny16/prokki`; actively maintained (v0.2.15, Jan 2026); BSD-3-Clause; config via `config.toml` (host, port, cache dir, multiple upstream indexes); 16 stars; 0 open issues; purpose-built for the exact use case (caching proxy between pip/uv/poetry and PyPI); supports multiple upstream indexes simultaneously (PyPI, PyTorch CUDA wheels, etc.); pip connects via `PIP_INDEX_URL=http://<host>:<port>/<index_name>/simple`
  - <https://github.com/LIVEHL/AIMIRROR> — multi-source download accelerator (PyPI, Docker Hub, CRAN, HuggingFace); Docker image `ghcr.io/livehl/aimirror:latest`; actively maintained (v0.3.4, Mar 2026); MIT; 212 stars; LRU cache eviction with configurable max size (default 100 GB); parallel chunked downloading for large files; content rewriting for transparent proxying; FastAPI-based (Python); more complex than needed for pure PyPI caching; `/stats` endpoint for cache monitoring
  - <https://github.com/sonatype/nexus-public> (Nexus Repository CE) — enterprise artifact repository manager; official Docker image `sonatype/nexus3` (100M+ pulls); supports PyPI proxy repository with caching; free Community Edition; actively maintained; heavyweight (2-3 min startup, multi-format: Maven, npm, Docker, PyPI, NuGet, etc.); overkill for PyPI-only caching but viable if multi-format artifact management is desired
  - <https://jfrog.com/artifactory> (Artifactory OSS) — enterprise binary repository manager; official Docker image `releases-docker.jfrog.io/jfrog/artifactory-oss`; supports PyPI remote repository with caching; free OSS edition (limited features); actively maintained; heavyweight; overkill for PyPI-only caching
  - <https://inedo.com/proget> (ProGet) — multi-format package manager with PyPI proxy feed; Docker installation supported; actively maintained by Inedo; commercial licensing required (no free edition); overkill for PyPI-only caching
  - <https://github.com/mardiros/pyshop> — Pyramid-based PyPI caching proxy; Docker image `mardiros/pyshop`; requires PostgreSQL/MySQL; archived (Dec 2021); unmaintained; not viable
  - <https://github.com/NATHANVAUGHN/MYPYPI> — lightweight pull-through PyPI cache; includes Dockerfile but no pre-built image; archived (May 2023); unmaintained; not viable
  - <https://github.com/marksholund/pynexus> — FastAPI-based PyPI caching proxy with metadata TTL and ETag support; no Docker image; 0 stars; unproven; not viable
  - <https://github.com/timreynolds/vouch> — multi-format registry proxy (PyPI, npm, Maven, RubyGems, crates.io, Go); supports file/memory/S3/GCS/Azure cache backends; no pre-built Docker image; 3 commits total; extremely early stage; not production-ready
  - <https://github.com/GUYSKK/WEBSITE-MIRROR> — nginx-based PyPI/npm mirror with proxy_cache; Docker image `guyskk/pypi-mirror:latest-amd64`; 7 commits, 1 star; only amd64; very low activity; essentially same approach as nginx_pypi_cache / custom Angie config
 - <https://github.com/PEDIA/REPOCACHE> — universal caching repository (PyPI, Maven, npm, yum, rustup); no Docker image; last release Feb 2021; inactive; not viable
  - <https://github.com/Daneb255/pkggate> — supply-chain security proxy for PyPI (PEP 691); Docker image `ghcr.io/daneb255/pkggate`; does NOT cache package files — only caches threat intelligence; not a caching proxy; not applicable

## Docker

### Security

- <https://github.com/Tecnativa/docker-socket-proxy>

### cache (mirroring proxy)

- **[Zot](https://github.com/project-zot/zot)** (selected, `ghcr.io/project-zot/zot:latest`)
  - OCI-native distribution server with pull-through sync extension
  - Single instance handles all upstream registries (docker.io, ghcr.io, gcr.io, quay.io, mcr.microsoft.com, codeberg.org, docker.gitea.com, docker.angie.software, public.ecr.aws) via `sync` extension with on-demand mode
  - Containerd and Docker talk to Zot via standard OCI distribution API (`/v2/`)
  - PVC-backed local storage for cached layers
  - + OCI-native — no MITM TLS interception, no CA certificate distribution needed
  - + compatible with both containerd (k3s) and Docker daemon as clients
  - + single instance replaces 9 upstream registry mirrors (one per registry)
  - + lightweight Go binary (~50MB image), minimal resource usage
  - + tag regex filters per upstream to limit cached artifacts
  - + no init containers or certificate generation required
  - - no built-in Prometheus metrics (OTel tracing available)
  - - sync extension caches on first pull (cold start for new images)
  - - containerd falls back to upstream registries if the cache is unavailable (see note below)
  - - `onDemand` sync mode can hang the docker client silently during the upstream fetch — no progress indication while the manifest/layer is being pulled from the source registry, so it is not clear whether the pull is stuck or downloading
  - - first pull of an image fans out to the configured upstream registries, leaking the requested image name (and pull time) to external parties via upstream access logs
  - - containerd pull timeout is enforced even when an active download is progressing — slow links truncate in-progress layer fetches
- ~~**[docker-registry-proxy](https://github.com/rpardini/docker-registry-proxy)**~~ (removed)
  - MITM HTTPS proxy that intercepts TLS connections to upstream registries
  - Replaced because: MITM approach is incompatible with containerd — containerd validates TLS certificates and OCI image layer integrity, causing pull failures when a proxy re-signs layers with a different CA
  - Required distributing a custom CA certificate to all clients (containerd, Docker daemon)
  - One nginx instance per upstream registry, plus init containers for certificate generation
  - Port 3128 (squid proxy convention)
  - Does not work with containerd (and kubernetes).
- <https://distribution.github.io/distribution/> (CNCF Distribution)
  - The reference OCI registry implementation; can be configured as pull-through cache with `proxy.remoteurl`
  - + CNCF graduated project, widely deployed, battle-tested
  - + native OCI distribution API — same as Zot, fully containerd-compatible
  - + Prometheus metrics endpoint built-in
  - - one instance per upstream registry (no multi-upstream sync extension)
  - - 9 separate deployments needed for shoggoth's upstream registries vs 1 for Zot
  - - pull-through mode is less actively maintained than Zot's sync extension
  - **Per-upstream setup pattern** (each upstream = its own Distribution instance):
    - one `config.yml` per upstream with `proxy.remoteurl: https://<upstream>`, optional `proxy.username` / `proxy.password`, a storage backend (`filesystem` / `s3` / `azure` / `gcs`), and an HTTP listener
    - per upstream: PVC + Service + ConfigMap + Deployment ≈ 4 k8s objects; shoggoth's 9 upstreams → ~36 objects vs ~6 for Zot
    - containerd mirror wiring: one `endpoint = ["https://registry-<n>.s.local:<port>"]` block per upstream in `shoggoth/k3s/registries.yaml` (one host port per upstream, 5000–5008)
    - the community Helm chart (`oci://registry-1.docker.io/library/registry` or `helm/charts`) and Kustomize bases can compress per-registry boilerplate, but the N-deployments shape remains
  - **Operational deltas vs Zot:**
    - - per-registry resource footprint (typical ~256 Mi memory request + 1 PVC each) → aggregate ~2 Gi memory + 9 PVCs vs Zot's 256 Mi + 1 PVC
    - - per-registry host networking: each upstream needs its own port, Service, NetworkPolicy, and TLS cert → N× the surface area
    - - per-upstream credentials must be embedded in `config.yml`; rate-limited upstreams (docker.io anonymous pulls, ghcr.io without a PAT) require explicit `proxy.username` / `proxy.password` or pulls fail with 401/429
    - - same information-leak shape as Zot's `onDemand` sync on cache miss — phoning home to the configured upstream; with N upstreams the noise surface during broad pulls is wider
    - - no equivalent of Zot's `cleanup-sync-staging` init container (Distribution does not maintain an internal sync staging tree)
    - - mirror config is client-side: each of shoggoth's pull clients (k3s containerd, outer Docker daemon, inner DinD daemon) needs 9 per-host entries — 27 total vs Zot's 3
  - **Migration cost from Zot:** the `urls: [...]` list in `shoggoth/k3s/registry.yaml` does not translate directly; the 9 sync entries become 9 separate `proxy.remoteurl` blocks, the `gc` / `retention` settings move to Distribution's `storage.gc` / `storage.maintenance` keys, and the `ui` / `search` extensions have no built-in equivalent (would need a separate UI deployment)
- <https://docs.docker.com/docker-hub/image-library/mirror/#run-a-registry-as-a-pull-through-cache>
  - Docker's official documentation on pull-through cache mirroring
  - Notes: "Only the central Hub can be mirrored" (applies to Docker Hub's built-in mirror feature, not to third-party registries)
- <https://github.com/spegel-org/spegel>
  - Peer-to-peer OCI registry for Kubernetes — nodes share cached images via P2P
  - + eliminates external registry dependency entirely — images distributed across cluster nodes
  - - requires multi-node Kubernetes cluster (k3s single-node has no peers)
  - - does not cache upstream registries — only redistributes already-pulled images
- <https://github.com/goharbor/harbor>
  - CNCF Incubating; full-featured container registry with pull-through replication
  - Pull-through cache supports Docker Hub, AWS ECR, GCR, GHCR, Quay, Harbor, JFrog Artifactory
  - Native OCI distribution API — fully containerd-compatible
  - + mature enterprise features: RBAC, vulnerability scanning (Trivy), image signing (Cosign/Notary), replication policies, retention policies, audit logs, project quotas
  - + Prometheus metrics endpoint built-in
  - + active CNCF project, broad community and adoption
  - - heavyweight footprint: Postgres + Trivy + Notary + jobservice + core + portal + log ≈ 6–8 containers per deployment
  - - overkill for shoggoth's cache-only use case — RBAC, scanning, signing are unused overhead
  - - one proxy cache per upstream per project — more granular than Zot but more moving parts than the single Zot instance
  - - higher resource usage: dedicated compute for scanner, jobservice, and Postgres
- <https://github.com/uber/kraken>
  - Uber's P2P Docker registry, production-proven at Uber scale
  - P2P image distribution — nodes share already-pulled images across peers
  - + eliminates external registry dependency for already-cached images
  - - requires multi-node cluster (same single-node limitation as Spegel)
  - - does not cache upstream registries — only redistributes already-pulled images
  - - upstream activity has slowed (originally uber/kraken); maintenance cadence is uncertain

- <https://github.com/quay/quay>
  - Two distinct sync mechanisms, easily confused: the **proxy cache** (`FEATURE_PROXY_CACHE`, per-organization *Remote Registry* setting) is a true pull-through — on-demand fetch on client pull, layers cached and served in parallel, refresh when the upstream digest changes, cached copy served within the configured staleness period when the upstream is down; **repository mirroring** (`POST /api/v1/repository/{repository}/mirror`, `sync_start_date` / `sync_interval` / glob `root_rule`) is scheduled stateful replication by a worker, not pull-through
  - + LDAP/OIDC auth, robot accounts, Clair scanning, quotas, audit logs — the security surface Zot deliberately lacks
  - - Flask app + PostgreSQL + Redis + object storage vs Zot's single Go binary; operator path needs OLM, batteries-included assumes OpenShift + NooBaa/ODF
  - - one cache organization per upstream with an extra URL path segment (`<quay>/<org>/<ns>/<image>`): shoggoth's 9 upstreams → 9 orgs and 27 client rewires vs Zot's 1 endpoint / 3
  - - anonymous users cannot pull uncached images through the proxy cache — every current pull (containerd, Docker, DinD, runner pods) is unauthenticated
  - Red Hat builds quay itself on konflux-ci — the two ecosystems are coupled (see CI/CD factory)

### Containerd mirror fallback behavior

When a mirror endpoint is configured in `registries.yaml`, containerd tries the
mirror first. If all mirror endpoints fail, containerd unconditionally falls back
to the original upstream registry. This fallback is hardcoded in the CRI plugin
source and cannot be disabled via `registries.yaml` or `hosts.toml` configuration.

Consequence: if the Zot cache is down, containerd pulls directly from upstream
registries (docker.io, ghcr.io, etc.) bypassing the cache entirely. There is no
configuration-only way to make pulls fail when the cache is unavailable.

Possible mitigations (none currently implemented):
- Node firewall rules blocking outbound HTTPS to upstream registry IPs — fragile
  (IPs change), may break non-container traffic to those hosts
- DNS override pointing upstream registry domains to an unreachable address —
  breaks all DNS resolution for those domains, not just containerd

## Docker registry

- **[distribution](https://github.com/distribution/distribution)** (selected)
  - <https://distribution.github.io/distribution/>

## DNS

- **[standalone CoreDNS](https://coredns.io/)** (selected, `dns`)
  - Single CoreDNS deployment handles both domain aliasing and DNS blacklisting
  - `hosts` plugin loads StevenBlack/hosts blocklist (returns 0.0.0.0 for blocked domains)
  - `rewrite` plugin maps `*.s.local` → `*.shoggoth.svc.cluster.local`
  - `forward` plugin sends non-rewritten queries to K3s CoreDNS (10.43.0.10)
  - ClusterIP 10.43.0.53 (same IP WireGuard pushes to VPN clients via INIT_DNS)
  - + single DNS service replaces both Unbound and coredns-custom ConfigMap
  - + avoids modifying K3s CoreDNS (no `coredns-custom` ConfigMap in `kube-system`)
  - + `hosts` plugin uses hash-based O(1) lookups — handles 150k+ entries at sub-ms latency
  - + `hosts` plugin auto-reloads blocklist file every 1h (configurable)
  - + standalone lifecycle — `make down` cleanly removes from shoggoth namespace
  - - returns 0.0.0.0 for blocked domains (not NXDOMAIN) — client connects to null address
  - - blocklist is a git submodule that Pass 0 of `deploy.yml` copies locally; `make up` never refreshes it, so a clone is only as current as its last `git submodule update --remote`

### Blocklist sources

The `hosts` plugin reads standard hosts-format files (`0.0.0.0 domain.com`).
Any hosts-format blocklist works. Selected and alternatives:

- **[StevenBlack/hosts](https://github.com/StevenBlack/hosts)** (selected)
  - ~140-170k entries, daily updates, curated from multiple upstream sources
  - Unified hosts file with optional extensions (gambling, porn, social, fakenews)
  - Download: `https://raw.githubusercontent.com/StevenBlack/hosts/master/hosts`
  - + most popular hosts blocklist (60k+ GitHub stars), well-maintained
  - + clean format, no comments in host entries, CoreDNS-compatible out of the box
- <https://github.com/badmojr/1Hosts>
  - ~110-130k entries, daily updates, three tiers (Lite/Pro/Xtra)
  - Download: `https://badmojr.github.io/1Hosts/hosts/Pro.txt` (hosts format)
  - + smaller than StevenBlack with similar coverage
  - + actively maintained, good false-positive response time
- <https://github.com/AdguardTeam/AdGuardSDNSFilter>
  - ~60-80k entries, daily/weekly updates
  - Download: `https://adguardteam.github.io/AdGuardSDNSFilter/Filters/filter.txt` (AdBlock syntax — needs conversion)
  - + well-maintained by AdGuard team
  - - not hosts format; needs conversion script or hosts-format variant
- <https://block.energized.pro/>
  - Multiple tiers: Spark (~15MB), Blu (~35MB), Ultimate (~75MB)
  - Download: `https://block.energized.pro/{variant}/formats/hosts.txt`
  - + largest available blocklists, multiple granularity levels
  - - very large files may increase CoreDNS memory usage significantly
- <https://pgl.yoyo.org/adservers/>
  - ~3.5-4k entries, weekly updates, Peter Lowe's list
  - Download: `https://pgl.yoyo.org/adservers/serverlist.php?hostformat=hosts`
  - + minimal, low false-positive rate, good baseline
  - - much smaller than other options — limited coverage
- <https://oisd.nl/>
  - ~200k+ entries, multiple updates per week
  - Download: `https://small.oisd.nl/hosts.txt` or `https://big.oisd.nl/hosts.txt`
  - + very comprehensive, frequently updated
  - - hosts format availability may change (project shifted to other formats in 2024)

### ~~Unbound~~ (removed)

Previously provided DNS blacklisting and stub-zone forwarding to CoreDNS.
Replaced by standalone CoreDNS (`dns`) which handles both functions.

- <https://hub.docker.com/r/mvance/unbound/>
  - Was used for DNS blacklist (NXDOMAIN for ad domains) and stub-zone to CoreDNS
  - Replaced because: Unbound cannot do DNS name rewriting (DNAME-like wildcard CNAME synthesis in redirect zones produces wrong results), requiring a separate CoreDNS layer anyway — two DNS servers for what one can do

### Domain aliasing (historical)

Shoggoth services use `*.s.local` hostnames that must resolve to K8s internal
service names (`*.shoggoth.svc.cluster.local`). This requires DNS name
rewriting — transparently mapping `grafana.s.local` to
`grafana.shoggoth.svc.cluster.local` so VPN clients can reach internal K8s
services by their external hostnames.

Approaches evaluated (standalone CoreDNS selected, others rejected):

- coredns-custom ConfigMap (K3s built-in CoreDNS)
  - Rewrite rules injected into K3s CoreDNS via `coredns-custom` ConfigMap in `kube-system` namespace
  - + fewer moving parts (no extra pod)
  - - modifies K3s system component — couples shoggoth DNS to K3s CoreDNS lifecycle
  - - `make down` must explicitly clean up `coredns-custom` from `kube-system`
  - - K3s CoreDNS restart required after applying custom ConfigMap
- Unbound `local-data` / `local-zone` — not viable for name rewriting
  - `local-data` with per-subdomain A records (e.g., `grafana.s.local. A 10.43.0.xx`) works but returns IP addresses, not rewritten names; requires manual per-service entries and IP maintenance
  - `local-zone: "s.local." redirect` with wildcard CNAME (`*.s.local. CNAME *.shoggoth.svc.cluster.local.`) produces wrong results: Unbound uses DNAME-like concatenation (RFC 6672) in redirect zones, so `grafana.s.local` resolves to `grafana.s.local.shoggoth.svc.cluster.local.` instead of `grafana.shoggoth.svc.cluster.local.`
  - Confirmed by reading Unbound source (`local_data_answer()` at localzone.c:1522, wildcard synthesis at lines 1634-1644)
- Wildcard A record — not viable
  - Unbound `local-data: "*.s.local. A <IP>"` returns a single IP for all `*.s.local` queries
  - Eliminates DNS-level name rewriting entirely — requires Ingress Controller with per-service Ingress resources and TLS termination
  - Changes the routing model: all `*.s.local` queries resolve to the same IP, breaking direct K8s service access
- dnsmasq / Pi-hole — not viable for name rewriting
  - dnsmasq `address=/.s.local/<IP>` only returns A records (IP addresses), cannot rewrite DNS names
  - Same limitations as wildcard A record approach

### Dynamic DNS injection from Docker

Current setup uses static records rendered once by the bringup container.
Adding/removing services requires editing the template and re-deploying.
Dynamic injection would allow Docker containers to register their own DNS
records on start/stop.

- <https://github.com/nginx-proxy/docker-gen> + **[Dnsmasq](https://thekelleys.org.uk/dnsmasq/doc.html)**
  - docker-gen watches Docker events (`start`, `stop`, `die`), generates dnsmasq hosts file from Go template
  - dnsmasq auto-reloads via `--hostsdir=` (inotify-like, no restart or signal needed)
  - wildcard subdomains work natively: `address=/.s.local/172.20.0.80`
  - + lightest option (~50MB alpine image for dnsmasq, ~20MB for docker-gen)
  - + no restart, no signal, truly zero-downtime record updates
  - - no DNS name rewriting (only returns IP addresses)
  - - docker-gen template needs writing and maintaining
- <https://github.com/nginx-proxy/docker-gen> + CoreDNS
  - docker-gen generates hosts file for `hosts` plugin + rewrite rules for aliasing
  - + keeps CoreDNS, existing blacklist format, existing rewrite rules
  - - docker-gen template needs writing and maintaining
- <https://coredns.io/> + <https://etcd.io/> (etcd plugin)
  - CoreDNS reads DNS records from etcd dynamically; a bridge process writes records on container events
  - + truly dynamic — no file regeneration, no restarts, etcd API is simple (HTTP PUT/DELETE)
  - + CoreDNS is production-grade (used by Kubernetes)
  - - adds significant complexity (etcd cluster + CoreDNS + bridge process) for ~10 services
  - - no native Docker watcher — needs custom bridge
- <https://github.com/mageddo/dns-proxy-server>
  - standalone DNS server that natively reads Docker container names/hostnames
  - + zero configuration — auto-discovers containers, wildcard hostname support
  - + solves `host.docker` to Docker host IP, simple web UI
  - - Java-based (heavy JVM footprint), less mature, no ad-blocking, no DNSSEC
- **[Pi-hole](https://pi-hole.net/)** + docker-gen
  - Pi-hole runs dnsmasq/FTL under the hood; combines DNS serving + ad-blocking in one tool
  - docker-gen writes to `/etc/pihole/custom.list` (hosts format) or dnsmasq snippets to `/etc/dnsmasq.d/`, then SIGHUPs FTL
  - wildcard subdomains work natively: `address=/.s.local/172.20.0.80`
  - + built-in ad-blocking with web UI for DNS query log and blacklist inspection
  - + well-maintained Docker image (`pihole/pihole`)
  - + SIGHUP reloads custom.list without restart (not inotify-like, but fast)
  - - heavier than plain dnsmasq (PHP web UI, FTL daemon, lighttpd — ~100MB image)
  - - another web UI to manage alongside Angie and wg-easy
- Docker network aliases
  - `aliases` in compose network definitions, resolved by Docker's embedded DNS (127.0.0.11)
  - + already built into Docker, fully automatic, zero extra software
  - - only works for containers on the same Docker network — VPN clients cannot reach 127.0.0.11

## AI

### Model server

- **[LocalAI](https://github.com/mudler/LocalAI)** (selected)
  - <https://hub.docker.com/r/localai/localai>
- <https://hub.docker.com/r/ollama/ollama>
  - <https://github.com/jameschrisa/Ollama_Tuning_Guide>
  - <https://deepwiki.com/ollama/ollama/4.6-quantization>

### Memory

- **[basic-memory](https://basicmemory.com)** (selected)
  - <https://docs.basicmemory.com/reference/docker>
- <https://github.com/smaramwbc/statewave> (Apache-2.0)
  - Postgres+pgvector + LiteLLM; compile-then-bundle determinism; signed ULID-addressable receipts (`POST /v1/receipts/{id}/replay`); sensitivity labels + policy engine; MCP connector + GitHub/Slack/Notion/Gmail/n8n/Zapier/Markdown connectors
  - + strongest **provenance and determinism** in this category — same query + same time → same bytes
  - + CPU-only API (no GPU), self-hosted on the user's Postgres
  - + REST + Python/TS SDKs; Apache-2.0; Docker Hub `statewavedev/statewave`
  - + receipt/replay model fits `shoggoth.py`'s existing `Update basic memory with any new information` post-step as an auditable decision log
  - - compile-then-bundle model reshapes the write path the agent uses today
  - - no UI surface advertised; relies on operator-built UI or external MCP clients
  - - separate Postgres+pgvector cluster adds an ops surface shoggoth doesn't have today
- <https://github.com/caura-ai/caura> (Apache-2.0, formerly MemClaw)
  - FastAPI + Postgres 16 + pgvector + optional Redis; native MCP at `/mcp` (Streamable HTTP); hybrid search (semantic + keyword + 2-hop knowledge graph); 8-status lifecycle (`candidate → staged → active`, plus `rejected/quarantined/stale/deprecated`); contradiction detection + crystallization; trust tiers and `scope_agent`/`team`/`org` governance
  - + by far the most sophisticated governance and contradiction control in this category
  - + native MCP at `/mcp` slots into LiteLLM the same way basic-memory does
  - + Apache-2.0, GHCR images, air-gappable
  - - fleet-shaped (cited production reference: 300+ agents, 26k+ memories); shoggoth currently has ~1 agent (`shoggoth.py`) — most fleet features are unused
  - - reads more naturally as the source-of-truth for *many* agents than as the persistent notes of one
  - - OSS UI is the MCP/API only; the graph/timeline inspectors live in the Cloud tier
- <https://docs.cognee.ai/> (Cognee, Apache-2.0)
  - Python SDK (`pip install cognee`) plus MCP server; first-party integrations with Claude Code, Cursor, Codex, LangGraph, OpenAI Agents SDK; hosted platform at `platform.cognee.ai`
  - + explicit MCP support slots cleanly into the LiteLLM MCP gateway shoggoth already runs
  - + Apache-2.0, well-marketed in the AI-agent-memory space
  - - OSS release does not advertise a bundled UI / visualization — same observation gap as basic-memory
  - - the hosted "platform" appears to gate the UI behind Cloud, which is not shoggoth's open pattern
  - - default ingest pipeline requires an LLM call — couples memory writes to model availability
- <https://github.com/letta-ai/letta> (Letta, Apache-2.0; former MemGPT)
  - Self-improving agent whose memory, identity, and capabilities evolve with experience; npm-installable agent (`@letta-ai/letta-code`); Postgres-backed server
  - + most established research pedigree in the agent-memory category
  - + Apache-2.0
  - - merges memory layer into the agent runtime — shoggoth's `basic-memory` is intentionally decoupled from the agent runtime
  - - homepage does not advertise a UI for inspecting memory contents — humans would still read memory via API
  - - npm-first delivery shape is a mismatch for shoggoth's Python/Kestra pipeline
- <https://github.com/doobidoo/mcp-memory-service>
  - very sloppy
- <https://github.com/rohitg00/agentmemory>
  - no docker
- <https://github.com/Gentleman-Programming/engram>
  - always keeps local database
- <https://github.com/MemPalace/mempalace>
  - hype
- <https://github.com/volcengine/OpenViking>
  - requires llm

### Context compression

Tools that shrink the token volume flowing into/out of the LLM gateway
(`shoggoth/k3s/litellm.yaml`, currently `ghcr.io/berriai/litellm:v1.102.0`)
or the agent runtime. Two integration shapes exist:

- **Sidecar / proxy in front of LiteLLM** — sits between every
  LiteLLM request and the upstream provider, so every model shoggoth
  routes through gets compressed uniformly. Affects *all* clients
  (Qwen Code, `shoggoth.py` agent, MCP servers, any future code agents).
- **Inline / SDK in the agent runtime** — wraps individual agent
  calls; more granular but requires code changes per call site and
  breaks when new agents (or other tools) are added.

shoggoth's value proposition (LiteLLM as the single LLM gateway) makes
the sidecar shape the natural integration point: one deployment covers
every consumer, no per-client rewiring, and the same compression policy
applies to ad-hoc operator sessions via `ANTHROPIC_BASE_URL` /
`OPENAI_BASE_URL` redirects through LiteLLM.

Common to all candidates: they claim 20–95% input token reductions and
~5–75% output token reductions, run locally, do not call out to
third-party models for compression, and preserve prompt-cache prefixes
(Anthropic `cache_control` markers are explicitly excluded from
rewriting). None are currently deployed in shoggoth — selection is a
follow-up decision.

- **[Headroom](https://github.com/headroomlabs-ai/headroom)** (selected, Apache 2.0)
  - <https://docs.litellm.ai/docs/proxy/headroom>
  - Deployed in-cluster as a headroom Service + Deployment in
    `shoggoth/k3s/headroom.yaml`; wired as a `pre_call` guardrail in
    `shoggoth/k3s/litellm.yaml` (in the `litellm-templates` ConfigMap
    under `guardrails:`). Model cache lives on a `headroom-cache` PVC
    (`/data` → `HF_HOME=/data/huggingface`) so the Kompress-v2-base
    + Rust-core embedder + ONNX runtime survive pod restarts.
    `default_on: false`; opt-in per key via the LiteLLM virtual-key
    admin API (`POST /key/generate` with `"guardrails":
    ["headroom-compression"]`) or per request via the
    `guardrails`/`litellm_metadata.guardrails` body field. Bypass:
    `x-headroom-bypass: true`. Headroom Service endpoints are awaited
    by the litellm `wait-bootstrap` init container before the litellm
    pod becomes Ready, so the first request after a cold start does
    not race headroom's model download. That init container runs after
    `render-config`, which holds the native `secretKeyRef` dependency on
    the two Secrets litellm needs — so the poll's budget only starts once
    they exist.
  - **Image pin:** `ghcr.io/headroomlabs-ai/headroom:code-nonroot-4630602`
    (short-SHA pin to the most recent `code-nonroot` build;
    v0.41.0 / 2026-10-14). Headroom does **not** publish semver
    image tags — the docs' `<version>` placeholder form does not
    exist in the registry. Only moving aliases (`latest`, `nonroot`,
    `code-nonroot`, ...) and short-SHA pins are published. The
    `code` extra adds tree-sitter for AST-aware code compression,
    which is the dominant traffic shape for shoggoth's `shoggoth.py`
    agent (PR review, code generation, the `commands/pr_update.py`
    review-comment flow). To upgrade, bump the SHA in
    `shoggoth/k3s/headroom.yaml` and rerun `make up`; the latest
    SHA is on
    <https://github.com/headroomlabs-ai/headroom/pkgs/container/headroom>.
  - Local compression layer for tool outputs, logs, files, RAG chunks, and
    conversation history; ships as a Python library, a TS SDK, a CLI, a
    drop-in `headroom proxy --port 8787`, an MCP server
    (`headroom_compress`, `headroom_retrieve`, `headroom_stats`), and a
    `headroom wrap` command for Claude Code / Codex / Grok / Copilot CLI
    / Cursor / Aider / OpenCode / Cline / Continue / Goose / OpenHands
  - Native LiteLLM integration as a **`pre_call` guardrail**
    (<https://docs.litellm.ai/docs/proxy/headroom>): registered in
    `config.yaml` under `guardrails:`, gated per-key, per-request, or
    globally via `default_on: true`; LiteLLM v1.92.x+ is required, and
    shoggoth already runs v1.102.0
  - Rust core + Python wrapper; published image
    `ghcr.io/headroomlabs-ai/headroom:latest` (Dockerfile in repo); one
    line for the sidecar: `headroom proxy --host 0.0.0.0 --port 8787`
  - Compression pipeline: `CacheAligner` (never rewrites
    `cache_control`-marked messages) → `ContentRouter` (Magika-based
    type detection) → `SmartCrusher` (JSON) / `CodeCompressor`
    (tree-sitter AST for 8 languages) / `Kompress-v2-base` (HF text
    model) → CCR (Compress-Cache-Retrieve) so the model can re-pull
    original bytes via `headroom_retrieve`
  - **Live-zone compression** keeps the frozen prefix byte-identical so
    Anthropic prompt-cache hits still apply; **output shaper**
    (`HEADROOM_OUTPUT_SHAPER=1`) appends a terseness hint to the system
    prompt and downshifts `reasoning_effort` / `thinking.budget_tokens`
    on routine turns (claimed ~31.7% output-token reduction)
  - Cross-agent shared memory across Claude / Codex / Gemini / Grok with
    dedup; `headroom learn` mines failed sessions and writes
    corrections to `CLAUDE.md` / `AGENTS.md` / `GEMINI.md` / `GROK.md`
  - **Reported benchmarks** (run with
    `uv run python benchmarks/index_proof_table.py --seed 20260902`):
    21% on 100-result code search, 57% on SRE incident debugging, 42%
    on codebase exploration, 30% on GitHub issue triage; p50 0.21 ms
    on 10K-token JSON, 1.4 ms at 100K tokens
  - **Reported accuracy**: GSM8K unchanged, TruthfulQA +0.03 (within
    CI), SQuAD v2 97% at 19% compression, BFCL 97% at 32% compression
  - + most active project in the space (~75.5k stars, 3.3k commits,
    Apache 2.0) with first-class LiteLLM support — wire-up matches
    shoggoth's existing guardrail pattern in
    `shoggoth/k3s/litellm.yaml`
  - + one sidecar covers every consumer of `litellm.s.local`; per-key
    opt-in via the existing LiteLLM virtual-key admin API; per-request
    bypass via `x-headroom-bypass: true` for debugging
  - + output shaper reduces the verbose Qwen Code / Claude Code replies
    that dominate shoggoth's `pr_update.py` review-comment turnaround
  - + multi-agent memory + `headroom learn` would slot into the
    `Update basic memory with any new information` post-step that
    `shoggoth.py` already runs after every agent invocation
  - + Kompress-v2-base is HF-published, ONNX-runtime backed, can run
    CPU-only; no GPU requirement
  - - **bypass header is one-way**: `x-headroom-bypass: true` only
    turns compression *off*; cannot enable it inline — must go through
    the guardrail/key/metadata path
  - - **`user`/`system` messages are not compressed by default** — the
    default deployment compresses effectively none of Claude Code's
    `user`-role traffic. Opt-in via
    `HEADROOM_COMPRESS_USER_MESSAGES=1` on the Headroom container
    itself (not in LiteLLM's `config.yaml`), and the option is in a
    single env var shared by every model — coarse for the
    mixed-traffic shape shoggoth has
  - - **Anthropic `cache_control` messages are never compressed** —
    `CacheAligner` rejects them with no override; any request that
    uses prompt caching pays the full prefix cost (still reduces
    everything outside the cache, but the win is bounded by what is
    *not* cache-controlled)
  - - **`pre_call` only** — responses are never compressed; output
    shaping is the separate `HEADROOM_OUTPUT_SHAPER=1` flag
  - - adds one network hop per request to the sidecar, visible as an
    extra `pre-call` step in the LiteLLM Admin UI
  - - `default_on: true` would compress every request, including the
    ad-hoc operator sessions routed through the same proxy — rollout
    docs recommend per-key opt-in; per-key issuance is an additional
    admin workflow
  - - repo is large (Rust + Python + TS workspaces); HF model and
    ONNX runtime add ~hundreds of MB to the sidecar image and require
    AVX2 on x86
- <https://github.com/fkiene/llmtrim> (MPL-2.0)
  - Local MITM-style proxy (modeled on mitmproxy) that compresses
    LLM API requests before they reach providers (OpenAI, Anthropic,
    Google, DeepSeek, Mistral, xAI, Moonshot, Zhipu, Qwen,
    OpenRouter, any OpenAI-compatible endpoint)
  - **No LiteLLM integration** — sits in front of the provider, not in
    front of LiteLLM. Integrations are: a local proxy honoured by
    `HTTPS_PROXY`, language libraries (Rust crate, Python `pip install
    llmtrim`, Ruby gem, Kotlin, SwiftPM, `@llmtrim/js` WASM), an MCP
    server (`llmtrim_compress`, `llmtrim_compress_text`, `llmtrim_stats`),
    a CLI (`llmtrim status`, `llmtrim send`, `llmtrim compress`),
    and a desktop tray app
  - Installs a name-constrained private CA in `~/.llmtrim/` (cannot
    intercept bank/email traffic) and sets `HTTPS_PROXY` in the shell
    environment; daemonised at login
  - **10 compressor stages**: tool-output (lossless template fold +
    log/diff/grep windowing), cache discipline (stabilise invariant
    prefix), BM25+RM3+TextTiling retrieval, tree-sitter
    `skeletonization` (14 languages), JSON minify / TOON / CSV
    encoding, JSON sample down-sampling, dedup, output control
    (Chain-of-Draft + terse instruction + anti-overthink), static
    tool selection + description trim, image downscaling
  - **No model calls** — compression is deterministic and quality-gated
    (each stage re-measured with the provider's real tokenizer; reverted
    if it does not save tokens). Worst case is zero savings — cannot
    raise the bill or break a request
  - **Reported savings** (live A/B across 112 cases): input −31%,
    output −74%, round-trip cost −66% (projected −57% at GPT-4o rates,
    −59% at Claude Sonnet rates). Reported accuracy preserved on
    TruthfulQA, SQuAD v2, BFCL; GSM8K shows −8pp at −71% cost
  - + no model calls in the compression path — no GPU, no HF model,
    no ONNX runtime, single Rust binary, ~5 ms/call
  - + name-constrained private CA (cannot intercept bank/email
    traffic) is a meaningful security improvement over an unrestricted
    MITM proxy
  - + wide library coverage (Rust/Python/Ruby/Kotlin/Swift/JS-WASM)
    means a future shoggoth service written in any of these can embed
    compression directly
  - + published image `ghcr.io/fkiene/llmtrim` (`docker run -d -p
    43117:43117 -v llmtrim-state:/data ghcr.io/fkiene/llmtrim`)
  - + deterministic + quality-gated pipeline means the worst-case
    behaviour is "no change" — safer to enable globally than ML-based
    compressors
  - - **no LiteLLM integration** — to use it with shoggoth, every
    consumer (LiteLLM, MCP clients, the `shoggoth.py` agent, operator
    sessions) would point at llmtrim instead of LiteLLM, and the
    `shoggoth/k3s/litellm.yaml` model-list / virtual-key / cost-tracking
    stack stops being the single source of truth
  - - **MITM CA model** is incompatible with the Anthropic prompt-cache
    design (which relies on the SDK sending exact bytes to the
    endpoint) — would need a separate `anthropic-` shim that bypasses
    the proxy for `cache_control`-marked requests, or accept losing
    prompt caching entirely
  - - **MPL-2.0 file-level copyleft**: the only file affected by
    linking is llmtrim itself; shoggoth's own code is unaffected, but
    it is the only entry in this list with a copyleft licence
  - - smaller project (~245 stars, 690 commits) than Headroom; single
    author, narrower ecosystem
  - - per-developer `HTTPS_PROXY` + CA-trust setup is an additional
    step on every workstation and inside every container (MCP server
    pods, runner pods) that wants to use it — fails closed if the env
    var is not set
- <https://docs.litellm.ai/docs/proxy/headroom> (same project as
  headroom above — first-class LiteLLM guardrail; the relevant
  integration details are folded into the headroom entry)
  - + the only one in this list with first-class LiteLLM guardrail
    support — wire-up matches the existing `guardrails:` mechanism
    in `shoggoth/k3s/litellm.yaml`
  - - same caveats as the headroom entry (no override for
    `cache_control` exclusion, `user`/`system` default exclusion,
    `pre_call`-only, one-way bypass header)
  - - `default_on: true` would compress every request through the
    proxy; the LiteLLM docs recommend per-key opt-in for rollout,
    which adds an admin workflow on top of the existing
    virtual-key issuance

### Other approaches considered

- **LiteLLM built-in callbacks** — LiteLLM ships a `Presidio` /
  `Lakera` / `prompt_injection` callback layer and an OTel exporter
  but no built-in token compressor. The closest built-in is the
  `success_callback` / `failure_callback` hooks in
  `litellm_settings.callbacks` (already used by shoggoth for
  `prometheus` and `otel` in `shoggoth/k3s/litellm.yaml`); these
  observe calls but do not transform the request payload
- **Anthropic prompt caching alone** — shoggoth's LiteLLM config
  does not currently use Anthropic `cache_control` markers; adding
  them reduces cost on repeated prefixes but is a different
  mechanism (it does not reduce the bytes that flow into the model,
  it just bills them at a lower rate). Orthogonal to compression —
  Headroom and llmtrim both preserve cache hits
- **Per-agent `compress(messages)` SDK calls in
  `shoggoth/workflow/shoggoth/agent.py`** — would work
  for the one agent that lives in that file, but every other
  consumer (LiteLLM-routed MCP servers, ad-hoc operator sessions,
  any future code agent) is bypassed. The sidecar shape is the
  single-deployment option; the inline shape is a per-call-site
  refactor
- <https://github.com/microsoft/llmlingua> — Microsoft's prompt
  compressor; research-grade (paper: "LLMLingua: Compressing
  Prompts for Accelerated Inference of Large Language Models"),
  no first-class proxy, no maintenance cadence suitable for a
  production deployment
- <https://github.com/ajndkr/token-compressor> /
  <https://github.com/mangiucugna/json_reducer> — ad-hoc one-off
  compressors without proxy/SDK/MCP shapes; not viable as
  shoggoth infrastructure
- **Provider-side context management** (Anthropic's
  `cache_control` / OpenAI's automatic prefix caching) — reduces
  *cost* but not *bytes sent*; the LLM still spends the same
  forward-pass compute on the same input. Compressors reduce
  both; the two approaches are complementary, not substitutes
- **Self-hosted LLM via LocalAI + reduced context window** —
  `shoggoth/k3s/localai.yaml` already runs LocalAI as the
  embedding / fallback provider; shrinking the model's
  `max_context_len` is a hard cap, not a compressor, and applies
  only to LocalAI-routed requests (not the Ollama / Anthropic
  cloud traffic that dominates `shoggoth-default`)

## Software forge

- **[Gitea](https://gitea.io)** (selected)
- <https://forgejo.org/compare-to-gitea/>

## CI runner

- **[Gitea Runner](https://docs.gitea.com/runner/)** (selected)
  - Runs jobs as ephemeral kubernetes pods (`kubernetes://` labels) — each workflow run is its own pod, scheduled by the cluster; no DinD socket, no privileged container, no per-registry host bind-mount on the runner
  - Job pod template in `shoggoth/k3s/gitea.yaml` (`gitea-runner-templates` ConfigMap) ships the shared `git-cred-bootstrap` sidecar + `init-git-cred-perms` initContainer used by CI and workflow pods so ssh-agent + git-credential-cache are available inside every job pod via `SSH_AUTH_SOCK=/shoggoth/git-cred/ssh_auth_sock`
  - Job pods get `app.kubernetes.io/managed-by: gitea-runner` and the runner's UUID label so the idle cleanup pass can remove orphans; the runner ServiceAccount holds no Role at all — the `gitea-runner-bootstrap-wait` Role that backed its `wait-bootstrap` initContainer is gone, because the runner reaches its own `gitea-runner-token` through a Secret volume mount and the kubelet resolves that dependency natively. No `pods` / `pods/exec` / `pods/log` verbs, no access to other secrets; a runner-pod compromise cannot wipe `ssh-slave-private-key` or `openldap-admin-password`
  - + eliminates the privileged DinD that the Gitea runner previously required (DinD stays in place for Kestra's Docker task runner)
  - + containerd pulls job images via the existing Zot mirror wiring — first cold pull still fans out to upstream registries (see Zot cons), but the runner pod itself is unaffected
  - + job pods share the same persistent `/cache` as sandbox pods and `slave-dind` (the single `shoggoth-shared-cache` PVC in `shoggoth/k3s/shared-cache.yaml`) — pip wheels, ccache, and `CCWS_CACHE` state survive between runs; actions/cache steps reach the runner's cache server via the headless `gitea-runner` Service in this namespace
  - + job pod runs with the project's standard hardening: `runAsNonRoot: true`, `runAsUser: 1000`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault` — same shape as `external-secrets.yaml` and `reloader.yaml`
  - - docker actions, `docker://` steps, and job-container `volumes` / `credentials` are unsupported; such workflows would need a separate DinD runner
  - - secrets/job logs visible to anyone with `get pods` / `get pods/log` in the namespace while a run is active (no DinD boundary)
- <https://github.com/harness/harness>

## CI/CD factory

- <https://github.com/konflux-ci/konflux-ci>
  - Kubernetes-native "software factory" on Tekton: build → test → sign (cosign) → release, with SLSA L3 provenance, SBOMs, hermetic builds, and Conforma policy gates; managed dependency updates (mintmaker), integration tests, staged releases, web UI
  - + supply-chain trust built in rather than bolted on
  - - operator + Tekton + pipelines-as-code + ~8 controllers (integration-service, release-service, image-controller, application-api, internal-services, namespace-lister, ...) plus a pod per build — sized for a shared cluster, not a single node
  - - webhooks documented for GitHub (App), GitLab, and Forgejo — Gitea, shoggoth's forge, is not a documented forge
  - - value is trusted artifacts, the threat model the README defers ("security is non-existent"); shoggoth's release is a single-node `helm upgrade`

## MCP for Gitea

- **[gitea-mcp-server](https://gitea.com/gitea/gitea-mcp)** (selected)
  - <https://hub.docker.com/r/gitea/gitea-mcp-server>

## Git pages

- **[git-pages](https://codeberg.org/git-pages/git-pages)** (selected)
  - <https://git-pages.org/>

## Database

- **[PostgreSQL](https://hub.docker.com/_/postgres)** (selected)

## Project management

- **[Redmine](https://www.redmine.org/)** (selected)
  - <https://hub.docker.com/_/redmine>
  - <https://github.com/topics/redmine-plugin>

### Task management

- **[Redmine](https://www.redmine.org/)** (selected)
  - issue tracking with subtasks, parent-child relationships, time tracking, custom fields, workflows
  - + hierarchical task decomposition (subtasks with arbitrary depth)
  - + cross-project task relations, issue dependencies (blocks/blocked-by via relations)
  - + REST API for integration with Kestra workflows and MCP servers
  - + mature plugin ecosystem (agile boards, Gantt charts, burndown charts)
  - + LDAP authentication via `AuthSourceLdap` (configured in entrypoint)
- [Gitea project boards](https://docs.gitea.com/usage/project-boards/)
  - built-in kanban boards in Gitea, no additional service required
  - + zero infrastructure cost — already deployed as part of the forge
  - + tight integration with issues and pull requests
  - - only flat task structure is supported — no subtask decomposition, no
    parent-child hierarchies, no task dependencies
  - - no time tracking, no custom fields, no cross-project task relations
  - - limited workflow customization (no status transitions, no role-based
    field permissions)
  - - no REST API for board operations (only issue API); Kestra/MCP
    integration would require workarounds

### Redmine webhook plugins

- planned for the next major release -> <https://www.redmine.org/issues/29664>
- <https://github.com/guyinwonder168/redmine_webhook_plugin>
  - only manual triggers work, Zeitwerk naming issues
- <https://github.com/itnode/redmine_webhook>
  - this is a fork, original is archived and does not work with 6.x
  - obscure location (project settings -> enable webhook module -> webhook)
  - not triggered by kanban (<https://github.com/suer/redmine_webhook/issues/4>, <https://www.redmine.org/issues/8757>)

## Workflow/orchestration engine

- **[Argo Workflows](https://github.com/argoproj/argo-workflows)** (selected)
  - + native k8s pods for task execution (no DinD dependency)
  - + eliminated need for DinD socket (security benefit)
  - + simpler architecture for k8s-native workloads
  - + built-in webhook events endpoint (`POST /api/v1/events/{namespace}/{discriminator}`)
  - + `WorkflowEventBinding` CRDs with expr-lang selectors for event routing
  - + supports `hostNetwork: true` and `hostPath` volumes (equivalent to Docker task runner)
  - + `CronWorkflow` CRD for scheduled tasks
  - + `withItems` for iterating over lists (equivalent to Kestra's ForEach)
  - - narrower plugin ecosystem compared to Kestra
  - - no file-based flow loading (flows submitted via API/CRDs)
  - - no built-in webhook signature verification (needs proxy for Gitea's X-Gitea-Signature)
  - - no event deduplication (at-least-once delivery)
  - - webhook event queue default: 16 events, 4 workers (configurable)
- [Kestra](https://kestra.io/docs) (superseded by Argo Workflows)
  - <https://github.com/kestra-io/kestra>
  - + rich plugin ecosystem, webhook triggers, file-based flow loading, OTel
  - + Docker task runner with host socket access (networkMode: host)
  - - k8s task runner requires Enterprise edition (plugin-ee-kubernetes)
  - - Docker task runner needs DinD socket (security concern, requires host volume mount)
- <https://github.com/dagucloud/dagu/>
  - no webhook trigger support in free version
- <https://github.com/StackStorm/st2>
  - an overkill
- <https://github.com/autokitteh/autokitteh> (Apache 2.0, Go+Python)
  - + webhook triggers, Python/Starlark workflows
  - - wraps Temporal (heavy dep), no container execution, no OTel, no file-based workflow loading
- <https://github.com/ovh/utask> (BSD-3, Go)
  - + lightweight (Go+Postgres), YAML templates loaded from dirs, conditional steps/loops
  - - no incoming webhook triggers, no container execution, no OTel
- <https://github.com/hatchet-dev/hatchet> (MIT, Go+TS)
  - + webhook triggers, OTel traces+metrics, concurrency control, fully-featured self-hosted
  - - no container execution (workers are code), no file-based workflow loading,
    requires rewriting dispatcher as a Python/TS worker service (Postgres required)
- <https://github.com/runabol/tork> (MIT, Go)
  - + lightweight (single binary, in-memory broker for standalone), YAML job definitions,
    native Docker/Podman container execution with shell scripts, concurrency control
  - - no incoming webhook triggers (API only, would need adapter), no OTel (basic /metrics only),
    no file-watching (jobs submitted via REST API), workflows are not stored and have to be
    submitted with API calls
- <https://github.com/svix/svix-webhooks> (MIT, Rust)
  - webhook sender/receiver service, not a workflow engine
  - + OTel tracing, retries, signature verification
  - - no workflow/container execution, no file-based config, requires Postgres+Redis
- <https://github.com/adnanh/webhook> (MIT, Go)
- <https://github.com/ncarlier/webhookd> (MIT, Go)
  - no container execution, no concurrency control, no persistence, no OTel
- <https://github.com/dagster-io/dagster> (Apache 2.0, Python+TS)
  - data/ML pipeline orchestrator, not a general workflow engine
  - + Python-based asset definitions, lineage/observability, CI/CD integration
  - - no Docker container execution, no webhook triggers, no OTel, no YAML/file-based workflows,
    Python+TS web UI stack is heavyweight, designed for data pipelines not task dispatch

## Monitoring

### Dashboard

- **[Grafana](https://grafana.com/)** (selected)

### Log aggregation

- **[Loki](https://github.com/grafana/loki)** (selected)

### Tracing

- **[Tempo](https://github.com/grafana/tempo)** (selected)

### Metrics

- **[Victoria Metrics](https://github.com/VictoriaMetrics/VictoriaMetrics)** (selected)

### Host metrics

Collected by the OpenTelemetry Collector's [hostmetricsreceiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/receiver/hostmetricsreceiver) — no dedicated service needed.

### Container metrics

Collected by the OpenTelemetry Collector's [dockerstatsreceiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/receiver/dockerstatsreceiver) — no dedicated service needed.

### Telemetry gateway

- **[OpenTelemetry Collector](https://opentelemetry.io/docs/collector/)** (selected)


## Terminal access

- **[ttyd](https://github.com/tsl0922/ttyd)** (selected)
- <https://github.com/gbasin/agentboard>

## VPN

- **[wg-easy](https://github.com/wg-easy/wg-easy)** (selected)
  - WireGuard VPN server with web management UI; single container, no extra databases
  - + simplest possible WireGuard deployment — web UI for peer management, QR code config
  - + single container (WireGuard + UI), standard WireGuard protocol
  - + INIT_* environment variables allow zero-config first boot
  - + DNS pushed to clients via INIT_DNS, replaces /etc/hosts workflow
  - + no control plane, no relay, no external dependencies — perfect for private LAN where server IP is known
  - + ~4,000 LOC in-kernel WireGuard, formally verified cryptography, no opaque binary blobs
  - - no automatic key exchange or enrollment (peers added manually via web UI)
  - - no NAT traversal / DERP relay — requires direct UDP connectivity
  - - no ACL policies or subnet routing
- <https://github.com/gravitl/netmaker> (Apache-2.0 core, commercial Pro license)
  - WireGuard mesh VPN with orchestrator, web UI, private DNS, and ACLs
  - + mesh topology — peers connect directly, not through a hub
  - + built-in private DNS (CoreDNS integration)
  - + access control lists, OAuth, remote access gateways, Kubernetes support
  - + automatic node enrollment via netclient agent
  - + STUN-based hole punching for NAT traversal
  - - 4+ container deployment (netmaker, netmaker-ui, caddy, mosquitto) vs wg-easy's single container
  - - requires wildcard DNS and static public IP
  - - Pro features (ACLs, OAuth, egress gateways) require commercial license
  - - significantly more complex setup and maintenance for a personal/homelab use case
- <https://github.com/juanfont/headscale> (BSD-3-Clause)
  - Open-source Tailscale coordination server; clients use Tailscale
  - + automatic key exchange and peer enrollment (auth keys)
  - + MagicDNS pushes Unbound through the tunnel — replaces `/etc/hosts` workflow
  - + NAT traversal via STUN + DERP relay fallback
  - + ACL policies, subnet routing (`--advertise-routes`)
  - + single container + SQLite, no extra databases
  - - Tailscale client GUI wrappers on non-Linux platforms are proprietary (networking core is BSD-3-Clause)
  - - coordination server dependency (existing tunnels survive server downtime, but new peers cannot enroll)
  - - DERP relay requires containers on bridge networks to reach host LAN IP, which Docker blocks by default — fundamental blocker for Docker deployments
- <https://github.com/DefGuard/defguard> (AGPL-3.0 core, proprietary client, enterprise license)
  - + per-connection MFA on WireGuard, LDAP/OIDC integration, nftables-based gateway
  - + compliance-oriented (GDPR, HIPAA, PCI-DSS)
  - - multi-container architecture (core, gateway, proxy, avanguard), proprietary desktop/mobile clients
  - - overkill for personal use; MFA on WireGuard is enterprise compliance theater
- <https://github.com/firezone/firezone> (Elastic License 2.0 + Apache-2.0)
  - + well-engineered (Elixir control plane, Rust data plane), WebRTC NAT traversal
  - + OIDC/SSO integration, split-DNS
  - - self-hosting explicitly "not production supported" — app store clients only work with managed Cloud
  - - self-hosters must build their own clients from source (Rust/Swift/Kotlin)
  - - source-available freemium model; self-hosting is second-class experience
- <https://github.com/slackhq/nebula> (MIT)
  - + fully open-source (all platforms, including mobile), single binary, no kernel module
  - + mesh topology with lighthouse discovery, UDP hole punching, built-in DNS
  - + certificate-based auth with groups and firewall rules
  - - different protocol (Noise Protocol Framework), not WireGuard — smaller ecosystem
  - - no automatic enrollment; certificates must be signed and distributed manually
  - - userspace-only (slightly higher latency than kernel WireGuard)

## Secret storage

- **[OpenBao](https://openbao.org/)** (selected)
  - Vault fork (CNCF sandbox, BSL 1.1 → Apache 2.0 after 5 years); single container, integrated Raft storage, built-in web UI
  - Bringup generates/reads secrets via KV v2 API (`bao_get_or_generate` pattern: GET first, generate and PUT on 404)
  - Services continue to consume per-UID bind-mounted rendered files — no HTTP client needed at runtime
  - Root token stored on persistent volume, single unseal key (1-of-1), auto-unseal on container restart via init container
  - Web UI at `openbao.s.local:80` for operators to view, rotate, and manually set secrets (no TLS, Docker network only)
  - ~150MB RAM, single container, no external database
  - + eliminates opaque `auto_secrets/` directory — secrets are queryable, auditable, and no longer scattered across the host
  - + idempotent generation: `bao_get_or_generate` returns existing value if present, making bringup safe to re-run
  - + web UI gives operator visibility into all secrets without host filesystem access
  - + `jq`-based JSON parsing/construction in bringup handles arbitrary secret values (quotes, backslashes, special chars)
  - + inject-once pattern with flag file (`shoggoth-injected`) migrates existing `auto_secrets/` and `private/` files into OpenBao on first boot
  - - seal/unseal ceremony adds operational complexity vs. a plain file store (mitigated by auto-unseal init container)
  - - root token used directly by bringup (no AppRole/restricted policy yet)
  - - BSL 1.1 license with delayed Apache 2.0 conversion (5-year wait)
- <https://github.com/hashicorp/vault> (BSL 1.1 → MPL 2.0 after 5 years)
  - + original project, largest ecosystem of clients, plugins, and integrations
  - + same KV v2 engine, same API — bringup scripts would be identical
  - + dynamic secrets (database credentials, PKI) for future use
  - - BSL 1.1 license with stricter field-of-use restrictions than OpenBao's BSL
  - - seal/unseal ceremony with same operational overhead as OpenBao, no lighter
  - - heavier resource usage (~200-300MB RAM minimum)
- <https://github.com/Infisical/infisical> (MIT core, Enterprise license)
  - + purpose-built secret management with native Kubernetes/Docker integration
  - + web UI, versioning, secret rotation, audit logs, team RBAC
  - + official CLI for `infisical fetch` in bringup scripts
  - - 3+ containers required (API, frontend, database) — ~4GB RAM minimum
  - - features like scanning, PKI, dynamic secrets are unused overhead for shoggoth
  - - runtime API dependency for service injection still has the HTTP client availability problem
- <https://github.com/ansible/ansible> (GPL-3.0)
  - + `ansible-vault` encrypts secrets at rest, simple CLI, no server
  - + can template per-UID secret files with `template` module
  - - no web UI, no API, no runtime access — purely a provisioning tool
  - - `ansible-vault` requires manual password entry or password file on disk
  - - doesn't solve the "where do generated secrets live" problem — just encrypts existing files
- Purpose-built secret store (~500 LOC, single binary)
  - + minimal footprint, exactly shoggoth's needs (generate, get, rotate, web UI)
  - + SQLite-backed, no external database, single container
  - + CLI for bringup (`secret-store generate`, `secret-store get`, `secret-store rotate`)
  - - custom code to maintain, test, and secure — reinventing a subset of what OpenBao provides
  - - no community, no audits, no security advisories
  - - feature scope would creep toward what OpenBao already provides (versioning, access control, audit)
- Per-UID bind mounts only (previous approach, no secret store)
  - + zero infrastructure — just files on disk with correct ownership
  - + no runtime dependency, no network calls, debuggable on host filesystem
  - - `auto_secrets/` directory is opaque — no way to query, audit, or rotate secrets without host access
  - - shared secrets between different-UID services need separate copies with correct ownership
  - - each new service requires UID knowledge and mkdir/chown/chmod boilerplate in bringup
  - - no web UI for operators to view or rotate secrets

## Backup

shoggoth is single-node k3s with stateful PVCs (Gitea repos, Redmine DB+files,
OpenBao KV, Kestra state, basic-memory markdown) and several databases behind
them. A single-layer backup is fragile — the practical posture is layered:
storage-layer snapshots for fast restore, cluster-level for resources+secrets,
app-aware dumps for Gitea/Redmine, and at least one encrypted off-host copy.

### Storage-layer (PV snapshots)

- **[Longhorn](https://github.com/longhorn/longhorn)** (recommended)
  - In-cluster CSI for k3s; per-volume snapshots + S3/NFS backup target; fast per-volume restore
  - + one tool handles provisioning and snapshot/restore — fewer moving parts than a CSI + Velero split
  - + rwx/single-node mode fits shoggoth's topology
  - + snapshots ship to any S3-compatible bucket (B2, Wasabi, MinIO, S3), independent of Velero
  - - backs up PVs only — does not cover Deployments, ConfigMaps, secrets, or Kestra flows
  - - storage class `local-path` is **not** snapshot-capable; migrating PVCs onto a Longhorn StorageClass is required to cover everything
- <https://github.com/openebs/openebs> (Apache-2.0)
  - Mayastor and cstor engines; snapshot+clone stories; more engine choice than Longhorn
  - - more moving parts for the same outcome; smaller community
- <https://github.com/kastenhq/kasten-k10> (free ≤10 nodes / commercial)
  - + richer policy-based orchestration across apps
  - - closed-source platform for the paid tier; smaller on-prem footprint than Velero

### Cluster-level (resources + secrets)

- **[Velero](https://github.com/vmware-tanzu/velero)** (recommended)
  - + exports Deployments, ConfigMaps, Secrets, CRDs, and PVs (via Restic integration or CSI snapshots)
  - + `velero restore --from-backup` is a single command; Kestra flows and Grafana dashboard provisioning become recoverable from versioned archives
  - - **license fence**: confirm current Velero license and release activity after the Vmware/Broadcom ownership change before committing
- <https://github.com/kanisterio/kanister> (Apache-2.0)
  - Generic blueprints for app-aware snapshot/restore
  - - smaller ecosystem; per-app blueprint authoring

### File-level (mounted volumes)

- **[Restic](https://github.com/restic/restic)** (recommended)
  - + client-side encrypted, deduplicated, S3-compatible (B2, Wasabi, Storj, S3, MinIO, Hetzner Storage Box)
  - + single static binary; fits the existing `slave:noble` Argo task runner pattern
  - + automatic pruning/retention; bucket credentials stored in OpenBao
  - + natively orchestratable as new tasks in `main_shoggoth_maintenance.yml`
  - - no GUI; CLI + Restic REST server only
- <https://github.com/kopia/kopia> (Apache-2.0)
  - + GUI client; same encryption/dedup story as Restic
  - - less Docker-deployment culture than Restic
- <https://github.com/borgbackup/borg> (BSD-3-Clause)
  - + battle-tested deduplication; mature ecosystem
  - - newer B2/Wasabi paths less field-tested than Restic's
- <https://github.com/borgbackup/borgmatic> (GPL-3.0)
  - Configuration wrapper for Borg with sensible retention defaults
  - - thin layer over Borg; value is mostly configurability

### Database-aware

- **[pgBackRest](https://github.com/pgbackrest/pgbackrest)** / [Barman](https://github.com/EnterpriseDB/barman)
  - + dedicated Postgres PITR + WAL streaming; reliable incremental restores
  - - confirm DB engine (Postgres / MySQL / MariaDB / SQLite) for Gitea / Redmine / CDash before picking
- <https://github.com/MariaDB/MariaBackup> / [Percona XtraBackup](https://github.com/percona/percona-xtrabackup)
  - Hot backups for MySQL/MariaDB; equivalent PITR story for those engines
- <https://github.com/benbjohnson/litestream> (MIT)
  - + continuous WAL streaming of SQLite to S3/NFS — ideal for any SQLite DB inside shoggoth (CDash and similar)
  - + near-zero overhead; runs as a sidecar
  - - SQLite only; amd64 upstream default
- [`gitea dump`](https://docs.gitea.io/en-us/command-line/#dump)
  - Version-aware repos + DB + avatars tar; ships in Gitea itself, no extra dependency
  - + simplest single-shot backup for the Gitea pod; pairs naturally with Restic inside a Kestra task
- [Redmine backup recipe](https://www.redmine.org/projects/redmine/wiki/RedmineBackup)
  - DB dump + files tar; same pattern as `gitea dump`

### Off-host targets

shoggoth is single-node; an off-host copy is what makes a snapshot an actual backup.

- **[Backblaze B2](https://www.backblaze.com/b2/)** (recommended default)
  - + cheapest S3-compat with long-tail storage tiers (`B2 Cloud Storage`)
  - + Cloudflare Bandwidth Alliance egress — free restore behind Restic
  - + compatible with Restic, Kopia, Borg (`s3` endpoint), Longhorn backup target, Velero backup target
- <https://wasabi.com/> — no egress fees, predictable pricing, S3-compat
- <https://www.storj.io/> — decentralized, EU residency, S3-compat
- <https://www.hetzner.com/storage/storage-box> — cheap EU B2-style box (rsync, borg, sftp, sshfs)
- <https://rsync.net/> — managed borg space; durable, restore-friendly
- <https://www.tarsnap.com/> — managed encrypted borg-style archive
- <https://www.borgbase.com/> — managed borg space with a small UI
- <https://min.io/> — self-hostable S3-compat target; in-house bucket but **not** off-host by itself

### Layered posture for shoggoth

The intended posture (no tool selected today):

1. Longhorn to snapshot PVCs and ship snapshots to B2/Wasabi
2. Velero for cluster resources (Deployments, ConfigMaps, Secrets, Kestra flows, Grafana provisioning)
3. Restic orchestrated as Kestra tasks using `slave:noble` — daily `gitea dump` + DB dumps + `/shoggoth/data` files tar to B2
4. Litestream on any SQLite PVC (CDash and similar)
5. Periodic second off-host copy to Hetzner Storage Box (cheap)
6. OpenBao unseal keys stored out-of-band (paper or second human); OpenBao has `bao operator raft snapshot` for the consensus store

Open items:
- migrate `local-path` PVCs onto a Longhorn StorageClass so all PVs become snapshot-capable
- confirm DB engine for Gitea/Redmine/CDash before locking the DB-aware tool
- store Restic/Velero bucket credentials in OpenBao, not in plain env on the workflow runner

## Notifications

shoggoth's services produce a rich event stream (Argo Workflows,
Gitea PR/CI webhooks, Redmine issues, OpenBao unseal events, basic-memory
write events). Argo Workflows, Gitea workflow-run events, and service
notification events are aggregated into Zulip. OTel/Loki remain observability
backends; Loki/Grafana is not used for notification-history search.

The comparison uses these requirements:

- shared notification ingestion from CI, Argo Workflows, and service webhooks;
- browser SSO through Authelia OIDC;
- AI chat through the existing OpenAI-compatible LiteLLM gateway or LocalAI;
- minimal application and supporting-service footprint.

AI chat is an in-platform capability: a bot or plugin in the selected chat
service calls LiteLLM and replies in the existing room or channel. Standalone
AI chat clients are excluded because they add a service without providing the
shared notification channel. Model inference is excluded from the
chat-platform footprint because LocalAI model and backend requirements can
dominate it.

The practical posture is **direct Zulip ingestion** into **one shared
stream**. Argo's global exit hook reports workflow completion, and event
bindings submit CI and service webhook payloads. Producers call Zulip's
incoming-webhook API directly, so no notification router is required. AI
access uses a Zulip event-queue client in the Zulip pod pointed at LiteLLM.

### Current integration status

| Requirement | Shoggoth status |
| --- | --- |
| Service notifications | Argo workflow exit notifications and CI/service event bindings send through Zulip's incoming-webhook API |
| Browser SSO | Authelia generic OIDC maps the email claim, enables automatic signup, and keeps open registration closed |
| AI chat | A Zulip event-queue client in the Zulip pod calls LiteLLM's configured `shoggoth-default` model; no standalone AI chat service |
| Chart requests | Zulip and its dependencies request 1152Mi memory and 800m CPU; the AI and Shoggoth sidecars raise the pod requests to 1216Mi and 850m. Requests are not measured usage |
| Supporting services | Only Zulip's required PostgreSQL, Redis, RabbitMQ, and Memcached are added; notifications and AI add no Deployment or Service |

### Notification routers (fan-out)

- **[Apprise](https://github.com/caronc/apprise)** (BSD-2-Clause, fan-out alternative)
  - + Python + CLI; targets include Zulip, Mattermost, Nextcloud Talk, Matrix, Gotify, Slack, Discord, XMPP, email, SMS, and generic webhooks
  - + one CLI call (`apprise -t SUBJECT -b BODY --tag shoggoth`) fits the existing `slave:noble` Argo runner
  - + destinations declared in `apprise.yml`, stored in OpenBao; chat-platform choice is *not* baked into workflow code
  - - no GUI; CLI only
- <https://ntfy.sh/> (Apache-2.0)
  - + HTTP pub-sub only, very lightweight, mobile + web clients
  - - no native OIDC/SAML; Authelia forward-auth plus `auth-user-header` provides proxy-level SSO only
  - - no thread/archive model; cache is not authoritative notification history and there is no full-text room-history search
  - - useful as a *secondary* transport, not as the primary chat destination
- <https://gotify.net/> (MIT)
  - + single Go binary or container; SQLite by default; bundled web UI
  - + native OIDC with documented Authelia support, mandatory PKCE, and optional local-auth disable
  - + REST ingestion and Apprise support through `gotify://` / `gotifys://`
  - - one-way, user-scoped notification inbox; no shared team room, threads, or message text search

### Self-hosted chat platforms (CI/DevOps notifications)

- **[Zulip](https://zulip.com)** (Apache-2.0, selected)
  - + one shared stream with topics per source or incident; strong search across persistent message history
  - + mature bot API, incoming webhooks, and Apprise integration
  - + Zulip bots can call LiteLLM's OpenAI-compatible endpoint and post replies; the chart co-locates an event-queue client with Zulip
  - + generic OIDC is wired through Authelia with email-claim account linking and automatic signup
  - + the AI event-queue client runs as a sidecar in the Zulip pod and calls LiteLLM without another Deployment or Service
  - - requires PostgreSQL, Redis, RabbitMQ, and Memcached; none has a supported removal path
  - - deployment can be simplified by externalizing dependencies or co-locating them on a single VM, but the dependency set remains
- <https://mattermost.com/> (MIT server, proprietary mobile SDKs)
  - + native generic OpenID Connect, with Authelia listed among supported providers
  - + PostgreSQL full-text message search, incoming webhooks, bot REST API, and Apprise integration
  - + bots can call LiteLLM's OpenAI-compatible endpoint and post replies into a channel
  - + one shared channel matches the notification-room requirement
  - - application plus PostgreSQL is operationally simpler than Zulip's dependency set, but still medium-weight
  - - channel threading is less native than Zulip's stream × topic model
- **[Nextcloud Talk](https://nextcloud.com/talk/)** (AGPL-3.0)
  - + native OIDC through Nextcloud `user_oidc`; Authelia integration is documented
  - + persistent conversation history, Apprise integration, and a bot-send REST API
  - + a Talk bot can call LiteLLM and return AI replies in a conversation
  - + incremental cost is low when Nextcloud already exists
  - - requires the Nextcloud web/database stack and usually a TURN server
  - - `allow_multiple_user_backends=0` forces the OIDC redirect, but `?direct=1` preserves a regular-login route
  - - product-level message search is advertised; exact room-history search semantics should be validated against the Chat API
- **[Element Web](https://element.io/)** with Synapse or Matrix Authentication Service (AGPL-3.0)
  - + Synapse supports native OIDC and has a documented Authelia integration; MAS also documents Authelia
  - + Cinny is a stable browser client; Apprise, Hookshot, and Matrix bot APIs provide notification ingestion
  - + Matrix bots or application services can call LiteLLM and post AI replies to a room
  - - Synapse plus PostgreSQL is medium-weight; MAS adds another service when used
  - - room search is homeserver-local, visibility-filtered, and cannot search end-to-end encrypted ciphertext
- <https://rocket.chat/> (SSPL newest / MIT older)
  - + Slack-compatible UI, MongoDB text search, incoming webhooks, and bot APIs
  - + bots or apps can call LiteLLM's OpenAI-compatible endpoint
  - - generic OpenID Connect is configured through Custom OAuth, which is unavailable on Community workspaces
  - - MongoDB and the commercial authentication features make it less attractive for this stack
- **[Stoat](https://github.com/stoatchat/self-hosted)** (AGPL-3.0-family)
  - + browser client, channel-scoped MongoDB text search, webhooks, bot API, and Apprise integration
  - + bots can call LiteLLM's OpenAI-compatible endpoint
  - - no shipped OIDC, SAML, or LDAP login and no password-disable switch
  - - self-hosting requires MongoDB, Redis/Valkey, RabbitMQ, object storage, and multiple application services
- **[Novu](https://docs.novu.co/community/self-hosting-novu/overview)** (MIT core, proprietary enterprise packages)
  - + notification dashboard, embeddable inbox, REST event API, and outbound webhooks
  - - self-hosted authentication is email/password only; OIDC/SAML is a Novu Cloud Enterprise feature
  - - requires MongoDB, Redis, and S3-compatible object storage; operationally heavy and not a chat platform
- **[Twake Chat](https://github.com/linagora/twake-on-matrix)** (AGPL-3.0-family)
  - + Matrix client; inherits Synapse OIDC, Authelia support, and room-search behavior
  - - not a standalone chat server; requires a Matrix homeserver and identity stack
  - - production self-hosting topology and the current browser build need validation

### Requirement comparison

Authelia provides an OIDC provider. Native SSO means the browser redirects
to the identity provider and the application validates the result before
creating its own session. Proxy forward-auth, password injection,
JWT-as-password, and LDAP password forms are not equivalent.

Mattermost, Nextcloud Talk, Synapse/MAS, and Gotify explicitly document
Authelia. Zulip's generic OIDC path is wired to Authelia with the completion
callback and email claim configured. Rocket.Chat implements generic OIDC
through Custom OAuth, which is unavailable on Community workspaces.

| Platform | Native browser SSO | Authelia fit | Search/history | Notification integration | AI via LiteLLM/LocalAI | Assessment |
| --- | --- | --- | --- | --- | --- | --- |
| **[Zulip](https://zulip.readthedocs.io/en/latest/production/authentication-methods.html)** | Generic OIDC, SAML, social providers, LDAP, `REMOTE_USER` | Generic OIDC wired through Authelia | Strong persistent message search | Direct incoming-webhook API, Argo event bindings, bot API | Zulip event-queue client in the Zulip pod; no standalone chat AI service | Selected and wired; PostgreSQL + Redis + RabbitMQ + Memcached |
| **[Mattermost](https://docs.mattermost.com/administration-guide/onboard/sso-openid-connect)** | Generic OIDC, SAML, LDAP, GitLab, Google, Entra ID | Explicitly listed among OIDC providers | PostgreSQL full-text message search | Apprise, incoming webhooks, bot REST API | Bot REST API; custom bot required | Application + PostgreSQL; best complete alternative |
| **[Nextcloud Talk](https://www.authelia.com/integration/openid-connect/clients/nextcloud/)** | OIDC through Nextcloud `user_oidc` | Documented | Persistent history; search advertised, API semantics need validation | Apprise, Talk bot API | Talk bot; custom bot/plugin required | Full Nextcloud + database + usually TURN; conditional |
| **[Element Web](https://element-hq.github.io/matrix-authentication-service/setup/sso.html) with Synapse/MAS** | OIDC through Synapse or MAS | Documented for Synapse and MAS | Homeserver-local search; no E2EE ciphertext search | Apprise, Hookshot, Matrix bots/application services | Matrix bot or application service; custom bridge required | Synapse + PostgreSQL; MAS optional; medium weight |
| **[Rocket.Chat](https://docs.rocket.chat/docs/openid-connect)** | Custom OAuth/OIDC, SAML, CAS, LDAP | Protocol-compatible; not explicitly documented | MongoDB text search | Incoming webhooks, bot APIs | Bot or app; custom integration required | Application + MongoDB; Community SSO gap |
| **[Gotify](https://gotify.net/docs/oidc)** | Native OIDC with PKCE | Documented | Persistent history; no message text search | Apprise, REST `POST /message` | None; not a shared chat client | Single service + SQLite; not shared chat |
| **[ntfy](https://docs.ntfy.sh/config/)** | No native OIDC/SAML | Proxy-only through forward-auth | Cache-oriented; no full-text room-history search | Apprise, HTTP publishing, webhook templates | None; not a shared chat client | Single service; fails native SSO, search, and shared chat |
| **[Novu](https://docs.novu.co/community/self-hosted-and-novu-cloud)** | None in self-hosted edition | Proxy-only for self-hosted | Persistent history; no documented full-text search | REST events, outbound webhooks | None; not a chat client | MongoDB + Redis + object storage; heavy |
| **[Stoat](https://developers.stoat.chat/developers/api/authentication/)** | No shipped OIDC/SAML/LDAP | Unsupported | Channel-scoped MongoDB text search | Apprise, webhooks, bot API | Bot API; custom bot required | MongoDB + Redis/Valkey + RabbitMQ + object storage + application services; heavy |
| **Waddle** | OIDC/OAuth2 public-PKCE schema | Inferred, not documented | Integrated search advertised; production readiness uncertain | Generic notification ingestion unverified | Unverified | Pre-launch; footprint unverified |
| **XMPP browser clients** | No turnkey native browser OIDC | Custom bridge required | Server-dependent; see XMPP analysis | Apprise XMPP or custom components | Custom component or bot; no turnkey SSO | Server-dependent; not a drop-in replacement |

### Lightweight-option verdict

No lightweight option meets all requirements: native browser OIDC, shared
notification ingestion, AI access through LiteLLM or LocalAI, and minimal
supporting services.

- **Mattermost** is the best complete chat replacement. It has native OIDC,
  Authelia support, PostgreSQL full-text search, webhook/bot/Apprise
  integration, and a bot path to LiteLLM without requiring Zulip's
  Redis/RabbitMQ/Memcached dependencies.
- **Zulip** remains the best topic-oriented notification room and now meets
  the SSO, notification, and in-channel AI requirements. It is not minimal:
  PostgreSQL, Redis, RabbitMQ, and Memcached are mandatory, and the AI bot
  shares the Zulip pod to avoid another supporting service.
- **Nextcloud Talk** is the best conditional option when Nextcloud already
  exists. Its OIDC and Authelia integration are documented, its bot API can
  call LiteLLM, but the surrounding Nextcloud stack and search semantics must
  be accepted.
- **Synapse + Cinny** is the best Matrix option. SSO, notification bots, and
  search are viable, but the deployment is medium-weight, AI requires a bot or
  application service, and search cannot cover encrypted ciphertext.
- **Gotify** is the closest lightweight native-SSO inbox. It fails the shared
  room, full-text history-search, and AI-chat requirements, so it is not a chat
  replacement.
- **ntfy** is the lightest transport, but Authelia protection is proxy-only and
  history, search, shared-room, and AI-chat support are insufficient for the
  primary destination.
- **Standalone AI chat clients** are excluded: they add a service without
  providing the shared notification room. AI must run through a bot or plugin
  in the selected chat service.
- **Novu**, **Stoat**, and **Waddle** do not close the gap: self-hosted Novu
  lacks OIDC, Stoat lacks OIDC, and Waddle remains pre-launch with unverified
  Authelia interoperability and production readiness.

### XMPP / Jabber (federated alternative)

XMPP provides the one-room model through a persistent MUC, but browser access,
archive search, and identity integration are separate selections. Loki/Grafana
is not a room-history search backend and is excluded from this design.

#### Room-history search

| Option | Search behavior | Assessment |
| --- | --- | --- |
| **Prosody (MIT/X11) + MAM** | MAM filters and pagination; no native message-body full-text search | Lightweight server, but unsuitable when authoritative room-history search is mandatory |
| **ejabberd (GPL-2.0) + MySQL** | Native full-text MAM search, including MUC archives, through XEP-0431 | Simplest native server-side search option |
| **ejabberd + PostgreSQL/Mnesia/SQLite/MSSQL** | No native message-body full-text search | No search advantage over Prosody |
| **MongooseIM (AGPL-3.0) + Elasticsearch** | Authoritative server-side full-text MAM search | Strongest open-source search option; heavier operational footprint |
| **Openfire (Apache-2.0) + Monitoring plugin** | Lucene-based archive search, including MUC | Integrated Java/admin option |
| **Movim + PostgreSQL** | Full-text search over messages synchronized into Movim's local database | Useful browser search, but not an authoritative search of the server MAM archive |
| **Waddle** | Integrated XEP-0431 search advertised | Only integrated search/SSO candidate found, but pre-launch with conflicting production-readiness evidence |

XEP-0431 is Deferred and matching semantics are implementation-defined. MySQL
full-text search also applies tokenizer, minimum-token, and stopword rules.
The exact client/server pair must be tested with representative notification
text.

#### Browser clients

- **[Fluux Messenger](https://github.com/processone/fluux-messenger)** supports
  server-side XEP-0431 MAM search, but no native OIDC/OAuth login was found.
- **[Xabber Web](https://www.xabber.com/)** supports server-side text search,
  including ejabberd-style queries, but no OIDC flow.
- **[Converse.js](https://conversejs.org/)** has the strongest generic web
  integration ecosystem. Its stable UI has no full-text archive search; the
  development branch exposes a headless `searchArchive` API that requires both
  MAM and XEP-0431 support and can scope a query by JID. No stock browser search
  UI or native OIDC authorization-code flow was found.
- **[Movim](https://movim.eu/)** provides local PostgreSQL full-text search over
  synchronized messages, not direct server-archive search, and has no native
  OIDC login.
- **Prose** synchronizes and paginates MAM archives, but no XEP-0431 full-text
  search or native OIDC flow was found.
- **XOWS** paginates MAM history, but no XEP-0431 full-text search or native
  OIDC flow was found.
- **Waddle** advertises integrated search and defines OIDC/OAuth2 public-PKCE
  configuration, but remains pre-launch. Authelia interoperability is inferred,
  and production readiness of durable history and search is unverified.

#### True SSO

For this design, true SSO means the browser obtains an Authelia access token
through authorization code + PKCE, the XMPP session uses SASL `OAUTHBEARER`,
and the XMPP server validates the token through Authelia UserInfo or
introspection before mapping stable `iss` + `sub` identity to a JID. TLS is
mandatory; shoggoth's internal CA can be reused.

The following do not satisfy that definition:

- Authelia forward-auth around the browser UI;
- returning an XMPP password from an authenticated web endpoint;
- JWT-as-password authentication;
- anonymous BOSH prebind;
- an Authelia-authenticated backend creating a BOSH session without XMPP
  OAuth token validation;
- MongooseIM's proprietary SASL `X-OAUTH`, whose tokens are issued and
  validated by MongooseIM rather than an external OIDC provider.

Existing building blocks:

- **Prosody [`mod_auth_oauth_external`](https://modules.prosody.im/mod_auth_oauth_external.html)**
  is the closest generic implementation. It supports `OAUTHBEARER` and
  external UserInfo/introspection validation, but is Alpha, is not explicitly
  tested with Authelia, requires stable claim-to-JID mapping and account
  provisioning, and needs its ROPC path disabled. A browser OIDC
  authorization-code flow is still required.
- **[`oidc-xmpp/openfire-oidc`](https://codeberg.org/oidc-xmpp/openfire-oidc)**
  is a proof of concept using nonstandard SASL `OAUTH2` and a custom Smack
  library, not a production `OAUTHBEARER` integration.
- **MongooseIM** provides proprietary `X-OAUTH`, PLAIN-based external script
  authentication, JWT-as-password, and TLS-certificate `EXTERNAL`; none is
  external OIDC `OAUTHBEARER`.
- **Conversations** implements authorization code + PKCE and `OAUTHBEARER`,
  but requires dynamic client registration, a nonempty client secret,
  SASL2/FAST, and is not a browser client. Authelia does not match those
  requirements as-is.
- **Jitsi + Keycloak** is a Jitsi-specific JWT recipe, not general XMPP SSO
  and not an Authelia integration.
- **Waddle** defines OIDC/OAuth2 public-PKCE configuration and advertises
  XEP-0431 search through a Waddle-specific session-to-XMPP bridge. Authelia
  interoperability is inferred rather than documented, and production
  readiness remains unverified.

No maintained, turnkey Authelia-to-XMPP true-SSO integration was found.
Tigase remains a general Java/cluster XMPP option, but no combined search/SSO
advantage was established.

### IM backend (embeddable chat, not a Slack replacement)

- <https://github.com/juggleim/im-server> (Apache-2.0)
  - + Go IM backend with multi-tenant `appkey` design; WebSocket + Protobuf long-connection; SDKs for Web/iOS/Android/PC/Flutter/HarmonyOS
  - + Apache-2.0, Docker Compose shipped, admin console on `:8090`, MySQL or MongoDB storage
  - - **not a Slack-substitute notification target** — it's an embeddable chat *engine* for an external app
  - - no first-party Slack-style incoming webhook; sending requires the server-side REST API on `:9001`
  - - desktop SDK (`imsdk-pc`) is not open-sourced yet
  - - cluster/horizontal scaling (>1 node) is gated behind the paid *Professional Edition*

### Live meetings (complementary)

- <https://jitsi.org/> (Apache-2.0)
  - + Jitsi Meet + Jitsi Videobridge + Jicofo + Jigasi; web + mobile; no account required
  - + complements a chat platform for "let's hop on a call about this incident"
  - - text chat is in-call only — **not** a persistent channel model; pair with a chat platform rather than replace
  - - uses Prosody internally as the XMPP signaling server (`meet.jit.si`)

### Layered posture for shoggoth

The deployed posture:

- **Zulip** is included in the shoggoth chart with its required PostgreSQL,
  Redis, RabbitMQ, and Memcached services. All notifications share the
  provisioned `notifications` stream.
- **Argo workflow exit notifications** use a global lifecycle hook, so workflow
  completion is reported without editing each workflow template.
- **CI and service events** arrive through Argo event bindings and use the same
  Zulip incoming-webhook API as workflow notifications. No Apprise process or
  destination configuration is deployed.
- **Authelia OIDC** authenticates Zulip users, maps the stable email claim, and
  creates accounts automatically while open registration remains closed.
- **AI chat** runs as a Zulip event-queue client in the Zulip pod. Its bot user
  has Zulip's outgoing-webhook type, but the client receives events through
  Zulip's event queue and opens no listening socket. It calls
  `http://litellm:80/v1/chat/completions` with the configured `shoggoth-default`
  model and replies in the private `ai` stream. It adds no Deployment or
  Service.
- **Resource isolation** keeps AI chat out of the notification path and adds
  only the sidecar's 32Mi memory and 25m CPU requests to the Zulip pod.

Open items:
- validate Zulip provisioning, OIDC login, notification delivery, and AI replies on a live cluster
- measure actual Zulip resource use; if its dependency weight is unacceptable, evaluate Mattermost as the closest complete replacement
- evaluate Gotify only if a one-way inbox is acceptable; shared delivery and authoritative text search remain unresolved
- do not replace Zulip with XMPP until authoritative room-history search and true Authelia OIDC SSO are both demonstrated
- if audio/video incident response is later wanted, evaluate Jitsi separately; its internal XMPP signaling does not solve notification history or SSO

# Agentic Workflows

## Code indexing

- **<https://github.com/DeusData/codebase-memory-mcp>** [selected]
  - - lacks transparency
- <https://github.com/safishamsi/graphify>
  - - wants LLM
- <https://github.com/vitali87/code-graph-rag>
  - - lacks in language support
- <https://github.com/tirth8205/code-review-graph>
  - + embeddings
  - - lacks in language support
  - - broken visualization
- LSP
  - - compile commands are needed for C++

## Web crawling / docs ingestion

- **<https://github.com/unclecode/crawl4ai>** (Apache 2.0) [selected] — on-demand docs fetch for agents, exposed through the litellm MCP gateway
  - + MCP server built into the image (SSE /mcp/sse + WS /mcp/ws): md/html/screenshot/pdf/execute_js/crawl/ask
  - + cache with ETag/Last-Modified revalidation — a repeated fetch of an unchanged page costs one HEAD
  - + secure by default: CRAWL4AI_API_TOKEN gates non-loopback binds, /health is the only open endpoint
  - - one pod carries Python + Redis + Gunicorn + Chromium (--shm-size=1g); cache has no TTL or size cap
- <https://github.com/fastcrw/crw>
  - + Rust single binary, ~14 MB idle; streamable-HTTP POST /mcp (litellm transport "http"); map/search/extract/PDF parse; Moka cache with 1h TTL and 256 MB cap
  - - AGPL-3.0; pre-1.0 (v0.44.x, ~2 releases/week, breaking changes); MCP path forces cache bypass (max_age=0), so gateway fetches are always cold
  - - self-hosted default is unauthenticated (CRW_AUTH__API_KEYS empty); no browser in the image — JS rendering needs a LightPanda sidecar, search needs SearXNG
- <https://github.com/mendableai/firecrawl>
  - + reference implementation with official MCP server (firecrawl/firecrawl-mcp-server)
  - - AGPL-3.0; full stack (Playwright pool + queue + Postgres/Redis) heavier than the slot needs

## Container orchestration

- **[Docker Compose](https://docs.docker.com/compose/)** (selected, current)

### Lightweight Kubernetes / container orchestration platforms

Motivation: simplify initial deployment, automate service grouping and isolation
via namespaces and network policies, leverage k8s-native tooling for monitoring
(Prometheus Operator, OTel k8s receivers), inspection (kubectl, k9s), updates
(GitOps, Helm), and control (declarative manifests, rolling updates). The
existing OTel/Grafana/Loki/Tempo/VictoriaMetrics stack and OpenBao are already
k8s-compatible and would transition cleanly.

- <https://github.com/k3s-io/k3s/> (Apache 2.0) — **recommended**
  - Single binary (<100 MB), fully CNCF-conformant Kubernetes; SQLite default datastore (embedded etcd for HA)
  - Batteries-included: Traefik ingress, CoreDNS, local-path-provisioner, Klipper load balancer, Metrics Server, Helm controller — all bundled and swappable
  - One-line install: `curl -sfL https://get.k3s.io | sh -`; auto-deploys manifests from `/var/lib/rancher/k3s/server/manifests/`
  - Seamless single-node to multi-node: add workers with `curl -sfL https://get.k3s.io | K3S_URL=https://server:6443 K3S_TOKEN=xxx sh -`
  - ~512 MB RAM footprint; x86_64, arm64, armhf, s390x
  - 33K+ stars, Apache 2.0, backed by Rancher/SUSE; largest community of any lightweight k8s — most troubleshooting answers exist
  - Helm controller deploys charts as CRDs (`HelmChart` custom resources) — no separate Helm installation needed
  - + Traefik ingress replaces Angie for HTTP routing/TLS; CoreDNS replaces Unbound for in-cluster DNS
  - + local-path-provisioner provides dynamic PVCs from host directories — replaces Docker named volumes
  - + namespaces provide natural service grouping (infra, monitoring, ci, ai, pm, auth)
  - + network policies (Kube-router) enable isolation between service groups
  - + native secret management via K8s secrets + External Secrets Operator for OpenBao integration
  - + OTel collector runs as a DaemonSet with k8sclusterreceiver + kubeletstatsreceiver — replaces Docker-specific receivers
  - + Helm charts exist for Grafana, Loki, Tempo, VictoriaMetrics, Gitea, Redmine, PostgreSQL, OpenBao — reduces custom manifests
  - + GitOps (Argo CD, Flux) for automated sync from Git to cluster — replaces rsync + compose up
  - + rolling updates and health-based rollout are native — no more `pull && up -d` restarts everything
  - + k9s, kubectl, lens provide rich inspection and control of running workloads
  - - Traefik ingress has different config model than Angie — web-internal API gateway logic (token injection, WebDAV, PyPI cache) needs migration to Ingress annotations + Traefik middleware or a sidecar
  - - slave-dind needs rethinking: buildkit for image builds, or DinD as a privileged pod with emptyDir
  - - wg-easy needs host-network pod or NodePort; VPN-to-cluster-DNS routing requires CoreDNS NodeLocal cache or externalDNS
  - - docker-cache and docker-registry become less useful with k8s-native image pulling (but still valuable for build cache)
  - - bringup container → k8s Job or Helm hook; init ordering via Jobs with `ttlSecondsAfterFinished`
  - - 32 containers on a single node is well within k3s capacity, but resource requests/limits need careful tuning

- <https://github.com/k0sproject/k0s> (Apache 2.0-based, NOASSERTION license)
  - Single zero-dependency binary; CNCF certified; Konnectivity for controller-worker tunnel
  - Intentionally minimal: CoreDNS + Metrics Server + Kube-Router CNI only; no bundled ingress, storage, or LB
  - k0sctl provides one-command multi-node deploy, upgrade, backup, restore
  - 1 GB RAM minimum; x86-64, ARM64, ARMv7, RISC-V
  - 6.4K stars; active community with office hours
  - + cleanest k8s base — full control over every component, no surprise bundled addons
  - + k0sctl is the best multi-node lifecycle tool among all options
  - + Konnectivity means workers don't need exposed API server ports — good for VPN-only setups
  - + control plane isolation by default (separate from workload pods)
  - - no bundled ingress or storage provisioner — must install Traefik/NGINX + local-path manually
  - - more upfront work than k3s for equivalent functionality
  - - smaller community means fewer troubleshooting resources for edge cases
  - - NOASSERTION license should be reviewed before adoption (appears Apache 2.0-based with modifications)
  - - no Helm controller — Helm must be installed separately

- <https://github.com/canonical/microk8s> (Apache 2.0)
  - Snap-packaged Kubernetes; 30+ curated addons (DNS, ingress, storage, dashboard, Prometheus, Grafana, MetalLB, cert-manager, GPU, Helm, registry, Istio, Linkerd, Knative)
  - One-line install: `sudo snap install microk8s --classic`; addons via `microk8s enable <name>`
  - ~500–800 MB RAM (snap overhead); primarily Ubuntu/x86_64
  - 9.3K stars; backed by Canonical
  - + richest addon ecosystem — monitoring stack (Prometheus + Grafana) and dashboard in two commands
  - + GPU addon for NVIDIA operator — relevant for LocalAI Vulkan/GPU workloads
  - + registry addon for private Docker registry — replaces standalone docker-registry service
  - + automatic snap updates (can be disabled)
  - - snap dependency: not available on all distributions, adds overhead, auto-updates can be disruptive
  - - snap is Ubuntu-centric; on non-Ubuntu hosts requires snapd installation
  - - multi-node clustering via addon is less seamless than k3s or k0s
  - - snap auto-updates can break cluster compatibility with add-on versions
  - - snap confinement may interfere with host path mounts for persistent storage

- <https://github.com/hashicorp/nomad> (BUSL-1.1)
  - Single binary scheduler for containers, VMs, and raw executables; embedded BoltDB state store
  - Built-in web UI for job/allocation/node inspection; Prometheus-compatible metrics
  - First-class Vault integration for secrets (template blocks, dynamic secrets, lease renewal)
  - Scales to 10K+ nodes; multi-region, multi-cloud federation
  - 16.8K stars; created 2015; actively maintained
  - + built-in web UI — no separate dashboard installation needed
  - + handles mixed workloads (containers + VMs + raw binaries) — most flexible orchestrator
  - + native Vault/OpenBao integration via `vault` blocks in job specs — cleanest secret injection model
  - + optimistically concurrent scheduler — high throughput for batch workloads (CI, Kestra flows)
  - - HCL job format is a completely different paradigm from Kubernetes YAML/Helm — significant learning curve
  - - no bundled DNS, ingress, storage, or load balancer — requires Consul + Fabio or external components
  - - full stack (Nomad + Consul + Vault) adds complexity and resource overhead
  - - BUSL-1.1 license restricts competitive use — not OSI-approved open source
  - - smaller ecosystem of Helm charts and community manifests compared to k8s
  - - shoggoth's existing tools (OTel, Grafana, VictoriaMetrics) have first-class k8s support but Nomad integration is less documented
  - - migrating from Nomad back to k8s (or vice versa) is harder than between k8s distributions

- <https://github.com/portainer/kubesolo> (MIT)
  - Ultra-lightweight single-node Kubernetes; <200 MB RAM; SQLite via Kine; custom NodeSetter scheduler (no standard scheduler)
  - Docker-compatible API (d2k) translates Docker API calls to Kubernetes — potential migration bridge
  - One-line install; ARM, ARM64, x86_64, RISC-V; local-path storage built-in
  - 531 stars; created May 2025; backed by Portainer
  - + lowest RAM footprint of any k8s distribution — suitable for resource-constrained hosts
  - + d2k Docker-compatible API could ease migration from Docker Compose
  - + Portainer Edge integration for remote management
  - - strictly single-node — no HA, no multi-node scaling path
  - - very young project (2 months old at time of writing) — limited production track record
  - - no bundled ingress controller or monitoring stack
  - - small community — limited troubleshooting resources
  - - no Helm addon catalog; standard Helm works but no curated charts
  - - custom NodeSetter scheduler replaces standard scheduler — some k8s features may behave differently

---

## CNI / cluster networking

k3s bundles flannel (VXLAN) as CNI, kube-proxy (iptables) for service load
balancing, and a kube-router network-policy controller that runs but is
unused — the whole security model is "reachable only through the VPN"
(`docs/adr/0001-services-behind-vpn.md`), with every service listening on the
pod network and only the VPN routing it. The three ingress policies the chart
does carry (loki, tempo, victoria-metrics) narrow who may write to those
backends, and they stay inert unless a CNI enforces NetworkPolicy. One
capability is still missing: per-service network policy (L3/L4/L7/FQDN)
across the whole chart. The other, internal-traffic observability (which
services interact, how much), is already deployed — Inspektor Gadget,
compared against Caretta under the kube-router entry below. This section is
the shortlist; the phasing and rollback for the Cilium option are summarised
against its entry below.

One constraint shapes every option: wg-easy runs as a `hostNetwork` pod and
pushes `AllowedIPs=10.43.0.0/16`, so VPN clients reach ClusterIPs through
kube-proxy's iptables DNAT in the host netns. Any option that replaces
kube-proxy must re-verify that path, and every option rewrites the
interface-name-dependent host firewall stanza
(`trustedInterfaces=["cni0"]`, `FORWARD -i wg0 -o cni0` in `shoggoth.nix`).

- **[flannel + kube-proxy](https://github.com/flannel-io/flannel)** (Apache 2.0) (selected, current)
  - + zero migration cost — already deployed, and the bundled kube-router
    controller accepts plain `kind: NetworkPolicy` (L3/L4) today with no flag
    changes and no maintenance window
  - + keeps the wg0 -> ClusterIP path byte-identical
  - - no FQDN egress, no L7, no flow or DNS observability
- <https://github.com/cilium/cilium> (Apache 2.0) — **proposed**
  - + the only option covering all three goals: eBPF CNI, CiliumNetworkPolicy
    (L3/L4/L7, `toFQDNs`, DNS-aware rules, `fromEntities: host` for
    wg-easy-masqueraded VPN clients), and Hubble (relay, UI, metrics families
    dns/drop/tcp/flow — scraped into the existing otelcol -> VictoriaMetrics
    pipeline)
  - + kube-proxy replacement is opt-in and deferred to a later phase, so the
    one genuine unknown (wg0 -> ClusterIP under eBPF LB) is not assumed
  - + official Helm chart and cilium-cli match the repo's `make/*.mk` + Helm
    house style; auto-detects k3s CNI paths
  - - full CNI swap: k3s flags, `cni0` -> `cilium_host` firewall edit, one
    maintenance window in which every pod restarts
  - - ~250-400 MB (agent + operator + relay + metrics); eBPF features need
    kernel >= 5.10 with BTF; Cilium's host-netns iptables coexist with NixOS
    nftables (verify after swap)
- <https://github.com/antrea-io/antrea> (Apache 2.0, CNCF Incubating)
  - + closest full substitute: OVS/eBPF datapath, kube-proxy replacement
    (`proxyAll`), FQDN egress and L7 HTTP rules, tiered policies (cleaner than
    Cilium for the incremental per-service rollout)
  - + policy enforcement lives in OVS flows rather than host iptables — least
    invasive option on the NixOS nftables axis
  - - no Hubble equivalent: Traceflow plus a flow exporter whose good path is
    ClickHouse-backed (heavy) — only a partial fit for observability
  - - no official Helm chart (vendored manifest + kubectl apply), smaller
    community; same full CNI swap and window
- <https://github.com/kube-router/kube-router> + an internal-traffic collector (Apache 2.0)
  - + zero-migration combination: kube-router enforces L3/L4 NetworkPolicy on flannel as-is (it already runs in k3s), and the collector is an eBPF DaemonSet that works with any CNI and exports per-link traffic bytes as Prometheus metrics — one otelcol job plus a Grafana Node Graph dashboard renders the service-interaction graph
  - + no CNI swap, no host edits, no window, no wg0 exposure, ~50-100 MB
  - - kube-router has no FQDN/L7 policy and no flow data of its own
  - Observability half — **[Inspektor Gadget](https://github.com/inspektor-gadget/inspektor-gadget)** (Apache 2.0, CNCF Sandbox) (selected, deployed as the `gadget` service):
    - + namespace-scoped at three layers: `gadget-namespace` limits daemon discovery to the release namespace, `operator.KubeManager.namespace` is evaluated inside the eBPF program so the other instance's sockets are never recorded, and `otel_scope_name` (`top-tcp-<ns>`) plus otelcol's anchored keep regex re-check on ingest
    - + CNCF Sandbox, 2.9k stars, monthly releases (v0.58.0 on 2026-11-04)
    - + already wired: otelcol scrapes it at 1s, the series reach VictoriaMetrics, the Service Map panel consumes them as-is
    - + gadget images signature-checked against IG's key; `preStop: /cleanup` detaches the probes and unpins the maps
    - - kernel >= 5.10 with BTF — already the chart's floor (README: "host kernel >= 5.10 — Required for Inspektor Gadget")
    - - pod-level identity: the exporter emits no `k8s.pod.*` attributes, so there is no `service` label and the panel strips pod suffixes via `label_replace`, with ~half of endpoints unresolved
    - - `sent_raw` / `received_raw` are per-interval deltas — `avg_over_time` is the rate, `rate()` must not be used
    - - 10 host mounts, 8 added capabilities, apparmor unconfined, cluster-scoped RBAC renamed per release; two daemons per node double-charge the same kprobes
  - Observability half — <https://github.com/groundcover-com/caretta> (Apache 2.0):
    - - no namespace scoping at any layer (v0.0.17 source): `kprobe/tcp_data_queue` and `tracepoint/sock:inet_sock_set_state` attach with `nil` options, the program has no cgroup/pid/netns check, and the whole config surface is five env vars, none a namespace
    - - identity resolution is cluster-wide (`Pods("")`, `Services("")`, cluster-wide ClusterRole)
    - - separation only at query time on `client_namespace` / `server_namespace` — the other instance's traffic is still collected, exported and ingested
    - - tolerates `NoSchedule` only, not `NoExecute`
    - + `caretta_links_observed` carries `client_*` / `server_*` name+namespace+kind, `server_port`, `role` and `*_id` — the Node Graph label set directly
    - + `traverseUpHierarchy` (default) folds pods into their Deployment — workload identity without the suffix-stripping chain
    - + unresolved peers (IP, external domain, `node`, `external`) are first-class label values
    - + kernel >= 4.16 with CO-RE, no BTF stated, and "does not require any modifications of the cluster"
    - + own Grafana dashboard; chart bundles Victoria Metrics + Grafana, both disableable
    - - no GitHub release, last commit v0.0.17 on 2025-03-17, 19 open issues, single-vendor (groundcover)
    - - own label space (`client_kind` / `server_kind`, not `src_k8s_*` / `dst_k8s_*`): a second scrape target plus a rewritten identity chain
    - - bundled Grafana defaults to anonymous access with `admin` / `caretta`
  - Decision: keep Inspektor Gadget — caretta cannot be scoped to a namespace at collection time.
- <https://github.com/projectcalico/calico> (Apache 2.0) — considered, dropped
  - + most widely deployed; iptables mode works without BTF
  - - FQDN egress policies are a Calico Enterprise feature, not OSS — the
    decisive gap against the enforcement goal

---

## Cluster visualization

Tools that produce static or interactive diagrams of the shoggoth stack
from the manifests in `shoggoth/k3s/*.yaml` (and the Argo CRD submodule
in `shoggoth/crd/argo-workflows/manifests/base/crds/full/`). The choice is
between two operating modes:

- **Offline (manifest files only)** — read YAML, no cluster access needed.
  Output is reproducible and reviewable as part of a PR. Matches the
  existing `docs/architecture.svg` / `docs/bringup.svg` pattern (both
  are manifest snapshots, hand-rendered).
- **Live (kubeconfig / cluster API)** — query the running cluster, show
  actual state including drift. Cannot run in CI without a live cluster;
  output is not reproducible.

A leading offline candidate is KubeDiagrams (see below). Selection
pending — this document is research only.

### Offline (manifest files)

- <https://github.com/philippemerle/KubeDiagrams> (Apache 2.0)
  - + the de-facto manifest visualizer — 2.7k stars, actively maintained
  - + reads Kubernetes manifest files, kustomize output, Helm charts,
    helmfile descriptors, OR a live cluster (hybrid input)
  - + output formats cover the entire proposal set: SVG, PNG, Mermaid,
    Graphviz DOT/dot_json, draw.io (editable), D2, PDF, GIF/JPEG/TIFF
  - + 51 built-in K8s kinds — Deployment, StatefulSet, Job/CronJob,
    Service, Ingress, ConfigMap, Secret, ServiceAccount, Role/ClusterRole
    + Bindings, HPA/VPA, NetworkPolicy, PDB, PVC/PV, Node, Namespace,
    HPA, ResourceQuota, LimitRange, PriorityClass, RuntimeClass, CRD,
    Validating/MutatingWebhookConfiguration, APIService — covers
    everything the shoggoth stack uses
  - + first-class CRD support with vendored example configs for the
    shoggoth-relevant CRDs: Argo (`Workflow`, `WorkflowTemplate`,
    `Application`, `Rollout`, `EventBus`, `EventSource`, `Sensor`),
    External Secrets (`ExternalSecret`, `SecretStore`), Prometheus
    kube-prometheus-stack, cert-manager, Knative, OpenShift, k0s,
    LeaderWorkerSet
  - + four edge kinds with distinct visual styles: `REFERENCE` (solid
    black, direct refs like `serviceAccountName` / `volumes` /
    `envFrom`), `SELECTOR` (dashed black, label/field selectors like
    `Service.spec.selector` and `NetworkPolicy.podSelector`),
    `OWNER` (dotted black, `ownerReferences` chain),
    `COMMUNICATION` (solid brown, NetworkPolicy ingress/egress)
  - + auto-clustering by namespace, then by `app.kubernetes.io/instance` /
    `helm.sh/chart` / `app.kubernetes.io/name` / `tier` / `component`
    — matches the shoggoth stack's labeling convention
  - + declarative custom diagrams — add clusters / nodes / edges in
    `.kd` files (see `examples/wordpress/custom_diagram.kd`); useful
    for adding shoggoth-specific annotations on top of the auto-graph
  - + multiple install paths: `pip install KubeDiagrams`,
    Docker (`philippemerle/kubediagrams`), Podman, Nix shell
    (`nix shell github:philippemerle/KubeDiagrams`), kubectl plugin
    (symlink `bin/kubectl-diagrams` into `$PATH` → `kubectl diagrams`),
    GitHub Action (`uses: philippemerle/KubeDiagrams@main`), and a
    JetBrains IDE plugin
  - + online demo at <https://kubediagrams.lille.inria.fr/> for previewing
    without installing
  - + supports stdin pipe (`kube-diagrams -` reads manifests from stdin)
    — useful for `kubectl kustomize path/ | kube-diagrams - -o out.svg`
    and `helmfile template -f helmfile.yaml | kube-diagrams - -o out.svg`
  - + interactive viewer from `dot_json` output: zoom, tooltips, filter,
    drag, save as PNG/JPG
  - + namespace filter (`-n`) and `--without-namespace` for cross-NS views
  - + the `.dot_json` output has tooltips on every cluster/node/edge
  - - pulls in `mingrammer/diagrams` as a Python dependency for the
    icon library, plus `graphviz2drawio` for draw.io output — heavier
    Python footprint than a from-scratch script
  - - requires `dot` (Graphviz) binary at runtime; the system has
    `/usr/bin/dot` available
  - - default output is PNG, not SVG — needs `-f svg` for SVG
  - - clustering by Helm chart can over-cluster when many resources
    share the same chart but live in different namespaces
  - - declarative `.kd` files use a custom DSL with limited docs;
    shoggoth-specific annotations would be a learning investment
- <https://github.com/dcasati/kubernetes-PlantUML> (MIT)
  - + uses PlantUML stencils for K8s resources — visually distinct
    style, embedded into VS Code rendering pipeline
  - + renders to any format PlantUML supports (PNG, SVG, PDF, LaTeX)
  - + reads manifest files directly (offline)
  - - no built-in support for CRDs (Argo, External Secrets, etc.) —
    would need a custom mapping
  - - requires PlantUML server or CLI as a render dependency
    (extra infrastructure beyond `dot`)
  - - 280 stars, less momentum than KubeDiagrams; last meaningful
    activity 2+ years ago
  - - VS Code extension model doesn't fit the Makefile-driven build
    pipeline; would need a separate CI integration
- <https://github.com/viralpoetry/kubesurveyor> (MIT)
  - + Python script, Graphviz SVG output
  - + namespace-grouped visualization
  - - 90 stars, last updated Sep 2024 — low maintenance momentum
  - - no CRD support for shoggoth-relevant kinds (Argo, ExtSec)
  - - no Helm / kustomize / hybrid input — manifests only
  - - output format is limited to Graphviz SVG (no Mermaid, draw.io,
    or other modern formats)
- <https://github.com/Gihchathur/kubemotion> (MIT)
  - + TypeScript / web app that takes YAML / Helm chart input and
    produces an Argo CD-style resource view
  - + actively maintained (~28 days ago at fetch time)
  - - Argo CD-style output is opinionated — assumes the user wants
    the same visual vocabulary as the Argo CD web UI
  - - requires `helm` + `node` runtime
  - - 31 stars, small user base
  - - limited CRD support compared to KubeDiagrams
- <https://github.com/jeremykross/konstellate> — **deprecated**; last commit Jul 2019, effectively unmaintained (Electron GUI, 1.5k stars at peak)
- <https://github.com/same7ammar/kube-composer> (MIT)
  - + YAML builder with dynamic visualization (web app)
  - + 482 stars
  - - GUI builder, not a visualizer — the diagram is a side effect of
    building YAML, not the primary output
  - - no CLI mode; would need to be wrapped to fit the Makefile pipeline
  - - no CRD mapping
- <https://github.com/holooooo/kube-topo> — **deprecated**; last commit Jun 2020, abandoned (4 stars, web page only)

### Live cluster (kubeconfig / API)

- <https://github.com/mkimuram/k8sviz> (MIT)
  - + Go binary, Graphviz output (DOT, PNG)
  - + uses Kubernetes community icons for the node shapes — visually
    consistent with the broader K8s ecosystem
  - + simple CLI: `k8sviz -k kubeconfig -n namespace -o out.dot`
  - - despite the name, this is a LIVE-CLUSTER tool — does NOT read
    static manifest files; queries the cluster via the discovery API
  - - output is DOT / PNG, not SVG by default (needs `dot -Tsvg` for SVG)
  - - limited CRD support — recognizes built-in kinds only
  - - 338 stars but only one maintainer, low activity
- <https://github.com/derailed/k9s> (Apache 2.0)
  - + 30k+ stars, the de-facto terminal UI for K8s
  - + TUI for live cluster inspection (pods, services, logs, exec)
  - - terminal UI, not a static diagram generator — doesn't produce
    the file artifacts needed for `docs/kube_diagrams.svg` review
  - - no manifest-file mode (operates on live cluster only)
- <https://github.com/vmware-tanzu/octant> (Apache 2.0)
  - + 6k stars, well-established web-based K8s dashboard
  - + plugin-based CRD support via the `octant-plugin` ecosystem
  - + resource graphs and event timelines
  - - web UI only — requires a browser to view, not a static artifact
  - - heavy dependency footprint for what should be a CI step
  - - heavyweight for the shoggoth project, which has no web-UI for
    infra today
- <https://github.com/lensapp/lens> (MIT)
  - + 23k+ stars, the most popular K8s desktop IDE
  - + comprehensive K8s management (live cluster, logs, exec, etc.)
  - - Electron desktop app — not a static diagram generator
  - - overkill for "produce one diagram from manifests"
- <https://github.com/hjacobs/kube-ops-view> — **deprecated**; moved to Codeberg Oct 2020, effectively unmaintained, license is GPL-3.0 (incompatible with the shoggoth repo's permissive licensing)
- <https://github.com/benc-uk/kubeview> (MIT)
  - + graphical graph representation of K8s resources and their
    relationships
  - + real-time updates via Server-Sent Events (SSE) — the graph
    refreshes without polling
  - + color-coded health (Red / Green / Grey), pod logs, events,
    search and filtering
  - + three install paths: standalone binary, container, OR
    in-cluster via the shipped Helm chart (sets up read-only RBAC
    automatically; uses the pod's ServiceAccount to talk to the
    API server)
  - + JSON API endpoints exposed for tooling reuse: `/api/namespaces`,
    `/api/fetch/{namespace}?clientID={cid}`, `/api/logs/{ns}/{pod}`,
    `/api/status`, and `/updates?clientID={cid}` for the SSE stream
  - + no built-in auth on the UI itself — relies on K8s API server
    RBAC (so it composes cleanly with shoggoth's existing
    namespace-scoped RBAC)
  - - live cluster only — no manifest-file mode
  - - web UI, not a static artifact
  - - the 8000 default port requires Ingress or `kubectl port-forward`
  - - note: a separate project `bencoates/kubeview` (~300 stars,
    less active) appears in some registries; that is a different
    tool — the actively maintained one is `benc-uk/kubeview`
- <https://github.com/steveteuber/kubectl-graph> (MIT)
  - + `kubectl` plugin distributed via krew — install with
    `kubectl krew install graph`, invoke as `kubectl graph ...`
  - + multiple output formats tuned to different consumers:
    Graphviz DOT (renderable to SVG via `dot -Tsvg`), Mermaid
    (for GitHub / Gitea Markdown rendering), Cypher for Neo4j
    (graph DB queries), and AQL for ArangoDB
  - + resolves resource dependencies before printing the graph —
    walks the reference graph (Pod → SA, Service → Pod labels,
    etc.) the same way KubeDiagrams does
  - + concise shorthand: `kubectl graph all -n N` dumps the
    whole-namespace reference graph in one line
  - - live cluster only — no manifest-file mode
  - - one-maintainer project, narrow scope (~low star count)
  - - output is stdout text (DOT / Mermaid / Cypher / AQL) — needs
    `dot`, a Mermaid renderer, or a graph DB downstream to view
- <https://github.com/derailed/popeye> (MIT)
  - + K8s cluster sanitizer / auditor
  - + text-based report with severity grading
  - - not a diagram generator — produces a sanity report, not a
    visual graph
  - - live cluster only
- <https://github.com/cilium/k8s-iptables-diagram> (Apache 2.0)
  - + visualizes kube-proxy iptables rules as a directed graph
  - - specific to kube-proxy internals — not a general cluster
    visualizer
  - - live cluster only (operates on `iptables-save` output)

### In-cluster services (Helm-deployed web UIs / dashboards)

Tools deployed as Services inside the cluster and exposed as web UIs.
Unlike the "Live cluster" section above (which runs on the operator's
laptop / outside the cluster), these require a `helm install` or
`kubectl apply`, consume cluster resources (a Deployment + Service
+ RBAC), and provide a team-shared browser view of cluster state.
Useful for debugging in-session but not for producing static diagrams
in the docs/ tree.

- <https://github.com/kubernetes-sigs/headlamp> (Apache 2.0)
  - + Kubernetes SIG project — the official lineage successor to
    `kubernetes/dashboard` (which was archived Jan 21, 2026)
  - + 7.5k stars, actively maintained (kubernetes-sigs org)
  - + in-cluster deployment via the shipped `charts/headlamp/` Helm
    chart, OR `kubectl apply -f kubernetes-headlamp.yaml` (the
    repo also ships `kubernetes-headlamp-ingress-sample.yaml` and
    a `monitoring.yaml` with a ServiceMonitor)
  - + extensible via the separate `headlamp-k8s/plugins` repo —
    graph / topology / CRD views are first-class plugins
  - + multi-cluster support (one UI, many kubeconfigs)
  - + RBAC-scoped write actions (create / update / delete) honour
    the user's K8s permissions — same auth model as shoggoth's
    existing namespace-scoped RBAC
  - - web UI only, not a static artifact — doesn't fit the
    shoggoth project's "diagram checked into docs/" workflow
  - - in-cluster deployment adds Deployment / Service / RBAC
    overhead — needs Ingress or `kubectl port-forward` to reach
  - - no offline / manifest-file mode
  - - **no diagram export** — graph / topology views are
    interactive in the browser only; no built-in SVG / PNG /
    Mermaid save
- <https://github.com/kubernetes/dashboard> — **archived** Jan 21, 2026;
  README redirects to Headlamp. Removed from the live list above.
- <https://github.com/skooner-k8s/skooner> (Apache 2.0)
  - + CNCF Sandbox project (formerly k8dash)
  - + simple `kubectl apply -f kubernetes-skooner.yaml` install —
    no Helm chart required (lower barrier than chart publishers)
  - + OIDC support built in
  - + real-time updates without page refresh
  - - 1.4k stars, moderate activity — not a high-velocity project
  - - management UI (CRUD on resources) — not a graph / topology
    visualizer
  - - no offline / manifest-file mode
- <https://github.com/skyhook-io/radar> (Apache 2.0)
  - + 3.8k stars, actively maintained (Skyhook, YC W23)
  - + multiple install paths: laptop binary (`curl -fsSL
    https://get.radarhq.io | sh`), Homebrew, krew
    (`kubectl krew install radar`), Scoop, AND Helm chart for
    in-cluster mode (`helm install radar skyhook/radar -n radar
    --create-namespace`)
  - + explicit "Topology" view (interactive ELK.js graph, live
    SSE), plus Resources, Traffic, Timeline, Helm, GitOps,
    Cluster Audit, Upgrade Impact, RBAC visibility, Cost, and
    Network Path views
  - + built-in MCP server so AI agents (Claude Code, Codex,
    Cursor, GitHub Copilot) can inspect the cluster via
    token-optimized data instead of raw `kubectl` YAML
  - + in-cluster Helm install requires no in-pod agents / CRDs /
    service-mesh sidecars
  - - in-cluster mode still requires a Deployment + Service +
    port 9280
  - - no offline / manifest-file mode
  - - **no diagram export** — Topology view is interactive only
    (ELK.js with keyboard shortcuts for fit / zoom / pan); no
    built-in SVG / PNG / Mermaid save
- <https://github.com/kubevious/kubevious> (Apache 2.0)
  - + app-centric validation + dependency graph ("Kubernetes
    without disasters" tagline)
  - + 1.8k stars, active; ships both a CLI for manifest validation
    AND a Dashboard for runtime introspection
  - + Docker images at `hub.docker.com/r/kubevious/kubevious`
  - - two products maintained together — heavier surface to
    evaluate vs single-purpose dashboards
  - - install steps not in the README front page
  - - no offline / manifest-file mode
  - - **no diagram export** — dependency graph is interactive in
    the dashboard only; no built-in SVG / PNG / Mermaid save
- <https://github.com/KusionStack/karpor> (Apache 2.0)
  - + 1.7k stars, branded as a "Kubernetes Visualization Tool"
  - + multi-cluster topology + resource graphs + Kubernetes-native
    observability in one UI
  - + actively developed
  - - less known in the western K8s ecosystem
  - - no offline / manifest-file mode
  - - in-cluster install path not documented in the front-page
    README
  - - **no diagram export** — Resource Topology is interactive
    only; no built-in SVG / PNG / Mermaid save
- <https://github.com/kiali/kiali> (Apache 2.0)
  - + best-in-class service-mesh graph for Istio — dedicated
    `/graph/namespaces?namespaces=X` view
  - + in-cluster via the Kiali Operator + Kiali CR
  - - only useful if the cluster runs Istio — shoggoth doesn't
    (no Istio manifests in `shoggoth/k3s/`), so this would be a
    one-off dependency
  - - no offline / manifest-file mode
  - - **no diagram export** — Graph page is interactive; README
    documents "Kiosk mode" for embedding the view in an iframe
    but no built-in SVG / PNG save-as (the Kiali frontend source
    has a "Save as image" button in some versions, but it's not
    documented in the README and is not part of the public API)
- <https://github.com/intelops/kubviz> (Apache 2.0)
  - + 42 stars, fresh (Feb 2025) — actively developed
  - + DevSecOps + GitOps + container-registry + SBOM (CycloneDX
    JSON) + vulnerability scanning (Trivy) in one tool
  - + multi-cluster via a NATS JetStream bridge between the
    client and the agent
  - - small community
  - - focused on the security / SBOM story; adding it for
    graph-viz alone is overkill
  - - heavy deployment (NATS + Clickhouse + Grafana + optional
    Postgres for persistence)
  - - no offline / manifest-file mode
- <https://github.com/oslabs-beta/spyglass> (MIT)
  - + wraps Kubeview + Prometheus + Grafana + Kubecost in one
    web UI
  - + React + Material UI frontend
  - - 126 stars, low community
  - - bundle-of-other-tools — adds multiple in-cluster
    dependencies (Prometheus + Grafana + Kubecost + Kubeview) for
    one dashboard
  - - no offline / manifest-file mode
  - - **no diagram export** — relies on the underlying
    Kubeview's interactive graph (no SVG / PNG); the embedded
    Grafana panels support PNG export within Grafana, but the
    cluster-topology view does not

### Hybrid (offline + live)

- <https://github.com/philippemerle/KubeDiagrams> (Apache 2.0)
  - + the only hybrid tool with first-class offline AND live input —
    same CLI works on manifests OR `kubectl get -o yaml | kube-diagrams -`
  - + could power both the static `docs/kube_diagrams.svg` (offline,
    reproducible, committed) AND a one-shot `make clusterviz-live`
    (drift view, release-time check)
  - + see full feature list in the "Offline" section above — same tool
- <https://github.com/tracettronic/kubeviewr> (MIT)
  - + reads manifest files OR queries live cluster
  - + interactive web-based output
  - - 30 stars, small user base
  - - interactive web — not a static artifact; doesn't fit the
    shoggoth project's Makefile-driven build pipeline

### Notes

- The Argo CRD submodule
  (`shoggoth/crd/argo-workflows/manifests/base/crds/full/argoproj.io_*.yaml`)
  is a repo path, not a host one: nothing copies it to the host. `make up`
  applies the CRDs straight from these local files (Pass 1 of
  ansible/deploy.yml). Any chosen tool needs to scan both
  `shoggoth/k3s/*.yaml` and the CRD submodule
  to graph Argo `Workflow` / `WorkflowTemplate` / `EventBus` /
  `EventSource` / `Sensor` objects.
- KubeDiagrams is the only tool with vendored, ready-to-use config
  examples for both shoggoth-relevant CRD families (Argo, External
  Secrets). Using any other tool would require writing custom CRD
  mapping from scratch.

# Repository Maintenance

## Dependency update tooling

The requirement that decided this: a bump tool must rewrite version numbers in
the mounted files and nothing else. No clone, no branch, no commit, no push, no
pull request — the developer reviews `git diff` locally and commits. Everything
below is judged against that single constraint first and feature breadth
second.

### Selected

- **[Updatecli](https://github.com/updatecli/updatecli)** (Apache 2.0) — v0.123.0, `make update`
  - + its designed flow *is* the requirement: a pipeline is `sources` (read a
    version from a registry) feeding `targets` (write it into a file). There is
    no commit step in the model.
  - + `scms: {local: {disabled: true}}` disables the local-git
    auto-configuration outright.
  - + no credentials of any kind: every source is a public read.
  - + no preconditions on the repo state: no token, no pristine tree, no
    branch, no upstream to be in sync with. Works on a dirty tree
    mid-refactor.
  - + `file` targets use `matchpattern`/`replacepattern`, so a bump is a
    surgical regex replacement rather than a YAML re-serialisation, keeping
    comment-heavy files such as `values.yaml` byte-identical apart from the
    tag.
  - + `file.content = reg.ReplaceAllString(...)` is a *global* replacement, so
    the three identical `external-secrets` lines and the two `angie` lines
    across two files are one target each, not three and two.
  - + `os.Create` truncates in place, so file ownership and mode survive and
    the container runs as the invoking uid.
  - + the manifest lives in `make/updatecli.yaml` while every path in it is
    repo-root-relative. `options.relativepaths` is therefore left unset: the
    default `workingdirectory` resolves them against the process working
    directory, which the make target pins to the repo root with `-w`. Setting
    `manifest` would anchor them next to the manifest and force a `../` onto
    forty paths.
  - - **both published images declare `VOLUME /tmp`**, and docker initialises
    that anonymous volume root-owned, so a container running as the invoking
    uid cannot create `$TMPDIR/updatecli` and dies with
    `mkdir /tmp/updatecli: permission denied` before it has read a single
    manifest — which rules both images out rather than calling for a
    workaround. (The non-slim image also pins `USER updatecli`, uid 1000,
    which would break the in-place file rewrite for any other uid.)
    updatecli therefore runs from the `client` stage of
    `shoggoth/data/dockerfiles/tools`, which is built FROM alpine and has no
    `VOLUME /tmp` at all: `os.TempDir()` lands in the container's own /tmp,
    which the invoking uid can write, and the scratch is lost with the
    `--rm` container. That image
    does carry curl, git and a shell, so what keeps the pipeline off the
    network is the manifest rather than the base: `make/updatecli.yaml`
    declares no `shell` or `git` resource and disables `scms.local` outright;
    its `gittag` sources read public remotes and its registry sources read
    public registries. A new `source:` of another kind has to be checked
    against that.
  - - **the honest cost: a `source` and `target` declaration for every managed
    pin**, against Renovate's two-line `extends` plus two `customManagers`.
    One source per image is not optional — a source emits one version, and a
    target consumes exactly one `sourceid`.
  - - **no submodule support, and no way to bolt it on.** A submodule pointer
    is a gitlink (mode `160000`) recorded in the superproject's index and
    tree, not in any file, so a `file` target has nothing to match against;
    `.gitmodules` carries only `path` and `url`, never a commit SHA; and no
    file in the Updatecli repository mentions "submodule" at all. Neither
    published image ships git, which also rules out the `shell` resource —
    it would need the binary and would mutate `.git/modules/`, outside the
    "files only" constraint. The two CRD submodules
    (`shoggoth/crd/argo-workflows`, `shoggoth/crd/external-secrets`) are
    therefore pinned in `shoggoth/crd/versions.yaml` with the `yaml`
    resource (`file` + `key`, `value` defaulting to the source output), and
    the `update` target checks each submodule out to the tag it names. That
    keeps the version bump inside the constraint and leaves the git
    operation to the make target, where it is visible and reviewable; the
    alternative — vendoring the CRDs and downloading them from a `make`
    target — was rejected because it hides CRD schema changes inside a
    generated file instead of a submodule bump.
  - - Ansible collection pins in `ansible/requirements.yml` are maintained
    manually and deliberately remain outside Updatecli, so a major
    collection upgrade requires explicit review.
  - - the four GitHub Action pins need `gittag` + `regex/semver` with
    `regex: '^v([0-9]+)$'`: GitHub *releases* do not carry the moving major
    tags (`v7`, `v4`), only the full versions, so `githubrelease` would report
    nothing to do.
  - - `gittag` has **no `tagfilter` field** — only `versionfilter`. Tag
    restriction has to be expressed as a `versionfilter` regex, which is a
    different mental model from `dockerimage`'s two-stage
    `tagfilter` → `versionfilter`.
  - - `tagfilter` must be written by hand per image. Updatecli's own heuristic
    (`getTagFilterFromValue`) is wrong for this tree: it turns `18-alpine` into
    `^\d*-alpine$`, which matches `19-alpine` but not `18.1-alpine`, so a patch
    bump would be reported as a major bump. The rule adopted here is that the
    filter is derived from the *shape* of the current pin — one or more numeric
    components plus a literal prefix/suffix and nothing else — which is what
    keeps `latest`, `main`, `-nightly`, `-rc`, `-dev`, `-s390x`, `-amd64`, bare
    major tags (`28`, `6`) and other moving tags out of the candidate set.
  - - registry quirks have to be known, not discovered. go-containerregistry
    pages with `defaultPageSize = 1000`, so ghcr returns everything in one
    request; Docker Hub caps a repository's tag list at 1000 entries, which
    already evicted `grafana/tempo:3.0.3` — the pin is unfindable even though
    the filter still correctly selects `3.1.1`.
  - - `GetVersion()` returns `OriginalVersion`, and `replaceall` is applied
    only in the `regex`, `regex/semver` and `regex/time` branches — not in
    `semver`. That is why `18-alpine` needs no `replaceall`: `regex/semver`
    remaps the extracted `18.7` back to the full original tag `18.7-alpine`
    while comparing only `18.7`.
  - - `file` targets hard-fail on any listed file that does not match
    (`no line matched in file %q for pattern %q`) unless `searchpattern` is
    set, so each target's file list has to name exactly the files holding that
    pin. There is no glob-and-hope mode worth using.
  - - a capture group is what the changelog reports as the current version;
    with the prefix in group 1 the multi-line targets (`ansible.posix`,
    `kubernetes.core`, `gadget.tag`) report the prefix instead of the version.
    Harmless here — no scm means no changelog — but it is a real paper cut.
- ~~**[Renovate](https://github.com/renovatebot/renovate)**~~ (AGPL-3.0) —
  replaced by Updatecli
  - + by far the least config for the coverage: `config:recommended` +
    `group:all` plus two `customManagers` (chart templates and `make/*.mk`)
    handles all 36 image references, the Actions and the Galaxy collections
    out of the box, including per-ecosystem datasources this tree would
    otherwise hand-roll.
  - + `rangeStrategy: "pin"` and per-`packageRules` exclusions are one line
    each.
  - - **local mode has no "update files without committing" mode.* Renovate
  - - it needs a GitHub token (read-only scope suffices, but it must exist and
    must be in the environment), because Renovate reads `renovate.json`
    through the platform API rather than from the working tree.
  - - it requires a pristine tree on the base branch, in sync with upstream:
    `syncGit()` resets the mounted tree to `origin/<base branch>` and would
    otherwise delete untracked files. `renovate.json` itself must be committed
    and pushed, or the run silently falls back to the default config — which
    *does* create branches and PRs.
  - - the container is ~1 GB with Node and git, against Updatecli's
    ~120 MB with neither.
- <https://github.com/dependabot/dependabot-core> (MIT)
  - + the reference implementation, and the same `config:recommended`-style
    breadth as Renovate for far less config.
  - - designed for the hosted GitHub service: it authenticates as a GitHub App
    and its only output is a pull request.
  - - no Ansible Galaxy manager.
- <https://github.com/crazy-max/diun> (MIT)
  - + the best tag *watching* available: 20+ registries, per-image filters,
    notifications to everything.
  - - watch-only by design. It has no file target, so it can tell you a pin is
    stale but cannot rewrite it.
- <https://github.com/fluxcd/flux2> + Image Automation (Apache 2.0)
  - + the GitOps-native answer: `ImagePolicy` selects a tag and
    `ImageUpdateAutomation` commits it back to the repo.
  - - it commits and pushes by design. It also needs a running controller
    inside the cluster, so a bump becomes a cluster operation rather than a
    local one, and it only covers images the cluster actually reconciles (not
    `make/k3s.mk` or the Actions).
- <https://github.com/argoproj-labs/argocd-image-updater> (Apache 2.0)
  - + same idea, tighter Argo CD integration, writes commit messages and PRs.
  - - same objection: its output is a commit (optionally a PR), and it needs a
    running Argo CD.

## Chart validation

`make/lint.mk` carries nine `helm_lint_*` targets. The finding that decides
everything below: **only two are generic validation** (`chart`, `render`). The
other seven encode invariants that exist only because of how this chart is
written, so the question is not which tool replaces them but which tool
can express a `--set` toggle or a two-render comparison.

| target | what it needs | off-the-shelf? |
|---|---|---|
| `helm_lint_chart` | template parse, `Chart.yaml` metadata | yes — any renderer |
| `helm_lint_render` | render succeeds, non-empty | absorbed by any renderer |
| `helm_lint_dupes` | duplicate mapping keys in the render | kubeconform `-strict` |
| `helm_lint_netpol` | `podSelector` resolves to real pods | kube-linter `dangling-networkpolicy*` |
| `helm_lint_roledef` | `roleRef` resolves in the same render | kube-linter CEL, conftest |
| `helm_lint_gadget_scope` | one string, three spellings, equal | kube-linter CEL, conftest |
| `helm_lint_inspektor` | gated job absent from embedded config | kube-linter CEL, conftest |
| `helm_lint_gates` | each `services.<k>.enabled=false` removes ≥1 resource | **conftest only** |
| `helm_lint_rollout` | ConfigMap change changes the pod template | **conftest only** |
| `helm_lint_collision` | cluster-scoped names distinct across instances | **conftest only** |
| `helm_lint_embedded` | `config.yaml` block scalars parse | none |

- **[kube-linter](https://github.com/stackrox/kube-linter)** (Apache-2.0) — v0.8.3, 2026-03-10
  - + **renders a Helm chart itself, in-process.** `pkg/lintcontext/parse_yaml.go`
    calls `helmEngine.Engine{LintMode: true}.Render(...)`; the package imports
    `helm.sh/helm/v3/pkg/chartutil` and contains no `exec.Command`. No `helm`
    binary, so it adds no prerequisite and works offline.
  - + 63 built-in checks, plus `schema-validation` — a bundled kubeconform
    template (`schemaLocations`, `cache`, `skipKinds`, `rejectKinds`,
    `kubernetesVersion`, `strict`, `ignoreMissingSchemas`), off by default.
  - + **extensible via CEL.** The `cel-expression` template takes a user-written
    expression with `object` (current) and `objects` (every object in the
    context) bound; a non-empty string is a violation. The other 71 templates
    are compiled-in Go, so this is the only escape hatch.
  - - `lint` has **no `--values`, `--set` or `--namespace`** — only `--config`,
    `--fail-if-no-objects-found`, `--verbose`, `--format`, `--output` and the
    deprecated `--fail-on-invalid-resource`.
  - - release name and namespace are **hardcoded** (`test-release` / `default`)
    and only `values.yaml` defaults are used. Harmless here — all 72 templates
    use `.Release.Namespace`, every `.Values.<top>` they reference exists in
    `values.yaml`, and `shoggoth.yaml` sets no `services` keys — but it breaks
    the moment the instance config starts toggling services.
  - - **cannot compare two renders.** `objects` is scoped to one lint context
    and the CEL binding exposes the K8s object only, not its source file, so
    there is nothing to partition on. Rendering each variant under a different
    release name does not work either: `shoggoth.fullname` derives from
    `.Release.Name`, so every resource name changes and the comparison collapses.
- **[kubeconform](https://github.com/yannh/kubeconform)** (Apache-2.0) — v0.8.0, 2026-06-04
  - + `-strict` rejects additional properties *and duplicated keys*, which is
    exactly what `helm_lint_dupes` was written for.
  - + CRD schemas from datreeio/CRDs-catalog. The chart's only non-core kinds
    are `ExternalSecret` and `SecretStore` at `external-secrets.io/v1` and
    `PushSecret` at `external-secrets.io/v1alpha1`; all three are present.
  - - **does not render.** Helm support is only the third-party
    `jtyr/kubeconform-helm` plugin; the supported pattern is piping
    `helm template` in, which costs a second render.
  - - does not cover server-side admission validation (CRD CEL rules).
- **[conftest](https://github.com/open-policy-agent/conftest)** (Apache-2.0) — v0.71.1
  - + **the only candidate that can compare renders.** `--combine` builds
    `input` as `[{path, contents}, ...]`, so a policy partitions on the source
    file — the tag kube-linter lacks. This is what makes `gates`, `rollout` and
    `collision` expressible at all.
  - + `--data` loads `.json`/`.yaml` under the directory prefix, so `values.yaml`
    or a base render can be a constant.
  - + `conftest verify` unit-tests a policy against a committed fixture render.
    The make checks have no test that is not the chart itself.
  - - zero built-ins; everything is hand-written Rego.
  - - `-n` **defaults to `["main"]`** and `check()` skips modules whose package
    path is not an exact match, so `package shoggoth.*` runs zero rules silently
    without `-n 'shoggoth.*'`.
  - - without `--combine` a multi-doc stream is split and each document is
    evaluated alone, so a policy written for the combined shape sees one object
    and silently passes.
- Skipped: **kubeval** v0.16.1 (last release 2021-03-30) and **datree** 1.9.19
  (2023-07-23) are unmaintained. **pluto** v5.24.5 finds deprecated APIs, which
  this chart does not use. **polaris** v10.2.6 and **kube-score** v1.20.0
  overlap kube-linter's check set and render nothing natively.

### Composition

kube-linter accepts files as well as directories, and a plain multi-doc `.yaml`
goes through `loadObjectsFromYAMLFile` → `loadObjectsFromReader`, which loops
over a `yaml.NewYAMLReader`: **all documents land in one lint context**, so the
cross-object checks (`dangling-service`, `mismatching-selector`,
`dangling-networkpolicy`) see the whole render. An explicitly-passed file loads
even without a `.yaml` extension. There is **no manifest-dump mode** — only
JSON/SARIF/plain *result* formatters — so kube-linter's render cannot be
forwarded to conftest; the render has to come from `helm template` and feed both:

```make
helm template shoggoth-lint $(SHOGGOTH_CHART_ROOT) --namespace lint \
	$(SHOGGOTH_HELM_VALUES) > ${LINT_RENDER}
kube-linter lint ${LINT_RENDER} --config make/kube-linter.yaml
```

The same render also feeds the `yq` targets in `make/lint.mk` — that is the
whole reason the render is a file with a stable name rather than a pipe.

**Never point kube-linter at the directory.** `contextsByDir` merges every
`.yaml` file in a directory into one context, so `base.yaml` and `gate-*.yaml`
under `${LINT_TMP_DIR}` would merge into a single render — duplicate object
names, and the `dangling-*` checks comparing against the wrong render.

### Noise

Default kube-linter checks are not a drop-in gate. Of the 35 podspec-bearing
templates of 72: `resources:` in 31, `livenessProbe` in 31, `readinessProbe` in
32, `readOnlyRootFilesystem: true` in **5**, `runAsNonRoot: true` in **5**,
`allowPrivilegeEscalation: false` in 4. `values.yaml` has no `global`,
`resources`, `securityContext` or `podSecurityContext` key, so
`no-read-only-root-fs`, `run-as-non-root` and `privilege-escalation-container`
each fire on ~30 objects and need an explicit include/exclude list in a
`.kube-linter.yaml`. `hostNetwork: true` (3), `privileged: true` (3) and
`hostPath` (12) are intentional for wireguard, dind and the registry and need
`ignore-check.kube-linter.io/<check>` annotations. `latest-tag` passes: the four
`latest` hits are a runner label, a doc comment, a PodSecurity name and an nginx
MIME type, not an image tag.

### Status

**kube-linter is selected and wired in** (`make/kube-linter.yaml`,
`make helm_lint_kube_linter`, `make helm_lint_inspektor`); conftest is not.
Nothing was executed while choosing — this container has `yamllint` and
`python3` only, with no `helm`, `kubectl`, `yq`, `kubeconform`, `kube-linter`,
`conftest`, `go` or `docker`, and installing is not permitted. Every claim
above was verified against upstream source at the pinned tags, and the
implementation was verified the same way: the CEL checks simulated in Python
against all 50 cached renders plus four mutations, the schema URLs confirmed
live, the strict-mode and duplicate-key walks clean. A CEL compile error
would surface on the first real `make helm_lint_kube_linter` run, loudly.

It runs from the `client` stage of `shoggoth/data/dockerfiles/tools` — the binary is
fetched from the upstream release asset, the version pinned in the Dockerfile's
`ARG`s, and `make/lint.mk` spells the binary out because the image has no
`ENTRYPOINT` — so kube-linter is not a host install and docker is the
prerequisite. The schema check needs a CA bundle: kube-linter fetches its
schemas over HTTPS and Go builds its root pool from
`crypto/x509/root_linux.go`'s `certFiles`/`certDirectories`, which the stage
satisfies with `ca-certificates` in its apk list.

**The first real run failed, and the failure was not in the checks.**
`make helm_lint_kube_linter` aborted at registration with
`unknown object kind: ConfigMap` for the three ConfigMap-scoped CEL checks.
`scope.objectKinds` is validated against kube-linter's compiled-in registry
(`pkg/objectkinds`), which holds 25 names — the workload, RBAC and networking
kinds. `ConfigMap` is not one of them, and neither is `Secret`: kube-linter
registers only kinds that carry a pod spec or a workload identity, and the
plain config kinds were never added. Registering one is a Go change
(`objectkinds.RegisterObjectKind`, as the cert-manager example in
`docs/custom_resource_template_test.go` does); the config file has no field
for it, so a ConfigMap-scoped check is unreachable from YAML. The failure is
at least loud — it happens before a single document is read, never as a
silently disabled check.

The fix was to scope those three to `Any`, the only config-level escape, and
move the filtering into the expression, where it already was in substance:
each guards on something unique to its object before it dereferences
anything. `otelcol-config` is the only object of that name in the render and
`type: gadget-instance` the only such label, both verified against the
current 278-document render, and the guards are kind-independent so they do
not depend on TypeMeta surviving the decode. Re-verified after the change:
544 object evaluations across the base and gadget-off renders, zero
evaluation errors and zero fires, then four mutations each fired exactly
once. `dangling-clusterrole-ref` keeps its `ClusterRoleBinding` scope, which
is one of the 25, and still evaluates against 10 objects rather than all 278.

**Then the run failed again, and this one was a real bug.** With the scope
fixed, kube-linter got further and reported
`invalid argument to has() macro` on `has(object.data["config.yaml"])`. That
is a *parse-time* rejection: `cel/macro.go`'s `HasMacroExpander` accepts only
`ast.SelectKind` and rejects everything else, so `has()` takes a field
selection and nothing else — not an index expression, and not a call. The
idiomatic map-key presence test is `"key" in map`, which cel-go documents as
"test whether a value exists in a list, or a key exists in a map". Three
occurrences, in three checks, all written by the same mistake.

It was missed because the Python harness that stood in for cel-go modelled
`has()` as a generic key-path lookup and therefore accepted any argument
shape; cel-go does not, and the failure is at compile time so it never
reached the evaluation the harness was checking. The harness now carries a
`validate_has_args` pass that enforces cel-go's rule against the expressions
as written in `make/kube-linter.yaml`, regression-tested against the
pre-fix expression. Everything else in the expressions type-checks:
`object.data["config.yaml"]` is `dyn` and `isAssignable(dyn, string)` is true,
so `.contains()` resolves; and `in` on a map is key membership at runtime
because `inAggregate` dispatches on `traits.ContainerType`, which both lists
and maps implement.

The lesson generalises past this one bug: a Python stand-in for a real
evaluator is only as good as the restrictions it reproduces, and it
reproduced none of cel-go's. Every claim in this section about the CEL
checks is now backed by a check that reads the config file itself, not a
hand translation of it.

**Then the run failed a third time, and the cause was in the Makefile.**
Eleven errors: six schema-validation failures — three Services
(`registry`, `web-external`, `wireguard`) with `/spec/ports/0/port` null and
`targetPort` failing its `oneOf`, and the same three Deployments with a null
`containerPort` and null probe ports — and five probe-port findings,
`liveness-port`/`readiness-port` on `dns`'s coredns container over 8181 and
`readiness-port`/`startup-port` on `external-secrets-cert-controller` and
`external-secrets-webhook` over 8081.

The six were not the chart's. `make/lint.mk` referenced `SHOGGOTH_HELM_VALUES`
and nothing ever defined it, so every lint render ran `helm template` with no
`--values` at all — and `make` does not warn about an undefined variable
referenced in a recipe, it expands it to the empty string. With no values
file, every default in `values.yaml` renders, and every default there is an
empty string: `network.*.hostPort: ""` gives `port: `, which is YAML null and
exactly what the schema rejected; `identity.domain`/`dnsIp`/`instanceDir` empty
gave the `dns` Service `clusterIP: None`, hostPaths under
`/var/lib/rancher/k3s/storage//`, and seven containers with empty-string env
values. So the gate had been validating a render that describes nothing
deployable — `make helm_lint_kube_linter` was, in effect, linting a broken
manifest that gets shipped to nobody. `SHOGGOTH_HELM_VALUES = --values
$(SHOGGOTH_CONFIG)` is now defined in the `Makefile`; the lint targets cannot
reuse `SHOGGOTH_HELM_COMMON_ARGS` because that also carries `--namespace
$(INSTANCE)` and they render into namespace `lint`.

The five probe-port findings are the other half, and they are not
values-dependent: three containers take `--healthz-addr=:8081` (or listen on
8181) and probe that port in a `readinessProbe`/`livenessProbe`/`startupProbe`
without declaring it in `ports:`. kube-linter's `readiness-port`,
`liveness-port` and `startup-port` checks compare a probe's port against the
declared containerPorts and report an undeclared one whether or not anything
is listening, so all five are real declarations missing — the processes do
listen. `external-secrets.yaml` was internally inconsistent about it: the main
`external-secrets` controller declared `containerPort: 8081 / name: ready`
while `cert-controller` and `webhook`, which take the same
`--healthz-addr=:8081` flag, did not. All three now declare it, and coredns
declares 8181.

The consequence for everything above: every count in this section — the
278-document render, 41 ConfigMaps, 10 ClusterRoleBindings, 61 containers and
the "55 of 61" tallies, 18 kinds, the 544 object evaluations and 259 of the
CEL evaluations — was measured against the no-values render. Those numbers
described a manifest with null ports, a null clusterIP, doubled slashes in
hostPaths and seven empty env values. They need re-measuring against the real
render; `make helm_lint_render` regenerates it, and this container has no
`helm` to do it. Nothing here claims the gate is green.

What moved and what stayed:

| invariant | now |
|---|---|
| `dupes` — duplicate mapping keys | kubeconform `strict: true` inside the schema check |
| `roledef` — `roleRef` resolves | `dangling-clusterrole-ref`, CEL |
| `gadget_scope` — one string, three spellings | `gadget-scope-name-matches-metrics` + `gadget-scope-keep-regex`, CEL |
| `inspektor` — gated job absent | `inspektor-job-gated`, CEL, plus two non-vacuity greps |
| `netpol` forward half | built-in `dangling-networkpolicy` / `dangling-networkpolicypeer-podselector` |
| `gates`, `rollout`, `collision`, `embedded`, `chart`, `render` | stayed in `make/lint.mk` |
