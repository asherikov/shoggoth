# ansible

Implementation of the shoggoth deployment.

Requirements: docker. ansible-core, the collections in `requirements.yml`
and the `kubernetes` Python client their modules import are baked into the
`client` stage of `shoggoth/data/dockerfiles/tools`, and every make target runs
`ansible-playbook` inside that image — see "By hand" below for the
`docker run` the make targets spell out, and `$(ANSIBLE)` in the Makefile
for the single definition they all share.

## Run it

```sh
make up                # the deploy
make down              # destructive, and unguarded
make purge             # destructive — asserts the guard first
make start SERVICE=gitea
make stop SERVICE=gitea
make control_setup     # fetch the kubeconfig
make host_install_nixos  # render the NixOS host config and deploy it (host-level)
make console_install_nixos  # deploy host console blanking independently
make drop_image_tag IMAGE=library/nginx TAG=latest
make k3s_clear_endpoints K3S_STALE_IPS=192.0.2.111   # host-level: stops k3s
make k3s_reconcile_endpoint                          # host-level: keeps configured node IP
make ansible_lint      # offline: syntax, inventory, group_vars
make ansible_check     # --check --diff over every play, needs the host
```

`make up`, `make purge`, `make host_install_nixos`,
`make console_install_nixos`, `make k3s_clear_endpoints` and
`make k3s_reconcile_endpoint` prompt for the become password, because they
pass `--ask-become-pass`; the container is started with `-it` so the prompt has
a terminal to read from.

`down.yml` is the one destructive play with **no guard**; `purge.yml` asserts the
primary instance first. `shoggoth` in `--limit` is the inventory group name, and
`-e ansible_host=<ip>` outranks the `HOST_IP` default in `group_vars`.

The plays that run tasks as root on the host — `host.yml`, `deploy.yml`,
`purge.yml` and `clear_endpoints.yml` — do so over an ssh session with no tty,
where `sudo -n` cannot prompt, so they pass `--ask-become-pass` and collect the
password once for the whole play.
Each spells the flag out because ansible-core asks as soon as it is set, before
it parses a play. A NOPASSWD host answers with an empty line and sudo stays at
`-H -S -n`.

Everything else is delegated to the control node, the `host_state` role's
content sync included: the role hands the instance's storage directory and its
content directories to the login user and makes the shared parent
searchable, so the transfer needs no privilege (the mechanism is in the role).

`deploy.yml` needs a kubeconfig it cannot fetch: reading one from the host needs
the sudo password it is collecting for something else, and `private/` is not in
git. Without one, client-go falls back to `http://localhost:8080`, so the play
checks for a current context first.

The host is configured by the NixOS module, and `host.yml` is the play that
renders and deploys it (`host_install_nixos`) — see "The host-OS contract"
below. Host-wide console blanking lives in `console-blanking.nix` and is
deployed independently by `console.yml` (`console_install_nixos`).

### The dry run is not a rehearsal

What `make ansible_check` runs, and what check mode does and does not cover, is
specified on the `ansible_check` target in make/lint.mk. It needs a reachable
host, the become password and a loaded agent key:
`tunnel_up` opens the apiserver forward before the first play starts, and
fails there if the host does not answer.

`ansible_lint` is the offline guard: no cluster, no host, no collections beyond
ansible-core, and it evaluates the inventory and group_vars expressions a
`--syntax-check` never runs.

### By hand

