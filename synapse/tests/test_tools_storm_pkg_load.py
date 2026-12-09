import os
import struct
import hashlib
import zipfile
import warnings

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.json as s_json
import synapse.lib.crypto.rsa as s_rsa

import synapse.tests.utils as s_t_utils
import synapse.tests.test_lib_stormlib_vertex as s_t_vertex

import synapse.tools.storm.pkg.gen as s_gen
import synapse.tools.storm.pkg.load as s_load
import synapse.tools.storm.pkg.pull as s_pull
import synapse.tools.storm.pkg._utils as s_utils

class LoadTest(s_t_utils.SynTest):

    async def _load(self, *argv):
        '''
        Run the load tool, returning its exit code and output.
        '''
        outp = self.getTestOutp()
        return await s_load.main(argv, outp=outp), outp

    def _writeZip(self, path, members):
        '''
        Write a zip file holding each (name, bytes) member in order, with its name kept as given.
        '''
        with zipfile.ZipFile(path, mode='w', compression=zipfile.ZIP_DEFLATED) as zipf:

            for (name, byts) in members:

                # ZipInfo truncates a name at a NUL, so it is set again once built
                info = zipfile.ZipInfo(name)
                info.filename = name
                info.compress_type = zipfile.ZIP_DEFLATED

                # zipfile warns about a repeated name
                with warnings.catch_warnings(action='ignore'):
                    zipf.writestr(info, byts)

        return path

    def _writePkgZip(self, path, pkgdef, filebytes):
        '''
        Write a package zip file with the layout pull saves.
        '''
        members = [('pkgdef.json', s_json.dumps(pkgdef))]
        members.extend((f'files/{name}', byts) for (name, byts) in filebytes.items())
        return self._writeZip(path, members)

    def _getMemberData(self, path, name):
        '''
        Get the offset and size of the compressed data of a zip file member.
        '''
        with zipfile.ZipFile(path) as zipf:
            info = zipf.getinfo(name)

        # the data follows the local header, whose name and extra field lengths may differ from the central directory
        with open(path, 'rb') as fd:
            fd.seek(info.header_offset + 26)
            namelen, extralen = struct.unpack('<HH', fd.read(4))

        return info.header_offset + 30 + namelen + extralen, info.compress_size

    def _corruptMember(self, path, name):
        '''
        Corrupt the compressed data of a zip file member, by starting it with an invalid deflate block type.
        '''
        offs = self._getMemberData(path, name)[0]

        with open(path, 'r+b') as fd:
            fd.seek(offs)
            fd.write(b'\xff')

    def _buildPkg(self, dirn, pubkey, filebytes, **pkginfo):
        '''
        Build a test package encrypted for a deployment key, the way the Vertex Hub does.
        '''
        protofiles = {
            'storm/modules/loadpkg.mod.storm': b'function foo() { return((42)) }',
            'storm/commands/loadpkgcmd.storm': b'$lib.print("loadpkgcmd ran")',
        }
        protofiles.update({f'files/{name}': byts for (name, byts) in filebytes.items()})

        for (name, byts) in protofiles.items():

            with s_common.genfile(dirn, *name.split('/')) as fd:
                fd.truncate(0)
                fd.write(byts)

        protodef = {
            'name': 'loadpkg',
            'version': '1.0.0',
            'modules': [{'name': 'loadpkg.mod'}],
            'commands': [{'name': 'loadpkgcmd'}],
            **pkginfo,
        }

        protopath = s_common.genpath(dirn, 'loadpkg.yaml')
        s_common.yamlsave(protodef, protopath)

        return s_gen.loadPkgProto(protopath, encpubkey=pubkey)

    async def test_tools_storm_pkg_load(self):

        foobyts = b'package file foo'
        # spans more than one upload chunk
        barbyts = b'package file bar ' * 70000

        foosha256 = hashlib.sha256(foobyts).hexdigest()
        barsha256 = hashlib.sha256(barbyts).hexdigest()

        filebytes = {'foo.dat': foobyts, 'dir/bar.dat': barbyts}

        with self.getTestDir() as dirn:

            protodir = s_common.gendir(dirn, 'proto')

            # the package files are stored in the Axon, so a Cortex with a real Axon is needed
            async with self.getTestCluster() as clus:

                core = clus.cortex
                axon = await core.getAxon()

                self.addTestCodeCa(core)

                pem = await core.callStorm('return($lib.vertex.register(offline=(true)))')
                pubkey = s_rsa.PubKey.load(pem.encode(), fmt='pem')

                pkgdef = self.signTestPkgDef(self._buildPkg(protodir, pubkey, filebytes))

                # pull saves the zip file from a mock Vertex Hub
                port, apikey = await self.getHttpsApiInfo(core, name='pkg-load')
                core.addHttpApi(r'/api/v3/hub/deployments/([0-9a-f]{32})/packages/([^/]+)/([^/]+)',
                                s_t_vertex.HubPkgdef, {'cell': core})
                core.addHttpApi(r'/api/v3/hub/deployments/([0-9a-f]{32})/packages/([^/]+)/([^/]+)/files/([0-9a-f]{64})',
                                s_t_vertex.HubFile, {'cell': core})

                core._vtxtest = {'pkgdef': pkgdef, 'filebytes': {foosha256: foobyts, barsha256: barbyts}}

                argv = ('--url', f'https://127.0.0.1:{port}', '--https-noverify', '--out', dirn,
                        s_common.guid(), 'loadpkg')

                pulloutp = self.getTestOutp()
                self.eq(0, await s_pull.main(argv, outp=pulloutp))

                zippath = os.path.join(dirn, 'loadpkg-1.0.0.zip')
                with open(zippath, 'rb') as fd:
                    zipbyts = fd.read()

                url = core.getLocalUrl()

                ret, outp = await self._load('--url', url, zippath)
                self.eq(0, ret)

                # the size and SHA256 match those pull printed for the zip file
                for line in (f'Size: {len(zipbyts)} bytes', f'SHA256: {hashlib.sha256(zipbyts).hexdigest()}'):
                    pulloutp.expect(line)
                    outp.expect(line)

                outp.expect('Package: loadpkg 1.0.0 (2 files)')
                outp.expect(f'Uploading file: foo.dat ({foosha256})')
                outp.expect(f'Uploading file: dir/bar.dat ({barsha256})')
                outp.expect('Loaded loadpkg 1.0.0.')

                self.true(await axon.has(s_common.uhex(foosha256)))
                self.true(await axon.has(s_common.uhex(barsha256)))

                # the package decrypts with the key of the offline registration, and runs
                pkginfo = await core.getStormPkg('loadpkg')
                self.true(pkginfo['metadata']['encryption']['deploy'])
                self.eq(42, await core.callStorm('return($lib.import(loadpkg.mod).foo())'))

                msgs = await core.stormlist('loadpkgcmd')
                self.stormIsInPrint('loadpkgcmd ran', msgs)

                # a second load skips the files the Axon already has
                ret, outp = await self._load('--url', url, zippath)
                self.eq(0, ret)

                outp.expect(f'Skipping existing file: foo.dat ({foosha256})')
                outp.expect(f'Skipping existing file: dir/bar.dat ({barsha256})')
                outp.expect('Loaded loadpkg 1.0.0.')
                self.false(outp.expect('Uploading file', throw=False))

                # ...and never opens them
                opened = []
                await s_utils.uploadPkgFile(self.getTestOutp(), core, 'foo.dat', foosha256, lambda: opened.append(1))
                self.eq([], opened)

                # the https only options require an https:// Cortex URL, and are checked first
                for opts in (('--https-proxy', 'socks5://127.0.0.1:9050'), ('--https-ca-dir', dirn),
                             ('--https-noverify',)):

                    outp = self.getTestOutp()
                    with self.raises(s_exc.BadArg) as cm:
                        await s_load.main((*opts, '--url', url, zippath), outp=outp)

                    mesg = f'The {opts[0]} option may only be used with an https:// Cortex URL.'
                    self.eq(mesg, cm.exception.get('mesg'))
                    self.false(outp.expect('SHA256', throw=False))

                # an https:// URL loads the package over the Cortex HTTP API
                await core.delStormPkg('loadpkg')
                await axon.del_(s_common.uhex(foosha256))

                ret, outp = await self._load('--url', f'https://{apikey}@127.0.0.1:{port}', '--https-noverify', zippath)
                self.eq(0, ret)

                outp.expect(f'Uploading file: foo.dat ({foosha256})')
                outp.expect(f'Skipping existing file: dir/bar.dat ({barsha256})')
                outp.expect('Loaded loadpkg 1.0.0.')

                self.true(await axon.has(s_common.uhex(foosha256)))
                self.eq(42, await core.callStorm('return($lib.import(loadpkg.mod).foo())'))

                # the extracted zip file is a built package with its files beside it, which genpkg pushes
                await core.delStormPkg('loadpkg')
                await axon.del_(s_common.uhex(foosha256))

                extdir = s_common.gendir(dirn, 'extract')
                with zipfile.ZipFile(zippath) as zipf:
                    zipf.extractall(extdir)

                pkgpath = os.path.join(extdir, 'pkgdef.json')
                foopath = os.path.join(extdir, 'files', 'foo.dat')

                outp = self.getTestOutp()
                self.eq(0, await s_gen.main(('--no-build', '--push', url, '--push-verify', pkgpath), outp=outp))

                outp.expect(f'Uploading file: {foopath} ({foosha256})')
                self.true(await axon.has(s_common.uhex(foosha256)))
                self.eq(42, await core.callStorm('return($lib.import(loadpkg.mod).foo())'))

                await core.delStormPkg('loadpkg')

                # the Cortex refuses a package before it is stored
                otherkey = s_rsa.PriKey.generate()
                deps = {'synapse': {'version': '>=1337.0.0,<2000.0.0'}}

                untrusted = self.signTestPkgDef(self._buildPkg(protodir, pubkey, filebytes), name='untrusted')

                tampered = self.signTestPkgDef(self._buildPkg(protodir, pubkey, filebytes))
                tampered['version'] = '1.0.1'

                badpkgs = (
                    (self.signTestPkgDef(self._buildPkg(protodir, otherkey.public(), filebytes)),
                     s_exc.CryptoErr, 'Failed to decrypt per-deployment Storm package seed.'),
                    (self._buildPkg(protodir, pubkey, filebytes),
                     s_exc.BadPkgDef, 'Storm package is not signed!'),
                    (tampered,
                     s_exc.BadPkgDef, 'Storm package signature does not match!'),
                    (untrusted,
                     s_exc.BadPkgDef, 'Storm package has invalid certificate'),
                    (self.signTestPkgDef(self._buildPkg(protodir, pubkey, filebytes, dependencies=deps)),
                     s_exc.StormPkgRequires,
                     'Storm package loadpkg requirement synapse>=1337.0.0,<2000.0.0 is currently unmet.'),
                )

                badpath = os.path.join(dirn, 'bad.zip')

                for (badpkg, errcls, mesg) in badpkgs:

                    self._writePkgZip(badpath, badpkg, filebytes)

                    outp = self.getTestOutp()
                    with self.raises(errcls) as cm:
                        await s_load.main(('--url', url, badpath), outp=outp)

                    self.isin(mesg, cm.exception.get('mesg'))
                    self.false(outp.expect('Loaded', throw=False))
                    self.none(await core.getStormPkg('loadpkg'))

                # a file which does not match the SHA256 the package declares
                await axon.del_(s_common.uhex(foosha256))

                newpsha256 = hashlib.sha256(b'newp').hexdigest()
                self._writePkgZip(badpath, pkgdef, {'foo.dat': b'newp', 'dir/bar.dat': barbyts})

                with self.raises(s_exc.BadPkgDef) as cm:
                    await self._load('--url', url, badpath)

                mesg = f'Package file foo.dat uploaded as {newpsha256}, expected {foosha256}.'
                self.eq(mesg, cm.exception.get('mesg'))
                self.false(await axon.has(s_common.uhex(foosha256)))
                self.none(await core.getStormPkg('loadpkg'))

                # a file whose compressed data is corrupt fails as it is uploaded
                self._writePkgZip(badpath, pkgdef, filebytes)
                self._corruptMember(badpath, 'files/foo.dat')

                outp = self.getTestOutp()
                with self.raises(s_exc.BadArg) as cm:
                    await s_load.main(('--url', url, badpath), outp=outp)

                outp.expect('Package: loadpkg 1.0.0 (2 files)')
                outp.expect(f'Uploading file: foo.dat ({foosha256})')
                mesg = 'The zip file is not valid: Error -3 while decompressing data: invalid block type'
                self.eq(mesg, cm.exception.get('mesg'))
                self.false(await axon.has(s_common.uhex(foosha256)))
                self.none(await core.getStormPkg('loadpkg'))

                # a version with build metadata, and a file path with a colon, are pulled and loaded
                colonbyts = b'package file a:b'
                colonsha256 = hashlib.sha256(colonbyts).hexdigest()

                vers = '1.2.3+build.5'
                colondir = s_common.gendir(dirn, 'colonproto')
                colonpkg = self.signTestPkgDef(self._buildPkg(colondir, pubkey, {'a:b.txt': colonbyts}, version=vers))

                core._vtxtest = {'pkgdef': colonpkg, 'filebytes': {colonsha256: colonbyts}}

                argv = ('--url', f'https://127.0.0.1:{port}', '--https-noverify', '--out', dirn, '--version', vers,
                        s_common.guid(), 'loadpkg')

                pulloutp = self.getTestOutp()
                self.eq(0, await s_pull.main(argv, outp=pulloutp))

                zippath = os.path.join(dirn, 'loadpkg-1.2.3_build.5.zip')
                pulloutp.expect(f'Saved loadpkg {vers} (1 file) to {zippath}')

                with zipfile.ZipFile(zippath) as zipf:
                    self.eq(['pkgdef.json', 'files/a:b.txt'], zipf.namelist())

                ret, outp = await self._load('--url', url, zippath)
                self.eq(0, ret)

                outp.expect(f'Package: loadpkg {vers} (1 file)')
                outp.expect(f'Uploading file: a:b.txt ({colonsha256})')
                outp.expect(f'Loaded loadpkg {vers}.')

                self.true(await axon.has(s_common.uhex(colonsha256)))

                pkginfo = await core.getStormPkg('loadpkg')
                self.eq(vers, pkginfo['version'])
                self.eq(42, await core.callStorm('return($lib.import(loadpkg.mod).foo())'))

    async def test_tools_storm_pkg_load_layout(self):

        foobyts = b'package file foo'
        foosha256 = hashlib.sha256(foobyts).hexdigest()

        pkgdef = {'name': 'loadpkg', 'version': '1.0.0', 'files': {'foo.dat': {'sha256': foosha256}}}
        pkgbyts = s_json.dumps(pkgdef)

        # the URL defaults to the Cortex the tool runs beside
        outp = self.getTestOutp()
        with self.raises(s_exc.ParserExit):
            await s_load.main(('--help',), outp=outp)

        outp.expect('Defaults to')
        outp.expect('cell:///vertex/storage')

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'loadpkg-1.0.0.zip')

            # the layout is checked before the default URL, where no Cortex listens, is connected to
            self._writeZip(path, [('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts)])

            outp = self.getTestOutp()
            with self.raises(s_exc.NoSuchPath) as cm:
                await s_load.main((path,), outp=outp)

            outp.expect(f'SHA256: {s_gen.getFileSha256(path)}')
            outp.expect('Package: loadpkg 1.0.0 (1 file)')
            self.eq('Cell path does not exist: /vertex/storage/sock', cm.exception.get('mesg'))

            badzips = (
                ([('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts), ('other.txt', b'')],
                 s_exc.BadArg, "The zip file contains an unexpected member: 'other.txt'"),
                ([('pkgdef.json', pkgbyts), ('/files/foo.dat', foobyts)],
                 s_exc.BadArg, "The zip file contains an unexpected member: '/files/foo.dat'"),
                ([('pkgdef.json', pkgbyts), ('files/', b''), ('files/foo.dat', foobyts)],
                 s_exc.BadArg, "The zip file contains an unexpected member: 'files/'"),
                ([('pkgdef.json', pkgbyts), ('files/dir/', b''), ('files/foo.dat', foobyts)],
                 s_exc.BadArg, "The zip file contains an unexpected member: 'files/dir/'"),
                ([('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts), ('files/foo.dat', foobyts)],
                 s_exc.BadArg, "The zip file contains more than one member named 'files/foo.dat'."),
                ([('pkgdef.json', pkgbyts), ('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts)],
                 s_exc.BadPkgDef, 'The zip file must contain one pkgdef.json, found 2.'),
                ([('files/foo.dat', foobyts)],
                 s_exc.BadPkgDef, 'The zip file must contain one pkgdef.json, found 0.'),
                ([('pkgdef.json', pkgbyts)],
                 s_exc.BadPkgDef, 'The package file foo.dat is not in the zip file.'),
                ([('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts), ('files/bar.dat', foobyts)],
                 s_exc.BadArg, 'The zip file member files/bar.dat is not a file the package declares.'),
                ([('pkgdef.json', b'["loadpkg"]'), ('files/foo.dat', foobyts)],
                 s_exc.BadPkgDef, 'The pkgdef.json in the zip file is not a JSON object.'),
                ([('pkgdef.json', b'{"name": '), ('files/foo.dat', foobyts)],
                 s_exc.BadPkgDef, 'The pkgdef.json in the zip file is not valid JSON.'),
                ([('pkgdef.json', s_json.dumps({'name': 'loadpkg', 'files': {'foo.dat': {}}})),
                  ('files/foo.dat', foobyts)],
                 s_exc.BadPkgDef, 'Package file foo.dat does not declare a valid SHA256.'),
            )

            badpaths = ('/foo.dat', 'dir\\foo.dat', 'foo\x00.dat', 'dir//foo.dat', '.', '..', './foo.dat',
                        'dir/./foo.dat', '../foo.dat', 'dir/../../foo.dat')

            for badpath in badpaths:

                mesg = f'Invalid package file path: {badpath!r}'

                # as a member name
                members = [('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts), (f'files/{badpath}', foobyts)]
                badzips += ((members, s_exc.BadArg, mesg),)

                # ...and as a file the package declares
                files = {'foo.dat': {'sha256': foosha256}, badpath: {'sha256': foosha256}}
                badbyts = s_json.dumps({'name': 'loadpkg', 'version': '1.0.0', 'files': files})
                badzips += (([('pkgdef.json', badbyts), ('files/foo.dat', foobyts)], s_exc.BadArg, mesg),)

            # a declared path with an empty part, which a member name would carry as a directory entry
            for badpath in ('', 'dir/'):
                files = {'foo.dat': {'sha256': foosha256}, badpath: {'sha256': foosha256}}
                badbyts = s_json.dumps({'name': 'loadpkg', 'version': '1.0.0', 'files': files})
                badzips += (([('pkgdef.json', badbyts), ('files/foo.dat', foobyts)],
                             s_exc.BadArg, f'Invalid package file path: {badpath!r}'),)

            for (members, errcls, mesg) in badzips:

                self._writeZip(path, members)

                outp = self.getTestOutp()
                with self.raises(errcls) as cm:
                    await s_load.main((path,), outp=outp)

                self.eq(mesg, cm.exception.get('mesg'))
                self.false(outp.expect('Package:', throw=False))

            # a file which is not a zip file, and one which does not exist
            with open(path, 'wb') as fd:
                fd.write(b'newp')

            with self.raises(s_exc.BadArg) as cm:
                await self._load(path)

            self.eq('The zip file is not valid: File is not a zip file', cm.exception.get('mesg'))

            # one cut short in a member
            self._writeZip(path, [('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts)])

            offs, size = self._getMemberData(path, 'pkgdef.json')
            os.truncate(path, offs + size // 2)

            with self.raises(s_exc.BadArg) as cm:
                await self._load(path)

            self.eq('The zip file is not valid: File is not a zip file', cm.exception.get('mesg'))

            # a member whose compressed data is corrupt
            self._writeZip(path, [('pkgdef.json', pkgbyts), ('files/foo.dat', foobyts)])
            self._corruptMember(path, 'pkgdef.json')

            outp = self.getTestOutp()
            with self.raises(s_exc.BadArg) as cm:
                await s_load.main((path,), outp=outp)

            mesg = 'The zip file is not valid: Error -3 while decompressing data: invalid block type'
            self.eq(mesg, cm.exception.get('mesg'))
            self.false(outp.expect('Package:', throw=False))

            # a member zipfile cannot read for another reason, set in the central directory it reads members from
            badinfos = (
                ('flag_bits', 0x1, ("RuntimeError: File <ZipInfo filename='pkgdef.json'",
                                    'is encrypted, password required for extraction')),
                ('compress_type', 99, ('NotImplementedError: That compression method is not supported',)),
            )

            for (attr, valu, mesgs) in badinfos:

                with zipfile.ZipFile(path, mode='w', compression=zipfile.ZIP_DEFLATED) as zipf:
                    zipf.writestr('pkgdef.json', pkgbyts)
                    zipf.writestr('files/foo.dat', foobyts)
                    setattr(zipf.getinfo('pkgdef.json'), attr, valu)

                outp = self.getTestOutp()
                with self.raises(s_exc.SynErr) as cm:
                    await s_load.main((path,), outp=outp)

                self.eq(s_exc.SynErr, type(cm.exception))
                self.true(cm.exception.get('mesg').startswith(mesgs[0]))

                for mesg in mesgs[1:]:
                    self.isin(mesg, cm.exception.get('mesg'))

                self.false(outp.expect('Package:', throw=False))

            newppath = os.path.join(dirn, 'newp.zip')

            with self.raises(s_exc.NoSuchFile) as cm:
                await self._load(newppath)

            self.eq(f'No such file {newppath}', cm.exception.get('mesg'))
