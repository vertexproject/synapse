<a id="syn-tools-aha_revoke"></a>


# aha.revoke

The Synapse `aha.revoke` tool can be used to revoke a TLS certificate issued by AHA, or to list the revoked
certificates. A certificate is identified by the hex SHA256 hash of its DER bytes, which can be given directly or
computed from a PEM or DER certificate file with `--cert`. AHA sends each revocation to the services registered
with it, and those services refuse Telepath links which use the revoked certificate. Revocation is permanent.

The tool must be run as an admin user.

## Syntax

`aha.revoke` is executed using `python -m synapse.tools.aha.revoke`. The command usage is as follows:

```mdshell
python -m synapse.tools.aha.revoke -h
```
