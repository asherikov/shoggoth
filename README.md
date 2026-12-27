- [Introduction](#introduction)
  - [Goals](#goals)
  - [Disclaimer](#disclaimer)
  - [Requirements](#requirements)
    - [Host](#host)
    - [Control node](#control-node)
  - [Comparison](#comparison)
- [Features](#features)
- [Architecture](#architecture)
  - [Cluster diagrams](#cluster-diagrams)
    - [Legend](#legend)
    - [Public exposure](#public-exposure)
    - [Host exposure](#host-exposure)
    - [VPN exposure](#vpn-exposure)
      - [VPN UI](#vpn-ui)
      - [VPN caching](#vpn-caching)
      - [VPN AI](#vpn-ai)
  - [Services outside of VPN](#services-outside-of-vpn)
  - [Service interaction diagram](#service-interaction-diagram)
  - [Interaction with the client and external
    services](#interaction-with-the-client-and-external-services)
  - [Bringup order](#bringup-order)
  - [Monitoring](#monitoring)
  - [Shoggoth slave container](#shoggoth-slave-container)
  - [Repository manifest](#repository-manifest)
  - [Authentication](#authentication)
- [Client Configuration](#client-configuration)
  - [Caveats](#caveats)
  - [Service Usage Examples](#service-usage-examples)
  - [Server Management](#server-management)
- [Troubleshooting](#troubleshooting)
- [Known issues](#known-issues)
- [References](#references)
  - [Helm migration](#helm-migration)
  - [Chart template conventions](#chart-template-conventions)
  - [Agentic coding](#agentic-coding)
- [TODO](#todo)
  - [Gitea](#gitea)

Introduction
============

`shoggoth` is a self-hosted agentic development multitool intended for personal
use.

Goals
-----

- Build an environment where coding agents work as team members, execute
  assigned tasks, perform and respond to code reviews.

- All components of the system should be open source, self-hostable, and
  replaceable by similar software.

Disclaimer
----------

- This is an experimental project in an early development stage, do not expect
  it to work out of the box.

- Security is non-existent: it is currently not a priority and shoggoth is
  supposed to be running in a local network only.

- The project is tailored for my primary stack (Ubuntu/C++/python) and working
  style (no IDE, everything-as-code).

Requirements
------------

The Makefile and chart assume specific tool versions. The "Version" column
lists the minimum; newer is fine unless called out.

### Host

The host runs k3s and the chart workloads.

| Tool        | Version   | Notes                                                                                                                                                                              |
|-------------|-----------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| k3s         | ≥ 1.34    | Required for pod-level `ttlSecondsAfterFinished`, container-level `restartPolicy`. |
| kernel      | ≥ 5.10    | Required for Inspektor Gadget |

### Control node

The control node runs the Makefile and the client toolchain container.

| Tool        | Version   | Notes                                                                                                                                                                              |
|-------------|-----------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| docker      | any recent | Runs the control-node toolchain from `asherikov/shoggoth_tools:client`. |

Comparison
----------

### Task management

- `shoggoth` differs from most of kanban tools for agentic coding in its focus
  on integration of 3rd-party components rather than from-scratch development
  and covers wider range of functionality: source code hosting, VPN, caching,
  agent containerization, etc. At the same time agentic workflows currently are
  not as advanced as those provided by other projects:

  - <https://github.com/BloopAI/vibe-kanban> (discontinued) and forks, e.g.,
    <https://github.com/dexloom/vibe-kanban-indie>.
  - <https://github.com/multica-ai/multica>
  - <https://github.com/kdlbs/kandev/>

- `shoggoth` is not intended for local desktop usage like
  <https://github.com/antopolskiy/kanban-md>.

### Agentic workflow engines

- `shoggoth` relies on general purpose workflow engine for automation, which, in
  my opinion provides more flexibility than a purpose built engine, e.g.,
  <https://github.com/AgentWrapper/agent-orchestrator>,
  <https://github.com/coleam00/Archon>,
  <https://github.com/catlog22/maestro-flow>.

Features
========

Shoggoth includes a number of containerized services that are available under
configurable domain, set to `s.local` by default. License identifiers refer to
the upstream software unless noted.

- Networking:
  - `wireguard.` — WireGuard VPN server with web management UI
    (<https://github.com/wg-easy/wg-easy>), most services are available only
    through VPN connection. License: `AGPL-3.0` (wg-easy), `GPL-2.0`
    (WireGuard).
  - `web-external.` — TLS-terminating reverse proxy
    (<https://en.angie.software/angie/>) that provides HTTPS access to the
    WireGuard web UI from outside the VPN, by server IP address.
    License: `BSD-2-Clause`.
  - `dns.` — CoreDNS <https://coredns.io/> domain aliasing and DNS blacklisting
    with StevenBlack/hosts <https://github.com/StevenBlack/hosts>.
    License: `Apache-2.0`; blacklist data: `MIT`.
- Caching:
  - `apt-cache.` — Debian/Ubuntu package caching proxy
    <https://github.com/sameersbn/docker-apt-cacher-ng>. License:
    `BSD-4-Clause` (apt-cacher-ng), `MIT` (container image).
  - `registry.` — Container image registry with pull-through caching (zot)
    <https://zotregistry.dev/>. Available from VPN clients and the host;
    listens on the k3s node IP assigned to loopback. License: `Apache-2.0`.
  - `python-cache.` — Python package caching proxy, served by
    <https://en.angie.software/angie/> (proxy_cache to pypi.org).
    License: `BSD-2-Clause` (Angie).
  - `build-cache.` — build cache server for ccache/sccache, served by
    <https://en.angie.software/angie/>. License: `BSD-2-Clause` (Angie).
- Development:
  - Gitea development suite:
    - `git.` — Gitea Git server <https://about.gitea.com/>.
      License: `MIT`.
    - `git-pages.` — Git Pages static site hosting <https://git-pages.org/>.
      License: `0BSD`.
    - `gitea-runner.` — Gitea Actions runner
      <https://docs.gitea.com/next/usage/actions/act-runner>.
      License: `MIT`.
  - `argo.` — Argo Workflows UI, controller, and webhook receiver
    <https://argo-workflows.readthedocs.io/>. License: `Apache-2.0`.
  - `slave-dind.` — Docker-in-Docker service for CI and workflow executors:
    DinD daemon + ci-cache + git-cred sidecar (ssh-agent +
    git-credential-cache for every CI container). License: `Apache-2.0`
    (Docker).
  - `cdash.` — CDash test result dashboard <https://github.com/Kitware/CDash>.
    License: `BSD-3-Clause`.
  - `it-tools.` — collection of online tools for developers
    <https://github.com/sharevb/it-tools>: timezone, date, ical and
    geo-coordinates converters among them. License: `GPL-3.0`.
  - `fusion.` — self-hosted RSS feed reader
    <https://github.com/0x2E/fusion>, a single container with a local
    database; no authentication (reachable only through VPN).
    License: `MIT`.
- Project management:
  - `redmine.` — Redmine project management server <https://www.redmine.org/>.
    License: `GPL-2.0-or-later`.
  - `zulip.` — team chat with bots for notifications and AI-assisted
    conversations <https://zulip.com/>. License: `Apache-2.0`.
- LLM and coding agents:
  - `litellm.` — LLM proxy (<https://github.com/BerriAI/litellm>) with MCP
    gateway. License: `MIT`.
    - `localai.` — local LLM model server <https://github.com/mudler/LocalAI>.
      License: `MIT`.
    - `mcp-gitea.` — Gitea MCP server <https://gitea.com/gitea/gitea-mcp>.
      License: `MIT`.
    - `basic-memory.` — Basic Memory MCP server <https://basicmemory.com>.
      License: `AGPL-3.0-or-later`.
    - `basic-memory-ui.` — SilverBullet notes UI for the Basic Memory
      knowledge base <https://silverbullet.md/>. License: `MIT`.
    - `headroom.` — LLM context-compression proxy used by LiteLLM
      <https://github.com/headroomlabs-ai/headroom>. License: `Apache-2.0`.
    - `crawl4ai.` — Crawl4AI web page fetcher <https://crawl4ai.com/> with a
      built-in MCP server, exposed to agents through the litellm gateway;
      cluster-only, no VPN ingress. License: `Apache-2.0`.
- Grafana monitoring suite:
  - `grafana.` — observability dashboard (traces, metrics, logs)
    <https://grafana.com/>. License: `AGPL-3.0`.
  - `loki.` — log aggregation backend <https://github.com/grafana/loki>.
    License: `AGPL-3.0`.
  - `tempo.` — trace storage backend <https://github.com/grafana/tempo>.
    License: `AGPL-3.0`.
  - `victoria-metrics.` — metrics storage backend
    <https://github.com/VictoriaMetrics/VictoriaMetrics>.
    License: `Apache-2.0`.
  - `otelcol.` — OpenTelemetry Collector (hostmetrics + docker_stats → OTLP)
    <https://opentelemetry.io/docs/collector/>. License: `Apache-2.0`.
  - `gadget.` — Inspektor Gadget daemon
    (<https://github.com/inspektor-gadget/inspektor-gadget>) recording which
    workloads talk to each other and how much traffic flows.
    License: `Apache-2.0`.
- User and secret management:
  - `openldap.` — OpenLDAP directory for centralized authentication
    <https://github.com/osixia/docker-openldap>. License: OpenLDAP Public
    License 2.8.
  - `authelia.` — SSO portal and OIDC provider
    <https://www.authelia.com/> in front of the OpenLDAP directory; adoption is
    partial -- only for the services that require authentication and support
    SSO. License: `Apache-2.0`.
  - `phpldapadmin.` — OpenLDAP web interface
    <https://github.com/leenooks/phpLDAPadmin>. License: `GPL-2.0-or-later`.
  - `openbao.` — secret management <https://openbao.org/>.
    License: `MPL-2.0`.
  - `external-secrets.` — Kubernetes secrets synchronization controller and
    webhook <https://external-secrets.io/>. License: `Apache-2.0`.
  - `reloader.` — Stakater Reloader for change-driven workload restarts
    <https://github.com/stakater/Reloader>. License: `Apache-2.0`.
- Web (internal):
  - `<domain>` — static welcome home page, served by `angie`.
    License: `BSD-2-Clause` (Angie).
  - `api.` — single entry point for other services’ API, served by `angie`.
    License: `BSD-2-Clause` (Angie).

Architecture
============

The system consists of:

- A set of services deployed on K3s, with manifests located in `shoggoth/k3s`
  subfolder.
- A set of utilities for (remote) control over K3s deployment, refer to
  `Makefile` for more information.
- A setup script for configuration of service clients.

The main use-case is to run the services on a dedicated headless server and use
or control them from multiple client computers.

Most services are available only when connected to VPN.

Cluster diagrams
----------------

### Legend

![Cluster legend](docs/shoggoth_legend.svg)

### Public exposure

Public exposure is the intentionally small trust boundary outside the private
network. Its purpose is to let remote clients establish and manage VPN access
without exposing the rest of the system.

![Cluster public](docs/shoggoth_public.svg)

### Host exposure

Host exposure covers access from the Kubernetes node itself. Its purpose is to
support host-level workloads and node-local tooling that must not depend on VPN
client connectivity.

![Cluster host](docs/shoggoth_host.svg)

### VPN exposure

VPN exposure is the private trust boundary for clients connected through
WireGuard. Its purpose is to provide access to the system's services for
everyday use and administration.

#### VPN UI

The VPN UI view focuses on browser-facing access from VPN clients. Its purpose
is to document the user-facing service surface without expanding into backend
dependencies.

![VPN UI](docs/shoggoth_vpn_ui.svg)

#### VPN caching

The VPN caching view focuses on cache access from VPN and host clients. Its
purpose is to document client-to-cache relationships and their organizational
scopes.

![VPN caching](docs/shoggoth_vpn_caching.svg)

#### VPN AI

The VPN AI view shows the AI coding agent and LiteLLM with their direct service
and telemetry connections, within the client scope, together with their public
Internet dependencies.

![VPN AI](docs/shoggoth_vpn_ai.svg)


Monitoring
----------

Shoggoth uses the [LGTM stack](https://grafana.com/docs/) (Loki + Grafana +
Tempo + VictoriaMetrics) as the central observability backend, with an
[OpenTelemetry Collector](https://opentelemetry.io/docs/collector/) pipeline for
telemetry ingestion. Traces, metrics, and logs from services and the host system
are collected and forwarded to the appropriate backends, where they can be
viewed on the Grafana dashboards — provisioned into a "Shoggoth" folder
(Overview, Service, AI, Service Map) by the dashboard provider in
`shoggoth/chart/templates/grafana.yaml`.

Shoggoth slave container
------------------------

Shoggoth slave container includes main layers:

- <https://github.com/asherikov/ccws> build environemnt with compilers, static
  analysis tools, documentation and other utilitites, refer to
  <https://github.com/asherikov/ccws/blob/master/ccws/examples/Dockerfile>.
- <https://github.com/QwenLM/qwen-code> terminal coding agent, see
  <https://github.com/asherikov/ccws/blob/master/ccws/examples/Dockerfile.qwen>.
- `shoggoth`-sepecific set of utilities, docker file is located in
  `shoggoth/data/dockerfiles/slave`.

The slave container is intended to be used in different ways:

- plain CI/CD;
- non-interactive agentic flows, e.g., coding or reviews;
- interactive development with or without a coding agent.

Build and push the slave images with the `slave-build` Argo WorkflowTemplate:

``` bash
argo submit -n shoggoth --from workflowtemplate/slave-build
```

The workflow builds `jammy`, `noble`, and `resolute` from the deployed
`data/dockerfiles/slave` and pushes them to `registry.<domain>/slave:<distro>`.
Use `-p distros="noble"` to build a subset. The host-state deployment step
syncs `data/dockerfiles` to the node before the workflow reads it. Each
distribution builds in a separate temporary privileged DinD pod with its own
30Gi `emptyDir`; BuildKit cache is pod-local and discarded with the pod. Builds
run sequentially, and a workflow mutex serializes submissions so concurrent
workflows cannot replace the same tags mid-build. The shared `slave-dind`
daemon serves Gitea and SSH workloads.

Repository manifest
-------------------

Workflows read an optional `shoggoth.json` from the root of each project
repository. All parameters are optional. Most specify repository preferences:
global configuration can override or disable the corresponding behavior. An
absent file or field keeps the existing default behavior.

``` json
{
  "context": {
    "ros": {
      "workspace": "org/ccws-workspace"
    }
  },
  "features": {
    "ci_failures": true,
    "pull_requests": false
  },
  "agent": {
    "timeout": 600,
    "context": "AGENTS.md"
  }
}
```

| Parameter | Meaning |
|-----------|---------|
| `context.ros.workspace` | Gitea/GitHub project reference in `<user/org>/<repo>` form. Selects the CCWS workspace repository directly and implies `ccws` checkout behavior, without resolving the workspace repository through a Redmine project. If omitted, the presence of `.repos` selects `ccws`. |
| `features.ci_failures` | Boolean; default `true`. `false` disables automatic CI-failure handling. `true` has no effect and cannot enable a globally disabled feature. |
| `features.pull_requests` | Boolean; default `true`. `false` disables pull-request creation and responses to pull-request commands. Tasks still push their changes, and CI repair branches are still pushed when CI-failure handling is enabled. |
| `agent.timeout` | Positive number of seconds. Caps each agent prompt, and is respected only when smaller than the global `SHOGGOTH_AGENT_TIMEOUT`. |
| `agent.context` | Repository-relative Markdown filename to preload into agent prompts. The path must stay inside the repository. |

Authentication
--------------

Shoggoth uses [OpenLDAP](https://www.openldap.org/) (via
[osixia/openldap](https://hub.docker.com/r/osixia/openldap)) as a centralized
LDAP directory for user authentication across services that support it.

### Accounts

LDAP accounts, each serving a distinct role:

| Account    | Purpose                                                                                          |     |
|------------|--------------------------------------------------------------------------------------------------|-----|
| `admin`    | OpenLDAP administrator (`cn=admin`); LDAP management and Grafana’s admin login — same password   |     |
| `ldapauth` | Service bind account — services that authenticate users via LDAP bind as this account            |     |
| `slave`    | CI/automation account — reserved for slave containers and workflows                              |     |

The entries themselves, and the groups below, are seeded by the `data.ldif`
key of `shoggoth/chart/templates/openldap.yaml`.

### Password management

[OpenBao](https://openbao.org/) is the single source of truth for all account
passwords. The `render-ldif` init container generates SSHA password hashes and
writes LDIF files; the OpenLDAP `postStart` hook applies them on every container
start. The `prepare-openldap` init container synchronizes both root bind
password hashes from the same Secrets before slapd starts, so an existing PVC
cannot retain a stale or randomly generated root password.

Account passwords are auto-generated on first run and stored in OpenBao. The
admin password is resolved in order of priority:

1.  Existing value in OpenBao (`secret/data/openldap/admin-password`)
2.  File at `shoggoth/data/private/admin-password.txt` (first-run only; not used for rotation)
3.  Auto-generated random password (stored in OpenBao for subsequent starts)

### Group memberships

Groups are used to control access:

- **admins** — members become Gitea admins (`-admin-group admins`), Grafana
  server admins (`role_attribute_path`) and OpenBao `shoggoth-admin` holders
  (the `authelia` role's `bound_claims`). The `cn=admin` directory admin is the
  initial member. Add human admin users to this group. The OpenBao mapping
  reads the `groups` claim through the OIDC engine — OpenBao dropped the
  LDAP auth engine (openbao GH-3882) — see *OpenBao integration* below.
- **shoggoth-auth** — service bind accounts that authenticate users on behalf of
  applications. `ldapauth` is the initial member. This group has no OpenBao
  policy mapping.

The groups are seeded next to the accounts in
`shoggoth/chart/templates/openldap.yaml`; the memberof overlay that keeps
`memberOf` current is configured by the same file's `postStart` hook.

### OpenBao integration

OpenBao is the secret store; operators sign in with a bootstrap-minted token or
via the Authelia OIDC mount. Both login paths, the policy and the role fields
are documented in the `openbao-bootstrap` script in
`shoggoth/chart/templates/openbao.yaml`.

### Services

| Service | Auth method               | Notes                                                                   |
|---------|---------------------------|-------------------------------------------------------------------------|
| Gitea   | LDAP + OIDC via Authelia  | LDAP for git over SSH/HTTPS; OIDC source `authelia` for the web UI, `admins` group members become Gitea admins |
| Redmine | LDAP + OIDC via Authelia | LDAP bind as `ldapauth` with on-the-fly account creation; the web login page also offers an Authelia SSO button (`redmine_sso_suite` plugin, env-configured, no group sync) |
| CDash   | LDAP + OIDC via Authelia | LDAP bind as `ldapauth` with on-the-fly account creation; the web login page also offers an Authelia SSO button (bundled `pingidentity` Socialite driver, env-configured, no group sync) |
| OpenBao | OIDC via Authelia | `auth/oidc` mount written by `openbao-bootstrap`, role `authelia` with `bound_claims: {groups: ["admins"]}` → `shoggoth-admin`; `shoggoth-openbao-admin-token` Secret carries a token for operators and scripts, root token in `openbao-unseal-key` |
| Grafana | OIDC via Authelia         | `admins` group members become Grafana server admins; local admin login kept |
| Argo Workflows | None | No authentication at all: `--auth-mode server` with no login page, so every request to `argo.<domain>` is authorized as the `argo-server` ServiceAccount — see `shoggoth/chart/templates/argo-workflows.yaml` |
| LiteLLM | None | No authentication at all: no master key is set, so every request is accepted and the bearer token each client sends is never validated — see `shoggoth/chart/templates/litellm.yaml` |
| Zulip | OIDC via Authelia | Generic OIDC with email claim mapping and automatic signup; user registration is closed, notifications use a provisioned bot, and AI chat uses a Zulip event-queue client in the same pod |

### SSO

[Authelia](https://www.authelia.com/) is the SSO portal and OIDC provider in
front of the OpenLDAP directory: it authenticates users against the same
accounts — one factor, the LDAP password — and issues OIDC tokens to the
services that speak it. It does not replace the directory — Gitea, Redmine and
CDash keep binding to `openldap:389` as `ldapauth` directly.

There is deliberately no second factor anywhere. The portal exists so a user
signs in once, not to add a factor on top of the VPN, and a second factor that
no service can check is theatre: the OIDC clients below accept whatever the
portal vouches for. `totp`, `webauthn` and `duo_api` are therefore each set to
`disable: true` in `authelia-config.yaml`, which makes Authelia's validators
return early and its router skip the methods entirely — no registration UI, no
menu item, and no passkey login, because those routes are registered inside
the same guard as second-factor WebAuthn. Every `authorization_policy` is
`one_factor` for the same reason. Re-enabling 2FA means undoing the
`disable` blocks and switching the policies back; a secret already enrolled
survives a disable as a storage row.

The portal is reached at `authelia.<domain>`, where the pod terminates TLS
itself with the same certificate the external proxy serves, so the in-cluster
CA that `setup-client.sh --install-ca-cert` installs validates it. Sessions
last 15 minutes of inactivity and expire 12 hours after login (chart values
`authelia.session.*`). Its SQLite storage is on the `authelia-data` PVC, and
what makes that worth a volume is the OIDC opaque identifiers: the `sub` claim
every client keys its account link on is resolved out of that database, so an
`emptyDir` minted a new `sub` for every user on every boot. See
`shoggoth/chart/templates/authelia.yaml`.

OIDC clients: Grafana, Gitea, Redmine, CDash, OpenBao and Zulip. The client
registrations, their scopes, consent modes and claims
policies live in `shoggoth/chart/templates/authelia-config.yaml`; the secrets
they need are seeded into OpenBao by the `openbao-bootstrap` Job and projected
by `shoggoth/chart/templates/authelia-secrets.yaml`. Adding a client means
adding one entry to the `clients` list, one seeded path, and the matching
settings on the consuming service.

All clients are registered with `consent_mode: 'implicit'`; the reason is
documented next to the `consent_mode` key in
`shoggoth/chart/templates/authelia-config.yaml`.

Argo Workflows is deliberately not one of them. `argo-server` runs
`--auth-mode server`, the mode with no authentication at all: the UI shows no
login page and every request to `argo.<domain>` — including a browser session
from anyone who can reach it — is authorized as the `argo-server`
ServiceAccount. That is a deliberate trade for a VPN-only deployment, not an
oversight. See `shoggoth/chart/templates/argo-workflows.yaml`.

Each client differs in how it reaches the portal, and the differences are the
part worth knowing before adding a client. The mechanism behind each one is
documented in the template that configures it:

| Client  | How it reaches Authelia                                                                | Where the mechanism is documented |
|---------|----------------------------------------------------------------------------------------|-----------------------------------|
| Grafana | Generic OAuth connector; `tls_skip_verify_insecure` covers the in-cluster CA            | `grafana.yaml`                    |
| Gitea   | goth `openidConnect` provider; the CA is mounted into the pod's system trust store      | `gitea.yaml`                      |
| Redmine | `redmine_sso_suite` plugin, env-configured; a CA bundle is built for Ruby's OpenSSL     | `redmine.yaml`                    |
| CDash   | Bundled PingIdentity Socialite driver; a CA bundle is built for PHP curl                | `cdash.yaml`                      |
| OpenBao | `auth/oidc` mount written by the bootstrap Job; `oidc_discovery_ca_pem` carries the CA  | `openbao.yaml`                    |
| Zulip   | Generic OpenID Connect backend; the in-cluster CA is added to the pod's trust store            | `zulip.yaml`                      |

Some clients read the ID token rather than the userinfo response and carry
a claims policy in `authelia-config.yaml`; Gitea and CDash read userinfo only
and have none. The per-client mechanism is documented in the template that
configures it — see the table above.

Grafana is the one client whose role mapping depends on that ordering, and the
one whose local `admin` login is a separate mechanism — see *Password
management* above and `shoggoth/chart/templates/grafana.yaml`.

CDash is the client that cannot skip the consent screen; the
analysis is in `shoggoth/chart/templates/cdash.yaml`.

LiteLLM is *not* an OIDC client, and it has no authentication at all: no master
key is set, so every request is accepted and the bearer token each client
sends (`OPENAI_API_KEY`, the literal `ai` in `setup-client.sh`)
is never validated. The trade-off and the
`LITELLM_DANGEROUSLY_PERMIT_WEAK_OR_UNSET_MASTER_KEY=true` override are
documented in `shoggoth/chart/templates/litellm.yaml`.

Client Configuration
====================

Run the setup script on each client machine.

``` bash
# Generate config files in default directory `~/.config/shoggoth/`
./shoggoth/data/setup-client.sh --client-conf --domain s.local

# Generate config files in a custom directory
./shoggoth/data/setup-client.sh --client-conf /path/to/dir --domain s.local

# Configure Docker caching proxy and registry
./shoggoth/data/setup-client.sh --docker --domain s.local

# Install apt cache config to system apt config (requires --client-conf first)
./shoggoth/data/setup-client.sh --client-conf --apt-cache --domain s.local

# Configure Docker, apt cache, and generate client config files
./shoggoth/data/setup-client.sh --all --domain s.local
```

The script generates the following files when `--client-conf` is used:

| File                 | Description                            |
|----------------------|----------------------------------------|
| `env`                | Environment variables for all services |
| `apt-cache.conf`     | APT cache configuration                |
| `qwen-settings.json` | Qwen Code telemetry configuration      |

MCP server configuration and skills are provided by the shoggoth Qwen Code
plugin. Install it after running `setup-client.sh`:

``` bash
wget http://s.local/plugin.tar.gz
qwen extensions install plugin.tar.gz
```

Source the `env` file in your `~/.bashrc` or `~/.zshrc`:

``` bash
echo 'set -a; source ~/.config/shoggoth/env; set +a' >> ~/.bashrc
source ~/.bashrc
```

Caveats
-------

Neither redmine nor gitea cli clients can be configured exclusively with
environment variables. Moreover gitea cli requires user name to be specified in
addition to a token for smooth operation.

The container image registry (zot) is affected by upstream issue
[\#4357](https://github.com/project-zot/zot/issues/4357): an on-demand sync that
is interrupted (host reboot, pod restart, client disconnect at the wrong moment)
leaves a stale `.sync/<uuid>/` staging directory. On the next start, zot does
not clean these up — re-pulling the same image may re-download already-cached
layers, and in some cases every by-tag manifest GET across all repositories
hangs indefinitely. The `registry` Deployment works around this with a
`cleanup-sync-staging` initContainer that removes any `.sync` directories before
zot starts on every pod restart; if a registry pull ever hangs and
`kubectl logs deploy/registry -p` shows no progress, restart the pod to clear
the stale state. The pod’s persistent volume is preserved across restarts, so no
cached images are lost.

The container image registry (zot) also encounters upstream issue
[\#4869](https://github.com/project-zot/zot/issues/4869): garbage collection
repeatedly logs `skipping missing manifest blob while collecting referenced
blobs` for children of sparse multi-platform indexes created by on-demand sync.
Platform and attestation manifests that have not been pulled are intentionally
absent, so these warnings do not indicate cache corruption and GC continues.
The upstream issue remains open. The storage GC interval is set to 24 hours
(`gcInterval: 24h`), which reduces the frequency of the warnings without
eliminating them. Adding `platforms` to the sync configuration does not fix
this for on-demand sync. Until an upstream fix is available, filter the warning
in log collection, use `gcTimeWindow` to schedule GC off-peak, or upgrade to a
release containing the fix.

Service Usage Examples
----------------------

### APT Cache

After running `--apt-cache`, APT requests are automatically cached:

``` bash
sudo apt update
sudo apt install <package>

# View cache statistics
firefox http://apt-cache.s.local/acng-report.html
```

### Docker Registry Proxy

Docker pulls are cached after initial configuration:

``` bash
docker pull nginx:latest
docker pull ubuntu:24.04
```

### Build Cache (ccache/sccache)

Source the `env` file and build with ccache:

``` bash
set -a; source ~/.config/shoggoth/env; set +a
# CCACHE_REMOTE_STORAGE and CCACHE_REMOTE_ONLY are already set
```

### Gitea Git Server

Clone repositories via SSH or HTTP:

``` bash
# SSH (configure SSH key in Gitea first)
git clone ssh://git@git.s.local/admin/repo.git

# HTTP
git clone http://git.s.local/admin/repo.git
```

### GitHub Synchronization

Place a GitHub token in `shoggoth/data/private/github-token.txt`. On startup,
`openbao-bootstrap` mirrors it into OpenBao at `github/token`, and the
`github-mirror-sync` workflow reads the projected Kubernetes Secret.

The workflow fast-forwards branches and copies tags in both directions. Only
the Gitea default branch is pushed to GitHub; other branches are pulled from
GitHub when needed. Diverged branches and conflicting tags require manual
reconciliation. Without the token, the workflow exits successfully without
output.

### AI Provider Tokens

Provider token files live under `shoggoth/data/private`:

- `stepfun-token.txt`
- `ollama-token.txt`
- `minimax-token.txt`

StepFun is configured by default. To use another provider, set
`ai.defaultProvider` and `ai.defaultModel` in the instance configuration,
add its `tokenFileRef` under `ai.providers`, and place its token in the
corresponding file. The default provider must name an entry under
`ai.providers`; an unknown name fails Helm rendering. Only configured
providers are mirrored into OpenBao and projected into Kubernetes. All
provider routes are always exposed through LiteLLM; providers without a
configured token receive an empty credential.

On startup, `openbao-bootstrap` mirrors each configured file into OpenBao at
`ai/<provider>-token`, and the matching ExternalSecret projects it into the
`ai-<provider>-token` Kubernetes Secret. LiteLLM exposes all providers through
the `stepfun/*`, `ollama/*`, and `minimax/*` model routes. The
`shoggoth-default` model uses the provider selected by `ai.defaultProvider`
and the model selected by `ai.defaultModel`. Provider credentials are read
from environment variables populated from those Kubernetes Secrets, so
switching the default provider requires only instance values, not chart
changes.

For example, to make Ollama the default:

```yaml
ai:
  defaultProvider: ollama
  defaultModel: openai/<model>
  providers:
    ollama:
      tokenFileRef: /shoggoth/private/ollama-token.txt
```

### Gitea MCP Server (AI Agent Integration)

The shoggoth Qwen Code plugin provides the `shoggoth-mcp` MCP server, which
proxies to the Gitea and Basic Memory MCP servers via the LiteLLM MCP gateway.
Install the plugin with:

``` bash
qwen extensions install http://s.local/plugin --consent
```

### Redmine Project Management Server

Access the Redmine web interface:

``` bash
# Open Redmine in browser
firefox http://redmine.s.local

# Default credentials: admin / admin (change on first login)
```

Install plugins by cloning them into the `shoggoth/data/redmine/plugins` directory
and restarting the service. The directory is a gitignore whitelist, so a plugin
that should survive a redeploy has to be listed there (or added as a submodule,
which is how `redmine_sso_suite` is wired — see the SSO section). The SSO plugin
needs no further steps: its settings come from the chart's environment
variables, and `REDMINE_PLUGINS_MIGRATE` in the image entrypoint has nothing to
run because the plugin ships no migrations.

### Redmine MCP Server (AI Agent Integration)

1.  Log in to Redmine with administrator privileges
2.  Go to “Administration” → “Settings” → “API” tab
3.  Check “Enable REST web service”
4.  Generate “API access key” in personal settings.

MCP server configuration is provided by the shoggoth Qwen Code plugin (see Gitea
MCP section above).

### Git Pages (Static Site Hosting)

Push static sites using Gitea Actions, refer to `./examples/git-pages.yml` for
an example.

### Zulip Chat Server

Access Zulip through the VPN at `https://zulip.<domain>/` (for the default
instance, `https://zulip.s.local/`). The realm uses that root host, so
`zulip.realmStringId` stays empty. The chart runs Zulip with the PostgreSQL,
RabbitMQ, Memcached and Redis services it requires and persists all durable
state. Zulip's PostgreSQL image supplies PGroonga and the full-text-search
dictionaries that a generic image would need added separately. No separate
notification proxy or AI chat service is deployed.

Users sign in through Authelia's generic OpenID Connect backend. The initial
organization administrator is `zulip.administrator` in `shoggoth/shoggoth.yaml`;
open registration remains closed and additional users are created through OIDC
sign-in. Email addresses in Shoggoth are placeholders used as identities, not
delivery addresses. Zulip therefore uses Django's dummy email backend: SMTP is
not required, no mail is sent, and password-reset or notification emails are
unavailable.

The provisioning hook creates the shared `notifications` stream, a notification
bot and a private `ai` stream. Argo Workflows send workflow-completion messages
to the stream, and CI and service events are submitted by the Argo event
bindings. Messages go directly to Zulip's incoming-webhook API as a single
status line linked to the corresponding workflow, CI run, or service page.
Argo messages use the form `[ARGO SUCCESS sandbox command](<workflow-url>)`;
the command label identifies the operation, such as `sandbox`, `pull request`,
`container pull`, or `slave image build`. CI and service messages use the same
concise linked-line format.

The provisioning hook sets the realm's default notification sound to `none`.
New users inherit this default; existing users retain their own preference.

Redmine task status changes use a separate Argo notification binding, keeping
notifications independent of task automation. Each message links the task and
shows its subject, new status, and acting user; changes made by the local
administrator account (`Redmine Admin` in Redmine's native webhook payload)
are excluded. Running `redmine-argo-webhooks` registers the task-processor and
status-notification hooks and replaces only those Shoggoth-managed hooks.

AI chat is a Zulip event-queue client running in the Zulip pod. The bot user
has Zulip's outgoing-webhook type, but the client receives events through
Zulip's event queue and opens no listening socket. Mention
`@**AI**` in the private AI stream; it calls the configured LiteLLM model
(`shoggoth-default` by default) and replies in the same topic. Its settings are
under `zulip.ai` in `shoggoth/chart/values.yaml`, and the bot exists only when
LiteLLM is enabled.

Server Management
-----------------

Workload lifecycle is managed by the Helm chart in `shoggoth/chart/`. The
Makefile targets are thin wrappers around `helm` running in the client image,
everything applied by these targets is owned by the chart release
`shoggoth-${INSTANCE}` in namespace `${INSTANCE}`.

Key consequences of the Helm-managed lifecycle:

- `make down` is `helm uninstall`, and the uninstall removes the namespace's
  credential Secrets. The PVCs carry `helm.sh/resource-policy: keep`, so Helm
  skips them; the chart-owned Secrets do not, and do not need to — the next
  `make up` re-creates each of them with the same content. The one exception
  is the ServiceAccount token, which must not survive: a legacy SA token is
  bound to the ServiceAccount's UID, the uninstall invalidates that UID, and
  the token controller only fills an *empty* Secret, so a kept one would hold
  a credential the API server rejects for good. The chart's post-delete hook
  deletes the Secrets explicitly (see below). The PVCs, and
  the OpenBao raft on them, survive: the credential *values* live there, so
  the next `make up` re-projects the same credentials and re-mints only the
  ESO store tokens. The Namespace itself is part of the release manifest
  (`shoggoth/chart/templates/namespace.yaml`) and carries the same
  annotation, so Helm skips it too — which avoids the namespace-cascade
  that would otherwise drop the kept resources.
- A bare `helm uninstall` removes the credential Secrets too. The chart
  ships a post-delete hook (`zz-secret-purge.yaml`) that deletes the
  Secrets the External Secrets Operator projected and the ones the
  `openbao-bootstrap` Job wrote at runtime — they are in no manifest and
  carry no ownerReference, so nothing else reclaims them. Without the hook
  the uninstall leaves the ESO store token behind, and a token that outlives
  the OpenBao it was minted for is a store that can never validate again.
  The hook does NOT touch Helm's release record: `helm uninstall` purges
  that record right after the hook runs, and a record deleted twice turns
  the uninstall into "Failed to purge the release: release: not found".
- `make purge` deletes the namespace and host data; it deliberately does
  **not** run `helm uninstall` first, because the release’s record lives in the
  namespace being deleted. The cluster-scoped ClusterRoles and
  ClusterRoleBindings are per-instance (each name carries the release name),
  so deleting the namespace does not take them with it — `make purge` deletes
  them explicitly by their `app.kubernetes.io/instance` label.
- Cluster-scoped RBAC (the `ClusterRole`/`ClusterRoleBinding` pairs in
  `otelcol.yaml`, `argo-workflows.yaml` and `external-secrets.yaml`) is named
  `{{ include "shoggoth.fullname" . }}-<base>`, not the bare upstream `<base>`.
  since cluster-scoped objects have no namespace to separate instances.
- Per-service on/off goes through `helm upgrade --reuse-values --set
  services.<label>.enabled=<bool>` (Helm 3.13+). The release Secret
  (`sh.helm.release.v1.shoggoth-${INSTANCE}.v<n>`) is the only place the
  current toggles live — inspect it with
  `helm get values shoggoth-${INSTANCE} -n ${INSTANCE}`. Edit the per-instance
  config (`shoggoth/<instance>.yaml`) and run a toggle in the same call to
  apply both at once: `--values` and `--set` are layered, last write wins.

``` bash
# Fetch the cluster kubeconfig once — a fresh clone has none, needs the host's
# sudo password:
make control_setup

# Start (or upgrade) the chart release for INSTANCE=shoggoth:
make up

# Stop all services (helm uninstall); PVCs and the OpenBao data preserved,
# the namespace's credential Secrets purged by the chart's post-delete hook:
make down

# Flip a single service (no file edit; carried by --reuse-values):
make start  SERVICE=gitea-runner
make stop   SERVICE=gitea-runner
make restart_service SERVICE=gitea-runner

# View logs (kubectl + host-side pod-log fallback)
make log SERVICE=localai

# SSH to the host
make ssh

# Tear the instance down and bring it back up from scratch
make restart
```

### After `make up`

`INSTANCE` names the Kubernetes namespace and the per-instance config file
`shoggoth/<instance>.yaml`. It is **not** the Helm release name — `make up`
derives the release by prefixing `shoggoth-`, so `INSTANCE=foo` produces release
`shoggoth-foo` in namespace `foo`. Feeding the release name back in as
`INSTANCE` makes `make` look for a config file that does not exist, which leaves
every value read from it (`DOMAIN`, token paths) empty rather than
failing loudly — `make test` then curls an empty hostname and `make purge`
targets a namespace that was never created.

``` bash
INSTANCE=shoggoth            # namespace + config file name; release is shoggoth-$INSTANCE

# See what came up (kubectl runs from the client image; the container shares
# the host's network namespace, where `make tunnel_up` has bound the
# apiserver forward on the host's loopback):
docker run --rm --network host --user "$(id -u):$(id -g)" \
    -v "$PWD:/work" \
    asherikov/shoggoth_tools:client \
    kubectl get pods,svc,deployment,statefulset -n $INSTANCE

# Is the WireGuard admin password actually provided? Walks the whole
# ExternalSecret chain and exits non-zero if it is not:
make secret_check INSTANCE=$INSTANCE
make secret_check SECRET=gitea-slave-token INSTANCE=$INSTANCE

# WireGuard web UI (yq runs from the client image):
DOMAIN=$(docker run --rm -v "$PWD:/work" asherikov/shoggoth_tools:client yq -r '.identity.domain' shoggoth/$INSTANCE.yaml) && echo https://wireguard.$DOMAIN
```

Domain and DNS IP are readable straight out of the same config file:

``` bash
docker run --rm -v "$PWD:/work" asherikov/shoggoth_tools:client yq -r '.identity.domain, .identity.dnsIp' shoggoth/$INSTANCE.yaml
```

A raw `helm uninstall` removes the release without touching data — every
PVC carries `helm.sh/resource-policy: keep`, and so does the Namespace
(it *is* part of the release manifest, and Helm skipping it is what stops
the namespace cascade from taking the PVCs with it):

``` bash
docker run --rm --network host --user "$(id -u):$(id -g)" \
    -v "$PWD:/work" \
    asherikov/shoggoth_tools:client \
    helm uninstall shoggoth-$INSTANCE -n $INSTANCE
```

It does remove the credential Secrets: the chart's post-delete hook
(`zz-secret-purge.yaml`) deletes them — a credential left behind is a
credential the next install would trust. Helm's release record is not one of
them — the uninstall purges that itself, right after the hook runs.

`make down` does that, then removes the External Secrets objects in the
namespace that the chart does not render — the leftovers no Helm release
owns and no uninstall will ever remove. They are CRs, not data: the
release's own objects are rendered by the chart and are skipped whatever
their age, the Secrets the deleted objects projected are garbage-collected
through the ownerReference ESO puts on them, and the KV paths they project
from are still in OpenBao, so a recreated object re-projects them.

`make down` purges the credential Secrets through the chart's post-delete
hook (`zz-secret-purge.yaml`); the ESO store token is re-minted by the
`openbao-bootstrap` Job on the next `make up` - see that template for the
mint condition. The credential *values* are not affected — they live in the
OpenBao raft on the PVC, which `down` keeps.

Destructive operations live next door:

``` bash
make purge INSTANCE=<name>   # delete namespace, cluster RBAC, host data
make wipe_openbao           # wipe OpenBao raft + unseal-key secret
make k3s_cleanup_stale_deployments   # delete stale ESO deployments from default
make k3s_purge_orphans      # report and delete CRs the chart does not render
make drop_image_tag IMAGE=<repo> TAG=<tag>   # evict a registry tag
```

Refer to makefiles for more details.


Troubleshooting
===============

- `LiteLLM:ERROR: opentelemetry.py - 'list' object has no attribute 'get'`:
  known LiteLLM bug
  (<https://github.com/BerriAI/litellm/issues/48719>, still open) where the
  OTel callback calls `.get()` on `response_obj`, which is a list for MCP
  `tools/list` through the gateway. Non-fatal — traces still emit, just
  missing some attributes. See Known issues below for the full analysis.
- `Tempo: "failed to find segment for index"`: WAL watcher error in
  `metrics_generator` after config changes (e.g. `span_metrics.dimensions`).
  Self-healing — the watcher retries every 5 seconds and recovers once new WAL
  segments are written. If persistent, stop Tempo and delete the
  `generator/wal/` directory in the Tempo data volume before restarting.
- cmake builds fail to find packages in Ubuntu due to missing system
  information, e.g., `CMAKE_LIBRARY_ARCHITECTURE`: check that build cache is
  operational.

Known issues
------------

- The External Secrets webhook's `ValidatingWebhookConfiguration`s
  (`secretstore-validate`, `externalsecret-validate`) are shared across
  instances. They are the only cluster-scoped object that multiple
  shoggoth instances on one cluster would fight over, and unlike the RBAC
  they are **not** Helm-managed: the ESO webhook's `register-vwc` init
  container applies them with `kubectl apply` from a ConfigMap payload
  (`shoggoth/chart/templates/external-secrets-webhooks.yaml`), so Helm
  neither renames nor deletes them. The second instance's init container
  re-applies the same names with its own `clientConfig.service.namespace`,
  so the first instance's SecretStore validation is routed to the second
  instance's webhook service.

  Not fixed here because renaming the VWC is not a local change: ESO's
  cert-controller watches *every* `ValidatingWebhookConfiguration` in the
  cluster and reconciles the ones labelled `external-secrets.io/component:
  webhook`, injecting its own service reference and CA bundle into each. A
  per-instance VWC name would still be reconciled by the other instance's
  cert-controller, which is a worse failure than the shared name. Fixing it
  needs an upstream change (scope the cert-controller's watch, or let the
  webhook own its VWC name), so it is tracked separately.

- Argo Workflows webhook dispatch produces duplicate `Workflow` CRDs from
  a single webhook delivery. `argo-server` wraps the per-binding
  `client.Workflows(...).Create(...)` call in a `waitutil.Backoff` retry loop
  using `retry.DefaultRetry` (5 steps × 10 ms, `k8s.io/client-go/util/retry`).
  When the apiserver accepts the Create but the response is lost before
  argo-server reads it (transient network blip, apiserver load, kube-apiserver
  connection reaper), the client returns a transient error and Backoff retries —
  and because the workflow `Name` is freshly randomised per call
  (`wf.SetName(wf.GetGenerateName() + util.RandSuffix())`), every successful
  retry produces a fresh `Workflow` CRD. Result: one webhook delivery → two (or
  occasionally more) workflows, each spawning its own pod.

  Patchable upstream by either (a) hashing
  `{binding-name, payload-sha256, discriminator}` for an idempotent workflow
  `generateName` so retries produce `AlreadyExists: Conflict` that Backoff
  treats as success, or (b) lowering the retry budget to `Steps: 1` for the
  dispatch’s Create call (keeping retry on Watch/List operations only). In the
  meantime, the doubling is accepted. If the noise becomes problematic, a
  post-creation dedup pass can be added to the maintenance DAG
  (`shoggoth/chart/files/argo/templates/maintenance.yaml`) that finds duplicate
  workflows by `workflowEventBinding` label and sub-second `creationTimestamp`
  deltas and deletes all but the oldest — this is not implemented because the
  duplicates are inert (each is a normal Failed workflow, not a corrupted one).

  Source: `server/event/dispatch/operation.go`, the `Dispatch` and `dispatch`
  functions. To confirm argo-side (vs. gitea-side) is the source, compare
  `kubectl get workflows -n shoggoth -l workflows.argoproj.io/workflow-event-binding=gitea-pr-update`
  against gitea’s *Recent Deliveries* count for the argo webhook URL — if the
  workflow count exceeds the delivery count, the doubling is on the argo side.

- `kubectl` jsonpath extraction broken for several common forms in the
  `tools` image's `kubectl` (used by the `wait-bootstrap` init containers).
  The forms `{.data.tls.crt}`
  (dot notation for keys with dots), `{.data["X"]}` (double-quoted bracket
  form for any key), and bare `jsonpath='{.data[K]}'` inside a YAML literal
  block scalar (bash strips the inner quotes via word-splitting, leaving
  `{.data[K]}` with an unquoted key) either crash or silently return empty.
  Symptom: a `wait-bootstrap` polls 60 times × 10 s and then `FAIL`s even
  though the Secret is populated.

  Convention: read Secret data keys via `jq`, never via
  `kubectl get secret ... -o jsonpath=...`:

  ``` bash
  kubectl get secret X -n N -o json 2>/dev/null \
      | jq -e --arg k KEY '(.data[$k] // "") | length > 0' >/dev/null 2>&1
  ```

  Most containers do not read Secret data themselves — see
  “Secret dependencies are native” below: the kubelet resolves the key.
  The rule above applies to the few scripts that read a Secret themselves. To diagnose a similar failure without restarting a
  deployment, run `make log SERVICE=<name>` (init-container states, container
  logs and recent events) and `make k3s_check_secret SECRET=<name>` (whether a
  Secret exists and which of its data keys are populated).

  A `helm uninstall --wait` that wedges with `context deadline exceeded` is
  the ESO finalizer, not a slow API server: Helm deletes a known kind (the
  ESO controller Deployment) before an unknown one (the ExternalSecret CRs),
  so the controller gets its SIGTERM while the CRs it owns are still waiting
  for their finalizer to be removed. The chart answers this with a
  PRE-DELETE hook (`chart/templates/zz-eso-pre-delete.yaml`) that deletes the
  ESO CRs while the controller is still up — the controller then drains its
  own finalizers, and the uninstall has no custom resource left to wait on.
  Helm runs the hooks stored in the RELEASE record, not the ones in the chart
  on disk, so the hook applies from the next `make up` onwards; a release
  whose record lacks the hook still wedges on uninstall. If a
  `helm uninstall --wait` is itself wedged, `make down` reports the stuck CR
  kinds, clears their finalizers and retries on its own — there is no flag
  for it. A patch the kubectl context is not allowed to make is reported as
  such: the cleanup exits non-zero instead of printing "Finalizers cleared",
  and `make down` then blames the RBAC rather than the finalizer kinds. The
  scrub is scoped to this release's own objects and to objects that are
  already terminating: clearing the finalizer of an object that carries a
  `deletionTimestamp` completes its deletion, so an unscoped scrub could
  delete the CRs of a release that was installed after the one being torn
  down.

- ansible-core on the control node must satisfy the version floor in the
  Requirements table; older releases fail on hosts whose `python3` is 3.15
  with `AttributeError: module 'dataclasses' has no attribute '_is_type'`. The
  trigger is a combination: ansible-core below the floor on the control
  node, `python3` ≥ 3.15 on the target host, and any task that runs on the host
  rather than being delegated to the control node. **Fix: ansible-core at or
  above the floor on the control node** — the fixed release passes `...` as
  the `getattr` default, turning the patch into a no-op on 3.15.

- The `kubernetes` Service endpoint is stale, so pods cannot reach the API
  server even though the host's kubeconfig works. `10.43.0.1` is the Service
  ClusterIP, not the endpoint: kube-proxy DNATs it to the address published in
  the `kubernetes` Endpoints/EndpointSlice. Compare that address with
  `identity.k3sNodeIp`:

  ```sh
  kubectl -n default get endpoints kubernetes -o wide
  kubectl -n default get endpointslice \
    -l kubernetes.io/service-name=kubernetes
  journalctl -u k3s | grep -E 'Resetting endpoints|unable to sync kubernetes service'
  ```

  Changing the node address does not remove old kine master leases. If one of
  those leases is `127.0.0.1`, Kubernetes rejects the entire endpoint update
  because loopback is invalid in an Endpoints object, leaving the Service
  frozen on an older address. `make host_install_nixos` reconciles the leases
  automatically after the rebuild and keeps only `identity.k3sNodeIp`. `make up`
  checks the published endpoint before deploying and runs the same reconciliation
  when it differs; `make k3s_reconcile_endpoint` invokes it directly. The
  standalone recovery play is
  `ansible/clear_endpoints.yml -e shoggoth_k3s_expected_ip=<node-ip>`.

- `LiteLLM:ERROR: opentelemetry.py:2690 - OpenTelemetry logging error in
  set_attributes 'list' object has no attribute 'get'` (also seen with
  `'CallToolResult'` and `'DecisionsResponse'` in place of `'list'`): upstream
  bug <https://github.com/BerriAI/litellm/issues/48719>, still open. The OTel
  callback's `set_attributes` reads `response_obj.get("id")`
  (`litellm/integrations/opentelemetry.py`) guarded only by a
  truthiness check, and the whole method body sits in one `try/except` that
  logs at ERROR and calls `handle_callback_failure`.

  Several response shapes reach that line without a `.get()`. Some are
  ours, on the MCP gateway: `tools/list` passes a *list* of tool dicts
  (`litellm/proxy/_experimental/mcp_server/server.py` — `result=[tool.
  model_dump(...) for tool in all_tools]` into `async_success_handler`), and
  `tools/call` passes an MCP `CallToolResult`. So every slave-test `mcp` check
  and every agent MCP session against the gateway emits one of these errors.
  Another, `/v1/decisions` (`DecisionsResponse`), is not deployed here.
  The image in use has no guard at all - no dict check and no
  `CallToolResult` handling - and the line is unfixed upstream, so upgrading
  the image does not help. The fix proposed in the issue, PR
  [\#26713](https://github.com/BerriAI/litellm/pull/26713), was closed
  unmerged.

  Impact is bounded: the exception is caught, the request succeeds and the
  span still exports. What it costs is (a) the ERROR + traceback in the pod
  log — `LITELLM_LOG=WARNING` does not suppress it, only the level of
  `verbose_logger` does; (b) one
  `litellm_callback_logging_failures_metric{callback_name="opentelemetry"}`
  increment per call — no chart alert reads that metric; and (c) every
  attribute `set_attributes` would have set after that line is missing on the
  span (`gen_ai.response.id`, `litellm.call_id`, response model, usage,
  finish reason). The spanmetrics panels on the `shoggoth_ai` dashboard count
  the span regardless, so only the trace-level attributes are degraded.

  Accepted as-is. The local fix would be a runtime guard — a
  `sitecustomize.py` shipped through a ConfigMap and put on the litellm
  container's `PYTHONPATH`, wrapping `OpenTelemetry.set_attributes` to treat a
  `response_obj` without a callable `.get` as `None` (the guard proposed in
  the issue) — which trades a monkey-patch on a pinned image for the removal
  of a benign log line. Drop this entry when upstream lands a type-agnostic
  guard.

Helm
====

Operator notes:

- `shoggoth/shoggoth.yaml` is the per-instance configuration and the single
  source of truth. It is hand-maintained, not generated, and the Makefile reads
  values out of this one file.

Chart template conventions
---------------------------

`shoggoth/chart/CONVENTIONS.md` states the house rules for
`shoggoth/chart/templates/*.yaml` — headers, service gates, credential
projection, native secret dependencies, what still waits, labels, pod DNS
and the `files/` mount form. A template header keeps only what is specific
to its own file and does not restate them.


References
==========

- <https://www.reddit.com/r/selfhosted/>
- <https://github.com/awesome-selfhosted/awesome-selfhosted>
- <https://github.com/awesome-foss/awesome-sysadmin>
- <https://github.com/meirwah/awesome-workflow-engines>
- <https://leviwheatcroft.github.io/selfhosted-awesome-unlist/> (not maintained)
- <https://gitea.com/gitea/awesome-gitea>
- <https://github.com/trueforge-org/truecharts>


Agentic coding
--------------

- <https://github.com/bradAGI/awesome-cli-coding-agents>
- <https://github.com/JuliusBrussee/caveman>
- <https://github.com/mattpocock/skills>
- <https://github.com/K-Dense-AI/scientific-agent-skills>
- <https://github.com/arpitg1304/robotics-agent-skills>
- <https://github.com/punkpeye/awesome-mcp-servers>
- <https://github.com/mahdin75/gis-mcp>
- <https://github.com/jjsantos01/qgis_mcp>
- <https://github.com/awesome-opencode/awesome-opencode>
- <https://github.com/shanraisshan/claude-code-best-practice#%EF%B8%8F-development-workflows>
- <https://github.com/ai-boost/awesome-harness-engineering>
- <https://github.com/alibaba/open-code-review>

TODO
====

Gitea
-----

- Migration of gitea action runner to kubernetes backend. New feature,
  presumably buggy, currently fails with

<!-- -->

    Run actions/checkout@v7
    Error: extract to /: Process completed with exit code 2.: tar:
    var/run/act/actions/.../.gitattributes attributes: Cannot open: Invalid
    cross-device link
