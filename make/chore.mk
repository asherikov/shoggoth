# The flags shared by every helm command that reads the chart: the release
# namespace and the per-instance configuration file.
SHOGGOTH_HELM_COMMON_ARGS = --namespace $(INSTANCE) --values $(SHOGGOTH_CONFIG)

DIAGRAMS_RESOURCES=$(shell find ${HOME} ${PIPX_HOME} ${PIPX_GLOBAL_HOME} -ipath "*/resources/alibabacloud" | head -1 | xargs -I {} dirname {})
SKILL_DIR?=shoggoth/ai/plugin/skills/

# clusterviz — render all K8s manifests as one static cluster diagram
#
# Pipeline:
#   1. helm template renders the chart with the instance values.
#   2. kube-diagrams emits the hiearch YAML description of the diagram.
#   3. hiearch renders the kube_diagrams view and the Shoggoth-owned
#      exposure views and service dependency edges with svg:cairo, embedding
#      icons and converting every glyph to a vector path before writing the
#      SVG, so the output is font-independent. Downside: text is not
#      selectable as text — it lives as `<path>` data.
#
# Icons: hiearch resolves the diagrams and KubeDiagrams resources locally,
# and svg:cairo embeds them into the SVG. The generated file is therefore
# self-contained and does not require network access to raw.githubusercontent.com.
#
# Requires on the host: docker, and nothing else. helm, yq,
# kube-diagrams with hiearch output support, hiearch and the graphviz `dot`
# with the cairo/pango plugins svg:cairo needs, all run from the client image
# (`--target client` in shoggoth/data/dockerfiles/tools).
#
# Known limitation: KubeDiagrams does not resolve ${SHOGGOTH_NAMESPACE}
# placeholders in the input manifests, so node.namespace fields render
# as the literal string "${SHOGGOTH_NAMESPACE}" in the diagram. The chart
# renders through `helm template` with a real namespace, so the rendered
# stream carries no unresolved placeholders and the limitation stays latent.

DOCS_CLUSTER_DIAGRAM := docs/kube_diagrams.svg
DOCS_CLUSTER_VPN_UI_DIAGRAM := docs/shoggoth_vpn_ui.svg
DOCS_CLUSTER_VPN_CACHING_DIAGRAM := docs/shoggoth_vpn_caching.svg
DOCS_CLUSTER_VPN_AI_DIAGRAM := docs/shoggoth_vpn_ai.svg
DOCS_CLUSTER_PUBLIC_DIAGRAM := docs/shoggoth_public.svg
DOCS_CLUSTER_HOST_DIAGRAM := docs/shoggoth_host.svg
DOCS_CLUSTER_LEGEND_DIAGRAM := docs/shoggoth_legend.svg
DOCS_CLUSTER_HIERARCH := docs/cluster
DOCS_CLUSTER_CLIENT := docs/shoggoth.client.yaml
DOCS_CLUSTER_VIEWS := docs/shoggoth.views.yaml
DOCS_CLUSTER_EDGES := docs/shoggoth.edges.yaml
DOCS_CLUSTER_LEGEND := docs/shoggoth.legend.yaml
DOCS_CLUSTER_LAYOUT := docs/shoggoth.layout.yaml

CLUSTERVIZ_CONFIG := make/kube-diagrams.yaml

