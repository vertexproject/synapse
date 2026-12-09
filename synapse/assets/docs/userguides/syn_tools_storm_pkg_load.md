<a id="syn-tools-storm-pkg-load"></a>

# storm.pkg.load

The Synapse `storm.pkg.load` tool loads a power-up zip file saved by [`synapse.tools.storm.pkg.pull`](syn_tools_storm_pkg_pull.md) into an air-gapped Cortex. Run it on the air-gapped side, after the zip file is transferred there.

Before loading a zip file, confirm its SHA256 matches the one recorded when it was saved, for example with `sha256sum`. The tool prints the size and SHA256 of the zip file as it reads it, and then the package name, version, and number of files, so they can be compared with the values `storm.pkg.pull` printed.

The tool requires the zip file to hold only the package definition (`pkgdef.json`) and each file the package declares (`files/<path>`), and refuses it otherwise before connecting to the Cortex. It uploads each file into the Axon of the Cortex, skipping files the Axon already has, and checks each upload against the SHA256 the package declares. It then adds the package, and the Cortex checks the package signature against its trusted code signing CAs, checks the package requirements, and decrypts the package with the key of its deployment. A package for another deployment, or one which requires a newer version of Synapse, is refused before it is stored. Files uploaded before a package is refused stay in the Axon. The Axon stores files by their SHA256, and only a package which names a file uses it.

By default, the tool connects to `cell:///vertex/storage`, so it runs inside the Cortex container and acts as the admin of the Cortex:

`python -m synapse.tools.storm.pkg.load synapse-virustotal-3_2.0.0.zip`

`--url` may instead give a telepath URL of a Cortex, or an `https://` URL for the Cortex HTTP API (see [Pushing with the HTTP API](syn_tools_storm_pkg_gen.md#pushing-with-the-http-api)). The user needs the same permissions `storm.pkg.gen --push` needs: `pkg.add` to add the package, and `axon.has` and `axon.upload` to upload its files.

`python -m synapse.tools.storm.pkg.load --url https://<apikey>@synapse.example.com:4443 synapse-virustotal-3_2.0.0.zip`

## Syntax

`storm.pkg.load` is executed using `python -m synapse.tools.storm.pkg.load`. The command usage is as follows:

```text
python -m synapse.tools.storm.pkg.load -h
usage: synapse.tools.storm.pkg.load [-h] [--url <url>]
                                    [--https-proxy HTTPS_PROXY]
                                    [--https-ca-dir HTTPS_CA_DIR]
                                    [--https-noverify]
                                    <zip>

Load a power-up zip file saved by synapse.tools.storm.pkg.pull into a Cortex.

Run on the air-gapped side, by default inside the Cortex container. The tool prints the
size and SHA256 of the zip file, which must match those recorded when the zip file was
saved, and the package name, version, and number of files. It checks the zip file holds
only the package definition and the files it declares, uploads the files into the Axon
of the Cortex, and adds the package. The Cortex checks the package signature, its
requirements, and that the package was encrypted for its deployment key.

positional arguments:
  <zip>                 The path of the zip file to load.

options:
  -h, --help            show this help message and exit
  --url <url>           A telepath URL of a Cortex, or an https:// URL for the
                        Cortex HTTP API. Defaults to cell:///vertex/storage.
  --https-proxy HTTPS_PROXY
                        An aiohttp-socks compatible proxy URL to use for
                        https:// URLs.
  --https-ca-dir HTTPS_CA_DIR
                        A directory of CAs which are added to the TLS CA chain
                        for https:// URLs.
  --https-noverify      Ignore SSL certificate validation errors for https://
                        URLs.

```
