# Wipe OpenBao raft storage. Does NOT restart anything — run `make restart`
# after. Useful when the unseal key is lost or OpenBao data is corrupted.
# The kubectl calls read the cluster through the host-side forward, and the
# wipe itself is an ssh to the host, so `tunnel_up` — which provisions the
# agent before the forward — is the prerequisite: a shell with no agent of
# its own gets make's, and one with nothing loadable fails here rather than
# on the first container.
wipe_openbao: tunnel_up
	-$(TOOLS_CLIENT_KUBECTL) scale statefulset openbao -n ${INSTANCE} --replicas=0 2>/dev/null || true
	-$(TOOLS_CLIENT_KUBECTL) wait --for=delete pod/openbao-0 -n ${INSTANCE} --timeout=60s 2>/dev/null || true
	PV_JSON=$$($(TOOLS_CLIENT_KUBECTL) get pv -o json | $(TOOLS_CLIENT_JQ) -r '.items[] | select(.spec.claimRef.name=="openbao-data" and .spec.claimRef.namespace=="${INSTANCE}")'); \
	PV_HOST_PATH=$$(printf '%s' "$${PV_JSON}" | $(TOOLS_CLIENT_JQ) -r '.spec.local.path // empty'); \
	PV_NAME=$$(printf '%s' "$${PV_JSON}" | $(TOOLS_CLIENT_JQ) -r '.metadata.name // empty'); \
	if [ -n "$${PV_HOST_PATH}" ]; then \
		${K3S_SSH} "sudo sh -c 'find \"$${PV_HOST_PATH}\" -mindepth 1 -exec rm -rf {} +'"; \
		WIPE_EXIT=$$?; \
		if [ $${WIPE_EXIT} -ne 0 ]; then \
			echo "ERROR: Host data wipe failed (exit code $${WIPE_EXIT}). Check sudo access."; \
			exit 1; \
		fi; \
	fi; \
	if [ -n "$${PV_NAME}" ]; then \
		$(TOOLS_CLIENT_KUBECTL) patch pv "$${PV_NAME}" -p '{"metadata":{"finalizers":null}}' 2>/dev/null || true; \
		-$(TOOLS_CLIENT_KUBECTL) delete pvc openbao-data -n ${INSTANCE} --ignore-not-found=true --wait=false 2>/dev/null; \
		-$(TOOLS_CLIENT_KUBECTL) delete pv "$${PV_NAME}" --ignore-not-found=true --wait=false 2>/dev/null; \
		for i in 1 2 3 4 5 6 7 8 9 10; do \
			$(TOOLS_CLIENT_KUBECTL) get pvc openbao-data -n ${INSTANCE} >/dev/null 2>&1 || break; \
			sleep 1; \
		done; \
	fi;
	-$(TOOLS_CLIENT_KUBECTL) delete secret openbao-unseal-key -n ${INSTANCE} --ignore-not-found=true


SANDBOX_MAX_AGE_S?=14400
.PHONY: repair_sandboxes
repair_sandboxes: tunnel_up
	set -eu; \
	NOW=$$(date +%s); \
	MAX_AGE=${SANDBOX_MAX_AGE_S}; \
	SANDBOX_PODS_JSON=$$($(TOOLS_CLIENT_KUBECTL) -n ${INSTANCE} get pods -l app=shoggoth-coding-agent-sandbox -o json); \
	SANDBOX_POD_NAMES=$$(printf '%s' "$${SANDBOX_PODS_JSON}" | $(TOOLS_CLIENT_JQ) -r --argjson now "$${NOW}" --argjson max_age "$${MAX_AGE}" '.items[] | select((.metadata.creationTimestamp | fromdateiso8601) < ($$now - $$max_age)) | .metadata.name'); \
	if [ -n "$${SANDBOX_POD_NAMES}" ]; then \
		printf '%s\n' "$${SANDBOX_POD_NAMES}" | xargs -r $(TOOLS_CLIENT_KUBECTL) -n ${INSTANCE} delete pod --grace-period=30 --timeout=120s --ignore-not-found; \
	fi; \
	SANDBOX_SERVICES_JSON=$$($(TOOLS_CLIENT_KUBECTL) -n ${INSTANCE} get svc -l app=shoggoth-coding-agent-sandbox -o json); \
	SANDBOX_SERVICE_NAMES=$$(printf '%s' "$${SANDBOX_SERVICES_JSON}" | $(TOOLS_CLIENT_JQ) -r '.items[].metadata.name'); \
	for SANDBOX_SERVICE in $${SANDBOX_SERVICE_NAMES}; do \
		SANDBOX_POD=$$($(TOOLS_CLIENT_KUBECTL) -n ${INSTANCE} get pod "$${SANDBOX_SERVICE}" --ignore-not-found -o name); \
		if [ -z "$${SANDBOX_POD}" ]; then \
			$(TOOLS_CLIENT_KUBECTL) -n ${INSTANCE} delete svc "$${SANDBOX_SERVICE}" --ignore-not-found; \
		fi; \
	done


