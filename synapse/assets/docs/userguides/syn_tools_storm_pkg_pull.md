<a id="syn-tools-storm-pkg-pull"></a>

# storm.pkg.pull

The Synapse `storm.pkg.pull` tool saves a Vertex Hub power-up as a zip file, to be carried to an air-gapped Cortex and loaded there with [`synapse.tools.storm.pkg.load`](syn_tools_storm_pkg_load.md). Run it on a machine which can reach the Vertex Hub, giving it the iden of the deployment Vertex created for the air-gapped Cortex and the name of the power-up. The tool saves the Storm package and every file the package declares, checks each file against its SHA256, and decrypts nothing.

The zip file is named `<package>-<version>.zip`, with the `!` of a version epoch and the `+` of build metadata written as `_` (for example, `synapse-virustotal-3_2.0.0.zip`), and is only saved in the `--out` directory (default: the current directory) once it is complete. The tool prints the package name and version, and the size and SHA256 of the zip file. Record them with the transfer, and confirm them on the air-gapped side before loading the package.

## Syntax

`storm.pkg.pull` is executed using `python -m synapse.tools.storm.pkg.pull`. The command usage is as follows:

```text
python -m synapse.tools.storm.pkg.pull -h
usage: synapse.tools.storm.pkg.pull [-h] [--url <url>] [--version <version>]
                                    [--out <dir>] [--https-proxy HTTPS_PROXY]
                                    [--https-ca-dir HTTPS_CA_DIR]
                                    [--https-noverify]
                                    <deployment iden> <package>

Save a Vertex Hub power-up for a deployment as a zip file.

Run on a machine which can reach the Vertex Hub, given the iden of the deployment and
the name of the power-up, to save its Storm package and every file the package declares
for transfer to an air-gapped Cortex, where synapse.tools.storm.pkg.load loads it.
Nothing is decrypted.

The zip file is named <package>-<version>.zip, with the ! of a version epoch and the +
of build metadata written as _. Record the package name, version, and SHA256 printed for
the zip file with the transfer, and confirm them before loading the package.

positional arguments:
  <deployment iden>     The iden of the Vertex Hub deployment.
  <package>             The name of the package to save.

options:
  -h, --help            show this help message and exit
  --url <url>           The base URL of the Vertex Hub. Defaults to
                        https://hub.vertex.link.
  --version <version>   The package version to save. Defaults to the latest
                        version.
  --out <dir>           An existing directory to save the zip file in.
                        Defaults to the current directory.
  --https-proxy HTTPS_PROXY
                        An aiohttp-socks compatible proxy URL to use for
                        https:// URLs.
  --https-ca-dir HTTPS_CA_DIR
                        A directory of CAs which are added to the TLS CA chain
                        for https:// URLs.
  --https-noverify      Ignore SSL certificate validation errors for https://
                        URLs.

```
