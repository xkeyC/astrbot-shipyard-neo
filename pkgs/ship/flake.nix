{
  description = "Ship sandbox: the NixOS system inside the Shipyard Neo ship container";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    # Prebuilt nix-index database, so `,` (comma) knows which package provides
    # a command without indexing nixpkgs inside the sandbox.
    nix-index-database = {
      url = "github:nix-community/nix-index-database";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # `lmi`: CLI for the local-multimodal-infra inference service (only its
    # small client crate is built).
    local-multimodal-infra = {
      url = "github:mercallureAI/local-multimodal-infra";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      nix-index-database,
      local-multimodal-infra,
    }:
    let
      system = "x86_64-linux";
      lmi = local-multimodal-infra.packages.${system}.lmi;
    in
    {
      nixosConfigurations.ship = nixpkgs.lib.nixosSystem {
        inherit system;
        specialArgs = { inherit lmi; };
        modules = [
          nix-index-database.nixosModules.nix-index
          ./nix/configuration.nix
        ];
      };

      packages.${system} = {
        # The toplevel the Dockerfile copies into the image.
        system = self.nixosConfigurations.ship.config.system.build.toplevel;
        default = self.packages.${system}.system;
        # Everything the system installs, from flake.nix, flake.lock and
        # nix/packages.nix alone (no configuration.nix): the Dockerfile builds
        # it in an early, rarely invalidated layer.
        heavy =
          (import ./nix/packages.nix {
            pkgs = import nixpkgs {
              inherit system;
              config.allowUnfree = true;
            };
            inherit lmi;
          }).heavy;
      };
    };
}
