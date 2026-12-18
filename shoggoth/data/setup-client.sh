#!/bin/sh
set -e

CONFIGURE_DOCKER="${CONFIGURE_DOCKER:-}"
CONFIGURE_ALL="${CONFIGURE_ALL:-}"
CONFIGURE_APT_CACHE="${CONFIGURE_APT_CACHE:-}"
CONFIGURE_CLIENT_CONF="${CONFIGURE_CLIENT_CONF:-}"
CONFIGURE_CA_CERT="${CONFIGURE_CA_CERT:-}"
DOMAIN="${DOMAIN:-${SHOGGOTH_DOMAIN:?DOMAIN or SHOGGOTH_DOMAIN is required}}"
CLIENT_CONF_DIR="${CLIENT_CONF_DIR:-${HOME}/.config/shoggoth}"

PRIV_CMD=""
USE_SU=""

get_priv_cmd() {
    if command -v sudo >/dev/null 2>&1; then
        PRIV_CMD="sudo"
        USE_SU="false"
    elif command -v su >/dev/null 2>&1; then
        PRIV_CMD="su"
        USE_SU="true"
    else
        echo "Error: Neither sudo nor su is available. Cannot perform privileged operations."
        exit 1
    fi
}

run_priv_cmd() {
    if [ "$USE_SU" = "true" ]; then
        $PRIV_CMD -c "$*"
    else
        $PRIV_CMD sh -c "$*"
    fi
}

usage() {
    cat <<EOF
Usage: $0 [OPTIONS]

Set up Docker client to use shoggoth proxy and generate configuration files.

Options:
    --domain DOMAIN         Domain name for service URLs (required)
    --docker                Configure Docker to use shoggoth registry
    --apt-cache             Install apt cache config to system apt config
    --install-ca-cert       Install web-external TLS CA certificate to system trust store
    --client-conf [DIR]     Generate configuration files, optionally in DIR (default: ${HOME}/.config/shoggoth)
    --all                   Configure and print all setup instructions
    --help                  Show this help message
EOF
}

parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --domain)
                DOMAIN="$2"
                shift 2
                ;;
            --docker)
                CONFIGURE_DOCKER="true"
                shift
                ;;
            --apt-cache)
                CONFIGURE_APT_CACHE="true"
                shift
                ;;
            --install-ca-cert)
                CONFIGURE_CA_CERT="true"
                shift
                ;;
            --client-conf)
                CONFIGURE_CLIENT_CONF="true"
                if [ -n "${2:-}" ]; then
                    case "${2}" in
                        --*) ;;
                        *) CLIENT_CONF_DIR="$2"; shift ;;
                    esac
                fi
                shift
                ;;
            --all)
                CONFIGURE_ALL="true"
                shift
                ;;
            --help)
                usage
                exit 0
                ;;
            *)
                echo "Error: Unknown option '$1'"
                usage
                exit 1
                ;;
        esac
    done
}

detect_os() {
    if [ -f /etc/os-release ]; then
        awk -F= '$1 == "ID" { gsub(/"/, "", $2); print $2; exit }' /etc/os-release
    else
        echo "unknown"
    fi
}

configure_docker_proxy() {
    os_id=$(detect_os)

    if [ "$os_id" = "nixos" ]; then
        echo "NixOS is configured via shoggoth.nix — nothing to do here."
        echo "Ensure shoggoth.nix is imported in configuration.nix and run nixos-rebuild switch."
        return
    fi

    docker_daemon_dir="/etc/docker"
    docker_daemon_file="${docker_daemon_dir}/daemon.json"

    run_priv_cmd "mkdir -p ${docker_daemon_dir}"

    run_priv_cmd "cat > ${docker_daemon_file} <<EOF
{
  \"insecure-registries\": [\"registry.${DOMAIN}\"],
  \"registry-mirrors\": [\"http://registry.${DOMAIN}\"]
}
EOF"

    echo "Restarting Docker daemon..."
    if command -v systemctl >/dev/null 2>&1; then
        run_priv_cmd "systemctl restart docker"
    elif command -v service >/dev/null 2>&1; then
        run_priv_cmd "service docker restart"
    else
        echo "Please restart Docker daemon manually"
    fi
}

install_ca_certificate() {
    os_id=$(detect_os)
    ca_url="https://web-external.${DOMAIN}/ca.crt"
    ca_tmp="/tmp/shoggoth-ca.crt"

    echo "Downloading CA certificate from ${ca_url}..."
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --insecure "${ca_url}" -o "${ca_tmp}"
    elif command -v wget >/dev/null 2>&1; then
        wget --no-check-certificate -q "${ca_url}" -O "${ca_tmp}"
    else
        echo "Error: Neither curl nor wget is available."
        exit 1
    fi

    case "${os_id}" in
        ubuntu|debian)
            dest="/usr/local/share/ca-certificates/shoggoth.crt"
            run_priv_cmd "cp ${ca_tmp} ${dest}"
            run_priv_cmd "update-ca-certificates"
            ;;
        fedora|rhel|centos|rocky|alma)
            dest="/etc/pki/ca-trust/source/anchors/shoggoth.crt"
            run_priv_cmd "cp ${ca_tmp} ${dest}"
            run_priv_cmd "update-ca-trust"
            ;;
        nixos)
            echo "NixOS: add the certificate via security.pki.certificates in configuration.nix."
            echo "Certificate saved to ${ca_tmp}"
            return
            ;;
        *)
            echo "Unsupported OS '${os_id}'. Certificate saved to ${ca_tmp}"
            echo "Install it manually to your system's trusted CA store."
            return
            ;;
    esac

    rm -f "${ca_tmp}"
    echo "CA certificate installed successfully."
}