# The whole pipeline — helm, yq, kube-diagrams and hiearch — runs in ONE
# container. helm and yq are no host tools: they run from the client image
# like kube-linter and updatecli do. The rendered manifests land in one
# file that both the count and kube-diagrams read. No `-i` and no `-t`: the
# stream never leaves the container, so there is no host stdin to pass through.
#
# The chart path is remapped for the container — $(SHOGGOTH_CHART_ROOT) is
# absolute, and a host absolute path resolves to nothing inside. The
# rendered manifests and hiearch render files live in the container's own
# /tmp and are lost with the `--rm` container. The hiearch YAML description
# is kept under docs/ alongside the SVG deliverable.
define clusterviz_run
	$(TOOLS_CLIENT_RUN) $(TOOLS_CLIENT_REPO) \
		$(TOOLS_IMAGE_CLIENT) \
		sh -c 'set -e; set -o pipefail; \
			mkdir -p docs /tmp/clusterviz/render /tmp/clusterviz/tmp; \
			helm template shoggoth-clusterviz $(SHOGGOTH_CHART_ROOT_CLIENT) $(SHOGGOTH_HELM_COMMON_ARGS) \
				> /tmp/clusterviz/cluster.manifests; \
			N=$$(yq ea -r "select(.kind != null) | .kind" /tmp/clusterviz/cluster.manifests | grep -v "^---$$" | wc -l || true); \
			if [ "$$N" -eq 0 ]; then \
				echo "FAIL: the render produced no resources"; \
				exit 1; \
			fi; \
			echo "  $$N manifests"; \
			kube-diagrams --without-namespace -c $(CLUSTERVIZ_CONFIG) -o $(DOCS_CLUSTER_HIERARCH) -f hiearch - \
				< /tmp/clusterviz/cluster.manifests \
			&& DIAGRAMS_RESOURCES=$$(python3 -c "import diagrams, pathlib; print(pathlib.Path(diagrams.__file__).resolve().parent.parent / \"resources\")") \
			&& KUBEDIAGRAMS_ROOT=$$(dirname "$$(command -v kube-diagrams)")/.. \
			&& hiearch $(DOCS_CLUSTER_HIERARCH).styles.yaml $(DOCS_CLUSTER_HIERARCH).nodes.yaml \
				$(DOCS_CLUSTER_HIERARCH).edges.yaml $(DOCS_CLUSTER_HIERARCH).views.yaml \
				$(DOCS_CLUSTER_CLIENT) $(DOCS_CLUSTER_VIEWS) $(DOCS_CLUSTER_EDGES) $(DOCS_CLUSTER_LEGEND) $(DOCS_CLUSTER_LAYOUT) \
				-s "hiearch_diagrams-1_horizontal,diagrams_*,activity,state_machine,use_case" \
				-f svg:cairo -o /tmp/clusterviz/render -t /tmp/clusterviz/tmp \
				-r "$$DIAGRAMS_RESOURCES" -r "$$KUBEDIAGRAMS_ROOT" \
			&& cp /tmp/clusterviz/render/kube_diagrams.svg $(DOCS_CLUSTER_DIAGRAM) \
			&& cp /tmp/clusterviz/render/shoggoth_vpn_ui.svg $(DOCS_CLUSTER_VPN_UI_DIAGRAM) \
			&& cp /tmp/clusterviz/render/shoggoth_vpn_caching.svg $(DOCS_CLUSTER_VPN_CACHING_DIAGRAM) \
			&& cp /tmp/clusterviz/render/shoggoth_vpn_ai.svg $(DOCS_CLUSTER_VPN_AI_DIAGRAM) \
			&& cp /tmp/clusterviz/render/shoggoth_public.svg $(DOCS_CLUSTER_PUBLIC_DIAGRAM) \
			&& cp /tmp/clusterviz/render/shoggoth_host.svg $(DOCS_CLUSTER_HOST_DIAGRAM) \
			&& cp /tmp/clusterviz/render/shoggoth_legend.svg $(DOCS_CLUSTER_LEGEND_DIAGRAM)' \
		|| { echo "FAIL: render or diagram generation failed"; exit 1; }
endef

.PHONY: clusterviz
clusterviz:
	$(call clusterviz_run)
