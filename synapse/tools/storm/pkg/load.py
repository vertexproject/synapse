import zlib
import hashlib
import zipfile

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.telepath as s_telepath

import synapse.lib.cmd as s_cmd
import synapse.lib.json as s_json
import synapse.lib._http as s_http
import synapse.lib.const as s_const
import synapse.lib.output as s_output

import synapse.tools.storm.pkg._utils as s_utils

def reqPkgZipLayout(zipf):
    '''
    Get the package definition and files of a package zip file, requiring the layout pull writes.

    Notes:
        The members are read from the central directory, by each name as stored rather than
        as zipfile truncates it at a NUL. Nothing is extracted.

    Args:
        zipf (zipfile.ZipFile): The package zip file.

    Returns:
        (dict, list): The package definition, and a (path, sha256, zipfile.ZipInfo) tuple for each file it declares.

    Raises:
        synapse.exc.BadArg: If the zip file has a member other than the package definition and the files it
                            declares, or a member name more than once.
        synapse.exc.BadPkgDef: If the package definition is missing, repeated or malformed, or a file it declares
                               is not in the zip file.
    '''
    infos = zipf.infolist()

    # counted before it is read, since only one of several would be
    count = [info.orig_filename for info in infos].count(s_utils.PKGDEF_NAME)
    if count != 1:
        mesg = f'The zip file must contain one {s_utils.PKGDEF_NAME}, found {count}.'
        raise s_exc.BadPkgDef(mesg=mesg)

    names = set()
    members = {}
    pkginfo = None

    for info in infos:

        name = info.orig_filename

        # zip allows a repeated name, and only one of them would be read
        if name in names:
            raise s_exc.BadArg(mesg=f'The zip file contains more than one member named {name!r}.', name=name)

        names.add(name)

        if name == s_utils.PKGDEF_NAME:
            pkginfo = info
            continue

        if info.is_dir() or not name.startswith(s_utils.FILES_PREFIX):
            raise s_exc.BadArg(mesg=f'The zip file contains an unexpected member: {name!r}', name=name)

        path = s_utils.reqPkgFilePath(name[len(s_utils.FILES_PREFIX):])
        members[path] = info

    try:
        pkgdef = s_json.loads(zipf.read(pkginfo))
    except s_exc.BadJsonText:
        raise s_exc.BadPkgDef(mesg=f'The {s_utils.PKGDEF_NAME} in the zip file is not valid JSON.') from None

    if not isinstance(pkgdef, dict):
        raise s_exc.BadPkgDef(mesg=f'The {s_utils.PKGDEF_NAME} in the zip file is not a JSON object.')

    files = s_utils.reqPkgFiles(pkgdef)

    for path in members:

        if path not in files:
            mesg = f'The zip file member {s_utils.FILES_PREFIX}{path} is not a file the package declares.'
            raise s_exc.BadArg(mesg=mesg, path=path)

    retn = []
    for (path, sha256) in files.items():

        info = members.get(path)
        if info is None:
            mesg = f'The package file {path} is not in the zip file.'
            raise s_exc.BadPkgDef(mesg=mesg, path=path)

        retn.append((path, sha256, info))

    return pkgdef, retn

async def pushPkgZip(outp, core, zipf, pkgdef, files):
    '''
    Upload the files from a package zip file into a Cortex Axon, then add the package to the Cortex.
    '''
    # the files must be in the Axon before an onload query may read them
    for (path, sha256, info) in files:
        await s_utils.uploadPkgFile(outp, core, path, sha256, lambda: zipf.open(info))

    await core.addStormPkg(pkgdef, verify=True)

async def loadPkg(outp, path, url, cadir=None, proxy=None, verify=True):
    '''
    Load a package zip file saved by synapse.tools.storm.pkg.pull into a Cortex.

    Notes:
        The layout of the zip file is checked before the Cortex is connected to. The Cortex
        checks the package signature, its requirements and its per-deployment encryption.

    Args:
        outp (s_output.OutPut): The output object.
        path (str): The path of the zip file.
        url (str): A telepath URL of a Cortex, or an https:// URL for the Cortex HTTP API.
        cadir (str): A directory of CAs to add to the TLS CA chain for an https:// URL.
        proxy (str): An aiohttp-socks compatible proxy URL for an https:// URL.
        verify (bool): Verify the TLS certificate of an https:// URL.

    Returns:
        dict: The package definition.
    '''
    with s_common.reqfile(path) as fd:

        # the whole file is hashed, to compare with the SHA256 pull printed, then read again as the zip file
        size = 0
        hashy = hashlib.sha256()

        while (byts := fd.read(s_const.mebibyte)):
            size += len(byts)
            hashy.update(byts)

        outp.printf(f'Size: {size} bytes')
        outp.printf(f'SHA256: {hashy.hexdigest()}')

        fd.seek(0)

        try:

            with zipfile.ZipFile(fd) as zipf:

                pkgdef, files = reqPkgZipLayout(zipf)

                name = pkgdef.get('name')
                vers = pkgdef.get('version')
                noun = 'file' if len(files) == 1 else 'files'

                outp.printf(f'Package: {name} {vers} ({len(files)} {noun})')

                if s_http.isHttpsUrl(url):

                    async with await s_http.openurl(url, cadir=cadir, proxy=proxy, verify=verify) as core:
                        await pushPkgZip(outp, core, zipf, pkgdef, files)

                else:

                    async with s_telepath.withTeleEnv():

                        async with await s_telepath.openurl(url) as core:
                            await pushPkgZip(outp, core, zipf, pkgdef, files)

        # zlib raises for a member whose compressed data is corrupt
        except (zipfile.BadZipFile, zlib.error) as e:
            raise s_exc.BadArg(mesg=f'The zip file is not valid: {e}', path=path) from None

    outp.printf(f'Loaded {name} {vers}.')

    return pkgdef

desc = '''
Load a power-up zip file saved by synapse.tools.storm.pkg.pull into a Cortex.

Run on the air-gapped side, by default inside the Cortex container. The tool prints the
size and SHA256 of the zip file, which must match those recorded when the zip file was
saved, and the package name, version, and number of files. It checks the zip file holds
only the package definition and the files it declares, uploads the files into the Axon
of the Cortex, and adds the package. The Cortex checks the package signature, its
requirements, and that the package was encrypted for its deployment key.
'''

async def main(argv, outp=s_output.stdout):

    pars = s_cmd.Parser(prog='synapse.tools.storm.pkg.load', outp=outp, description=desc)
    pars.add_argument('--url', metavar='<url>', default='cell:///vertex/storage',
                      help='A telepath URL of a Cortex, or an https:// URL for the Cortex HTTP API. '
                           'Defaults to cell:///vertex/storage.')
    s_http.addHttpsArgs(pars)
    pars.add_argument('path', metavar='<zip>', help='The path of the zip file to load.')

    opts = pars.parse_args(argv)

    with s_cmd.wrapSynErr():

        if not s_http.isHttpsUrl(opts.url):
            s_http.reqTeleOpts(opts)

        await loadPkg(outp, opts.path, url=opts.url, cadir=opts.https_ca_dir, proxy=opts.https_proxy,
                      verify=not opts.https_noverify)

    return 0

if __name__ == '__main__':  # pragma: no cover
    s_cmd.exitmain(main)
