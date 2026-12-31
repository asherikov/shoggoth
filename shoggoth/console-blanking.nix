{ pkgs, ... }:

let
  consolePowerdown = pkgs.writeShellScript "console-powerdown" ''
    export TERM=linux
    exec ${pkgs.util-linux}/bin/setterm --powersave powerdown </dev/tty1 >/dev/null
  '';
in {
  boot.kernelParams = [ "consoleblank=60" ];

  services.udev.extraRules = ''
    ACTION=="add|change", SUBSYSTEM=="graphics", KERNEL=="fb0", RUN+="${consolePowerdown}"
  '';
}