# Clear the `kubernetes` service's endpoint records for good — by removing the
# master leases that keep putting them back. host_install_nixos runs the same
# play automatically after a rebuild; these targets are the explicit recovery
# paths.
K3S_STALE_IPS?=
override K3S_API_REQUEST_TIMEOUT := 5s
.PHONY: k3s_clear_endpoints
k3s_clear_endpoints: ssh_agent_setup
	# The agent, not the tunnel: every task in the play is undelegated ssh to
	# the host — it stops k3s, edits the kine datastore and restarts k3s
	# again, and the cluster itself is not contacted — so what the
	# prerequisite has to provide is the agent, which `ssh_agent_setup`
	# guarantees. The tunnel's readyz gate would block the exact
	# broken-apiserver state this play exists to repair.
	# By hand, with the forward up:
	# KUBECONFIG=./private/kubeconfig kubectl -n default get endpoints kubernetes
	$(ANSIBLE)/clear_endpoints.yml -e 'shoggoth_k3s_stale_ips=$(K3S_STALE_IPS)' --ask-become-pass

.PHONY: k3s_reconcile_endpoint
k3s_reconcile_endpoint: ssh_agent_setup
	set -eu; \
	NODE_IP=$$($(TOOLS_CLIENT_YQ) -r '.identity.k3sNodeIp // ""' $(TOOLS_CLIENT_WORKDIR)/$(SHOGGOTH_CONFIG)); \
	test -n "$${NODE_IP}" || { echo "identity.k3sNodeIp is empty" >&2; exit 1; }; \
	$(ANSIBLE)/clear_endpoints.yml -e shoggoth_k3s_expected_ip="$${NODE_IP}" --ask-become-pass

.PHONY: k3s_ensure_endpoint
k3s_ensure_endpoint: ssh_agent_setup
	set -eu; \
	NODE_IP=$$($(TOOLS_CLIENT_YQ) -r '.identity.k3sNodeIp // ""' $(TOOLS_CLIENT_WORKDIR)/$(SHOGGOTH_CONFIG)); \
	test -n "$${NODE_IP}" || { echo "identity.k3sNodeIp is empty" >&2; exit 1; }; \
	if ! $(MAKE) tunnel_up; then \
		echo "kubernetes API tunnel did not become ready; reconciling stale master leases"; \
		$(MAKE) k3s_reconcile_endpoint; \
		$(MAKE) tunnel_up; \
		RECONCILED=true; \
	else \
		RECONCILED=false; \
	fi; \
	read_ips() { \
		ENDPOINT_IPS=; \
		SLICE_IPS=; \
		ENDPOINTS_JSON=$$($(TOOLS_CLIENT_KUBECTL) --request-timeout=$(K3S_API_REQUEST_TIMEOUT) -n default get endpoints kubernetes -o json) || return 1; \
		SLICES_JSON=$$($(TOOLS_CLIENT_KUBECTL) --request-timeout=$(K3S_API_REQUEST_TIMEOUT) -n default get endpointslice -l kubernetes.io/service-name=kubernetes -o json) || return 1; \
		ENDPOINT_IPS=$$(printf '%s' "$${ENDPOINTS_JSON}" | $(TOOLS_CLIENT_JQ) -r '[.subsets[]?.addresses[]?.ip] | unique | join(" ")') || return 1; \
		SLICE_IPS=$$(printf '%s' "$${SLICES_JSON}" | $(TOOLS_CLIENT_JQ) -r '[.items[]?.endpoints[]? | select(.conditions.ready == true) | .addresses[]?] | unique | join(" ")') || return 1; \
	}; \
	ENDPOINT_DEADLINE=$$(( $$(date +%s) + 60 )); \
	while [ "$$(date +%s)" -lt "$${ENDPOINT_DEADLINE}" ]; do \
		if read_ips; then \
			if [ "$${ENDPOINT_IPS}" = "$${NODE_IP}" ] && [ "$${SLICE_IPS}" = "$${NODE_IP}" ]; then \
				if [ "$${RECONCILED}" = true ]; then \
					echo "kubernetes endpoint now uses $${NODE_IP}"; \
				else \
					echo "kubernetes endpoint already uses $${NODE_IP}"; \
				fi; \
				exit 0; \
			fi; \
			echo "kubernetes endpoint mismatch: endpoints='$${ENDPOINT_IPS:-<none>}' endpointslice='$${SLICE_IPS:-<none>}' expected='$${NODE_IP}'"; \
			if [ "$${RECONCILED}" = false ]; then \
				$(MAKE) k3s_reconcile_endpoint; \
				RECONCILED=true; \
			fi; \
		else \
			echo "kubernetes endpoint unreadable; retrying"; \
		fi; \
		sleep 2; \
	done; \
	echo "FAIL: kubernetes endpoint did not become readable and match $${NODE_IP}: endpoints='$${ENDPOINT_IPS:-<none>}' endpointslice='$${SLICE_IPS:-<none>}'" >&2; \
	exit 1

K3S_STALE_DEPLOYMENT_NAMESPACE?=default
K3S_STALE_DEPLOYMENTS?=external-secrets-cert-controller external-secrets-webhook

.PHONY: k3s_cleanup_stale_deployments
k3s_cleanup_stale_deployments: tunnel_up
	set -eu; \
	test "$(K3S_STALE_DEPLOYMENT_NAMESPACE)" != "$(INSTANCE)" || { echo "refusing to delete stale deployments from active namespace $(INSTANCE)" >&2; exit 1; }; \
	$(TOOLS_CLIENT_KUBECTL) -n $(K3S_STALE_DEPLOYMENT_NAMESPACE) delete deployment $(K3S_STALE_DEPLOYMENTS) --ignore-not-found=true --wait=true --timeout=120s
