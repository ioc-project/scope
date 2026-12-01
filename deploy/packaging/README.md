# Single-file Docker Compose installer

## Package

The packaging machine needs Bash, Python 3, a running Docker daemon, a recent
Docker Compose supporting `config --format json --no-interpolate --no-path-resolution`,
and [makeself](https://makeself.io/) on `PATH`. Install makeself with
your package manager (for example, `brew install makeself` or `apt-get install makeself`).
Registry access is required; run `docker login ghcr.io` first if the images require authentication.

From the repository root:

```bash
./deploy/packaging/package.sh
# Or choose an output path:
./deploy/packaging/package.sh /tmp/scope-installer.run
```

The default output is `dist/scope-installer.run`. Existing output files are not
overwritten. The script pulls the prebuilt images selected by the Compose
`.env.template` and any exported image overrides (`SCOPE_VERSION` and
`SCOPE_IMAGE_REGISTRY`); it does not build images or read the local `.env`.
Use image versions that have already been published.

Package for the target Docker platform, not necessarily your workstation's CPU.
For example, to pull for an x86-64 Linux server from an ARM workstation:

```bash
DOCKER_DEFAULT_PLATFORM=linux/amd64 ./deploy/packaging/package.sh
```

All images must support that platform. Without an override, Docker pulls for its
daemon's platform. Allow disk space for the pulled images, the temporary
uncompressed image archive, and the compressed installer.

The installer contains:

- A generated Compose file with the exported image names pinned and `build`
  sections removed; JSON formatting is valid Compose YAML.
- All Compose bind-mounted configuration and scripts.
- `.env.template`, an image list, and the installation script.
- One `docker image save` tar archive, compressed by makeself.

Local `.env` files, source trees, and database volumes are not bundled. Runtime
environment-variable placeholders remain unresolved so packaging-machine
credentials are not baked into the deployment configuration.

## Install

The target needs Bash, Docker with Compose v2.17+, a running Docker daemon, at
least 6 GB of memory assigned to Docker, and space to extract and load the images.
It does not need makeself, Python, the repository, or access to the image registries.
It still needs access to the configured LLM and embedding endpoints.

Configure a copy of [the environment template](../docker-compose/.env.template):
set the models, gateway URL/API key, and replace all `change-me` passwords.
Then run the single installer with **absolute paths**:

```bash
bash ./scope-installer.run -- /opt/scope /absolute/path/to/scope.env
```

The caller needs write access to the installation directory and permission to use
Docker. Extraction is temporary, but deployment files and the environment file
are copied to the installation directory before starting containers. The image
archive is loaded directly from the temporary extraction directory.

To reinstall while retaining the installation's existing `.env`:

```bash
bash ./scope-installer.run -- /opt/scope
```

Reinstallation replaces bundled deployment/configuration files; back up local
customizations first. Existing database volumes are retained. The generated Compose
file pins image names regardless of image registry/version settings in the target `.env`.
Keep existing database passwords when reusing volumes.

Startup uses `--no-build --pull never`: missing images cause an error rather than
a build or download. A successful command means containers were started, not that
the analysis pipeline has been verified. Open the dashboard (by default
<http://localhost:8080>), send an instrumented trace, and confirm its session appears
under **Applications > Inspect**. See the [Compose deployment documentation](../docker-compose/README.md).

## Validate

```bash
bash -n deploy/packaging/package.sh deploy/packaging/install.sh deploy/packaging/test.sh
bash deploy/packaging/test.sh
```

The tests use real Compose configuration parsing and makeself extraction, with
image transfers and container startup replaced by a Docker stub. They do not
download images, start containers, or verify a live SCOPE deployment.
