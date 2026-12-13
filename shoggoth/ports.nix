{ config, pkgs, ... }:

let
  publicTcpPorts = [ ${SHOGGOTH_WG_UI_PORT} ${SHOGGOTH_WEB_EXT_PORT} ];
  vpnOnlyTcpPorts = [ ${SHOGGOTH_REGISTRY_PORT} ];
in {
  networking.firewall.allowedTCPPorts = publicTcpPorts;
  networking.firewall.allowedUDPPorts = [ ${SHOGGOTH_WG_PORT} ];
  networking.firewall.interfaces.wg0.allowedTCPPorts =
    publicTcpPorts ++ vpnOnlyTcpPorts;
}