Every playbook target above is one `docker run` of the client image plus an
`ansible-playbook` command line; `control_setup` is the exception — a
host-side `ssh` with no container at all, spelled out in `make/k3s.mk`.
The prefix is long because the plays' requirements have to be reproduced from
outside: `ansible.cfg` is looked
up in `$PWD`, `~/.ansible.cfg` and `/etc/ansible/ansible.cfg` — **not** next to
the playbook — and ignored silently otherwise (`config file = None`, then "no
inventory was parsed", then "could not match supplied host pattern");
`kubectl`/`helm`/`k8s_info` read `KUBECONFIG` from the environment, and both
binaries live in the image, so the path has to be the container's; the
container runs as the caller's uid with no passwd entry, so `USER` must be
passed explicitly or `group_vars` reads `lookup('env','USER')` as the number;
and the cluster is reached through an SSH tunnel the OPERATOR HOST opens —
`make tunnel_up` runs `ssh -L 6443:127.0.0.1:6443 -N`, waits for the
apiserver's `/readyz`, and leaves the forward bound on the host's own
loopback. The container joins that namespace with `--network host`, so the
kubeconfig the plays read — the host's k3s.yaml verbatim, server
`https://127.0.0.1:6443` — answers inside it unchanged, and the ssh the
undelegated tasks open to the host leaves through the same stack the
operator's own `make ssh` uses. A by-hand run needs the tunnel up first
(`make tunnel_up`), or the first delegated kubectl call fails against a
dead port.

```sh
docker run --rm -it --network host --user "$(id -u):$(id -g)" \
    -v "$PWD:/work" \
    -v /etc/passwd:/etc/passwd:ro -v /etc/group:/etc/group:ro \
    -v "$SSH_AUTH_SOCK:/ssh-agent.sock" \
    -e USER="$(id -un)" \
    -e HOST_IP=203.0.113.10 \
    -e ANSIBLE_CONFIG=/work/ansible/ansible.cfg \
    asherikov/shoggoth_tools:client \
    ansible-playbook ansible/deploy.yml --limit shoggoth --ask-become-pass
```

No `/etc/hosts` is mounted: the delegated `localhost` tasks resolve service
names through the cluster CoreDNS — see the `TOOLS_CLIENT_ANSIBLE` comment in
the Makefile.

The identity, staging and ssh-config requirements of the container are specified
by `$(TOOLS_CLIENT_IDENT)`, `$(ANSIBLE)` and `ssh_common_args` in
ansible/ansible.cfg; the README does not repeat them.

## The plays

### `deploy.yml`

What the deploy does — its passes, which tasks run where, and why it is almost
entirely `ansible.builtin.command` — is specified in the play's header.

### `service.yml`

Flip a single service toggle on the release.

The silent module traps are documented in the play's header. No idempotency
gain: the module reports `changed: true` whether or not anything differs.

### `down.yml`

Uninstall (tolerating failure), strip the finalizers off whatever blocks it,
uninstall again without hooks and fail hard, then purge the orphaned ESO
objects. Why the rungs, and the Jinja traps in them, are in the play's header.

One invariant is in neither: the orphan purge is gated on
`shoggoth_down_rendered | length > 0` because a render with no ESO objects makes
every live one an orphan by the diff, and the unguarded purge would delete the
release's own secrets on the way out.

### `purge.yml`

The one play with a guard: it refuses the primary instance before anything is
deleted. Namespace (`wait`, `wait_timeout: 120`), cluster-scoped RBAC
(`delete_all` + `label_selectors`) and the host storage tree
(`file: state=absent`) — the last is the step the play is for. No `helm
uninstall`, deliberately; the header says why.

### `drop_image_tag.yml`

The registry answers on the host's own port (hostNetwork), so every task is
delegated to localhost. `uri`'s `status_code` lists 404 beside 200/202/204,
making "tag not present" an accepted outcome rather than a branch — both in the
play's header.

### `clear_endpoints.yml`

The one play that writes to the host rather than the cluster, and the one that
takes the cluster down while it works: it stops k3s, appends kine's own delete row
for each stale address's master lease, verifies, and starts k3s again. The
Endpoints object is never touched, so the reconciler rewrites it in place and
there is no window in which the service has no endpoints. The kine mechanism, the
`block`/`rescue`/`always` shape, the argv-only staging and the reader fallback are
all specified in the play's header.

Every task runs on the host: the unit, the datastore and the sidecar files
exist only there, and the `[instances]` entries point at one machine, so
`--limit` only selects connection vars.

Manual mode takes `-e 'shoggoth_k3s_stale_ips=<ip> …'`; the value is quoted
because it is a list, and an unquoted `-e` hands Ansible a bare second argument
instead of one value containing a space. Automatic mode takes
`-e shoggoth_k3s_expected_ip=<node-ip>` and removes every live master lease
except that address. `host.yml` imports the play in automatic mode after a
rebuild, using `identity.k3sNodeIp` from the instance configuration.
`make k3s_reconcile_endpoint` runs the same automatic mode without a rebuild.
`make up` checks both the `kubernetes` Endpoints object and EndpointSlice against
`identity.k3sNodeIp` before deploying; on a mismatch it runs the automatic mode
and waits for both records to converge.

## The host-OS contract

The host-OS contract is specified in `ansible/host.yml`'s header: the NixOS
module stays the source of truth, and the play renders it with the instance's
values, deploys it to `/etc/nixos` and rebuilds, configuring nothing on its own.
After the rebuild it reconciles k3s's persisted master leases with
`identity.k3sNodeIp`, removing leases left by previous node addresses.

`console-blanking.nix` follows the same manual-import contract, but
`console.yml` deploys and rebuilds it independently of the Shoggoth instance
module. Add `./console-blanking.nix` to `/etc/nixos/configuration.nix` once.

## Decisions that keep a future host-OS migration cheap

1. **Instance = inventory group, not an extra-var.** `inventory_hostname` is the
   instance and `--limit` selects on it; parameterising with `-e instance=…`
   would mean restructuring the inventory when host-OS configuration arrives.

2. **One source of truth for config.** `deploy.yml` loads
   `shoggoth/<instance>.yaml` with `include_vars` — the same file the deployment
   passes to helm with `--values` and reads with yq, so the inventory and the rest
   of the deployment read one file. There is deliberately no `host_vars/`: a
   per-instance value belongs in the config file, and copying a port into a
   host_vars file is how the two drift apart. Per-host vars start earning their
   keep when the cutover plan's `[shoggoth_hosts]` group arrives.

3. **`/etc/nixos` is the one path under `/etc` the plays write.** The host-OS
   contract stays in the module, and `host.yml` renders and deploys it (see
   "The host-OS contract" above). A `roles/` entry that writes `/etc/rancher`
   or `/etc/systemd` is the signal the cutover has moved past the module, and
   it must land together with retiring the module, not before.

