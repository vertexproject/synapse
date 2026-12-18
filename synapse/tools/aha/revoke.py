import cryptography.x509 as c_x509
import cryptography.hazmat.primitives.hashes as c_hashes

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.telepath as s_telepath

import synapse.lib.cmd as s_cmd
import synapse.lib.time as s_time
import synapse.lib.output as s_output

descr = '''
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
'''

def getCertHash(path):
    '''
    Return the hex SHA256 hash of the DER bytes of a PEM or DER certificate file.
    '''
    try:
        with open(path, 'rb') as fd:
            byts = fd.read()
    except OSError as e:
        raise s_exc.BadArg(mesg=f'Unable to read certificate file {path}: {e.strerror}', path=path) from None

    try:
        if byts.lstrip().startswith(b'-----BEGIN'):
            cert = c_x509.load_pem_x509_certificate(byts)
        else:
            cert = c_x509.load_der_x509_certificate(byts)
    except ValueError:
        raise s_exc.BadArg(mesg=f'Invalid certificate file {path}.', path=path) from None

    return s_common.ehex(cert.fingerprint(c_hashes.SHA256()))

async def main(argv, outp=s_output.stdout):

    pars = s_cmd.Parser(prog='synapse.tools.aha.revoke', outp=outp, description=descr)

    pars.add_argument('--url', default='cell:///vertex/storage', help='The telepath URL to connect to the AHA service.')
    pars.add_argument('--reason', default=None, help='The reason the certificate is being revoked, at most 1024 characters.')

    group = pars.add_mutually_exclusive_group(required=True)
    group.add_argument('certhash', nargs='?', help='The hex SHA256 hash of the DER bytes of the certificate to revoke.')
    group.add_argument('--cert', default=None, help='The path to a PEM or DER certificate file to revoke.')
    group.add_argument('--list', default=False, action='store_true', help='List the revoked certificates.')

    opts = pars.parse_args(argv)

    certhash = None
    if not opts.list:

        if opts.cert is not None:
            certhash = getCertHash(opts.cert)
        else:
            certhash = opts.certhash.strip().lower()

    async with s_telepath.withTeleEnv():

        async with await s_telepath.openurl(opts.url) as aha:

            if opts.list:

                count = 0
                async for info in aha.getRevokedCerts():
                    count += 1
                    outp.printf(f"{info['certhash']} {s_time.repr(info['time'])} user={info['user']} reason={info['reason']}")

                if count == 0:
                    outp.printf('No revoked certificates.')

                return 0

            info = await aha.revokeAhaCert(certhash, reason=opts.reason)
            if info is None:
                outp.printf(f'Certificate already revoked: {certhash}')
                return 0

            outp.printf(f'Revoked certificate: {certhash}')
            return 0

if __name__ == '__main__':  # pragma: no cover
    s_cmd.exitmain(main)
