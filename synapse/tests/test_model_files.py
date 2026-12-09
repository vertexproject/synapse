import synapse.exc as s_exc
import synapse.common as s_common

import synapse.tests.utils as s_t_utils

class FileTest(s_t_utils.SynTest):

    async def test_model_file_entry(self):

        async with self.getTestCore() as core:

            cols = {
                'file:exemplar:entry': ['file::sha256', 'path'],
                'file:subfile:entry': ['parent::sha256', 'file::sha256', 'path'],
                'file:stored:entry': ['file::sha256', 'path', 'created'],
                'file:system:entry': ['host::name', 'file::sha256', 'path', 'created'],
                'file:system:posix:entry': ['host::name', 'file::sha256', 'path', 'created'],
                'file:archive:entry': ['parent::sha256', 'file::sha256', 'path', 'archived:size'],
                'file:mime:rar:entry': ['parent::sha256', 'file::sha256', 'path', 'archived:size'],
                'file:mime:zip:entry': ['parent::sha256', 'file::sha256', 'path', 'archived:size'],
            }
            for form, names in cols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            iface = core.model.ifaces.get('file:entry')
            self.nn(iface)
            propnames = {p[0] for p in iface['props']}
            self.eq({'file', 'path'}, propnames)
            ifnames = {n for (n, _) in iface.get('interfaces', ())}
            self.notin('meta:observable', ifnames)

            iface = core.model.ifaces.get('file:subfile')
            self.nn(iface)
            propnames = {p[0] for p in iface['props']}
            self.eq({'file', 'parent', 'offset'}, propnames)
            ifnames = {n for (n, _) in iface.get('interfaces', ())}
            self.isin('meta:observable', ifnames)

            nodes = await core.nodes('[ file:exemplar:entry=* :path=foo/001.exe :file=* as file:bytes :seen=2022 ]')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'path', 'foo/001.exe')
            self.nn(nodes[0].get('seen'))
            self.len(1, await core.nodes('file:exemplar:entry :path -> file:path'))
            self.len(1, await core.nodes('file:exemplar:entry :file -> file:bytes'))

            nodes = await core.nodes('''[
                file:stored:entry=*
                    :file={file:bytes}
                    :path=foo/002.exe
                    :added=20260126
                    :created=20260126
                    :modified=20260126
                    :accessed=20260126
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'path', 'foo/002.exe')
            self.propeq(nodes[0], 'added', 1769385600000000)
            self.propeq(nodes[0], 'created', 1769385600000000)
            self.propeq(nodes[0], 'modified', 1769385600000000)
            self.propeq(nodes[0], 'accessed', 1769385600000000)
            self.len(1, await core.nodes('file:stored:entry :path -> file:path'))
            self.len(1, await core.nodes('file:stored:entry :file -> file:bytes'))

            nodes = await core.nodes('''[
                file:system:entry=*
                    :host={[ it:host=* ]}
                    :file={file:bytes}
                    :path=foo/003.exe
                    :added=20260126
                    :created=20260126
                    :modified=20260126
                    :accessed=20260126
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('host'))
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'path', 'foo/003.exe')
            self.propeq(nodes[0], 'added', 1769385600000000)
            self.propeq(nodes[0], 'created', 1769385600000000)
            self.propeq(nodes[0], 'modified', 1769385600000000)
            self.propeq(nodes[0], 'accessed', 1769385600000000)
            self.len(1, await core.nodes('file:system:entry :host -> it:host'))
            self.len(1, await core.nodes('file:system:entry :path -> file:path'))
            self.len(1, await core.nodes('file:system:entry :file -> file:bytes'))

            nodes = await core.nodes('''[
                file:system:posix:entry=*
                    :host={it:host}
                    :path=foo/003.sh
                    :owner={[ it:host:posix:account=* :id=1001 ]}
                    :creator={[ it:host:posix:account=* :id=1002 ]}
                    :group={[ it:host:posix:group=* :id=1001 :name=staff ]}
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('host'))
            self.nn(nodes[0].get('owner'))
            self.nn(nodes[0].get('creator'))
            self.nn(nodes[0].get('group'))
            self.propeq(nodes[0], 'path', 'foo/003.sh')
            self.len(1, await core.nodes('file:system:posix:entry :group -> it:host:posix:group +:name=staff'))
            self.len(1, await core.nodes('file:system:posix:entry :owner -> it:host:posix:account +:id=1001'))
            self.len(1, await core.nodes('file:system:posix:entry :creator -> it:host:posix:account +:id=1002'))
            self.len(1, await core.nodes('file:system:entry:owner'))
            self.len(2, await core.nodes('file:system:entry'))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('file:system:posix:entry [ :owner={[ it:host:windows:account=* ]} ]')

            nodes = await core.nodes('''[
                file:subfile:entry=*
                    :parent={file:bytes}
                    :file={file:bytes}
                    :path=foo/004.exe
                    :offset=1024
                    :seen=2022
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('parent'))
            self.nn(nodes[0].get('seen'))
            self.propeq(nodes[0], 'path', 'foo/004.exe')
            self.propeq(nodes[0], 'offset', 1024)
            self.len(1, await core.nodes('file:subfile:entry :path -> file:path'))
            self.len(1, await core.nodes('file:subfile:entry :file -> file:bytes'))
            self.len(1, await core.nodes('file:subfile:entry :parent -> file:bytes'))

            nodes = await core.nodes('''[
                file:archive:entry=*
                    :parent={file:bytes}
                    :file={file:bytes}
                    :path=foo/005.exe
                    :added=20260126
                    :created=20260126
                    :modified=20260126
                    :accessed=20260126
                    :archived:size=200
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('parent'))
            self.propeq(nodes[0], 'path', 'foo/005.exe')
            self.propeq(nodes[0], 'added', 1769385600000000)
            self.propeq(nodes[0], 'created', 1769385600000000)
            self.propeq(nodes[0], 'modified', 1769385600000000)
            self.propeq(nodes[0], 'accessed', 1769385600000000)
            self.propeq(nodes[0], 'archived:size', 200)
            self.len(1, await core.nodes('file:archive:entry :path -> file:path'))
            self.len(1, await core.nodes('file:archive:entry :file -> file:bytes'))
            self.len(1, await core.nodes('file:archive:entry :parent -> file:bytes'))

            nodes = await core.nodes('''[
                file:mime:zip:entry=*
                    :parent={file:bytes}
                    :file={file:bytes}
                    :path=foo/006.exe
                    :added=20260126
                    :created=20260126
                    :modified=20260126
                    :accessed=20260126
                    :archived:size=200
                    :comment=Hiya
                    :extra:posix:uid=0
                    :extra:posix:gid=0
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('parent'))
            self.propeq(nodes[0], 'path', 'foo/006.exe')
            self.propeq(nodes[0], 'added', 1769385600000000)
            self.propeq(nodes[0], 'created', 1769385600000000)
            self.propeq(nodes[0], 'modified', 1769385600000000)
            self.propeq(nodes[0], 'accessed', 1769385600000000)
            self.propeq(nodes[0], 'archived:size', 200)
            self.propeq(nodes[0], 'comment', 'Hiya')
            self.propeq(nodes[0], 'extra:posix:uid', 0)
            self.propeq(nodes[0], 'extra:posix:gid', 0)
            self.len(1, await core.nodes('file:mime:zip:entry :path -> file:path'))
            self.len(1, await core.nodes('file:mime:zip:entry :file -> file:bytes'))
            self.len(1, await core.nodes('file:mime:zip:entry :parent -> file:bytes'))

            nodes = await core.nodes('''[
                file:mime:rar:entry=*
                    :parent={file:bytes}
                    :file={file:bytes}
                    :path=foo/006.exe
                    :added=20260126
                    :created=20260126
                    :modified=20260126
                    :accessed=20260126
                    :archived:size=200
                    :extra:posix:perms=0x7f
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('parent'))
            self.propeq(nodes[0], 'path', 'foo/006.exe')
            self.propeq(nodes[0], 'added', 1769385600000000)
            self.propeq(nodes[0], 'created', 1769385600000000)
            self.propeq(nodes[0], 'modified', 1769385600000000)
            self.propeq(nodes[0], 'accessed', 1769385600000000)
            self.propeq(nodes[0], 'archived:size', 200)
            self.propeq(nodes[0], 'extra:posix:perms', 127)
            self.len(1, await core.nodes('file:mime:rar:entry :path -> file:path'))
            self.len(1, await core.nodes('file:mime:rar:entry :file -> file:bytes'))
            self.len(1, await core.nodes('file:mime:rar:entry :parent -> file:bytes'))

            self.len(6, await core.nodes('file:bytes -> file:entry:file :path -> file:path | uniq'))

            # the subfile entry forms implement the file:subfile interface
            self.len(4, await core.nodes('file:subfile'))
            self.len(1, await core.nodes('file:subfile:offset=1024'))
            self.len(4, await core.nodes('file:bytes -> file:subfile | uniq'))
            self.len(1, await core.nodes('file:subfile:parent -> file:bytes | uniq'))

            # the archive entry forms are no longer subtypes of file:subfile:entry
            self.len(1, await core.nodes('file:subfile:entry'))
            self.len(3, await core.nodes('file:archive:entry'))

            # only file:subfile:entry lost the file:stored:entry MAC times
            for prop in ('added', 'created', 'modified', 'accessed'):
                with self.raises(s_exc.NoSuchProp):
                    await core.nodes(f'file:subfile:entry:{prop}=20260126')

    async def test_model_filebytes_ssdeeps(self):

        async with self.getTestCore() as core:
            h1 = '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL'
            h2 = '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLLo:iglLlsHSfxVYVLs'
            h3 = '24:eMPMHYRQBUuJT+Xv51ivpeaxWbktsgWXfSY+Xv51ivpeaxWb00XVFfOrzWXfS:eMPEPUuiUeaOMSqDUeaO0YOOK'
            sha = 'a' * 64

            # Set multiple ssdeep hashes on a file:bytes node
            nodes = await core.nodes(
                '[ file:bytes=($sha,) :ssdeeps=($h1, $h2, $h3) ]',
                opts={'vars': {'sha': sha, 'h1': h1, 'h2': h2, 'h3': h3}})
            self.len(1, nodes)
            node = nodes[0]

            # Values are stored uniq and sorted
            self.propeq(node, 'ssdeeps', tuple(sorted({h1, h2, h3})))

            # Lift by array element value
            self.len(1, await core.nodes('file:bytes:ssdeeps*[=$h]', opts={'vars': {'h': h1}}))
            self.len(1, await core.nodes('file:bytes:ssdeeps*[=$h]', opts={'vars': {'h': h2}}))

            # Pivot from file:bytes to crypto:hash:ssdeep
            self.len(3, await core.nodes('file:bytes :ssdeeps -> crypto:hash:ssdeep'))

            # Invalid ssdeep hash is rejected
            with self.raises(s_exc.BadTypeValu):
                await core.nodes(
                    '[ file:bytes=($sha,) :ssdeeps=(notanssdeep,) ]',
                    opts={'vars': {'sha': sha}})

            # Duplicates are deduped, sorted order is maintained
            nodes = await core.nodes(
                '[ file:bytes=($sha,) :ssdeeps=($h1, $h1, $h2) ]',
                opts={'vars': {'sha': sha, 'h1': h1, 'h2': h2}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'ssdeeps', tuple(sorted({h1, h2})))

    async def test_model_file_mime_exe(self):
        # test to make sure pe metadata is well formed
        async with self.getTestCore() as core:

            cols = {
                'file:mime:pe': ['file::sha256', 'compiled', 'imphash', 'exports:libname', 'pdbpath'],
                'file:mime:pe:export': ['file::sha256', 'name'],
                'file:mime:pe:resource': ['file::sha256', 'type', 'langid', 'sha256'],
                'file:mime:pe:section': ['file::sha256', 'name', 'sha256'],
                'file:mime:elf': ['file::sha256', 'compiler:name', 'packer:name'],
                'file:mime:macho': ['file::sha256', 'compiler:name', 'packer:name'],
            }
            for form, names in cols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            fileiden = s_common.guid()
            exp_time = '201801010233'

            imphash = 'e' * 32
            richheader = 'f' * 64

            q = '''
            [ file:mime:pe=*
                :file=$file as file:bytes
                :imphash=$imphash
                :richheader=$richheader
                :pdbpath=c:/this/is/my/pdbstring
                :exports:time=201801010233
                :exports:libname=ohgood
                :versioninfo=((foo, bar), (baz, faz))

                :packer = {[ it:software=({"name": "foobar"}) ]}
                :compiler = {[ it:software=({"name": "bazfaz"}) ]}
                :packer:name = foobar
                :compiler:name = bazfaz
            ]
            '''
            opts = {'vars': {
                'file': fileiden,
                'imphash': imphash,
                'richheader': richheader,
            }}
            nodes = await core.nodes(q, opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'file', fileiden)
            self.propeq(nodes[0], 'imphash', imphash)
            self.propeq(nodes[0], 'richheader', richheader)
            self.propeq(nodes[0], 'pdbpath', 'c:/this/is/my/pdbstring')
            self.propeq(nodes[0], 'exports:time', 1514773980000000)
            self.propeq(nodes[0], 'exports:libname', 'ohgood')
            self.propeq(nodes[0], 'versioninfo', (('baz', 'faz'), ('foo', 'bar')))
            self.len(2, await core.nodes('file:mime:pe -> file:mime:pe:vsvers:keyval'))

            self.propeq(nodes[0], 'packer:name', 'foobar')
            self.propeq(nodes[0], 'compiler:name', 'bazfaz')
            self.len(1, await core.nodes('file:mime:pe :packer -> it:software'))
            self.len(1, await core.nodes('file:mime:pe :compiler -> it:software'))

            q = '''
            [ file:mime:pe:resource=*
                :file=$file as file:bytes
                :langid=0x409
                :type=2
                :sha256=$sha256
            ]
            '''
            opts = {'vars': {'sha256': 'f' * 64, 'file': fileiden}}
            nodes = await core.nodes(q, opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'type', 2)
            self.propeq(nodes[0], 'langid', 0x409)
            self.propeq(nodes[0], 'sha256', 'f' * 64)
            self.propeq(nodes[0], 'file', fileiden)
            self.eq(nodes[0].repr('langid'), 'en-US')
            self.eq(nodes[0].repr('type'), 'RT_BITMAP')

            q = '''
            [ file:mime:pe:section=*
                :file=$file as file:bytes
                :name=wootwoot
                :sha256=$sha256
            ]
            '''
            opts = {'vars': {'sha256': 'f' * 64, 'file': fileiden}}
            nodes = await core.nodes(q, opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'wootwoot')
            self.propeq(nodes[0], 'sha256', 'f' * 64)
            self.propeq(nodes[0], 'file', fileiden)

            # unknown langid
            nodes = await core.nodes('[file:mime:pe:resource=* :langid=0x1804]')
            self.len(1, nodes)
            rnode = nodes[0]
            self.propeq(rnode, 'langid', 0x1804)

            q = '''
            [ file:mime:pe:export=*
                :file=$file as file:bytes
                :name=WootWoot
                :rva=0x20202020
            ]
            '''
            opts = {'vars': {'file': fileiden}}
            nodes = await core.nodes(q, opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'rva', 0x20202020)
            self.propeq(nodes[0], 'file', fileiden)
            self.propeq(nodes[0], 'name', 'WootWoot')

            self.len(1, await core.nodes('file:mime:pe:export -> it:dev:str'))

            # invalid langid
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[file:mime:pe:resource=* :langid=0xfffff]')

            nodes = await core.nodes('''
                [ file:mime:macho=*
                    :file={ file:bytes | limit 1 }
                    :packer = {[ it:software=({"name": "foobar"}) ]}
                    :compiler = {[ it:software=({"name": "bazfaz"}) ]}
                    :packer:name = foobar
                    :compiler:name = bazfaz
                ]
            ''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'packer:name', 'foobar')
            self.propeq(nodes[0], 'compiler:name', 'bazfaz')
            self.len(1, await core.nodes('file:mime:macho :packer -> it:software'))
            self.len(1, await core.nodes('file:mime:macho :compiler -> it:software'))

            nodes = await core.nodes('''
                [ file:mime:elf=*
                    :file={ file:bytes | limit 1 }
                    :packer = {[ it:software=({"name": "foobar"}) ]}
                    :compiler = {[ it:software=({"name": "bazfaz"}) ]}
                    :packer:name = foobar
                    :compiler:name = bazfaz
                ]
            ''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'packer:name', 'foobar')
            self.propeq(nodes[0], 'compiler:name', 'bazfaz')
            self.len(1, await core.nodes('file:mime:elf :packer -> it:software'))
            self.len(1, await core.nodes('file:mime:elf :compiler -> it:software'))

    async def test_model_filebytes_macho(self):
        async with self.getTestCore() as core:

            cols = {
                'file:mime:macho:loadcmd': ['file::sha256', 'file:offs', 'file:size', 'type'],
                'file:mime:macho:section': ['file::sha256', 'file:offs', 'file:size', 'type', 'name', 'segment'],
                'file:mime:macho:segment': ['file::sha256', 'file:offs', 'file:size', 'type', 'name', 'memsize'],
                'file:mime:macho:uuid': ['file::sha256', 'file:offs', 'file:size', 'type', 'uuid'],
                'file:mime:macho:version': ['file::sha256', 'file:offs', 'file:size', 'type', 'version'],
            }
            for form, names in cols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            fileguid = s_common.guid()
            opts = {'vars': {'file': fileguid}}

            nodes = await core.nodes('''[
                file:mime:macho:loadcmd=*
                    :file=$file as file:bytes
                    :type=27
                    :file:size=123456
            ]''', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'type', 27)
            self.propeq(nodes[0], 'file', fileguid)
            self.propeq(nodes[0], 'file:size', 123456)

            # uuid
            nodes = await core.nodes('''[
                file:mime:macho:uuid=*
                    :file=$file as file:bytes
                    :type=27
                    :file:size=32
                    :uuid=BCAA4A0BBF703A5DBCF972F39780EB67 as guid
            ]''', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'file', fileguid)
            self.propeq(nodes[0], 'file:size', 32)
            self.propeq(nodes[0], 'uuid', 'bcaa4a0bbf703a5dbcf972f39780eb67')

            # version
            nodes = await core.nodes('''[
                file:mime:macho:version=*
                    :file=$file as file:bytes
                    :file:size=32
                    :type=42
                    :version="7605.1.33.1.4"
            ]''', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'version', '7605.1.33.1.4')
            self.propeq(nodes[0], 'type', 42)
            self.propeq(nodes[0], 'file', fileguid)
            self.propeq(nodes[0], 'file:size', 32)

            # segment
            seghash = 'e' * 64
            opts = {'vars': {'file': fileguid, 'sha256': seghash}}
            nodes = await core.nodes('''[
                file:mime:macho:segment=*
                    :file=$file as file:bytes
                    :file:size=48
                    :file:offs=1234
                    :type=1
                    :name="__TEXT"
                    :memsize=4092
                    :disksize=8192
                    :sha256=$sha256
            ]''', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'file', fileguid)
            self.propeq(nodes[0], 'type', 1)
            self.propeq(nodes[0], 'file:size', 48)
            self.propeq(nodes[0], 'file:offs', 1234)
            self.propeq(nodes[0], 'name', '__TEXT')
            self.propeq(nodes[0], 'memsize', 4092)
            self.propeq(nodes[0], 'disksize', 8192)
            self.propeq(nodes[0], 'sha256', seghash)

            # section
            nodes = await core.nodes('''[
                file:mime:macho:section=*
                    :segment={ file:mime:macho:segment }
                    :name="__text"
                    :file:size=12
                    :type=0
                    :file:offs=5678
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('segment'))
            self.propeq(nodes[0], 'name', "__text")
            self.propeq(nodes[0], 'type', 0)
            self.propeq(nodes[0], 'file:size', 12)
            self.propeq(nodes[0], 'file:offs', 5678)

    async def test_model_file_types(self):

        async with self.getTestCore() as core:

            display = core.model.type('file:bytes').info.get('display')
            self.eq(['sha256', 'mime', 'size'],
                    [col['opts']['name'] for col in display['columns']])

            base = core.model.type('file:base')
            path = core.model.type('file:path')

            norm, info = await base.norm('FOO.EXE')
            subs = info.get('subs')

            self.eq('FOO.EXE', norm)
            self.eq((base.exttype.typehash, 'EXE', {}), subs.get('ext'))

            with self.raises(s_exc.BadTypeValu):
                await base.norm('foo/bar.exe')

            with self.raises(s_exc.BadTypeValu):
                await base.norm('/haha')

            norm, info = await path.norm('../.././..')
            self.eq(norm, '')

            norm, info = await path.norm('c:\\Windows\\System32\\calc.exe')

            self.eq(norm, 'c:/Windows/System32/calc.exe')
            self.eq(info['virts']['dir'][0], 'c:/Windows/System32')
            self.eq(info['virts']['base'][0], 'calc.exe')

            norm, info = await path.norm(r'/foo////bar/.././baz.json')
            self.eq(norm, '/foo/baz.json')

            norm, info = await path.norm(r'./hehe/haha')
            self.eq(norm, 'hehe/haha')
            # '.' has no normable value.
            with self.raises(s_exc.BadTypeValu):
                await path.norm('.')

            with self.raises(s_exc.BadTypeValu):
                await path.norm('..')

            norm, info = await path.norm('c:')
            self.eq(norm, 'c:')
            virts = info.get('virts')
            self.none(virts.get('ext'))
            self.none(virts.get('dir'))
            self.eq(virts.get('base')[0], 'c:')

            norm, info = await path.norm('/foo')
            self.eq(norm, '/foo')
            virts = info.get('virts')
            self.none(virts.get('ext'))
            self.none(virts.get('dir'))
            self.eq(virts.get('base')[0], 'foo')

            nodes = await core.nodes('[file:path=$valu :seen=2022]', opts={'vars': {'valu': '/foo/bar/baz.exe'}})
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, '.base', 'baz.exe')
            self.propeq(node, '.ext', 'exe')
            self.propeq(node, '.dir', '/foo/bar')
            self.nn(node.get('seen'))
            self.len(1, await core.nodes('file:path="/foo/bar"'))
            self.len(1, await core.nodes('file:path^="/foo/bar/b"'))
            self.len(1, await core.nodes('file:base^=baz'))

            nodes = await core.nodes('[file:path=$valu]', opts={'vars': {'valu': '/'}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], '')

            nodes = await core.nodes('[file:path=$valu]', opts={'vars': {'valu': ' /foo/bar'}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], '/foo/bar')

            nodes = await core.nodes('[file:path=$valu]', opts={'vars': {'valu': '\\foo\\bar'}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], '/foo/bar')

            nodes = await core.nodes('[file:path=$valu]', opts={'vars': {'valu': ' '}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], '')
            self.none(node.get('base'))
            self.none(node.get('base:ext'))
            self.none(node.get('dir'))

            nodes = await core.nodes('[file:path=$valu]', opts={'vars': {'valu': ''}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], '')
            self.none(node.get('base'))
            self.none(node.get('base:ext'))
            self.none(node.get('dir'))

            nodes = await core.nodes('[ file:bytes=* file:bytes=* +(uses)> {[ meta:technique=* ]} ]')
            self.len(2, nodes)

            self.len(1, await core.nodes('[ file:path="c:/www/woah/really" ]'))
            self.len(1, await core.nodes('file:path="c:/www/woah"'))
            self.len(1, await core.nodes('file:path="c:/www"'))
            self.len(1, await core.nodes('file:path="c:"'))
            self.len(1, await core.nodes('file:base="really"'))
            self.len(1, await core.nodes('file:base="c:"'))
            # A single component path has no dir virt, so the auto-add chain
            # terminates at "c:" and never creates an empty root path node.

    async def test_model_file_mime_msoffice(self):

        async with self.getTestCore() as core:

            cols = {
                'file:mime:msdoc': ['file::sha256', 'created', 'lastsaved', 'author:name'],
                'file:mime:msxls': ['file::sha256', 'created', 'lastsaved', 'author:name'],
                'file:mime:msppt': ['file::sha256', 'created', 'lastsaved', 'author:name'],
            }
            for form, names in cols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            fileguid = s_common.guid()
            opts = {'vars': {'fileguid': fileguid}}

            def testmsoffice(n):
                self.propeq(n, 'title', 'lolz')
                self.nn(n.get('author'))
                self.propeq(n, 'author:name', 'deep value')
                self.propeq(n, 'subject', 'GME stonks')
                self.nn(n.get('application'))
                self.propeq(n, 'application:name', 'stonktrader3000')
                self.propeq(n, 'created', 1611100800000000)
                self.propeq(n, 'lastsaved', 1611187200000000)

                self.propeq(n, 'file', fileguid)
                self.propeq(n, 'file:offs', 0)
                self.propeq(n, 'file:data', ('foo', 'bar'))

            nodes = await core.nodes('''[
                file:mime:msdoc=*
                    :file=$fileguid as file:bytes
                    :file:offs=0
                    :file:data=(foo, bar)
                    :title=lolz
                    :author={[ entity:contact=* ]}
                    :author:name="deep value"
                    :subject="GME stonks"
                    :application={[ it:software=* ]}
                    :application:name=stonktrader3000
                    :created=20210120
                    :lastsaved=20210121
            ]''', opts=opts)
            self.len(1, nodes)
            testmsoffice(nodes[0])

            nodes = await core.nodes('''[
                file:mime:msxls=*
                    :file=$fileguid as file:bytes
                    :file:offs=0
                    :file:data=(foo, bar)
                    :title=lolz
                    :author={[ entity:contact=* ]}
                    :author:name="deep value"
                    :subject="GME stonks"
                    :application={[ it:software=* ]}
                    :application:name=stonktrader3000
                    :created=20210120
                    :lastsaved=20210121
            ]''', opts=opts)
            self.len(1, nodes)
            testmsoffice(nodes[0])

            nodes = await core.nodes('''[
                file:mime:msppt=*
                    :file=$fileguid as file:bytes
                    :file:offs=0
                    :file:data=(foo, bar)
                    :title=lolz
                    :author={[ entity:contact=* ]}
                    :author:name="deep value"
                    :subject="GME stonks"
                    :application={[ it:software=* ]}
                    :application:name=stonktrader3000
                    :created=20210120
                    :lastsaved=20210121
            ]''', opts=opts)
            self.len(1, nodes)
            testmsoffice(nodes[0])

    async def test_model_file_mime_rtf(self):

        async with self.getTestCore() as core:

            display = core.model.type('file:mime:rtf').info.get('display')
            self.eq(['file::sha256'],
                    [col['opts']['name'] for col in display['columns']])

            fileguid = s_common.guid()
            opts = {'vars': {'fileguid': fileguid}}

            nodes = await core.nodes('''[
                file:mime:rtf=*
                    :file=$fileguid as file:bytes
                    :file:offs=0
                    :file:data=(foo, bar)
                    :guid=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa as guid
            ]''', opts=opts)

            self.len(1, nodes)
            self.propeq(nodes[0], 'file', fileguid)
            self.propeq(nodes[0], 'file:offs', 0)
            self.propeq(nodes[0], 'file:data', ('foo', 'bar'))
            self.propeq(nodes[0], 'guid', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')

    async def test_model_file_meta_exif(self):

        async with self.getTestCore() as core:

            cols = {
                'file:mime:gif': ['file::sha256', 'text'],
                'file:mime:jpg': ['file::sha256', 'text'],
                'file:mime:png': ['file::sha256', 'text'],
                'file:mime:tif': ['file::sha256', 'text'],
            }
            for form, names in cols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            fileguid = s_common.guid()
            conguid = s_common.guid()
            opts = {'vars': {
                        'fileguid': fileguid,
                        'conguid': conguid
                }
            }

            def testexif(n):
                self.propeq(n, 'file', fileguid)
                self.propeq(n, 'file:offs', 0)
                self.propeq(n, 'file:data', ('foo', 'bar'))
                self.propeq(n, 'desc', 'aaaa')
                self.propeq(n, 'comment', 'bbbb')
                self.propeq(n, 'text', '  Foo   Bar   ')
                self.propeq(n, 'created', 1578236238000000)
                self.propeq(n, 'id', 'a6b4')
                self.propeq(n, 'author', conguid)
                self.propeq(n, 'latlong', (38.9582839, -77.358946))
                self.propeq(n, 'altitude', 6371137800)

            nodes = await core.nodes('''[
                entity:contact=$conguid
                    :name="Steve Rogers"
                    :title="Captain"
                    :place:address="569 Leaman Place, Brooklyn, NY, 11201, USA"
            ]''', opts=opts)

            props = '''
                :file=$fileguid as file:bytes
                :file:offs=0
                :file:data=(foo, bar)
                :desc=aaaa
                :comment=bbbb
                :text="  Foo   Bar   "
                :created="2020-01-05 14:57:18"
                :id=a6b4
                :author=$conguid as entity:contact
                :latlong="38.9582839,-77.358946"
                :altitude="129 meters"'''

            nodes = await core.nodes(f'''[
                file:mime:jpg=*
                    {props}
            ]''', opts=opts)

            self.len(1, nodes)
            testexif(nodes[0])

            nodes = await core.nodes(f'''[
                file:mime:tif=*
                    {props}
            ]''', opts=opts)

            self.len(1, nodes)
            testexif(nodes[0])

            nodes = await core.nodes(f'''[
                file:mime:gif=*
                    {props}
            ]''', opts=opts)

            self.len(1, nodes)
            testexif(nodes[0])

            nodes = await core.nodes(f'''[
                file:mime:png=*
                    {props}
            ]''', opts=opts)

            self.len(1, nodes)
            testexif(nodes[0])

    async def test_model_file_archive_entry(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('''
                [ file:archive:entry=*
                    :parent=* as file:bytes
                    :file=* as file:bytes
                    :path=foo/bar.exe
                    :offset=512
                    :added=20230630
                    :created=20230629
                    :accessed=20230629
                    :modified=20230629
                    :archived:size=999
                ]
            ''')

            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('parent'))

            self.propeq(nodes[0], 'offset', 512)
            self.propeq(nodes[0], 'archived:size', 999)
            self.propeq(nodes[0], 'added', 1688083200000000)
            self.propeq(nodes[0], 'created', 1687996800000000)
            self.propeq(nodes[0], 'accessed', 1687996800000000)
            self.propeq(nodes[0], 'modified', 1687996800000000)

            self.len(1, await core.nodes('file:archive:entry :path -> file:path'))
            self.len(1, await core.nodes('file:archive:entry :file -> file:bytes'))
            self.len(1, await core.nodes('file:archive:entry :parent -> file:bytes'))

    async def test_model_file_lnk(self):

        async with self.getTestCore() as core:

            display = core.model.type('file:mime:lnk').info.get('display')
            self.eq(['file::sha256', 'driveserial', 'entry:primary', 'arguments'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes(r'''[
                file:mime:lnk=*
                    :entry:primary="c:\\some\\stuff\\prog~2\\cmd.exe"
                    :entry:secondary="c:\\some\\stuff\\program files\\cmd.exe"
                    :entry:extended="c:\\some\\actual\\stuff\\I\\swear\\cmd.exe"
                    :entry:localized="c:\\some\\actual\\archivos\\I\\swear\\cmd.exe"
                    :entry:icon="%windir%\\system32\\notepad.exe"

                    :environment:path="%windir%\\system32\\cmd.exe"
                    :environment:icon="%some%%envvar%"
                    :working="%HOMEDRIVE%%HOMEPATH%"
                    :relative="..\\..\\..\\some\\foo.bar.txt"
                    :arguments="/q /c copy %systemroot%\\system32\\msh*.exe"
                    :desc="I've been here the whole time."

                    :flags=0x40df
                    :target:attrs=0x20
                    :target:size=12345
                    :target:created="2023/01/25 18:57:45.284"
                    :target:accessed="2023/01/25 18:57:45.284"
                    :target:written="2023/01/25 18:57:45.284"

                    :driveserial=0x6af54670
                    :machineid=stellarcollapse
                    :iconindex=1
            ]''')
            self.len(1, nodes)
            node = nodes[0]

            self.propeq(node, 'entry:primary', 'c:/some/stuff/prog~2/cmd.exe')
            self.propeq(node, 'entry:secondary', 'c:/some/stuff/program files/cmd.exe')
            self.propeq(node, 'entry:extended', 'c:/some/actual/stuff/I/swear/cmd.exe')
            self.propeq(node, 'entry:localized', 'c:/some/actual/archivos/I/swear/cmd.exe')

            self.propeq(node, 'entry:icon', '%windir%/system32/notepad.exe')
            self.propeq(node, 'environment:path', '%windir%/system32/cmd.exe')
            self.propeq(node, 'environment:icon', '%some%%envvar%')

            self.propeq(node, 'working', '%HOMEDRIVE%%HOMEPATH%')
            self.propeq(node, 'relative', 'some/foo.bar.txt')
            self.propeq(node, 'arguments', '/q /c copy %systemroot%\\system32\\msh*.exe')
            self.propeq(node, 'desc', "I've been here the whole time.")

            self.propeq(node, 'flags', 0x40df)
            self.propeq(node, 'target:attrs', 0x20)
            self.propeq(node, 'target:size', 12345)

            time = 1674673065284000
            self.propeq(node, 'target:created', time)
            self.propeq(node, 'target:accessed', time)
            self.propeq(node, 'target:written', time)

            self.propeq(node, 'driveserial', 0x6af54670)
            self.propeq(node, 'machineid', 'stellarcollapse')
            self.propeq(node, 'iconindex', 1)

            self.len(1, await core.nodes('file:mime:lnk -> it:hostname'))

    async def test_model_file_usable(self):

        async with self.getTestCore() as core:

            for name in ('file:base', 'file:bytes', 'file:attachment'):
                self.true(core.model.form(name).implements('meta:usable'))

    async def test_model_file_attachment(self):

        async with self.getTestCore() as core:

            display = core.model.type('file:attachment').info.get('display')
            self.eq(['file::sha256', 'path'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
                [ file:attachment=*
                    :path=Foo/Bar.exe
                    :text="foo bar"
                    :file=* as file:bytes
                    :seen=2022
                ]
            ''')
            self.len(1, nodes)
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'text', 'foo bar')
            self.propeq(nodes[0], 'path', 'Foo/Bar.exe')
            self.nn(nodes[0].get('seen'))

            self.len(1, await core.nodes('file:attachment -> file:bytes'))
            self.len(1, await core.nodes('file:attachment -> file:path'))

    async def test_model_file_mime_pdf(self):

        async with self.getTestCore() as core:

            display = core.model.type('file:mime:pdf').info.get('display')
            self.eq(['file::sha256', 'created', 'updated', 'title', 'author:name', 'tool:name'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
                [ file:mime:pdf=*
                    :id=Foo-10
                    :file=* as file:bytes
                    :title="Synapse Sizing Guide"
                    :subject="How to size a Synapse deployment."
                    :author:name=Vertex
                    :created=20260115
                    :updated=20260115
                    :language:name=Klingon
                    :tool:name="Google Docs Renderer"
                    :producer:name="Zip Zop Software"
                    :keywords=(foo, bar)
                ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'Foo-10')
            self.propeq(nodes[0], 'title', 'Synapse Sizing Guide')
            self.propeq(nodes[0], 'subject', 'How to size a Synapse deployment.')
            self.propeq(nodes[0], 'keywords', ('bar', 'foo'))
            self.propeq(nodes[0], 'tool:name', 'Google Docs Renderer')
            self.propeq(nodes[0], 'author:name', 'Vertex')
            self.propeq(nodes[0], 'language:name', 'Klingon')
            self.propeq(nodes[0], 'producer:name', 'Zip Zop Software')
            self.propeq(nodes[0], 'created', 1768435200000000)
            self.propeq(nodes[0], 'updated', 1768435200000000)
            self.len(1, await core.nodes('file:mime:pdf :file -> file:bytes'))
            self.len(1, await core.nodes('file:mime:pdf :author:name -> entity:name'))
            self.len(1, await core.nodes('file:mime:pdf :language:name -> lang:name'))
            self.len(1, await core.nodes('file:mime:pdf :tool:name -> it:softwarename'))
            self.len(1, await core.nodes('file:mime:pdf :producer:name -> it:softwarename'))
            self.len(2, await core.nodes('file:mime:pdf :keywords -> meta:topic'))