${DOCS_CLUSTER_DIAGRAM}: $(SHOGGOTH_CONFIG) $(SHOGGOTH_CHART_ROOT)/templates/*.yaml ${CLUSTERVIZ_CONFIG} $(DOCS_CLUSTER_VIEWS) $(DOCS_CLUSTER_EDGES) $(DOCS_CLUSTER_LEGEND) $(DOCS_CLUSTER_LAYOUT) $(DOCS_CLUSTER_CLIENT) make/chore.mk shoggoth/data/dockerfiles/tools
	$(call clusterviz_run)

fmt:
	cp README.md .tmp/README.md.back
	# copy everything starting from Introduction section (skip toc)
	sed '/^Introduction$$/,$$!d' .tmp/README.md.back > README.md
	pandoc --standalone --columns=80 --markdown-headings=setext --tab-stop=4 --to=gfm --toc --toc-depth=2 README.md -o README.fmt.md
	mv README.fmt.md README.md

spell:
	hunspell -H -p ./.hunspell_dict ./README.md

html: # based on https://github.com/jez/pandoc-markdown-css-theme
	pandoc README.md \
		--output gh-pages/index.html \
		--standalone \
		--table-of-contents \
		--toc-depth=3 \
		--number-sections \
		--to html5+smart \
		--embed-resources \
		--template=gh-pages/template.html5 \
		--css gh-pages/theme.css \
		--css gh-pages/skylighting-solarized-theme.css \
		--wrap=none \
		--variable=date:"DATE: `date '+%Y-%m-%d'`" \
		--variable=author:"VERSION: `git describe --broken --dirty --always`" \
        --metadata title="Code Incomplete"

ghpages:
	cd gh-pages; git checkout gh-pages
	${MAKE} html
	cd gh-pages; git add *; git commit -a -m "${GIT_MESSAGE}"; git push

ghpages_action:
	sudo apt update
	sudo ${APT_INSTALL} pandoc
	${MAKE} ghpages

yamlfmt:
	# https://github.com/google/yamlfmt/blob/main/docs/config-file.md#basic-formatter
	# indent=2 matches the rest of the repo's YAML (shoggoth/<instance>.yaml,
	# make/kube-diagrams.yaml, docs/shoggoth*.yaml); indent=4 re-indents even
	# Chart.yaml's list entries, which is a different style, not a fix.
	#
	# `chart/templates/` is deliberately NOT in this glob. Those files are Go
	# templates, not YAML: a bare `{{- /* ... */}}` header at column 0 opens a
	# flow mapping, so they all fail to parse and the target exits 2. To check
	# what the chart actually emits, run `make helm_lint`.
	#
	# Runs from the client image, so the target asks nothing of the host but
	# docker. The formatter rewrites the files in place, through the repo
	# mount, as the invoking uid.
	$(TOOLS_CLIENT_RUN) $(TOOLS_CLIENT_REPO) $(TOOLS_IMAGE_CLIENT) \
		yamlfmt -formatter indent=2,retain_line_breaks=true shoggoth/chart/*.yaml


get_skill:
	mkdir -p ${SKILL_DIR}/${NAME}
	curl -fsSL ${URL}/SKILL.md -o ${SKILL_DIR}/${NAME}/SKILL.md

skills:
	# https://code.claude.com/docs/en/plugin-marketplaces
	# https://deepwiki.com/QwenLM/qwen-code/9.4-creating-extensions
	# https://qwenlm.github.io/qwen-code-docs/en/users/extension/introduction
	${MAKE} get_skill NAME=caveman			URL=https://raw.githubusercontent.com/JuliusBrussee/caveman/main/skills/caveman/
	${MAKE} get_skill NAME=memory-notes 	URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-notes/
	${MAKE} get_skill NAME=memory-reflect 	URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-reflect/
	${MAKE} get_skill NAME=memory-schema 	URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-schema/
	${MAKE} get_skill NAME=memory-defrag 	URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-defrag/
	${MAKE} get_skill NAME=memory-lifecycle	URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-lifecycle/
	${MAKE} get_skill NAME=memory-ingest	URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-ingest/
	${MAKE} get_skill NAME=memory-metadata-search URL=https://raw.githubusercontent.com/basicmachines-co/basic-memory-skills/refs/heads/main/memory-metadata-search/


# update — bump managed pinned versions in this tree, in place, and stop there.

UPDATECLI_CONFIG?=make/updatecli.yaml

# The second config, for the versions pinned in the client image. It is a
# separate file because it reads from different sources and writes to a
# different file: shoggoth/data/dockerfiles/tools, the ARG block the `client`
# stage is built from. `make update` runs both, and neither writes a file the
# other touches, so the two runs are independent and unordered.
UPDATECLI_IMAGE_CONFIG?=make/updatecli-images.yaml

# Both configs, in the order they run. Override to run one half.
UPDATECLI_CONFIGS?=$(UPDATECLI_CONFIG) $(UPDATECLI_IMAGE_CONFIG)

# The two CRD submodules updatecli cannot reach. A submodule pointer is a gitlink
# (mode 160000) recorded in the superproject's index, not file content, so there is
# nothing on disk for a `file` target to match: updatecli bumps the tag in
# shoggoth/crd/versions.yaml instead, and the loop below checks the submodule out
# to it. Each name is both a key of that file and a directory under shoggoth/crd/.
CRD_SUBMODULES?=argo-workflows external-secrets

.PHONY: update

# updatecli runs from the client image, like kube-linter above: the version is
# pinned in the Dockerfile's ARGs. The mount is read-write because the whole
# point of the target is to rewrite the pinned versions in the tree.
# updatecli's scratch directory is the container's own /tmp — the client
# image declares no VOLUME /tmp, and the container is --rm, so nothing
# survives the run.
update:
	set -e; for cfg in $(UPDATECLI_CONFIGS); do \
		$(TOOLS_CLIENT_RUN) $(TOOLS_CLIENT_REPO) \
			$(TOOLS_IMAGE_CLIENT) \
			updatecli pipeline apply \
			--config $(TOOLS_CLIENT_WORKDIR)/$$cfg \
			--commit=false \
			--push=false; \
	done
	set -e; for m in $(CRD_SUBMODULES); do \
		v=$$($(TOOLS_CLIENT_YQ) -r ".$$m" shoggoth/crd/versions.yaml); \
		echo ">>>>>>>>>>>> shoggoth/crd/$$m -> $$v"; \
		git -C shoggoth/crd/$$m fetch --tags --quiet; \
		git -C shoggoth/crd/$$m checkout --quiet --detach "$$v"; \
	done
