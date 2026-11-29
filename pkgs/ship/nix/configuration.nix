# NixOS system of the Ship container.
#
# The container does not boot systemd. The Dockerfile activates this system
# once at build time (/etc, users, /run/current-system), and entrypoint.sh
# starts the Ship server under catatonit as the unprivileged `shipyard` user.
# Everything preinstalled is a system package (nix/packages.nix); the agent
# adds software with `nix shell nixpkgs#<pkg>` or comma (`, <command>`), using
# a single-user Nix: the store is root-owned with a group-writable, sticky
# /nix/store, so it can add paths but not change or remove the system's.
{
  config,
  lib,
  pkgs,
  lmi,
  ...
}:
let
  ship = import ./packages.nix { inherit pkgs lmi; };
  inherit (ship) cudaToolkit cudnn;

  # Kernel spec the Ship server's jupyter_client finds through JUPYTER_PATH.
  kernelSpecs = pkgs.writeTextDir "share/jupyter/kernels/python3/kernel.json" (
    builtins.toJSON {
      argv = [
        "${ship.sandboxPython}/bin/python3"
        "-m"
        "ipykernel_launcher"
        "-f"
        "{connection_file}"
      ];
      display_name = "Python 3 (sandbox)";
      language = "python";
    }
  );

  shipRun = pkgs.writeShellScript "ship-run" ''
    export JUPYTER_PATH=${kernelSpecs}/share/jupyter''${JUPYTER_PATH:+:$JUPYTER_PATH}
    cd /app
    exec ${ship.shipPython}/bin/python3 run.py "$@"
  '';
