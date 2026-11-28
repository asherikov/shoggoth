{{/*
Expand the name of the chart.
*/}}
{{- define "shoggoth.name" -}}
{{- default .Chart.Name .Values.shoggoth.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Create a default fully qualified app name.
Truncated at 53 chars because some Kubernetes name fields are limited to
this (by the DNS naming spec, the same limit the instance name is held to).
*/}}
{{- define "shoggoth.fullname" -}}
{{- if .Values.shoggoth.fullnameOverride -}}
{{- .Values.shoggoth.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.shoggoth.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 53 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Canonical shoggoth labels. Carries an `app:` label alongside the
app.kubernetes.io set, so a per-service selector (`kubectl get pod -l
app=foo`) keeps working.
*/}}
{{- define "shoggoth.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "shoggoth.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: shoggoth
{{- end -}}

{{/*
Same labels as shoggoth.labels, but with a dict of per-key overrides merged on
top. Use this from templates that need a non-default value (e.g.
app.kubernetes.io/part-of: external-secrets for resources the upstream ESO
chart owns) instead of emitting a literal key after the helper — that pattern
silently duplicates the helper's key in the rendered YAML and breaks
`kubeconform -strict` plus every YAML 1.2 spec-compliant parser.

Accepted override keys today:
  partOf — replaces `app.kubernetes.io/part-of` (default `shoggoth`)

Example:
  labels:
    {{- include "shoggoth.labelsWithMap" (list . (dict "partOf" "external-secrets")) | nindent 4 }}
*/}}
{{- define "shoggoth.labelsWithMap" -}}
{{- $root := index . 0 -}}
{{- $overrides := index . 1 -}}
helm.sh/chart: {{ printf "%s-%s" $root.Chart.Name $root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/name: {{ include "shoggoth.name" $root }}
app.kubernetes.io/instance: {{ $root.Release.Name }}
{{- if $root.Chart.AppVersion }}
app.kubernetes.io/version: {{ $root.Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ $root.Release.Service }}
app.kubernetes.io/part-of: {{ dig "partOf" "shoggoth" $overrides }}
{{- end -}}

{{/*
Selector labels — used by Deployments, StatefulSets, etc. for their
spec.selector.matchLabels. Stable per release.
*/}}
{{- define "shoggoth.selectorLabels" -}}
app.kubernetes.io/name: {{ include "shoggoth.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
LDAP base DN, derived from identity.domain.
  s.local -> dc=s,dc=local

`ldap.baseDn` may only restate that value, never replace it. The osixia
server bootstraps its suffix from LDAP_DOMAIN, which openldap.yaml sets to
identity.domain — so the directory that ends up created is always the derived
DN. Any other baseDn left every DN the chart emits (ADMIN_DN, all LDIF entries,
the bind DNs in gitea/redmine/openbao/phpldapadmin) pointing at a suffix that
was never created. That failure was silent: init.sh runs as a postStart hook
whose command ends in `echo` with only `set -o pipefail`, so its `exit 1` never
fails the hook, and the readinessProbe gates on a sentinel that the aborted
script never touches — the pod sat NotReady with an unprovisioned directory.

Rather than reconcile at runtime, refuse to render the disagreement.
*/}}
{{- define "shoggoth.ldapBaseDn" -}}
{{- $derived := "" -}}
{{- if .Values.identity.domain -}}
{{- $derived = printf "dc=%s" (.Values.identity.domain | replace "." ",dc=") -}}
{{- end -}}
{{- if .Values.ldap.baseDn -}}
{{- if ne .Values.ldap.baseDn $derived -}}
{{- fail (printf "ldap.baseDn (%q) disagrees with identity.domain (%q -> %q). The openldap container bootstraps its suffix from LDAP_DOMAIN=identity.domain, so it would serve %q while every DN this chart emits targets %q and nothing would bind. Set ldap.baseDn to %q or leave it empty." .Values.ldap.baseDn .Values.identity.domain $derived $derived .Values.ldap.baseDn $derived) -}}
{{- end -}}
{{- end -}}
{{- $derived -}}
{{- end -}}

{{/*
Whether a given service is enabled. Renders "1" when enabled, "" otherwise,
so callers can use the helper directly as a conditional:
  {{- if include "shoggoth.isServiceEnabled" (list . "gitea-runner") -}}

Range-based lookup because the dotted-path form `.Values.services.gitea-runner.enabled`
fails to parse: Go-template treats the `-` as a subtraction operator. Range walks
the services map and matches by key, so every key shape (hyphenated, camelCase,
plain) is handled by the same call site — values.yaml uses one consistent
hyphenated naming.
*/}}
{{- define "shoggoth.isServiceEnabled" -}}
{{- $root := index . 0 -}}
{{- $name := index . 1 -}}
{{- $enabled := false -}}
{{- range $service, $cfg := $root.Values.services -}}
{{- if eq $service $name -}}
{{- if $cfg.enabled -}}
{{- $enabled = true -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if $enabled -}}1{{- end -}}
{{- end -}}

{{/*
Fixed in-cluster port of the `registry` Service.

The registry pod runs with hostNetwork and binds
network.registry.hostPort directly on the host, so that port varies per
instance to keep co-located instances from colliding on the host. The
Service decouples the port clients dial from the port the pod listens
on: its `port` (templates/registry.yaml) is fixed at 80 for every
instance, its `targetPort` is the per-instance host port. In-cluster
consumers therefore address the registry as registry:80 without any
per-instance configuration, while host-side consumers (k3s containerd
mirrors, docker daemon, control-node ansible) keep using the varying
hostPort.

Port 80, not a registry-conventional 5000, because it matches both the
chart's other internal HTTP Services (litellm, apt-cache, web-internal,
python-cache, build-cache) and the default the workflow scripts carry.

Not a values key: the whole point is that in-cluster consumers must not
need per-instance configuration, and the workflow scripts
(shoggoth/workflow/shoggoth/config.py) carry the same constant as the
default of SHOGGOTH_REGISTRY_PORT. The two must be changed together.
*/}}
{{- define "shoggoth.registryServicePort" -}}80{{- end -}}

{{/*
Common DNS configuration for pods in the shoggoth namespace.

Every pod that must resolve <service>.<shoggoth-domain> needs the
namespace's CoreDNS (identity.dnsIp) as its resolver and the namespace
search domains, so a short name like `gitea` resolves inside the
namespace and the split-horizon rewrite in dns.yaml applies.

dnsPolicy: None is required, not incidental: under the default
ClusterFirst the kubelet hands the pod the cluster DNS (10.43.0.10),
which knows nothing about the <domain> rewrite.

YAML form, for a pod spec:
  {{- include "shoggoth.podDnsConfig" . | nindent 6 }}

JSON form, for a podSpecPatch (a JSON document embedded in a YAML
block scalar) — the workflowDefaults default in
argo-workflows.yaml, where it is the entire patch body:
  {{- include "shoggoth.podDnsConfigJson" . | nindent 10 }}
*/}}
{{- define "shoggoth.podDnsConfig" -}}
dnsPolicy: None
dnsConfig:
{{ include "shoggoth.dnsConfigJson" . | fromJson | toYaml | indent 2 }}
{{- end -}}

{{- define "shoggoth.podDnsConfigJson" -}}
"dnsPolicy": "None",
"dnsConfig": {{ include "shoggoth.dnsConfigJson" . }}
{{- end -}}

{{/*
The dnsConfig object itself, as JSON — the one place the resolver and
the search list are written down. Both renderings above derive from it,
so the YAML pod specs and the argo podSpecPatch cannot drift apart.
*/}}
{{- define "shoggoth.dnsConfigJson" -}}
{{- dict
      "nameservers" (list .Values.identity.dnsIp)
      "searches" (list
        (printf "%s.svc.cluster.local" .Release.Namespace)
        "svc.cluster.local"
        "cluster.local")
    | toJson -}}
{{- end -}}

{{/*
The PodSecurity profile of the release namespace, as a single word.

The chart's workloads use hostPath volumes, privileged containers,
hostNetwork and capabilities that violate the `baseline` profile by
design (slave-dind, wireguard, localai, openbao-bootstrap, dind). A
namespace labelled `enforce=baseline` makes every one of those pods
`FailedCreate` with `forbidden: violates PodSecurity "baseline:latest"`.

It is not a values key: the privileged Deployments are baked into the
templates, so any stricter profile breaks the install outright rather
than degrading gracefully.

ONE source, TWO renderings, so the declaration and the strip cannot drift:
  - shoggoth.podSecurityProfile — the word itself;
  - shoggoth.podSecurityLabels — the three label lines, for the
    Namespace object in templates/namespace.yaml.

The installer does not SET these labels, it STRIPS them (ansible/deploy.yml,
"Strip any PodSecurity profile from the instance namespace"): a namespace
that is new to the release — the first install, where the namespace is
created outside the release, by a kubectl call beforehand or by
--create-namespace — is not reconciled with the profile Helm computes for
it, so the declaration above does not land there. The strip leaves the
namespace unlabelled instead, which PodSecurity admission reads as
`privileged`. See the header of templates/namespace.yaml.
*/}}
{{- define "shoggoth.podSecurityProfile" -}}privileged{{- end -}}

{{- define "shoggoth.podSecurityLabels" -}}
pod-security.kubernetes.io/enforce: {{ include "shoggoth.podSecurityProfile" . }}
pod-security.kubernetes.io/warn: {{ include "shoggoth.podSecurityProfile" . }}
pod-security.kubernetes.io/audit: {{ include "shoggoth.podSecurityProfile" . }}
{{- end -}}

{{/*
ConfigMap `data` entries for every file matching a glob under the chart's
files/ tree. Used under an existing `data:` key:

  data:
    {{- include "shoggoth.filesData" (list . "files/grafana/dashboards/*.json" false) | nindent 2 }}

Each key is the file's basename and each value is the file's content, so a
ConfigMap built this way is byte-compatible with a hand-written data: block
using the same names — every volumeMount, projected source and subPath that
references a key keeps working, and the render checks still see the
same resource.

The third argument selects how the content is treated:

  false — mounted verbatim. The right choice for files that carry another
    engine's templating (Grafana's `{{host_name}}`, `{{service}}`; Argo's
    `{{workflow.parameters.X}}`) or none at all: Helm never evaluates those
    braces, so nothing can silently eat them. Files in this mode must NOT
    carry Helm's literal-brace escape (`{{`...`}}`) — .Files.Get does not
    render, so the escape text itself would land in the ConfigMap.

  true  — the content is passed through `tpl` with the chart context, for
    files that substitute `.Values...` or `include ...` at deploy time. A
    file in this mode must keep the literal-brace escape around any foreign
    templating, exactly as an inline block scalar does.

Invariants this form depends on, both of which fail silently:

  - basenames must be unique across the whole glob. `base` is applied to
    every match, so files/a/x.conf and files/b/x.conf emit the same key
    twice and the second silently wins. A duplicate-key check over the
    render is what turns that into a failure.
  - a glob matching nothing renders an empty `data:`, and a misspelled
    .Files.Get path renders an empty string. Neither errors. The
    render-diff check (helm template before/after a change) is the only
    thing that catches a file that stopped being picked up.
*/}}
{{- define "shoggoth.filesData" -}}
{{- $root := index . 0 -}}
{{- $glob := index . 1 -}}
{{- $render := index . 2 -}}
{{- range $path, $_ := $root.Files.Glob $glob -}}
{{ base $path }}: |
{{- $content := $root.Files.Get $path }}
{{- if $render }}{{ $content = tpl $content $root }}{{ end }}
{{- $content | trimSuffix "\n" | nindent 2 }}
{{ end -}}
{{- end }}
