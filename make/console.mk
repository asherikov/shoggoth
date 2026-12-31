.PHONY: console_install_nixos

console_install_nixos: ssh_agent_setup
	$(ANSIBLE)/console.yml --ask-become-pass