in
{
  boot.isContainer = true;
  system.stateVersion = "26.11";
  nixpkgs.config.allowUnfree = true; # CUDA, cuDNN

  # Docker provides /proc, /sys, /dev, /dev/shm and /run; the container has no
  # capability to mount anything else.
  system.activationScripts.specialfs = lib.mkForce "";

  # Docker bind-mounts /etc/hosts, /etc/hostname and /etc/resolv.conf.
  networking.hostName = "";
  environment.etc.hosts.enable = false;
  networking.firewall.enable = false;
  networking.useDHCP = false;

  # No root inside the running container: no setuid wrappers, no sudo, no nscd
  # (no service manager either).
  security.enableWrappers = false;
  security.sudo.enable = false;
  services.nscd.enable = false;
  system.nssModules = lib.mkForce [ ];

  documentation.enable = false;
  documentation.man.enable = false;
  programs.command-not-found.enable = false;

  users.mutableUsers = false;
  users.users.root.hashedPassword = "!";
  users.allowNoPasswordLogin = true; # nobody logs in; no root after the entrypoint
  users.groups.shipyard.gid = 1000;
  users.users.shipyard = {
    isNormalUser = true;
    uid = 1000;
    group = "shipyard";
    home = "/workspace";
    createHome = false;
    shell = pkgs.bashInteractive;
  };

  i18n.defaultLocale = "en_US.UTF-8";
  i18n.supportedLocales = ship.supportedLocales;

  # Single-user Nix run by shipyard: there is no daemon, every nix command
  # works on the local store directly (the database in /nix/var is shipyard's).
  # The build sandbox needs namespaces the container does not have.
  nix.settings = {
    experimental-features = [
      "nix-command"
      "flakes"
    ];
    sandbox = false;
    build-users-group = "";
    max-jobs = "auto";
    # `nixpkgs` comes from the system registry (this image's own nixpkgs);
    # never download the global registry.
    flake-registry = "";
    warn-dirty = false;
    # A slow or blocked cache must not hang every lookup.
    connect-timeout = 10;
    extra-substituters = [ "https://cache.nixos-cuda.org" ];
    extra-trusted-public-keys = [
      "cache.nixos-cuda.org:74DUi4Ye579gUqzH4ziL9IyiJBlDpMRn9MBN8oNan9M="
    ];
  };
  nix.nrBuildUsers = 0;
  # The NixOS module points clients at the daemon socket; there is no daemon.
  environment.variables.NIX_REMOTE = lib.mkForce "";
  nix.channel.enable = false;

  programs.nix-index-database.comma.enable = true;

  # Prebuilt binaries (PyPI wheels, npm/bun native modules, downloaded tools)
  # expect an FHS loader and libraries.
  programs.nix-ld.enable = true;
  programs.nix-ld.libraries = ship.nixLdLibraries;

  fonts.fontDir.enable = true;
  fonts.enableDefaultPackages = false;
  fonts.packages = ship.fontPackages;

  environment.systemPackages = ship.systemPackages;

  environment.etc."ship/run".source = shipRun;

  # pip --user and npm -g put their commands in ~/.local/bin.
  environment.localBinInPath = true;

  # Writable, container-local caches and tool homes (not in the workspace),
  # for shipyard only: root (an operator's `docker exec` shell) must not pick
  # up tool config or binaries from directories the agent writes.
  # bash-completion loads completion scripts found next to a command
  # (../share/bash-completion/completions/<cmd>): for an agent's command that
  # is the agent's code, run in an operator's root shell on <Tab>.
  programs.bash.completion.enable = false;

  environment.extraInit = ''
    # root's temporary files stay out of the shared /tmp: tools run in a
    # `mktemp -d` dir look for config and project roots in parent dirs
    # (cargo, npm/npx, uv), and /tmp is the agent's too.
    if [ "''${UID:-$(id -u)}" = 0 ]; then
      export TMPDIR=/root/tmp TMUX_TMPDIR=/root/tmp
    fi
    if [ "''${UID:-$(id -u)}" = 1000 ]; then
      export TMPDIR=/tmp
      unset TMUX_TMPDIR
      export XDG_CACHE_HOME=/var/cache/shipyard
      export CARGO_HOME=/var/cache/shipyard/cargo
      export BUN_INSTALL=/var/cache/shipyard/bun
      export NPM_CONFIG_CACHE=/var/cache/shipyard/npm
    fi
  '';

  environment.variables = {
    # `npm install -g` goes to ~/.local (bin in ~/.local/bin, on PATH).
    NPM_CONFIG_PREFIX = "$HOME/.local";

    CUDA_HOME = "${cudaToolkit}";
    CUDA_PATH = "${cudaToolkit}";
    CUDNN_PATH = "${lib.getLib cudnn}";
    # nixpkgs' nvcc only knows its own and CCCL's headers; point it at the
    # whole toolkit (cuda_runtime.h, cuBLAS, ...) like /usr/local/cuda would,
    # and record the toolkit's lib dir in what it links (it is not on
    # LD_LIBRARY_PATH, see below).
    NVCC_PREPEND_FLAGS = "-I${cudaToolkit}/include -L${cudaToolkit}/lib -Xlinker -rpath=${cudaToolkit}/lib";
    NVIDIA_DRIVER_CAPABILITIES = "compute,utility,video";
    # Host driver libraries (linked here by the entrypoint) and nix-ld's
    # library set, so wheels and other prebuilt binaries loaded into Nix
    # programs (python, node) find libcuda, libstdc++ & co. The CUDA toolkit
    # and cuDNN stay off it: LD_LIBRARY_PATH beats a wheel's RUNPATH, and
    # torch & co. must load the CUDA libraries they bundle.
    LD_LIBRARY_PATH = lib.concatStringsSep ":" [
      "/run/opengl-driver/lib"
      "/run/current-system/sw/share/nix-ld/lib"
    ];

    COMMA_PICKER = "comma-pick-first";
    # `nix shell --impure nixpkgs#<unfree>` works without extra config.
    NIXPKGS_ALLOW_UNFREE = "1";

    PYTHONDONTWRITEBYTECODE = "1";
    PIP_NO_CACHE_DIR = "1";
    PIP_DISABLE_PIP_VERSION_CHECK = "1";
  };
}
