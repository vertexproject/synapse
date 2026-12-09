import os
import hashlib
import zipfile
import tempfile
import urllib.parse

import regex
import aiohttp
import aiohttp_socks

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.cmd as s_cmd
import synapse.lib.json as s_json
import synapse.lib._http as s_http
import synapse.lib.const as s_const
import synapse.lib.output as s_output
import synapse.lib.version as s_version
import synapse.lib.httpclient as s_httpclient

import synapse.tools.storm.pkg._utils as s_utils

# a package file name may not start with . or -, so it is never hidden or read as an option
filenamere = regex.compile('[A-Za-z0-9][A-Za-z0-9._-]*')

# the longest a connection to the Vertex Hub, including its TLS handshake, may take to open
SOCK_CONNECT_TIMEOUT = 30

# the longest a read may wait for the next bytes from the Vertex Hub
SOCK_READ_TIMEOUT = 300

class HashFile:
    '''
    A write only file object which hashes the bytes it writes through to another file.

    Notes:
        It has no tell() or seek(), so zipfile writes an archive to it sequentially, with
        a data descriptor after each member, and the hash covers every byte of the file.
    '''
    def __init__(self, fd):
        self.fd = fd
        self.size = 0
        self.hashy = hashlib.sha256()

    def write(self, byts):
        self.hashy.update(byts)
        self.size += len(byts)
        return self.fd.write(byts)

    def flush(self):
        self.fd.flush()

def getUmask():
    '''
    Get the umask of the process.

    Notes:
        The umask can only be read by setting it, so a restrictive one is set until it is restored.
    '''
    umask = os.umask(0o077)
    os.umask(umask)
    return umask

def getPkgFileName(name, version):
    '''
    Get the name of the zip file a package is saved as.

    Args:
        name (str): The package name.
        version (str): The package version.

    Returns:
        str: The file name, <name>-<version>.zip with the ! of a version epoch and the + of
             build metadata written as _.

    Raises:
        synapse.exc.BadArg: If the file name has a character other than a letter, digit, .,
                            _ or -, or does not start with a letter or digit.
    '''
    # a version has no _, so writing its epoch ! and build metadata + as _ is unambiguous
    filename = f'{name}-{version}.zip'.replace('!', '_').replace('+', '_')

    if not isinstance(version, str) or filenamere.fullmatch(filename) is None:
        mesg = (f'Package {name}@{version} may not be saved as {filename!r}. A package file name may only '
                'contain letters, digits, ".", "_" and "-", and must start with a letter or digit.')
        raise s_exc.BadArg(mesg=mesg, name=name, version=version)

    return filename

def getPkgUrl(baseurl, iden, name, version):
    '''
    Get the Vertex Hub URL of a package version for a deployment.
    '''
    name = urllib.parse.quote(name, safe='')
    version = urllib.parse.quote(version, safe='')
    return f'{baseurl}/api/v3/hub/deployments/{iden}/packages/{name}/{version}'

async def savePkgFile(sess, reqinfo, url, zipf, path, sha256):
    '''
    Stream a package file from the Vertex Hub into a zip file member, checking its SHA256.
    '''
    hashy = hashlib.sha256()

    async with sess.get(url, **reqinfo) as resp:

        # a non-200 response carries the error
        if resp.status != 200:
            await s_http.getRestRetn(resp)

        with zipf.open(f'{s_utils.FILES_PREFIX}{path}', mode='w', force_zip64=True) as fd:

            async for byts in resp.content.iter_chunked(s_http.CHUNK_SIZE):
                hashy.update(byts)
                fd.write(byts)

    if (gotsha256 := hashy.hexdigest()) != sha256:
        mesg = f'Package file {path} downloaded as {gotsha256}, expected {sha256}.'
        raise s_exc.BadPkgDef(mesg=mesg, path=path, sha256=sha256, gotsha256=gotsha256)

async def savePkgZip(sess, reqinfo, url, pkgdef, files, outdir, filename):
    '''
    Save a package definition and the files it declares from the Vertex Hub as a zip file.

    Notes:
        The zip file is written to a temporary file in the output directory, which is only
        renamed into place once complete, and is removed on any failure. The SHA256 of the
        zip file and of each package file is computed from the bytes as they are written.

    Args:
        sess (aiohttp.ClientSession): The client session.
        reqinfo (dict): The keyword arguments for every request.
        url (str): The Vertex Hub URL of the package version.
        pkgdef (dict): The Storm package definition.
        files (dict): Maps each package file's path to its SHA256.
        outdir (str): The directory to save the zip file in.
        filename (str): The name of the zip file.

    Returns:
        (str, int, str): The path, size, and SHA256 of the zip file.
    '''
    path = os.path.join(outdir, filename)

    fd, tmppath = tempfile.mkstemp(dir=outdir, prefix='.', suffix='.tmp')

    try:

        with os.fdopen(fd, 'wb') as fobj:

            hashfd = HashFile(fobj)

            with zipfile.ZipFile(hashfd, mode='w', compression=zipfile.ZIP_DEFLATED) as zipf:

                zipf.writestr(s_utils.PKGDEF_NAME, s_json.dumps(pkgdef))

                for (filepath, sha256) in files.items():
                    await savePkgFile(sess, reqinfo, f'{url}/files/{sha256}', zipf, filepath, sha256)

        # mkstemp creates the file readable only by its owner, so give it the mode of a new file
        os.chmod(tmppath, 0o666 & ~getUmask())
        os.replace(tmppath, path)

    except BaseException:
        os.unlink(tmppath)
        raise

    return path, hashfd.size, hashfd.hashy.hexdigest()

