<a id="syn-tools-aha_revoke"></a>

# aha.revoke

The Synapse `aha.revoke` tool can be used to revoke a TLS certificate issued by AHA, or to list the revoked
certificates. A certificate is identified by the hex SHA256 hash of its DER bytes, which can be given directly or
computed from a PEM or DER certificate file with `--cert`. AHA sends each revocation to the services registered
with it, and those services refuse Telepath links which use the revoked certificate. Revocation is permanent.

The tool must be run as an admin user.

## Syntax

`aha.revoke` is executed using `python -m synapse.tools.aha.revoke`. The command usage is as follows:

```text
python -m synapse.tools.aha.revoke -h
usage: synapse.tools.aha.revoke [-h] [--url URL] [--reason REASON]
                                (--cert CERT | --list | certhash)

Revoke a TLS certificate issued by AHA, or list the revoked certificates.

A certificate is identified by the hex SHA256 hash of its DER bytes. Give the
hash directly or use --cert to compute it from a PEM or DER certificate file.
AHA sends each revocation to the services registered with it, and those
services refuse Telepath links which use the revoked certificate. Revocation
is permanent.

Examples:

    # revoke a certificate by its SHA256 hash from within the AHA container
    python -m synapse.tools.aha.revoke --reason "key compromise" <certhash>

    # revoke the certificate in a file
    python -m synapse.tools.aha.revoke --cert /path/to/visi@loop.vertex.link.crt

    # list the revoked certificates
    python -m synapse.tools.aha.revoke --list

positional arguments:
  certhash         The hex SHA256 hash of the DER bytes of the certificate to
                   revoke.

options:
  -h, --help       show this help message and exit
  --url URL        The telepath URL to connect to the AHA service.
  --reason REASON  The reason the certificate is being revoked, at most 1024
                   characters.
  --cert CERT      The path to a PEM or DER certificate file to revoke.
  --list           List the revoked certificates.

```
