# Chart template conventions

`templates/*.yaml` follows a small set of house rules. They are stated once,
here; a template header keeps only what is specific to its own file and does
not restate them.

## Headers

Every template opens with a Helm comment block (`{{- /* … */}}`) naming what
the file renders. The block says only what is specific to that file — what it
renders, who consumes it, what gate it follows — and never narrates where the
file came from.

## Service gates

A template renders only when its service is enabled:

    {{- if (include "shoggoth.isServiceEnabled" (list . "<key>")) }} … {{- end }}

`<key>` is an entry in the `services` map of `values.yaml`.
`helm upgrade --reuse-values --set services.<label>.enabled=<bool>` is what a
service toggle issues, so the gate decides what that toggle deletes.
`shoggoth.isServiceEnabled` looks the key up in that map, so an unknown key
renders nothing and the gate is always false. The following rules apply:

- Gate on the identity that *consumes* the object, not on the service that
  produced it. A gate naming a key nobody consumes — or naming a different
  identity's key — makes a toggle of that key delete the object for no
  consumer's benefit.
- A gate spanning several consumers' workloads must not be a union of them:
  a toggle then reports success and deletes nothing.

Hook templates are the one exception. A hook that renders nothing cannot do
its job, so the `zz-*` hook templates (`templates/zz-crd-ready-wait.yaml`,
`templates/zz-eso-pre-delete.yaml`) are not gated: the first has to wait for
the CRDs on every install, and the second has to clean up after a release
whose ESO controller was toggled off. The namespace's PodSecurity profile
does not cover a hook pod either — a hook pod carries no kubeconfig and
cannot reach the API server, so the profile is stripped from it.

## Credentials

`templates/<name>.yaml` projects one credential out of OpenBao into a K8s
Secret; `templates/<name>-push.yaml` mirrors it back. The shape is fixed:

- read side — `secretStoreRef: shoggoth-openbao` (the read-scoped
  SecretStore); write side — `secretStoreRefs: shoggoth-openbao-write`
  (`templates/secret-store-write.yaml`). A read token cannot push.
- `target.name` is the K8s Secret's name; `data[].remoteRef.key` is the
  OpenBao path. The remoteRef path is stable, so a reinstall reuses the
  credential already in OpenBao instead of rotating it.
- `target.creationPolicy` is `Owner` unless another writer owns the value.
  `Orphan` + `refreshInterval: 0s` is the pairing for a credential that a
  script writes straight into the K8s Secret (`slave-token`, the runner
  registration, `cdash-api-token`): ESO must not adopt or overwrite it, and
  the paired PushSecret is the only writer that goes *out* to OpenBao.
  Without those flags the controller overwrites the script's write with
  stale OpenBao data on the next reconcile, and the PushSecret sees no
  change in K8s and skips pushing — leaving the OpenBao value stale.
- openbao-bootstrap Phase B seeds the OpenBao path with a random value on a
  fresh install, so the ExternalSecret only has to project it. A credential
  whose value comes from a file (`.shoggoth.private/…`) is mirrored into
  OpenBao by the same phase instead, and the file stays authoritative.

Zulip's PostgreSQL and RabbitMQ credentials are projected into
`zulip-db-secrets` with `refreshPolicy: CreatedOnce`. Their StatefulSets do not
watch that Secret because restarting an initialized database does not apply a
new password. Rotate those passwords in the databases first, then update the
Secret; Zulip watches it and reloads.

## Secret dependencies are native

A pod that needs a Kubernetes Secret declares it the way Kubernetes is meant
to: a non-optional `env.valueFrom.secretKeyRef`, or a `secret` volume whose
`items:` / `subPath:` pins the key it consumes. The kubelet then refuses to
start that container until the Secret *and* the key exist, and retries with
backoff — no init container, no API poll, no RBAC.

Caveats when declaring one:

- `optional: true` opts out of the guarantee: the container starts with an
  empty value, and a consumer that treats an empty credential as fatal
  (`templates/git-cred-bootstrap.yaml` does) CrashLoopsBackOffs instead of
  waiting. Use it only where the consumer genuinely tolerates absence.
- The kubelet enforces *existence*, not *non-emptiness*. ESO writes a Secret
  in a single API call with the data already applied, so a key that exists
  has its value; a producer that writes a Secret in two steps would need
  something more.

## What still waits

Dependencies with no native equivalent keep a `wait-bootstrap` init container
plus their `*-bootstrap-wait` Role:

- litellm waits for the `headroom` Service to have a ready endpoint. No
  Kubernetes object expresses "the endpoints of this Service are ready", so
  the poll stays; the Role grants `services` / `endpoints` `get` and `pods`
  `list` (the latter only for the failure-path diagnostics). The init
  containers are ordered so that `render-config` — which carries the native
  `secretKeyRef` dependencies on `gitea-slave-token` and
  `crawl4ai-token` — runs first, so the poll's 300 s budget only starts once
  those Secrets exist. AI provider token dependencies are declared on the
  main LiteLLM container.
