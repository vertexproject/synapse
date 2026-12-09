import os
import stat
import asyncio
import hashlib
import zipfile
import unittest.mock as mock

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.json as s_json
import synapse.lib._http as s_http
import synapse.lib.httpapi as s_httpapi
import synapse.lib.version as s_version
import synapse.lib.httpclient as s_httpclient

import synapse.tests.utils as s_t_utils
import synapse.tests.test_lib_stormlib_vertex as s_t_vertex

import synapse.tools.storm.pkg.pull as s_pull

class HubStall(s_httpapi.Handler):
    '''
    A Vertex Hub package route which accepts a request and does not answer it until the stall event is set.
    '''
    async def get(self, iden, name, version):
        await self.cell._vtxtest['stall'].wait()

class PullTest(s_t_utils.SynTest):

    def _initTlsDirs(self, dirn):
        '''
        Install the static localhost TLS certificate for a test Cell, returning its dir and a CA dir which trusts it.
        '''
        celldir = s_common.gendir(dirn, 'cell')
        cadir = s_common.gendir(dirn, 'cas')

        files = (
            ((celldir, 'sslcert.pem'), ('hosts', 'localhost.crt.tinfoil')),
            ((celldir, 'sslkey.pem'), ('hosts', 'localhost.key.tinfoil')),
            ((cadir, 'ca.crt'), ('cas', 'ca.crt.tinfoil')),
        )

        for (dstpath, srcpath) in files:
            with open(s_common.genpath(*dstpath), 'wb') as fd:
                fd.write(self._decTinFoilFile('certdir', *srcpath))

        return celldir, cadir

    async def _pull(self, *argv):
        '''
        Run the pull tool, returning its exit code and output.
        '''
        outp = self.getTestOutp()
        return await s_pull.main(argv, outp=outp), outp

    def _checkPkgZip(self, outp, path, pkgdef, filebytes):
        '''
        Check a saved package zip file against the tool output and the package it was saved from.
        '''
        # read back here only, to show the printed SHA256 covers the bytes on disk
        with open(path, 'rb') as fd:
            byts = fd.read()

        sha256 = hashlib.sha256(byts).hexdigest()

        outp.expect(f'Size: {len(byts)} bytes')
        outp.expect(f'SHA256: {sha256}')

        with zipfile.ZipFile(path) as zipf:

            names = ['pkgdef.json'] + [f'files/{name}' for name in filebytes]
            self.eq(names, zipf.namelist())

            # the archive was written sequentially, so each member has a data descriptor
            for info in zipf.infolist():
                self.eq(zipfile.ZIP_DEFLATED, info.compress_type)
                self.true(info.flag_bits & 0x08)

            self.eq(pkgdef, s_json.loads(zipf.read('pkgdef.json')))

            for (name, valu) in filebytes.items():
                self.eq(valu, zipf.read(f'files/{name}'))

    async def test_tools_storm_pkg_pull(self):

        with self.getTestDir() as dirn:

            celldir, cadir = self._initTlsDirs(dirn)

            outdir = s_common.gendir(dirn, 'out')
            baddir = s_common.gendir(dirn, 'bad')

            async with self.getTestCore(dirn=celldir) as core:

                addr, port = await core.addHttpsPort(0, host='127.0.0.1')
                core.addHttpApi(r'/api/v3/hub/deployments/([0-9a-f]{32})/packages/([^/]+)/([^/]+)',
                                s_t_vertex.HubPkgdef, {'cell': core})
                core.addHttpApi(r'/api/v3/hub/deployments/([0-9a-f]{32})/packages/([^/]+)/([^/]+)/files/([0-9a-f]{64})',
                                s_t_vertex.HubFile, {'cell': core})
                core.addHttpApi(r'/stall/api/v3/hub/deployments/([0-9a-f]{32})/packages/([^/]+)/([^/]+)',
                                HubStall, {'cell': core})

                foobyts = b'package file foo'
                # spans more than one download chunk
                barbyts = os.urandom(s_http.CHUNK_SIZE * 2 + 1000)

                foosha256 = hashlib.sha256(foobyts).hexdigest()
                barsha256 = hashlib.sha256(barbyts).hexdigest()

                core._vtxtest = {'filebytes': {foosha256: foobyts, barsha256: barbyts}}

                iden = s_common.guid()
                url = f'https://localhost:{port}'

                okargs = ('--url', url, '--https-ca-dir', cadir, '--out', outdir)
                badargs = ('--url', url, '--https-ca-dir', cadir, '--out', baddir)

                # latest saves whichever version the hub resolves it to, and fetches the
                # files by that version
                pkgdef = {'name': 'testpkg', 'version': '1.1.0',
                          'files': {'foo.dat': {'sha256': foosha256}, 'dir/bar.dat': {'sha256': barsha256}}}
                core._vtxtest['pkgdef'] = pkgdef

                ret, outp = await self._pull(*okargs, iden, 'testpkg')
                self.eq(0, ret)
                self.eq('latest', core._vtxtest['pkgdef:version'])
                self.eq('1.1.0', core._vtxtest['file:version'])
                self.eq([foosha256, barsha256], core._vtxtest['fileurls'])

                path = os.path.join(outdir, 'testpkg-1.1.0.zip')
                outp.expect(f'Saved testpkg 1.1.0 (2 files) to {path}')
                self._checkPkgZip(outp, path, pkgdef, {'foo.dat': foobyts, 'dir/bar.dat': barbyts})
                self.eq(['testpkg-1.1.0.zip'], os.listdir(outdir))

                # the deployment iden is not printed
                self.notin(iden, str(outp))

                useragent = s_httpclient.getUserAgent(s_http.USER_AGENT_PROD, s_version.version)
                for name in ('pkgdef:headers', 'file:headers'):
                    headers = core._vtxtest[name]
                    self.eq(s_version.version, headers.get('X-Synapse-Version'))
                    self.eq(useragent, headers.get('User-Agent'))

                # a requested version is fetched by that version
                pkgdef = {'name': 'testpkg', 'version': '1.0.0', 'files': {'foo.dat': {'sha256': foosha256}}}
                core._vtxtest['pkgdef'] = pkgdef

                ret, outp = await self._pull(*okargs, '--version', '1.0.0', iden, 'testpkg')
                self.eq(0, ret)
                self.eq('1.0.0', core._vtxtest['pkgdef:version'])
                self.eq('1.0.0', core._vtxtest['file:version'])

                path = os.path.join(outdir, 'testpkg-1.0.0.zip')
                outp.expect(f'Saved testpkg 1.0.0 (1 file) to {path}')
                self._checkPkgZip(outp, path, pkgdef, {'foo.dat': foobyts})

                # the ! of a version epoch and the + of build metadata are written as _ in the
                # file name, and the version is otherwise kept as is
                versions = (
                    ('3!2.0.0', 'testpkg-3_2.0.0.zip'),
                    ('1.2.3+build.5', 'testpkg-1.2.3_build.5.zip'),
                    ('3!1.0.0+local.1', 'testpkg-3_1.0.0_local.1.zip'),
                )

                for (vers, filename) in versions:

                    pkgdef = {'name': 'testpkg', 'version': vers, 'files': {'foo.dat': {'sha256': foosha256}}}
                    core._vtxtest['pkgdef'] = pkgdef

                    ret, outp = await self._pull(*okargs, '--version', vers, iden, 'testpkg')
                    self.eq(0, ret)
                    self.eq(vers, core._vtxtest['pkgdef:version'])
                    self.eq(vers, core._vtxtest['file:version'])

                    path = os.path.join(outdir, filename)
                    outp.expect(f'Saved testpkg {vers} (1 file) to {path}')
                    self._checkPkgZip(outp, path, pkgdef, {'foo.dat': foobyts})

                # a file path may contain a colon
                pkgdef = {'name': 'testpkg', 'version': '1.0.0', 'files': {'a:b.txt': {'sha256': foosha256}}}
                core._vtxtest['pkgdef'] = pkgdef

                ret, outp = await self._pull(*okargs, '--version', '1.0.0', iden, 'testpkg')
                self.eq(0, ret)

                path = os.path.join(outdir, 'testpkg-1.0.0.zip')
                outp.expect(f'Saved testpkg 1.0.0 (1 file) to {path}')
                self._checkPkgZip(outp, path, pkgdef, {'a:b.txt': foobyts})

                # the default output directory is the current directory
                pkgdef = {'name': 'testpkg', 'version': '1.0.0', 'files': {'foo.dat': {'sha256': foosha256}}}
                core._vtxtest['pkgdef'] = pkgdef

                with self.getTestDir(chdir=True) as cwd:

                    ret, outp = await self._pull('--url', url, '--https-ca-dir', cadir, iden, 'testpkg')
                    self.eq(0, ret)
                    self.eq(['testpkg-1.0.0.zip'], os.listdir(cwd))

                    path = os.path.join(os.getcwd(), 'testpkg-1.0.0.zip')
                    outp.expect(f'Saved testpkg 1.0.0 (1 file) to {path}')
                    self._checkPkgZip(outp, path, pkgdef, {'foo.dat': foobyts})

                # the zip file has the mode of a new file under the umask
                path = os.path.join(outdir, 'testpkg-1.0.0.zip')

                for umask in (0o022, 0o007):

                    oldmask = os.umask(umask)

                    try:
                        ret, outp = await self._pull(*okargs, '--version', '1.0.0', iden, 'testpkg')

                    finally:
                        os.umask(oldmask)

                    self.eq(0, ret)
                    self.eq(0o666 & ~umask, stat.S_IMODE(os.stat(path).st_mode))

                # a package with no files, through each kind of proxy
                pkgdef = {'name': 'testpkg', 'version': '1.0.0'}
                core._vtxtest['pkgdef'] = pkgdef

                for ctor in s_t_utils.PROXIES:

                    async with await ctor.anit() as proxy:

                        ret, outp = await self._pull('--url', f'https://127.0.0.1:{port}', '--https-noverify',
                                                     '--https-proxy', proxy.url, '--out', outdir, iden, 'testpkg')
                        self.eq(0, ret)
                        self.eq([('127.0.0.1', port)], proxy.connects)

                    path = os.path.join(outdir, 'testpkg-1.0.0.zip')
                    outp.expect(f'Saved testpkg 1.0.0 (0 files) to {path}')
                    self._checkPkgZip(outp, path, pkgdef, {})

                # the Vertex Hub certificate is verified
                with self.raises(s_exc.SynErr) as cm:
                    await self._pull('--url', url, '--out', baddir, iden, 'testpkg')

                mesg = cm.exception.get('mesg')
                self.isin('ClientConnectorCertificateError: Cannot connect to host localhost:', mesg)
                self.isin('CERTIFICATE_VERIFY_FAILED', mesg)

                # a Vertex Hub which accepts a connection but never answers, so the TLS handshake stalls
                async def onconn(reader, writer):
                    await reader.read()
                    writer.close()

                server = await asyncio.start_server(onconn, '127.0.0.1', 0)
                stallport = server.sockets[0].getsockname()[1]

                async with server:

                    with mock.patch.object(s_pull, 'SOCK_CONNECT_TIMEOUT', 0.2):
                        with self.raises(s_exc.SynErr) as cm:
                            await self._pull('--url', f'https://127.0.0.1:{stallport}', '--https-noverify',
                                             '--out', baddir, iden, 'testpkg')

                    server.close_clients()

                mesg = f'ConnectionTimeoutError: Connection timeout to host https://127.0.0.1:{stallport}/'
                self.isin(mesg, cm.exception.get('mesg'))

                # ...and one which answers no request once connected
                core._vtxtest['stall'] = asyncio.Event()

                with mock.patch.object(s_pull, 'SOCK_READ_TIMEOUT', 0.2):
                    with self.raises(s_exc.SynErr) as cm:
                        await self._pull('--url', f'{url}/stall', '--https-ca-dir', cadir, '--out', baddir,
                                         iden, 'testpkg')

                core._vtxtest['stall'].set()

                self.isin('SocketTimeoutError: Timeout on reading data from socket', cm.exception.get('mesg'))

                # nothing listens on the port of the closed server
                with self.raises(s_exc.SynErr) as cm:
                    await self._pull('--url', f'https://127.0.0.1:{stallport}', '--https-noverify',
                                     '--out', baddir, iden, 'testpkg')

                self.isin(f'ClientConnectorError: Cannot connect to host 127.0.0.1:{stallport}', cm.exception.get('mesg'))

                # no other attempt below leaves a zip file, or its temporary file, behind
                core._vtxtest['fileurls'] = []
                core._vtxtest['pkgdef'] = {'name': 'testpkg', 'version': '1.0.0',
                                           'files': {'foo.dat': {'sha256': foosha256}}}

                # the hub must return the package which was requested
                core._vtxtest['pkgdef']['name'] = 'otherpkg'

                with self.raises(s_exc.BadPkgDef) as cm:
                    await self._pull(*badargs, iden, 'testpkg')

                mesg = 'Vertex Hub returned package otherpkg@1.0.0 for requested testpkg@latest.'
                self.eq(mesg, cm.exception.get('mesg'))

                core._vtxtest['pkgdef']['name'] = 'testpkg'

                with self.raises(s_exc.BadPkgDef) as cm:
                    await self._pull(*badargs, '--version', '1.1.0', iden, 'testpkg')

                mesg = 'Vertex Hub returned package testpkg@1.0.0 for requested testpkg@1.1.0.'
                self.eq(mesg, cm.exception.get('mesg'))

                core._vtxtest['pkgdef'] = 'newp'

                with self.raises(s_exc.BadPkgDef) as cm:
                    await self._pull(*badargs, iden, 'testpkg')

                self.eq('Vertex Hub returned an invalid package definition.', cm.exception.get('mesg'))

                self.eq([], core._vtxtest['fileurls'])
                self.eq([], os.listdir(baddir))

                # every file path is checked before any file is downloaded
                badpaths = ('/foo.dat', 'dir\\foo.dat', 'foo\x00.dat', 'dir//foo.dat', 'dir/', '', '.', '..',
                            './foo.dat', 'dir/./foo.dat', '../foo.dat', 'dir/../../foo.dat')

                for badpath in badpaths:

                    files = {'foo.dat': {'sha256': foosha256}, badpath: {'sha256': foosha256}}
                    core._vtxtest['pkgdef'] = {'name': 'testpkg', 'version': '1.0.0', 'files': files}

                    with self.raises(s_exc.BadArg) as cm:
                        await self._pull(*badargs, iden, 'testpkg')

                    self.eq(f'Invalid package file path: {badpath!r}', cm.exception.get('mesg'))

                badfiles = (
                    (['foo.dat'], 'The package files section must be a dictionary.'),
                    ({'foo.dat': foosha256}, 'Package file foo.dat does not declare a valid SHA256.'),
                    ({'foo.dat': {}}, 'Package file foo.dat does not declare a valid SHA256.'),
                    ({'foo.dat': {'sha256': 'newp'}}, 'Package file foo.dat does not declare a valid SHA256.'),
                    ({'foo.dat': {'sha256': foosha256.upper()}}, 'Package file foo.dat does not declare a valid SHA256.'),
                    ({'foo.dat': {'sha256': f'{foosha256}\n'}}, 'Package file foo.dat does not declare a valid SHA256.'),
                )

                for (files, mesg) in badfiles:

                    core._vtxtest['pkgdef'] = {'name': 'testpkg', 'version': '1.0.0', 'files': files}

                    with self.raises(s_exc.BadPkgDef) as cm:
                        await self._pull(*badargs, iden, 'testpkg')

                    self.eq(mesg, cm.exception.get('mesg'))

                self.eq([], core._vtxtest['fileurls'])
                self.eq([], os.listdir(baddir))

                # a name or version which is not safe as a file name is refused, so a
                # latest response cannot steer the path
                badnames = (
                    ('testpkg', '1.0.0/../../foo'),
                    ('testpkg', '1.0 0'),
                    ('testpkg', '1.0.0:build'),
                    ('testpkg', '1.0.0\n'),
                    ('testpkg', None),
                    ('testpkg', 100),
                    ('.testpkg', '1.0.0'),
                    ('-testpkg', '1.0.0'),
                    ('test pkg', '1.0.0'),
                )

                for (name, vers) in badnames:

                    files = {'foo.dat': {'sha256': foosha256}}
                    core._vtxtest['pkgdef'] = {'name': name, 'version': vers, 'files': files}

                    with self.raises(s_exc.BadArg) as cm:
                        await self._pull(*badargs, '--', iden, name)

                    mesg = cm.exception.get('mesg')
                    self.true(mesg.startswith(f'Package {name}@{vers} may not be saved as'))
                    self.isin('A package file name may only contain letters, digits', mesg)

                self.eq([], core._vtxtest['fileurls'])
                self.eq([], os.listdir(baddir))

                # a file which does not match its SHA256 fails the pull after the files
                # before it were written into the zip file
                newpsha256 = hashlib.sha256(b'newp').hexdigest()
                core._vtxtest['filebytes'][newpsha256] = foobyts

                files = {'foo.dat': {'sha256': foosha256}, 'newp.dat': {'sha256': newpsha256}}
                core._vtxtest['pkgdef'] = {'name': 'testpkg', 'version': '1.0.0', 'files': files}

                with self.raises(s_exc.BadPkgDef) as cm:
                    await self._pull(*badargs, iden, 'testpkg')

                mesg = f'Package file newp.dat downloaded as {foosha256}, expected {newpsha256}.'
                self.eq(mesg, cm.exception.get('mesg'))
                self.eq([foosha256, newpsha256], core._vtxtest['fileurls'])
                self.eq([], os.listdir(baddir))

                # ...as does a file the hub does not have
                del core._vtxtest['filebytes'][newpsha256]

                with self.raises(s_exc.NoSuchFile) as cm:
                    await self._pull(*badargs, iden, 'testpkg')

                self.eq(f'no file {newpsha256}', cm.exception.get('mesg'))
                self.eq([], os.listdir(baddir))

                # a hub error is raised as the SynErr its code names
                huberrs = (
                    (404, 'NoSuchIden', s_exc.NoSuchIden, f'No deployment with iden {iden}.'),
                    (403, 'NotActive', s_exc.SynErr, f'Deployment {iden} is not active (status: Suspended).'),
                    (403, 'BadArg', s_exc.BadArg,
                     'Storm package testpkg is provided by a deployed service and cannot be installed.'),
                )

                for (status, code, errcls, mesg) in huberrs:

                    core._vtxtest['pkgdef:err'] = (status, code, mesg)

                    with self.raises(errcls) as cm:
                        await self._pull(*badargs, iden, 'testpkg')

                    self.eq(errcls, type(cm.exception))
                    self.eq(mesg, cm.exception.get('mesg'))

                core._vtxtest.pop('pkgdef:err')

                # ...including a response with no REST envelope
                with self.raises(s_exc.SynErr) as cm:
                    await self._pull('--url', f'{url}/newp', '--https-ca-dir', cadir, '--out', baddir,
                                     iden, 'testpkg')

                self.eq(s_exc.SynErr, type(cm.exception))
                self.eq('REST API request failed (HTTP 404).', cm.exception.get('mesg'))

                self.eq([], os.listdir(baddir))

                # arguments are checked before any request
                newpdir = os.path.join(dirn, 'newp')

                with self.raises(s_exc.BadArg) as cm:
                    await self._pull('--url', url, '--out', newpdir, iden, 'testpkg')

                self.eq(f'The output directory does not exist: {newpdir}', cm.exception.get('mesg'))

                outp = self.getTestOutp()
                with self.raises(s_exc.BadArg) as cm:
                    await s_pull.main((*badargs, 'newpnewpnewp', 'testpkg'), outp=outp)

                self.eq('The deployment iden must be 32 lowercase hexadecimal characters.', cm.exception.get('mesg'))
                self.notin('newpnewpnewp', str(cm.exception))
                self.notin('newpnewpnewp', str(outp))

                with self.raises(s_exc.BadArg) as cm:
                    await self._pull('--url', f'http://localhost:{port}', '--out', baddir, iden, 'testpkg')

                mesg = f'The Vertex Hub URL must be an https:// URL: http://localhost:{port}'
                self.eq(mesg, cm.exception.get('mesg'))

                with self.raises(s_exc.BadArg) as cm:
                    await self._pull('--url', url, '--https-ca-dir', newpdir, '--out', baddir, iden, 'testpkg')

                self.eq(f'The TLS CA directory does not exist: {newpdir}', cm.exception.get('mesg'))

                self.eq([], os.listdir(baddir))