generate_apt_cache_conf() {
    cat <<EOF
Acquire::http::Proxy "http://apt-cache.${DOMAIN}";
Acquire::https::Proxy "false";
EOF
}

configure_apt_cache() {
    apt_config_file="/etc/apt/apt.conf.d/01-shoggoth-apt-cache"

    generate_apt_cache_conf | run_priv_cmd "cat > ${apt_config_file}"
    run_priv_cmd "chmod 644 ${apt_config_file}"

    echo "Generated ${apt_config_file}"
    echo ""
    echo "Verifying apt configuration:"
    apt-config dump | grep -i proxy || true
    echo ""
    echo "Test with: sudo apt update"
}

generate_shoggoth_conf() {
    mkdir -p "${CLIENT_CONF_DIR}"
    chmod 700 "${CLIENT_CONF_DIR}"

    cat > "${ENV_FILE}" <<EOF
# Shoggoth environment variables
# Load with: set -a; source ${ENV_FILE}; set +a
# See: https://gist.github.com/mihow/9c7f559807069a03e302605691f85572

# LLM (LiteLLM → LocalAI)
OPENAI_API_KEY=ai
OPENAI_BASE_URL=http://litellm.${DOMAIN}/v1/
OPENAI_MODEL=shoggoth-default

# Build cache
CCACHE_REMOTE_STORAGE=http://build-cache.${DOMAIN}
CCACHE_REMOTE_ONLY=true
BUILDCACHE_REMOTE=http://build-cache.${DOMAIN}

# Python cache (PyPI caching proxy)
PIP_INDEX_URL=http://python-cache.${DOMAIN}/index/
PIP_TRUSTED_HOST=python-cache.${DOMAIN}

# Shoggoth
SHOGGOTH_DOMAIN=${DOMAIN}
EOF
    chmod 600 "${ENV_FILE}"

    echo "Generated ${ENV_FILE}"
    echo "Add the following to your ~/.bashrc or ~/.zshrc:"
    echo "  set -a; source ${ENV_FILE}; set +a"
    echo "See: https://gist.github.com/mihow/9c7f559807069a03e302605691f85572"
}

generate_client_conf() {
    mkdir -p "${CLIENT_CONF_DIR}"
    chmod 700 "${CLIENT_CONF_DIR}"

    generate_apt_cache_conf > "${CLIENT_CONF_DIR}/apt-cache.conf"
    chmod 600 "${CLIENT_CONF_DIR}/apt-cache.conf"

    echo "Generated ${CLIENT_CONF_DIR}/apt-cache.conf"
}

generate_qwen_settings() {
    cat > "${CLIENT_CONF_DIR}/qwen-settings.json" <<EOF
{
  "telemetry": {
    "enabled": true,
    "target": "local",
    "otlpEndpoint": "http://otelcol.${DOMAIN}:4317",
    "otlpProtocol": "grpc",
    "logPrompts": false,
    "includeSensitiveSpanAttributes": false
  }
}
EOF
    chmod 600 "${CLIENT_CONF_DIR}/qwen-settings.json"
    echo "Generated ${CLIENT_CONF_DIR}/qwen-settings.json"
    echo "MCP server configuration is provided by the shoggoth Qwen Code plugin"
    echo "Install with: qwen extensions install http://${DOMAIN}/plugin --consent"
    echo "Telemetry exports to Grafana (LGTM stack) via otelcol at http://otelcol.${DOMAIN}:4317"
    echo "Dashboard: http://grafana.${DOMAIN} (admin)"
}

main() {
    parse_args "$@"

    ENV_FILE="${CLIENT_CONF_DIR}/env"

    if [ $# -eq 0 ]; then
        usage
        exit 0
    fi

    if [ "${CONFIGURE_ALL}" = "true" ]; then
        CONFIGURE_DOCKER="true"
        CONFIGURE_APT_CACHE="true"
        CONFIGURE_CA_CERT="true"
        CONFIGURE_CLIENT_CONF="true"
    fi

    get_priv_cmd

    if [ -n "${CONFIGURE_CLIENT_CONF}" ]; then
        if [ "${CONFIGURE_CLIENT_CONF}" != "true" ]; then
            CLIENT_CONF_DIR="${CONFIGURE_CLIENT_CONF}"
            ENV_FILE="${CLIENT_CONF_DIR}/env"
        fi
        echo ""
        generate_shoggoth_conf
        generate_client_conf
    fi

    if [ -n "${CONFIGURE_DOCKER}" ]; then
        echo "Setting up Docker client to use shoggoth registry at registry.${DOMAIN}"

        configure_docker_proxy

        echo "Docker registry setup complete. Test with: docker pull nginx:latest"
    fi

    if [ "${CONFIGURE_APT_CACHE}" = "true" ]; then
        echo "Setting up apt cache at http://apt-cache.${DOMAIN}/"
        configure_apt_cache
        echo "Apt cache setup complete."
    fi

    if [ "${CONFIGURE_CA_CERT}" = "true" ]; then
        install_ca_certificate
    fi

    if [ -n "${CONFIGURE_CLIENT_CONF}" ]; then
        generate_qwen_settings
    fi
}

main "$@"