- the per-template Argo `podSpecPatch` — on command-handler's worker-step
  and slave-test's check, the templates whose containers run git —
  waits for ExternalSecrets to reach
  Ready before the workflow pod starts. `kubectl wait` is the only mechanism
  that blocks on a CR condition, and it is an internal LIST + WATCH: the LIST
  establishes the resourceVersion and the WATCH streams the condition change,
  so a wait that grants only `get` sits at 403 until its timeout. A wait that
  uses `kubectl wait` therefore needs `list` and `watch` on the
  externalsecrets it waits for, on top of `get`.

Each chart-rendered wait carries the same `services.<x>.enabled` guard as the
object it waits for, so a toggle of that key — which deletes the workloads
the chart owns for the service — cannot leave a pod waiting on a resource
that is not supposed to exist. The workflow-pod wait lives in a verbatim file
with no Helm pass, so it guards each wait with a `kubectl get` instead: a
disabled service's ExternalSecret is gone, and the wait skips it rather than
sitting at NotFound until its timeout.

## Labels

`shoggoth.labels` and `shoggoth.selectorLabels` set the standard label set.
Use `shoggoth.labels` for object metadata even when workload selectors and pod
labels intentionally retain upstream values. Do not emit a helper-owned key
literally after the helper: that duplicates the key in the rendered YAML, and
a strict document check loads every document strictly and reports the
duplicate.

### Helper-owned labels

`shoggoth.labels` emits the Helm/Kubernetes identity labels:

- `helm.sh/chart` — chart name and version.
- `app.kubernetes.io/name` — chart name, after `nameOverride`.
- `app.kubernetes.io/instance` — Helm release name.
- `app.kubernetes.io/version` — chart app version, when set.
- `app.kubernetes.io/managed-by` — release manager, normally `Helm`.
- `app.kubernetes.io/part-of` — `shoggoth` by default.

`shoggoth.selectorLabels` emits only `app.kubernetes.io/name` and
`app.kubernetes.io/instance`. Use it where release-stable selector labels are
needed.

The helpers do not emit `app` or `app.kubernetes.io/component`. Templates add
those service-identity labels explicitly.

### Service-identity labels

| Label | Purpose | Convention |
| --- | --- | --- |
| `app` | Per-workload selector and KubeDiagrams `Application:` grouping | Literal, stable value; normally the workload or Service name. |
| `app.kubernetes.io/component` | Logical component and KubeDiagrams `K8s Component:` grouping | Normally the same value as `app`; use one shared value for a multi-workload service. |
| `shoggoth.io/group` | Coarse functional group | Kubernetes label value; one of `ai`, `auth`, `cache`, `git-ci`, `github`, `helpers`, `secret-management`, `telemetry`, `user-tools`, or `workflow`. |
| `shoggoth.io/exposure` | Diagram/view exposure | `public`, `host`, or `vpn`. |
| `kube-diagrams.io/icon` | Optional diagram icon | A `diagrams.*` class on the workload metadata; not an identity or selector label. |

Exposure values describe the service boundary:

- `public` — reachable without a VPN connection.
- `host` — bound in the host network namespace for host-system access; not public.
- `vpn` — reachable through the VPN or from inside the cluster.

Workloads and their Services normally carry all four identity labels:
`app`, `app.kubernetes.io/component`, `shoggoth.io/group`, and
`shoggoth.io/exposure`. Supporting objects such as Secrets, ConfigMaps, and
RBAC belong to the application that consumes them: when there is one consuming
application, use its `app` and `app.kubernetes.io/component` values. When
several applications consume the object, keep a dedicated
`app.kubernetes.io/component` and omit `app`, so the diagram does not assign
the object to one consumer arbitrarily. In both cases keep `group` and
`exposure` consistent with the object's consumers.

A typical workload metadata block is:

    metadata:
      labels:
        {{- include "shoggoth.labels" . | nindent 4 }}
        app: git-pages
        app.kubernetes.io/component: git-pages
        shoggoth.io/group: git-ci
        shoggoth.io/exposure: vpn

A typical pod template repeats the selector and identity labels:

    template:
      metadata:
        labels:
          {{- include "shoggoth.selectorLabels" . | nindent 10 }}
          app: git-pages
          app.kubernetes.io/component: git-pages
          shoggoth.io/group: git-ci
          shoggoth.io/exposure: vpn

### Metadata labels versus pod labels

Controller metadata labels group the Kubernetes object; pod-template labels
and `spec.selector` select pods. Changing metadata labels does not change a
Service or workload selector, but changing pod-template labels or selector
labels can be disruptive and is constrained by Kubernetes' immutable selector
rules.