async def pullPkg(outp, iden, name, version=None, url=s_const.VERTEX_HUB_URL, outdir='.', cadir=None,
                  proxy=None, verify=True):
    '''
    Save a Vertex Hub package for a deployment, and the files it declares, as a zip file.

    Args:
        outp (s_output.OutPut): The output object.
        iden (str): The Vertex Hub deployment iden.
        name (str): The package name.
        version (str): The package version, or None for the latest version.
        url (str): The https:// base URL of the Vertex Hub.
        outdir (str): An existing directory to save the zip file in.
        cadir (str): A directory of CAs to add to the TLS CA chain.
        proxy (str): An aiohttp-socks compatible proxy URL.
        verify (bool): Verify the TLS certificate of the Vertex Hub.

    Returns:
        str: The path of the zip file.
    '''
    if not os.path.isdir(outdir):
        mesg = f'The output directory does not exist: {outdir}'
        raise s_exc.BadArg(mesg=mesg, path=outdir)

    if not s_common.isguid(iden):
        raise s_exc.BadArg(mesg='The deployment iden must be 32 lowercase hexadecimal characters.')

    if not s_http.isHttpsUrl(url):
        raise s_exc.BadArg(mesg=f'The Vertex Hub URL must be an https:// URL: {url}', url=url)

    baseurl = url.rstrip('/')

    reqinfo = {'ssl': s_http.getSslCtx(cadir=cadir, verify=verify)}

    connector = None
    if proxy is not None:
        connector = aiohttp_socks.ProxyConnector.from_url(proxy)

    # a large package file may take longer than any total timeout, so only a stalled connection times out
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=SOCK_CONNECT_TIMEOUT, sock_read=SOCK_READ_TIMEOUT)

    headers = {
        'User-Agent': s_httpclient.getUserAgent(s_http.USER_AGENT_PROD, s_version.version),
        'X-Synapse-Version': s_version.version,
    }

    async with aiohttp.ClientSession(connector=connector, timeout=timeout, headers=headers) as sess:

        reqvers = 'latest' if version is None else version

        async with sess.get(getPkgUrl(baseurl, iden, name, reqvers), **reqinfo) as resp:
            pkgdef = await s_http.getRestRetn(resp)

        if not isinstance(pkgdef, dict):
            raise s_exc.BadPkgDef(mesg='Vertex Hub returned an invalid package definition.')

        # check the returned package is the one requested
        gotname = pkgdef.get('name')
        gotvers = pkgdef.get('version')
        if gotname != name or (version is not None and gotvers != version):
            mesg = f'Vertex Hub returned package {gotname}@{gotvers} for requested {name}@{reqvers}.'
            raise s_exc.BadPkgDef(mesg=mesg, name=name, version=version, gotname=gotname, gotversion=gotvers)

        files = s_utils.reqPkgFiles(pkgdef)
        filename = getPkgFileName(gotname, gotvers)

        # fetch the files by the returned version, so they match the pkgdef if a newer
        # version is published during the pull
        verurl = getPkgUrl(baseurl, iden, gotname, gotvers)

        path, size, sha256 = await savePkgZip(sess, reqinfo, verurl, pkgdef, files, outdir, filename)

    path = os.path.abspath(path)
    noun = 'file' if len(files) == 1 else 'files'

    outp.printf(f'Saved {gotname} {gotvers} ({len(files)} {noun}) to {path}')
    outp.printf(f'Size: {size} bytes')
    outp.printf(f'SHA256: {sha256}')

    return path

desc = '''
Save a Vertex Hub power-up for a deployment as a zip file.

Run on a machine which can reach the Vertex Hub, given the iden of the deployment and
the name of the power-up, to save its Storm package and every file the package declares
for transfer to an air-gapped Cortex, where synapse.tools.storm.pkg.load loads it.
Nothing is decrypted.

The zip file is named <package>-<version>.zip, with the ! of a version epoch and the +
of build metadata written as _. Record the package name, version, and SHA256 printed for
the zip file with the transfer, and confirm them before loading the package.
'''

async def main(argv, outp=s_output.stdout):

    pars = s_cmd.Parser(prog='synapse.tools.storm.pkg.pull', outp=outp, description=desc)
    pars.add_argument('--url', metavar='<url>', default=s_const.VERTEX_HUB_URL,
                      help=f'The base URL of the Vertex Hub. Defaults to {s_const.VERTEX_HUB_URL}.')
    pars.add_argument('--version', metavar='<version>',
                      help='The package version to save. Defaults to the latest version.')
    pars.add_argument('--out', metavar='<dir>', default='.',
                      help='An existing directory to save the zip file in. Defaults to the current directory.')
    s_http.addHttpsArgs(pars)
    pars.add_argument('iden', metavar='<deployment iden>', help='The iden of the Vertex Hub deployment.')
    pars.add_argument('name', metavar='<package>', help='The name of the package to save.')

    opts = pars.parse_args(argv)

    with s_cmd.wrapSynErr():
        await pullPkg(outp, opts.iden, opts.name, version=opts.version, url=opts.url, outdir=opts.out,
                      cadir=opts.https_ca_dir, proxy=opts.https_proxy, verify=not opts.https_noverify)

    return 0

if __name__ == '__main__':  # pragma: no cover
    s_cmd.exitmain(main)
