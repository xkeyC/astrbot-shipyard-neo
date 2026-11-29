# What the Ship system installs, apart from the NixOS module settings in
# configuration.nix. It lives in its own file so the flake can build all of it
# (`.#heavy`) from flake.nix, flake.lock and this file alone: the Dockerfile
# builds that in an early layer, and a change to configuration.nix only builds
# the small rest of the system.
{ pkgs, lmi }:
let
  inherit (pkgs) lib;
  python = pkgs.python313;
  cuda = pkgs.cudaPackages;
in
rec {
  # Python the agent and the IPython kernel use. pip installs go to the user
  # site (~/.local, kept in the workspace): this environment's own pip.conf
  # (read from sys.prefix, so a venv made from it is not affected) sets
  # `user = true`, and `break-system-packages` because nixpkgs marks the
  # interpreter EXTERNALLY-MANAGED. nix-ld plus LD_LIBRARY_PATH let PyPI wheels
  # load.
  sandboxPython =
    (python.buildEnv.override {
      # Without it the wrappers set PYTHONNOUSERSITE and ~/.local is ignored.
      permitUserSite = true;
      extraLibs = with python.pkgs; [
        pip
        beautifulsoup4
        cachetools
        fonttools
        httpx
        imageio
        ipykernel
        ipython
        jinja2
        lxml
        matplotlib
        numpy
        opencv4
        openpyxl
        orjson
        pandas
        pdfplumber
        pillow
        pydantic
        pypdf
        python-docx
        python-pptx
        python-slugify
        reportlab
        requests
        scikit-learn
        scipy
        seaborn
        tenacity
        tomli
        tqdm
        xlrd
      ];
      postBuild = ''
        printf '[install]\nuser = true\nbreak-system-packages = true\n' > $out/pip.conf
      '';
    }).overrideAttrs
      { name = "sandbox-python3-env"; };

  # `pip` from the python3 on PATH. The env's own bin/pip runs under the pip
  # package's interpreter, which pip takes for a virtualenv (no user installs).
  # Going through /run/current-system also gives installed scripts a shebang
  # that survives image updates. -P: `-m` would otherwise import from the
  # current directory (a `pip/` package the agent left in /tmp, run by root).
  pipCommands = lib.hiPrio (
    pkgs.runCommand "sandbox-pip-commands" { } ''
      mkdir -p $out/bin
      for name in pip pip3 pip3.13; do
        printf '#!${pkgs.runtimeShell}\nexec /run/current-system/sw/bin/python3 -P -m pip "$@"\n' > $out/bin/$name
        chmod 755 $out/bin/$name
      done
    ''
  );

  # The Ship server's own interpreter, kept apart from what the agent uses.
  shipPython = python.withPackages (
    ps: with ps; [
      aiofiles
      email-validator
      fastapi
      httptools
      httpx
      jinja2
      jupyter-client
      pydantic
      python-dotenv
      python-multipart
      pyyaml
      uvicorn
      uvloop
      watchfiles
      websockets
    ]
  );

  # camoufox-cli (Camoufox: a Firefox build that spoofs its fingerprint in C++,
  # driven with snapshot/ref commands made for agents) pins its own camoufox
  # and playwright, which do not match nixpkgs; the Dockerfile installs it into
  # /opt/camoufox-cli and the Camoufox browser into $XDG_CACHE_HOME/camoufox.
  # These put it on PATH.
  camoufoxCli = pkgs.writeShellScriptBin "camoufox-cli" ''
    exec /opt/camoufox-cli/bin/camoufox-cli "$@"
  '';
  # Python with the camoufox package, for scripts that drive Camoufox directly.
  camoufoxPython = pkgs.writeShellScriptBin "camoufox-python" ''
    exec /opt/camoufox-cli/bin/python "$@"
  '';

  # matplotlib reads only the first face of a .ttc (Noto CJK JP), so the
  # Simplified Chinese faces are extracted into standalone .otf files.
  notoSansCJKsc =
    pkgs.runCommand "noto-sans-cjk-sc-otf"
      {
        nativeBuildInputs = [ (python.withPackages (ps: [ ps.fonttools ])) ];
      }
      ''
        mkdir -p $out/share/fonts/opentype/noto-cjk-sc
        python3 - ${pkgs.noto-fonts-cjk-sans-static}/share/fonts $out/share/fonts/opentype/noto-cjk-sc <<'EOF'
        import sys
        from pathlib import Path
        from fontTools.ttLib import TTCollection

        src, out = Path(sys.argv[1]), Path(sys.argv[2])
        for weight in ("Regular", "Bold"):
            path = next(src.rglob(f"NotoSansCJK-{weight}.ttc"))
            collection = TTCollection(str(path))
            face = next(f for f in collection.fonts if f["name"].getDebugName(1) == "Noto Sans CJK SC")
            face.save(str(out / f"NotoSansCJKsc-{weight}.otf"))
        EOF
      '';

  # comma asks which package to use when several provide a command. The agent
  # has no terminal to answer, so take the first (best-ranked) candidate.
  commaPickFirst = pkgs.writeShellScriptBin "comma-pick-first" ''
    exec ${pkgs.coreutils}/bin/head -n 1
  '';

  cudaToolkit = cuda.cudatoolkit;
  cudnn = cuda.cudnn;

  supportedLocales = [
    "C.UTF-8/UTF-8"
    "en_US.UTF-8/UTF-8"
    "zh_CN.UTF-8/UTF-8"
  ];
  # Same derivation the i18n module builds from supportedLocales.
  glibcLocales = pkgs.glibcLocales.override {
    allLocales = false;
    locales = supportedLocales;
  };

  fontPackages = with pkgs; [
    dejavu_fonts
    noto-fonts
    noto-fonts-cjk-sans
    noto-fonts-color-emoji
    wqy_microhei
    wqy_zenhei
    notoSansCJKsc
  ];

  # Prebuilt binaries (PyPI wheels, npm/bun native modules, downloaded tools,
  # Camoufox) expect an FHS loader and these libraries; nix-ld adds its own
  # default set on top.
  nixLdLibraries = with pkgs; [
    # Camoufox (Firefox)
    atk
    dbus-glib
    gdk-pixbuf
    harfbuzz
    libpulseaudio
    libva
    libxcursor
    libxi
    libxt
    libxtst
    pciutils
    zlib

    alsa-lib
    at-spi2-core
    cairo
    cups
    dbus
    expat
    fontconfig
    freetype
    glib
    gtk3
    libdrm
    libffi
    libGL
    libgbm
    libjpeg
    libpng
    libuuid
    libx11
    libxcb
    libxcomposite
    libxdamage
    libxext
    libxfixes
    libxkbcommon
    libxrandr
    libxrender
    libxshmfence
    mesa
    ncurses
    nspr
    nss
    pango
    sqlite
    stdenv.cc.cc
  ];

  systemPackages =
    [
      # local-multimodal-infra CLI (LOCAL_INFRA_URL / LOCAL_INFRA_TOKEN from
      # the Bay profile env)
      lmi
    ]
    ++ (with pkgs; [
      # shell and system tools
      bashInteractive
      catatonit
      coreutils
      file
      findutils
      gawk
      gnugrep
      gnused
      htop
      iproute2
      less
      lsof
      nano
      procps
      rsync
      tmux
      tree
      util-linux
      vim
      which

      # network and VCS
      cacert
      curl
      git
      git-lfs
      gnupg
      openssh
      openssl
      wget

      # build tools
      autoconf
      automake
      binutils
      bison
      cmake
      flex
      gcc
      gnumake
      libtool
      meson
      ninja
      patch
      pkg-config

      # languages and package managers
      bun
      cargo
      clippy
      nodejs
      rust-analyzer
      rustc
      rustfmt
      uv

      # data, archives, media
      bzip2
      ffmpeg
      fd
      gnutar
      gzip
      imagemagick
      jq
      p7zip
      poppler-utils
      ripgrep
      sqlite
      unzip
      xz
      zip
      zstd

      fontconfig
    ])
    ++ [
      sandboxPython
      pipCommands
      cudaToolkit
      commaPickFirst
      camoufoxCli
      camoufoxPython
    ];

  # Everything above in one derivation, for the Dockerfile's early layer.
  heavy = pkgs.linkFarm "ship-heavy-deps" (
    lib.imap0 (i: drv: {
      name = toString i;
      path = drv;
    }) (
      systemPackages
      ++ fontPackages
      ++ map lib.getLib nixLdLibraries
      ++ [
        shipPython
        glibcLocales
        (lib.getLib cudnn)
      ]
    )
  );
}