ESO and Reloader preserve the upstream `app.kubernetes.io/name` values, and
Reloader also preserves `app: reloader`, in Deployment selectors and
pod-template labels. The `app.kubernetes.io/part-of` value is `shoggoth` in
object metadata, selectors, pod-template labels, and the webhook Service
selector.

This distinction is deliberate for database workloads. `cdash-db` and
`redmine-db` use the parent application in controller metadata so KubeDiagrams
places them in the CDash/Redmine `Application:` box, while their pods keep the
database-specific selector value:

    # cdash-db controller metadata
    app: cdash
    app.kubernetes.io/component: cdash

    # cdash-db pod template and selector
    app: cdash-db
    app.kubernetes.io/component: cdash

The same pattern applies to `redmine-db` with `app: redmine` on controller
metadata and `app: redmine-db` on pods.

### Multi-workload components

A component may contain more than one workload. Argo Workflows is the canonical
example: both Deployments use `app: argo-workflows` in controller metadata so
KubeDiagrams places them in one `Application: argo-workflows` scope, while their
pod templates and selectors keep distinct `app: argo-server` and
`app: argo-workflow-controller` values.

KubeDiagrams builds scope identity from the full ancestor path, not from the
component label alone. A shared `app.kubernetes.io/component` value does not
merge workloads whose metadata has different `app` parents; those produce
separate same-named component scopes. To place related workloads in one
component scope, give their controller metadata matching ancestor labels and
keep any required selector differences on the pod templates.

### Diagram impact

The KubeDiagrams overlay clusters, coarse to fine, by exposure, project,
functional group, chart, Kubernetes application, literal `app`, and component.
Label changes therefore move resources in the generated hierarchy and in the
compact view. When a compact view selects a component scope, keep the workload
node IDs selected as well; otherwise the scope renders empty.

## Pod DNS

A pod that must resolve `<service>.<shoggoth-domain>` needs the namespace's
CoreDNS as its resolver and the namespace search domains, so a short name
like `gitea` resolves inside the namespace and the split-horizon rewrite in
`templates/dns.yaml` applies. `dnsPolicy: None` is required, not incidental:
under the default `ClusterFirst` the kubelet hands the pod the cluster DNS
(10.43.0.10), which knows nothing about the `<domain>` rewrite.

The forms come from a single helper, so the resolver and the search list are
written down exactly once:

    {{- include "shoggoth.podDnsConfig" . | nindent 6 }}       # pod spec
    {{- include "shoggoth.podDnsConfigJson" . | nindent 10 }}  # podSpecPatch

The JSON form is for the Argo `podSpecPatch`s — the workflowDefaults default
in `templates/argo-workflows.yaml` and the per-template sidecar patches in
`files/argo/templates/command-handler.yaml` /
`files/argo/templates/slave-test.yaml` — each a JSON document embedded in a
YAML block scalar. Do not hand-write a `dnsPolicy` / `dnsConfig` block
instead: the search list is what keeps a pod's resolution in step with the
namespace's, and duplicated copies drift. `registry` and `web-external`
deliberately opt out and keep `dnsPolicy: ClusterFirstWithHostNet`; being
`hostNetwork: true`, they resolve through the host's resolver rather than the
namespace's.

## Large embedded files live in `files/`

Content that a ConfigMap mounts as a file — Grafana dashboards, agent-plugin
sources, Argo workflow templates and event bindings, init scripts, service
configs — is not pasted into a template as a block scalar. It lives under
`files/<service>/…` and reaches the ConfigMap through one helper:

    data:
      {{- include "shoggoth.filesData" (list . "files/grafana/dashboards/*.json" false) | nindent 2 }}

Each key is the file's basename and each value is the file's content, so a
ConfigMap built this way is byte-compatible with a hand-written block scalar
— every volumeMount, projected source and subPath keeps working, and the
rendered chart still contains the same resource. The third argument picks how
the content is treated:

- `false` — mounted verbatim. The right choice for content that carries
  another engine's templating (Grafana's `{{host_name}}`, Argo's
  `{{workflow.parameters.X}}`) or none at all: Helm never evaluates those
  braces, so nothing can silently eat them. Such a file must *not* carry
  Helm's literal-brace escape (`` {{`…`}} ``) — `.Files.Get` does not
  render, so the escape text itself would land in the ConfigMap.
- `true` — the content is rendered with the chart context through `tpl`,
  for files that substitute `.Values…` or `include …` at deploy time. A
  file in this mode must keep the literal-brace escape around any foreign
  templating, exactly as an inline block scalar does.

Invariants the glob form depends on, each of which fails silently:
basenames must be unique across the whole glob (`base` is applied to every
match, so files sharing a name emit the same key twice and the second wins —
a strict check turns that into a failure, because it loads every document
with `yaml.UnmarshalStrict`), and a glob that matches nothing renders an
empty `data:` rather than an error, so a path typo shows up as an empty
ConfigMap and only a render diff catches it. An edit to a file under
`files/` must invalidate the offline render exactly like a template edit.
