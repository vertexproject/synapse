import re
import bz2
import gzip
import base64
import struct
import asyncio
import hashlib
import binascii
import datetime
import contextlib

from datetime import timezone as tz
from unittest import mock

import synapse.exc as s_exc
import synapse.axon as s_axon
import synapse.common as s_common
import synapse.telepath as s_telepath

import synapse.lib.json as s_json
import synapse.lib.time as s_time
import synapse.lib.storm as s_storm
import synapse.lib.hashset as s_hashset
import synapse.lib.httpapi as s_httpapi
import synapse.lib.modelrev as s_modelrev
import synapse.lib.stormtypes as s_stormtypes


import synapse.tests.utils as s_test

from synapse.tests.utils import alist

MINSECS = 60
HOURSECS = 60 * MINSECS
DAYSECS = 24 * HOURSECS

class Newp:
    def __bool__(self):
        raise s_exc.SynErr(mesg='newp')

    def __int__(self):
        raise s_exc.SynErr(mesg='newp')

    def __str__(self):
        raise s_exc.SynErr(mesg='newp')

    def __repr__(self):
        return 'Newp'

linesbuf = b'''
vertex.link
woot.com
'''.strip(b'\n')

jsonsbuf = b'''
{"fqdn": "vertex.link"}
{"fqdn": "woot.com"}
'''.strip(b'\n')

class StormTypesTest(s_test.SynTest):

    async def test_stormtypes_lib_private(self):
        # a lib flagged _storm_lib_private is omitted from generated docs
        # (getLibDocs) and from the help command's child-lib listing
        # (_getChildLibs); sibling libs without the flag are not.

        class TstPrivBase(s_stormtypes.Lib):
            '''A test lib namespace.'''
            _storm_lib_path = ('tstpriv',)

        class TstPrivPub(s_stormtypes.Lib):
            '''A public child test lib.'''
            _storm_lib_path = ('tstpriv', 'pub')

        class TstPrivPriv(s_stormtypes.Lib):
            '''A private child test lib.'''
            _storm_lib_private = True
            _storm_lib_path = ('tstpriv', 'priv')

        reg = s_stormtypes.registry
        for ctor in (TstPrivBase, TstPrivPub, TstPrivPriv):
            reg.registerLib(ctor)

        try:
            async with self.getTestCore() as core:

                docs = await core.getStormDocs()
                paths = [tuple(d['path']) for d in docs['libraries']]
                self.isin(('lib', 'tstpriv'), paths)
                self.isin(('lib', 'tstpriv', 'pub'), paths)
                self.notin(('lib', 'tstpriv', 'priv'), paths)

                msgs = await core.stormlist('help $lib.tstpriv')
                self.stormIsInPrint('$lib.tstpriv.pub', msgs)
                self.stormNotInPrint('$lib.tstpriv.priv', msgs)

        finally:
            for path in (('tstpriv',), ('tstpriv', 'pub'), ('tstpriv', 'priv')):
                reg.delStormLib(path)

    async def test_stormtypes_cortex_edition_help(self):
        # the interactive help renders the edition note from the same doc info
        # the generated reference uses, so an edition-gated library says so in
        # both places rather than only in the docs

        class TstEdHelpLib(s_stormtypes.Lib):
            '''A test lib from another edition.'''
            _cortex_edition = 'Test Edition'
            _storm_lib_path = ('tstedhelp',)
            _storm_locals = (
                {'name': 'thing', 'desc': 'Do the thing.',
                 'type': {'type': 'function', '_funcname': '_methThing',
                          'args': (),
                          'returns': {'type': 'str', 'desc': 'The thing.'}}},
            )

            async def _methThing(self):
                return 'thing'

        reg = s_stormtypes.registry
        reg.registerLib(TstEdHelpLib)

        try:
            async with self.getTestCore() as core:

                msgs = await core.stormlist('help --verbose $lib.tstedhelp')

                # the library's own note implies it for its members
                self.stormIsInPrint('> [!NOTE]\n> `$lib.tstedhelp` is only available in Test Edition.', msgs)
                self.stormNotInPrint('`$lib.tstedhelp.thing` is only available', msgs)

                # a library declaring no edition says nothing about one
                msgs = await core.stormlist('help --verbose $lib.time')
                self.stormNotInPrint('is only available in', msgs)

                # the terse form is a one line summary per library, so the note
                # belongs only to the verbose form which renders the full entry
                msgs = await core.stormlist('help $lib.tstedhelp')
                self.stormNotInPrint('is only available in', msgs)

        finally:
            reg.delStormLib(('tstedhelp',))

    async def test_stormtypes_cortex_edition(self):
        # A command definition may name the edition which provides it, for one
        # that is not part of every Cortex. getStormDocs() reports it on that
        # command only, so a client can tell which commands a given Cortex
        # actually has.
        async with self.getTestCore() as core:

            # prime the getStormDocs() cache before the package is added, so a
            # cache that fails to invalidate on addStormPkg would still show
            # the pre-package command set below.
            predocs = await core.getStormDocs()
            self.notin('tsted.marked', {c.get('name') for c in predocs['commands']})

            await core.addStormPkg({
                'name': 'tsted',
                'version': '1.1.1',
                'commands': [
                    {'name': 'tsted.marked', 'storm': '$lib.print(marked)',
                     '_edition': 'Test Edition'},
                    {'name': 'tsted.plain', 'storm': '$lib.print(plain)'},
                ],
            })

            docs = await core.getStormDocs()
            cmds = {c.get('name'): c for c in docs['commands']}

            self.eq('Test Edition', cmds['tsted.marked'].get('edition'))
            self.notin('edition', cmds['tsted.plain'])
            self.notin('edition', cmds['uniq'])

            self.eq('Test Edition', core.stormcmds['tsted.marked']._cortex_edition)
            self.none(core.stormcmds['tsted.plain']._cortex_edition)

            # a class-backed command has no definition to take one from
            self.none(core.stormcmds['uniq']._cortex_edition)

            # the syn:cmd runt node carries it the same way it carries package,
            # and leaves it unset for a command which declares none
            self.len(1, await core.nodes('syn:cmd=tsted.marked +:edition="Test Edition"'))
            self.len(1, await core.nodes('syn:cmd=tsted.plain -:edition'))
            self.len(1, await core.nodes('syn:cmd=uniq -:edition'))

            nodes = await core.nodes('syn:cmd:edition="Test Edition"')
            self.eq(('tsted.marked',), tuple(n.ndef[1] for n in nodes))

            # a class-backed command takes its edition from the class rather
            # than a definition, and its runt node carries it the same way
            class TstEdCmd(s_storm.Cmd):
                '''Run the classy test command.'''
                name = 'tsted.classy'
                _cortex_edition = 'Other Edition'

            core.addStormCmd(TstEdCmd)

            self.len(1, await core.nodes('syn:cmd=tsted.classy +:edition="Other Edition"'))

            # addStormCmd() must invalidate the getStormDocs() cache too
            docs = await core.getStormDocs()
            cmds = {c.get('name'): c for c in docs['commands']}
            self.eq('Other Edition', cmds['tsted.classy'].get('edition'))

            await core.delStormPkg('tsted')

            # delStormPkg() must invalidate the getStormDocs() cache
            docs = await core.getStormDocs()
            cmds = {c.get('name'): c for c in docs['commands']}
            self.notin('tsted.marked', cmds)
            self.notin('tsted.plain', cmds)

    async def test_stormtypes_docs_cache(self):
        # getLibDocs()/getTypeDocs() cache their full-surface (no argument)
        # result on the registry, invalidated only by (de)registration; a
        # selector call always returns a freshly built list.

        reg = s_stormtypes.registry

        libdocs1 = reg.getLibDocs()
        libdocs2 = reg.getLibDocs()
        self.true(libdocs1 is libdocs2)

        typedocs1 = reg.getTypeDocs()
        typedocs2 = reg.getTypeDocs()
        self.true(typedocs1 is typedocs2)

        # a selector call never returns the cached full-surface object, and
        # never populates or consults the cache either
        timelib = reg._LIBREG[('time',)]
        sel1 = reg.getLibDocs(timelib)
        sel2 = reg.getLibDocs(timelib)
        self.false(sel1 is sel2)
        self.true(reg.getLibDocs() is libdocs1)

        class TstCacheLib(s_stormtypes.Lib):
            '''A test lib for cache invalidation.'''
            _storm_lib_path = ('tstcachelib',)

        reg.registerLib(TstCacheLib)
        try:
            libdocs3 = reg.getLibDocs()
            self.false(libdocs3 is libdocs1)
            paths = [tuple(d['path']) for d in libdocs3]
            self.isin(('lib', 'tstcachelib'), paths)

            # a second call is cached again until the next mutation
            self.true(reg.getLibDocs() is libdocs3)
        finally:
            reg.delStormLib(('tstcachelib',))

        libdocs4 = reg.getLibDocs()
        self.false(libdocs4 is libdocs3)
        paths = [tuple(d['path']) for d in libdocs4]
        self.notin(('lib', 'tstcachelib'), paths)

        class TstCacheType(s_stormtypes.Prim):
            '''A test type for cache invalidation.'''
            _storm_typename = 'tstcachetype'
            _storm_locals = ()

        reg.registerType(TstCacheType)
        try:
            typedocs3 = reg.getTypeDocs()
            self.false(typedocs3 is typedocs1)
            paths = [tuple(d['path']) for d in typedocs3]
            self.isin(('tstcachetype',), paths)
        finally:
            reg.delStormType('TstCacheType')

        typedocs4 = reg.getTypeDocs()
        self.false(typedocs4 is typedocs3)
        paths = [tuple(d['path']) for d in typedocs4]
        self.notin(('tstcachetype',), paths)

    async def test_stormtypes_storm_docs_cache_svc(self):
        # a service-delivered package bypasses the public addStormPkg/
        # delStormPkg wrappers ( _runStormSvcInit / _delStormSvcPkg push
        # pkg:add / pkg:del and call _delStormPkg directly ), so the
        # getStormDocs() cache must still invalidate on that path.

        class DocsCacheSvc(s_test.StubStormSvc):
            celltype = 'docscachesvc'
            _storm_svc_pkg = {  # type: ignore
                'name': 'docscachepkg',
                'version': '0.0.1',
                'commands': (
                    {'name': 'docscache.cmd', 'storm': '[ ]'},
                ),
            }

        async with self.getTestDmon() as dmon:

            dmon.share('docscachesvc', DocsCacheSvc())
            host, port = dmon.addr
            url = f'tcp://127.0.0.1:{port}/docscachesvc'

            async with self.getTestCore() as core:

                # prime the cache before the service is added
                predocs = await core.getStormDocs()
                self.notin('docscache.cmd', {c.get('name') for c in predocs['commands']})

                await core.nodes(f'service.add docscachesvc {url}')
                await core.nodes('$lib.service.wait(docscachesvc)')

                docs = await core.getStormDocs()
                self.isin('docscache.cmd', {c.get('name') for c in docs['commands']})

                await core.nodes('service.del docscachesvc')

                docs = await core.getStormDocs()
                self.notin('docscache.cmd', {c.get('name') for c in docs['commands']})

    async def test_stormtypes_copy(self):

        async with self.getTestCore() as core:
            item = await core.callStorm('''
            $item = ({"foo": {"bar": "baz"}, "hehe": []})
            $copy = $lib.copy($item)
            $item.foo.bar = hehe
            $copy.hehe.append(lolz)
            return($copy)
            ''')
            self.eq('baz', item['foo']['bar'])
            self.eq(['lolz'], item['hehe'])

            item = await core.callStorm('''
            $item = ([1, 2, 3])
            $copy = $lib.copy($item)
            $item.append((4))
            return($copy)
            ''')
            self.eq((1, 2, 3), item)

            self.eq('woot', await core.callStorm('return($lib.copy(woot))'))
            self.eq(10, await core.callStorm('return($lib.copy((10)))'))
            self.eq(None, await core.callStorm('return($lib.copy((null)))'))
            self.eq(True, await core.callStorm('return($lib.copy((true)))'))
            self.eq(False, await core.callStorm('return($lib.copy((false)))'))
            self.eq(b'V', await core.callStorm('return($lib.copy($x))', opts={'vars': {'x': b'V'}}))

            self.eq('node', await core.callStorm('[ inet:ip=1.2.3.4 ] return($lib.utils.type($lib.copy($node)))'))
            self.eq('noderef', await core.callStorm('inet:ip=1.2.3.4 [ :asn=5 ] return($lib.utils.type($lib.copy(:asn)))'))

            ret = await core.callStorm('''
                [ inet:ip=1.2.3.4 ]
                $d = ({
                    "n": $node,
                    "p": :asn,
                })
                $d = $lib.copy($d)
                return( ([$lib.utils.type($d.n), $lib.utils.type($d.p)]) )
            ''')
            self.eq(('node', 'noderef'), ret)

            ret = await core.callStorm('''
                [ inet:ip=1.2.3.4 ]
                $d = ([$node, :asn])
                $d = $lib.copy($d)
                return( ([$lib.utils.type($d.0), $lib.utils.type($d.1)]) )
            ''')
            self.eq(('node', 'noderef'), ret)

            await core.nodes('$lib.vault.add(gvault, test, global, (null), ({}), ({}))')

            self.eq('vault', await core.callStorm('return($lib.utils.type($lib.copy($lib.vault.byname(gvault))))'))

            ret = await core.callStorm('''
                $d = ({"vault": $lib.vault.byname(gvault)})
                $c = $lib.copy($d)
                return($lib.utils.type($c.vault))
            ''')
            self.eq('vault', ret)

            # copy cmdopts containing a node (CmdOpts._storm_copy NotMsgpackSafe fallback)
            pdef = {
                'name': 'testcopy',
                'desc': 'test',
                'version': '0.0.1',
                'commands': [{
                    'name': 'test.copycmdopts',
                    'cmdargs': (
                        ('item', {}),
                    ),
                    'storm': '''
                        $copy = $lib.copy($cmdopts)
                        $lib.print($lib.utils.type($copy.item))
                    '''
                }],
            }
            await core.addStormPkg(pdef)
            msgs = await core.stormlist('[ inet:ip=1.2.3.4 ] test.copycmdopts $node')
            self.stormIsInPrint('node', msgs)

            # is not a Prim
            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.copy($lib))')

            # nested value is not a Prim
            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.copy(([$lib])))')

            # is not a Prim
            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.copy($lib.print))')

            # does not support copy()
            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.copy($lib.auth.users.byname(root)))')

            # nested type which contains a object that does not support copy()
            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.copy(({"lib": $lib})))')

            # Query (argv {...} embedded query) is copyable
            self.eq('storm:query', await core.callStorm('return($lib.utils.type($lib.copy(${ inet:ipv4 })))'))

            # Query nested in a dict (the $lib.copy($cmdopts) pattern in trigger.add)
            self.eq('storm:query', await core.callStorm('return($lib.utils.type($lib.copy(({"q": ${ inet:ipv4 }})).q))'))

    async def test_stormtypes_valu(self):

        async with self.getTestCore() as core:

            await core.nodes('[ inet:ip=1.2.3.4 :asn=5 ]')
            await core.nodes('[ test:int=7 :loc=us :seen=(2020, 2021) ]')
            await core.nodes('[ test:str=ps :poly={[ test:int=5 ]} ]')

            # a non-form scalar secondary prop derefs to a generic valu
            self.eq(('valu', 'loc'), await core.callStorm('test:int=7 return(($lib.utils.type(:loc), :loc.type))'))

            # a form-valued secondary prop derefs to a noderef
            self.eq(('noderef', 'inet:asn'),
                    await core.callStorm('inet:ip=1.2.3.4 return(($lib.utils.type(:asn), :asn.type))'))

            # a poly prop holding a form value derefs to a noderef
            self.eq(('noderef', 'test:int'),
                    await core.callStorm('test:str=ps return(($lib.utils.type(:poly), :poly.type))'))

            # a poly prop holding a non-form type value derefs to a generic valu
            self.eq(('valu', 'ival'), await core.callStorm('test:int=7 return(($lib.utils.type(:seen), :seen.type))'))

            # the generic valu exposes type/value like a noderef
            self.eq(('loc', 'us'), await core.callStorm('test:int=7 $x=:loc return(($x.type, $x))'))

            # a non-form scalar valu compares with raw-python equality semantics
            self.true(await core.callStorm('test:int=7 $x=:loc return(($x = "us"))'))
            self.false(await core.callStorm('test:int=7 $x=:loc return(($x = "nope"))'))

            # expression comparisons are type-aware: the rhs is normed through
            # the value's model type, so a time valu compares against a time.
            await core.nodes('[ test:str=t2019 :tick=2019 ]')
            await core.nodes('[ test:str=t2021 :tick=2021 ]')
            q = 'test:str=$valu $time=:tick return(($time > "2020"))'
            self.false(await core.callStorm(q, opts={'vars': {'valu': 't2019'}}))
            self.true(await core.callStorm(q, opts={'vars': {'valu': 't2021'}}))

            # the typed value may be on either side of the operator
            self.true(await core.callStorm('test:str=t2021 $time=:tick return(("2020" < $time))'))

            # and it works inline as a filter against a node property valu
            self.len(1, await core.nodes('test:str=t2019 test:str=t2021 +(:tick > "2020")'))

            # a non-form poly valu round-trips back into a poly prop (Poly.norm)
            self.eq((1577836800000000, 1609459200000000, 31622400000000),
                    await core.callStorm('test:int=7 $x=:seen | spin | [test:int=9 :seen=$x] return(:seen)'))

            # a generic (non-form) valu still round-trips as a filter, matching
            # the original node and the copy we just made
            self.len(2, await core.nodes('test:int=7 $x=:seen | spin | test:int +:seen=$x'))
            self.eq('valu', await core.callStorm('test:int=7 return($lib.utils.type($lib.copy(:seen)))'))

            # a multi-member poly prop lifts/filters by exact (type, value) match
            # (Poly.getStorCmprs): store the same raw value under two member types
            # so the value alone is ambiguous and only the type disambiguates it.
            await core.nodes('[ test:str=polya :poly=${[ test:str=foo ]} ]')
            await core.nodes('[ test:str=polyb :poly=${[ test:str=foo ]} ]')
            await core.nodes('[ test:str=polyc :poly=${[ test:lowstr=foo ]} ]')

            # a bare value norms across every member type and so matches all three
            self.len(3, await core.nodes('test:str:poly=foo'))
            self.len(3, await core.nodes('test:str.created +:poly=foo'))

            # a typed valu constrains the match to the exact (type, value), so the
            # test:lowstr member (same raw value) is excluded from both lift and filter
            self.eq({'polya', 'polyb'},
                    {n.ndef[1] for n in await core.nodes('test:str=polya $x=:poly | spin | test:str +:poly=$x')})
            self.eq({'polya', 'polyb'},
                    {n.ndef[1] for n in await core.nodes('test:str=polya $x=:poly test:str:poly=$x')})

            # a poly prop holding a non-form member value, derefed through the $node.props yields
            # a generic valu rather than a noderef
            await core.nodes('[ test:str=tagged +#foo.bar ]')
            self.eq(('valu', 'int'),
                    await core.callStorm('syn:tag=foo.bar return(($lib.utils.type($node.props.depth), $node.props.depth.type))'))

            # exercise the python level dunder and iteration behavior of the typed Valu primitive directly
            vi = s_stormtypes.Valu((('int', 5), None))

            self.eq(5, int(vi))
            self.eq(5.0, float(vi))
            self.eq(5, range(10)[vi])
            self.true(bool(vi))
            self.false(bool(s_stormtypes.Valu((('int', 0), None))))

            # __lt__ against another Valu and against a bare value
            self.true(vi < s_stormtypes.Valu((('int', 6), None)))
            self.false(s_stormtypes.Valu((('int', 6), None)) < vi)
            self.true(vi < 6)
            self.false(vi < 5)

            # iterating a non-iterable typed value raises a StormRuntimeError
            with self.raises(s_exc.StormRuntimeError):
                await alist(vi.iter())

    async def test_stormtypes_modlbasetype(self):

        import decimal
        # base python scalars map to their canonical model type name
        self.eq('bool', s_stormtypes.modlBaseType(True))
        self.eq('int', s_stormtypes.modlBaseType(5))
        self.eq('str', s_stormtypes.modlBaseType('foo'))
        self.eq('hugenum', s_stormtypes.modlBaseType(1.2))
        self.eq('hugenum', s_stormtypes.modlBaseType(decimal.Decimal('1.2')))

        # bytes (and other types) have no canonical base model type
        self.none(s_stormtypes.modlBaseType(b'V'))
        self.none(s_stormtypes.modlBaseType(('a', 'b')))

        async with self.getTestCore() as core:
            # every mapped name resolves to a usable model type that can norm/repr the value
            for valu in (True, 5, 'foo'):
                tobj = core.model.reqType(s_stormtypes.modlBaseType(valu))
                norm, _ = await tobj.norm(valu)
                self.isinstance(tobj.repr(norm), str)

            # float/Decimal anchor to hugenum, which norms via the Number primitive
            tobj = core.model.reqType('hugenum')
            for valu in (s_stormtypes.Number(1.5), s_stormtypes.Number(decimal.Decimal('1.2'))):
                norm, _ = await tobj.norm(valu)
                self.isinstance(tobj.repr(norm), str)

    async def test_stormtypes_jsonstor(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex
            self.none(await core.callStorm('return($lib.jsonstor.get(foo))'))
            self.false(await core.callStorm('return($lib.jsonstor.has(foo))'))
            self.none(await core.callStorm('return($lib.jsonstor.get(foo, prop=bar))'))
            self.true(await core.callStorm('return($lib.jsonstor.set(hi, ({"foo": "bar", "baz": "faz"})))'))
            self.true(await core.callStorm('return($lib.jsonstor.set(bye/bye, ({"zip": "zop", "bip": "bop"})))'))
            self.true(await core.callStorm('return($lib.jsonstor.has(bye/bye))'))
            self.eq('bar', await core.callStorm('return($lib.jsonstor.get(hi, prop=foo))'))
            self.eq({'foo': 'bar', 'baz': 'faz'}, await core.callStorm('return($lib.jsonstor.get(hi))'))

            await core.callStorm('$lib.jsonstor.set(hi, hehe, prop=foo)')
            items = await core.callStorm('''
            $list = ()
            for $item in $lib.jsonstor.iter(bye) { $list.append($item) }
            return($list)
            ''')
            self.eq(items, (
                (('bye', ), {'zip': 'zop', 'bip': 'bop'}),
            ))
            self.true(await core.callStorm('return($lib.jsonstor.del(bye/bye, prop=zip))'))
            self.none(await core.callStorm('return($lib.jsonstor.get(bye/bye, prop=zip))'))
            self.true(await core.callStorm('return($lib.jsonstor.del(bye/bye))'))
            self.none(await core.callStorm('return($lib.jsonstor.get(bye/bye))'))

            visi = await core.auth.addUser('visi')
            asvisi = {'user': visi.iden}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.get(foo))', opts=asvisi)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.has(foo))', opts=asvisi)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.set(foo, bar))', opts=asvisi)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.del(foo))', opts=asvisi)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('for $item in $lib.jsonstor.iter() {}', opts=asvisi)

            # cache helpers

            self.none(await core.callStorm('return($lib.jsonstor.cacheget(foo/bar, baz))'))

            ret = await core.callStorm('return($lib.jsonstor.cacheset(foo/bar, baz, ({"bam": 1})))')
            asof = ret.get('asof')

            self.eq({
                'asof': asof,
                'data': {'bam': 1},
                'key': 'baz',
            }, await core.callStorm('return($lib.jsonstor.get($pth))', opts={'vars': {'pth': ret['path']}}))

            await asyncio.sleep(0.1)

            self.none(await core.callStorm('return($lib.jsonstor.cacheget(foo/bar, baz))'))
            self.eq({'bam': 1}, await core.callStorm('return($lib.jsonstor.cacheget(foo/bar, baz, asof="-1day"))'))
            self.eq({'bam': 1}, await core.callStorm('return($lib.jsonstor.cacheget((foo, bar), baz, asof="-1day"))'))

            self.eq({
                'asof': asof,
                'data': {'bam': 1},
                'key': 'baz',
            }, await core.callStorm('return($lib.jsonstor.cacheget(foo/bar, baz, asof="-1day", envl=(true)))'))

            self.none(await core.callStorm('return($lib.jsonstor.cacheget(foo/bar, (baz, true), asof="-1day"))'))

            self.nn(await core.callStorm('return($lib.jsonstor.cacheset(foo/bar, (baz, true), ({"bam": 2})))'))
            await asyncio.sleep(0.1)

            scmd = 'return($lib.jsonstor.cacheget(foo/bar, (baz, true), asof="-1day"))'
            self.eq({'bam': 2}, await core.callStorm(scmd))

            self.nn(await core.callStorm('return($lib.jsonstor.cacheset((foo, bar), baz, ({"bam": 3})))'))
            await asyncio.sleep(0.1)

            self.eq({'bam': 3}, await core.callStorm('return($lib.jsonstor.cacheget(foo/bar, baz, asof="-1day"))'))

            path = ('cells', core.iden, 'foo', 'bar')
            items = sorted(await alist(clus.jsonstor.getPathObjs(path)), key=lambda x: x[1]['asof'])
            self.len(2, items)
            self.true(all(len(item[0]) == 1 and s_common.isguid(item[0][0]) for item in items))
            [item[1].pop('asof') for item in items]
            self.eq({'key': ('baz', 'true'), 'data': {'bam': 2}}, items[0][1])
            self.eq({'key': 'baz', 'data': {'bam': 3}}, items[1][1])

            self.true(await core.callStorm('return($lib.jsonstor.cachedel(newp/newp, nah))'))
            self.true(await core.callStorm('return($lib.jsonstor.cachedel(foo/bar, baz))'))
            self.true(await core.callStorm('return($lib.jsonstor.cachedel((foo, bar), (baz, true)))'))
            await self.agenlen(0, clus.jsonstor.getPathObjs(path))

            with self.raises(s_exc.NoSuchType):
                await core.callStorm('return($lib.jsonstor.cacheset(foo/bar, $lib.queue, (1)))')

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.cacheget(foo, bar))', opts=asvisi)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.cacheset(foo, bar, baz))', opts=asvisi)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.jsonstor.cachedel(foo, bar))', opts=asvisi)

    async def test_stormtypes_registry(self):

        class NewpType(s_stormtypes.StormType):
            _storm_locals = ()
            _storm_typename = 'storm:type:newp'

        self.notin('storm:type:newp', s_stormtypes.registry.known_types)
        self.notin('storm:type:newp', s_stormtypes.registry.undefined_types)
        s_stormtypes.registry.registerType(NewpType)
        self.isin('storm:type:newp', s_stormtypes.registry.known_types)
        self.notin('storm:type:newp', s_stormtypes.registry.undefined_types)
        s_stormtypes.registry.delStormType(NewpType.__name__)

        self.notin('storm:type:newp', s_stormtypes.registry.known_types)
        self.isin('storm:type:newp', s_stormtypes.registry.undefined_types)

        # Remove the modification from the global
        s_stormtypes.registry.undefined_types.discard('storm:type:newp')

    async def test_stormtypes_stormrepr_default(self):

        class NewpType(s_stormtypes.StormType):
            _storm_locals = ()
            _storm_typename = 'storm:type:newp:repr'

        self.eq('storm:type:newp:repr', await NewpType().stormrepr())

    async def test_stormtypes_registry_defaults(self):

        # A sequence default is declared as a tuple, matching the callsig. Ruff B006
        # is what keeps a mutable default out of the callsig itself.

        class NewpLib:

            async def lookup(self, fqdn, types=('A',)):  # pragma: no cover
                pass

        def newpinfo(defv):
            return {'name': 'lookup', 'desc': 'Look it up.',
                    'type': {'type': 'function', '_funcname': 'lookup',
                             'args': (
                                 {'name': 'fqdn', 'type': 'str', 'desc': 'The FQDN.'},
                                 {'name': 'types', 'type': 'list', 'default': defv,
                                  'desc': 'The types.'},
                             ),
                             'returns': {'type': 'list', 'desc': 'The records.'}}}

        s_stormtypes.registry._validateInfo(NewpLib, newpinfo(('A',)), 'NewpLib')

        with self.raises(AssertionError):
            s_stormtypes.registry._validateInfo(NewpLib, newpinfo(('B',)), 'NewpLib')

        with self.raises(AssertionError):
            s_stormtypes.registry._validateInfo(NewpLib, newpinfo('A'), 'NewpLib')

    async def test_storm_debug(self):

        async with self.getTestCore() as core:
            self.true(await core.callStorm('return($lib.debug)', opts={'debug': True}))
            await core.addStormPkg({
                'name': 'hehe',
                'version': '1.1.1',
                'modules': [
                    {'name': 'hehe', 'storm': 'function getDebug() { return($lib.debug) }'},
                ],
                'commands': [
                    {'name': 'hehe.haha', 'storm': 'if $lib.debug { $lib.print(hehe.haha) }'},
                ],
            })

            self.false(await core.callStorm('return($lib.import(hehe).getDebug())'))
            self.true(await core.callStorm('return($lib.import(hehe, debug=(1)).getDebug())'))
            self.true(await core.callStorm('$lib.debug = (1) return($lib.import(hehe).getDebug())'))
            msgs = await core.stormlist('$lib.debug = (1) hehe.haha')
            self.stormIsInPrint('hehe.haha', msgs)

    async def test_storm_doubleadd_pkg(self):
        async with self.getTestCore() as core:
            async with core.beholder() as wind:
                pkg = {
                    'name': 'hehe',
                    'version': '1.1.1',
                    'modules': [
                        {'name': 'hehe', 'storm': 'function getDebug() { return($lib.debug) }'},
                    ],
                    'commands': [
                        {'name': 'hehe.haha', 'storm': 'if $lib.debug { $lib.print(hehe.haha) }'},
                    ],
                }

                # all but the first of these should bounce
                for i in range(5):
                    await core.addStormPkg(pkg)

                pkg['version'] = '1.2.3'

                # all but the first of these should bounce
                for i in range(5):
                    await core.addStormPkg(pkg)

            events = []
            async for m in wind:
                events.append(m)
            self.len(2, events)
            self.eq('pkg:add', events[0]['event'])
            self.eq('hehe', events[0]['info']['name'])
            self.eq('1.1.1', events[0]['info']['version'])

            self.eq('pkg:add', events[1]['event'])
            self.eq('hehe', events[1]['info']['name'])
            self.eq('1.2.3', events[1]['info']['version'])

    async def test_storm_private(self):
        async with self.getTestCore() as core:
            await core.addStormPkg({
                'name': 'hehe',
                'version': '1.1.1',
                'modules': [
                    {'name': 'hehe',
                     'storm': '''
                        $pub = 'foo'
                        $_pub = 'bar'
                        $__priv = 'baz'
                        $___priv = 'baz'
                        function pubFunc() { return($__priv) }
                        function __privFunc() { return($__priv) }
                        function _pubFunc() { return($__privFunc()) }
                     '''},
                ]
            })

            self.eq('foo', await core.callStorm('return($lib.import(hehe).pub)'))
            self.eq('bar', await core.callStorm('return($lib.import(hehe)._pub)'))
            self.eq('baz', await core.callStorm('return($lib.import(hehe).pubFunc())'))
            self.eq('baz', await core.callStorm('return($lib.import(hehe)._pubFunc())'))

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('return($lib.import(hehe).__priv)')

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('return($lib.import(hehe).___priv)')

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('return($lib.import(hehe).__privFunc())')

    async def test_storm_node_tags(self):
        async with self.getTestCore() as core:
            await core.nodes('[ test:comp=(20, haha) +#foo +#bar test:comp=(30, hoho) ]')

            q = '''
            test:comp
            for $tag in $node.tags() {
                -> test:int [ +#$tag ]
            }
            '''

            await core.nodes(q)

            self.len(1, await core.nodes('test:int#foo'))
            self.len(1, await core.nodes('test:int#bar'))

            q = '''
            test:comp
            for $tag in $node.tags(fo*) {
                -> test:int [ -#$tag ]
            }
            '''
            await core.nodes(q)

            self.len(0, await core.nodes('test:int#foo'))
            self.len(1, await core.nodes('test:int#bar'))

            await core.nodes('test:comp [+#foo.thing1.cool +#bar.thing2.cool +#bar.thing3.notcool.newp +#bar.thing3.notcool.yup]')
            ret = await core.callStorm('test:comp return ( $node.tags(leaf=true) )')
            self.eq(set(ret), {'foo.thing1.cool', 'bar.thing2.cool', 'bar.thing3.notcool.newp', 'bar.thing3.notcool.yup'})

            ret = await core.callStorm('test:comp return ( $node.tags(glob="*.*.cool", leaf=true) )')
            self.eq(set(ret), {'foo.thing1.cool', 'bar.thing2.cool'})

            ret = await core.callStorm('test:comp return ( $node.tags(glob="*.*.notcool.*", leaf=false) )')
            self.eq(set(ret), {'bar.thing3.notcool.yup', 'bar.thing3.notcool.newp'})

    async def test_node_globtags(self):

        def check_fire_mesgs(storm_mesgs, expected_data):
            tmesgs = [m[1] for m in storm_mesgs if m[0] == 'storm:fire']
            self.len(1, tmesgs)
            test_data = set(tmesgs[0].get('data', {}).get('globs'))
            self.eq(test_data, expected_data)

        async with self.getTestCore() as core:
            q = '''[test:str=woot
                    +#foo.bar.baz.faz
                    +#foo.bar.jaz.faz
                    +#foo.knight.day.faz]'''
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # explicit behavior tests
            q = 'test:str=woot $globs=$node.globtags("foo.*.*.faz") $lib.fire(test, globs=$globs) -test:str'
            mesgs = await core.stormlist(q)
            e = {('bar', 'baz'), ('bar', 'jaz'), ('knight', 'day')}
            check_fire_mesgs(mesgs, e)

            q = 'test:str=woot $globs=$node.globtags("foo.bar.*") $lib.fire(test, globs=$globs) -test:str'
            mesgs = await core.stormlist(q)
            e = {'baz', 'jaz'}
            check_fire_mesgs(mesgs, e)

            q = 'test:str=woot $globs=$node.globtags("foo.bar.*.*") $lib.fire(test, globs=$globs) -test:str'
            mesgs = await core.stormlist(q)
            e = {('baz', 'faz'), ('jaz', 'faz')}
            check_fire_mesgs(mesgs, e)

            q = 'test:str=woot $globs=$node.globtags("foo.bar.**") $lib.fire(test, globs=$globs) -test:str'
            mesgs = await core.stormlist(q)
            e = {'baz', 'baz.faz', 'jaz', 'jaz.faz'}
            check_fire_mesgs(mesgs, e)

            q = 'test:str=woot $globs=$node.globtags("foo.bar.*.*.*") $lib.fire(test, globs=$globs) -test:str'
            mesgs = await core.stormlist(q)
            e = set()
            check_fire_mesgs(mesgs, e)

            # For loop example for a single-match case
            q = '''test:str=woot
            for $part in $node.globtags("foo.bar.*") {
                [test:str=$part]
            }'''
            mesgs = await core.stormlist(q)
            self.len(1, await core.nodes('test:str=baz'))
            self.len(1, await core.nodes('test:str=jaz'))

            # For loop example for a multi-match case
            q = '''test:str=woot
                for ($part1, $part2, $part3) in $node.globtags("foo.*.*.*") {
                    [test:str=$part1] -test:str=woot [+#$part3]
                }'''
            mesgs = await core.stormlist(q)
            self.len(1, await core.nodes('test:str=bar'))
            self.len(1, await core.nodes('test:str=knight'))
            self.len(2, await core.nodes('#faz'))

    async def test_storm_node_difftags(self):
        async with self.getTestCore() as core:

            retn = await core.callStorm('[ test:str=foo ] return($node.difftags((["foo", "bar"])))')
            self.sorteq(retn['adds'], ['foo', 'bar'])
            self.eq(retn['dels'], [])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo", "bar"]), apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['foo', 'bar'])

            retn = await core.callStorm('[ test:str=foo ] return($node.difftags((["foo", "bar"])))')
            self.eq(retn['adds'], [])
            self.eq(retn['dels'], [])

            retn = await core.callStorm('test:str=foo return($node.difftags((["foo", "baz"])))')
            self.eq(retn['adds'], ['baz'])
            self.eq(retn['dels'], ['bar'])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo", "baz.bar"]), apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['foo', 'baz', 'baz.bar'])

            nodes = await core.nodes('test:str=foo [-#$node.tags()]')
            self.eq(nodes[0].getTagNames(), [])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo", "baz.bar"]), prefix=test, apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['test', 'test.foo', 'test.baz', 'test.baz.bar'])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo", "baz"]), prefix=test, apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['test', 'test.foo', 'test.baz'])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo", "baz"]), prefix=baz, apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['test', 'test.foo', 'test.baz', 'baz', 'baz.foo', 'baz.baz'])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo", "baz", ""]), apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['foo', 'baz'])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo-bar", ""]), apply=(true), norm=(true))')
            self.sorteq(nodes[0].getTagNames(), ['foo_bar'])

            nodes = await core.nodes('test:str=foo $node.difftags((["foo-bar", "foo", "baz"]), apply=(true))')
            self.sorteq(nodes[0].getTagNames(), ['foo', 'baz'])

            await core.setTagModel("foo", "regex", (None, "[a-zA-Z]{3}"))

            nodes = await core.nodes('test:str=foo $tags=(["foo", "foo.a"]) [ -#$tags ]')
            self.eq(nodes[0].getTagNames(), ['baz'])

            # applying the diff is a tag add/del and is permissioned as one
            layriden = core.getView().wlyr.iden

            user = await core.auth.addUser('lowly')
            await user.addRule((True, ('view', 'read')), gateiden=core.getView().iden)

            useropts = {'user': user.iden}

            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:str=foo $node.difftags((["hehe"]), apply=(true))', opts=useropts)

            await user.addRule((True, ('node', 'tag', 'add')), gateiden=layriden)

            # the add is now allowed, but removing "baz" still needs the del perm
            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:str=foo $node.difftags((["hehe"]), apply=(true))', opts=useropts)

            # and nothing was applied by the denied call
            self.eq((await core.nodes('test:str=foo'))[0].getTagNames(), ['baz'])

            await user.addRule((True, ('node', 'tag', 'del')), gateiden=layriden)

            nodes = await core.nodes('test:str=foo $node.difftags((["hehe"]), apply=(true))', opts=useropts)
            self.eq(nodes[0].getTagNames(), ['hehe'])

    async def test_storm_lib_base(self):
        pdef = {
            'name': 'foo',
            'desc': 'test',
            'version': '0.0.1',
            'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
            'modules': [
                {
                    'name': 'test',
                    'storm': '$valu=$modconf.valu function getvalu() { return($valu) }',
                    'modconf': {'valu': 'foo'},
                },
                {
                    'name': 'test.modconf',
                    'storm': '''
                        $__endpoints = $modconf.endpoints
                        function geturl() { return($__endpoints.x.url) }
                        function seturl() { $__endpoints.x.url = newp return($__endpoints.x.url) }
                        function copyurl() { $c = $lib.copy($modconf) $c.endpoints.x.url = copied return($c.endpoints.x.url) }
                    ''',
                    'modconf': {
                        'source': 'foo',
                        'endpoints': {'x': {'url': 'https://good.example'}},
                        'items': [1, [2, 3], {'k': 'v'}],
                    },
                },
                {
                    'name': 'test.danger',
                    'storm': '''
                        init { $src=(null) }
                        function genSrc() { if $src { return ($src) } [meta:source=(s1,)] $src=$node return ($node) }
                        $genSrc()
                        '''
                }
            ],
            'commands': [
            ],
        }
        async with self.getTestCore() as core:

            with self.raises(s_exc.NoSuchType):
                await core.nodes('$lib.cast(newp, asdf)')

            with self.raises(s_exc.NoSuchType):
                await core.nodes('$lib.trycast(newp, asdf)')

            with self.raises(s_exc.NoSuchType):
                await core.callStorm('return($lib.repr(newp, asdf))')

            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.repr(taxonomy, (null)))')

            self.eq('1234', await core.callStorm('return($lib.repr(str, 1234))'))
            self.eq('1234', await core.callStorm('return($lib.repr(int, (1234)))'))

            # typed prop values repr by a type name or by a (poly) prop name
            await core.nodes('[ inet:fqdn=repr.com :seen=(2020, 2021) +#repr=(2020, 2021) ]')
            await core.nodes('[ meta:feed=* :name=reprfeed :latest=2020 ]')

            ival = '2020-01-01T00:00:00Z - 2021-01-01T00:00:00Z'
            for q, valu in (
                ('inet:fqdn=repr.com return($lib.repr(ival, :seen))', ival),
                ('inet:fqdn=repr.com return($lib.repr(ival, $node.props.seen))', ival),
                ('inet:fqdn=repr.com return($lib.repr(ival, #repr))', ival),
                ('inet:fqdn=repr.com return($lib.repr(inet:fqdn:seen, :seen))', ival),
                ('inet:fqdn=repr.com return($lib.repr(time, :seen.min))', '2020-01-01T00:00:00Z'),
                ('meta:feed:name=reprfeed return($lib.repr(time, :latest))', '2020-01-01T00:00:00Z'),
                ('meta:feed:name=reprfeed return($lib.repr(time, $node.props.latest))', '2020-01-01T00:00:00Z'),
                ('meta:feed:name=reprfeed return($lib.repr(meta:feed:name, :name))', 'reprfeed'),
                ('meta:feed:name=reprfeed return($lib.repr(meta:feed:name, $node.props.name))', 'reprfeed'),
                ('inet:fqdn=repr.com return($lib.repr(inet:fqdn, $node))', 'repr.com'),
                ('inet:fqdn=repr.com return($lib.repr(inet:dns:a:fqdn, $node))', 'repr.com'),
            ):
                self.eq(valu, await core.callStorm(q))

            self.eq(4, await core.callStorm('$x = asdf return($x.size())'))
            self.eq(2, await core.callStorm('$x = asdf return($x.find(d))'))
            self.eq(None, await core.callStorm('$x = asdf return($x.find(v))'))

            self.eq(('f', 'o', 'o'), await core.callStorm('$x = () $x.extend((f, o, o)) return($x)'))
            self.eq(('f', 'o', 'o'), await core.callStorm('$x = (f, o, o) $x.extend((null)) return($x)'))
            self.eq(('f', 'o', 'o', None, 'b'), await core.callStorm('$x = (f, o, o) $x.extend(((null), b)) return($x)'))
            self.eq(('o', 'o', 'b', 'a'), await core.callStorm('$x = (f, o, o, b, a, r) return($x.slice(1, 5))'))
            self.eq(('o', 'o', 'b', 'a', 'r'), await core.callStorm('$x = (f, o, o, b, a, r) return($x.slice(1))'))

            self.true(await core.callStorm('return($lib.trycast(inet:ip, 1.2.3.4).0)'))
            self.false(await core.callStorm('return($lib.trycast(inet:ip, asdf).0)'))

            ok, valu = await core.callStorm('return($lib.trycast(inet:ip, asdf))')
            self.false(ok)
            self.eq(valu['err'], 'BadTypeValu')
            self.true(valu['errfile'].endswith('synapse/models/inet.py'))
            self.eq(valu['errinfo'], {
                'mesg': 'Invalid IP address: asdf',
            })
            self.gt(valu['errline'], 0)
            self.eq(valu['errmsg'], "BadTypeValu: mesg='Invalid IP address: asdf'")

            self.eq((4, 0x01020304), await core.callStorm('return($lib.trycast(inet:ip, 1.2.3.4).1)'))

            # trycast/cast a property instead of a form/type

            self.true(await core.callStorm('return($lib.trycast(test:guid:size, 1234).0)'))
            self.false(await core.callStorm('return($lib.trycast(test:guid:size, newp).0)'))
            self.eq(1234, await core.callStorm('return($lib.cast(test:guid:size, 1234))'))

            # bool casts return booleans
            self.true(await core.callStorm('return($lib.cast(bool, 1))') is True)
            self.true(await core.callStorm('return($lib.cast(bool, 0))') is False)
            self.true(await core.callStorm('return($lib.cast(bool, (true)))') is True)
            self.true(await core.callStorm('return($lib.cast(bool, (false)))') is False)
            self.eq((True, True), await core.callStorm('return($lib.trycast(bool, yes))'))
            self.true((await core.callStorm('return($lib.trycast(bool, yes))'))[1] is True)
            self.eq('valu', await core.callStorm('return($lib.utils.type($lib.cast(bool, 1)))'))

            # casting a mutable type (data) returns the raw structure, not a typed value
            self.eq(('1', '2', '3'), await core.callStorm('return($lib.cast(data, (1, 2, 3)))'))
            self.eq((True, ('4', '5')), await core.callStorm('return($lib.trycast(data, (4, 5)))'))

            self.true(await core.callStorm('$x=(foo,bar) return($x.has(foo))'))
            self.false(await core.callStorm('$x=(foo,bar) return($x.has(newp))'))
            self.false(await core.callStorm('$x=(foo,bar) return($x.has((foo,bar)))'))

            await core.addStormPkg(pdef)
            nodes = await core.nodes('[ inet:asn=$lib.min(20, (0x30)) ]')
            self.len(1, nodes)
            self.eq(20, nodes[0].ndef[1])

            nodes = await core.nodes('[ inet:asn=$lib.min(20, (10, 30)) ]')
            self.len(1, nodes)
            self.eq(10, nodes[0].ndef[1])

            nodes = await core.nodes('[ inet:asn=$lib.max(20, 0x30) ]')
            self.len(1, nodes)
            self.eq(0x30, nodes[0].ndef[1])

            nodes = await core.nodes('[ inet:asn=$lib.max(20, (10, 30)) ]')
            self.len(1, nodes)
            self.eq(30, nodes[0].ndef[1])

            # $lib.min / $lib.max behavior with 1 item
            ret = await core.callStorm('$x = ([(1234)]) return ( $lib.min($x) )')
            self.eq(ret, 1234)

            ret = await core.callStorm('return ( $lib.min(1234) )')
            self.eq(ret, 1234)

            ret = await core.callStorm('$x = ([(1234)]) return ( $lib.max($x) )')
            self.eq(ret, 1234)

            ret = await core.callStorm('return ( $lib.max(1234) )')
            self.eq(ret, 1234)

            # $lib.min / $lib.max behavior with 0 items
            with self.raises(s_exc.BadArg):
                await core.callStorm('$lib.max()')

            with self.raises(s_exc.BadArg):
                await core.callStorm('$l=() $lib.max($l)')

            with self.raises(s_exc.BadArg):
                await core.callStorm('$lib.min()')

            with self.raises(s_exc.BadArg):
                await core.callStorm('$l=() $lib.min($l)')

            nodes = await core.nodes('[ inet:asn=$lib.len(asdf) ]')
            self.len(1, nodes)
            self.eq(4, nodes[0].ndef[1])

            nodes = await core.nodes('[ test:str=$lib.guid() test:str=$lib.guid() ]')
            self.len(2, nodes)
            self.true(s_common.isguid(nodes[0].ndef[1]))
            self.true(s_common.isguid(nodes[1].ndef[1]))
            self.ne(nodes[0].ndef[1], nodes[1].ndef[1])

            nodes = await core.nodes('[ test:str=$lib.guid(hehe,haha) test:str=$lib.guid(hehe,haha) ]')
            self.len(2, nodes)
            self.true(s_common.isguid(nodes[0].ndef[1]))
            self.true(s_common.isguid(nodes[1].ndef[1]))
            self.eq(nodes[0].ndef[1], nodes[1].ndef[1])

            self.ne(s_common.guid('foo'), await core.callStorm('return($lib.guid(foo))'))
            self.eq(s_common.guid('foo'), await core.callStorm('return($lib.guid(valu=foo))'))

            with self.raises(s_exc.BadArg) as ectx:
                await core.callStorm('return($lib.guid(foo, valu=bar))')
            self.eq('Valu cannot be specified if positional arguments are provided', ectx.exception.errinfo['mesg'])

            with self.raises(s_exc.NoSuchType):
                await core.callStorm('return($lib.guid(valu=$lib))')

            # text typed values use their nid normalized (lower cased) form for
            # guid construction so guids deconflict text the same way nodes do.
            await core.nodes('[ test:str=ps :text="Foo Bar" :hehe="KeepCase" ]')

            guid = await core.callStorm('test:str=ps return($lib.guid(valu=:text))')
            self.eq(s_common.guid('foo bar'), guid)
            self.ne(s_common.guid('Foo Bar'), guid)

            # an untyped literal is taken verbatim (no model type, no nid norm)
            self.eq(s_common.guid('Foo Bar'), await core.callStorm('return($lib.guid(valu="Foo Bar"))'))

            # the same normalization applies to positional args
            self.eq(
                await core.callStorm('test:str=ps return($lib.guid(:text))'),
                await core.callStorm('return($lib.guid("foo bar"))'))
            self.ne(
                await core.callStorm('test:str=ps return($lib.guid(:text))'),
                await core.callStorm('return($lib.guid("Foo Bar"))'))

            # a non text typed value (case sensitive str) keeps the default (identity) nid norm
            self.eq(s_common.guid('KeepCase'), await core.callStorm('test:str=ps return($lib.guid(valu=:hehe))'))

            async with core.getLocalProxy() as prox:
                mesgs = [m async for m in prox.storm('$lib.print("hi there")') if m[0] == 'print']
                self.len(1, mesgs)
                self.stormIsInPrint('hi there', mesgs)

                mesgs = [m async for m in prox.storm('[ inet:fqdn=vertex.link inet:fqdn=woot.com ] $lib.print(:zone)')]
                mesgs = [m for m in mesgs if m[0] == 'print']
                self.len(2, mesgs)
                self.eq('vertex.link', mesgs[0][1]['mesg'])
                self.eq('woot.com', mesgs[1][1]['mesg'])

                mesgs = [m async for m in prox.storm('$s=hello $num=$(42+43) $lib.print(`woot at: {$s} {$num}`)')]
                self.stormIsInPrint('woot at: hello 85', mesgs)

            # lib.sorted()
            q = '''
                $set = $lib.set(c, b, a)
                for $x in $lib.sorted($set) {
                    [ test:str=$x ]
                }
            '''
            nodes = await core.nodes(q)
            self.len(3, nodes)
            self.eq(nodes[0].ndef[1], 'a')
            self.eq(nodes[1].ndef[1], 'b')
            self.eq(nodes[2].ndef[1], 'c')

            q = '''
                $set = $lib.set(c, b, a)
                for $x in $lib.sorted($set, reverse=(true)) {
                    [ test:str=$x ]
                }
            '''
            nodes = await core.nodes(q)
            self.len(3, nodes)
            self.eq(nodes[0].ndef[1], 'c')
            self.eq(nodes[1].ndef[1], 'b')
            self.eq(nodes[2].ndef[1], 'a')

            # lib.sorted() of a dict yields sorted (key, value) items
            q = '''
                $items = ([])
                for $item in $lib.sorted(({"c": 1, "a": 3, "b": 2})) { $items.append($item) }
                return($items)
            '''
            self.eq(await core.callStorm(q), (('a', 3), ('b', 2), ('c', 1)))

            # a bare python dict (passed via runtime vars) sorts its items
            q = '''
                $items = ([])
                for $item in $lib.sorted($d) { $items.append($item) }
                return($items)
            '''
            self.eq(await core.callStorm(q, opts={'vars': {'d': {'c': 1, 'a': 3, 'b': 2}}}),
                    (('a', 3), ('b', 2), ('c', 1)))

            q = '''
                $items = ([])
                for $item in $lib.sorted(({"c": 1, "a": 3, "b": 2}), reverse=(true)) { $items.append($item) }
                return($items)
            '''
            self.eq(await core.callStorm(q), (('c', 1), ('b', 2), ('a', 3)))

            # lib.sorted() of a Dict subclass (node:props) routes through iter()
            # rather than reaching into the underlying object directly.
            q = '''
                [ test:int=10 :loc=us.va ]
                $items = ([])
                for $item in $lib.sorted($node.props) { $items.append($item.0) }
                return($items)
            '''
            items = await core.callStorm(q)
            self.eq(items, tuple(sorted(items)))
            self.isin('loc', items)

            # $lib.import
            q = '$test = $lib.import(test) $lib.print($test)'
            msgs = await core.stormlist(q)
            self.stormIsInPrint('Imported Module test', msgs)
            q = '$test = $lib.import(newp)'
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'NoSuchName')
            self.eq(erfo[1][1].get('name'), 'newp')

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('$test = $lib.import(test) $test.modconf.valu=bar')

            self.eq('foo', await core.callStorm('return($lib.import(test).getvalu())'))
            self.eq('foo', await core.callStorm('return($lib.import(test).getvalu())', opts={'readonly': True}))

            with self.raises(s_exc.IsReadOnly):
                await core.callStorm('return($lib.import(test.danger).src)', opts={'readonly': True})

            # $modconf is deeply read-only for importers and for the module itself
            imp = '$p = $lib.import(test.modconf) '
            for mutate in (
                '$p.modconf.endpoints.x.url = evil',
                '$p.modconf.endpoints.x = ({})',
                '$p.modconf.foo = bar',
                '$p.modconf.items.append(x)',
                '$p.modconf.items.pop()',
                '$p.modconf.items.extend((x,))',
                '$p.modconf.items.sort()',
                '$p.modconf.items.reverse()',
                '$p.modconf.items.rem((1))',
                '$i = (0) $p.modconf.items.$i = x',
                '$i = (0) $p.modconf.items.index(1).$i = x',
                '$p.modconf.items.index(1).append(x)',
                '$p.modconf.items.index(2).k = x',
                '$lib.dict.update($p.modconf, ({"a": 1}))',
                '$lib.dict.pop($p.modconf, source)',
                '$lib.dict.pop($p.modconf, newp)',
                '$lib.dict.values($p.modconf.endpoints).index(0).url = evil',
                '$lib.dict.values($p.modconf).index(2).append(x)',
                '$p.seturl()',
            ):
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.callStorm(imp + mutate)
                self.isin('read-only', cm.exception.get('mesg'))

            self.eq('https://good.example', await core.callStorm(imp + 'return($p.geturl())'))
            self.eq('https://good.example', await core.callStorm(imp + 'return($p.modconf.endpoints.x.url)'))
            self.eq(('source', 'endpoints', 'items', 'pkgmeta'), await core.callStorm(imp + 'return($lib.dict.keys($p.modconf))'))
            self.eq('https://good.example', await core.callStorm(imp + 'return($lib.dict.values($p.modconf.endpoints).index(0).url)'))
            self.eq('dict:readonly', await core.callStorm(imp + 'return($lib.utils.type($lib.dict.values($p.modconf.endpoints).index(0)))'))
            self.eq('copied', await core.callStorm(imp + 'return($p.copyurl())'))
            self.eq('https://good.example', await core.callStorm(imp + 'return($p.geturl())'))

            # reads, iteration, and copies still work and are detached from the module
            self.eq('foo', await core.callStorm(imp + 'return($p.modconf.source)'))
            self.eq(3, await core.callStorm(imp + 'return($lib.len($p.modconf.items))'))
            self.eq(3, await core.callStorm(imp + 'return($p.modconf.items.index(1).index(1))'))
            self.eq('v', await core.callStorm(imp + 'return($p.modconf.items.index(2).k)'))
            self.eq('https://good.example', await core.callStorm(imp + '''
                for ($name, $info) in $p.modconf.endpoints { return($info.url) }
            '''))
            self.eq(6, await core.callStorm(imp + '''
                $sum = (0)
                for $item in $p.modconf.items.index(1) { $sum = $($sum + $item) }
                for $item in $p.modconf.items { if ($item = 1) { $sum = $($sum + 1) } }
                return($sum)
            '''))

            q = imp + '''
                $s = $p.modconf.items.slice(1)
                $s.index(0).append(4)
                $s.index(1).k = changed
                $u = $p.modconf.items.unique()
                $u.index(1).append(5)
                $u.index(2).k = changed
                $c = $lib.copy($p.modconf.items)
                $c.index(1).append(6)
                return(($p.modconf.items.index(1), $p.modconf.items.index(2)))
            '''
            self.eq(((2, 3), {'k': 'v'}), await core.callStorm(q))

            # read-only values are not mutable: hashable, set members, and usable as parameter defaults
            self.eq(1, await core.callStorm(imp + 'return($lib.set($p.modconf).size())'))
            q = '$i = $p.modconf.items return($lib.set($i.index(1), $i.index(1)).size())'
            self.eq(1, await core.callStorm(imp + q))
            q = '$i = $p.modconf.items return($lib.set($i.index(1), $i.index(2)).size())'
            self.eq(2, await core.callStorm(imp + q))
            self.eq('foo', await core.callStorm(imp + 'function f(x=$p.modconf) { return($x.source) } return($f())'))

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm(imp + 'function f(x=$p.modconf) { $x.foo = bar return() } $f()')

            # read-only values report distinct, registered type names; copies are plain
            self.eq('dict:readonly', await core.callStorm(imp + 'return($lib.utils.type($p.modconf))'))
            self.eq('dict:readonly', await core.callStorm(imp + 'return($lib.utils.type($p.modconf.endpoints.x))'))
            self.eq('list:readonly', await core.callStorm(imp + 'return($lib.utils.type($p.modconf.items))'))
            self.eq('list:readonly', await core.callStorm(imp + 'return($lib.utils.type($p.modconf.items.index(1)))'))
            self.eq('dict', await core.callStorm(imp + 'return($lib.utils.type($lib.copy($p.modconf)))'))
            self.eq('list', await core.callStorm(imp + 'return($lib.utils.type($lib.copy($p.modconf.items)))'))
            self.isin('dict:readonly', s_stormtypes.registry.known_types)
            self.isin('list:readonly', s_stormtypes.registry.known_types)

            msgs = await core.stormlist(imp + '$lib.print($p.modconf) help $p.modconf.items')
            self.stormIsInPrint('A read-only list.', msgs)

            rodict = s_stormtypes.ReadOnlyDict({'a': 1, 'b': [1, {'c': 2}]})
            self.false(rodict.ismutable())
            self.eq(hash(rodict), hash(s_stormtypes.ReadOnlyDict({'b': [1, {'c': 2}], 'a': 1})))
            self.ne(hash(rodict), hash(s_stormtypes.ReadOnlyDict({'a': 1})))

            rolist = s_stormtypes.ReadOnlyList([1, [2], {'k': 'v'}])
            self.false(rolist.ismutable())
            self.eq(hash(rolist), hash(s_stormtypes.ReadOnlyList([1, [2], {'k': 'v'}])))
            self.ne(hash(rolist), hash(s_stormtypes.ReadOnlyList([1])))

            mods = await core.getStormMods()
            self.len(3, mods)
            mods['test']['modconf']['valu'] = 'bar'
            mods = await core.getStormMods()
            self.eq('foo', mods['test']['modconf']['valu'])

            # lib.len()
            opts = {
                'vars': {
                    'true': True,
                    'list': [1, 2, 3],
                    'dict': {'k1': 'v1', 'k2': 'v2'},
                    'str': '1138',
                    'bytes': b'o'
                }
            }

            self.eq(4, await core.callStorm('return($lib.len($str))', opts=opts))
            self.eq(3, await core.callStorm('return($lib.len($list))', opts=opts))
            self.eq(2, await core.callStorm('return($lib.len($dict))', opts=opts))
            self.eq(1, await core.callStorm('return($lib.len($bytes))', opts=opts))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$lib.print($lib.len($true))', opts=opts)
            self.eq(cm.exception.get('mesg'), 'Object builtins.bool does not have a length.')

            mesgs = await core.stormlist('$lib.print((1,(2),3))')
            self.stormIsInPrint("['1', 2, '3']", mesgs)

            mesgs = await core.stormlist('$lib.print(${ $foo=bar })')
            self.stormIsInPrint('storm:query: " $foo=bar "', mesgs)

            mesgs = await core.stormlist('$lib.print($lib.set(1,2,3))')
            self.stormIsInPrint("'1'", mesgs)
            self.stormIsInPrint("'2'", mesgs)
            self.stormIsInPrint("'3'", mesgs)

            mesgs = await core.stormlist('$lib.print(({"foo": "1", "bar": "2"}))')
            self.stormIsInPrint("'foo': '1'", mesgs)
            self.stormIsInPrint("'bar': '2'", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.dict)')
            self.stormIsInPrint("Library $lib.dict", mesgs)

            mesgs = await core.stormlist('$lib.print($lib)')
            self.stormIsInPrint("Library $lib", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.queue.add(testq))')
            self.stormIsInPrint("queue: testq", mesgs)

            mesgs = await core.stormlist('$lib.pprint((1,2,3))')
            self.stormIsInPrint("('1', '2', '3')", mesgs)

            mesgs = await core.stormlist('$lib.pprint(({"foo": "1", "bar": "2"}))')
            self.stormIsInPrint("'foo': '1'", mesgs)
            self.stormIsInPrint("'bar': '2'", mesgs)

            mesgs = await core.stormlist('$lib.pprint($lib)')
            self.stormIsInPrint("LibBase object", mesgs)

            mesgs = await core.stormlist('$lib.pprint(newp, clamp=2)')
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'BadArg')
            self.isin('Invalid clamp length.', err[1].get('mesg'))

            # lib.guid()
            opts = {'vars': {'x': {'foo': 'bar'}, 'y': ['foo']}}
            guid00 = await core.callStorm('return($lib.guid($x, $y))', opts=opts)
            guid01 = await core.callStorm('$x=({"foo": "bar"}) $y=(foo,) return($lib.guid($x, $y))')
            self.eq(guid00, guid01)

            guid00 = await core.callStorm('return($lib.guid(foo))')
            guid01 = await core.callStorm('[test:str=foo] return($lib.guid($node))')
            self.eq(guid00, guid01)

            guid = await core.callStorm('return($lib.guid($lib.undef))')
            self.eq(s_common.guid(()), guid)

            guid = await core.callStorm('return($lib.guid(($lib.undef,)))')
            self.eq(s_common.guid(((),)), guid)

            guid = await core.callStorm('$foo = ($lib.undef,) return($lib.guid(({"foo": $foo})))')
            self.eq(s_common.guid(({'foo': ()},)), guid)

            mesgs = await core.stormlist('function foo() { test:str } $lib.guid($foo())')
            self.stormIsInErr('can not serialize \'async_generator\'', mesgs)

            # lib.range()
            q = 'for $v in $lib.range($stop, start=$start, step=$step) { $lib.fire(range, v=$v) }'

            async def getseqn(genr, name, key):
                seqn = []
                async for mtyp, info in genr:
                    if mtyp != 'storm:fire':
                        continue
                    self.eq(info.get('type'), name)
                    seqn.append(info.get('data', {}).get(key))
                return seqn

            opts = {'vars': {'stop': 3, 'start': None, 'step': None}}
            items = await getseqn(core.storm(q, opts), 'range', 'v')
            self.eq(items, [0, 1, 2])

            opts = {'vars': {'stop': 3, 'start': 1, 'step': None}}
            items = await getseqn(core.storm(q, opts), 'range', 'v')
            self.eq(items, [1, 2])

            opts = {'vars': {'stop': 5, 'start': 0, 'step': 2}}
            items = await getseqn(core.storm(q, opts), 'range', 'v')
            self.eq(items, [0, 2, 4])

            opts = {'vars': {'stop': 0, 'start': 4, 'step': None}}
            items = await getseqn(core.storm(q, opts), 'range', 'v')
            self.eq(items, [])

            opts = {'vars': {'stop': 0, 'start': 4, 'step': -1}}
            items = await getseqn(core.storm(q, opts), 'range', 'v')
            self.eq(items, [4, 3, 2, 1])

            tags = await core.callStorm('return($lib.tags.prefix((foo, bar, "foo.baz", "."), visi))')
            self.eq(tags, ('visi.foo', 'visi.bar', 'visi.foo_baz'))

            tags = await core.callStorm('return($lib.tags.prefix((foo, bar, "foo.baz"), visi, ispart=(true)))')
            self.eq(tags, ('visi.foo', 'visi.bar', 'visi.foo.baz'))

            tags = await core.callStorm('return($lib.tags.prefix((null), visi))')
            self.eq(tags, ())

            self.none(await core.callStorm('[it:dev:str=visi] return($node.data.cacheget(foo))'))

            await core.callStorm('it:dev:str=visi $node.data.cacheset(foo, bar)')
            envl = await core.callStorm('it:dev:str=visi return($node.data.get(foo))')
            self.nn(envl.get('asof'))
            self.eq('bar', envl.get('data'))

            self.none(await core.callStorm('it:dev:str=visi return($node.data.cacheget(foo))'))
            self.eq('bar', await core.callStorm('it:dev:str=visi return($node.data.cacheget(foo, asof="-30days"))'))

            lowuser = await core.auth.addUser('lowuser')

            aslow = {'user': lowuser.iden}
            await lowuser.addRule((False, ('auth', 'self', 'set')))
            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.auth.users.byname(lowuser).setPasswd(hehehaha)', opts=aslow)
            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.auth.users.byname(lowuser).setEmail(v@vtx.lk)', opts=aslow)
            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.auth.users.byname(lowuser).name = derpuser', opts=aslow)
            with self.raises(s_exc.AuthDeny):
                async with core.getLocalProxy(user='lowuser') as proxy:
                    await proxy.setUserPasswd(lowuser.iden, 'hehehaha')

            nodes = await core.nodes('[ inet:ip=1.2.3.4 ]')
            n1nid = nodes[0].intnid()

            iden = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'view': iden}
            await core.nodes('[ ou:org=* ou:org=* ]', opts=opts)
            self.eq(2, await core.callStorm('return($lib.len($lib.layer.get().getStorNodes()))', opts=opts))

            nodes = await core.nodes('[ test:guid=c0dc5dc1f7c3d27b725ef3015422f8e2 +(refs)> { inet:ip=1.2.3.4 } ]')
            n2nid = nodes[0].intnid()
            expN1 = [('refs', n1nid, False)]
            expN2 = [('refs', n2nid, False)]

            edges = await core.callStorm('''
                $edges = ([])
                test:guid=c0dc5dc1f7c3d27b725ef3015422f8e2
                for $i in $lib.layer.get().getEdgesByN1($node.nid) { $edges.append($i) }
                fini { return($edges) }
            ''')
            self.eq(expN1, edges)

            edges = await core.callStorm('''
                $edges = ([])
                test:guid=c0dc5dc1f7c3d27b725ef3015422f8e2
                for $i in $lib.layer.get().getEdgesByN1($node.nid, verb=refs) { $edges.append($i) }
                fini { return($edges) }
            ''')
            self.eq(expN1, edges)

            edges = await core.callStorm('''
                $edges = ([])
                test:guid=c0dc5dc1f7c3d27b725ef3015422f8e2
                for $i in $lib.layer.get().getEdgesByN1($node.nid, verb=newp) { $edges.append($i) }
                fini { return($edges) }
            ''')
            self.eq([], edges)

            edges = await core.callStorm('''
                $edges = ([])
                inet:ip=1.2.3.4
                for $i in $lib.layer.get().getEdgesByN2($node.nid) { $edges.append($i) }
                fini { return($edges) }
            ''')
            self.eq(expN2, edges)

            edges = await core.callStorm('''
                $edges = ([])
                inet:ip=1.2.3.4
                for $i in $lib.layer.get().getEdgesByN2($node.nid, verb=refs) { $edges.append($i) }
                fini { return($edges) }
            ''')
            self.eq(expN2, edges)

            edges = await core.callStorm('''
                $edges = ([])
                inet:ip=1.2.3.4
                for $i in $lib.layer.get().getEdgesByN2($node.nid, verb=newp) { $edges.append($i) }
                fini { return($edges) }
            ''')
            self.eq([], edges)

            ret = await core.callStorm('''
                $n1 = { test:guid=c0dc5dc1f7c3d27b725ef3015422f8e2 return($node.nid) }
                $n2 = { inet:ip=1.2.3.4 return($node.nid) }
                return($lib.layer.get().hasEdge($n1, refs, $n2))
            ''')
            self.true(ret)

            ret = await core.callStorm('''
                $n1 = { test:guid=c0dc5dc1f7c3d27b725ef3015422f8e2 return($node.nid) }
                $n2 = { inet:ip=1.2.3.4 return($node.nid) }
                return($lib.layer.get().hasEdge($n1, newp, $n2))
            ''')
            self.false(ret)

            edges = await core.callStorm('''
                $edges = ([])
                for $i in $lib.layer.get().getEdges() { $edges.append($i) }
                return($edges)
            ''')
            self.isin((n2nid, 'refs', n1nid, False), edges)

            data = await core.callStorm('''
                $data = ({})
                it:dev:str=visi
                for ($name, $valu, $tomb) in $lib.layer.get().getNodeData($node.nid) { $data.$name = $valu }
                return($data)
            ''')
            foo = data.get('foo')
            self.nn(foo)
            self.nn(foo.get('asof'))
            self.eq('bar', foo.get('data'))

            msgs = await core.stormlist('$lib.print((null))')
            self.stormIsInPrint('null', msgs)
            self.stormNotInPrint('None', msgs)

            msgs = await core.stormlist('$lib.print((true))')
            self.stormIsInPrint('true', msgs)
            self.stormNotInPrint('True', msgs)

            msgs = await core.stormlist('$lib.print((false))')
            self.stormIsInPrint('false', msgs)
            self.stormNotInPrint('False', msgs)

            msgs = await core.stormlist('$lib.print($lib.undef)')
            self.stormIsInPrint('$lib.undef', msgs)

            msgs = await core.stormlist('auth.user.add visi')
            self.stormHasNoWarnErr(msgs)
            msgs = await core.stormlist('auth.user.addrule visi view.read')
            self.stormHasNoWarnErr(msgs)

            fork00 = await core.callStorm('return($lib.view.get().fork())')
            iden = fork00.get('iden')

            visi = await core.auth.getUserByName('visi')
            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.view.get().detach()', opts={'user': visi.iden, 'view': iden})

            await core.stormlist('$lib.view.get().detach()', opts={'view': iden})

            with self.raises(s_exc.BadArg):
                await core.nodes('$lib.view.get().detach()', opts={'view': iden})

            view = core.reqView(iden)

            self.none(view.parent)
            self.none(view.info.get('parent'))

            self.eq('0.0.0.1', await core.callStorm('return($lib.repr(inet:server.ip, ([4, 1])))'))

    async def test_storm_lib_raise_ctor(self):

        async with self.getTestCore() as core:

            # a real exception name reconstructs
            with self.raises(s_exc.BadArg):
                await core.callStorm('$lib.raise(BadArg, boom)')

            # an unknown name falls through to StormRaise carrying the name
            with self.raises(s_exc.StormRaise) as exc:
                await core.callStorm('$lib.raise(NotAClass, boom)')
            self.eq('NotAClass', exc.exception.get('errname'))

            # a name resolving to a non-exception attribute of synapse.exc must not be
            # called -- synapse.exc also exposes the sys module and helper functions, and
            # calling those produced an unrelated error rather than a storm one
            for name in ('sys', '_check_item'):
                with self.raises(s_exc.StormRaise) as exc:
                    await core.callStorm(f'$lib.raise({name}, boom)')
                self.eq(name, exc.exception.get('errname'))

    async def test_storm_lib_json_consts(self):
        async with self.getTestCore() as core:
            # $lib.null/true/false are removed and must raise NoSuchName
            with self.raises(s_exc.NoSuchName):
                await core.callStorm('$lib.null')

            with self.raises(s_exc.NoSuchName):
                await core.callStorm('$lib.true')

            with self.raises(s_exc.NoSuchName):
                await core.callStorm('$lib.false')

            # $lib.undef still works
            msgs = await core.stormlist('$lib.print($lib.undef)')
            self.stormIsInPrint('$lib.undef', msgs)
            # JSON-expression form evaluates correctly
            self.none(await core.callStorm('return((null))'))
            self.true(await core.callStorm('return((true))'))
            self.false(await core.callStorm('return((false))'))

    async def test_storm_lib_query(self):
        async with self.getTestCore() as core:
            # basic
            q = '''
            $foo = ${ [test:str=theevalthatmendo] }
            $foo.exec()
            '''
            await core.nodes(q)
            nodes = await core.nodes('test:str=theevalthatmendo')
            self.len(1, nodes)

            # the raw query text is readable without executing the query
            text = await core.callStorm('$q = ${ [test:str=hehe] } return($q.text)')
            self.eq(' [test:str=hehe] ', text)

            # ...and is the text, not the stormrepr() wrapper
            self.notin('storm:query', text)

            # unparsed, so an unresolved variable is not evaluated
            text = await core.callStorm('$q = ${ [test:str=$newp] } return($q.text)')
            self.eq(' [test:str=$newp] ', text)

            # survives a copy
            text = await core.callStorm('$q = $lib.copy(${ [test:str=hehe] }) return($q.text)')
            self.eq(' [test:str=hehe] ', text)

            # exec vars do not populate upwards
            q = '''
            $foo = "that is one neato burrito"
            $baz = ${ $bar=`wompwomp{$lib.guid()}` $lib.print("in exec") }
            $baz.exec()
            $lib.print(`post exec {$bar}`)
            [ test:str=$foo ]
            '''
            with self.raises(s_exc.NoSuchVar):
                await core.nodes(q)

            # make sure returns work
            q = '''
            $foo = $(10)
            $bar = ${ return ( $($foo+1) ) }
            [test:int=$bar.exec()]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:int', 11))

            # make sure it inherits the runt it's created in, not exec'd in
            q = '''
            $foo = ${$lib.print("look ma, my runt") $bing = $(0) }

            function foofunc() {
                $bing = $(99)
                yield $foo.exec()
                $lib.print(`bing is now {$bing}`)
                return ($(0))
            }

            $foofunc()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('look ma, my runt', msgs)
            self.stormIsInPrint('bing is now 99', msgs)

            # vars may be captured for each node flowing through them
            q = '''[(test:int=100 :loc=us.va) (test:int=200 :loc=us.ca)] $foo=:loc
            $q = ${ $lib.print($foo) } $q.exec()'''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('us.va', msgs)
            self.stormIsInPrint('us.ca', msgs)

            # Yield/iterator behavior
            nodes = await core.nodes('''
                function foo(x) {
                    return(${
                        [ inet:ip=$x ]
                    })
                }

                [it:dev:str=1.2.3.4]

                $genr = $foo($node.repr())

                -> { yield $genr }
            ''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            nodes = await core.nodes('''
                function foo(x) {
                    return( ${ [ inet:ip=$x ] } )
                }

                [it:dev:str=5.5.5.5]

                $genr = $foo($node.repr())

                $genr.exec()
            ''')
            self.len(1, await core.nodes('inet:ip=5.5.5.5'))

            msgs = await core.stormlist('''
                $embed = ${[inet:ip=1.2.3.4]}
                for $xnode in $embed {
                    $lib.print($xnode.repr())
                }
            ''')
            self.stormIsInPrint('1.2.3.4', msgs)

            q = '''[test:int=1 test:int=2]
            $currentNode = $node
            $q=${ [test:str=$currentNode.value] }
            yield $q
            '''
            nodes = await core.nodes(q)
            self.len(4, nodes)
            self.eq({n.ndef for n in nodes},
                    {('test:int', 1), ('test:int', 2), ('test:str', '1'), ('test:str', '2')})

            # You can toprim() as Query object.
            q = '''$q=${ $lib.print('fire in the hole') } $lib.fire('test', q=$q)
            '''
            msgs = await core.stormlist(q)
            fires = [m for m in msgs if m[0] == 'storm:fire']
            self.len(1, fires)
            self.eq(fires[0][1].get('data').get('q'),
                    " $lib.print('fire in the hole') ")

            q = '''
            $q=${ [test:int=1 test:int=2] }
            return($q.size())
            '''
            self.eq(2, await core.callStorm(q))

            q = '''
            $q=${ [test:int=1 test:int=2] return($node.value) }
            return($q.size())
            '''
            self.eq(0, await core.callStorm(q))

            q = '''
            $q=${ [test:int=1 test:int=2] fini { return((null)) } }
            return($q.size())
            '''
            self.eq(2, await core.callStorm(q))

            q = '''
            $q=${ [test:int=1 test:int=2 test:int=3] }
            return($q.size(limit=2))
            '''
            self.eq(2, await core.callStorm(q))

            q = '''
            $q=${ return( $lib.auth.users.byname(root).name ) }
            return ( $q.exec() )
            '''
            self.eq('root', await core.callStorm(q, opts={'readonly': True}))

            q = '''
            $q=${ test:int=1 }
            return ( $q.size() )
            '''
            self.eq(1, await core.callStorm(q, opts={'readonly': True}))

            with self.raises(s_exc.IsReadOnly):
                await core.callStorm('$foo=${ [test:str=readonly] } return ( $foo.exec() )', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.callStorm('$foo=${ [test:str=readonly] } return( $foo.size() )', opts={'readonly': True})

    async def test_storm_lib_node(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:str=woot :tick=2001] [ test:int=$node.is(test:str) ] +test:int')
            self.eq(1, nodes[0].ndef[1])

            # $node.pack() carries the virts, so the streamed node is asked for them too
            q = 'test:str=woot $lib.fire(name=pode, pode=$node.pack(dorepr=True))'
            msgs = await core.stormlist(q, opts={'node:opts': {'repr': True, 'virts': True}})
            pode = [m[1] for m in msgs if m[0] == 'node'][0]
            apode = [m[1].get('data').get('pode') for m in msgs if m[0] == 'storm:fire'][0]
            self.eq(pode[0], ('test:str', 'woot'))
            pode[1].pop('path')
            self.eq(pode, apode)

            self.eq('1.2.3.4', await core.callStorm('[ inet:server=1.2.3.4:80 ] return($node.repr(".ip"))'))
            self.eq('1.2.3.4', await core.callStorm('[ inet:flow=* :server=1.2.3.4:80 ] return($node.repr(server.ip))'))

            self.eq(None, await core.callStorm('[ inet:flow=* ] return($node.repr(server.ip))'))

            self.true(await core.callStorm('[ test:inhstr2=foo ] return($node.is(test:inhstr))'))
            self.true(await core.callStorm('test:inhstr2=foo return($node.is((test:inhstr3, test:inhstr2)))'))

            self.false(await core.callStorm('test:inhstr2=foo return($node.is(test:inhstr3))'))
            self.false(await core.callStorm('test:inhstr2=foo return($node.is((test:inhstr3, newp)))'))

            # is() also matches implemented interfaces
            self.true(await core.callStorm('[ test:hasiface=foo ] return($node.is(test:interface))'))
            self.true(await core.callStorm('test:hasiface=foo return($node.is((test:interface, newp)))'))
            self.true(await core.callStorm('test:hasiface=foo return($node.is(test:hasiface))'))
            self.false(await core.callStorm('[ test:str=foo ] return($node.is(test:interface))'))

    async def test_storm_lib_dict(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('$blah = ({"foo": "vertex.link"}) [ inet:fqdn=$blah.foo ]')
            self.len(1, nodes)
            self.eq('vertex.link', nodes[0].ndef[1])

            self.eq(2, await core.callStorm('$d=({"k1": "1", "k2": "2"}) return($lib.len($d))'))

            d = {'key1': 'val1', 'key2': None}
            opts = {'vars': {'d': d}}
            has = await core.callStorm('return($lib.dict.has($d, "key1"))', opts=opts)
            self.true(has)

            has = await core.callStorm('return($lib.dict.has($d, "key2"))', opts=opts)
            self.true(has)

            has = await core.callStorm('return($lib.dict.has($d, "key3"))', opts=opts)
            self.false(has)

            d = {'key1': 'val1', 'key2': 'val2'}
            opts = {'vars': {'d': d}}
            keys = await core.callStorm('return($lib.dict.keys($d))', opts=opts)
            self.eq(keys, ['key1', 'key2'])

            vals = await core.callStorm('return($lib.dict.values($d))', opts=opts)
            self.eq(vals, ['val1', 'val2'])

            val = await core.callStorm('return($lib.dict.pop($d, "key2"))', opts=opts)
            self.eq(val, 'val2')
            self.eq(d, {'key1': 'val1'})

            val = await core.callStorm('return($lib.dict.pop($d, "newp", "w00t"))', opts=opts)
            self.eq(val, 'w00t')
            self.eq(d, {'key1': 'val1'})

            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.dict.pop($d, "newp"))', opts=opts)

            await core.callStorm('$lib.dict.update($d, ({"foo": "bar"}))', opts=opts)
            self.eq(d, {'key1': 'val1', 'foo': 'bar'})

            msgs = await core.stormlist('$lib.dict.keys(([]))')
            self.stormIsInErr('valu argument must be a dict, not list.', msgs)

            msgs = await core.stormlist('$lib.dict.keys(1)')
            self.stormIsInErr('valu argument must be a dict, not str.', msgs)

            msgs = await core.stormlist('$lib.dict.keys((1))')
            self.stormIsInErr('valu argument must be a dict, not int.', msgs)

            msgs = await core.stormlist('$lib.dict.keys($lib.undef)')
            self.stormIsInErr('valu argument must be a dict, not undef.', msgs)

            # Exercise the _storm_* dispatch path with a Storm-side Dict literal.
            q = '''
                $d = ({"k1": "v1", "k2": "v2"})
                return((
                    $lib.dict.has($d, k1),
                    $lib.dict.has($d, k3),
                    $lib.dict.keys($d),
                    $lib.dict.values($d),
                ))
            '''
            (h1, h2, k, v) = await core.callStorm(q)
            self.true(h1)
            self.false(h2)
            self.eq(sorted(k), ['k1', 'k2'])
            self.eq(sorted(v), ['v1', 'v2'])

            q = '''
                $d = ({"k1": "v1", "k2": "v2"})
                $p = $lib.dict.pop($d, k1)
                $lib.dict.update($d, ({"k3": "v3"}))
                return(($p, $d))
            '''
            (popped, after) = await core.callStorm(q)
            self.eq(popped, 'v1')
            self.eq(after, {'k2': 'v2', 'k3': 'v3'})

            # Storm Dict pop with a missing key and a default.
            valu = await core.callStorm('$d = ({"k1": "v1"}) return($lib.dict.pop($d, newp, w00t))')
            self.eq(valu, 'w00t')

            # Storm Dict pop with a missing key and no default raises.
            with self.raises(s_exc.BadArg):
                await core.callStorm('$d = ({"k1": "v1"}) return($lib.dict.pop($d, newp))')

            # _update validates the other argument.
            msgs = await core.stormlist('$lib.dict.update($d, 1)', opts=opts)
            self.stormIsInErr('other argument must be a dict, not str.', msgs)

            # Non-dict types are rejected for all operations.
            msgs = await core.stormlist('$lib.dict.has(([1, 2, 3]), (2))')
            self.stormIsInErr('valu argument must be a dict, not list.', msgs)
            msgs = await core.stormlist('$lib.dict.values($lib.set(a, b, c))')
            self.stormIsInErr('valu argument must be a dict, not set.', msgs)
            msgs = await core.stormlist('$lib.dict.pop(1, foo)')
            self.stormIsInErr('valu argument must be a dict, not str.', msgs)

            # Exercise the CmdOpts overrides via $cmdopts inside a registered command.
            pdef = {
                'name': 'libdictcmdopts',
                'desc': 'test',
                'version': '0.0.1',
                'commands': [
                    {
                        'name': 'test.libdict.cmdopts',
                        'cmdargs': (
                            ('foo', {}),
                            ('--bar', {'default': False, 'action': 'store_true'}),
                        ),
                        'storm': '''
                            $lib.print(`has-foo:{$lib.dict.has($cmdopts, foo)}`)
                            $lib.print(`has-bar:{$lib.dict.has($cmdopts, bar)}`)
                            $lib.print(`has-newp:{$lib.dict.has($cmdopts, newp)}`)
                            $keys = $lib.dict.keys($cmdopts)
                            $lib.print(`nkeys:{$lib.len($keys)}`)
                            for $k in $keys { $lib.print(`k:{$k}`) }
                            $vals = $lib.dict.values($cmdopts)
                            $lib.print(`nvals:{$lib.len($vals)}`)
                            $lib.print($cmdopts)
                            try {
                                $lib.dict.pop($cmdopts, foo)
                            } catch StormRuntimeError as exc {
                                $lib.print(`pop-err:{$exc.mesg}`)
                            }
                            try {
                                $lib.dict.update($cmdopts, ({"foo": "hehe"}))
                            } catch StormRuntimeError as exc {
                                $lib.print(`update-err:{$exc.mesg}`)
                            }
                        '''
                    },
                ],
            }
            await core.addStormPkg(pdef)
            msgs = await core.stormlist('test.libdict.cmdopts hehe --bar')
            self.stormIsInPrint('has-foo:true', msgs)
            self.stormIsInPrint('has-bar:true', msgs)
            self.stormIsInPrint('has-newp:false', msgs)
            self.stormIsInPrint('nkeys:3', msgs)
            self.stormIsInPrint('k:foo', msgs)
            self.stormIsInPrint('k:bar', msgs)
            self.stormIsInPrint('nvals:3', msgs)
            self.stormIsInPrint("{'bar': true, 'foo': 'hehe', 'help': false}", msgs)
            self.stormIsInPrint('pop-err:CmdOpts may not be modified by the runtime', msgs)
            self.stormIsInPrint('update-err:CmdOpts may not be modified by the runtime', msgs)

            # $lib.globals (GlobalVars) integration with $lib.dict.*.
            q = '''
                $lib.globals.adminkey = sekrit
                $lib.globals.userkey = lessThanSekrit
                return((
                    $lib.dict.has($lib.globals, adminkey),
                    $lib.dict.has($lib.globals, newp),
                    $lib.dict.pop($lib.globals, adminkey),
                    $lib.dict.has($lib.globals, adminkey),
                    $lib.dict.pop($lib.globals, newp, fallback),
                ))
            '''
            (h1, h2, popped, h3, fallback) = await core.callStorm(q)
            self.true(h1)
            self.false(h2)
            self.eq(popped, 'sekrit')
            self.false(h3)
            self.eq(fallback, 'fallback')

            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.dict.pop($lib.globals, newp))')

            keys = await core.callStorm('return($lib.dict.keys($lib.globals))')
            self.isin('userkey', keys)
            vals = await core.callStorm('return($lib.dict.values($lib.globals))')
            self.isin('lessThanSekrit', vals)

            await core.callStorm('$lib.dict.update($lib.globals, ({"a": "1", "b": "2"}))')
            self.eq('1', await core.callStorm('return($lib.globals.a)'))
            self.eq('2', await core.callStorm('return($lib.globals.b)'))

            # $lib.vars (RuntVars) integration with $lib.dict.*.
            opts = {'vars': {'foo': 'bar'}}
            q = '''
                return((
                    $lib.dict.has($lib.vars, foo),
                    $lib.dict.has($lib.vars, newp),
                    $lib.dict.pop($lib.vars, foo),
                    $lib.dict.has($lib.vars, foo),
                    $lib.dict.pop($lib.vars, newp, fallback),
                ))
            '''
            (h1, h2, popped, h3, fallback) = await core.callStorm(q, opts=opts)
            self.true(h1)
            self.false(h2)
            self.eq(popped, 'bar')
            self.false(h3)
            self.eq(fallback, 'fallback')

            with self.raises(s_exc.BadArg):
                await core.callStorm('return($lib.dict.pop($lib.vars, newp))')

            q = '''
                $lib.dict.update($lib.vars, ({"runtv_a": "1", "runtv_b": "2"}))
                return(($lib.vars.runtv_a, $lib.vars.runtv_b, $lib.dict.has($lib.vars, runtv_a)))
            '''
            (a, b, has) = await core.callStorm(q)
            self.eq(a, '1')
            self.eq(b, '2')
            self.true(has)

            # $lib.env (EnvVars) integration: read-only via $lib.dict.*.
            with self.setTstEnvars(SYN_STORM_ENV_FOO='hehe'):
                self.true(await core.callStorm('return($lib.dict.has($lib.env, SYN_STORM_ENV_FOO))'))
                self.false(await core.callStorm('return($lib.dict.has($lib.env, SYN_STORM_ENV_NEWP))'))
                keys = await core.callStorm('return($lib.dict.keys($lib.env))')
                self.eq(keys, ['SYN_STORM_ENV_FOO'])
                vals = await core.callStorm('return($lib.dict.values($lib.env))')
                self.eq(vals, ['hehe'])

                self.eq(1, await core.callStorm('return($lib.len($lib.env))'))

                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.callStorm('$lib.dict.pop($lib.env, SYN_STORM_ENV_FOO)')
                self.isin('$lib.env may not be modified by the runtime', exc.exception.get('mesg'))

                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.callStorm('$lib.dict.update($lib.env, ({"SYN_STORM_ENV_BAR": "x"}))')
                self.isin('$lib.env may not be modified by the runtime', exc.exception.get('mesg'))

            # $lib.len on $lib.vars returns count of runtime vars.
            nvars = await core.callStorm('return($lib.len($lib.vars))')
            self.gt(nvars, 0)

            # NodeProps integration with $lib.dict.*.
            q = '''
                [ inet:ip=1.2.3.4 :asn=20 ]
                return((
                    $lib.dict.has($node.props, asn),
                    $lib.dict.has($node.props, newp),
                    $lib.dict.keys($node.props),
                    $lib.dict.values($node.props),
                    $lib.dict.pop($node.props, asn),
                    $lib.dict.has($node.props, asn),
                    $lib.dict.pop($node.props, newp, fallback),
                ))
            '''
            (h1, h2, keys, vals, popped, h3, fallback) = await core.callStorm(q)
            self.true(h1)
            self.false(h2)
            self.isin('asn', keys)
            self.isin(('inet:asn', 20), vals)
            self.eq(popped, ('inet:asn', 20))
            self.false(h3)
            self.eq(fallback, 'fallback')

            with self.raises(s_exc.BadArg):
                await core.callStorm('inet:ip=1.2.3.4 return($lib.dict.pop($node.props, newp))')

            await core.callStorm('inet:ip=1.2.3.4 $lib.dict.update($node.props, ({"asn": "99"}))')
            self.eq(99, await core.callStorm('inet:ip=1.2.3.4 return(:asn)'))

            # PathMeta integration with $lib.dict.*.
            q = '''
                inet:ip=1.2.3.4
                $path.meta.foo = bar
                $path.meta.baz = qux
                return((
                    $lib.dict.has($path.meta, foo),
                    $lib.dict.has($path.meta, newp),
                    $lib.len($path.meta),
                    $lib.dict.pop($path.meta, foo),
                    $lib.dict.has($path.meta, foo),
                    $lib.dict.pop($path.meta, newp, fallback),
                ))
            '''
            (h1, h2, nlen, popped, h3, fallback) = await core.callStorm(q)
            self.true(h1)
            self.false(h2)
            self.eq(nlen, 2)
            self.eq(popped, 'bar')
            self.false(h3)
            self.eq(fallback, 'fallback')

            # PathVars integration with $lib.dict.*.
            q = '''
                inet:ip=1.2.3.4
                $path.vars.foo = bar
                return((
                    $lib.dict.has($path.vars, foo),
                    $lib.dict.has($path.vars, newp),
                    $lib.dict.pop($path.vars, foo),
                    $lib.dict.has($path.vars, foo),
                    $lib.dict.pop($path.vars, newp, fallback),
                ))
            '''
            (h1, h2, popped, h3, fallback) = await core.callStorm(q)
            self.true(h1)
            self.false(h2)
            self.eq(popped, 'bar')
            self.false(h3)
            self.eq(fallback, 'fallback')

            # $lib.dict.update where both args are plain Python dicts goes through the dict.update fast path.
            opts = {'vars': {'d': {'a': 1}, 'o': {'b': 2}}}
            await core.callStorm('$lib.dict.update($d, $o)', opts=opts)
            self.eq(opts['vars']['d'], {'a': 1, 'b': 2})

            # Dict._storm_update with a Python-dict `other` against a Dict-subclass `valu`.
            await core.callStorm('[inet:ip=2.3.4.5 :asn=20] $lib.dict.update($node.props, $o)',
                                 opts={'vars': {'o': {'asn': '88'}}})
            self.eq(88, await core.callStorm('inet:ip=2.3.4.5 return(:asn)'))

            with self.raises(s_exc.StormRuntimeError) as exc:
                await core.callStorm('return($lib.len($lib.globals))')
            self.isin('global:vars does not support length calculation.', exc.exception.get('mesg'))

            with self.setTstEnvars(SYN_STORM_ENV_FOO='hehe'):
                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.callStorm('$lib.env.SYN_STORM_ENV_FOO = "bar"')
                self.isin('$lib.env may not be modified by the runtime', exc.exception.get('mesg'))

            self.gt(await core.callStorm('[ inet:ip=5.6.7.8 :asn=42 ] return($lib.len($node.props))'), 0)
            self.gt(await core.callStorm('inet:ip=5.6.7.8 $path.vars.foo=bar return($lib.len($path.vars))'), 0)

            # PathMeta stormrepr avoids recursing into values that may hold cyclic references.
            msgs = await core.stormlist('inet:ip=1.2.3.4 $path.meta.foo=bar $lib.print($path.meta)')
            self.stormIsInPrint('node:path:meta: {...1 items}', msgs)

            vals = await core.callStorm('return($lib.dict.fromlist(((a, 1), (b, 2))))')
            self.eq(vals, {'a': '1', 'b': '2'})

            vals = await core.callStorm('return($lib.dict.fromlist(((a, (1)), (b, (2)))))')
            self.eq(vals, {'a': 1, 'b': 2})

            vals = await core.callStorm('return($lib.dict.fromlist(((a, ({})), (b, ([])))))')
            self.eq(vals, {'a': {}, 'b': []})

            # Duplicate keys
            vals = await core.callStorm('return($lib.dict.fromlist(((a, b), (a, c), (b, c))))')
            self.eq(vals, {'a': 'c', 'b': 'c'})

            # Integer keys
            vals = await core.callStorm('return($lib.dict.fromlist((((1), (2)), ((2), (3)))))')
            self.eq(vals, {1: 2, 2: 3})

            # Check mutability
            q = '''
                $ret = $lib.dict.fromlist(((a, ({})), (b, (foo, bar))))
                $ret.a.foo = bar
                $ret.b.append(baz)
                return($ret)
            '''
            vals = await core.callStorm(q)
            self.eq(vals, {'a': {'foo': 'bar'}, 'b': ['foo', 'bar', 'baz']})

            # Non-primitive type
            with self.raises(s_exc.NoSuchType) as exc:
                await core.callStorm('function foo() {} return($lib.dict.fromlist(([["foo", $foo]])))')
            self.eq(exc.exception.get('mesg'), 'Unable to convert object to Storm primitive.')

            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('return($lib.dict.fromlist(({})))')
            self.eq(exc.exception.get('mesg'), '$lib.dict.fromlist() argument must be an array.')

            # Elements not list/tuple
            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('return($lib.dict.fromlist(([{}])))')
            self.eq(exc.exception.get('mesg'), '$lib.dict.fromlist() array elements must be an array.')

            # Element len != 2
            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('return($lib.dict.fromlist(([["foo"]])))')
            self.eq(exc.exception.get('mesg'), '$lib.dict.fromlist() argument must be an array of (key, value) pairs.')

            # Element len != 2
            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('return($lib.dict.fromlist(([["foo", "bar", "baz"]])))')
            self.eq(exc.exception.get('mesg'), '$lib.dict.fromlist() argument must be an array of (key, value) pairs.')

            # Non-str/int key type
            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('return($lib.dict.fromlist(((([]), (1)), (b, ([])))))')
            self.eq(exc.exception.get('mesg'), '$lib.dict.fromlist() keys must be str or int types.')

    async def test_storm_lib_str(self):
        async with self.getTestCore() as core:

            self.true(await core.callStorm('$s = woot return($s.startswith(w))'))

            self.false(await core.callStorm('$s = woot return($s.endswith(visi))'))

            valu = await core.callStorm('$s = woot return($s.rjust(10))')
            self.eq('      woot', valu)

            valu = await core.callStorm('$s = woot return($s.rjust(10, x))')
            self.eq('xxxxxxwoot', valu)

            valu = await core.callStorm('$s = woot return($s.ljust(10))')
            self.eq('woot      ', valu)

            valu = await core.callStorm('$s = woot return($s.ljust(10, x))')
            self.eq('wootxxxxxx', valu)

            sobj = s_stormtypes.Str('beepbeep')
            self.len(8, sobj)

            valu = await core.callStorm('$s = (foo, bar, baz) return((".").join($s))')
            self.eq('foo.bar.baz', valu)

            valu = await core.callStorm('$s = foo-bar-baz return($s.replace("-", "."))')
            self.eq('foo.bar.baz', valu)

            valu = await core.callStorm('$s = foo-bar-baz return($s.replace("-", ".", 1))')
            self.eq('foo.bar-baz', valu)

            q = '$foo=" foo " return ( $foo.strip() )'
            self.eq('foo', await core.callStorm(q))

            q = '$foo=" foo " return ( $foo.lstrip() )'
            self.eq('foo ', await core.callStorm(q))

            q = '$foo=" foo " return ( $foo.rstrip() )'
            self.eq(' foo', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.strip(quxk) )'
            self.eq('ickbrownfo', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.lstrip(quxk) )'
            self.eq('ickbrownfox', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.rstrip(quxk) )'
            self.eq('quickbrownfo', await core.callStorm(q))

            q = '$foo="QuickBrownFox" return ( $foo.lower() )'
            self.eq('quickbrownfox', await core.callStorm(q))

            q = '$foo="QuickBrownFox" return ( $foo.upper() )'
            self.eq('QUICKBROWNFOX', await core.callStorm(q))

            q = '$foo="hello world" return ( $foo.title() )'
            self.eq('Hello World', await core.callStorm(q))

            q = '$foo="hello World" return ( $foo.title() )'
            self.eq('Hello World', await core.callStorm(q))

            q = '$foo="HELLO WORLD!" return ( $foo.title() )'
            self.eq('Hello World!', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.slice(5) )'
            self.eq('brownfox', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.slice(5, 10) )'
            self.eq('brown', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.slice((-8)) )'
            self.eq('brownfox', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.slice(0, (-3)) )'
            self.eq('quickbrown', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.slice(55, 42) )'
            self.eq('', await core.callStorm(q))

            q = '$foo="quickbrownfox" return ( $foo.slice("newp") )'
            with self.raises(s_exc.BadCast):
                await core.callStorm(q)

            q = '$foo="foobar" return ( $foo.reverse() )'
            self.eq('raboof', await core.callStorm(q))

            q = '$foo="hehe {haha} {newp}" return ( $foo.format(haha=yup, baz=faz) )'
            self.eq('hehe yup {newp}', await core.callStorm(q))

            # tuck the regx tests in with str
            self.true(await core.callStorm(r'''return($lib.regex.matches('^foo', foobar))'''))
            self.true(await core.callStorm(r'''return($lib.regex.matches('foo', FOOBAR, $lib.regex.flags.i))'''))
            self.false(await core.callStorm(r'''return($lib.regex.matches('^foo$', foobar))'''))
            self.false(await core.callStorm('return($lib.regex.matches(foo, " foobar"))'))

            self.eq(('oo',), await core.callStorm(r'''return($lib.regex.search('([aeiou]+)', foobar))'''))
            self.eq(('foo', 'baz'), await core.callStorm('return($lib.regex.search("(foo)bar(baz)", foobarbaz))'))
            self.eq((), await core.callStorm('return($lib.regex.search(foo, foobar))'))
            self.none(await core.callStorm('return($lib.regex.search(foo, bat))'))

            self.eq(('G0006',), await core.callStorm('return($lib.regex.findall("(G[0-9]{4}) and", "G0006 and G0001"))'))
            self.eq(('G0006', 'G0001'), await core.callStorm('return($lib.regex.findall("G[0-9]{4}", "G0006 and G0001"))'))
            self.eq(('G0006', 'G0001'), await core.callStorm('return($lib.regex.findall("(G[0-9]{4})", "G0006 and G0001"))'))
            valu = await core.callStorm('return($lib.regex.findall("(G[0-9]{4}) (hehe)", "G0006 hehe and G0001 hehe G0009 hoho"))')
            self.eq((('G0006', 'hehe'), ('G0001', 'hehe')), valu)
            self.eq([], await core.callStorm('return($lib.regex.findall("(G[0-9]{4})", "newp G000 newp"))'))

            self.eq(('foo', 'bar', 'baz'), await core.callStorm('$x = "foo,bar,baz" return($x.split(","))'))
            self.eq(('foo', 'bar', 'baz'), await core.callStorm('$x = "foo,bar,baz" return($x.rsplit(","))'))
            self.eq(('foo', 'bar,baz'), await core.callStorm('$x = "foo,bar,baz" return($x.split(",", maxsplit=1))'))
            self.eq(('foo,bar', 'baz'), await core.callStorm('$x = "foo,bar,baz" return($x.rsplit(",", maxsplit=1))'))

            self.eq('foo bar baz faz', await core.callStorm('return($lib.regex.replace("[ ]{2,}", " ", "foo  bar   baz faz"))'))

            self.eq(r'foo\.bar\.baz', await core.callStorm('return($lib.regex.escape("foo.bar.baz"))'))
            self.eq(r'foo\ bar\ baz', await core.callStorm('return($lib.regex.escape("foo bar baz"))'))

            self.eq(((1, 2, 3)), await core.callStorm('return(("[1, 2, 3]").json())'))

            self.eq('hehe,haha', await core.callStorm("$sepr=',' $l=(hehe, haha) return( $sepr.join($l) )"))
            self.eq('hehehaha', await core.callStorm("$sepr='' $l=(hehe, haha) return( $sepr.join($l) )"))
            self.eq('a|++|b|++|c', await core.callStorm("$sepr='|++|' $l=(a, b, c) return( $sepr.join($l) )"))
            self.eq('hehe,haha', await core.callStorm("$l=(hehe, haha) return( (',').join($l) )"))
            self.eq('hehehaha', await core.callStorm("$l=(hehe, haha) return( ('').join($l) )"))
            self.eq('', await core.callStorm("$sepr=',' $l=() return( $sepr.join($l) )"))
            self.eq('', await core.callStorm("$sepr='' $l=() return( $sepr.join($l) )"))

            with self.raises(s_exc.BadJsonText):
                await core.callStorm('return(("foo").json())')

            with self.raises(s_exc.BadArg):
                await core.nodes("$lib.regex.search('?id=([0-9]+)', 'foo')")

            with self.raises(s_exc.BadArg):
                await core.nodes("$lib.regex.search('(?au)\\w', 'foo')")

            with self.raises(s_exc.BadArg):
                await core.nodes("$lib.regex.replace('(?P<a>x)', '\\g<ab>', 'xx')")

            with self.raises(s_exc.BadArg):
                await core.nodes("$lib.regex.replace('(?P<a>x)', '(?au)\\w', 'xx')")

    async def test_storm_lib_bytes_gzip(self):
        async with self.getTestCore() as core:
            hstr = 'ohhai'
            ghstr = base64.urlsafe_b64encode((gzip.compress(hstr.encode()))).decode()
            mstr = 'ohgood'
            n2 = s_common.guid()
            n3 = s_common.guid()

            nodes = await core.nodes('[it:log:event="*" :data=$data]', opts={'vars': {'data': ghstr}})
            self.len(1, nodes)
            node1 = nodes[0]

            nodes = await core.nodes('[it:log:event="*" :data=$data]', opts={'vars': {'data': mstr}})
            self.len(1, nodes)
            node2 = nodes[0]
            q = '''it:log:event=$n1 $gzthing = :data
                $foo = $lib.base64.decode($gzthing).gunzip()
                $lib.print($foo)
                [( it:log:event=$n2 :data=$foo.decode() )]'''

            msgs = await core.stormlist(q, opts={'vars': {'n1': node1.ndef[1], 'n2': n2}})
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('ohhai', msgs)

            # make sure we gunzip correctly
            nodes = await core.nodes('it:log:event=$valu', opts={'vars': {'valu': n2}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'data', hstr)

            text = '''it:log:event=$n2 $bar = :data
                    [( it:log:event=$n3 :data=$lib.base64.encode($bar.encode().gzip()) )]'''
            msgs = await core.stormlist(text, opts={'vars': {'n2': node2.ndef[1], 'n3': n3}})
            self.stormHasNoWarnErr(msgs)

            # make sure we gzip correctly
            nodes = await core.nodes('it:log:event=$valu', opts={'vars': {'valu': n3}})
            self.len(1, nodes)
            self.eq(mstr.encode(), gzip.decompress(base64.urlsafe_b64decode(nodes[0].get('data')[1])))

    async def test_storm_lib_bytes_bzip(self):
        async with self.getTestCore() as core:
            hstr = 'ohhai'
            ghstr = base64.urlsafe_b64encode((bz2.compress(hstr.encode()))).decode()
            mstr = 'ohgood'
            ggstr = base64.urlsafe_b64encode((bz2.compress(mstr.encode()))).decode()
            n2 = s_common.guid()
            n3 = s_common.guid()

            nodes = await core.nodes('[it:log:event="*" :data=$data]', opts={'vars': {'data': ghstr}})
            self.len(1, nodes)
            node1 = nodes[0]
            nodes = await core.nodes('[it:log:event="*" :data=$data]', opts={'vars': {'data': mstr}})
            self.len(1, nodes)
            node2 = nodes[0]

            q = '''it:log:event=$valu $bzthing = :data $foo = $lib.base64.decode($bzthing).bunzip()
            $lib.print($foo)
            [( it:log:event=$n2 :data=$foo.decode() )] -it:log:event=$valu'''
            msgs = await core.stormlist(q, opts={'vars': {'valu': node1.ndef[1], 'n2': n2}})
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('ohhai', msgs)

            # make sure we bunzip correctly
            opts = {'vars': {'iden': n2}}
            nodes = await core.nodes('it:log:event=$iden', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'data', hstr)

            # bzip
            q = '''it:log:event=$valu $bar = :data
                [( it:log:event=$n3 :data=$lib.base64.encode($bar.encode().bzip()) )] -it:log:event=$valu'''
            nodes = await core.nodes(q, opts={'vars': {'valu': node2.ndef[1], 'n3': n3}})
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'data', ggstr)

    async def test_storm_lib_bytes_json(self):
        async with self.getTestCore() as core:

            foo = {'a': 'ohhai'}
            ghstr = s_json.dumps(foo).decode()
            valu = s_common.guid()
            n2 = s_common.guid()

            nodes = await core.nodes('[it:log:event=$valu :data=$data]', opts={'vars': {'valu': valu, 'data': ghstr}})
            self.len(1, nodes)
            node1 = nodes[0]
            self.propeq(node1, 'data', ghstr)

            q = '''it:log:event=$valu $jzthing=:data $foo=$jzthing.encode().json() [(it:log:event=$n2 :data=$foo)]
                  -it:log:event=$valu'''
            nodes = await core.nodes(q, opts={'vars': {'valu': valu, 'n2': n2}})
            self.len(1, nodes)
            node2 = nodes[0]
            self.propeq(node2, 'data', foo)

            buf = b'\xff\xfe{\x00"\x00k\x00"\x00:\x00 \x00"\x00v\x00"\x00}\x00'
            q = '''return( $buf.json(encoding=$encoding) )'''
            resp = await core.callStorm(q, opts={'vars': {'buf': buf, 'encoding': 'utf-16'}})
            self.eq(resp, {'k': 'v'})

            with self.raises(s_exc.BadJsonText):
                await core.callStorm(q, opts={'vars': {'buf': buf, 'encoding': 'utf-32'}})

            with self.raises(s_exc.BadJsonText):
                await core.callStorm(q, opts={'vars': {'buf': b'lol{newp,', 'encoding': None}})

            q = 'return( $buf.json(encoding=$encoding, strict=(true)) )'
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm(q, opts={'vars': {'buf': buf, 'encoding': 'utf-32'}})

    async def test_storm_lib_bytes_xor(self):
        async with self.getTestCore() as core:
            encval = await core.callStorm("return(('foobar').encode().xor(asdf))")
            self.eq(encval, b'\x07\x1c\x0b\x04\x00\x01')

            decval = await core.callStorm("return($foo.xor(asdf).decode())", opts={'vars': {'foo': encval}})
            self.eq(decval, 'foobar')

            encval = await core.callStorm("return(('foofoo').encode().xor(v))")
            self.eq(encval, b'\x10\x19\x19\x10\x19\x19')

            encval = await core.callStorm("$key=$lib.base64.decode('AA==') return(('foofoo').encode().xor($key))")
            self.eq(encval, b'foofoo')

            encval = await core.callStorm("$key=$lib.base64.decode('/w==') return(('foofoo').encode().xor($key))")
            self.eq(encval, b'\x99\x90\x90\x99\x90\x90')

            encval = await core.callStorm("$key=$lib.base64.decode('/w==') return(('foofoo').encode().xor($key).xor($key))")
            self.eq(encval, b'foofoo')

            encval = await core.callStorm("return(('v').encode().xor(foo))")
            self.eq(encval, b'\x10')

            encval = await core.callStorm("return(('').encode().xor(foo))")
            self.eq(encval, b'')

            with self.raises(s_exc.BadArg):
                await core.callStorm("return(('foobar').encode().xor(''))")

            with self.raises(s_exc.BadArg):
                await core.callStorm("return(('foobar').encode().xor((123)))")

    async def test_storm_lib_list(self):
        async with self.getTestCore() as core:
            # Base List object behavior
            q = '''
            $list=(1,2,3)
            // __len__
            $lib.print(`List size is {$lib.len($list)}`)
            // aiter/iter method
            $sum = $(0)
            for $valu in $list {
                $sum = $( $sum + $valu)
            }
            $lib.print(`Sum is {$sum}`)
            // Append method
            $list.append(4)
            // size method
            $lib.print(`List size is now {$list.size()}`)
            // Access the values by index
            $lib.print(`List[0]={$list.index(0)}, List[-1]={$list.index(-1)}`)
            $sum = $(0)
            for $valu in $list {
                $sum = $( $sum + $valu)
            }
            $lib.print(`Sum is now {$sum}`)
            // Empty lists may also be made
            $elst=()
            $lib.print(`elst size is {$lib.len($elst)}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('List size is 3', msgs)
            self.stormIsInPrint('Sum is 6', msgs)
            self.stormIsInPrint('List[0]=1, List[-1]=4', msgs)
            self.stormIsInPrint('List size is now 4', msgs)
            self.stormIsInPrint('Sum is now 10', msgs)
            self.stormIsInPrint('elst size is 0', msgs)

            # Convert primitive python objects to List objects
            q = '$v=(foo,bar,baz) [ test:str=$v.index(1) test:int=$v.size() ]'
            nodes = await core.nodes(q)
            self.eq(nodes[0].ndef, ('test:str', 'bar'))
            self.eq(nodes[1].ndef, ('test:int', 3))

            # Reverse a list
            q = '$v=(foo,bar,baz) $v.reverse() return ($v)'
            ret = await core.callStorm(q)
            self.eq(ret, ('baz', 'bar', 'foo',))

            # sort a list
            q = '$v=(foo,bar,baz) $v.sort() return ($v)'
            ret = await core.callStorm(q)
            self.eq(ret, ('bar', 'baz', 'foo',))

            # incompatible sort types
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('$v=(foo,bar,(1)) $v.sort() return ($v)')

            q = '$l = (1, 2, (3), 4, 1, (3), 3, asdf) return ( $l.unique() )'
            self.eq(['1', '2', 3, '4', '3', 'asdf'], await core.callStorm(q))

            await core.addUser('lowuser1')
            await core.addUser('lowuser2')
            q = '''
            $a=$lib.auth.users.byname(lowuser1) $b=$lib.auth.users.byname(lowuser2) $r=$lib.auth.users.byname(root)
            $l = ($a, $r, $b, $b, $a ) $l2 = $l.unique() $l3 = ()
            for $user in $l2 {
                $l3.append($user.name)
            }
            return ( $l3 )'''
            self.eq(['lowuser1', 'root', 'lowuser2'], await core.callStorm(q))

            q = '$l=(1, 2, 3, 3, $lib.queue) return ( $lib.len($l.unique()) )'
            self.eq(4, await core.callStorm(q))

            # funcs are different class instances here
            q = '$l = (1, 2, 2, $lib.inet.http.get, $lib.inet.http.get) return ($lib.len($l.unique()))'
            self.eq(4, await core.callStorm(q))

            # funcs are the same class instance
            q = '$hehe = $lib.inet.http $l = (1, 2, 2, $hehe.get, $hehe.get) return ($lib.len($l.unique()))'
            self.eq(3, await core.callStorm(q))

            q = '''
            function foo() {}
            function bar() {}
            $l = ($foo, $bar)
            return ($lib.len($l.unique()))
            '''
            self.eq(2, await core.callStorm(q))

            q = '''
            function foo() {}
            function bar() {}
            $l = ($bar, $foo, $bar)
            return ($lib.len($l.unique()))
            '''
            self.eq(2, await core.callStorm(q))

            q = '''
            $q1 = $lib.queue.gen(hehe)
            $q2 = $lib.queue.byname(hehe)
            $l = ($q1, $q2)
            return ( $lib.len($l.unique()) ) '''
            self.eq(1, await core.callStorm(q))

            q = '''
            $q1 = $lib.queue.gen(hehe)
            $q2 = $lib.queue.byname(hehe)
            $l = ($q1, $q2, $q2)
            return ( $lib.len($l.unique()) ) '''
            self.eq(1, await core.callStorm(q))

            q = '''
            $q1 = $lib.queue.gen(hehe)
            $q2 = $lib.queue.byname(hehe)
            $q3 = $lib.queue.byname(hehe)
            $l = ($q1, $q2, $q3)
            return ( $lib.len($l.unique()) ) '''
            self.eq(1, await core.callStorm(q))

            # Python Tuples can be treated like a List object for accessing via data inside of.
            q = '[ test:comp=(10,lol) ] $x=$node.ndef.index(1).index(1).index(1) [ test:str=$x ]'
            nodes = await core.nodes(q)
            self.eq(nodes[0].ndef, ('test:str', 'lol'))

            # sad case - index out of bounds.
            q = 'test:comp=(10,lol) $x=$node.ndef.index(2)'
            mesgs = await core.stormlist(q)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            self.eq(errs[0][0], 'StormRuntimeError')

            self.eq('bar', await core.callStorm('$foo = (foo, bar) return($foo.1)'))
            self.eq('foo', await core.callStorm('$foo = (foo, bar) return($foo."-2")'))
            self.eq('bar', await core.callStorm('$foo = (foo, bar) return($foo.pop())'))

            self.eq(3, await core.callStorm('$list = ([1, 2, 3, 4]) return($list.pop(2))'))
            self.eq(2, await core.callStorm('$list = ([1, 2, 3, 4]) return($list.pop(-3))'))
            self.eq(4, await core.callStorm('$list = ([1, 2, 3, 4]) $list.pop(2) return($list.pop(2))'))
            self.eq([1, 3, 4], await core.callStorm('$list = ([1, 2, 3, 4]) $list.pop(1) return($list)'))

            with self.raises(s_exc.StormRuntimeError) as exc:
                await core.callStorm('$foo=() $foo.pop()')
            self.eq(exc.exception.get('mesg'), 'pop from empty list')

            with self.raises(s_exc.StormRuntimeError) as exc:
                await core.callStorm('$list = ([1, 2, 3, 4]) return($list.pop(13))')
            self.eq(exc.exception.get('mesg'), 'pop index out of range')

            with self.raises(s_exc.StormRuntimeError) as exc:
                await core.callStorm('$list = ([1, 2, 3, 4]) return($list.pop(-5))')
            self.eq(exc.exception.get('mesg'), 'pop index out of range')

            somelist = ["foo", "bar", "baz", "bar"]
            q = '''
                $l.rem("bar")
                $l.rem("newp")
                return($l)
            '''
            opts = {'vars': {'l': somelist.copy()}}
            out = await core.callStorm(q, opts=opts)
            self.eq(out, ["foo", "baz", "bar"])

            somelist = ["foo", "bar", "baz", "bar"]
            q = '''
                $l.rem("bar", all=(true))
                return($l)
            '''
            opts = {'vars': {'l': somelist.copy()}}
            out = await core.callStorm(q, opts=opts)
            self.eq(out, ["foo", "baz"])

    async def test_storm_layer_getstornode(self):

        async with self.getTestCore() as core:
            visi = await core.auth.addUser('visi')
            nodes = await core.nodes('[ inet:ip=1.2.3.4 ]')
            opts = {'user': visi.iden, 'vars': {'nid': nodes[0].intnid()}}
            sode = await core.callStorm('return($lib.layer.get().getStorNode($nid))', opts=opts)
            self.eq(sode['form'], 'inet:ip')
            self.eq(sode['valu'], ((4, 0x01020304), 26, None))

            # a layer the user cannot read is hidden the same as a missing one...
            forkiden = await core.callStorm('return($lib.view.get().fork().iden)')
            layriden = core.getView(forkiden).layers[0].iden

            opts = {'user': visi.iden, 'vars': {'layriden': layriden, 'nid': nodes[0].intnid()}}
            with self.raises(s_exc.NoSuchIden):
                await core.callStorm('return($lib.layer.get($layriden).getStorNode($nid))', opts=opts)

            # granting read on a view the layer belongs to lets the user read the layer...
            await visi.addRule((True, ('view', 'read')), gateiden=forkiden)
            await core.callStorm('return($lib.layer.get($layriden).getStorNode($nid))', opts=opts)

    async def test_storm_layer_getstornodesbyprop(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:str=foobar :hehe=foobaz ]')
            self.len(1, nodes)

            nid00 = nodes[0].intnid()
            sode00 = {
                'form': 'test:str',
                'meta': {
                    'created': (nodes[0].get('.created'), 21),
                    'updated': (nodes[0].get('.updated'), 11),
                },
                'props': {
                    'hehe': (('str', 'foobaz'), 16385, None)
                },
                'valu': ('foobar', 1, None),
            }
            expval00 = (nid00, sode00)

            nodes = await core.nodes('[ test:str=boobar :hehe=boobaz ]')
            self.len(1, nodes)

            nid01 = nodes[0].intnid()
            sode01 = {
                'form': 'test:str',
                'meta': {
                    'created': (nodes[0].get('.created'), 21),
                    'updated': (nodes[0].get('.updated'), 11),
                },
                'props': {
                    'hehe': (('str', 'boobaz'), 16385, None)
                },
                'valu': ('boobar', 1, None),
            }
            expval01 = (nid01, sode01)

            # just prop
            q = '''
            $sodes = ([])
            for ($nid, $sode) in $lib.layer.get().getStorNodesByProp(test:str:hehe) {
                $sodes.append(($nid, $sode))
            }
            return($sodes)
            '''
            sodes = await core.callStorm(q)
            self.len(2, sodes)
            self.sorteq(sodes, (expval00, expval01))

            # prop with propvalu
            q = '''
            $sodes = ([])
            for ($nid, $sode) in $lib.layer.get().getStorNodesByProp(test:str:hehe, propvalu=foobaz) {
                $sodes.append(($nid, $sode))
            }
            return($sodes)
            '''
            sodes = await core.callStorm(q)
            self.len(1, sodes)
            self.eq(sodes[0], expval00)

            # just form
            q = '''
            $sodes = ([])
            for ($nid, $sode) in $lib.layer.get().getStorNodesByProp(test:str) {
                $sodes.append(($nid, $sode))
            }
            return($sodes)
            '''
            sodes = await core.callStorm(q)
            self.len(2, sodes)
            self.sorteq(sodes, (expval00, expval01))

            # form with valu
            q = '''
            $sodes = ([])
            for ($nid, $sode) in $lib.layer.get().getStorNodesByProp(test:str, propvalu=boobar) {
                $sodes.append(($nid, $sode))
            }
            return($sodes)
            '''
            sodes = await core.callStorm(q)
            self.len(1, sodes)
            self.eq(sodes[0], expval01)

            # Non-existent prop
            msgs = await core.stormlist('for $item in $lib.layer.get().getStorNodesByProp(test:str:_custom) {}')
            self.stormIsInErr('No property named test:str:_custom.', msgs)

    async def test_storm_layer_setstornodeprop(self):
        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:str=foo :hehe=bar ]')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'foo')
            self.propeq(nodes[0], 'hehe', 'bar')

            msgs = await core.stormlist('test:str $lib.layer.get().setStorNodeProp($node.nid, test:str:hehe, baz)')
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'foo')
            self.propeq(nodes[0], 'hehe', 'baz')

            # no test:str:newp prop
            q = '''
                [ test:str=foobar00 ]
                $lib.layer.get().setStorNodeProp($node.nid, test:str:newp, bar00)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('No property named test:str:newp.', msgs)

            # Bad type
            msgs = await core.stormlist('[ test:str=foobar01 ] $lib.layer.get().setStorNodeProp($node.nid, test:str:tick, newp)')
            self.stormIsInErr('Unknown time format for newp', msgs)

            # insufficient perms
            lowuser = await core.auth.addUser('lowuser')
            await lowuser.addRule((True, ('node', 'add', 'test:str')))

            q = '''
                [ test:str=foobar02 ]
                $lib.layer.get().setStorNodeProp($node.nid, test:str:hehe, baz02)
            '''
            msgs = await core.stormlist(q, opts={'user': lowuser.iden})
            self.stormIsInErr('setStorNodeProp() requires admin privileges.', msgs)

            # readonly layer
            layer = core.view.layers[0]
            await layer.setLayerInfo('readonly', True)
            msgs = await core.stormlist('test:str $lib.layer.get().setStorNodeProp($node.nid, test:str:hehe, baz)')
            self.stormIsInErr(f'Layer {layer.iden} is read only!', msgs)

    async def test_storm_layer_delstornode(self):
        async with self.getTestCore() as core:
            await core.addTagProp('_score00', ('int', {}), {})
            await core.addTagProp('_score01', ('int', {}), {})
            q = '''
                [ test:str=foo
                    :hehe=bar
                    +#foo
                    +#foo.bar=now
                    +#foo.baz:_score00=10
                    +#foo.baz:_score01=20

                    <(seen)+ {[ meta:source=* :name=seen]}
                    +(refs)> {[ meta:source=* :name=refs]}
                ]

                $node.data.set(foo, foo)
                $node.data.set(bar, bar)
                $node.data.set(baz, baz)
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            opts = {'vars': {'nid': nodes[0].intnid()}}
            created = nodes[0].get('.created')
            updated = nodes[0].get('.updated')
            foobar = nodes[0].get('#foo.bar')

            sode = await core.callStorm('return($lib.layer.get().getStorNode($nid))', opts=opts)
            self.eq(sode, {
                'form': 'test:str',
                'meta': {'created': (created, 21), 'updated': (updated, 11)},
                'n1verbs': {'refs': {'meta:source': 1}},
                'n2verbs': {'seen': {'meta:source': 1}},
                'props': {'hehe': (('str', 'bar'), 16385, None)},
                'tagprops': {
                    'foo.baz': {
                        '_score00': (10, 9, None),
                        '_score01': (20, 9, None)
                    }
                },
                'tags': {
                    'foo': (None, None, None),
                    'foo.bar': foobar,
                    'foo.baz': (None, None, None)
                },
                'valu': ('foo', 1, None)
            })

            msgs = await core.stormlist('$lib.layer.get().delStorNode($nid)', opts=opts)
            self.stormHasNoWarnErr(msgs)

            sode = await core.callStorm('return($lib.layer.get().getStorNode($nid))', opts=opts)
            self.eq(sode, {})

            q = '''
                $data = ([])
                for $item in $lib.layer.get().getNodeData($nid) {
                    $data.append($item)
                }
                return($data)
            '''
            nodedata = await core.callStorm(q, opts=opts)
            self.len(0, nodedata)

            q = '''
                $edges = ([])
                for $edge in $lib.layer.get().getEdgesByN1($nid) {
                    $edges.append($edge)
                }
                for $edge in $lib.layer.get().getEdgesByN2($nid) {
                    $edges.append($edge)
                }
                return($edges)
            '''
            edges = await core.callStorm(q, opts=opts)
            self.len(0, edges)

            self.false(await core.callStorm('return($lib.layer.get().delStorNode($nid))', opts=opts))

            # insufficient perms
            lowuser = await core.auth.addUser('lowuser')
            await lowuser.addRule((True, ('node', 'add', 'test:str')))

            q = '''
                [ test:str=foobar02 ]
                $lib.layer.get().delStorNode($node.nid)
            '''
            msgs = await core.stormlist(q, opts={'user': lowuser.iden})
            self.stormIsInErr('delStorNode() requires admin privileges.', msgs)

            # Readonly layer
            nodes = await core.nodes('[ test:str=foobar ]')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'foobar')
            layer = core.view.layers[0]
            await layer.setLayerInfo('readonly', True)
            msgs = await core.stormlist('test:str $lib.layer.get().delStorNode($node.nid)')
            self.stormIsInErr(f'Layer {layer.iden} is read only!', msgs)

    async def test_storm_layer_delstornodeprop(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:str=foo :hehe=bar ]')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'foo')
            self.propeq(nodes[0], 'hehe', 'bar')

            msgs = await core.stormlist('test:str $lib.layer.get().delStorNodeProp($node.nid, test:str:hehe)')
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'foo')
            self.none(nodes[0].get('hehe'))

            # no test:str:newp prop
            q = '''
                [ test:str=foobar00 ]
                $lib.layer.get().delStorNodeProp($node.nid, test:str:newp)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('No property named test:str:newp.', msgs)

            # insufficient perms
            lowuser = await core.auth.addUser('lowuser')
            await lowuser.addRule((True, ('node', 'add', 'test:str')))

            q = '''
                [ test:str=foobar02 ]
                $lib.layer.get().delStorNodeProp($node.nid, test:str:hehe)
            '''
            msgs = await core.stormlist(q, opts={'user': lowuser.iden})
            self.stormIsInErr('delStorNodeProp() requires admin privileges.', msgs)

            # Readonly layer
            layer = core.view.layers[0]
            await layer.setLayerInfo('readonly', True)
            msgs = await core.stormlist('test:str $lib.layer.get().delStorNodeProp($node.nid, test:str:hehe)')
            self.stormIsInErr(f'Layer {layer.iden} is read only!', msgs)

    async def test_storm_layer_delnodedata(self):
        async with self.getTestCore() as core:
            q = '''
                $_ = { [test:str=foo] $node.data.set(foo, woot) }
                $_ = { [test:str=bar] $node.data.set(bar00, woot00) $node.data.set(bar01, woot01)}
                $_ = { [test:str=baz] $node.data.set(baz, woot) }
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'foo')
            self.eq(await s_test.alist(nodes[0].iterData()), [('foo', 'woot')])

            # Delete specific nodedata key
            msgs = await core.stormlist('test:str $lib.layer.get().delNodeData($node, foo)')
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            self.len(0, await s_test.alist(nodes[0].iterData()))

            nodes = await core.nodes('test:str=bar')
            self.len(1, nodes)
            self.eq(nodes[0].repr(), 'bar')
            self.eq(await s_test.alist(nodes[0].iterData()), [('bar00', 'woot00'), ('bar01', 'woot01')])

            # Delete all nodedata
            msgs = await core.stormlist('test:str=bar $lib.layer.get().delNodeData($node)')
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str=bar')
            self.len(1, nodes)
            self.len(0, await s_test.alist(nodes[0].iterData()))

            # No edits to make
            self.false(await core.callStorm('test:str=bar return($lib.layer.get().delNodeData($node))'))

            # insufficient perms
            lowuser = await core.auth.addUser('lowuser')
            await lowuser.addRule((True, ('node', 'add', 'test:str')))

            q = '''
                test:str
                $lib.layer.get().delNodeData($node)
            '''
            msgs = await core.stormlist(q, opts={'user': lowuser.iden})
            self.stormIsInErr('delNodeData() requires admin privileges.', msgs)

            # Readonly layer
            layer = core.view.layers[0]
            await layer.setLayerInfo('readonly', True)
            msgs = await core.stormlist('test:str=baz $lib.layer.get().delNodeData($node)')
            self.stormIsInErr(f'Layer {layer.iden} is read only!', msgs)

    async def test_storm_layer_delnodeedge(self):
        async with self.getTestCore() as core:
            q = '''
                $seen00 = { [ meta:source=* :name=delnodeedge00 ] }
                $seen01 = { [ meta:source=* :name=delnodeedge01 ] }
                $refs = { [ it:dev:str=foobar ] }
                $_ = { [test:str=foo <(seen)+ $seen00 <(seen)+ $seen01]}
                $_ = { [test:str=bar <(seen)+ $seen00 +(refs)> $refs] }
                $_ = { [test:str=baz] }
                $_ = { [test:str=woot <(seen)+ $seen00 +(refs)> $refs] }
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('meta:source:name=delnodeedge00')
            self.len(1, nodes)
            seen00 = nodes[0]

            nodes = await core.nodes('meta:source:name=delnodeedge01')
            self.len(1, nodes)
            seen01 = nodes[0]

            nodes = await core.nodes('it:dev:str=foobar')
            self.len(1, nodes)
            refs = nodes[0]

            # Delete n2 edge
            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            self.len(0, await s_test.alist(nodes[0].iterEdgesN1()))
            self.sorteq(await s_test.alist(nodes[0].iterEdgesN2()), [('seen', seen00.nid), ('seen', seen01.nid)])

            q = '''
                $seen00 = { meta:source:name=delnodeedge00 }
                test:str=foo
                $lib.layer.get().delEdge($seen00, seen, $node)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            self.len(0, await s_test.alist(nodes[0].iterEdgesN1()))
            self.eq(await s_test.alist(nodes[0].iterEdgesN2()), [('seen', seen01.nid)])

            # Delete n1 edge
            nodes = await core.nodes('test:str=bar')
            self.len(1, nodes)
            self.sorteq(await s_test.alist(nodes[0].iterEdgesN1()), [('refs', refs.nid)])
            self.sorteq(await s_test.alist(nodes[0].iterEdgesN2()), [('seen', seen00.nid)])

            q = '''
                $refs = { it:dev:str=foobar }
                test:str=bar
                $lib.layer.get().delEdge($node, refs, $refs)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('test:str=bar')
            self.len(1, nodes)
            self.len(0, await s_test.alist(nodes[0].iterEdgesN1()))
            self.eq(await s_test.alist(nodes[0].iterEdgesN2()), [('seen', seen00.nid)])

            # No edits to make
            nodes = await core.nodes('test:str=baz')
            self.len(1, nodes)
            self.len(0, await s_test.alist(nodes[0].iterEdgesN1()))
            self.len(0, await s_test.alist(nodes[0].iterEdgesN2()))

            q = '''
                $refs = { it:dev:str=foobar }
                test:str=baz
                $lib.layer.get().delEdge($node, refs, $refs)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            # insufficient perms
            lowuser = await core.auth.addUser('lowuser')
            await lowuser.addRule((True, ('node', 'add', 'test:str')))

            nodes = await core.nodes('test:str=woot')
            self.len(1, nodes)
            self.len(1, await s_test.alist(nodes[0].iterEdgesN1()))
            self.len(1, await s_test.alist(nodes[0].iterEdgesN2()))

            q = '''
                $seen = { meta:source:name=delnodeedge00 }
                test:str=woot
                $lib.layer.get().delEdge($seen, seen, $node)
            '''
            msgs = await core.stormlist(q, opts={'user': lowuser.iden})
            self.stormIsInErr('delEdge() requires admin privileges.', msgs)

            nodes = await core.nodes('test:str=woot')
            self.len(1, nodes)
            self.len(1, await s_test.alist(nodes[0].iterEdgesN1()))
            self.len(1, await s_test.alist(nodes[0].iterEdgesN2()))

            # Readonly layer
            layer = core.view.layers[0]
            await layer.setLayerInfo('readonly', True)
            msgs = await core.stormlist(q)
            self.stormIsInErr(f'Layer {layer.iden} is read only!', msgs)

            nodes = await core.nodes('test:str=woot')
            self.len(1, nodes)
            self.len(1, await s_test.alist(nodes[0].iterEdgesN1()))
            self.len(1, await s_test.alist(nodes[0].iterEdgesN2()))

    async def test_storm_lib_fire(self):
        async with self.getTestCore() as core:
            text = '$lib.fire(foo:bar, baz=faz)'

            gotn = [mesg for mesg in await core.stormlist(text) if mesg[0] == 'storm:fire']

            self.len(1, gotn)

            self.eq(gotn[0][1]['type'], 'foo:bar')
            self.eq(gotn[0][1]['data']['baz'], 'faz')

            await core.addTagProp('_score', ('int', {}), {})

            await core.callStorm('[inet:ip=1.2.3.4 +#foo=2021 +#foo:_score=9001]')
            q = 'inet:ip $lib.fire(msg:pack, sode=$node.getStorNodes())'
            gotn = [mesg async for mesg in core.storm(q) if mesg[0] == 'storm:fire']
            self.len(1, gotn)
            self.eq(gotn[0][1]['data']['sode'][0]['tagprops'], {'foo': {'_score': (9001, 9, None)}})
            self.eq(gotn[0][1]['type'], 'msg:pack')

    async def test_storm_node_repr(self):
        text = '''
            [ inet:ip=1.2.3.4 :place:loc=us]
            $ipv4 = $node.repr()
            $loc = $node.repr(place:loc)
            $latlong = $node.repr(place:latlong, defv="??")
            $valu = `{$ipv4} in {$loc} at {$latlong}`
            [ test:str=$valu ]
            +test:str
        '''

        async with self.getTestCore() as core:
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], '1.2.3.4 in us at ??')

            mesgs = await core.stormlist('inet:ip $repr=$node.repr(newp)')

            err = mesgs[-2][1]
            self.eq(err[0], 'NoSuchProp')
            self.eq(err[1].get('prop'), 'newp')
            self.eq(err[1].get('form'), 'inet:ip')

    async def test_storm_csv(self):
        async with self.getTestCore() as core:
            await core.nodes('[test:str=1234 :tick=2001]')
            await core.nodes('[test:str=9876 :tick=3001]')

            q = "test:str " \
                "$tick=$node.repr(tick) " \
                "$lib.csv.emit($node.form, $node.value, $tick, table=mytable)"

            mesgs = await core.stormlist(q, {'show': ('err', 'csv:row')})
            csv_rows = [m for m in mesgs if m[0] == 'csv:row']
            self.len(2, csv_rows)
            csv_rows.sort(key=lambda x: x[1].get('row')[1])
            self.eq(csv_rows[0],
                    ('csv:row', {'row': ['test:str', '1234', '2001-01-01T00:00:00Z'],
                                 'table': 'mytable'}))
            self.eq(csv_rows[1],
                    ('csv:row', {'row': ['test:str', '9876', '3001-01-01T00:00:00Z'],
                                 'table': 'mytable'}))

            q = 'test:str $hehe=$node.props.hehe $lib.csv.emit(:tick, $hehe)'
            mesgs = await core.stormlist(q, {'show': ('err', 'csv:row')})
            csv_rows = [m for m in mesgs if m[0] == 'csv:row']
            self.len(2, csv_rows)
            self.eq(csv_rows[0], ('csv:row', {'row': [978307200000000, None], 'table': None}))
            self.eq(csv_rows[1], ('csv:row', {'row': [32535216000000000, None], 'table': None}))

            # Sad path case...
            q = '''
                [ test:str=woot ]
                $lib.csv.emit($path)
            '''
            mesgs = await core.stormlist(q, {'show': ('err', 'csv:row')})
            errs = [m for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            self.eq(errs[0][1][0], 'NoSuchType')

    async def test_storm_set(self):

        async with self.getTestCore() as core:

            await core.nodes('[inet:ip=1.2.3.4 :asn=20]')
            await core.nodes('[inet:ip=5.6.7.8 :asn=30]')

            q = '''
                $set = $lib.set()
                inet:ip $set.add(:asn)
                [ it:log:event="*" ] +it:log:event [ :data=$set.list() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(tuple(sorted(nodes[0].get('data')[1])), (20, 30))

            q = '''
                $set = $lib.set()
                inet:ip $set.adds((:asn, :asn))
                [ it:log:event="*" ] +it:log:event [ :data=$set.list() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(tuple(sorted(nodes[0].get('data')[1])), (20, 30))

            q = '''
                $set = $lib.set()
                inet:ip $set.adds((:asn, :asn))
                { +:asn=20 $set.rem(:asn) }
                [ it:log:event="*" ] +it:log:event [ :data=$set.list() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(tuple(sorted(nodes[0].get('data')[1])), (30,))

            q = '''
                $set = $lib.set()
                inet:ip $set.add(:asn)
                $set.rems((:asn, :asn))
                [ it:log:event="*" ] +it:log:event [ :data=$set.list() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(tuple(sorted(nodes[0].get('data')[1])), ())

            q = '$set = $lib.set(a, b, c, b, a) [test:int=$set.size()]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:int', 3))

            q = '''$set = $lib.set(a, b, c)
            for $v in $set {
                $lib.print(`set valu: {$v}`)
            }
            '''
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('set valu: a', mesgs)
            self.stormIsInPrint('set valu: b', mesgs)
            self.stormIsInPrint('set valu: c', mesgs)

            q = '''
                $set = $lib.set()
                $set.add(foo)
                if $set.has(foo) { [ test:str=asdf ] }
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'asdf'))

            q = '''
            $set = $lib.set()
            for $v in $lib.range($n) {
                $set.add($v)
            }
            if $set { return ( (true) ) }
            else { return ( (false) ) }
            '''
            self.false(await core.callStorm(q, opts={'vars': {'n': 0}}))
            self.true(await core.callStorm(q, opts={'vars': {'n': 1}}))

            # test that some of the more complex objects we've got uniq down properly
            # Bool
            q = '''
                $set = $lib.set()
                $set.add($true)
                $set.add($true)
                $set.add($true)
                $set.add($false)
                $set.add($false)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            trueprim = s_stormtypes.Bool(True)
            falsprim = s_stormtypes.Bool(False)
            msgs = await core.stormlist(q, opts={'vars': {'true': trueprim, 'false': falsprim}})
            self.stormIsInPrint('There are 2 items in the set', msgs)

            # bytes
            q = '''
                $set = $lib.set()
                $set.add($norun)
                $set.add($norun)
                $set.add($section)
                $set.add($section)
                $set.add($section)
                $set.add($copy)
                $set.add($bare)
                $set.add($bare)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            norun = s_stormtypes.Bytes(b'This program cannot be run')
            section = s_stormtypes.Bytes(b'.text')
            copy = s_stormtypes.Bytes(b'.text')
            bare = b'.text'
            msgs = await core.stormlist(q, opts={'vars': {'norun': norun, 'section': section, 'copy': copy, 'bare': bare}})
            self.stormIsInPrint('There are 3 items in the set', msgs)

            # cmdopts
            q = '''
                $set = $lib.set()
                $set.add($opts)
                $set.add($othr)
                $set.add($diff)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''

            class OptWrapper:
                def __init__(self):
                    self.pars = s_storm.Parser(prog='test', descr='for set testing')
                    self.pars.add_argument('--foo', action='store_true')
                    self.pars.add_argument('--bar', action='store_false')
                    self.pars.add_argument('--lol', action='store_true')
                    self.pars.add_argument('--nope', action='store_true')

                async def set_opts(self, argv):
                    self.opts = await self.pars.parse_args(argv)

                def __eq__(self, othr):
                    return self.opts == othr.opts

            opt1 = OptWrapper()
            await opt1.set_opts(['--foo', '--bar'])
            opts = s_stormtypes.CmdOpts(opt1)

            opt2 = OptWrapper()
            await opt2.set_opts(['--foo', '--bar'])
            othr = s_stormtypes.CmdOpts(opt2)

            opt3 = OptWrapper()
            await opt3.set_opts(['--lol', '--nope'])
            diff = s_stormtypes.CmdOpts(opt3)

            msgs = await core.stormlist(q, opts={'vars': {'opts': opts, 'othr': othr, 'diff': diff}})
            self.stormIsInPrint('There are 2 items in the set', msgs)
            self.ne(diff, copy)
            self.ne(copy, diff)

            # cron and others uniq by iden
            q = '''
                $set = $lib.set()
                $jobA = $lib.cron.add('hourly@:10', ${[test:int=1]})
                $jobB = $lib.cron.add('hourly@:10', ${[test:int=1]})

                $set.add($jobA)
                $set.add($jobB)

                $set.add($jobA)
                $set.add($jobB)

                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 2 items in the set', msgs)

            # gate
            q = '''
                $set = $lib.set()
                $gate = $lib.auth.gates.get($lib.view.get().iden)
                $set.add($gate)
                $set.add($gate)
                $set.add($lib.auth.gates.get($lib.view.get().iden))
                $set.add($lib.auth.gates.get($lib.view.get().iden))

                $layr = $lib.layer.add().iden
                $newview = $lib.view.add(($layr,))
                $set.add($lib.auth.gates.get($newview.iden))
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 2 items in the set', msgs)

            # layer
            q = '''
                init {
                    $extra = $lib.layer.add()
                    $fake = $lib.layer.add()
                }
                $layr = $lib.layer.get()
                $set = $lib.set()
                $set.add($lib.layer.get())
                $set.add($lib.layer.get())
                $set.add($extra)
                $set.add($fake)
                $set.add($fake)
                $set.add($extra)
                $set.add($layr)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 3 items in the set', msgs)

            # node
            q = '''
                init {
                    $set = $lib.set()
                }
                inet:ip

                $set.add($node)
                $set.add($node)
                fini {
                    $lib.print(`There are {$lib.len($set)} items in the set`)
                }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 2 items in the set', msgs)

            # queue
            q = '''
                $orig = $lib.queue.add(testq)
                $set = $lib.set()
                $set.add($orig)
                $set.add($lib.queue.byname(testq))
                $set.add($lib.queue.byname(testq))
                $set.add($lib.queue.byname(testq))
                $lib.print(`There is {$lib.len($set)} item in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There is 1 item in the set', msgs)

            # role
            q = '''
                $role = $lib.auth.roles.add(muffin)
                $set = $lib.set()
                $set.add($role)
                $set.add($lib.auth.roles.byname(muffin))
                $set.add($role)
                $lib.print(`There is {$lib.len($set)} item in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There is 1 item in the set', msgs)

            # str
            q = '''
                $set = $lib.set()
                $set.add(23)
                $set.add("alpha")
                $set.add("alpha")
                $set.add($alpha)

                $set.add($beta)
                $set.add("beta")

                $set.add("delta")
                $set.add($delta)

                $set.add($copy)
                $set.add($copy)
                $set.add(47)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            alpha = s_stormtypes.Str('alpha')
            beta = s_stormtypes.Str('beta')
            delta = s_stormtypes.Str('delta')
            copy = s_stormtypes.Str('delta')
            msgs = await core.stormlist(q, opts={'vars': {'alpha': alpha, 'beta': beta, 'delta': delta, 'copy': copy}})
            self.stormIsInPrint('There are 8 items in the set', msgs)
            self.ne(alpha, section)

            # trigger
            q = '''
                $trig = $lib.trigger.add($tdef)
                $set = $lib.set()
                $set.adds(($trig, $trig, $trig, $trig))
                $lib.print(`There is {$lib.len($set)} item in the set`)
            '''
            iden = s_common.guid()
            tdef = {'iden': iden, 'cond': 'node:add', 'storm': '[ test:str=foo ]', 'form': 'test:str'}
            msgs = await core.stormlist(q, opts={'vars': {'tdef': tdef}})
            self.stormIsInPrint('There is 1 item in the set', msgs)
            self.nn(await core.view.getTrigger(iden))

            # user
            q = '''
                $u = $lib.auth.users.add(bar)
                $lib.set($u)
                $set = $lib.set($u)
                $set.add($lib.auth.users.byname(bar))
                $set.add($lib.auth.users.byname(bar))
                $lib.print(`There is {$lib.len($set)} item in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There is 1 item in the set', msgs)

            # view
            q = '''
                $view = $lib.view.get()
                $set = $lib.set($view)
                $set.add($lib.view.get())
                $set.add($lib.view.get())

                $layr = $lib.layer.add().iden
                $newview = $lib.view.add(($layr,))
                $set.add($newview)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 2 items in the set', msgs)

            # Dict
            q = '''
                $dict = ({
                    "foo": "bar",
                    "biz": "baz",
                })
                $set = $lib.set($dict)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            q = '''
                $dict = ({
                    "foo": "bar",
                    "biz": "baz",
                })
                $set = $lib.set()
                $set.adds($dict)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 2 items in the set', msgs)

            # List
            q = '''
                $list = (1, 2, 3)
                $set = $lib.set($list)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            q = '''
                $list = (1, 2, 3, 1, 2, 3, 1, 2, 3)
                $set = $lib.set()
                $set.adds($list)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 3 items in the set', msgs)

            q = '''
                $list = ((4, 5, 6, 7), (1, 2, 3, 4))
                $set = $lib.set()
                $set.adds($list)
                $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            # Set
            q = '''
                $setA = $lib.set(1, 1, 2, 2, 3)
                $setB = $lib.set($setA)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            q = '''
                $setA = $lib.set(1, 1, 2, 2, 3)
                $setB = $lib.set()

                $setB.adds($setA)
                $lib.print(`There are {$lib.len($setB)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 3 items in the set', msgs)

            # path
            q = '''
                inet:ip
                $set = $lib.set()
                $set.add($path)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            # PathMeta
            q = '''
                inet:ip
                $set = $lib.set()
                $meta = $path.meta
                $set.add($meta)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            # pathvars
            q = '''
                inet:ip
                $set = $lib.set()
                $vars = $path.vars
                $set.add($vars)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            # text
            q = '''
                $text = () $text.append(beepboopgetthejedi)
                $set = $lib.set($text)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            # stattally
            q = '''
                $tally = $lib.stats.tally()
                $tally.inc(foo)
                $set = $lib.set($tally)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('is mutable and cannot be used in a set', msgs)

            # mix
            q = '''
            $user = $lib.auth.users.add(foo)
            $list = (1, 1, 'a', $user, $user, $lib.view.get(), $lib.view.get(), $lib.queue.add(neatq), $lib.queue.byname(neatq), false)
            $set = $lib.set()
            $set.adds($list)
            $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 6 items in the set', msgs)

            q = '''
            $list = (
                1, 2, 3, 4,
                (2), (3), (4), (5),
                (3.0), (4.0), (5.0), (6.0),
                $lib.cast(float, 4), $lib.cast(float, 5), $lib.cast(float, 6), $lib.cast(float, 7)
            )
            $set = $lib.set()
            $set.adds($list)
            $lib.print(`There are {$lib.len($set)} items in the set`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('There are 10 items in the set', msgs)

    async def test_storm_path(self):
        async with self.getTestCore() as core:
            await core.nodes('[ inet:dns:a=(vertex.link, 1.2.3.4) ]')

            links = (
                (1, {'type': 'prop', 'prop': 'fqdn', 'reverse': True}),
                (0, {'type': 'prop', 'prop': 'ip'})
            )
            self.eq(links, await core.callStorm('inet:fqdn=vertex.link -> inet:dns:a -> inet:ip return($path.links())'))

            opts = {'vars': {'testvar': 'test'}}
            text = "[ test:str='123' ] $testkey=testvar [ test:str=$path.vars.$testkey ]"
            nodes = await core.nodes(text, opts=opts)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test'))

            text = "[ test:str='123' ] [ test:str=$path.vars.testkey ]"
            mesgs = await core.stormlist(text)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'StormRuntimeError')
            self.isin('No var with name: testkey', err[1].get('mesg'))

            opts = {'vars': {'testkey': 'testvar'}}
            text = "[ test:str='123' ] $path.vars.$testkey = test [ test:str=$path.vars.testvar ]"
            nodes = await core.nodes(text, opts=opts)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test'))
            self.eq(nodes[1].ndef, ('test:str', '123'))

            opts = {'vars': {'testvar': 'test', 'testkey': 'testvar'}}
            text = '''
                [ test:str='123' ]
                for ($name, $valu) in $path.vars {
                    $lib.print(`{$name}={$valu}`)
                }
            '''
            msgs = await core.stormlist(text, opts=opts)

            self.stormIsInPrint('testvar=test', msgs)
            self.stormIsInPrint('testkey=testvar', msgs)

            async with core.getLocalProxy() as proxy:
                msgs = await proxy.storm('''
                    [ entity:contact=* ]
                    $path.meta.foo = bar
                    $path.meta.baz = faz
                    $path.meta.baz = $lib.undef
                    $path.meta.biz = ('neato', 'burrito')
                    {
                        for ($name, $valu) in $path.meta {
                            $lib.print(`meta: {$name}={$valu}`)
                        }
                    }
                    if $path.meta.foo { $lib.print(foofoofoo) }
                ''').list()
                self.stormIsInPrint('foofoofoo', msgs)
                self.stormIsInPrint('meta: foo=bar', msgs)
                self.stormIsInPrint("meta: biz=['neato', 'burrito']", msgs)
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                self.len(2, pode[1]['path'])
                self.eq('bar', pode[1]['path']['foo'])

                q = '''
                inet:fqdn=vertex.link
                $path.meta.foobar = ('neato', 'burrito')
                '''
                msgs = [mesg async for mesg in proxy.storm(q)]
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                self.eq(pode[1]['path'], {'foobar': ('neato', 'burrito')})

                q = '''
                inet:fqdn=vertex.link
                $path.meta.wat = ({"foo": "bar", "biz": "baz", "thing": ({"1": "2", "2": ["a", "b", "c"], "five": "nine"}) })
                $path.meta.neato = (awesome, burrito)
                '''
                msgs = [mesg async for mesg in proxy.storm(q)]
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                path = pode[1]['path']
                self.eq(('awesome', 'burrito'), path['neato'])
                self.eq('bar', path['wat']['foo'])
                self.eq('baz', path['wat']['biz'])
                self.eq('nine', path['wat']['thing']['five'])
                self.eq('2', path['wat']['thing']['1'])
                self.eq(('a', 'b', 'c'), path['wat']['thing']['2'])

                q = '''
                inet:fqdn=vertex.link
                $path.meta.$node = ('foo', 'bar')
                '''
                msgs = [mesg async for mesg in proxy.storm(q)]
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                path = pode[1]['path']
                self.len(1, path)
                key = list(path.keys())[0]
                self.true(key.startswith('vertex.link'))
                self.eq(('foo', 'bar'), path[key])

                q = '''
                inet:fqdn=vertex.link
                $test = ({"foo": "bar"})
                $path.meta.data = $test
                $test.biz = baz
                '''
                msgs = [mesg async for mesg in proxy.storm(q)]
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                path = pode[1]['path']
                self.len(1, path)
                self.len(2, path['data'])
                self.eq('bar', path['data']['foo'])
                self.eq('baz', path['data']['biz'])

    async def test_stormuser(self):
        # Do not include persistent vars support in this test see
        # test_persistent_vars for that behavior.
        async with self.getTestCore() as core:
            q = '$lib.print($lib.auth.users.get().name)'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('root', mesgs)
            self.eq(core.auth.rootuser.iden, await core.callStorm('return($lib.auth.users.get().iden)'))

            msgs = await core.stormlist('$lib.print($lib.auth.users.list().0)')
            self.stormIsInPrint('auth:user', msgs)
            self.stormIsInPrint("'name': 'root'", msgs)

            await core.stormlist('auth.user.add visi')

            visi = await core.auth.getUserByName('visi')
            opts = {'user': visi.iden}
            self.true(await core.callStorm('return($lib.auth.users.get().allowed(foo.bar, default=(true)))', opts=opts))
            self.false(await core.callStorm('return($lib.auth.users.get().allowed(foo.bar, default=(false)))', opts=opts))

    async def test_persistent_vars(self):
        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                async with core.getLocalProxy() as prox:
                    # User setup for $lib.auth.users.get().vars() tests

                    ret1 = await prox.addUser('user1', passwd='secret')
                    iden1 = ret1.get('iden')

                    await prox.addUserRule(iden1, (True, ('node', 'add')))
                    await prox.addUserRule(iden1, (True, ('node', 'prop', 'set')))
                    await prox.addUserRule(iden1, (True, ('globals', 'get', 'userkey',)))

                    # Basic tests as root for $lib.globals

                    q = '''$lib.globals.adminkey = sekrit
                    $lib.globals.userkey = lessThanSekrit
                    $lib.globals.throwaway = beep
                    $valu=$lib.globals.adminkey
                    $lib.print($valu)
                    '''
                    mesgs = await s_test.alist(prox.storm(q))
                    self.stormIsInPrint('sekrit', mesgs)

                    popq = '''$valu = $lib.globals.throwaway
                    $lib.globals.throwaway = $lib.undef
                    $lib.print(`pop valu is {$valu}`)
                    '''
                    mesgs = await s_test.alist(prox.storm(popq))
                    self.stormIsInPrint('pop valu is beep', mesgs)

                    q = '''$x=({"foo": "1"})
                    $lib.globals.bar = $x
                    $y=$lib.globals.bar
                    $lib.print(`valu={$y.foo}`)
                    '''
                    mesgs = await s_test.alist(prox.storm(q))
                    self.stormIsInPrint('valu=1', mesgs)

                    # get and pop take a secondary default value which may be returned
                    q = '''$valu = $lib.globals.throwaway
                    if ($valu = null) { $valu = (0) }
                    $lib.globals.throwaway = $lib.undef
                    $lib.print(`get valu is {$valu}`)
                    '''
                    mesgs = await s_test.alist(prox.storm(q))
                    self.stormIsInPrint('get valu is 0', mesgs)

                    listq = '''for ($key, $valu) in $lib.globals {
                    $string = `{$key} is {$valu}`
                    $lib.print($string)
                    }
                    '''
                    mesgs = await s_test.alist(prox.storm(listq))
                    self.len(3, [m for m in mesgs if m[0] == 'print'])
                    self.stormIsInPrint('adminkey is sekrit', mesgs)
                    self.stormIsInPrint('userkey is lessThanSekrit', mesgs)

                    rstr = await prox.callStorm('return(`{$lib.globals}`)')
                    self.eq(rstr, "{'adminkey': 'sekrit', 'bar': {'foo': '1'}, 'userkey': 'lessThanSekrit'}")

                    # Storing a valu gets toprim()'d
                    q = '[test:str=test] $lib.auth.users.get().vars.mynode = $node return($lib.auth.users.get().vars.mynode)'
                    data = await prox.callStorm(q)
                    self.eq(data, 'test')

                    # Prims get tostr()'d
                    await prox.callStorm('$foo = (my, nested, valu) $lib.globals.$foo = haha')

                    mesgs = await s_test.alist(prox.storm(listq))
                    self.stormIsInPrint("['my', 'nested', 'valu'] is haha", mesgs)

                async with core.getLocalProxy() as uprox:
                    self.true(await uprox.setCellUser(iden1))

                    q = '''$lib.auth.users.get().vars.somekey = hehe
                    $valu=$lib.auth.users.get().vars.somekey
                    $lib.print($valu)
                    '''
                    mesgs = await s_test.alist(uprox.storm(q))
                    self.stormIsInPrint('hehe', mesgs)

                    q = '''$lib.auth.users.get().vars.somekey = hehe
                    $lib.auth.users.get().vars.anotherkey = weee
                    [test:str=$lib.auth.users.get().vars.somekey]
                    '''
                    mesgs = await s_test.alist(uprox.storm(q))
                    self.len(1, await core.nodes('test:str=hehe'))

                    listq = '''for ($key, $valu) in $lib.auth.users.get().vars {
                        $string = `{$key} is {$valu}`
                        $lib.print($string)
                    }
                    '''
                    mesgs = await s_test.alist(uprox.storm(listq))
                    self.stormIsInPrint('somekey is hehe', mesgs)
                    self.stormIsInPrint('anotherkey is weee', mesgs)

                    popq = '''$lib.auth.users.get().vars.anotherkey = $lib.undef'''
                    mesgs = await s_test.alist(uprox.storm(popq))

                    mesgs = await s_test.alist(uprox.storm(listq))
                    self.len(1, [m for m in mesgs if m[0] == 'print'])
                    self.stormIsInPrint('somekey is hehe', mesgs)

                    # the user can access the specific core.vars key
                    # that they have access to but not the admin key
                    q = '''$valu=$lib.globals.userkey
                        $lib.print($valu)
                        '''
                    mesgs = await s_test.alist(uprox.storm(q))
                    self.stormIsInPrint('lessThanSekrit', mesgs)

                    # While the user has get perm, they do not have set or pop
                    # permission
                    q = '''$lib.globals.userkey = $lib.undef'''
                    mesgs = await s_test.alist(uprox.storm(q))
                    self.len(0, [m for m in mesgs if m[0] == 'print'])
                    errs = [m for m in mesgs if m[0] == 'err']
                    self.len(1, errs)
                    self.eq(errs[0][1][0], 'AuthDeny')

                    q = '''$lib.globals.userkey = newSekritValu'''
                    mesgs = await s_test.alist(uprox.storm(q))
                    self.len(0, [m for m in mesgs if m[0] == 'print'])
                    errs = [m for m in mesgs if m[0] == 'err']
                    self.len(1, errs)
                    self.eq(errs[0][1][0], 'AuthDeny')

                    # Attempting to access the adminkey fails
                    q = '''$valu=$lib.globals.adminkey
                    $lib.print($valu)
                    '''
                    mesgs = await s_test.alist(uprox.storm(q))
                    self.len(0, [m for m in mesgs if m[0] == 'print'])
                    errs = [m for m in mesgs if m[0] == 'err']
                    self.len(1, errs)
                    self.eq(errs[0][1][0], 'AuthDeny')

                    # if the user attempts to list the values in
                    # core.vars, they only get the values they can read.
                    corelistq = '''
                    for ($key, $valu) in $lib.globals {
                        $string = `{$key} is {$valu}`
                        $lib.print($string)
                    }
                    '''
                    mesgs = await s_test.alist(uprox.storm(corelistq))
                    self.len(1, [m for m in mesgs if m[0] == 'print'])
                    self.stormIsInPrint('userkey is lessThanSekrit', mesgs)

            async with self.getTestCore(dirn=dirn) as core:
                # And our variables do persist AFTER restarting the cortex,
                # so they are persistent via the slab.
                async with core.getLocalProxy() as uprox:
                    self.true(await uprox.setCellUser(iden1))

                    mesgs = await uprox.storm(listq).list()
                    self.len(1, [m for m in mesgs if m[0] == 'print'])
                    self.stormIsInPrint('somekey is hehe', mesgs)

                    q = '''$valu=$lib.globals.userkey
                    $lib.print($valu)
                    '''
                    mesgs = await uprox.storm(q).list()
                    self.stormIsInPrint('lessThanSekrit', mesgs)

                    # The StormHiveDict is safe when computing things
                    q = '''[test:int=1234]
                    $lib.auth.users.get().vars.someint = $node.value
                    [test:str=$lib.auth.users.get().vars.someint]
                    '''
                    mesgs = await uprox.storm(q).list()
                    podes = [m[1] for m in mesgs if m[0] == 'node']
                    self.len(2, podes)
                    self.eq({('test:str', '1234'), ('test:int', 1234)},
                            {pode[0] for pode in podes})

    async def test_persistent_vars_mutability(self):

        with self.getTestDir() as dirn:
            dirn00 = s_common.gendir(dirn, 'core00')
            dirn01 = s_common.gendir(dirn, 'core01')

            async with self.getTestCore(dirn=dirn00) as core00:
                valu = await core00.callStorm('return($lib.globals.newp)')
                self.none(valu)

                valu = await core00.callStorm('$lib.globals.testlist = (foo, bar, baz) return($lib.globals.testlist)')
                self.eq(valu, ['foo', 'bar', 'baz'])

                valu = await core00.callStorm('$lib.globals.testdict = ({"foo": "bar"}) return($lib.globals.testdict)')
                self.eq(valu, {'foo': 'bar'})

                # Can mutate list values?
                valu = await core00.callStorm('$tl = $lib.globals.testlist $tl.rem(bar) return($tl)')
                self.eq(valu, ['foo', 'baz'])

                # List mutations don't persist
                valu = await core00.callStorm('return($lib.globals.testlist)')
                self.eq(valu, ['foo', 'bar', 'baz'])

                # Can mutate dict values?
                valu = await core00.callStorm('$td = $lib.globals.testdict $td.bar=foo return($td)')
                self.eq(valu, {'foo': 'bar', 'bar': 'foo'})

                # Dict mutations don't persist
                valu = await core00.callStorm('return($lib.globals.testdict)')
                self.eq(valu, {'foo': 'bar'})

                # Global list returns mutable objects
                q = '''
                    $ret = ({})
                    for ($key, $val) in $lib.globals {
                        $ret.$key = $val
                    }
                    $ret.testdict.boo = bar
                    $ret.testlist.append(moo)
                    return($ret)
                '''
                valu = await core00.callStorm(q)
                self.eq(valu, {
                    'testdict': {'boo': 'bar', 'foo': 'bar'},
                    'testlist': ['foo', 'bar', 'baz', 'moo'],
                })

    async def test_storm_lib_time(self):

        async with self.getTestCore() as core:

            self.eq(20000000, await core.callStorm('return($lib.time.fromunix(20))'))
            self.eq(1500000, await core.callStorm("return($lib.time.fromunix('1.5'))"))
            self.eq(1500000, await core.callStorm('return($lib.time.fromunix((1.5)))'))
            self.eq(10000000, await core.callStorm("return($lib.time.fromunix('1e1'))"))

            badvals = (
                ("'newp'", 'newp'),
                ('(null)', 'null'),
                ('([])', '[]'),
                ("'inf'", 'inf'),
                ("'-inf'", '-inf'),
                ("'nan'", 'nan'),
                ("$lib.json.load('1e400')", 'inf'),
                ('$lib.math.number(inf)', 'Infinity'),
                ('$lib.math.number(nan)', 'NaN'),
                ("'1e308'", '1e308'),
                (f"$lib.json.load('1{'0' * 400}')", '1000'),
            )
            for text, valu in badvals:
                with self.raises(s_exc.BadArg) as cm:
                    await core.callStorm(f'return($lib.time.fromunix({text}))')
                self.isin('Invalid unix epoch time', cm.exception.get('mesg'))
                self.isin(valu, cm.exception.get('mesg'))

            q = 'try { $lib.time.fromunix(newp) } catch BadArg as err { return($err.mesg) }'
            self.eq("Invalid unix epoch time: 'newp'", await core.callStorm(q))

            query = '''$valu="10/1/2017 2:52"
            $parsed=$lib.time.parse($valu, "%m/%d/%Y %H:%M")
            [test:int=$parsed]
            '''
            nodes = await core.nodes(query)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 1506826320000000)

            query = '''$valu="10/1/2017 1:22-01:30"
            $parsed=$lib.time.parse($valu, "%m/%d/%Y %H:%M%z")
            [test:int=$parsed]
            '''
            nodes = await core.nodes(query)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 1506826320000000)

            query = '''$valu="10/1/2017 3:52+01:00"
            $parsed=$lib.time.parse($valu, "%m/%d/%Y %H:%M%z")
            [test:int=$parsed]
            '''
            nodes = await core.nodes(query)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 1506826320000000)

            # Sad case for parse
            query = '''$valu="10/1/2017 2:52"
            $parsed=$lib.time.parse($valu, "%m/%d/%Y--%H:%MTZ")
            [test:int=$parsed]
            '''
            mesgs = await core.stormlist(query)
            ernfos = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, ernfos)
            self.isin('Error during time parsing', ernfos[0][1].get('mesg'))

            # We can optionally suppress that if error we want to do so and then
            # we can compare the return value against (null) if we wanted to
            # do any flow control based on that information.
            query = '''$valu="10/1/2017 2:52"
            $parsed=$lib.time.parse($valu, "%m/%d/%Y--%H:%MTZ", errok=(true))
            return ($parsed)'''
            ret = await core.callStorm(query)
            self.none(ret)

            self.none(await core.callStorm('return($lib.time.parse((true), "%m/%d/%Y", errok=(true)))'))

            q = 'function f(fmt as str) { return($lib.time.parse(newp, $fmt)) } return($f("%Y"))'
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.callStorm(q)

            self.eq('%Y', cm.exception.get('format'))

            with self.raises(s_exc.BadArg) as cm:
                await core.callStorm('return($lib.time.parse(None, (null)))')

            self.isin('requires a format string, not (null)', cm.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as cm:
                await core.callStorm('return($lib.time.parse(None, (null), errok=(true)))')

            self.isin('requires a format string, not (null)', cm.exception.get('mesg'))

            query = '''[test:str=1234 :tick=20190917]
            $lib.print($lib.time.format(:tick, "%Y-%d-%m"))
            '''
            mesgs = await core.stormlist(query)
            self.stormIsInPrint('2019-17-09', mesgs)

            # Strs can be parsed using time norm routine.
            query = '''$valu=$lib.time.format('200103040516', '%Y %m %d')
            $lib.print($valu)
            '''
            mesgs = await core.stormlist(query)
            self.stormIsInPrint('2001 03 04', mesgs)

            # Out of bounds case for datetime
            query = '''[test:int=253402300800000000]
            $valu=$lib.time.format($node.value, '%Y')'''
            mesgs = await core.stormlist(query)
            ernfos = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, ernfos)
            self.isin('Failed to norm a time value prior to formatting', ernfos[0][1].get('mesg'))

            # Cant format ?/* times
            query = '$valu=$lib.time.format("?", "%Y")'
            mesgs = await core.stormlist(query)
            ernfos = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, ernfos)
            self.isin('', ernfos[0][1].get('mesg'))

            query = '$valu=$lib.time.format("*", "%Y")'
            mesgs = await core.stormlist(query)
            ernfos = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, ernfos)
            self.isin('', ernfos[0][1].get('mesg'))

            q = 'function f(fmt as str) { return($lib.time.format("?", $fmt)) } return($f("%Y"))'
            with self.raises(s_exc.BadArg) as cm:
                await core.callStorm(q)

            self.eq('%Y', cm.exception.get('format'))

            with self.raises(s_exc.BadArg) as cm:
                await core.callStorm('return($lib.time.format(2020, (null)))')

            self.isin('requires a format string, not (null)', cm.exception.get('mesg'))

            # Get time parts
            self.eq(2021, await core.callStorm('return($lib.time.year(20211031020304))'))
            self.eq(10, await core.callStorm('return($lib.time.month(20211031020304))'))
            self.eq(31, await core.callStorm('return($lib.time.day(20211031020304))'))
            self.eq(2, await core.callStorm('return($lib.time.hour(20211031020304))'))
            self.eq(3, await core.callStorm('return($lib.time.minute(20211031020304))'))
            self.eq(4, await core.callStorm('return($lib.time.second(20211031020304))'))
            self.eq(6, await core.callStorm('return($lib.time.dayofweek(20211031020304))'))
            self.eq(303, await core.callStorm('return($lib.time.dayofyear(20211031020304))'))
            self.eq(30, await core.callStorm('return($lib.time.dayofmonth(20211031020304))'))
            self.eq(9, await core.callStorm('return($lib.time.monthofyear(20211031020304))'))

            tick = s_time.parse('2020-02-11 14:08:00.123')
            valu = await core.callStorm('return($lib.time.toUTC(2020-02-11@14:08:00.123, EST))')
            self.eq(valu, (True, tick + (s_time.onehour * 5)))

            valu = await core.callStorm('return($lib.time.toUTC(2020, VISI))')
            self.false(valu[0])
            self.eq(valu[1]['err'], 'BadArg')

            query = '''$valu="2020-10-01 01:30:00"
            $parsed=$lib.time.parse($valu, "%Y-%m-%d %H:%M:%S")
            $lib.print($lib.time.toUTC($parsed, US/Eastern))
            '''
            mesgs = await core.stormlist(query)
            self.stormIsInPrint('1601530200000', mesgs)

            # Test with different timezone abbreviations

            # EST (Eastern Standard Time) - UTC-5
            tick = s_time.parse('2020-02-11 14:08:00.123')
            valu = await core.callStorm('return($lib.time.toUTC(2020-02-11@14:08:00.123, EST))')
            self.eq(valu, (True, tick + (s_time.onehour * 5)))

            # PST (Pacific Standard Time) - UTC-8
            tick = s_time.parse('2020-02-11 14:08:00.123')
            valu = await core.callStorm('return($lib.time.toUTC(2020-02-11@14:08:00.123, US/Pacific))')
            self.eq(valu, (True, tick + (s_time.onehour * 8)))

            # America/Los_Angeles - during DST - UTC-7
            tick = s_time.parse('2020-07-11 14:08:00.123')
            valu = await core.callStorm('return($lib.time.toUTC(2020-07-11@14:08:00.123, America/Los_Angeles))')
            self.eq(valu, (True, tick + (s_time.onehour * 7)))

            # America/New_York - during DST - UTC-4
            tick = s_time.parse('2020-07-11 14:08:00.123')
            valu = await core.callStorm('return($lib.time.toUTC(2020-07-11@14:08:00.123, America/New_York))')
            self.eq(valu, (True, tick + (s_time.onehour * 4)))

            # America/New_York - not during DST - UTC-5
            tick = s_time.parse('2020-02-11 14:08:00.123')
            valu = await core.callStorm('return($lib.time.toUTC(2020-02-11@14:08:00.123, America/New_York))')
            self.eq(valu, (True, tick + (s_time.onehour * 5)))

            # Invalid timezone
            valu = await core.callStorm('return($lib.time.toUTC(2020-02-11@14:08:00.123, InvalidTZ))')
            self.false(valu[0])
            self.isin('Unknown timezone', valu[1]['errinfo']['mesg'])

            # Ambiguous time
            query = '''$valu="2020-11-01 01:30:00"
            $parsed=$lib.time.parse($valu, "%Y-%m-%d %H:%M:%S")
            return($lib.time.toUTC($parsed, America/New_York))
            '''
            mesgs = await core.callStorm(query)
            self.false(mesgs[0])
            self.isin('Ambiguous time', mesgs[1]['errinfo']['mesg'])

            valu = await core.callStorm('return($lib.time.format($lib.cast(time, 20251002), $lib.time.formats.iso8601))')
            self.eq(valu, '2025-10-02T00:00:00Z')

            valu = await core.callStorm('return($lib.time.format($lib.cast(time, 20251002), $lib.time.formats.iso8601us))')
            self.eq(valu, '2025-10-02T00:00:00.000000Z')

            valu = await core.callStorm('return($lib.time.format($lib.cast(time, 20251002), $lib.time.formats.rfc2822))')
            self.eq(valu, '02 Oct 2025 00:00:00 UT')

            valu = await core.callStorm('return($lib.time.format($lib.cast(time, 20251002), $lib.time.formats.legacy))')
            self.eq(valu, '2025/10/02 00:00:00.000000')

    async def test_storm_lib_time_ticker(self):

        async with self.getTestCore() as core:
            iden = s_common.guid()
            await core.nodes('''
                $lib.queue.add(visi)
                $lib.dmon.add(${
                    $visi=$lib.queue.byname(visi)
                    for $tick in $lib.time.ticker(0.01) {
                        $visi.put($tick)
                    }
                }, ddef=({"iden": $iden}))
            ''', opts={'vars': {'iden': iden}})
            nodes = await core.nodes('for ($offs, $tick) in $lib.queue.byname(visi).gets(size=3) { [test:int=$tick] } ')
            self.len(3, nodes)
            self.eq({0, 1, 2}, {node.ndef[1] for node in nodes})
            self.nn(await core.getStormDmon(iden))

    async def test_stormtypes_telepath(self):

        class FakeService:

            async def doit(self, x):
                return x + 20

            async def fqdns(self):
                yield 'woot.com'
                yield 'vertex.link'

            async def ipv4s(self):
                return ('1.2.3.4', '5.6.7.8')

            @s_stormtypes.stormfunc(readonly=True)
            async def rodoit(self, x):
                return x + 30

            @s_stormtypes.stormfunc(readonly=True)
            async def rofqdns(self):
                yield 'woot.com'
                yield 'vertex.link'

        async with self.getTestCore() as core:

            fake = FakeService()
            core.dmon.share('fake', fake)
            lurl = core.getLocalUrl(share='fake')

            await core.nodes('[ inet:ip=1.2.3.4 :asn=20 ]')

            varz = {'url': lurl}
            opts = {'vars': varz}

            q = '[ inet:ip=1.2.3.4 :asn=20 ] $asn = $lib.telepath.open($url).doit(:asn) [ :asn=$asn ]'
            nodes = await core.nodes(q, opts=opts)
            self.propeq(nodes[0], 'asn', 40)

            nodes = await core.nodes('for $fqdn in $lib.telepath.open($url).fqdns() { [ inet:fqdn=$fqdn ] }', opts=opts)
            self.len(2, nodes)

            nodes = await core.nodes('for $ipv4 in $lib.telepath.open($url).ipv4s() { [ inet:ip=$ipv4 ] }', opts=opts)
            self.len(2, nodes)

            with self.raises(s_exc.NoSuchName):
                await core.nodes('$lib.telepath.open($url)._newp()', opts=opts)

            mesgs = await core.stormlist('$lib.print($lib.telepath.open($url))', opts=opts)
            self.stormIsInPrint("telepath:proxy: <synapse.telepath.Proxy object", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.telepath.open($url).doit)', opts=opts)
            self.stormIsInPrint("telepath:proxy:method: <synapse.telepath.Method", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.telepath.open($url).fqdns)', opts=opts)
            self.stormIsInPrint("telepath:proxy:genrmethod: <synapse.telepath.GenrMethod", mesgs)

            # $lib.telepath.open() is not readonly safe, so hand a readonly runtime an open proxy
            async def runro(text, prox):
                query = await core.getStormQuery(text)
                async with core.getStormRuntime(query, opts={'readonly': True, 'vars': {'prox': None}}) as runt:
                    await runt.setVar('prox', s_stormtypes.Proxy(runt, prox))
                    await alist(runt.execute())
                    return runt.getVar('retn')

            async with await s_telepath.openurl(lurl) as prox:

                self.eq(40, await runro('$retn = $prox.rodoit($(10))', prox))

                q = '$retn = () for $fqdn in $prox.rofqdns() { $retn.append($fqdn) }'
                self.eq(['woot.com', 'vertex.link'], await runro(q, prox))

                with self.raises(s_exc.IsReadOnly) as cm:
                    await runro('$retn = $prox.doit($(10))', prox)
                self.eq('doit() is not marked readonly safe.', cm.exception.get('mesg'))

                with self.raises(s_exc.IsReadOnly) as cm:
                    await runro('for $fqdn in $prox.fqdns() { }', prox)
                self.eq('fqdns() is not marked readonly safe.', cm.exception.get('mesg'))

            unfo = await core.addUser('lowuesr')
            user = unfo.get('iden')

            opts = {'user': user, 'vars': varz}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return ( $lib.telepath.open($url).ipv4s() )', opts=opts)
            await core.addUserRule(user, (True, ('telepath', 'open')))
            self.len(2, await core.callStorm('return ( $lib.telepath.open($url).ipv4s() )', opts=opts))

            # SynErr exceptions are allowed through. They can be caught by storm.
            with self.raises(s_exc.BadUrl):
                await core.callStorm('$prox=$lib.telepath.open("weeeeeeeeeeeeee")')

            # Connection failures are raised as LinkErr exceptions which name the endpoint.
            with self.raises(s_exc.LinkErr) as cm:
                await core.callStorm('$prox=$lib.telepath.open("tcp://0.0.0.0:60000")')
            emsg = cm.exception.get('mesg')
            self.isin('Unable to connect to tcp://0.0.0.0:60000', emsg)
            self.isin('Connect call failed', emsg)

            # Other Python exceptions are caught and raised as StormRuntimeError exceptions.
            with mock.patch('synapse.telepath.openurl', side_effect=ValueError('newp')):
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.callStorm('$prox=$lib.telepath.open("tcp://0.0.0.0:60000")')
            emsg = cm.exception.get('mesg')
            self.isin('Failed to connect to Telepath service: "tcp://0.0.0.0:60000" error: newp', emsg)

    async def test_storm_lib_queue(self):

        async with self.getTestCore() as core:

            msgs = await core.stormlist('queue.add visi')
            self.stormIsInPrint('queue added: visi', msgs)

            with self.raises(s_exc.DupName):
                await core.nodes('queue.add visi')

            msgs = await core.stormlist('queue.list')
            self.stormIsInPrint('Storm queue list:', msgs)
            self.stormIsInPrint('visi', msgs)

            name = await core.callStorm('$q = $lib.queue.byname(visi) return ($q.name)')
            self.eq(name, 'visi')

            nodes = await core.nodes('$q = $lib.queue.byname(visi) [ inet:ip=1.2.3.4 ] $q.put( $node.repr() )')
            nodes = await core.nodes('$q = $lib.queue.byname(visi) ($offs, $ipv4) = $q.get(0) inet:ip=$ipv4')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            # test iter use case
            q = '$q = $lib.queue.add(blah) [ inet:ip=1.2.3.4 inet:ip=5.5.5.5 ] $q.put( $node.repr() )'
            nodes = await core.nodes(q)
            self.len(2, nodes)

            # Put a value into the queue that doesn't exist in the cortex so the lift can nop
            await core.nodes('$q = $lib.queue.byname(blah) $q.put("8.8.8.8")')

            nodes = await core.nodes('''
                $q = $lib.queue.byname(blah)
                for ($offs, $ipv4) in $q.gets(0, wait=0) {
                    inet:ip=$ipv4
                }
            ''')
            self.len(2, nodes)

            nodes = await core.nodes('''
                $q = $lib.queue.byname(blah)
                for ($offs, $ipv4) in $q.gets(wait=0) {
                    inet:ip=$ipv4
                    $q.cull($offs)
                }
            ''')
            self.len(2, nodes)

            q = '$q = $lib.queue.byname(blah) for ($offs, $ipv4) in $q.gets(wait=0) { inet:ip=$ipv4 }'
            nodes = await core.nodes(q)
            self.len(0, nodes)

            qiden = await core.callStorm('return($lib.queue.byname(visi).iden)')
            msgs = await core.stormlist(f'queue.del {qiden}')
            self.stormIsInPrint(f'queue removed: {qiden}', msgs)

            with self.raises(s_exc.BadArg):
                await core.nodes('queue.del visi')

            with self.raises(s_exc.NoSuchName):
                await core.nodes('$lib.queue.byname(newp).get()')

            await core.nodes('''
                $doit = $lib.queue.add(doit)
                $doit.puts((foo,bar))
            ''')
            nodes = await core.nodes('for ($offs, $name) in $lib.queue.byname(doit).gets(size=2) { [test:str=$name] }')
            self.len(2, nodes)

            q = '$item = $lib.queue.byname(doit).get(offs=1) [test:str=$item.0]'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'for ($offs, $name) in $lib.queue.byname(doit).gets(size=1, offs=1) { [test:str=$name] }'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # test other users who have access to this queue can do things to it
            async with core.getLocalProxy() as root:
                # add users
                await root.addUser('synapse')
                await root.addUser('wootuser')

                synu = await core.auth.getUserByName('synapse')
                woot = await core.auth.getUserByName('wootuser')

                # make a queue
                with self.raises(s_exc.AuthDeny):
                    opts = {'user': synu.iden}
                    await core.nodes('queue.add synq', opts=opts)

                rule = (True, ('queue', 'add'))
                await root.addUserRule(synu.iden, rule, indx=None)
                opts = {'user': synu.iden}
                msgs = await core.stormlist('queue.add synq', opts=opts)
                self.stormIsInPrint('queue added: synq', msgs)

                qiden = await core.callStorm('return($lib.queue.byname(synq).iden)')
                rule = (True, ('queue', 'get'))
                await root.addUserRule(synu.iden, rule, indx=None, gateiden=qiden)
                await root.addUserRule(synu.iden, (True, ('queue', 'put')), indx=None, gateiden=qiden)

                opts = {'user': synu.iden}
                await core.nodes('$q = $lib.queue.byname(synq) $q.puts((bar, baz))', opts=opts)

                # now let's see our other user fail to add things
                with self.raises(s_exc.AuthDeny):
                    opts = {'user': woot.iden}
                    await core.nodes('$lib.queue.byname(synq).get()', opts=opts)

                await root.addUserRule(woot.iden, rule, indx=None)
                msgs = await core.stormlist('$lib.print($lib.queue.byname(synq).get(wait=0))')
                self.stormIsInPrint("(0, 'bar')", msgs)

                with self.raises(s_exc.AuthDeny):
                    opts = {'user': woot.iden, 'vars': {'iden': qiden}}
                    await core.nodes('$lib.queue.del($iden)', opts=opts)

                rule = (True, ('queue', 'del'))
                await root.addUserRule(woot.iden, rule, indx=None, gateiden=qiden)

                opts = {'user': woot.iden, 'vars': {'iden': qiden}}
                await core.nodes('$lib.queue.del($iden)', opts=opts)

                with self.raises(s_exc.NoSuchName):
                    await core.nodes('$lib.queue.byname(synq)')

                await core.callStorm('$lib.queue.gen(poptest).puts((foo, bar, baz))')
                self.eq('poptest', await core.callStorm('return($lib.queue.byname(poptest).name)'))
                self.eq((0, 'foo'), await core.callStorm('return($lib.queue.byname(poptest).pop(0))'))
                self.eq((1, 'bar'), await core.callStorm('return($lib.queue.byname(poptest).pop(1))'))
                self.eq((2, 'baz'), await core.callStorm('return($lib.queue.byname(poptest).pop(2))'))
                self.none(await core.callStorm('return($lib.queue.byname(poptest).pop(2))'))
                self.none(await core.callStorm('return($lib.queue.byname(poptest).pop())'))
                # Repopulate the queue, we now have data in index 3, 4, and 5
                await core.callStorm('$lib.queue.gen(poptest).puts((foo, bar, baz))')
                # Out of order pop() with a index does not cull.
                self.eq((4, 'bar'), await core.callStorm('return($lib.queue.byname(poptest).pop(4))'))
                self.eq((3, 'foo'), await core.callStorm('return($lib.queue.byname(poptest).pop())'))
                self.eq((5, 'baz'), await core.callStorm('return($lib.queue.byname(poptest).pop())'))
                self.none(await core.callStorm('return($lib.queue.byname(poptest).pop())'))

    async def test_storm_lib_queue_add_iden(self):
        async with self.getTestCore() as core:
            iden = s_common.guid()
            opts = {'vars': {'iden': iden}}
            qiden = await core.callStorm('$q = $lib.queue.add(foo, iden=$iden) return($q.iden)', opts=opts)
            self.eq(iden, qiden)

            with self.raises(s_exc.BadArg):
                await core.callStorm('$q = $lib.queue.add(bar, iden=12345)')

    async def test_storm_lib_queue_add_and_list(self):
        async with self.getTestCore() as core:

            new_q1 = await core.callStorm('$q = $lib.queue.add(foo) return($q.name)')
            self.eq(new_q1, 'foo')

            with self.raises(s_exc.DupName):
                new_q1 = await core.callStorm('$q = $lib.queue.add(foo) return($q.name)')

            new_q2 = await core.callStorm('$q = $lib.queue.add(bar) return($q.iden)')
            self.nn(new_q2)

            qlist = await core.callStorm('return($lib.queue.list())')
            self.true(any(q['name'] == 'foo' for q in qlist))

    async def test_storm_lib_queue_del(self):
        async with self.getTestCore() as core:
            await core.callStorm('$lib.queue.add(foo)')

            with self.raises(s_exc.BadArg):
                await core.callStorm('$lib.queue.del(foo)')
            qiden = await core.callStorm('$q = $lib.queue.byname(foo) return($q.iden)')
            await core.callStorm(f'$lib.queue.del({qiden})')

            # delete a non-existent queue
            fakeiden = s_common.guid()
            with self.raises(s_exc.NoSuchIden):
                await core.callStorm(f'$lib.queue.del({fakeiden})')

    async def test_storm_lib_queue_gen(self):
        async with self.getTestCore() as core:
            iden1 = await core.callStorm('$q = $lib.queue.gen(genq) return($q.iden)')
            self.nn(iden1)

            iden2 = await core.callStorm('$q = $lib.queue.gen(genq) return($q.iden)')
            self.eq(iden1, iden2)

    async def test_storm_lib_queue_get_byname_and_iden(self):
        async with self.getTestCore() as core:

            qname = await core.callStorm('$q = $lib.queue.add(bynq) return($q.name)')
            qbyname = await core.callStorm('$q = $lib.queue.byname(bynq) return($q.name)')
            self.eq(qname, qbyname)

            qiden = await core.callStorm(f'$q = $lib.queue.byname({qname}) return($q.iden)')
            qnamebyiden = await core.callStorm(f'$q = $lib.queue.get({qiden}) return($q.name)')
            self.eq(qname, qnamebyiden)

    async def test_storm_lib_queue_put_get(self):
        async with self.getTestCore() as core:
            iden = await core.callStorm('$q = $lib.queue.add(putgetq) return($q.iden)')
            await core.callStorm(f'$q = $lib.queue.get({iden}) $q.put(woot)')
            val = await core.callStorm(f'$q = $lib.queue.get({iden}) return($q.get().1)')
            self.eq(val, 'woot')

    async def test_storm_lib_queue_nosuchname(self):
        async with self.getTestCore() as core:
            with self.raises(s_exc.NoSuchIden) as cm:
                await core.reqCoreQueue('deedbeef12341234')
            self.isin('No queue with iden', str(cm.exception))

    async def test_storm_lib_queue_authgate_perms(self):
        async with self.getTestCoreAndProxy() as (core, prox):

            user = await core.auth.addUser('authgateuser')
            qiden = await core.callStorm('$q = $lib.queue.add(authgateq) return($q.iden)')

            async with core.getLocalProxy(user='authgateuser') as usercore:
                with self.raises(s_exc.AuthDeny):
                    await usercore.callStorm(f'$lib.queue.get({qiden})')

            rule = (True, ('queue', 'get'))
            await user.addRule(rule, gateiden=qiden)
            async with core.getLocalProxy(user='authgateuser') as usercore:
                await usercore.callStorm(f'$lib.queue.get({qiden})')

            rule = (True, ('queue', 'put'))
            await prox.addUserRule(user.iden, rule, gateiden=qiden)
            async with core.getLocalProxy(user='authgateuser') as usercore:
                await usercore.callStorm(f'$q = $lib.queue.get({qiden}) $q.put(woot)')

            rule = (True, ('queue', 'del'))
            await prox.addUserRule(user.iden, rule, gateiden=qiden)
            async with core.getLocalProxy(user='authgateuser') as usercore:
                await usercore.callStorm(f'$lib.queue.del({qiden})')

                # Coverage for the Cortex queue:del nexus handler
                name = 'deleteme'
                iden = s_common.guid()
                await core.addCoreQueue(
                    {'name': name,
                     'creator': core.auth.rootuser.iden,
                     'iden': iden}
                )
                await core.auth.delAuthGate(iden)
                await core.delCoreQueue(iden)
                with self.raises(s_exc.NoSuchIden):
                    await core.reqCoreQueue(iden)

    async def test_storm_node_data(self):

        async with self.getTestCore() as core:
            stormpkg = {
                'name': 'nodedatatest',
                'version': '0.0.1',
                'commands': (
                    {
                     'name': 'nd.permtest',
                     'storm': '$node.data.get(foo:bar)',
                    },
                ),
            }

            await core.addStormPkg(stormpkg)

            nodes = await core.nodes('[test:int=10] $node.data.set(foo, hehe)')

            self.len(1, nodes)
            self.eq(await nodes[0].getData('foo'), 'hehe')

            nodes = await core.nodes('test:int $foo=$node.data.get(foo) [ test:str=$foo ] +test:str')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'hehe'))

            q = 'test:int for ($name, $valu) in $node.data.list() { [ test:str=$name ] } +test:str'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'foo'))

            # list() exposes data from all layers from top-down
            fork = await core.callStorm('return ( $lib.view.get().fork().iden )')
            await core.nodes('test:int=10 $node.data.set(bar, newp)')
            await core.nodes('test:int=10 $node.data.set(bar, baz)', opts={'view': fork})
            data = await core.callStorm('test:int=10 return( $node.data.list() )', opts={'view': fork})
            self.sorteq(data, (('bar', 'baz'), ('foo', 'hehe')))

            # delete and remake the node to confirm data wipe
            nodes = await core.nodes('test:int=10 | delnode')
            nodes = await core.nodes('test:int=10')
            self.len(0, nodes)

            nodes = await core.nodes('[test:int=10]')

            self.none(await nodes[0].getData('foo'))

            nodes = await core.nodes('[ test:int=20 ] $node.data.set(woot, woot)')
            self.eq('woot', await nodes[0].getData('woot'))

            nodes = await core.nodes('test:int=20 [ test:str=$node.data.pop(woot) ]')

            self.none(await nodes[1].getData('woot'))
            self.eq(nodes[0].ndef, ('test:str', 'woot'))

            visi = await core.auth.addUser('visi')
            async with core.getLocalProxy(user='visi') as asvisi:
                self.eq(None, await asvisi.callStorm('test:int return($node.data.get(foo))'))

            await visi.addRule((True, ('view', 'fork')))

            asvisi = {'user': visi.iden}
            view = await core.callStorm('return($lib.view.get().fork().iden)', opts=asvisi)

            asvisi['view'] = view
            layr = core.getView(view).layers[0]
            await visi.addRule((True, ('node',)), gateiden=layr.iden)
            await core.nodes('[ inet:ip=1.2.3.4 ] $node.data.set(woot, (10))', opts=asvisi)

            # test interaction between LibLift and setting node data
            q = '''
            for $i in $lib.range((10)) {
                [test:int=$i]
                $node.data.set(laststatus, "start")
            }
            '''
            await core.callStorm(q)
            q = '''
            for $work in $lib.lift.byNodeData(laststatus) {
                if ($work.value > 5) {
                    $work.data.set(laststatus, "running")
                } else {
                    $work.data.set(laststatus, "done")
                }
                $status = $work.data.get(laststatus)
                $lib.print(`#{$work.value} status is {$status}`)
            }
            '''
            msgs = await core.stormlist(q)
            for i in range(10):
                if i > 5:
                    self.stormIsInPrint(f'#{i} status is running', msgs)
                else:
                    self.stormIsInPrint(f'#{i} status is done', msgs)

            q = '''
            for $work in $lib.lift.byNodeData(laststatus) {
                if ($work.value = 5) {
                    $work.data.pop(laststatus)
                    $status = $work.data.get(laststatus)
                    $lib.print(`#{$work.value} work status is {$status}`)
                } else {
                    $status = $work.data.get(laststatus)
                    $lib.print(`#{$work.value} is still {$status}`)
                }
            }
            '''
            msgs = await core.stormlist(q)
            prints = [x for x in msgs if x[0] == 'print']
            self.len(10, prints)
            self.stormIsInPrint("#5 work status is null", msgs)

            # has
            q = '''
            [ test:int=10 ]
            $node.data.set(data:key, (false))
            if $node.data.has(lol:nope) {
                $lib.print("But How?")
            } else {
                $lib.print("Working")
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("Working", msgs)

            q = '''
            [ test:int=27 ]
            $node.data.set(data:key, (null))
            if $node.data.has(data:key) {
                $lib.print("Working")
            } else {
                $lib.print("Failure")
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("Working", msgs)

            q = '''
            test:int=27
            if ($node.data.has(data:key) = true) {
                $lib.print("Working")
            } else {
                $lib.print("Failure")
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("Working", msgs)

            q = '''
            test:int=10
            if ($node.data.has(lol:nope) = false) {
                $lib.print("Working")
            } else {
                $lib.print("Failure")
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("Working", msgs)

            q = '''
            $count = (0)
            for $int in $lib.lift.byNodeData(lol:nope) {
                $count = ($count + 1)
            }
            $lib.print(`Count: {$count}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("Count: 0", msgs)

            q = '[test:int=127] $node.data.set(neato:key, (false))'
            await core.nodes(q)
            q = '''
            test:int=127
            if ($node.data.has(neato:key) = true) {
                $lib.print("Working")
            } else {
                $lib.print("Failure")
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("Working", msgs)

    async def test_storm_lib_bytes_base(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex

            opts = {'vars': {'bytes': 10}}

            with self.raises(s_exc.BadArg):
                text = '($size, $sha2) = $lib.axon.put($bytes)'
                nodes = await core.nodes(text, opts=opts)

            asdf = b'asdfasdf'
            asdfset = s_hashset.HashSet()
            asdfset.update(asdf)
            hashes = dict([(n, s_common.ehex(h)) for (n, h) in asdfset.digests()])

            asdfhash_h = '2413fb3709b05939f04cf2e92f7d0897fc2596f9ad0b8a9ea855c7bfebaae892'
            self.eq(asdfhash_h, hashes['sha256'])

            ret = await core.callStorm('return($lib.axon.has($hash))', {'vars': {'hash': asdfhash_h}})
            self.false(ret)
            self.false(await core.callStorm('return($lib.axon.has((null)))'))

            opts = {'vars': {'bytes': asdf}}
            text = '($size, $sha2) = $lib.axon.put($bytes) [ test:int=$size test:str=$sha2 ]'

            nodes = await core.nodes(text, opts=opts)
            self.len(2, nodes)

            opts = {'vars': {'sha256': asdfhash_h}}
            self.eq(8, await core.callStorm('return($lib.axon.size($sha256))', opts=opts))

            hashset = await core.callStorm('return($lib.axon.hashset($sha256))', opts=opts)
            self.eq(hashset, hashes)

            self.eq(nodes[0].ndef, ('test:int', 8))
            self.eq(nodes[1].ndef, ('test:str', asdfhash_h))

            bkey = s_common.uhex(asdfhash_h)
            byts = b''.join([b async for b in (await core.getAxon()).get(bkey)])
            self.eq(b'asdfasdf', byts)

            ret = await core.callStorm('return($lib.axon.has($hash))', {'vars': {'hash': asdfhash_h}})
            self.true(ret)

            # Allow bytes to be directly decoded as a string
            opts = {'vars': {'buf': 'hehe'.encode()}}
            nodes = await core.nodes('$valu=$buf.decode() [test:str=$valu]', opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'hehe'))

            # Allow strings to be encoded as bytes
            self.eq(b'visi', await core.callStorm('$visi=visi return($visi.encode())'))
            self.eq(b'\xff\xfev\x00i\x00s\x00i\x00', await core.callStorm('$visi=visi return($visi.encode(utf-16))'))

            # Mismatch surrogates from real world data
            surrogate_data = "FOO\ufffd\ufffd\ufffd\udfab\ufffd\ufffdBAR"
            with self.raises(s_exc.StormRuntimeError):
                resp = await core.callStorm('$buf=$s.encode() return ( ($buf, $buf.decode() ) )',
                                                opts={'vars': {'s': surrogate_data}})

            # Encoding/decoding errors are caught
            q = '$valu="valu" $valu.encode("utf16").decode(strict=(true))'
            msgs = await core.stormlist(q)
            errs = [m for m in msgs if m[0] == 'err']
            self.len(1, errs)
            self.eq(errs[0][1][0], 'StormRuntimeError')

            q = '$lib.print($byts.decode())'
            msgs = await core.stormlist(q, opts={'vars': {'byts': b'foo\x80'}})
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('foo', msgs)

            q = '$valu="str.ॐ.valu" $buf=$valu.encode(ascii)'
            msgs = await core.stormlist(q)
            errs = [m for m in msgs if m[0] == 'err']
            self.len(1, errs)
            self.eq(errs[0][1][0], 'StormRuntimeError')

            bobj = s_stormtypes.Bytes(b'beepbeep')
            self.len(8, bobj)

            opts = {'vars': {'chunks': (b'visi', b'kewl')}}
            retn = await core.callStorm('return($lib.axon.upload($chunks))', opts=opts)
            self.eq((8, '9ed8ffd0a11e337e6e461358195ebf8ea2e12a82db44561ae5d9e638f6f922c4'), retn)

            visi = await core.auth.addUser('visi')
            await visi.addRule((False, ('axon', 'has')))

            opts = {'user': visi.iden, 'vars': {'hash': asdfhash_h}}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.has($hash))', opts=opts)

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.size($hash))', opts=opts)

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.hashset($hash))', opts=opts)

            await visi.addRule((False, ('axon', 'upload')))

            opts = {'user': visi.iden, 'vars': {'byts': b'foo'}}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.put($byts))', opts=opts)

            opts = {'user': visi.iden, 'vars': {'chunks': (b'visi', b'kewl')}}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.upload($chunks))', opts=opts)

            # lib.bytes.fromints -> convert an iterable of ints to bytes

            self.eq(b'VVVV', await core.callStorm('return($lib.bytes.fromints(([0x56, 0x56, 0x56, 0x56])))'))

            goodvals = (
                ([], b''),
                ('', b''),
                ([255, 0], b'\xff\x00'),
                ('1234', b'\x01\x02\x03\x04'),
                (['1', '2', '3', '4'], b'\x01\x02\x03\x04'),
                (b'\x01\x02\x03\x04', b'\x01\x02\x03\x04'),
                ({'1': 'one', 2: 'two'}, b'\x01\x02'),
            )
            for tval, expvalu in goodvals:
                opts = {'vars': {'ints': tval}}
                ret = await core.callStorm('return($lib.bytes.fromints($ints))', opts=opts)
                self.eq(expvalu, ret)

            badvals = (
                [1, -1],
                'asdf',
                [1, 256],
                ['1', '256'],
                None,
                [None],
            )

            for badints in badvals:
                opts = {'vars': {'ints': badints}}
                with self.raises(s_exc.BadArg):
                    await core.callStorm('return($lib.bytes.fromints($ints))', opts=opts)

    async def test_storm_lib_base64(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex

            await core.getAxon()

            # urlsafe
            opts = {'vars': {'bytes': b'fooba?'}}
            text = '$valu = $lib.base64.encode($bytes) [ test:str=$valu ]'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'Zm9vYmE_'))

            opts = {'vars': {'bytes': nodes[0].ndef[1]}}
            text = '$lib.axon.put($lib.base64.decode($bytes))'
            nodes = await core.nodes(text, opts)
            key = binascii.unhexlify(hashlib.sha256(base64.urlsafe_b64decode(opts['vars']['bytes'])).hexdigest())
            byts = b''.join([b async for b in (await core.getAxon()).get(key)])
            self.eq(byts, b'fooba?')

            # normal
            opts = {'vars': {'bytes': b'fooba?'}}
            text = '$valu = $lib.base64.encode($bytes, $(0)) [ test:str=$valu ]'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'Zm9vYmE/'))

            opts = {'vars': {'bytes': nodes[0].ndef[1]}}
            text = '$lib.axon.put($lib.base64.decode($bytes, $(0)))'
            nodes = await core.nodes(text, opts)
            key = binascii.unhexlify(hashlib.sha256(base64.urlsafe_b64decode(opts['vars']['bytes'])).hexdigest())
            byts = b''.join([b async for b in (await core.getAxon()).get(key)])
            self.eq(byts, b'fooba?')

            q = 'function f(safe as bool) { return($lib.base64.encode(newp, $safe)) } return($f((false)))'
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.callStorm(q)

            self.false(cm.exception.get('urlsafe'))

            q = 'function f(safe as bool) { return($lib.base64.decode(a, $safe)) } return($f((true)))'
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.callStorm(q)

            self.true(cm.exception.get('urlsafe'))

            # unhappy cases
            opts = {'vars': {'bytes': 'not bytes'}}
            text = '[ test:str=$lib.base64.encode($bytes) ]'
            mesgs = await core.stormlist(text, opts=opts)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'StormRuntimeError')
            self.isin('Error during base64 encoding - a bytes-like object is required', err[1].get('mesg'))

            opts = {'vars': {'bytes': 'foobar'}}
            text = '[test:str=$lib.base64.decode($bytes)]'
            mesgs = await core.stormlist(text, opts=opts)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'StormRuntimeError')
            self.isin('Error during base64 decoding - Incorrect padding', err[1].get('mesg'))

            opts = {'vars': {'bytes': None}}
            text = '[test:str=$lib.base64.decode($bytes)]'
            mesgs = await core.stormlist(text, opts=opts)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'StormRuntimeError')
            emsg = "Error during base64 decoding - argument should be a bytes-like object or ASCII string, not 'NoneType'"
            self.isin(emsg, err[1].get('mesg'))

    async def test_storm_lib_vars(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'testvar': 'test'}}
            text = '$testkey=testvar [ test:str=$lib.vars.$testkey ]'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test'))

            text = '$testkey=testvar [ test:str=$lib.vars.$testkey ]'
            mesgs = await core.stormlist(text)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'BadTypeValu')
            self.isin('no norm for type', err[1].get('mesg'))

            opts = {'vars': {'testkey': 'testvar'}}
            text = '$lib.vars.$testkey = test [ test:str=$lib.vars.testvar ]'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test'))

            opts = {'vars': {'testvar': 'test', 'testkey': 'testvar'}}
            text = '$lib.vars.testvar = $lib.undef [ test:str=$lib.vars.$testkey ]'
            mesgs = await core.stormlist(text, opts=opts)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'BadTypeValu')
            self.isin('no norm for type', err[1].get('mesg'))

            opts = {'vars': {'testvar': 'test', 'testkey': 'testvar'}}
            text = '$lib.vars.testvar = $lib.undef [ test:str=$lib.vars.$testkey ]'
            mesgs = await core.stormlist(text, opts=opts)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.len(1, errs)
            err = errs[0]
            self.eq(err[0], 'BadTypeValu')
            self.isin('no norm for type', err[1].get('mesg'))

            opts = {'vars': {'testvar': 'test', 'testkey': 'testvar'}}
            text = '$lib.print($lib.vars)'
            mesgs = await core.stormlist(text, opts=opts)
            mesgs = [m for m in mesgs if m[0] == 'print']
            self.len(1, mesgs)
            self.stormIsInPrint("{'testvar': 'test', 'testkey': 'testvar', 'lib': Library $lib}", mesgs)

    async def test_storm_lib_utils_type(self):

        async with self.getTestCore() as core:

            # $lib.utils.type() results
            self.eq('undef', await core.callStorm('return ($lib.utils.type($lib.undef))'))
            self.eq('null', await core.callStorm('return ($lib.utils.type((null)))'))
            self.eq('null', await core.callStorm('$foo=({}) return ($lib.utils.type($foo.key))'))
            self.eq('boolean', await core.callStorm('return ($lib.utils.type((true)))'))
            self.eq('boolean', await core.callStorm('return ($lib.utils.type((false)))'))
            self.eq('str', await core.callStorm('return ($lib.utils.type(1))'))
            self.eq('int', await core.callStorm('return ($lib.utils.type( (1) ))'))
            self.eq('bytes', await core.callStorm('return ($lib.utils.type( $foo ))', {'vars': {'foo': b'hehe'}}))
            self.eq('dict', await core.callStorm('return ( $lib.utils.type(({"hehe": "haha"})) )'))
            self.eq('list', await core.callStorm('return ( $lib.utils.type((1, 2)) )'))
            self.eq('list', await core.callStorm('return ( $lib.utils.type(()) )'))
            self.eq('list', await core.callStorm('return ( $lib.utils.type(([])) )'))
            self.eq('list', await core.callStorm('return ( $lib.utils.type(([1, 2])) )'))
            self.eq('set', await core.callStorm('return ( $lib.utils.type($lib.set(hehe, haha)) )'))
            self.eq('number', await core.callStorm('return ($lib.utils.type( $foo ))', {'vars': {'foo': 1.2345}}))
            self.eq('number', await core.callStorm('return ( $lib.utils.type($lib.math.number(42.0)) )'))

            self.eq('function', await core.callStorm('return ( $lib.utils.type($lib.print) )'))
            self.eq('function', await core.callStorm('function foo() {} return ( $lib.utils.type($foo) )'))
            self.eq('function', await core.callStorm('function foo() { emit bar }  return ( $lib.utils.type($foo  ) )'))
            self.eq('generator', await core.callStorm('function foo() { emit bar } return ( $lib.utils.type($foo()) )'))

            self.eq('auth:role', await core.callStorm('return( $lib.utils.type($lib.auth.roles.byname(all)) )'))
            self.eq('auth:user', await core.callStorm('return( $lib.utils.type($lib.auth.users.byname(root)) )'))
            self.eq('auth:user:json', await core.callStorm('return( $lib.utils.type($lib.auth.users.byname(root).json) )'))
            self.eq('auth:user:profile', await core.callStorm('return( $lib.utils.type($lib.auth.users.byname(root).profile) )'))
            self.eq('auth:user:vars', await core.callStorm('return( $lib.utils.type($lib.auth.users.byname(root).vars) )'))
            self.eq('auth:gate',
                    await core.callStorm('return ( $lib.utils.type($lib.auth.gates.get($lib.view.get().iden)) )'))

            self.eq('view', await core.callStorm('return( $lib.utils.type($lib.view.get()) )'))
            self.eq('layer', await core.callStorm('return( $lib.utils.type($lib.layer.get()) )'))

            self.eq('storm:query', await core.callStorm('return( $lib.utils.type( ${test:str} ) )'))

            url = core.getLocalUrl()
            opts = {'vars': {'url': url}}
            self.eq('telepath:proxy', await core.callStorm('return( $lib.utils.type($lib.telepath.open($url)) )', opts))
            self.eq('telepath:proxy:method', await core.callStorm('return( $lib.utils.type($lib.telepath.open($url).getCellInfo) )', opts))
            self.eq('telepath:proxy:genrmethod', await core.callStorm('return( $lib.utils.type($lib.telepath.open($url).storm) )', opts))

            self.eq('node', await core.callStorm('[test:str=foo] return ($lib.utils.type($node))'))
            self.eq('node:props', await core.callStorm('[test:str=foo] return ($lib.utils.type($node.props))'))
            self.eq('node:data', await core.callStorm('[test:str=foo] return ($lib.utils.type($node.data))'))
            self.eq('node:path', await core.callStorm('[test:str=foo] return ($lib.utils.type($path))'))

            # Coverage
            def foo():
                for i in range(1):
                    yield i
            genr = foo()
            self.eq('generator', await s_stormtypes.totype(genr))

            self.eq('NoValu', await s_stormtypes.totype(s_common.novalu, basetypes=True))
            with self.raises(s_exc.NoSuchType) as cm:
                await s_stormtypes.totype(s_common.novalu)

    async def test_feed(self):

        async with self.getTestCore() as core:
            await core.addTagProp('_score', ('int', {}), {})

            data = [
                (('test:str', 'hello'), {
                    'props': {'tick': ('2001', {'t': 'test:time'})},
                    'tags': {'test': ((None, None, None), {})},
                    'nodedata': {'foo': 'bar'},
                    'tagprops': {'rep.foo': {'_score': (10, {})}},
                    'edges': [('refs', ('test:str', 'foobarbaz'))],
                }),
                (('test:str', 'stars'), {'props': {'tick': ('3001', {'t': 'test:time'})},
                                         'tags': {}}),
            ]
            svars = {'data': data}
            opts = {'vars': svars}
            q = '$lib.feed.ingest($data)'
            nodes = await core.nodes(q, opts)
            self.eq(nodes, [])

            nodes = await core.nodes('test:str')
            self.len(3, nodes)
            self.sorteq(
                [k.ndef for k in nodes],
                [
                    ('test:str', 'foobarbaz'),
                    ('test:str', 'hello'),
                    ('test:str', 'stars'),
                ]
            )
            self.len(1, await core.nodes('test:str:tick=3001'))

            nodes = await core.nodes('test:str=hello')
            self.propeq(nodes[0], 'tick', s_time.parse('2001'))
            self.nn(nodes[0].get('#test'))
            self.eq(await nodes[0].getData('foo'), 'bar')
            self.eq(nodes[0].getTagProp('rep.foo', '_score'), 10)
            self.eq(nodes[0].getEdgeCounts(), {'refs': {'test:str': 1}})

            data = [
                (('test:str', 'sup!'), {'props': {'tick': ('2001', {'t': 'test:time'})},
                                        'tags': {'test': ((None, None, None), {})}}),
                (('test:str', 'dawg'), {'props': {'tick': ('3001', {'t': 'test:time'})},
                                        'tags': {}}),
            ]
            svars['data'] = data
            q = '$genr=$lib.feed.genr($data) $lib.print($genr) yield $genr'
            nodes = await core.nodes(q, opts=opts)
            self.len(2, nodes)
            self.eq({'sup!', 'dawg'},
                    {n.ndef[1] for n in nodes})

            # Ingest bad data
            data = [
                (('test:int', 'newp'), {}),
            ]
            svars['data'] = data
            q = '$lib.feed.ingest($data)'
            msgs = await core.stormlist(q, opts)
            self.stormIsInWarn("BadTypeValu", msgs)
            errs = [m for m in msgs if m[0] == 'err']
            self.len(0, errs)

    async def test_feed_perms(self):
        username = 'blackout@vertex.link'

        data = [
            (('test:str', 'hello'), {
                'props': {'tick': ('2001', {'t': 'test:time'})},
                'tags': {'test': ((None, None, None), {})},
                'nodedata': {'foo': 'bar'},
                'tagprops': {'rep.foo': {'_score': (10, {})}},
                'edges': [('refs', ('test:str', 'foobarbaz'))],
            }),
        ]

        async with self.getTestCore() as core:

            # Check 'node' permission optimization

            user = await core.auth.addUser(username)
            view = core.view

            await user.addRule((True, ('node',)), gateiden=view.iden)

            await core.addTagProp('_score', ('int', {}), {})

            opts = {
                'user': user.iden,
                'vars': {'data': data}
            }

            nodes = await core.nodes('yield $lib.feed.genr($data)', opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'hello'))

            nodes = await core.nodes('test:str')
            self.len(2, nodes)
            self.sorteq(
                [k.ndef for k in nodes],
                [('test:str', 'hello'), ('test:str', 'foobarbaz')]
            )

        async with self.getTestCore() as core:

            # Check 'node.*' permission optimization

            user = await core.auth.addUser(username)
            view = core.view

            await user.addRule((True, ('node', 'add')), gateiden=view.iden)
            await user.addRule((True, ('node', 'prop', 'set')), gateiden=view.iden)
            await user.addRule((True, ('node', 'tag', 'add')), gateiden=view.iden)
            await user.addRule((True, ('node', 'data', 'set')), gateiden=view.iden)
            await user.addRule((True, ('node', 'edge', 'add')), gateiden=view.iden)

            await core.addTagProp('_score', ('int', {}), {})

            opts = {
                'user': user.iden,
                'vars': {'data': data}
            }

            nodes = await core.nodes('yield $lib.feed.genr($data)', opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'hello'))

            nodes = await core.nodes('test:str')
            self.len(2, nodes)
            self.sorteq(
                [k.ndef for k in nodes],
                [('test:str', 'hello'), ('test:str', 'foobarbaz')]
            )

        async with self.getTestCore() as core:

            # Check individual permissions

            user = await core.auth.addUser(username)
            view = core.view

            await core.addTagProp('_score', ('int', {}), {})

            opts = {
                'user': user.iden,
                'vars': {'data': data}
            }

            with self.raises(s_exc.AuthDeny) as exc:
                await core.nodes('yield $lib.feed.genr($data)', opts)
            self.eq(exc.exception.get('mesg'),
                f"User '{username}' ({user.iden}) must have permission " +
                f"node.add.test:str on object {view.iden} (view)."
            )

            await user.addRule((True, ('node', 'add')), gateiden=view.iden)

            with self.raises(s_exc.AuthDeny) as exc:
                await core.nodes('yield $lib.feed.genr($data)', opts)
            self.eq(exc.exception.get('mesg'),
                f"User '{username}' ({user.iden}) must have permission " +
                f"node.prop.set.test:str.tick on object {view.iden} (view)."
            )

            await user.addRule((True, ('node', 'prop', 'set')), gateiden=view.iden)

            with self.raises(s_exc.AuthDeny) as exc:
                await core.nodes('yield $lib.feed.genr($data)', opts)
            self.eq(exc.exception.get('mesg'),
                f"User '{username}' ({user.iden}) must have permission " +
                f"node.tag.add.test on object {view.iden} (view)."
            )

            await user.addRule((True, ('node', 'tag', 'add', 'test')), gateiden=view.iden)

            with self.raises(s_exc.AuthDeny) as exc:
                await core.nodes('yield $lib.feed.genr($data)', opts)
            self.eq(exc.exception.get('mesg'),
                f"User '{username}' ({user.iden}) must have permission " +
                f"node.tag.add.rep.foo on object {view.iden} (view)."
            )

            await user.addRule((True, ('node', 'tag', 'add')), gateiden=view.iden)

            with self.raises(s_exc.AuthDeny) as exc:
                await core.nodes('yield $lib.feed.genr($data)', opts)
            self.eq(exc.exception.get('mesg'),
                f"User '{username}' ({user.iden}) must have permission " +
                f"node.data.set.foo on object {view.iden} (view)."
            )

            await user.addRule((True, ('node', 'data', 'set')), gateiden=view.iden)

            with self.raises(s_exc.AuthDeny) as exc:
                await core.nodes('yield $lib.feed.genr($data)', opts)
            self.eq(exc.exception.get('mesg'),
                f"User '{username}' ({user.iden}) must have permission " +
                f"node.edge.add.refs on object {view.iden} (view)."
            )

            await user.addRule((True, ('node', 'edge', 'add')), gateiden=view.iden)

            nodes = await core.nodes('yield $lib.feed.genr($data)', opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'hello'))

            nodes = await core.nodes('test:str')
            self.len(2, nodes)
            self.sorteq(
                [k.ndef for k in nodes],
                [('test:str', 'hello'), ('test:str', 'foobarbaz')]
            )

    async def test_storm_lib_layer(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            mainlayr = core.view.layers[0].iden

            forkview = await core.callStorm('return($lib.view.get().fork().iden)')
            forklayr = await core.callStorm('return($lib.layer.get().iden)', opts={'view': forkview})
            self.eq(forklayr, core.views.get(forkview).layers[0].iden)

            q = '$lib.print($lib.layer.get().iden)'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint(mainlayr, mesgs)

            q = f'$lib.print($lib.layer.get({mainlayr}).iden)'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint(mainlayr, mesgs)

            info = await core.callStorm('return ($lib.layer.get())')
            size = info.get('totalsize')

            self.gt(size, 1)
            self.nn(info.get('created'))
            # Verify we're showing actual disk usage and not just apparent
            self.lt(size, 1000000000)

            # Try to create an invalid layer
            msgs = await core.stormlist('$lib.layer.add(ldef=({"readonly": "False"}))')
            self.stormIsInErr('readonly must be boolean', msgs)

            # Create a new layer
            newlayr = await core.callStorm('return($lib.layer.add().iden)')
            self.isin(newlayr, core.layers)

            # Ensure new layer is set to current model revision
            newrev = await core.layers[newlayr].getModelVers()
            self.eq(s_modelrev.maxvers, newrev)

            # List the layers in the cortex
            q = '''
                for $layer in $lib.layer.list() {
                    $lib.print($layer.iden)
                }
            '''
            idens = []
            mesgs = await core.stormlist(q)
            for mesg in mesgs:
                if mesg[0] == 'print':
                    idens.append(mesg[1]['mesg'])

            self.sorteq(idens, core.layers)

            # Create a new layer with a name
            q = '$lib.print($lib.layer.add(({"name": "foo"})).iden)'
            for mesg in await core.stormlist(q):
                if mesg[0] == 'print':
                    namedlayer = mesg[1]['mesg']

            self.eq(core.layers.get(namedlayer).layrinfo.get('name'), 'foo')

            # Delete a layer
            q = f'$lib.print($lib.layer.del({newlayr}))'
            mesgs = await core.stormlist(q)

            self.notin(newlayr, core.layers)

            # Sad paths

            q = '$lib.layer.get(foo)'
            with self.raises(s_exc.NoSuchIden):
                await core.nodes(q)

            q = '$lib.layer.del(foo)'
            with self.raises(s_exc.NoSuchIden):
                await core.nodes(q)

            q = 'function f(i as str) { return($lib.layer.del($i)) } return($f(foo))'
            with self.raises(s_exc.NoSuchIden):
                await core.callStorm(q)

            q = f'$lib.layer.del({mainlayr})'
            with self.raises(s_exc.LayerInUse):
                await core.nodes(q)

            # Test permissions

            visi = await prox.addUser('visi')
            await prox.setUserPasswd(visi['iden'], 'secret')

            async with core.getLocalProxy(user='visi') as asvisi:

                q = 'layer.get'
                mesgs = await asvisi.storm(q).list()
                self.stormIsInPrint(mainlayr, mesgs)

                q = f'layer.get {mainlayr}'
                mesgs = await asvisi.storm(q).list()
                self.stormIsInPrint(mainlayr, mesgs)

                # a layer/view the user cannot read is hidden the same as a
                # missing one (no info leak), so $lib.layer.get / $lib.view.get
                # raise NoSuchIden / NoSuchView -- they filter the same way the
                # layer.list below does.
                with self.raises(s_exc.NoSuchIden):
                    await asvisi.callStorm('return($lib.layer.get($l))',
                                           opts={'vars': {'l': forklayr}})

                with self.raises(s_exc.NoSuchView):
                    await asvisi.callStorm('return($lib.view.get($v))',
                                           opts={'vars': {'v': forkview}})

                # layer.list only shows layers in a view the user can read.
                # The default layer is in the worldreadable default view so it is
                # visible. The fork layer's view (created by root) is not readable by visi.
                q = 'layer.list'
                mesgs = await asvisi.storm(q).list()
                self.stormIsInPrint(mainlayr, mesgs)
                self.stormNotInPrint(forklayr, mesgs)

                # Add requires 'add' permission
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('$lib.layer.add()')

                await prox.addUserRule(visi['iden'], (True, ('layer', 'add')))

                layers = set(core.layers.keys())
                q = 'layer.add --name "hehe haha"'
                mesgs = await core.stormlist(q)
                visilayr = list(set(core.layers.keys()) - layers)[0]
                self.stormIsInPrint('(name: hehe haha)', mesgs)
                self.isin(visilayr, core.layers)

                # Del requires 'del' permission
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm(f'$lib.layer.del({visilayr})')

                await prox.addUserRule(visi['iden'], (True, ('layer', 'del')))

                q = f'layer.del {visilayr}'
                mesgs = await asvisi.storm(q).list()

                self.notin(visilayr, core.layers)

                # Test add layer opts
                layers = set(core.layers.keys())
                q = 'layer.add --growsize 5000'
                mesgs = await core.stormlist(q)
                growlayr = list(set(core.layers.keys()) - layers)[0]

                layr = core.getLayer(growlayr)
                self.eq(5000, layr.growsize)

                q = '''
                for ($nid, $sode) in $lib.layer.get().getStorNodes() {
                    $lib.fire(layrdiff, sode=$sode)
                }
                '''
                await core.addTagProp('_risk', ('int', {}), {})
                await core.nodes('[ it:dev:str=foo +#test:_risk=50 ]')
                gotn = [mesg[1] async for mesg in asvisi.storm(q) if mesg[0] == 'storm:fire']
                fire = [mesg for mesg in gotn if mesg['data']['sode']['form'] == 'it:dev:str']
                self.len(1, fire)
                self.eq(fire[0]['data']['sode']['tagprops'], {'test': {'_risk': (50, 9, None)}})

                q = '''
                $lib.print($lib.layer.get())
                $lib.fire(layrfire, layr=$lib.layer.get())
                '''
                gotn = [mesg[1] async for mesg in asvisi.storm(q)]
                fire = [mesg for mesg in gotn if mesg.get('type') == 'layrfire']
                self.len(1, fire)
                self.nn(fire[0]['data'].get('layr', None))

            # formcounts for layers are exposed on the View object
            await core.nodes('[(test:guid=(test,) :size=1138) (test:int=8675309)]')
            counts = await core.callStorm('return( $lib.layer.get().getFormCounts() )')
            self.eq(counts.get('test:int'), 2)
            self.eq(counts.get('test:guid'), 1)

    async def test_storm_lib_layer_sodebyform(self):
        async with self.getTestCore() as core:

            await core.nodes('$lib.model.ext.addTagProp(_score, (int, ({})), ({}))')

            view_prop = await core.callStorm('return($lib.view.get().fork().iden)')
            view_tags = await core.callStorm('return($lib.view.get().fork().iden)')
            view_tagp = await core.callStorm('return($lib.view.get().fork().iden)')
            view_n1eg = await core.callStorm('return($lib.view.get().fork().iden)')
            view_n2eg = await core.callStorm('return($lib.view.get().fork().iden)')
            view_data = await core.callStorm('return($lib.view.get().fork().iden)')
            view_noop = await core.callStorm('return($lib.view.get().fork().iden)')

            self.len(1, await core.nodes('[ test:str=foo +#base ]'))
            self.len(1, await core.nodes('test:str=foo [ :hehe=haha ]', opts={'view': view_prop}))
            self.len(1, await core.nodes('test:str=foo [ +#bar ]', opts={'view': view_tags}))
            self.len(1, await core.nodes('test:str=foo [ +#base:_score=10 ]', opts={'view': view_tagp}))
            self.len(1, await core.nodes('test:str=foo [ +(refs)> {[ test:int=2 ]} ]', opts={'view': view_n1eg}))
            self.len(1, await core.nodes('test:str=foo [ <(refs)+ {[ test:int=1 ]} ]', opts={'view': view_n2eg}))
            self.len(1, await core.nodes('test:str=foo $node.data.set(hehe, haha)', opts={'view': view_data}))

            scmd = '''
                $sodes = ([])
                for $sode in $lib.layer.get().getStorNodesByForm($form) {
                    $sodes.append($sode)
                }
                return($sodes)
            '''
            opts = {'vars': {'form': 'test:str'}}

            self.len(1, await core.callStorm(scmd, opts=opts))
            self.len(1, await core.callStorm(scmd, opts={**opts, 'view': view_prop}))
            self.len(1, await core.callStorm(scmd, opts={**opts, 'view': view_tags}))
            self.len(1, await core.callStorm(scmd, opts={**opts, 'view': view_tagp}))
            self.len(1, await core.callStorm(scmd, opts={**opts, 'view': view_n1eg}))
            self.len(1, await core.callStorm(scmd, opts={**opts, 'view': view_n2eg}))
            self.len(1, await core.callStorm(scmd, opts={**opts, 'view': view_data}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_noop}))

            self.len(1, await core.nodes('test:str=foo [ -:hehe ]', opts={'view': view_prop}))
            self.len(1, await core.nodes('test:str=foo [ -#bar ]', opts={'view': view_tags}))
            self.len(1, await core.nodes('test:str=foo [ -#base:_score ]', opts={'view': view_tagp}))
            self.len(1, await core.nodes('test:str=foo [ -(refs)> {[ test:int=2 ]} ]', opts={'view': view_n1eg}))
            self.len(1, await core.nodes('test:str=foo [ <(refs)- {[ test:int=1 ]} ]', opts={'view': view_n2eg}))
            self.len(1, await core.nodes('test:str=foo $node.data.pop(hehe)', opts={'view': view_data}))

            self.len(1, await core.callStorm(scmd, opts=opts))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_prop}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_tags}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_tagp}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_n1eg}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_n2eg}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_data}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_noop}))

            self.len(1, await core.nodes('''
                test:str=foo [
                    :hehe=lol
                    +#baz
                    +#base:_score=11
                    +(refs)> {[ test:int=2 ]}
                    <(refs)+ {[ test:int=1 ]}
                ]
                $node.data.set(haha, lol)
            '''))
            self.len(1, await core.nodes('test:str=foo [ :hehe=lol ]', opts={'view': view_prop}))
            self.len(1, await core.nodes('test:str=foo [ +#baz ]', opts={'view': view_tags}))
            self.len(1, await core.nodes('test:str=foo [ +#base:_score=11 ]', opts={'view': view_tagp}))
            self.len(1, await core.nodes('test:str=foo [ +(refs)> {[ test:int=2 ]} ]', opts={'view': view_n1eg}))
            self.len(1, await core.nodes('test:str=foo [ <(refs)+ {[ test:int=1 ]} ]', opts={'view': view_n2eg}))
            self.len(1, await core.nodes('test:str=foo $node.data.set(haha, lol)', opts={'view': view_data}))

            self.len(1, await core.callStorm(scmd, opts=opts))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_prop}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_tags}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_tagp}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_n1eg}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_n2eg}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_data}))
            self.len(0, await core.callStorm(scmd, opts={**opts, 'view': view_noop}))

            self.len(1, await core.nodes('''
                test:str=foo [
                    -:hehe
                    -#baz
                    -#base:_score -#base
                    -(refs)> { test:int=2 }
                    <(refs)- { test:int=1 }
                ]
                $node.data.pop(haha)
            '''))
            self.len(1, await core.callStorm(scmd, opts=opts))

            await core.nodes('test:str=foo delnode')
            self.len(0, await core.callStorm(scmd, opts=opts))

            # sad

            with self.raises(s_exc.NoSuchForm):
                await core.callStorm(scmd, opts={'vars': {'form': 'newp:newp'}})

            lowuser = await core.auth.addUser('low')
            lowopts = opts | {'user': lowuser.iden, 'view': view_prop}

            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=lowopts)

            await lowuser.addRule((True, ('view', 'read')), gateiden=view_prop)
            await core.callStorm(scmd, opts=lowopts)

    async def test_storm_lib_view(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')

            layr0 = core.getLayer()
            ldef1 = await core.addLayer()

            layrs0 = (layr0.iden, ldef1.get('iden'))
            layrs1 = (ldef1.get('iden'), layr0.iden)

            # fork the default view to test editing the root view layers
            fork00 = await core.callStorm('return($lib.view.get().fork().iden)')
            self.eq(2, await core.callStorm('return($lib.view.get().layers.size())', opts={'view': fork00}))

            await core.nodes('[ test:str=cached ]')
            cached = (await core.nodes('test:str=cached', opts={'view': fork00}))[0]
            self.len(2, await cached.getStorNodes())

            await core.callStorm('$lib.view.get().set(layers, $layers)', opts={'vars': {'layers': layrs0}})

            # the fork drops its cached nodes, so a lift has a sode per new layer
            nodes = await core.nodes('test:str=cached', opts={'view': fork00})
            self.len(3, await nodes[0].getStorNodes())
            ldefs = await core.callStorm('return($lib.view.get().get(layers))')
            self.eq(layrs0, [x.get('iden') for x in ldefs])

            layers = await core.callStorm('return($lib.view.get().layers)', opts={'view': fork00})
            self.eq(layrs0, [layr['iden'] for layr in layers][-2:])
            self.len(3, layers)

            await core.callStorm('$lib.view.get().set(layers, $layers)', opts={'vars': {'layers': layrs1}})
            ldefs = await core.callStorm('return($lib.view.get().get(layers))')
            self.eq(layrs1, [x.get('iden') for x in ldefs])

            with self.raises(s_exc.NoSuchLayer):
                await core.nodes('$lib.view.get().set(layers, $layers)', opts={'vars': {'layers': ('asdf',)}})

            with self.raises(s_exc.AuthDeny):
                opts = {'user': visi.iden, 'vars': {'layers': layrs0}}
                await core.callStorm('$lib.view.get().set(layers, $layers)', opts=opts)

        async with self.getTestCoreAndProxy() as (core, prox):

            derp = await core.auth.addUser('derp')
            root = await core.auth.getUserByName('root')

            await derp.addRule((True, ('view', 'add')))

            await core.addTagProp('_risk', ('int', {'min': 0, 'max': 100}), {'doc': 'risk score'})
            await core.nodes('[test:int=12 +#tag.test +#tag.proptest:_risk=20]')

            # Get the main view
            mainiden = await core.callStorm('return($lib.view.get().iden)')
            altview = await core.callStorm('''
                $layers = ()
                for $layer in $lib.view.get().layers {
                    $layers.append($layer.iden)
                }
                return($lib.view.add($layers).iden)
            ''')

            altlayr = await core.callStorm('return($lib.layer.add().iden)')

            asderp = {'user': derp.iden, 'vars': {'altlayr': altlayr}}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.view.add(($altlayr,)))', opts=asderp)

            # a user who may read the layer still requires view.add
            noview = await core.auth.addUser('noview')
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.view.add(($lib.layer.get().iden,)))', opts={'user': noview.iden})

            asderp = {'user': derp.iden, 'vars': {'altview': altview}}
            # derp cannot read altview, so it is hidden the same as a missing one.
            with self.raises(s_exc.NoSuchView):
                await core.callStorm('return($lib.view.get($altview).fork())', opts=asderp)

            # typed function params are normalized before being raised in the error
            for typename in ('str', 'syn:tag'):
                q = f'function f(i as {typename}) {{ return($lib.view.get($i)) }} return($f($altview))'
                with self.raises(s_exc.NoSuchView) as cm:
                    await core.callStorm(q, opts=asderp)

                self.eq(altview, cm.exception.get('iden'))

            for typename, valu in (('str', 'newp'), ('int', '10'), ('syn:tag', 'foo.bar')):
                q = f'function f(i as {typename}) {{ return($lib.view.get($i)) }} return($f({valu}))'
                with self.raises(s_exc.NoSuchView) as cm:
                    await core.callStorm(q, opts=asderp)

                self.eq(valu, cm.exception.get('iden'))

            # Fork the main view
            q = '''
                $view=$lib.view.get().fork()
                return(($view.iden, $view.layers.index(0).iden))
            '''
            forkiden, forklayr = await core.callStorm(q)

            # Parent is populated on the fork and not the default view
            q = '''$dp=$lib.view.get().parent $fp=$lib.view.get($iden).parent return (($dp, $fp))'''
            self.eq((None, mainiden), await core.callStorm(q, opts={'vars': {'iden': forkiden}}))

            self.isin(forkiden, core.views)
            self.isin(forklayr, core.layers)

            msgs = await core.stormlist(f'$v=$lib.view.get({forkiden}) $lib.print($lib.len($v))')
            self.stormIsInErr('View does not have a length', msgs)

            # Add a view
            ldef = await core.addLayer()
            newlayer = core.getLayer(ldef.get('iden'))

            newiden = await core.callStorm(f'return($lib.view.add(({newlayer.iden},)).iden)')
            self.nn(newiden)

            self.isin(newiden, core.views)

            # List the views in the cortex
            q = '''
                $views = ()
                for $view in $lib.view.list() {
                    $views.append($view.iden)
                }
                return($views)
            '''
            idens = await core.callStorm(q)
            self.sorteq(idens, core.views.keys())

            # Delete the added view
            q = f'$lib.view.del({newiden})'
            await core.nodes(q)

            self.notin(newiden, core.views)

            # Fork the forked view
            q = f'''
                $forkview=$lib.view.get({forkiden}).fork()
                return($forkview.iden)
            '''
            childiden = await core.callStorm(q)
            self.nn(childiden)

            # Merging a view with children re-parents the children to the
            # grandparent automatically.
            forkview = core.views[forkiden]
            await core.callStorm(f'$lib.view.get({forkiden}).merge()')
            self.true(await forkview.waitfini(timeout=5))
            self.notin(forkiden, core.views)
            self.eq(mainiden, core.views[childiden].parent.iden)

            # Can't merge the (re-parented) child view if its new parent's
            # write layer is read only
            core.views[childiden].parent.layers[0].readonly = True
            q = f'$lib.view.get({childiden}).merge()'
            with self.raises(s_exc.ReadOnlyLayer):
                await core.callStorm(q)

            core.views[childiden].parent.layers[0].readonly = False
            childview = core.views[childiden]
            await core.nodes(q)
            self.true(await childview.waitfini(timeout=5))

            # Background merge ends by removing the forked view.
            self.notin(childiden, core.views)

            # Sad paths
            with self.raises(s_exc.NoSuchView):
                await core.nodes('$lib.view.del(foo)')

            with self.raises(s_exc.NoSuchView):
                await core.nodes('$lib.view.get(foo)')

            with self.raises(s_exc.NoSuchView) as cm:
                await core.callStorm('function f(i as str) { return($lib.view.get($i)) } return($f(newp))')

            self.eq('newp', cm.exception.get('iden'))

            with self.raises(s_exc.NoSuchView) as cm:
                await core.callStorm('function f(i as int) { return($lib.view.get($i)) } return($f(10))')

            self.eq('10', cm.exception.get('iden'))

            with self.raises(s_exc.NoSuchView) as cm:
                await core.callStorm('function f(i as syn:tag) { return($lib.view.get($i)) } return($f(foo.bar))')

            self.eq('foo.bar', cm.exception.get('iden'))

            with self.raises(s_exc.NoSuchView):
                await core.callStorm('function f(i as str) { return($lib.view.del($i)) } return($f(newp))')

            with self.raises(s_exc.CantMergeView):
                await core.nodes('$lib.view.get().merge()')

            with self.raises(s_exc.NoSuchLayer):
                await core.nodes(f'view.add --layers {s_common.guid()}')

            with self.raises(s_exc.SynErr):
                await core.nodes('$lib.view.del($lib.view.get().iden)')

            with self.raises(s_exc.SchemaViolation):
                await core.nodes('$lib.view.add(([]))')

            q = '$iden = $lib.layer.get().iden $lib.view.add(([$iden, $iden]))'
            with self.raises(s_exc.SchemaViolation):
                await core.nodes(q)

            # Check helper commands
            # Get the main view
            mesgs = await core.stormlist('view.get')
            self.stormIsInPrint(mainiden, mesgs)

            await core.stormlist('$lib.view.get().set(name, "test view")')
            await core.stormlist('$lib.view.get().set(desc, "test view desc")')

            await core.stormlist('$lib.layer.get().set(name, "test layer")')
            await core.stormlist('$lib.layer.get().set(desc, "test layer desc")')

            self.eq(await core.callStorm('return( $lib.view.get().get(name))'), 'test view')
            self.eq(await core.callStorm('return( $lib.view.get().get(desc))'), 'test view desc')

            self.eq(await core.callStorm('return( $lib.layer.get().get(name))'), 'test layer')
            self.eq(await core.callStorm('return( $lib.layer.get().get(desc))'), 'test layer desc')

            await core.stormlist('$lib.view.get().set(name, (null))')
            vdef = await core.callStorm('return($lib.view.get())')
            self.notin('name', vdef)
            await core.stormlist('$lib.view.get().set(name, "test view")')
            await core.stormlist('$lib.view.get().set(name, $lib.undef)')
            vdef = await core.callStorm('return($lib.view.get())')
            self.notin('name', vdef)
            self.nn(vdef.get('created'))

            await core.stormlist('$lib.layer.get().set(name, (null))')
            ldef = await core.callStorm('return($lib.layer.get())')
            self.notin('name', ldef)
            await core.stormlist('$lib.layer.get().set(name, "test layer")')
            await core.stormlist('$lib.layer.get().set(name, $lib.undef)')
            ldef = await core.callStorm('return($lib.layer.get())')
            self.notin('name', ldef)

            with self.raises(s_exc.BadOptValu):
                await core.nodes('$lib.view.get().set(hehe, haha)')

            with self.raises(s_exc.BadOptValu):
                await core.nodes('$lib.layer.get().set(hehe, haha)')

            async with core.getLocalProxy() as prox:
                self.eq(core.view.iden, await prox.callStorm('return ($lib.view.get().get(iden))'))
                q = 'return ($lib.view.get().layers.index(0).get(iden))'
                self.eq(core.view.layers[0].iden, await prox.callStorm(q))

            q = f'view.get {mainiden}'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint(mainiden, mesgs)
            self.stormIsInPrint('readonly: False', mesgs)
            self.stormIsInPrint(core.view.layers[0].iden, mesgs)

            # Fork the main view
            views = set(core.views.keys())
            q = f'view.fork {mainiden} --name lulz'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('(name: lulz)', mesgs)
            helperfork = list(set(core.views.keys()) - views)[0]
            self.isin(helperfork, core.views)

            # Add a view
            ldef = await core.addLayer()
            newlayer2 = core.getLayer(ldef.get('iden'))

            views = set(core.views.keys())

            q = f'view.add --name "foo bar" --layers {newlayer.iden} {newlayer2.iden}'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('(name: foo bar)', mesgs)

            helperadd = list(set(core.views.keys()) - views)[0]

            # List the views in the cortex
            q = 'view.list'
            mesgs = await core.stormlist(q)

            self.stormIsInPrint(f'Creator: {root.iden}', mesgs)
            self.stormIsInPrint('readonly: False', mesgs)

            for viden, v in core.views.items():
                self.stormIsInPrint(viden, mesgs)
                for layer in v.layers:
                    self.stormIsInPrint(layer.iden, mesgs)

            # Delete the added view
            q = f'view.del {helperadd}'
            await core.nodes(q)

            self.notin(helperadd, core.views)

            # Merge the forked view (background; auto-removes the fork)
            helperview = core.views[helperfork]
            q = f'view.merge {helperfork}'
            await core.nodes(q)
            self.true(await helperview.waitfini(timeout=5))

            self.notin(helperfork, core.views)

            # Test permissions

            visi = await prox.addUser('visi', passwd='secret')

            async with core.getLocalProxy(user='visi') as asvisi:

                await asvisi.storm('$lib.view.list()').list()
                await asvisi.storm('$lib.view.get()').list()

                # Add and Fork require 'add' permission
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm(f'$lib.view.add(({newlayer.iden},))')
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm(f'$lib.view.get({mainiden}).fork()')

                await prox.addUserRule(visi['iden'], (True, ('view', 'add')))
                await prox.addUserRule(visi['iden'], (True, ('view', 'fork')), gateiden=mainiden)
                # the layer is not in any view visi can read, so grant gate admin on it
                # (a legitimate read path) to allow folding it into a new view.
                visiuser = await core.auth.reqUser(visi['iden'])
                await visiuser.setAdmin(True, gateiden=newlayer.iden)

                q = f'''
                    $newview=$lib.view.add(({newlayer.iden},))
                    return($newview.iden)
                '''
                addiden = await asvisi.callStorm(q)
                self.isin(addiden, core.views)

                forkediden = await asvisi.callStorm(f'return($lib.view.get({mainiden}).fork().iden)')

                self.isin(forkediden, core.views)

                # Owner can 'get' the forked view
                q = f'$lib.view.get({forkediden})'
                vals = await asvisi.storm(q).list()
                self.len(2, vals)

                # Del and Merge require 'del' permission unless performed by the owner
                # Delete a view the user owns

                q = f'$lib.view.del({addiden})'
                await asvisi.storm(q).list()

                self.notin(addiden, core.views)

                forkview = core.getView(forkediden)
                await alist(forkview.eval('[test:int=34 +#tag.test +#tag.proptest:_risk=40]'))
                await alist(forkview.eval('test:int=12 [-#tag.proptest:_risk]'))
                await alist(forkview.eval('test:int=12 | delnode'))

                # Make a bunch of nodes so we chunk the permission check
                for i in range(1000):
                    opts = {'vars': {'val': i + 1000}}
                    await self.agenlen(1, forkview.eval('[test:int=$val]', opts=opts))

                # Merge the view forked by the user
                # Will need perms for all the ops required to merge

                q = f'$lib.view.get({forkediden}).merge()'
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm(q)

                await prox.addUserRule(visi['iden'], (True, ('node', 'add',)))
                await prox.addUserRule(visi['iden'], (True, ('node', 'del',)))
                await prox.addUserRule(visi['iden'], (True, ('node', 'prop', 'set',)))
                await prox.addUserRule(visi['iden'], (True, ('node', 'prop', 'del',)))
                await prox.addUserRule(visi['iden'], (True, ('node', 'tag', 'add',)))
                await prox.addUserRule(visi['iden'], (True, ('node', 'tag', 'del',)))

                # The merge runs in the background and ends by removing the
                # forked view and its top layer via delView + delLayer.
                forkview = core.views[forkediden]
                await asvisi.callStorm(f'$lib.view.get({forkediden}).merge()')
                self.true(await forkview.waitfini(timeout=5))

                self.notin(forkediden, core.views)

                # Make some views not owned by the user
                views = set(core.views.keys())
                q = f'view.add --layers {newlayer.iden}'
                mesgs = await core.stormlist(q)
                self.stormIsInPrint('(name: unnamed)', mesgs)
                rootadd = list(set(core.views.keys()) - views)[0]
                self.isin(rootadd, core.views)

                q = f'view.set {rootadd} name "lol lol"'
                mesgs = await core.stormlist(q)
                self.stormIsInPrint('(name: lol lol)', mesgs)

                q = f'view.fork {mainiden}'
                mesgs = await core.stormlist(q)
                for mesg in mesgs:
                    if mesg[0] == 'print':
                        rootfork = mesg[1]['mesg'].split(' ')[-1]
                self.isin(rootfork, core.views)

                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm(f'$lib.view.del({rootadd})')

                await prox.addUserRule(visi['iden'], (True, ('view', 'del')))

                # Delete a view not owned by the user
                q = f'$lib.view.del({rootadd})'
                await asvisi.storm(q).list()

                self.notin(rootadd, core.views)

                # Merge a view not owned by the user
                rootforkview = core.views[rootfork]
                q = f'view.merge {rootfork}'
                await core.nodes(q)
                self.true(await rootforkview.waitfini(timeout=5))

                self.notin(rootfork, core.views)

                # Test getting the view's triggers
                tdef = await core.view.addTrigger({
                    'cond': 'node:add',
                    'form': 'test:str',
                    'storm': '[ test:int=1 ]',
                })

                triggers = await core.callStorm('return($lib.view.get().triggers)')
                self.len(1, triggers)
                self.eq(triggers[0]['iden'], tdef['iden'])

            # Test formcounts
            nodes = await core.nodes('[(test:guid=(test,) :size=1138) (test:int=8675309)]')
            counts = await core.callStorm('return( $lib.view.get().getFormCounts() )')
            self.eq(counts.get('test:int'), 1002)
            self.eq(counts.get('test:guid'), 1)

            opts = {'vars': {'props': {'asn': 'asdf'}}}
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('yield $lib.view.get().addNode(inet:ip, 1.2.3.4, props=$props)', opts=opts)
            self.len(0, await core.nodes('inet:ip=1.2.3.4'))
            opts = {'vars': {'props': {'asn': '1234'}}}
            nodes = await core.nodes('yield $lib.view.get().addNode(inet:ip, 1.2.3.4, props=$props)', opts=opts)
            self.propeq(nodes[0], 'asn', 1234)

        # view.addNode() behavior
        async with self.getTestCore() as core:

            fork = await core.callStorm('return($lib.view.get().fork().iden)')
            visi = await core.auth.addUser('visi')

            opts = {'user': visi.iden, 'vars': {'fork': fork}}
            # without view.read the fork is hidden the same as a missing view.
            msgs = await core.stormlist('$lib.view.get($fork).addNode(inet:fqdn, vertex.link)', opts=opts)
            self.stormIsInErr('No view with iden', msgs)

            await visi.addRule((True, ('view', 'read')), gateiden=fork)

            opts = {'user': visi.iden, 'vars': {'fork': fork}}
            msgs = await core.stormlist('$lib.view.get($fork).addNode(inet:fqdn, vertex.link)', opts=opts)
            self.stormIsInErr('must have permission node.add.inet:fqdn', msgs)

            layr = core.getView(fork).layers[0].iden
            await visi.addRule((True, ('node', 'add', 'inet:fqdn')), gateiden=layr)

            opts = {'user': visi.iden, 'vars': {'fork': fork}}
            msgs = await core.stormlist('$lib.view.get($fork).addNode(inet:fqdn, vertex.link, props=({"issuffix": true}))', opts=opts)
            self.stormIsInErr('must have permission node.prop.set.inet:fqdn.issuffix', msgs)

            # return none since the node is made in a different view
            await visi.addRule((True, ('node', 'prop', 'set', 'inet:fqdn', 'issuffix')), gateiden=layr)
            query = '$n=$lib.view.get($fork).addNode(inet:fqdn, vertex.link, props=({"issuffix": true})) ' \
                    'return ( $n )'
            node = await core.callStorm(query, opts=opts)
            self.none(node)

            # return the node from the current view
            opts = {'user': visi.iden, 'view': fork}
            query = '$n=$lib.view.get().addNode(inet:fqdn, vertex.link, props=({"issuffix": true})) ' \
                    'return ( $n )'
            node = await core.callStorm(query, opts=opts)
            self.eq(node, 'vertex.link')  # prim version of the storm:node

            self.len(0, await core.nodes('inet:fqdn=vertex.link'))
            self.len(1, await core.nodes('inet:fqdn=vertex.link +:issuffix=1', opts={'view': fork}))

            # retun the node edits for an updated node in the current view
            guid = 'c7e4640767de30a5ac4ff192a9d56dfa'
            opts = {'user': visi.iden, 'view': fork, 'vars': {'fork': fork, 'guid': guid}}
            await visi.addRule((True, ('node', 'add', 'doc:report')), gateiden=layr)
            msgs = await core.stormlist('$lib.view.get($fork).addNode(doc:report, $guid)', opts=opts)
            edits = [ne for ne in msgs if ne[0] == 'edits']
            self.len(1, edits)
            opts['vars']['props'] = {
                'desc': 'bizbaz',
                'title': 'foobar',
            }
            await visi.addRule((True, ('node', 'prop', 'set', 'doc:report', 'desc')), gateiden=layr)
            await visi.addRule((True, ('node', 'prop', 'set', 'doc:report', 'title')), gateiden=layr)
            msgs = await core.stormlist('$lib.view.get($fork).addNode(doc:report, $guid, $props)', opts=opts)
            edits = [ne for ne in msgs if ne[0] == 'edits']
            self.len(1, edits)
            self.len(2, edits[0][1]['edits'][0][2])

            # don't get any node edits for a different view
            opts = {'user': visi.iden, 'vars': {'fork': fork}}
            msgs = await core.stormlist('$lib.view.get($fork).addNode(doc:report, *)', opts=opts)
            edits = [ne for ne in msgs if ne[0] == 'edits']
            self.len(0, edits)

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')

            # Add a layer
            ldef = await core.addLayer()
            layer = core.getLayer(ldef.get('iden'))

            # Add a view via stormlib. It is never worldreadable; the all role is
            # granted read separately.
            iden = await core.callStorm(f'return($lib.view.add(({layer.iden},)).iden)')
            self.nn(iden)
            self.false(visi.allowed(('view', 'read'), gateiden=iden))

            # $lib.view.add() no longer takes a worldreadable argument
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm(f'return($lib.view.add(({layer.iden},), worldreadable=(true)).iden)')

            await core.callStorm('''
                $role = $lib.auth.roles.byname(all)
                $role.addRule(((true), ('view', 'read')), gateiden=$iden)
            ''', opts={'vars': {'iden': iden}})
            self.true(visi.allowed(('view', 'read'), gateiden=iden))

            # Add a view via storm cmd, worldreadable=False (default)
            msgs = await core.stormlist(f'view.add --name view1 --layers {layer.iden}')
            self.stormIsInPrint('View added.', msgs)

            views = core.listViews()
            views = {view.info.get('name'): view.iden for view in views}

            iden = views.get('view1')
            self.nn(iden)
            self.false(visi.allowed(('view', 'read'), gateiden=iden))

            # Add a view via storm cmd, worldreadable=True
            msgs = await core.stormlist(f'view.add --name view1 --worldreadable (true) --layers {layer.iden}')
            self.stormIsInPrint('View added.', msgs)

            views = core.listViews()
            views = {view.info.get('name'): view.iden for view in views}

            iden = views.get('view1')
            self.nn(iden)
            self.true(visi.allowed(('view', 'read'), gateiden=iden))

            # view.add --worldreadable grants the all role read on the new view
            # rather than going through a view def key, but it needs no permission
            # beyond view.add: the creator is admin on the gate they just made.
            newb = await core.auth.addUser('newb')
            await newb.addRule((True, ('view', 'add')))
            self.false(newb.isAdmin())
            self.false(newb.allowed(('auth', 'role', 'set', 'rules')))

            deflayr = core.getView().layers[0].iden
            msgs = await core.stormlist(f'view.add --name wrview --worldreadable (true) --layers {deflayr}',
                                        opts={'user': newb.iden})
            self.stormHasNoWarnErr(msgs)

            views = {view.info.get('name'): view.iden for view in core.listViews()}
            wriden = views.get('wrview')
            self.nn(wriden)
            self.true(visi.allowed(('view', 'read'), gateiden=wriden))

            await visi.addRule((True, ('view', 'fork')))

            msgs = await core.stormlist('$lib.view.get().fork()', opts={'user': visi.iden})
            self.stormHasNoWarnErr(msgs)

            await visi.addRule((False, ('view', 'fork')), gateiden=core.view.iden)
            msgs = await core.stormlist('$lib.view.get().fork()', opts={'user': visi.iden})
            self.stormIsInErr('must have permission view.fork', msgs)

    async def test_storm_view_deporder(self):

        async with self.getTestCore() as core:
            view1 = await core.view.fork()
            view2 = await core.view.fork()
            layr1 = await core.addLayer()
            layr2 = await core.addLayer()
            view3 = await core.addView({'layers': (layr1['iden'], layr2['iden'])})
            expect = (
                core.view.iden,
                view3['iden'],
                view1['iden'],
                view2['iden'],
            )
            self.eq(expect, await core.callStorm('''
                $views = ()
                for $view in $lib.view.list(deporder=(true)) {
                    $views.append($view.iden)
                }
                return($views)
            '''))

    async def test_storm_lib_trigger(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            q = 'trigger.list'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('No triggers found', mesgs)

            q = 'trigger.add node:add --form test:str {[ test:int=1 ]} --name trigger_test_str'
            mesgs = await core.stormlist(q)

            await core.nodes('[ test:str=foo ]')
            self.len(1, await core.nodes('test:int'))

            await core.nodes('trigger.add tag:add --form test:str --tag footag.* {[ +#count test:str=$auto.opts.tag ]}')

            await core.nodes('[ test:str=bar +#footag.bar ]')
            await core.nodes('[ test:str=bar +#footag.bar ]')
            self.len(1, await core.nodes('#count'))
            self.len(1, await core.nodes('test:str=footag.bar'))

            await core.nodes('trigger.add prop:set --disabled --prop test:type10:intprop {[ test:int=6 ]}')

            q = 'trigger.list'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('user', mesgs)
            self.stormIsInPrint('node:add', mesgs)
            self.stormIsInPrint('root', mesgs)

            rootiden = await core.auth.getUserIdenByName('root')

            trigs = await core.callStorm('return($lib.trigger.list())')
            for trig in trigs:
                self.eq(trig.get('user'), rootiden)

            orgbuid = trigs[0].get('iden')
            mesgs = await core.stormlist(f'trigger.mod {orgbuid} --name trigger_test_str')
            self.stormHasNoErr(mesgs)

            goodbuid = trigs[1].get('iden')[:6]
            goodbuid2 = trigs[2].get('iden')[:6]

            # Trigger is created disabled, so no nodes yet
            self.len(0, await core.nodes('test:int=6'))

            await core.nodes(f'trigger.mod {goodbuid2} --enabled (true)')

            # Trigger is enabled, so it should fire
            await core.nodes('[ test:type10=1 :intprop=25 ]')
            self.len(1, await core.nodes('test:int=6'))

            mesgs = await core.stormlist(f'trigger.del {goodbuid}')
            self.stormIsInPrint(f'Deleted trigger: {goodbuid}', mesgs)

            q = 'trigger.del deadbeef12341234'
            with self.raises(s_exc.BadArg):
                await core.nodes(q)

            q = 'trigger.mod deadbeef12341234 --enabled (true)'
            with self.raises(s_exc.BadArg):
                await core.nodes(q)

            q = 'trigger.mod deadbeef12341234 --enabled (false)'
            with self.raises(s_exc.BadArg):
                await core.nodes(q)

            mesgs = await core.stormlist(f'trigger.mod {goodbuid2} --enabled (false)')
            self.stormIsInPrint('Modified trigger', mesgs)

            mesgs = await core.stormlist(f'trigger.mod {goodbuid2} --enabled (true)')
            self.stormIsInPrint('Modified trigger', mesgs)

            mesgs = await core.stormlist(f'trigger.mod {goodbuid2} --storm {{[ test:str=different ]}}')
            self.stormIsInPrint('Modified trigger', mesgs)

            q = 'trigger.mod deadbeef12341234 --storm {#foo}'
            with self.raises(s_exc.BadArg):
                await core.nodes(q)

            await core.nodes('trigger.add tag:add --tag another {[ +#count2 ]}')

            # Syntax mistakes
            mesgs = await core.stormlist('trigger.mod "" --storm {#foo}')
            self.stormIsInErr('matches more than one', mesgs)

            mesgs = await core.stormlist('trigger.add tag:add --prop another:thing {[ +#count2 ]}')
            self.stormIsInErr("data must contain ['tag'] properties", mesgs)

            mesgs = await core.stormlist('trigger.add tag:add --tag hehe.haha --prop another {[ +#count2 ]}')
            self.stormIsInErr("data.prop must match pattern", mesgs)

            mesgs = await core.stormlist('trigger.add tug:udd --prop another:newp {[ +#count2 ]}')
            self.stormIsInErr('data.cond must be one of', mesgs)

            mesgs = await core.stormlist('trigger.add node:add --form test:str --tag foo {test:str}')
            self.stormIsInErr('tag must not be present for node:add or node:del', mesgs)

            mesgs = await core.stormlist('trigger.add prop:set --tag foo {test:str}')
            self.stormIsInErr("data must contain ['prop']", mesgs)

            q = 'trigger.add prop:set --prop test:type10:intprop --tag foo {test:str}'
            mesgs = await core.stormlist(q)
            self.stormIsInErr('form and tag must not be present for prop:set', mesgs)

            mesgs = await core.stormlist('trigger.add node:add --tag tag1 {test:str}')
            self.stormIsInErr("data must contain ['form']", mesgs)

            # Bad storm syntax
            mesgs = await core.stormlist('trigger.add node:add --form test:str {[ | | test:int=1 ] }')
            self.stormIsInErr("Unexpected token '|' at line 1, column 41", mesgs)

            # (Regression) Just a command as the storm query
            q = 'trigger.add node:add --form test:str {[ test:int=99 ] | spin }'
            mesgs = await core.stormlist(q)
            await core.nodes('[ test:str=foo4 ]')
            self.len(1, await core.nodes('test:int=99'))

            for mesg in mesgs:
                if mesg[0] != 'print':
                    continue
                match = re.match(r'Added trigger: ([0-9a-f]+)', mesg[1]['mesg'])
                if match:
                    trigiden = match.groups()[0]
                    break
            else:
                raise Exception("Didn't find 'Added trigger' mesg")

            # Trigger toprim
            q = f'return ($lib.trigger.get({trigiden}))'
            trigdef = await core.callStorm(q)
            self.notin('disabled', trigdef)
            self.true(trigdef.get('enabled'))
            self.nn(trigdef.get('user'))
            self.nn(trigdef.get('view'))
            self.nn(trigdef.get('created'))
            self.eq(trigdef.get('storm'), '[ test:int=99 ] | spin')
            self.eq(trigdef.get('cond'), 'node:add')
            self.eq(trigdef.get('form'), 'test:str')
            self.eq(trigdef.get('iden'), trigiden)
            self.eq(trigdef.get('startcount'), 1)
            self.eq(trigdef.get('errcount'), 0)
            self.eq(trigdef.get('lasterrs'), ())

            mesgs = await core.stormlist(f'trigger.mod {trigiden} --storm {{$lib.newp}}')
            self.stormIsInPrint('Modified trigger', mesgs)

            await core.nodes('[ test:str=foo5 ]')

            q = f'return ($lib.trigger.get({trigiden}))'
            trigdef = await core.callStorm(q)
            self.eq(trigdef.get('startcount'), 2)
            self.eq(trigdef.get('errcount'), 1)
            lasterrs = trigdef.get('lasterrs', [])
            self.len(1, lasterrs)
            self.isin('NoSuchName', lasterrs[0])

            # Move a trigger to a different view
            q = '''
                $tdef = ({
                    "condition": 'node:add',
                    "form": 'test:str',
                    "storm": '{[ +#tagged ]}',
                    "doc": 'some trigger'
                })
                $trig = $lib.trigger.add($tdef)
                return($trig)
            '''
            tdef = await core.callStorm(q)
            self.eq(tdef.get('doc'), 'some trigger')
            trig = tdef.get('iden')
            q = '''$t = $lib.trigger.get($trig) $t.doc = "awesome trigger" return ( $t )'''
            tdef = await core.callStorm(q, opts={'vars': {'trig': trig}})
            self.eq(tdef.get('doc'), 'awesome trigger')

            with self.raises(s_exc.BadArg):
                q = '$t = $lib.trigger.get($trig) $t.created = "woot" return ( $t )'
                await core.callStorm(q, opts={'vars': {'trig': trig}})

            with self.raises(s_exc.BadArg):
                q = '$t = $lib.trigger.get($trig) $t.foo = "bar"'
                await core.callStorm(q, opts={'vars': {'trig': trig}})

            nodes = await core.nodes('[ test:str=test1 ]')
            self.nn(nodes[0].get('#tagged'))

            mainview = await core.callStorm('return($lib.view.get().iden)')
            forkview = await core.callStorm('return($lib.view.get().fork().iden)')

            forkopts = {'view': forkview}
            await core.nodes('trigger.add tag:add --view $view --tag neato.* {[ +#awesome ]}', opts={'vars': forkopts})
            mesgs = await core.stormlist('trigger.list', opts=forkopts)
            self.stormNotInPrint(mainview[:8], mesgs)
            self.stormIsInPrint(forkview[:8], mesgs)

            trigs = await core.callStorm('return($lib.trigger.list())', opts=forkopts)
            othr = trigs[0].get('iden')

            # move a trigger with the Storm command
            mesgs = await core.stormlist(f'trigger.mod {othr} --view {mainview}')
            self.stormIsInPrint('Modified trigger', mesgs)

            mesgs = await core.stormlist('trigger.list', opts=forkopts)
            self.stormIsInPrint('No triggers found', mesgs)
            self.stormNotInPrint(othr, mesgs)

            mesgs = await core.stormlist('trigger.list')
            self.stormIsInPrint(othr, mesgs)
            self.stormNotInPrint('No triggers found', mesgs)

            mesgs = await core.stormlist(f'trigger.mod {othr} --view {forkview} --name "foobar"')
            self.stormIsInPrint('Modified trigger', mesgs)

            trigs = await core.callStorm('return($lib.trigger.list())', opts=forkopts)
            self.eq(trigs[0].get('name'), 'foobar')

            # fetch a trigger from another view
            self.nn(await core.callStorm(f'return($lib.trigger.get({othr}))'))

            # mess with things to make a bad trigger and make sure move doesn't delete it
            core.views[forkview].triggers.triggers[othr].tdef.pop('storm')
            mesgs = await core.stormlist(f'$lib.trigger.get({othr}).view = {mainview}')
            self.stormIsInErr('Cannot move invalid trigger', mesgs)

            mesgs = await core.stormlist('trigger.list')
            self.stormNotInPrint(othr, mesgs)
            mesgs = await core.stormlist('trigger.list', opts=forkopts)
            self.stormIsInPrint(othr, mesgs)
            mesgs = await core.stormlist('trigger.list --all')
            self.stormIsInPrint(othr, mesgs)

            core.views[forkview].triggers.triggers[othr].tdef['storm'] = '[ +#naughty.trigger'
            mesgs = await core.stormlist(f'$lib.trigger.get({othr}).view = {mainview}')
            self.stormIsInErr('Cannot move invalid trigger', mesgs)

            mesgs = await core.stormlist('trigger.list')
            self.stormNotInPrint(othr, mesgs)
            mesgs = await core.stormlist('trigger.list', opts=forkopts)
            self.stormIsInPrint(othr, mesgs)
            mesgs = await core.stormlist('trigger.list --all')
            self.stormIsInPrint(othr, mesgs)

            # fix that trigger in another view
            await core.stormlist(f'trigger.mod {othr} --storm {{ [ +#neato.trigger ] }}')
            othrtrig = await core.callStorm(f'return($lib.trigger.get({othr}))')
            self.eq('[ +#neato.trigger ]', othrtrig['storm'])

            # now we can move it while being in a different view
            await core.nodes(f'$lib.trigger.get({othr}).view = {mainview}')
            # but still retrieve it from the other view
            self.nn(await core.callStorm(f'return($lib.trigger.get({othr}))', opts=forkopts))

            await core.nodes(f'$lib.trigger.get({trig}).view = {forkview}')

            nodes = await core.nodes('[ test:str=test2 ]')
            self.none(nodes[0].get('#tagged'))

            nodes = await core.nodes('[ test:str=test3 ]', opts=forkopts)
            self.nn(nodes[0].get('#tagged'))

            await core.nodes(f'$lib.trigger.get({trig}).view = {mainview}', opts=forkopts)
            nodes = await core.nodes('[ test:str=test4 ]')
            self.nn(nodes[0].get('#tagged'))

            with self.raises(s_exc.NoSuchView):
                await core.nodes(f'$lib.trigger.get({trig}).view = newp')

            q = '''
                $tdef = ({
                    "condition": 'node:add',
                    "form": 'test:str',
                    "storm": '{[ +#tagged ]}',
                    "iden": $trig
                })
                $trig = $lib.trigger.add($tdef)
                return($trig.iden)
            '''
            with self.raises(s_exc.DupIden):
                await core.callStorm(q, opts={'view': forkview, 'vars': {'trig': trig}})

            # toggle trigger in other view
            mesgs = await core.stormlist(f'trigger.mod {othr} --enabled (false)')
            self.stormIsInPrint(f'Modified trigger: {othr}', mesgs)

            mesgs = await core.stormlist(f'trigger.mod {othr} --enabled (true)')
            self.stormIsInPrint(f'Modified trigger: {othr}', mesgs)

            mesgs = await core.stormlist(f'trigger.mod {othr} --storm {{ [ +#burrito ] }}')
            self.stormIsInPrint(f'Modified trigger: {othr}', mesgs)

            await core.stormlist(f'trigger.del {othr}')
            with self.raises(s_exc.NoSuchIden):
                await core.callStorm(f'return($lib.trigger.get({othr}))')

            q = 'function f(i as str) { return($lib.trigger.get($i)) } return($f($iden))'
            with self.raises(s_exc.NoSuchIden) as cm:
                await core.callStorm(q, opts={'vars': {'iden': othr}})

            self.eq(othr, cm.exception.get('iden'))

            q = 'function f(i as str) { return($lib.trigger.del($i)) } return($f(newp))'
            with self.raises(s_exc.BadArg) as cm:
                await core.callStorm(q)

            self.eq('newp', cm.exception.get('iden'))

            # Test manipulating triggers as another user
            bond = await core.auth.addUser('bond')

            async with core.getLocalProxy(user='bond') as asbond:

                q = 'trigger.list'
                mesgs = await asbond.storm(q).list()
                self.stormIsInPrint('No triggers found', mesgs)

                q = f'trigger.mod {goodbuid2} --storm {{[ test:str=yep ]}}'
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('iden does not match any', mesgs)

                q = f'trigger.mod {goodbuid2} --enabled (false)'
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('iden does not match any', mesgs)

                q = f'trigger.mod {goodbuid2} --enabled (true)'
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('iden does not match any', mesgs)

                q = f'trigger.del {goodbuid2}'
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('iden does not match any', mesgs)

                q = 'trigger.add node:add --form test:str {[ test:int=1 ]}'
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('must have permission trigger.add', mesgs)

                # Give explicit perm

                await prox.addUserRule(bond.iden, (True, ('trigger', 'add')))
                mesgs = await asbond.storm(q).list()

                q = 'trigger.list'
                mesgs = await asbond.storm(q).list()
                self.stormIsInPrint('bond', mesgs)

                await prox.addUserRule(bond.iden, (True, ('trigger', 'get')))

                mesgs = await asbond.storm('trigger.list').list()
                self.stormIsInPrint('user', mesgs)
                self.stormIsInPrint('root', mesgs)

                await prox.addUserRule(bond.iden, (True, ('trigger', 'set')))

                mesgs = await asbond.storm(f'trigger.mod {goodbuid2} --storm {{[ test:str=yep ]}}').list()
                self.stormIsInPrint('Modified trigger', mesgs)

                mesgs = await asbond.storm(f'trigger.mod {goodbuid2} --enabled (false)').list()
                self.stormIsInPrint('Modified trigger', mesgs)

                mesgs = await asbond.storm(f'trigger.mod {goodbuid2} --enabled (true)').list()
                self.stormIsInPrint('Modified trigger', mesgs)

                await prox.addUserRule(bond.iden, (True, ('trigger', 'del')))

                mesgs = await asbond.storm(f'trigger.mod {goodbuid2} --user {rootiden}').list()
                self.stormIsInPrint('Modified trigger', mesgs)

                mesgs = await asbond.storm(f'trigger.del {goodbuid2}').list()
                self.stormIsInPrint('Deleted trigger', mesgs)

                # Move trigger perms

                await prox.delUserRule(bond.iden, (True, ('trigger', 'add')))
                await prox.delUserRule(bond.iden, (True, ('trigger', 'del')))

                q = f'$lib.trigger.get({trig}).view = {forkview}'
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('must have permission view.read', mesgs)

                await prox.addUserRule(bond.iden, (True, ('view', 'read')), gateiden=forkview)
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('must have permission trigger.add', mesgs)

                await prox.addUserRule(bond.iden, (True, ('trigger', 'add')), gateiden=forkview)
                mesgs = await asbond.storm(q).list()
                self.stormIsInErr('must have permission trigger.del', mesgs)

                await prox.addUserRule(bond.iden, (True, ('trigger', 'del')), gateiden=trig)
                mesgs = await asbond.storm(q).list()

                await prox.addUserRule(bond.iden, (True, ('node',)))

                msgs = await asbond.storm('[ test:str=test5 ]', opts={'view': forkview}).list()
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                self.nn(pode[1]["tags"].get('tagged'))

                msgs = await asbond.storm('[ test:str=test6 ]').list()
                pode = [m[1] for m in msgs if m[0] == 'node'][0]
                self.none(pode[1]["tags"].get('tagged'))

    async def test_storm_lib_cron_notime(self):
        # test cron APIs that don't require time stepping

        async with self.getTestCore() as core:

            view00 = await core.callStorm('return($lib.view.get().iden)')
            fork00 = await core.callStorm('return($lib.view.get().fork().iden)')

            cdef = await core.callStorm('return($lib.cron.add(hourly@:30, "{[it:log:event=*]}"))')
            self.eq('', cdef.get('doc'))
            self.eq('', cdef.get('name'))
            self.eq(view00, cdef.get('view'))

            cdef = await core.callStorm('return($lib.cron.add(hourly@:30, "{}", view=$lib.view.get().iden))')
            self.eq('', cdef.get('doc'))
            self.eq('', cdef.get('name'))
            self.eq(view00, cdef.get('view'))

            q = '''$view=$lib.view.get($fork)
            $cron = $lib.cron.add(hourly@:30, "{}", name='test cron', doc='fancy doc', view=$view)
            return($cron)
            '''
            cdef = await core.callStorm(q, opts={'vars': {'fork': fork00}})
            self.eq('fancy doc', cdef.get('doc'))
            self.eq('test cron', cdef.get('name'))
            self.eq(fork00, cdef.get('view'))

            q = '''$view=$lib.view.get($fork)
            $cron = $lib.cron.at(query="{}", day="+1", name='test cron at', doc='fancy at', view=$view)
            return($cron)
            '''
            cdef = await core.callStorm(q, opts={'vars': {'fork': fork00}})
            self.eq('fancy at', cdef.get('doc'))
            self.eq('test cron at', cdef.get('name'))
            self.eq(fork00, cdef.get('view'))

            iden = cdef.get('iden')
            opts = {'vars': {'iden': iden}}

            cdef = await core.callStorm('$cron = $lib.cron.get($iden) $cron.name = foobar return($cron)', opts=opts)
            self.eq('foobar', cdef.get('name'))

            cdef = await core.callStorm('$cron = $lib.cron.get($iden) $cron.doc = foodoc return($cron)', opts=opts)
            self.eq('foodoc', cdef.get('doc'))

            with self.raises(s_exc.BadOptValu):
                await core.callStorm('$lib.cron.get($iden).hehe = haha', opts=opts)

            mesgs = await core.stormlist('cron.add hourly@:01 {[it:log:event=*]} --name myname --doc mydoc')
            for mesg in mesgs:
                if mesg[0] == 'print':
                    iden0 = mesg[1]['mesg'].split(' ')[-1]

            opts = {'vars': {'iden': iden0}}

            # for coverage...
            self.false(await core.killCronTask('newp'))
            self.false(await core._killCronTask('newp'))
            self.false(await core.callStorm(f'return($lib.cron.get({iden0}).kill())'))

            # test loglevel for cron.at
            cdef = await core.callStorm('return($lib.cron.at(now=(true), query="{[it:log:event=*]}", loglevel=CRITICAL))')
            self.eq('CRITICAL', cdef.get('loglevel'))

            cdef = await core.callStorm('return($lib.cron.at(now=(true), query="{[it:log:event=*]}"))')
            self.eq('WARNING', cdef.get('loglevel'))

    async def test_storm_lib_cron(self):

        MONO_DELT = 1543827303.0
        unixtime = datetime.datetime(year=2018, month=12, day=5, hour=7, minute=0, tzinfo=tz.utc).timestamp()

        def timetime():
            return unixtime

        def looptime():
            return unixtime - MONO_DELT

        async with self.getTestCoreAndProxy() as (core, prox):

            loop = asyncio.get_running_loop()
            with mock.patch.object(loop, 'time', looptime), mock.patch('time.time', timetime):

                mesgs = await core.stormlist('cron.list')
                self.stormIsInPrint('No cron jobs found', mesgs)

                q = '$lib.cron.add()'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('missing 2 required positional arguments', mesgs)

                q = 'cron.add foo'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('argument <query> is required', mesgs)

                q = 'cron.add }'
                mesgs = await core.stormlist(q)
                self.stormIsInErr("Unexpected token '}' at line 1, column 10", mesgs)

                ##################
                nexteditoffs = await core.getNexsIndx() + 6

                await core.nodes('$lib.queue.add(foo)')

                async def getNextFoo():
                    return await core.callStorm('''
                        $foo = $lib.queue.byname(foo)
                        ($offs, $valu) = $foo.get()
                        $foo.cull($offs)
                        return($valu)
                    ''')

                async def getFooSize():
                    return await core.callStorm('''
                        return($lib.queue.byname(foo).size())
                    ''')

                async def getCronIden():
                    return await core.callStorm('''
                        $jobs=$lib.cron.list() $job=$jobs.index(0) return ($job.iden)
                    ''')

                @contextlib.asynccontextmanager
                async def getCronJob(text):
                    msgs = await core.stormlist(text)
                    self.stormIsInPrint('Created cron job', msgs)
                    guid = await getCronIden()
                    yield guid
                    msgs = await core.stormlist(f'cron.del {guid}')
                    self.stormIsInPrint(f'Deleted cron job: {guid}', msgs)

                ##################

                # Test 'at' command
                q = 'cron.at {#foo}'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('At least', mesgs)

                q = 'cron.at --minute +1p3arsec {#foo}'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('Trouble parsing', mesgs)

                q = 'cron.at --day +1'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('The argument <query> is required', mesgs)

                q = 'cron.at --dt nope {#foo}'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('Trouble parsing', mesgs)

                q = '$lib.cron.at(day="+1")'
                mesgs = await core.stormlist(q)
                self.stormIsInErr('missing 1 required positional argument', mesgs)

                q = "cron.at --minute +5,+10 {$lib.queue.byname(foo).put(at1)}"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('Created cron job', msgs)

                q = "cron.cleanup"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('0 cron/at jobs deleted.', msgs)

                unixtime += 5 * MINSECS
                core.agenda._wake_event.set()

                self.eq('at1', await getNextFoo())

                # Shouldn't delete yet, still one more run scheduled
                q = "cron.cleanup"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('0 cron/at jobs deleted.', msgs)

                unixtime += 5 * MINSECS
                core.agenda._wake_event.set()

                self.eq('at1', await getNextFoo())

                q = "cron.cleanup"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1 cron/at jobs deleted.', msgs)

                async with getCronJob("cron.at --day +1,+7 {$lib.queue.byname(foo).put(at2)}"):

                    unixtime += DAYSECS
                    core.agenda._wake_event.set()

                    self.eq('at2', await getNextFoo())

                    unixtime += 6 * DAYSECS + 1

                    self.eq('at2', await getNextFoo())

                ##################

                async with getCronJob("cron.at --dt 202104170415 {$lib.queue.byname(foo).put(at3)}") as guid:

                    unixtime = datetime.datetime(year=2021, month=4, day=17, hour=4, minute=15,
                                                 tzinfo=tz.utc).timestamp()  # Now Thursday

                    core.agenda._wake_event.set()
                    self.eq('at3', await getNextFoo())

                    mesgs = await core.stormlist(f'cron.stat {guid[:6]}')

                    self.stormIsInPrint('last result:     finished successfully with 0 nodes', mesgs)
                    self.stormIsInPrint('entries:         <None>', mesgs)

                    # Test 'stat' command
                    mesgs = await core.stormlist('cron.stat xxx')
                    self.stormIsInErr('Provided iden does not match any', mesgs)

                    # an empty prefix matches more than one cron job
                    msgs = await core.stormlist("cron.at --dt 202104170416 {$lib.queue.byname(foo).put(at4)}")
                    self.stormIsInPrint('Created cron job', msgs)
                    with self.raises(s_exc.BadArg) as cm:
                        await core.callStorm('$lib.cron.del("")')
                    self.isin('Provided iden matches more than one cron job.', cm.exception.get('mesg'))

                    q = 'function f(i as str) { return($lib.cron.get($i)) } return($f(newp))'
                    with self.raises(s_exc.BadArg) as cm:
                        await core.callStorm(q)

                    self.eq('newp', cm.exception.get('iden'))
                    iden4 = await core.callStorm('''
                        for $c in $lib.cron.list() {
                            if ($c.iden != $guid) { return($c.iden) }
                        }
                    ''', opts={'vars': {'guid': guid}})
                    await core.stormlist(f'cron.del {iden4}')

                    # Test 'enable' 'disable' commands
                    mesgs = await core.stormlist(f'cron.mod {guid[:6]} --enabled (false)')
                    self.stormIsInPrint(f'Modified cron job: {guid}', mesgs)

                    mesgs = await core.stormlist(f'cron.stat {guid[:6]}')
                    self.stormIsInPrint('enabled:         N', mesgs)

                    mesgs = await core.stormlist(f'cron.mod {guid[:6]} --enabled (true)')
                    self.stormIsInPrint(f'Modified cron job: {guid}', mesgs)

                    mesgs = await core.stormlist(f'cron.stat {guid[:6]}')
                    self.stormIsInPrint('enabled:         Y', mesgs)

                ##################

                # Test --now
                q = "cron.at --now {$lib.queue.byname(foo).put(atnow)}"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('Created cron job', msgs)

                self.eq('atnow', await getNextFoo())

                q = "cron.cleanup"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1 cron/at jobs deleted.', msgs)

                q = "cron.at --now --minute +5 {$lib.queue.byname(foo).put(atnow)}"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('Created cron job', msgs)

                self.eq('atnow', await getNextFoo())

                # Shouldn't delete yet, still one more run scheduled
                q = "cron.cleanup"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('0 cron/at jobs deleted.', msgs)

                unixtime += 5 * MINSECS
                core.agenda._wake_event.set()

                self.eq('atnow', await getNextFoo())

                q = "cron.cleanup"
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1 cron/at jobs deleted.', msgs)

                opts = {'vars': {'iden': '21d87b933f43ca3b192d2579d3a6a08e'}}
                q = "cron.at --iden $iden --hour 4 {[test:guid=$lib.guid()]}"
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInPrint('Created cron job: 21d87b933f43ca3b192d2579d3a6a08e', msgs)

                q = "cron.del $iden"
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInPrint('Deleted cron job: 21d87b933f43ca3b192d2579d3a6a08e', msgs)

                ##################
                # Test --iden
                q = "cron.add --iden invalididen hourly@:07 {[test:guid=$lib.guid()]}"
                msgs = await core.stormlist(q)
                self.stormIsInErr('data.iden must match pattern', msgs)

                opts = {'vars': {'iden': 'cd263bd133a5dafa1e1c5e9a01d9d486'}}
                q = "cron.add --iden $iden daily@:14 {[test:guid=$lib.guid()]}"
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInPrint('Created cron job: cd263bd133a5dafa1e1c5e9a01d9d486', msgs)

                q = "cron.add --iden $iden daily@:00 {[test:guid=$lib.guid()]}"
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInErr('Duplicate cron iden (cd263bd133a5dafa1e1c5e9a01d9d486)', msgs)

                q = "cron.del $iden"
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInPrint('Deleted cron job: cd263bd133a5dafa1e1c5e9a01d9d486', msgs)

                # Test that stating a failed cron prints failures
                async with getCronJob("cron.at --now {$lib.queue.byname(foo).put(atnow) $lib.newp}") as guid:
                    self.eq('atnow', await getNextFoo())
                    mesgs = await core.stormlist(f'cron.stat {guid[:6]}')
                    print_str = '\n'.join([m[1].get('mesg') for m in mesgs if m[0] == 'print'])
                    self.nn(re.search("# errors:.+1", print_str))
                    self.nn(re.search("most recent errors:\n[^\n]+Cannot find name", print_str))

                # leave this job around for the subsequent tests
                mesgs = await core.stormlist('cron.add yearly@04:30 {#bar}')
                self.stormIsInPrint('Created cron job', mesgs)
                guid = await getCronIden()

                mesgs = await core.stormlist(f'cron.stat {guid[:6]}')

                self.stormIsInPrint("{'month': 1, 'hour': 4, 'minute': 30, 'dayofmonth': 1}", mesgs)

                # Test manipulating cron jobs as another user
                bond = await core.auth.addUser('bond')

                async with core.getLocalProxy(user='bond') as asbond:

                    mesgs = await asbond.storm('cron.list').list()
                    self.isin('err', (m[0] for m in mesgs))

                    mesgs = await asbond.storm(f'cron.mod {guid[:6]}').list()
                    self.stormIsInErr('iden does not match any', mesgs)

                    mesgs = await asbond.storm(f'cron.del {guid[:6]}').list()
                    self.stormIsInErr('iden does not match any', mesgs)

                    mesgs = await asbond.storm('cron.add hourly@:15 {#bar}').list()
                    self.stormIsInErr('must have permission cron.add', mesgs)

                    mesgs = await asbond.storm('cron.at --day +1 {#bar}').list()
                    self.stormIsInErr('must have permission cron.add', mesgs)

                    # Give explicit perm

                    await prox.addUserRule(bond.iden, (True, ('cron', 'add')))
                    await prox.addUserRule(bond.iden, (True, ('cron', 'get')))

                    await asbond.storm('cron.add hourly@:15 {#bar}').list()

                    mesgs = await asbond.storm('cron.list').list()
                    self.stormIsInPrint('bond', mesgs)

                    mesgs = await asbond.storm('cron.list').list()
                    self.stormIsInPrint('user', mesgs)
                    self.stormIsInPrint('root', mesgs)

                    await prox.addUserRule(bond.iden, (True, ('cron', 'set')), gateiden=guid)

                    mesgs = await asbond.storm(f'cron.mod {guid[:6]} --storm {{#foo}}').list()
                    self.stormIsInPrint('Modified cron job', mesgs)

                    mesgs = await asbond.storm(f'cron.mod {guid[:6]} --user $lib.auth.users.get().iden').list()
                    self.stormIsInErr('must have permission cron.set.user', mesgs)

                    await prox.addUserRule(bond.iden, (True, ('cron', 'set', 'user')))
                    mesgs = await asbond.storm(f'cron.mod {guid[:6]} --user $lib.auth.users.get().iden').list()
                    self.stormIsInPrint('Modified cron job', mesgs)

                    await prox.addUserRule(bond.iden, (True, ('cron', 'del')), gateiden=guid)

                    mesgs = await asbond.storm(f'cron.del {guid[:6]}').list()
                    self.stormIsInPrint('Deleted cron job', mesgs)

    async def test_storm_lib_userview(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')
            await visi.setAdmin(True)

            opts = {'user': visi.iden}
            await core.nodes('$lib.auth.users.get().profile."cortex:view" = $lib.view.get().fork().iden', opts=opts)

            self.nn(visi.profile.get('cortex:view'))

            self.len(1, await core.nodes('[ inet:ip=1.2.3.4 ]', opts=opts))

            self.len(0, await core.nodes('inet:ip=1.2.3.4'))

            self.len(1, await core.nodes('inet:ip=1.2.3.4', opts=opts))
            self.len(0, await core.nodes('inet:ip=1.2.3.4', opts={'user': visi.iden, 'view': core.view.iden}))

            async with core.getLocalProxy(user='visi') as prox:
                self.eq(1, await prox.count('inet:ip=1.2.3.4'))
                self.eq(0, await prox.count('inet:ip=1.2.3.4', opts={'view': core.view.iden}))

            async with core.getLocalProxy(user='root') as prox:
                self.eq(0, await prox.count('inet:ip=1.2.3.4'))

    async def test_storm_lib_lift(self):

        async with self.getTestCore() as core:

            await core.nodes('[ inet:ip=5.5.5.5 ]')
            await core.nodes('[ inet:ip=1.2.3.4 ] $node.data.set(hehe, haha) $node.data.set(lulz, rofl)')

            nodes = await core.nodes('yield $lib.lift.byNodeData(newp) $node.data.load(lulz)')
            self.len(0, nodes)

            msgs = await core.stormlist('yield $lib.lift.byNodeData(hehe) $node.data.load(lulz)')
            podes = [n[1] for n in msgs if n[0] == 'node']
            self.len(1, podes)
            pode = podes[0]
            self.eq(('inet:ip', (4, 0x01020304)), pode[0])

            # nodedata must still be specifically loaded even when lifting by data name
            self.none(pode[1]['nodedata'].get('hehe'))
            self.eq('rofl', pode[1]['nodedata']['lulz'])

            q = 'yield $lib.lift.byNodeData(hehe) $lib.print($node.data.get(hehe))'
            msgs = await core.stormlist(q)
            self.stormIsInPrint('haha', msgs)

            nodes = await core.nodes('inet:ip=1.2.3.4 $node.data.pop(hehe)')
            self.len(0, await core.nodes('yield $lib.lift.byNodeData(hehe)'))

            await core.nodes('''[
                (test:int=1 :type=foo)
                (test:int=2 :type=bar :types=(foo, baz))
                (test:int=3 :type=foo :types=(foo, bar))
                (test:int=4 :type=newp :types=(newp,))
            ]''')

            nodes = await core.nodes('yield $lib.lift.byPropAlts(test:int:type, foo)')
            self.len(4, nodes)
            self.eq([1, 3, 2, 3], [n.valu() for n in nodes])

            nodes = await core.nodes('yield $lib.lift.byPropAlts(test:int:type, ba, cmpr="^=")')
            self.len(3, nodes)
            self.eq([2, 3, 2], [n.valu() for n in nodes])

            with self.raises(s_exc.BadArg):
                await core.nodes('yield $lib.lift.byPropAlts(test:int, foo)')

            nodes = await core.nodes('yield $lib.lift.byTypeValue(test:str, foo)')
            self.len(5, nodes)
            exp = [
                ('test:str', 'foo'),
                ('test:int', 1),
                ('test:int', 3),
                ('test:int', 2),
                ('test:int', 3),
            ]
            self.eq(exp, [n.ndef for n in nodes])

            nodes = await core.nodes('yield $lib.lift.byTypeValue(test:str, ba, cmpr="^=")')
            self.len(5, nodes)
            exp = [
                ('test:str', 'bar'),
                ('test:str', 'baz'),
                ('test:int', 2),
                ('test:int', 3),
                ('test:int', 2),
            ]
            self.eq(exp, [n.ndef for n in nodes])

            hardware = await core.nodes('[ it:hardware=* :version=1.2.3 ]')
            arrynode = await core.nodes('[ test:arrayprop=* :vers=(1.2.3,) ]')
            exp = [hardware[0].ndef, arrynode[0].ndef]

            nodes = await core.nodes('yield $lib.lift.byTypeValue(it:version, 1.2.3)')
            self.len(2, nodes)
            self.eq(exp, [n.ndef for n in nodes])

            nodes = await core.nodes('''[
                (test:guid=* :size=5)
                (test:guid=* :size=6 :tick=2020)
                (test:guid=* :size=6 :tick=2021)
                (test:guid=* :size=7 :tick=2020)
                (test:guidchild=* :size=8 :tick=2020)
                :name=foo
            ]''')

            nodes = await core.nodes('yield $lib.lift.byPropsDict(test:guid, ({"name": "foo"}))')
            self.len(5, nodes)
            for node in nodes:
                self.propeq(node, 'name', 'foo')

            nodes = await core.nodes('yield $lib.lift.byPropsDict(test:guid, ({"name": "foo", "tick": "2020"}))')
            self.len(3, nodes)
            for node in nodes:
                self.propeq(node, 'name', 'foo')
                self.propeq(node, 'tick', 1577836800000000)

            nodes = await core.nodes('yield $lib.lift.byPropsDict(test:guid, ({"name": "foo", "tick": "2020", "size": 6}))')
            self.len(1, nodes)
            for node in nodes:
                self.propeq(node, 'name', 'foo')
                self.propeq(node, 'tick', 1577836800000000)
                self.propeq(node, 'size', 6)

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('yield $lib.lift.byPropsDict(test:guid, ({"size": "foo"}))')

            nodes = await core.nodes('yield $lib.lift.byPropsDict(test:guid, ({"size": "foo"}), errok=(true))')
            self.len(0, nodes)

            # text props match case insensitively regardless of which prop is lifted
            await core.nodes('''[
                (entity:goal=* :name=espionage :reporter:name=other)
                (entity:goal=* :name=Espionage :reporter:name=acme)
            ]''')
            nodes = await core.nodes('yield $lib.lift.byPropsDict(entity:goal, ({"name": "ESPIONAGE", "reporter:name": "acme"}))')
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'Espionage')

    async def test_storm_lib_lift_bytagpref(self):

        async with self.getTestCore() as core:

            self.len(0, await core.nodes('yield $lib.lift.tagsByPref(rep)'))

            tags = ['bar', 'foo', 'zap', 'repa', 'repb']

            for pref in ('rep.', 'rep.test', 'rep.test.'):
                tags.extend([f'{pref}{x}' for x in range(100)])

            view = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'view': view, 'vars': {'tags': tags}}

            await core.nodes('[ test:str=foo +#$tags ]', opts=opts)
            await core.nodes('[ test:str=foo +#$tags ]', opts={'vars': {'tags': tags}})

            self.len(307, await core.nodes('syn:tag'))

            self.len(3, await core.nodes('yield $lib.lift.tagsByPref(rep)'))
            self.len(3, await core.nodes('yield $lib.lift.tagsByPref(rep)', opts=opts))
            self.len(3, await core.nodes('syn:tag^=rep +:depth<=0'))

            self.len(204, await core.nodes('yield $lib.lift.tagsByPref(rep, depth=1)'))
            self.len(204, await core.nodes('yield $lib.lift.tagsByPref(rep, depth=1)', opts=opts))
            self.len(204, await core.nodes('syn:tag^=rep +:depth<=1'))

            self.len(304, await core.nodes('yield $lib.lift.tagsByPref(rep, depth=2)'))
            self.len(304, await core.nodes('yield $lib.lift.tagsByPref(rep, depth=2)', opts=opts))
            self.len(304, await core.nodes('syn:tag^=rep +:depth<=2'))

            nodes0 = await core.nodes('yield $lib.lift.tagsByPref(b)')
            nodes1 = await core.nodes('syn:tag^=b')
            self.len(1, nodes0)

            nodes0 = [n.ndef for n in nodes0]
            nodes1 = [n.ndef for n in nodes1]
            self.eq(nodes0, nodes1)

            nodes0 = await core.nodes('yield $lib.lift.tagsByPref(z)')
            nodes1 = await core.nodes('syn:tag^=z')
            self.len(1, nodes0)

            nodes0 = [n.ndef for n in nodes0]
            nodes1 = [n.ndef for n in nodes1]
            self.eq(nodes0, nodes1)

    async def test_stormtypes_node(self):

        async with self.getTestCore() as core:

            nid = await core.callStorm('[ test:int=10 ] return($node.nid)')
            self.isinstance(nid, int)

            # gtor attributes: $node.form, $node.ndef, $node.value, $node.nid
            self.eq('test:int', await core.callStorm('[ test:int=42 ] return($node.form)'))
            self.eq(('test:int', 42), await core.callStorm('[ test:int=42 ] return($node.ndef)'))
            self.eq(42, await core.callStorm('[ test:int=42 ] return($node.value)'))

            # $node.nid returns an integer node id (or null for runt nodes without one)
            nid42 = await core.callStorm('[ test:int=42 ] return($node.nid)')
            self.isinstance(nid42, int)
            self.none(await core.callStorm('syn:form=test:int return($node.nid)'))

            # old method-call form raises — returned value is not callable
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('[ test:int=42 ] return($node.form())')
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('[ test:int=42 ] return($node.ndef())')
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('[ test:int=42 ] return($node.value())')

            await core.nodes('[ inet:ip=1.2.3.4 :asn=20 ]')
            self.eq(20, await core.callStorm('inet:ip=1.2.3.4 return($node.props.asn)'))
            props = await core.callStorm('inet:ip=1.2.3.4 return($node.props)')
            self.eq(('inet:asn', 20), props.get('asn'))

            # a valid but unset prop derefs to None
            self.none(await core.callStorm('inet:ip=1.2.3.4 return($node.props."dns:rev")'))

            fakeuser = await core.auth.addUser('fakeuser')
            opts = {'user': fakeuser.iden}
            with self.raises(s_exc.NoSuchProp):
                await core.callStorm('inet:ip=1.2.3.4 $node.props.lolnope = 42')
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('inet:ip=1.2.3.4 $node.props."dns:rev" = "vertex.link"', opts=opts)

            await fakeuser.addRule((True, ('node', 'prop', 'set')))
            await core.callStorm('inet:ip=1.2.3.4 $node.props."dns:rev" = "vertex.link"', opts=opts)

            node = await core.nodes('inet:ip=1.2.3.4')
            self.propeq(node[0], 'dns:rev', 'vertex.link')

            await core.callStorm('inet:ip=1.2.3.4 $node.props."dns:rev" = "foo.bar.com"', opts=opts)
            node = await core.nodes('inet:ip=1.2.3.4')
            self.propeq(node[0], 'dns:rev', 'foo.bar.com')

            self.eq((4, 0x01020304), await core.callStorm('inet:ip=1.2.3.4 return($node)'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                _ = await core.nodes('inet:ip=1.2.3.4 $lib.print($lib.len($node))')
            self.eq(cm.exception.get('mesg'), 'Object synapse.lib.node.Node does not have a length.')

            nodes = await core.nodes('[test:guid=(beep,)] $node.props.size="12"')
            self.propeq(nodes[0], 'size', 12)

            text = '$d=({}) test:guid=(beep,) { for ($name, $valu) in $node.props { $d.$name=$valu } } return ($d)'
            props = await core.callStorm(text)
            self.eq(('test:int', 12), props.get('size'))

            with self.raises(s_exc.NoSuchProp):
                self.true(await core.callStorm('[test:guid=(beep,)] $node.props.newp="noSuchProp"'))
            with self.raises(s_exc.BadTypeValu):
                self.true(await core.callStorm('[test:guid=(beep,)] $node.props.size=(foo, bar)'))

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('inet:ip=1.2.3.4 $node.props."dns:rev" = $lib.undef', opts=opts)

            nodes = await core.nodes('inet:ip=1.2.3.4')
            self.nn(nodes[0].get('dns:rev'))

            await fakeuser.addRule((True, ('node', 'prop', 'del')))
            nodes = await core.nodes('inet:ip=1.2.3.4 $node.props."dns:rev" = $lib.undef', opts=opts)
            self.none(nodes[0].get('dns:rev'))

            await core.nodes('$n=(null) inet:ip=1.2.3.4 $n=$node spin | $n.props."dns:rev" = "vertex.link"')
            nodes = await core.nodes('inet:ip=1.2.3.4')
            self.propeq(nodes[0], 'dns:rev', 'vertex.link')

            with self.raises(s_exc.NoSuchProp):
                self.true(await core.callStorm('[test:guid=(beep,)] $node.props.newp = $lib.undef'))

    async def test_stormtypes_toprim(self):

        async with self.getTestCore() as core:

            orig = {'hehe': 20, 'haha': (1, 2, 3), 'none': None, 'bool': True}
            valu = await core.callStorm('return($valu)', opts={'vars': {'valu': orig}})

            self.eq(valu['hehe'], 20)
            self.eq(valu['haha'], (1, 2, 3))
            self.eq(valu['none'], None)
            self.eq(valu['bool'], True)

            q = '$list = () $list.append(foo) $list.append(bar) return($list)'
            self.eq(('foo', 'bar'), await core.callStorm(q))
            self.eq({'foo': 'bar'}, await core.callStorm('$dict = ({}) $dict.foo = bar return($dict)'))
            q = '$tally = $lib.stats.tally() $tally.inc(foo) $tally.inc(foo) return($tally)'
            self.eq({'foo': 2}, await core.callStorm(q))

    async def test_print_warn(self):
        async with self.getTestCore() as core:
            q = '$lib.print(hello)'
            msgs = await core.stormlist(q)
            self.stormIsInPrint('hello', msgs)

            q = '$name="moto" $lib.print(`hello {$name}`)'
            msgs = await core.stormlist(q)
            self.stormIsInPrint('hello moto', msgs)

            q = '$name="moto" $lib.warn(`hello {$name}`)'
            msgs = await core.stormlist(q)
            self.stormIsInWarn('hello moto', msgs)

    async def test_stormtypes_tofoo(self):

        boolprim = s_stormtypes.Bool(True)

        self.eq(20, await s_stormtypes.toint(20))
        self.eq(20, await s_stormtypes.toint('20'))
        self.eq(20, await s_stormtypes.toint(s_stormtypes.Str('20')))
        self.eq(20, await s_stormtypes.toint(s_stormtypes.Number('20')))

        self.eq('asdf', await s_stormtypes.tostr('asdf'))
        self.eq('asdf', await s_stormtypes.tostr(s_stormtypes.Str('asdf')))
        self.eq('asdf', await s_stormtypes.tostr(s_stormtypes.Bytes(b'asdf')))
        self.eq(True, await s_stormtypes.tobool(s_stormtypes.Bytes(b'asdf')))

        self.eq((1, 3), await s_stormtypes.toprim([1, s_exc.SynErr, 3]))
        self.eq({'foo': 'bar'}, (await s_stormtypes.toprim({'foo': 'bar', 'exc': s_exc.SynErr})))

        self.eq(1, await s_stormtypes.toint(s_stormtypes.Bool(True)))
        self.eq('true', await s_stormtypes.tostr(s_stormtypes.Bool(True)))
        self.eq(True, await s_stormtypes.tobool(s_stormtypes.Bool(True)))

        self.true(await s_stormtypes.tobool(boolprim))
        self.true(await s_stormtypes.tobool(1))
        self.false(await s_stormtypes.tobool(0))
        self.true(await s_stormtypes.tobool(s_stormtypes.Number('1')))
        self.false(await s_stormtypes.tobool(s_stormtypes.Number('0')))
        # no bool <- int <- str
        self.true(await s_stormtypes.tobool('1'))
        self.true(await s_stormtypes.tobool(s_stormtypes.Str('0')))
        self.true(await s_stormtypes.tobool(s_stormtypes.Str('asdf')))
        self.false(await s_stormtypes.tobool(s_stormtypes.Str('')))

        numb = s_stormtypes.Number('20.1')

        self.eq(20, await s_stormtypes.tonumber('20'))
        self.eq(20.1, await s_stormtypes.tonumber(20.1))
        self.eq(20.1, await s_stormtypes.tonumber('20.1'))
        self.eq(20.1, await s_stormtypes.tonumber(numb))

        self.eq('20.1', await s_stormtypes.tostor(numb, packsafe=True))
        self.eq(['20.1', '20.1'], await s_stormtypes.tostor([numb, numb], packsafe=True))
        self.eq({'foo': '20.1'}, await s_stormtypes.tostor({'foo': numb}, packsafe=True))
        self.eq((1, 3), await s_stormtypes.tostor([1, s_exc.SynErr, 3]))
        self.eq({'foo': 'bar'}, (await s_stormtypes.tostor({'foo': 'bar', 'exc': s_exc.SynErr})))

        self.eq(True, await s_stormtypes.tocmprvalu(boolprim))
        self.eq((1, s_exc.SynErr), await s_stormtypes.tocmprvalu([1, s_exc.SynErr]))
        self.eq({'exc': s_exc.SynErr}, await s_stormtypes.tocmprvalu({'exc': s_exc.SynErr}))

        with self.raises(s_exc.BadCast):
            await s_stormtypes.toint(s_stormtypes.Prim(()))

        with self.raises(s_exc.BadCast):
            self.eq(20, await s_stormtypes.toint(s_stormtypes.Str('asdf')))

        with self.raises(s_exc.BadCast):
            await s_stormtypes.tobool(Newp())

        with self.raises(s_exc.BadCast):
            await s_stormtypes.tostr(Newp())

        with self.raises(s_exc.BadCast):
            await s_stormtypes.toint(Newp())

        self.none(await s_stormtypes.tostr(None, noneok=True))
        self.none(await s_stormtypes.toint(None, noneok=True))
        self.none(await s_stormtypes.tobool(None, noneok=True))
        self.none(await s_stormtypes.tonumber(None, noneok=True))
        self.none(await s_stormtypes.tofloat(None, noneok=True))

        self.eq(20.0, await s_stormtypes.tofloat(20))
        self.eq(20.1, await s_stormtypes.tofloat(20.1))
        self.eq(20.1, await s_stormtypes.tofloat('20.1'))
        self.eq(20.1, await s_stormtypes.tofloat(numb))
        self.eq(1.5, await s_stormtypes.tofloat(s_stormtypes.Str('1.5')))
        self.eq(1.5, await s_stormtypes.tofloat(s_stormtypes.Bytes(b'1.5')))

        for valu in ('newp', None, [], b'\xff', 10 ** 400, -10 ** 400):
            with self.raises(s_exc.BadCast) as cm:
                await s_stormtypes.tofloat(valu)
            self.isin('Failed to make a float from', cm.exception.get('mesg'))

    async def test_stormtypes_view_tagcount(self):
        async with self.getTestCore() as core:

            self.eq(0, await core.callStorm('return($lib.view.get().getTagCount(foo.bar))'))

            await core.nodes('[ inet:ip=1.2.3.4 inet:ip=5.6.7.8 :asn=20 inet:asn=20 +#foo.bar ]')

            self.eq(3, await core.callStorm('return($lib.view.get().getTagCount(foo.bar))'))
            self.eq(2, await core.callStorm('return($lib.view.get().getTagCount(foo.bar, formname=inet:ip))'))
            self.eq(0, await core.callStorm('return($lib.view.get().getTagCount(newp.newp))'))

            # the count sums the layers of the view the object refers to, not the view the query
            # runs in, so an explicit iden counts the fork from a query running in its parent
            fork = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'view': fork}

            await core.nodes('[ inet:ip=9.9.9.9 +#foo.bar ]', opts=opts)

            q = 'return($lib.view.get($iden).getTagCount(foo.bar))'
            self.eq(4, await core.callStorm(q, opts={'vars': {'iden': fork}}))
            self.eq(4, await core.callStorm('return($lib.view.get().getTagCount(foo.bar))', opts=opts))
            self.eq(3, await core.callStorm('return($lib.view.get().getTagCount(foo.bar))'))

    async def test_stormtypes_layer_counts(self):
        async with self.getTestCore() as core:

            self.eq(0, await core.callStorm('return($lib.layer.get().getTagCount(foo.bar))'))
            await core.nodes('[ inet:ip=1.2.3.4 inet:ip=5.6.7.8 :asn=20 inet:asn=20 +#foo.bar ]')
            self.eq(0, await core.callStorm('return($lib.layer.get().getPropCount(ps:person))'))
            self.eq(2, await core.callStorm('return($lib.layer.get().getPropCount(inet:ip))'))
            self.eq(2, await core.callStorm('return($lib.layer.get().getPropCount(inet:ip:asn))'))
            self.eq(3, await core.callStorm('return($lib.layer.get().getTagCount(foo.bar))'))
            self.eq(2, await core.callStorm('return($lib.layer.get().getTagCount(foo.bar, formname=inet:ip))'))

            with self.raises(s_exc.NoSuchProp):
                await core.callStorm('return($lib.layer.get().getPropCount(newp:newp))')

            await core.nodes('.created | delnode --force')

            await core.addTagProp('_score', ('int', {}), {})

            q = '''[
                inet:ip=([4, 1])
                inet:ip=([4, 2])
                inet:ip=([4, 3])
                :asn=4

                (ou:org=*
                 ou:org=*
                 :names=(foo, bar))

                +#foo:_score=2

                (test:hasiface=1 :size=3 :names=(foo, bar))
                (test:hasiface2=2 :size=3 :names=(foo, baz))
                (test:hasiface2=3 :size=4 :names=(foo, faz))
            ]'''
            await core.nodes(q)

            q = 'return($lib.layer.get().getPropCount(inet:ip:asn, valu=1))'
            self.eq(0, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropCount(inet:ip:place:loc, valu=1))'
            self.eq(0, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropCount(inet:ip:asn, valu=4))'
            self.eq(3, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropCount(inet:ip, valu=([4, 1])))'
            self.eq(1, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropCount(ou:org:names, valu=(foo, bar)))'
            self.eq(2, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropCount(test:interface:size))'
            self.eq(3, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropCount(test:interface:size, valu=3))'
            self.eq(2, await core.callStorm(q))

            with self.raises(s_exc.NoSuchProp):
                q = 'return($lib.layer.get().getPropCount(newp, valu=1))'
                await core.callStorm(q)

            q = 'return($lib.layer.get().getPropArrayCount(ou:org:names))'
            self.eq(4, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropArrayCount(ou:org:names, valu=foo))'
            self.eq(2, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropArrayCount(test:interface:names))'
            self.eq(6, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropArrayCount(test:interface:names, valu=foo))'
            self.eq(3, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropArrayCount(ou:org:emails))'
            self.eq(0, await core.callStorm(q))

            q = 'return($lib.layer.get().getPropArrayCount(ou:org:emails, valu="foo@bar.corp"))'
            self.eq(0, await core.callStorm(q))

            with self.raises(s_exc.NoSuchProp):
                q = 'return($lib.layer.get().getPropArrayCount(newp, valu=1))'
                await core.callStorm(q)

            with self.raises(s_exc.BadTypeValu):
                q = 'return($lib.layer.get().getPropArrayCount(inet:ip, valu=1))'
                await core.callStorm(q)

            q = 'return($lib.layer.get().getTagPropCount(foo, _score))'
            self.eq(5, await core.callStorm(q))

            q = 'return($lib.layer.get().getTagPropCount(foo, _score, valu=2))'
            self.eq(5, await core.callStorm(q))

            q = 'return($lib.layer.get().getTagPropCount(foo, _score, form=ou:org, valu=2))'
            self.eq(2, await core.callStorm(q))

            q = 'return($lib.layer.get().getTagPropCount(bar, _score))'
            self.eq(0, await core.callStorm(q))

            q = 'return($lib.layer.get().getTagPropCount(bar, _score, valu=2))'
            self.eq(0, await core.callStorm(q))

            with self.raises(s_exc.NoSuchTagProp):
                q = 'return($lib.layer.get().getTagPropCount(foo, newp, valu=2))'
                await core.callStorm(q)

    async def test_stormtypes_prop_uniq_values(self):
        async with self.getTestCore() as core:

            layr1vals = [
                'a' * 512 + 'a',
                'a' * 512 + 'a',
                'a' * 512 + 'c',
                'a' * 512 + 'c',
                'c' * 512,
                'c' * 512,
                'c',
                'c'
            ]
            opts = {'vars': {'vals': layr1vals}}
            await core.nodes('for $val in $vals {[ test:str=$val :seen=2020 ]}', opts=opts)
            await core.nodes('for $val in $vals {[ test:guid=* :name=$val :seen=2021]}', opts=opts)
            await core.nodes('[ test:guid=(l1,) :seen=2020 ]')

            layr2vals = [
                'a' * 512 + 'a',
                'a' * 512 + 'a',
                'a' * 512 + 'b',
                'a' * 512 + 'b',
                'b' * 512,
                'b' * 512,
                'b',
                'b'
            ]
            forkview = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'view': forkview, 'vars': {'vals': layr2vals}}
            await core.nodes('for $val in $vals {[ test:str=$val :seen=2020]}', opts=opts)
            await core.nodes('for $val in $vals {[ test:guid=* :name=$val :seen=2023]}', opts=opts)
            await core.nodes('[ test:guid=* :seen=2022 ]', opts=opts)

            viewq = '''
            $vals = ([])
            for $valu in $lib.view.get().getPropValues($prop) {
                $vals.append($valu)
            }
            return($vals)
            '''

            layrq = '''
            $vals = ([])
            for $valu in $lib.layer.get().getPropValues($prop) {
                $vals.append($valu)
            }
            return($vals)
            '''

            # Values come out in index order which is not necessarily value order
            opts = {'vars': {'prop': 'test:str'}}
            uniqvals = list(set(layr1vals))
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            opts['view'] = forkview
            uniqvals = list(set(layr2vals) - set(layr1vals))
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            uniqvals = list(set(layr1vals) | set(layr2vals))
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))

            opts = {'vars': {'prop': 'test:guid:name'}}
            uniqvals = list(('test:str', v) for v in set(layr1vals))
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            opts['view'] = forkview
            uniqvals = list(('test:str', v) for v in set(layr2vals))
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            uniqvals = list(('test:str', v) for v in (set(layr1vals) | set(layr2vals)))
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))

            opts = {'vars': {'prop': 'test:guid:seen'}}

            ival = core.model.type('ival')
            uniqvals = [(await ival.norm('2020'))[0], (await ival.norm('2021'))[0]]
            uniqvals = [('ival', v) for v in uniqvals]
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            opts['view'] = forkview
            uniqvals = [(await ival.norm('2022'))[0], (await ival.norm('2023'))[0]]
            uniqvals = [('ival', v) for v in uniqvals]
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            uniqvals = [(await ival.norm('2020'))[0], (await ival.norm('2021'))[0],
                        (await ival.norm('2022'))[0], (await ival.norm('2023'))[0]]
            uniqvals = [('ival', v) for v in uniqvals]
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))

            await core.nodes('test:guid=(l1,) [ -:seen ]', opts=opts)

            uniqvals = [(await ival.norm('2021'))[0], (await ival.norm('2022'))[0], (await ival.norm('2023'))[0]]
            uniqvals = [('ival', v) for v in uniqvals]
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))

            await core.nodes('test:guid=(l1,) [ :seen=2024 ]', opts=opts)

            uniqvals = [(await ival.norm('2021'))[0], (await ival.norm('2022'))[0],
                        (await ival.norm('2023'))[0], (await ival.norm('2024'))[0]]
            uniqvals = [('ival', v) for v in uniqvals]
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))

            await core.nodes('test:guid=(l1,) | delnode', opts=opts)

            uniqvals = [(await ival.norm('2021'))[0], (await ival.norm('2022'))[0], (await ival.norm('2023'))[0]]
            uniqvals = [('ival', v) for v in uniqvals]
            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))

            opts['vars']['prop'] = 'entity:contact:name'
            self.eq([], await core.callStorm(viewq, opts=opts))

            # bool values decoded from the index are bools
            await core.nodes('[ inet:fqdn=vertex.link ]')
            opts = {'vars': {'prop': 'inet:fqdn:iszone'}}
            for vals in (await core.callStorm(viewq, opts=opts), await core.callStorm(layrq, opts=opts)):
                self.sorteq([('bool', False), ('bool', True)], vals)
                self.true(all(type(v[1]) is bool for v in vals))

            q = viewq.replace('getPropValues($prop)', 'getPropValues($prop, valu=(1))')
            vals = await core.callStorm(q, opts=opts)
            self.eq([('bool', True)], vals)
            self.true(vals[0][1] is True)

            vals = [v async for v in core.view.iterPropValues('inet:fqdn:issuffix')]
            self.eq([('bool', False), ('bool', True)], vals)
            self.true(vals[0][1] is False)
            self.true(vals[1][1] is True)

            nodes = await core.nodes('''[
                (test:hasiface=1 :size=1)
                (test:hasiface2=2 :size=2)
            ]''')

            nodes = await core.nodes('''[
                (test:hasiface=3 :size=3)
                (test:hasiface2=4 :size=3)
                (test:hasiface2=5 :size=4)
            ]''', opts={'view': forkview})

            opts = {'vars': {'prop': 'test:interface:size'}}
            vals = (('int', 1), ('int', 2))
            self.eq(vals, await core.callStorm(layrq, opts=opts))
            self.eq(vals, await core.callStorm(viewq, opts=opts))

            opts['view'] = forkview
            vals2 = (('int', 3), ('int', 4))
            self.eq(vals2, await core.callStorm(layrq, opts=opts))
            self.eq(vals + vals2, await core.callStorm(viewq, opts=opts))

            opts['vars']['prop'] = 'newp:newp'
            with self.raises(s_exc.NoSuchProp):
                await core.callStorm(layrq, opts=opts)

            with self.raises(s_exc.NoSuchProp):
                await core.callStorm(viewq, opts=opts)

            foo = s_common.guid()
            bar = s_common.guid()
            baz = s_common.guid()
            arryvals = [
                (foo, bar),
                (foo, bar),
                (foo, baz),
                (bar, baz),
                (bar, foo)
            ]
            opts = {'vars': {'vals': arryvals}}
            await core.nodes('for $val in $vals {[ transport:rail:consist=* :cars=${ for $car in $val {[ transport:rail:car=$car ]} } ]}', opts=opts)

            opts = {'vars': {'prop': 'transport:rail:consist:cars'}}
            uniqvals = []
            for aval in set(arryvals):
                uniqvals.append([('transport:rail:car', v) for v in aval])

            self.sorteq(uniqvals, await core.callStorm(viewq, opts=opts))
            self.sorteq(uniqvals, await core.callStorm(layrq, opts=opts))

            await core.nodes('[ doc:report=(bar,) :title=foo ]')
            await core.nodes('[ doc:report=(baz,) :title=bar ]')
            await core.nodes('[ doc:report=(faz,) :title=faz ]')

            forkopts = {'view': forkview}
            await core.nodes('[ doc:report=(baz,) :title=faz ]', opts=forkopts)

            opts = {'vars': {'prop': 'doc:report:title'}}
            self.eq((('title', 'bar'), ('title', 'faz'), ('title', 'foo')), await core.callStorm(viewq, opts=opts))

            opts = {'view': forkview, 'vars': {'prop': 'doc:report:title'}}
            self.eq((('title', 'faz'), ('title', 'foo')), await core.callStorm(viewq, opts=opts))

            forkview2 = await core.callStorm('return($lib.view.get().fork().iden)', opts=forkopts)
            forkopts2 = {'view': forkview2}

            await core.nodes('[ entity:contact=(foo,) :name=foo ]', opts=forkopts2)
            await core.nodes('[ entity:contact=(foo,) :name=bar ]', opts=forkopts)
            await core.nodes('[ entity:contact=(bar,) :name=bar ]')

            opts = {'view': forkview2, 'vars': {'prop': 'entity:contact:name'}}
            self.eq([('entity:name', 'bar'), ('entity:name', 'foo')], await core.callStorm(viewq, opts=opts))

            self.eq([], await alist(core.getLayer().iterPropIndxNids('newp', 'newp', 'newp')))

            # new getPropValues kwargs on the view stormlib: prefix/limit/member-type listing
            cq = '''
            $vals = ([])
            for $v in $genr { $vals.append($v) }
            return($vals)
            '''

            # prefix listing on a polymorphic property yields (membertype, value) tuples (main view)
            q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, valu=f, cmpr='^=')")
            self.sorteq([('title', 'faz'), ('title', 'foo')], await core.callStorm(q))

            # the limit caps the merged, de-duplicated stream
            q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, valu=f, cmpr='^=', limit=1)")
            self.len(1, await core.callStorm(q))

            # the member-type filter keeps / drops by poly member type
            q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, valu=f, cmpr='^=', type=title)")
            self.sorteq([('title', 'faz'), ('title', 'foo')], await core.callStorm(q))

            # poly results are (memberType, value) pairs; Optic autocomplete takes the value (index 1)
            self.sorteq(['faz', 'foo'], [item[1] for item in await core.callStorm(q)])

            q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, valu=f, cmpr='^=', type=newp)")
            self.eq([], await core.callStorm(q))

            # only the = and ^= comparators are accepted
            with self.raises(s_exc.BadArg):
                q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, valu=f, cmpr='~=')")
                await core.callStorm(q)

            # limit must be >= 1
            with self.raises(s_exc.BadArg):
                q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, valu=f, cmpr='^=', limit=0)")
                await core.callStorm(q)

            # without a valu, limit still applies but cmpr / type must not be silently ignored
            q = cq.replace('$genr', '$lib.view.get().getPropValues(doc:report:title, limit=1)')
            self.len(1, await core.callStorm(q))

            with self.raises(s_exc.BadArg):
                q = cq.replace('$genr', '$lib.view.get().getPropValues(doc:report:title, type=title)')
                await core.callStorm(q)

            with self.raises(s_exc.BadArg):
                q = cq.replace('$genr', "$lib.view.get().getPropValues(doc:report:title, cmpr='^=')")
                await core.callStorm(q)

            # comparator-aware getPropCount via the view stormlib
            await core.nodes('[ test:str=zebra test:str=zebu test:str=yak ]')
            self.eq(2, await core.callStorm("return($lib.view.get().getPropCount(test:str, valu=ze, cmpr='^='))"))
            self.eq(1, await core.callStorm("return($lib.view.get().getPropCount(test:str, valu=zebra, cmpr='='))"))

            with self.raises(s_exc.BadArg):
                await core.callStorm("return($lib.view.get().getPropCount(test:str, valu=ze, cmpr='range='))")

            # ^= counting works for a (polymorphic) secondary prop, summed per string member type
            self.eq(2, await core.callStorm("return($lib.view.get().getPropCount(doc:report:title, valu=f, cmpr='^='))"))

            # the type filter reaches getPropCount through the stormlib type kwarg
            await core.nodes('[ test:str=zebra :poly={[ test:int=7 ]} ]')
            self.eq(1, await core.callStorm("return($lib.view.get().getPropCount(test:str:poly, type=test:int))"))

    async def test_lib_stormtypes_cmdopts(self):
        pdef = {
            'name': 'foo',
            'desc': 'test',
            'version': '0.0.1',
            'modules': [
                {
                    'name': 'test',
                    'storm': 'function f(a) { return ($a) }',
                }
            ],
            'commands': [
                {
                    'name': 'test.cmdopts',
                    'cmdargs': (
                        ('foo', {}),
                        ('--bar', {'default': False, 'action': 'store_true'}),
                        ('--footime', {'default': False, 'type': 'time'}),
                        ('--choice', {'choices': ['choice00', 'choice01']}),
                    ),
                    'storm': '''
                        $lib.print($lib.len($cmdopts))
                        if ($lib.len($cmdopts) = 5) { $lib.print(foo) }

                        $set = $lib.set()
                        for ($name, $valu) in $cmdopts { $set.add($valu) }

                        if ($lib.len($set) = 5) { $lib.print(bar) }

                        if $cmdopts.bar { $lib.print(baz) }

                        if $cmdopts.footime { $lib.print($cmdopts.footime) }

                        if $cmdopts.choice { $lib.print($cmdopts.choice) }
                    '''
                },
                {
                    'name': 'test.setboom',
                    'cmdargs': [
                        ('foo', {}),
                        ('--bar', {'default': False, 'action': 'store_true'}),
                    ],
                    'storm': '''
                        $cmdopts.foo = hehe
                    '''
                },
                {
                    'name': 'test.runtsafety',
                    'cmdargs': [
                        ('foo', {}),
                    ],
                    'storm': '''
                        test:str=$cmdopts.foo
                    '''
                },
            ],
        }
        sadt = {
            'name': 'bar',
            'desc': 'test',
            'version': '0.0.1',
            'commands': [
                {
                    'name': 'test.badtype',
                    'cmdargs': [
                        ('--bar', {'type': 'notatype'}),
                    ],
                    'storm': '''
                        $cmdopts.foo = hehe
                    '''
                },
            ],
        }
        sadchoice = {
            'name': 'baz',
            'desc': 'test',
            'version': '0.0.1',
            'commands': [
                {
                    'name': 'test.badchoice',
                    'cmdargs': [
                        ('--baz', {'choices': 'newp'}),
                    ],
                    'storm': '''
                        $cmdopts.baz = hehe
                    '''
                },
            ],
        }
        async with self.getTestCore() as core:
            await core.addStormPkg(pdef)
            msgs = await core.stormlist('test.cmdopts hehe --bar --footime 20200101 --choice choice00')
            self.stormIsInPrint('foo', msgs)
            self.stormIsInPrint('bar', msgs)
            self.stormIsInPrint('baz', msgs)
            self.stormIsInPrint('choice00', msgs)
            self.stormIsInPrint('1577836800000', msgs)

            with self.raises(s_exc.BadArg):
                await core.nodes('test.cmdopts hehe --choice newp')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('test.setboom hehe --bar')

            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(sadt)

            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(sadchoice)

            nodes = await core.nodes('[ test:str=foo test:str=bar ] | test.runtsafety $node.repr()')
            self.len(4, nodes)
            ndefs = [n.ndef for n in nodes]
            exp = [('test:str', 'bar'),
                   ('test:str', 'bar'),
                   ('test:str', 'foo'),
                   ('test:str', 'foo')]
            self.sorteq(ndefs, exp)

    async def test_exit(self):
        async with self.getTestCore() as core:
            q = '[test:str=beep.sys] $lib.exit()'
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(0, nodes)

            q = '[test:str=beep.sys] $lib.exit(foo)'
            msgs = await core.stormlist(q)
            self.stormIsInWarn('foo', msgs)

            # Local callstorm behavior keeps the local exception
            import synapse.lib.stormctrl as s_ctrl
            with self.raises(s_ctrl.StormExit) as cm:
                q = '[test:str=beep.sys] $lib.exit(foo)'
                _ = await core.callStorm(q)
            self.eq(cm.exception.get('mesg'), 'foo')

            # Remote tests
            async with core.getLocalProxy() as prox:
                # No message is emitted
                q = '[test:str=beep.sys] $lib.exit()'
                msgs = await prox.storm(q).list()
                self.eq(('init', 'fini'), [m[0] for m in msgs])

                # A exception is raised but no message; this is
                # treated as a generic SynErr by the telepath client.
                q = '[test:str=beep.sys] $lib.exit()'
                with self.raises(s_exc.SynErr) as cm:
                    _ = await prox.callStorm(q)
                self.eq(cm.exception.get('mesg'), 'StormExit: ')
                self.eq(cm.exception.get('errx'), 'StormExit')

                # A warn is emitted
                q = '[test:str=beep.sys] $lib.exit(foo)'
                msgs = await prox.storm(q).list()
                self.stormIsInWarn('foo', msgs)

                # A exception is raised with the message
                q = '[test:str=beep.sys] $bar=baz $lib.exit(`foo {$bar}`)'
                with self.raises(s_exc.SynErr) as cm:
                    _ = await prox.callStorm(q)
                self.eq(cm.exception.get('mesg'), "StormExit: mesg='foo baz'")
                self.eq(cm.exception.get('errx'), 'StormExit')

    async def test_iter(self):
        async with self.getTestCore() as core:
            await self.agenlen(0, s_stormtypes.toiter(None, noneok=True))

            await core.nodes('[inet:ip=([4, 0])] [inet:ip=([4, 1])]')

            # explicit test for a pattern in some stormsvcs
            scmd = '''
            function add() {
                $x=$lib.set()
                inet:ip
                $x.add($node)
                fini { return($x) }
            }
            $y=$lib.set() $x=$add() for $n in $x { yield $n }
            '''
            nodes = await core.nodes(scmd)
            self.len(2, nodes)

            # set adds
            ret = await core.callStorm('$x=$lib.set() $y=(1,2,3) $x.adds($y) return($x)')
            self.eq({'1', '2', '3'}, ret)

            ret = await core.callStorm('$x=$lib.set() $y=({"foo": "1", "bar": "2"}) $x.adds($y) return($x)')
            self.eq({('foo', '1'), ('bar', '2')}, ret)

            ret = await core.nodes('$x=$lib.set() $x.adds(${inet:ip}) for $n in $x { yield $n }')
            self.len(2, ret)

            ret = await core.callStorm('$x=$lib.set() $x.adds((1,2,3)) return($x)')
            self.eq({'1', '2', '3'}, ret)

            ret = await core.callStorm('$x=$lib.set() $y=abcd $x.adds($y) return($x)')
            self.eq({'a', 'b', 'c', 'd'}, ret)

            # set rems
            ret = await core.callStorm('$x=$lib.set(1,2,3) $y=(1,2) $x.rems($y) return($x)')
            self.eq({'3'}, ret)

            scmd = '''
                $x=$lib.set()
                $y=({"foo": "1", "bar": "2"})
                $x.adds($y)
                $z=({"foo": "1"})
                $x.rems($z)
                return($x)
            '''
            ret = await core.callStorm(scmd)
            self.eq({('bar', '2')}, ret)

            ret = await core.callStorm('$x=$lib.set() $y=({"foo": "1", "bar": "2"}) $x.adds($y) return($x)')
            self.eq({('foo', '1'), ('bar', '2')}, ret)

            ret = await core.callStorm('$x=$lib.set(1,2,3) $x.rems((1,2)) return($x)')
            self.eq({'3'}, ret)

            ret = await core.callStorm('$x=$lib.set(a,b,c,d) $y=ab $x.rems($y) return($x)')
            self.eq({'d', 'c'}, ret)

            # str join
            ret = await core.callStorm('$x=(foo,bar,baz) $y=("-").join($x) return($y)')
            self.eq('foo-bar-baz', ret)

            ret = await core.callStorm('$y=("-").join((foo, bar, baz)) return($y)')
            self.eq('foo-bar-baz', ret)

            ret = await core.callStorm('$x=abcd $y=("-").join($x) return($y)')
            self.eq('a-b-c-d', ret)

    async def test_storm_lib_axon(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex

            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')
            # test out the stormlib axon API
            host, port = await core.addHttpsPort(0, host='127.0.0.1')

            opts = {'user': visi.iden, 'vars': {'port': port}}
            wget = '''
               $url = `https://visi:secret@127.0.0.1:{$port}/api/v3/healthcheck`
               return($lib.axon.wget($url, ssl=({"verify": false})))
           '''
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(wget, opts=opts)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('for $x in $lib.axon.list() { $lib.print($x) }', opts=opts)

            # test wget runtsafe / per-node / per-node with cmdopt
            nodes = await core.nodes(f'wget --no-ssl-verify https://127.0.0.1:{port}/api/v3/active')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'inet:urlfile')

            nodes = await core.nodes(f'inet:url=https://127.0.0.1:{port}/api/v3/active | wget --no-ssl-verify')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'inet:urlfile')

            q = f'inet:urlfile:url=https://127.0.0.1:{port}/api/v3/active | wget --no-ssl-verify :url'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'inet:urlfile')

            # check that the file name got set...
            q = f'wget --no-ssl-verify https://127.0.0.1:{port}/api/v3/active | -> file:bytes +:name=active'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'file:bytes')
            sha256, size, created = nodes[0].get('sha256')[1], nodes[0].get('size')[1], nodes[0].get('.created')

            items = await core.callStorm('$x=() for $i in $lib.axon.list() { $x.append($i) } return($x)')
            self.eq([(0, sha256, size)], items)

            # test $lib.axon.del()
            delopts = {'user': visi.iden, 'vars': {'sha256': sha256}}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('$lib.axon.del($sha256)', opts=delopts)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('$lib.axon.dels(($sha256,))', opts=delopts)
            with self.raises(s_exc.BadArg):
                await core.callStorm('$lib.axon.dels(newp)')
            delopts = {'vars': {'sha256': sha256}}
            self.eq((True, False), await core.callStorm('return($lib.axon.dels(($sha256, $sha256)))', opts=delopts))
            self.false(await core.callStorm('return($lib.axon.del($sha256))', opts=delopts))

            items = await core.callStorm('$x=() for $i in $lib.axon.list() { $x.append($i) } return($x)')
            self.len(0, items)

            msgs = await core.stormlist(f'wget --no-ssl-verify https://127.0.0.1:{port}/api/v3/newp')
            self.stormIsInWarn('HTTP code 404', msgs)

            self.len(1, await core.callStorm('$x=() for $i in $lib.axon.list() { $x.append($i) } return($x)'))

            size, sha256 = await core.callStorm('return($lib.axon.put($buf))', opts={'vars': {'buf': b'foo'}})

            items = await core.callStorm('$x=() for $i in $lib.axon.list() { $x.append($i) } return($x)')
            self.len(2, items)
            self.eq((2, sha256, size), items[1])

            items = await core.callStorm('$x=() for $i in $lib.axon.list(2) { $x.append($i) } return($x)')
            self.eq([(2, sha256, size)], items)

            # test request timeout
            async def timeout(self):
                await asyncio.sleep(2)

            with mock.patch.object(s_httpapi.ActiveV3, 'get', timeout):
                msgs = await core.stormlist(f'wget --no-ssl-verify https://127.0.0.1:{port}/api/v3/active --timeout 1')
                self.stormIsInWarn('TimeoutError', msgs)

            await visi.addRule((True, ('axon', 'upload')))
            resp = await core.callStorm(wget, opts=opts)
            self.true(resp['ok'])

            opts = {'vars': {'linesbuf': linesbuf, 'jsonsbuf': jsonsbuf, 'asdfbuf': b'asdf'}}
            asdfitem = await core.callStorm('return($lib.axon.put($asdfbuf))', opts=opts)
            linesitem = await core.callStorm('return($lib.axon.put($linesbuf))', opts=opts)
            jsonsitem = await core.callStorm('return($lib.axon.put($jsonsbuf))', opts=opts)

            opts = {'vars': {'sha256': asdfitem[1]}}
            self.eq(('asdf',), await core.callStorm('''
                $items = ()
                for $item in $lib.axon.readlines($sha256) { $items.append($item) }
                return($items)
            ''', opts=opts))

            opts = {'vars': {'sha256': linesitem[1]}}
            self.eq(('vertex.link', 'woot.com'), await core.callStorm('''
                $items = ()
                for $item in $lib.axon.readlines($sha256) { $items.append($item) }
                return($items)
            ''', opts=opts))

            opts = {'vars': {'sha256': jsonsitem[1]}}
            self.eq(({'fqdn': 'vertex.link'}, {'fqdn': 'woot.com'}), await core.callStorm('''
                $items = ()
                for $item in $lib.axon.jsonlines($sha256) { $items.append($item) }
                return($items)
            ''', opts=opts))

            async def waitlist():
                items = await core.callStorm('''
                    $x=()
                    for $i in $lib.axon.list(2, wait=(true), timeout=1) {
                        $x.append($i)
                    }
                    return($x)
                ''')
                return items
            task = core.schedCoro(waitlist())
            await asyncio.sleep(0.1)
            await (await core.getAxon()).put(b'visi')
            items = await task
            self.len(6, items)
            self.eq(items[5][1], 'e45bbb7e03acacf4d1cca4c16af1ec0c51d777d10e53ed3155bd3d8deb398f3f')

            data = '''John,Doe,120 jefferson st.,Riverside, NJ, 08075
Jack,McGinnis,220 hobo Av.,Phila, PA,09119
"John ""Da Man""",Repici,120 Jefferson St.,Riverside, NJ,08075
Stephen,Tyler,"7452 Terrace ""At the Plaza"" road",SomeTown,SD, 91234
,Blankman,,SomeTown, SD, 00298
"Joan ""the bone"", Anne",Jet,"9th, at Terrace plc",Desert City,CO,00123
Bob,Smith,Little House at the end of Main Street,Gomorra,CA,12345'''
            size, sha256 = await (await core.getAxon()).put(data.encode())
            sha256 = s_common.ehex(sha256)
            q = '''
            $genr = $lib.axon.csvrows($sha256)
            for $row in $genr {
                $lib.fire(csvrow, row=$row)
            }
            '''
            msgs = await core.stormlist(q, opts={'vars': {'sha256': sha256}})
            rows = [m[1].get('data').get('row') for m in msgs if m[0] == 'storm:fire']
            self.len(7, rows)
            for row in rows:
                self.len(6, row)
            names = [row[0] for row in rows]
            self.len(7, names)
            self.isin('', names)
            self.isin('Bob', names)
            self.isin('John "Da Man"', names)

            data = '''foo\tbar\tbaz
words\tword\twrd'''
            size, sha256 = await (await core.getAxon()).put(data.encode())
            sha256 = s_common.ehex(sha256)
            # Note: The tab delimiter in the query here is double quoted
            # so that we decode it in the Storm parser.
            q = '''
            $genr = $lib.axon.csvrows($sha256, delimiter="\\t")
            for $row in $genr {
                $lib.fire(csvrow, row=$row)
            }
            '''
            msgs = await core.stormlist(q, opts={'vars': {'sha256': sha256}})
            rows = [m[1].get('data').get('row') for m in msgs if m[0] == 'storm:fire']
            self.eq(rows, [['foo', 'bar', 'baz'], ['words', 'word', 'wrd']])

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.metrics())', opts={'user': visi.iden})

            self.eq({
                'file:count': 9,
                'size:bytes': 646,
            }, await core.callStorm('return($lib.axon.metrics())'))

            bin_buf = b'\xbb/$\xc0A\xf1\xbf\xbc\x00_\x82v4\xf6\xbd\x1b'
            binsize, bin256 = await (await core.getAxon()).put(bin_buf)

            opts = {'vars': {'sha256': s_common.ehex(bin256)}}
            with self.raises(s_exc.BadDataValu):
                self.eq('', await core.callStorm('''
                    $items = ()
                    for $item in $lib.axon.readlines($sha256, errors=(null)) {
                        $items.append($item)
                    }
                    return($items)
                ''', opts=opts))

            self.eq(('/$A\x00_v4\x1b',), await core.callStorm('''
                $items = ()
                for $item in $lib.axon.readlines($sha256, errors=ignore) { $items.append($item) }
                return($items)
            ''', opts=opts))

            # Upload some test data
            data = b'foobarbaz'
            sha256 = hashlib.sha256(data).hexdigest()
            await (await core.getAxon()).put(data)

            # raise an exception if axon.put is called
            def axonput(*args, **kwargs):
                raise Exception('newp')

            with mock.patch.object(s_axon.Axon, 'put', axonput):
                # This doesn't raise because the data is already in the axon
                opts = {'vars': {'byts': data}}
                (size, _sha256) = await core.callStorm('return($lib.axon.put($byts))', opts=opts)
                self.eq(size, len(data))
                self.eq(_sha256, sha256)

                # This does raise because the data isn't already in the axon.
                # the axon is reached via a telepath proxy, so a non-synapse
                # exception comes back wrapped as a SynErr.
                with self.raises(s_exc.SynErr) as exc:
                    data = b'newp'
                    opts = {'vars': {'byts': data}}
                    await core.callStorm('return($lib.axon.put($byts))', opts=opts)

                self.eq('newp', exc.exception.get('mesg'))

    async def test_storm_lib_axon_perms(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex

            mainview = await core.callStorm('return($lib.view.get().iden)')
            forkview = await core.callStorm('return($lib.view.get().fork().iden)')

            mainlayr = core.getView(mainview).layers[0].iden

            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            host, port = await core.addHttpsPort(0, host='127.0.0.1')
            core.addHttpApi('/api/v0/test', s_test.HttpReflector, {'cell': core})
            url = f'https://visi:secret@127.0.0.1:{port}/api/v0/test'

            async def _addfile():
                async with await (await core.getAxon()).upload() as fd:
                    await fd.write(b'{"foo": "bar"}')
                    return await fd.save()

            size, sha256 = await _addfile()

            opts = {'user': visi.iden, 'vars': {'url': url, 'sha256': s_common.ehex(sha256)}}

            # wget

            scmd = 'return($lib.axon.wget($url, ssl=({"verify": false})).code)'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'upload')))
            self.eq(200, await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'upload')))

            # wput, and inet.http.post with a sha256 field, which sends the
            # same file from the axon: reading the file and sending it out to
            # a URL are separate capabilities, and both are required

            needget = f'User {visi.name!r} ({visi.iden}) must have permission axon.get'
            needwput = f'User {visi.name!r} ({visi.iden}) must have permission axon.wput'

            wput = 'return($lib.axon.wput($sha256, $url, method=post, ssl=({"verify": false})).code)'
            post = '''
                $field = ({"name": "f", "sha256": $sha256, "filename": "f.json"})
                return($lib.inet.http.post($url, fields=([$field]), ssl=({"verify": false})).code)
            '''

            for scmd in (wput, post):

                with self.raises(s_exc.AuthDeny) as exc:
                    await core.callStorm(scmd, opts=opts)
                self.eq(exc.exception.get('mesg'), needget)

                await visi.addRule((True, ('axon', 'get')))
                with self.raises(s_exc.AuthDeny) as exc:
                    await core.callStorm(scmd, opts=opts)
                self.eq(exc.exception.get('mesg'), needwput)
                await visi.delRule((True, ('axon', 'get')))

                await visi.addRule((True, ('axon', 'wput')))
                with self.raises(s_exc.AuthDeny) as exc:
                    await core.callStorm(scmd, opts=opts)
                self.eq(exc.exception.get('mesg'), needget)

                await visi.addRule((True, ('axon', 'get')))
                self.eq(200, await core.callStorm(scmd, opts=opts))
                await visi.delRule((True, ('axon', 'get')))
                await visi.delRule((True, ('axon', 'wput')))

            # urlfile

            opts['view'] = mainview
            scmd = 'yield $lib.axon.urlfile($url, ssl=({"verify": false})) return($node)'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'upload')))
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('node', 'add', 'file:bytes')), gateiden=mainlayr)
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('node', 'add', 'inet:urlfile')), gateiden=mainlayr)
            self.nn(await core.callStorm(scmd, opts=opts))

            # won't work in another view
            opts['view'] = forkview
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            opts.pop('view')

            await visi.delRule((True, ('axon', 'upload')))

            # del

            scmd = 'return($lib.axon.del($sha256))'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'del')))
            self.true(await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'del')))
            await _addfile()

            # dels

            scmd = 'return($lib.axon.dels(($sha256,)))'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'del')))
            self.eq([True], await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'del')))
            await _addfile()

            # list

            scmd = '$x=(null) for $x in $lib.axon.list() { } return($x)'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'has')))
            self.nn(await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'has')))

            # readlines

            scmd = '$x=(null) for $x in $lib.axon.readlines($sha256) { } return($x)'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'get')))
            self.nn(await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'get')))

            # jsonlines

            scmd = '$x=(null) for $x in $lib.axon.jsonlines($sha256) { } return($x)'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'get')))
            self.nn(await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'get')))

            # csvrows

            scmd = '$x=(null) for $x in $lib.axon.csvrows($sha256) { } return($x)'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'get')))
            self.nn(await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'get')))

            # metrics

            scmd = 'return($lib.axon.metrics())'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(scmd, opts=opts)

            await visi.addRule((True, ('axon', 'has')))
            self.nn(await core.callStorm(scmd, opts=opts))
            await visi.delRule((True, ('axon', 'has')))

    async def test_storm_lib_export(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex
            await core.nodes('[inet:dns:a=(vertex.link, 1.2.3.4)]')
            size, sha256 = await core.callStorm('return( $lib.export.toaxon(${.created}) )')
            byts = b''.join([b async for b in (await core.getAxon()).get(s_common.uhex(sha256))])
            self.isin(b'vertex.link', byts)

            with self.raises(s_exc.BadArg):
                await core.callStorm('return( $lib.export.toaxon(${.created}, (bad, opts,)) )')

    async def test_storm_nodes_edges(self):

        async with self.getTestCore() as core:

            nid = await core.callStorm('[ ind:industry=* ] return($node.nid)')

            opts = {'vars': {'nid': nid}}

            nodes = await core.nodes('[ inet:ip=1.2.3.4 ] $node.addEdge(refs, $nid) -(refs)> ind:industry', opts=opts)
            self.eq(nodes[0].intnid(), nid)

            nodes = await core.nodes('ind:industry for ($verb, $n2nid) in $node.edges(reverse=(1)) { -> { yield $n2nid } }')
            self.len(1, nodes)
            self.eq('inet:ip', nodes[0].ndef[0])

            nodes = await core.nodes('ind:industry for ($verb, $n2nid) in $node.edges(reverse=(0)) { -> { yield $n2nid } }')
            self.len(0, nodes)

            nodes = await core.nodes('inet:ip=1.2.3.4 for ($verb, $n2nid) in $node.edges(reverse=(1)) { -> { yield $n2nid } }')
            self.len(0, nodes)

            nodes = await core.nodes('inet:ip=1.2.3.4 for ($verb, $n2nid) in $node.edges() { -> { yield $n2nid } }')
            self.len(1, nodes)
            self.eq('ind:industry', nodes[0].ndef[0])

            nodes = await core.nodes('[ inet:ip=1.2.3.4 ] $node.delEdge(refs, $nid) -(refs)> ind:industry', opts=opts)
            self.len(0, nodes)

            with self.raises(s_exc.BadArg):
                await core.nodes('ind:industry $node.addEdge(refs, bar)')

            with self.raises(s_exc.BadArg):
                await core.nodes('ind:industry $node.delEdge(refs, bar)')

            fakenid = 0xdeadbeefcafebabe
            with self.raises(s_exc.BadArg):
                await core.nodes(f'ind:industry $node.addEdge(refs, {fakenid})')

            with self.raises(s_exc.BadArg):
                await core.nodes(f'ind:industry $node.delEdge(refs, {fakenid})')

            q = 'ind:industry $dest = {[ inet:ip=5.6.7.8 ]} { $node.addEdge(refs, $dest) }'
            await core.nodes(q)
            nodes = await core.nodes('ind:industry -(refs)> inet:ip=5.6.7.8')
            self.len(1, nodes)

            q = 'ind:industry $dest = {[ inet:ip=5.6.7.8 ]} { $node.delEdge(refs, $dest) }'
            await core.nodes(q)
            nodes = await core.nodes('ind:industry -(refs)> inet:ip=5.6.7.8')
            self.len(0, nodes)

    async def test_storm_layer_lift(self):

        async with self.getTestCore() as core:

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            q = '[ ou:org=* :name=foobar +#hehe ] $node.data.set(foo, bar) return($node.nid)'
            basenid = await core.callStorm(q)

            opts = {'view': viewiden}
            nodenid = await core.callStorm('''
                [ ou:org=* :name=foobar +#hehe ]
                $node.data.set(foo, bar)
                return($node.nid)
            ''', opts=opts)

            nodenid2 = await core.callStorm('[test:str=yup] $node.data.set(foo, yup) return ($node.nid)',
                                             opts=opts)

            self.len(2, await core.nodes('ou:org +:name=foobar +#hehe', opts=opts))

            nodes = await core.nodes('yield $lib.layer.get().liftByNodeData(foo)', opts=opts)
            self.len(2, nodes)
            self.eq(set((nodenid, nodenid2)), {node.intnid() for node in nodes})

            nodes = await core.nodes('yield $lib.layer.get().liftByNodeData(foo)')
            self.len(1, nodes)
            self.eq(nodes[0].intnid(), basenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByProp(ou:org)', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByProp(ou:org:name, foobar)', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByProp(ou:org:name, foo, "^=")', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByProp(".created")', opts=opts)
            self.len(2, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByProp(".created", now, "<=")', opts=opts)
            self.len(2, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByTag(hehe)', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            nodes = await core.nodes('yield $lib.layer.get().liftByTag(hehe, ou:org)', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].intnid(), nodenid)

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('yield $lib.layer.get().liftByProp(newp)', opts=opts)

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('yield $lib.layer.get().liftByProp(".newp")', opts=opts)

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('yield $lib.layer.get().liftByTag(newp, newp)', opts=opts)

            # Comparators are validated
            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('yield $lib.layer.get().liftByProp(ou:org:name, foo, "^#$%@")', opts=opts)

            # Type safety still matters
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('yield $lib.layer.get().liftByProp(ou:org, not_a_guid)', opts=opts)

    async def test_stormtypes_number(self):

        async with self.getTestCore() as core:

            with self.raises(s_exc.BadCast):
                s_stormtypes.Number('beepbeep')

            huge = s_stormtypes.Number(1.23)

            self.eq(huge, 1.23)
            self.ne(huge, 'foo')
            self.lt(huge, 2.34)
            self.eq(huge + 2.34, 3.57)
            self.eq(huge - 0.23, 1.0)
            self.eq(huge * 1.0, 1.23)
            self.eq(huge / 1.0, 1.23)
            self.eq(huge % 1.0, 0.23)
            self.eq(huge ** 2, 1.5129)
            self.eq(huge ** 2.0, 1.5129)
            self.eq(huge ** s_stormtypes.Number(2), 1.5129)
            self.eq(huge, float(huge))

            with self.assertRaises(TypeError):
                self.lt(huge, 'foo')

            with self.assertRaises(TypeError):
                huge + 'foo'

            with self.assertRaises(TypeError):
                huge - 'foo'

            with self.assertRaises(TypeError):
                huge * 'foo'

            with self.assertRaises(TypeError):
                huge / 'foo'

            with self.assertRaises(TypeError):
                huge ** 'foo'

            with self.assertRaises(TypeError):
                huge % 'foo'

            self.eq(15.0, await core.callStorm('return($lib.math.number(0xf))'))
            self.eq(15.0, await core.callStorm('return($lib.math.number($lib.math.number(0xf)))'))
            self.eq(1.23, await core.callStorm('return($lib.math.number(1.23).tofloat())'))
            self.eq('1.23', await core.callStorm('return($lib.math.number(1.23).tostr())'))
            self.eq(1, await core.callStorm('return($lib.math.number(1.23).toint())'))
            self.eq(2, await core.callStorm('return($lib.math.number(1.23).toint(rounding=ROUND_UP))'))

            with self.raises(s_exc.BadCast):
                await core.callStorm('return($lib.math.number((null)))')
            with self.raises(s_exc.BadCast):
                await core.callStorm('return($lib.math.number(newp))')

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('return($lib.math.number(1.23).toint(rounding=NEWP))')

            self.eq(0.0123, await core.callStorm('return($lib.math.number(1.23).scaleb(-2))'))

            msgs = await core.stormlist('$lib.print((1.23))')
            self.eq(msgs[1][1]['mesg'], '1.23')

            q = '''
            [ inet:fqdn=foo.com ]
            $foo = (1.23)
            $bar = $node
            [ entity:contact=(test, $foo, $bar) ]
            '''
            self.len(2, await core.nodes(q))

            valu = '1.000000000000000000001'

            await core.addTagProp('_huge', ('hugenum', {}), {})

            await core.addFormProp('test:str', '_hugearray', ('hugenum', {}), {'array': {'uniq': False, 'sorted': False}})

            nodes = await core.nodes(f'[econ:balance=* :amount=({valu})]')
            self.propeq(nodes[0], 'amount', valu)

            nodes = await core.nodes(f'econ:balance:amount=({valu})')
            self.len(1, nodes)

            nodes = await core.nodes(f'[test:hugenum=({valu})]')
            self.eq(nodes[0].ndef[1], valu)

            nodes = await core.nodes(f'test:hugenum=({valu})')
            self.len(1, nodes)

            nodes = await core.nodes(f'econ:balance:amount +:amount=({valu})')
            self.len(1, nodes)

            nodes = await core.nodes(f'[test:str=foo +#foo:_huge=({valu})]')
            self.len(1, nodes)
            self.eq(nodes[0].getTagProp('foo', '_huge'), valu)

            nodes = await core.nodes(f'#foo:_huge=({valu})')
            self.len(1, nodes)

            nodes = await core.nodes(f'test:str#foo:_huge=({valu})')
            self.len(1, nodes)

            nodes = await core.nodes(f'[test:str=bar :_hugearray=(({valu}), ({valu}))]')
            self.len(1, nodes)
            self.propeq(nodes[0], '_hugearray', [valu, valu])

            nodes = await core.nodes(f'test:str:_hugearray*[=({valu})]')
            self.len(2, nodes)

    async def test_storm_stor_readonly(self):
        async with self.getTestCore() as core:
            udef = await core.addUser('user')
            user = udef.get('iden')

            q = '$user=$lib.auth.users.get($iden) $user.name = $newname'
            msgs = await core.stormlist(q, opts={'readonly': True,
                                                 'vars': {
                                                     'iden': user,
                                                     'newname': 'oops'
                                                 }})

            self.stormIsInErr('Setting name on auth:user is not marked readonly safe.', msgs)

            q = '$r = $lib.random.generator() $r.seed = ({"foo": "bar"})'
            with self.raises(s_exc.IsReadOnly) as cm:
                await core.callStorm(q, opts={'readonly': True})

            self.eq("{'foo': 'bar'}", cm.exception.get('valu'))

            q = 'function f(i as syn:tag) { $r = $lib.random.generator() $r.seed = $i return() } $f(foo.bar)'
            with self.raises(s_exc.IsReadOnly) as cm:
                await core.callStorm(q, opts={'readonly': True})

            self.eq('foo.bar', cm.exception.get('valu'))

            q = '$r = $lib.random.generator() $r.seed = foo'
            with self.raises(s_exc.IsReadOnly) as cm:
                await core.callStorm(q, opts={'readonly': True})

            self.eq('foo', cm.exception.get('valu'))

            mesg = 'Storm runtime is in readonly mode, cannot create or edit nodes and other graph data.'

            q = '$user=$lib.auth.users.get($iden) $user.profile.foo = bar'
            msgs = await core.stormlist(q, opts={'readonly': True,
                                                 'vars': {'iden': user}})

            self.stormIsInErr(mesg, msgs)

            q = '$user=$lib.auth.users.get($iden) $user.vars.foo = bar'
            msgs = await core.stormlist(q, opts={'readonly': True,
                                                 'vars': {'iden': user}})

            self.stormIsInErr(mesg, msgs)

            q = '$lib.debug=(true) return($lib.debug)'
            debug = await core.callStorm(q, opts={'readonly': True,
                                                  'vars': {'iden': user}})
            self.true(debug)

            await core.callStorm('[inet:fqdn=foo]')

            q = '''
                $user=$lib.auth.users.get($iden)
                inet:fqdn=foo
                $user.vars.foo = bar
            '''
            msgs = await core.stormlist(q, opts={'readonly': True, 'vars': {'iden': user}})
            self.stormIsInErr(mesg, msgs)

            q = '$lib.pkg.add(({}))'
            msgs = await core.stormlist(q, opts={'readonly': True, 'vars': {'iden': user}})
            self.stormIsInErr('$lib.pkg.add() is not marked readonly safe.', msgs)

    async def test_storm_view_counts(self):

        async with self.getTestCore() as core:

            await core.addTagProp('_score', ('int', {}), {})

            view2 = await core.view.fork()
            forkopts = {'view': view2['iden']}

            q = '''[
                inet:ip=([4, 1])
                inet:ip=([4, 2])
                inet:ip=([4, 3])
                :asn=4

                (ou:org=*
                 ou:org=*
                 :names=(foo, bar))

                +#foo:_score=2

                (test:hasiface=1 :size=1 :names=(foo, one))
                (test:hasiface2=2 :size=2 :names=(foo, two))
            ]'''
            await core.nodes(q)

            q = '''[
                inet:ip=([4, 4])
                inet:ip=([4, 5])
                inet:ip=([4, 6])
                :asn=4

                (ou:org=*
                 ou:org=*
                 :names=(foo, bar))

                +#foo:_score=2

                (test:hasiface=3 :size=2 :names=(foo, bar))
                (test:hasiface2=4 :size=4 :names=(foo, baz))
            ]'''
            await core.nodes(q, opts=forkopts)

            q = 'return($lib.view.get().getPropCount(inet:ip:asn))'
            self.eq(6, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(test:interface:size))'
            self.eq(4, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(test:interface:size, valu=2))'
            self.eq(2, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(inet:ip:asn, valu=1))'
            self.eq(0, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(inet:ip:place:loc, valu=1))'
            self.eq(0, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(inet:ip:asn, valu=4))'
            self.eq(6, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(inet:ip, valu=([4, 1])))'
            self.eq(1, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropCount(ou:org:names, valu=(foo, bar)))'
            self.eq(4, await core.callStorm(q, opts=forkopts))

            with self.raises(s_exc.NoSuchProp):
                q = 'return($lib.view.get().getPropCount(newp, valu=1))'
                await core.callStorm(q, opts=forkopts)

            with self.raises(s_exc.NoSuchProp):
                q = 'return($lib.view.get().getPropCount(inet:ipv4))'
                await core.callStorm(q, opts=forkopts)

            q = 'return($lib.view.get().getPropArrayCount(ou:org:names))'
            self.eq(8, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropArrayCount(ou:org:names, valu=foo))'
            self.eq(4, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropArrayCount(test:interface:names))'
            self.eq(8, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropArrayCount(test:interface:names, valu=one))'
            self.eq(1, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getPropArrayCount(test:interface:names, valu=foo))'
            self.eq(4, await core.callStorm(q, opts=forkopts))

            with self.raises(s_exc.NoSuchProp):
                q = 'return($lib.view.get().getPropArrayCount(newp, valu=1))'
                await core.callStorm(q, opts=forkopts)

            with self.raises(s_exc.BadTypeValu):
                q = 'return($lib.view.get().getPropArrayCount(inet:ip, valu=([4, 1])))'
                await core.callStorm(q, opts=forkopts)

            q = 'return($lib.view.get().getTagPropCount(foo, _score))'
            self.eq(10, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getTagPropCount(foo, _score, valu=2))'
            self.eq(10, await core.callStorm(q, opts=forkopts))

            q = 'return($lib.view.get().getTagPropCount(foo, _score, form=ou:org, valu=2))'
            self.eq(4, await core.callStorm(q, opts=forkopts))

            with self.raises(s_exc.NoSuchTagProp):
                q = 'return($lib.view.get().getTagPropCount(foo, newp, valu=2))'
                await core.callStorm(q, opts=forkopts)

    async def test_view_quorum(self):

        async with self.getTestCore() as core:

            root = core.auth.rootuser
            visi = await core.auth.addUser('visi')
            newp = await core.auth.addUser('newp')

            await visi.addRule((True, ('view', 'fork')))
            await visi.addRule((True, ('view', 'read')))

            await newp.addRule((True, ('view', 'fork')))
            await newp.addRule((True, ('view', 'read')))

            ninjas = await core.auth.addRole('ninjas')

            with self.raises(s_exc.BadState):
                core.getView().reqParentQuorum()

            vdef = await core.getView().fork()
            with self.raises(s_exc.BadState):
                core.getView(vdef['iden']).reqParentQuorum()

            with self.raises(s_exc.AuthDeny):
                opts = {'user': visi.iden, 'vars': {'role': ninjas.iden}}
                await core.callStorm('return($lib.view.get().set(quorum, ({"count": 1, "roles": [$role]})))', opts=opts)

            # setting a quorum validates the whole view def, so a view which
            # carries a desc must still be able to have a quorum set on it.
            await core.callStorm('$lib.view.get().set(desc, "the default view")')

            opts = {'vars': {'role': ninjas.iden}}
            quorum = await core.callStorm('return($lib.view.get().set(quorum, ({"count": 1, "roles": [$role]})))', opts=opts)

            self.eq('the default view', core.getView().info.get('desc'))

            # coverage mop up for edge cases...
            with self.raises(s_exc.CantMergeView):
                await core.getView(vdef['iden']).mergeAllowed()

            await core.getView(vdef['iden']).detach()

            fork00 = await core.callStorm('return($lib.view.get().fork().iden)')

            with self.raises(s_exc.BadState):
                await core.callStorm('$lib.view.get().setMergeComment("that doesnt exist")', opts={'user': root.iden, 'view': fork00})

            msgs = await core.stormlist('[ inet:fqdn=vertex.link ]', opts={'view': fork00})
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('inet:fqdn')
            self.len(0, nodes)

            with self.raises(s_exc.SynErr):
                await core.callStorm('$lib.view.get().merge()', opts={'view': fork00})

            with self.raises(s_exc.BadState):
                core.getView(fork00).reqValidVoter(visi.iden)

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('$lib.view.get().setMergeRequest()', opts={'user': visi.iden, 'view': fork00})

            merge = await core.callStorm('return($lib.view.get().setMergeRequest(comment=woot))', opts={'view': fork00})
            self.nn(merge['iden'])
            self.nn(merge['created'])
            self.eq(merge['comment'], 'woot')
            self.eq(merge['creator'], core.auth.rootuser.iden)
            self.none(merge.get('updated'))

            merging = 'return($lib.view.get().getMergingViews()) '

            self.eq([fork00], await core.callStorm(merging))

            with self.raises(s_exc.AuthDeny):
                core.getView(fork00).reqValidVoter(root.iden)

            await core.callStorm('$lib.view.get().setMergeComment("mergin some dataaz")', opts={'view': fork00})

            merge = await core.callStorm('return($lib.view.get().getMergeRequest())', opts={'view': fork00})
            self.nn(merge['iden'])
            self.nn(merge['created'])
            self.nn(merge['updated'])
            self.gt(merge['updated'], merge['created'])
            self.eq(merge['comment'], 'mergin some dataaz')
            self.eq(merge['creator'], core.auth.rootuser.iden)

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('$lib.view.get().setMergeVote()', opts={'view': fork00})

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('$lib.view.get().setMergeVote()', opts={'user': visi.iden, 'view': fork00})

            await visi.grant(ninjas.iden)
            await newp.grant(ninjas.iden)

            opts = {'user': visi.iden, 'view': fork00}
            vote = await core.callStorm('return($lib.view.get().setMergeVote(approved=(false), comment=fixyourstuff))', opts=opts)
            self.nn(vote['offset'])
            self.nn(vote['created'])
            self.false(vote['approved'])
            self.eq(vote['user'], visi.iden)
            self.eq(vote['comment'], 'fixyourstuff')

            forkview = core.getView(fork00)

            with self.raises(s_exc.BadState):
                await core.callStorm('$lib.view.get().setMergeVoteComment("wait that doesnt exist")', opts={'view': fork00, 'user': newp.iden})

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('$lib.view.get().setMergeComment("no wait you cant do that")', opts={'view': fork00, 'user': newp.iden})

            await core.callStorm('$lib.view.get().setMergeVoteComment("no really, fix your stuff")', opts=opts)
            votes = [vote async for vote in forkview.getMergeVotes()]
            self.len(1, votes)
            self.eq(votes[0]['comment'], 'no really, fix your stuff')
            self.nn(votes[0]['updated'])
            self.gt(votes[0]['updated'], votes[0]['created'])

            opts = {'user': newp.iden, 'view': fork00}
            vote = await core.callStorm('return($lib.view.get().setMergeVote())', opts=opts)
            self.nn(vote['offset'])
            self.nn(vote['created'])
            self.true(vote['approved'])
            self.eq(vote['user'], newp.iden)

            summary = await core.callStorm('return($lib.view.get().getMergeRequestSummary())', opts={'view': fork00})
            self.nn(summary['merge'])
            self.nn(summary['quorum'])
            self.nn(summary['offset'])
            self.len(2, summary['votes'])
            self.false(summary['merging'])

            with self.raises(s_exc.AuthDeny):
                opts = {'user': newp.iden, 'view': fork00, 'vars': {'visi': visi.iden}}
                await core.callStorm('return($lib.view.get().delMergeVote(useriden=$visi))', opts=opts)

            # removing the last veto triggers the merge
            opts = {'user': visi.iden, 'view': fork00}
            await core.callStorm('return($lib.view.get().delMergeVote())', opts=opts)

            self.true(forkview.merging)
            self.true(forkview.layers[0].readonly)

            self.true(await forkview.waitfini(timeout=12))

            self.none(core.getView(fork00))
            nodes = await core.nodes('inet:fqdn')
            self.len(2, nodes)

            # previously successful merges
            self.len(1, await core.callStorm('$list = ([]) for $merge in $lib.view.get().getMerges() { $list.append($merge) } fini { return($list) }'))

            # current open merge requests
            self.eq([], await core.callStorm(merging))

            # test out the delMergeRequest logic / cleanup
            forkdef = await core.getView().fork()

            fork = core.getView(forkdef.get('iden'))

            opts = {'view': fork.iden}
            self.nn(await core.callStorm('return($lib.view.get().setMergeRequest())', opts=opts))
            self.eq([fork.iden], await core.callStorm(merging))

            # confirm that you may re-parent to a view with a merge request
            layr = await core.addLayer()
            vdef = await core.addView({'layers': (layr['iden'],)})
            await core.getView(vdef['iden']).setViewInfo('parent', fork.iden)

            opts = {'view': fork.iden, 'user': visi.iden}
            self.nn(await core.callStorm('return($lib.view.get().setMergeVote(approved=(false)))', opts=opts))
            self.len(1, [vote async for vote in fork.getMergeVotes()])

            opts = {'view': fork.iden}
            self.nn(await core.callStorm('return($lib.view.get().delMergeRequest())', opts=opts))
            self.len(0, [vote async for vote in fork.getMergeVotes()])

            self.eq([], await core.callStorm(merging))

            # test coverage for beholder progress events...
            forkdef = await core.getView().fork()
            fork = core.getView(forkdef.get('iden'))

            opts = {'view': fork.iden}
            await core.stormlist('[ inet:ip=1.2.3.0/20 ]', opts=opts)
            await core.callStorm('return($lib.view.get().setMergeRequest())', opts=opts)

            self.eq([fork.iden], await core.callStorm(merging))

            nevents = 8
            if s_common.envbool('SYNDEV_NEXUS_REPLAY'):
                # view:merge:vote:set fires twice
                nevents += 1
            waiter = core.waiter(nevents, 'cell:beholder')

            opts = {'view': fork.iden, 'user': visi.iden}
            await core.callStorm('return($lib.view.get().setMergeVote())', opts=opts)

            msgs = await waiter.wait(timeout=12)
            self.eq(msgs[0][1]['event'], 'view:merge:vote:set')
            self.eq(msgs[0][1]['info']['vote']['user'], visi.iden)

            self.eq(msgs[1][1]['event'], 'view:merge:init')
            self.eq(msgs[1][1]['info']['merge']['creator'], core.auth.rootuser.iden)
            self.eq(msgs[1][1]['info']['votes'][0]['user'], visi.iden)

            self.eq(msgs[-2][1]['info']['merge']['creator'], core.auth.rootuser.iden)
            self.eq(msgs[-2][1]['event'], 'view:merge:prog')
            self.eq(msgs[-2][1]['info']['merge']['creator'], core.auth.rootuser.iden)
            self.eq(msgs[-2][1]['info']['votes'][0]['user'], visi.iden)

            self.eq(msgs[-1][1]['event'], 'view:merge:fini')
            self.eq(msgs[-1][1]['info']['merge']['creator'], core.auth.rootuser.iden)
            self.eq(msgs[-1][1]['info']['votes'][0]['user'], visi.iden)

            self.eq([], await core.callStorm(merging))

            # merge a view with a fork
            mainview = core.getView()
            fork00 = await mainview.fork()
            midfork = core.getView(fork00['iden'])

            fork01 = await midfork.fork()
            fork01_iden = fork01['iden']
            self.true(midfork.hasKids())

            opts = {'view': midfork.iden}
            await core.callStorm('return($lib.view.get().setMergeRequest())', opts=opts)

            self.eq([midfork.iden], await core.callStorm(merging))

            layridens = [lyr['iden'] for lyr in fork01['layers'] if lyr['iden'] != midfork.layers[0].iden]
            events = [
                {'event': 'view:setlayers', 'info': {'iden': fork01_iden, 'layers': layridens}},
                {'event': 'view:set', 'info': {'iden': fork01_iden, 'name': 'parent', 'valu': mainview.iden}}
            ]
            task = core.schedCoro(s_test.waitForBehold(core, events))

            opts = {'view': midfork.iden, 'user': visi.iden}
            await core.callStorm('return($lib.view.get().setMergeVote())', opts=opts)

            self.true(await midfork.waitfini(timeout=12))

            await asyncio.wait_for(task, timeout=5)

            self.eq([], await core.callStorm(merging))

            leaffork = core.getView(fork01['iden'])
            self.false(leaffork.hasKids())

            self.len(2, leaffork.layers)
            self.eq(leaffork.parent, core.getView())

            # test coverage for bad state for merge request
            opts = {'view': fork01['iden']}
            await core.callStorm('return($lib.view.get().setMergeRequest())', opts=opts)
            self.eq([fork01['iden']], await core.callStorm(merging))

            core.getView().layers[0].readonly = True
            with self.raises(s_exc.BadState):
                await core.callStorm('return($lib.view.get().setMergeRequest())', opts=opts)

            core.getView().layers[0].readonly = False
            await core.callStorm('return($lib.view.get().fork())', opts=opts)

            # setup a new merge and make a mirror...
            forkdef = await core.getView().fork()
            fork = core.getView(forkdef.get('iden'))

            opts = {'view': fork.iden}
            await core.stormlist('[ inet:ip=5.5.5.5 ]', opts=opts)
            await core.callStorm('return($lib.view.get().setMergeRequest())', opts=opts)

            self.eq(set([fork.iden, fork01['iden']]), set(await core.callStorm(merging)))

            # hamstring the runViewMerge method on the new view
            async def fake():
                return
            fork.runViewMerge = fake

            # vote to merge and set it off....
            opts = {'view': fork.iden, 'user': visi.iden}
            await core.callStorm('return($lib.view.get().setMergeVote())', opts=opts)

            await core.sync()

            await s_test.pullBackup(core, s_common.genpath(core.dirn, 'backups', 'lead00'))
            await s_test.pullBackup(core, s_common.genpath(core.dirn, 'backups', 'mirror00'))

            # test that when a leader restarts it fires and completes the merge
            dirn = s_common.genpath(core.dirn, 'backups', 'lead00')
            async with self.getTestCore(dirn=dirn) as lead:
                while lead.getView(fork.iden) is not None:
                    await asyncio.sleep(0.1)
                self.len(1, await lead.nodes('inet:ip=5.5.5.5'))

            # test that a mirror starts without firing the merge and then fires it on promotion
            dirn = s_common.genpath(core.dirn, 'backups', 'mirror00')
            async with self.getTestCore(conf={'parent': core.getLocalUrl()}, dirn=dirn) as mirror:
                await mirror.sync()
                view = mirror.getView(fork.iden)
                layr = view.layers[0]
                # clear the explicit parent pin before promoting.
                mirror.conf.pop('parent', None)
                await mirror.promote(force=True)
                self.true(await view.waitfini(6))
                self.true(await layr.waitfini(6))
                self.len(1, await mirror.nodes('inet:ip=5.5.5.5'))

            msgs = await core.stormlist('$lib.view.get().set(quorum, (null))')
            self.stormHasNoWarnErr(msgs)

            with self.raises(s_exc.BadState):
                await core.callStorm(merging)

    async def test_storm_lib_axon_read_unpack(self):

        async with self.getTestCluster() as clus:
            core = clus.cortex

            visi = await core.auth.addUser('visi')

            data = b'vertex.link'
            size, sha256 = await (await core.getAxon()).put(data)
            sha256_s = s_common.ehex(sha256)

            _, emptyhash = await (await core.getAxon()).put(b'')
            emptyhash = s_common.ehex(emptyhash)

            opts = {'user': visi.iden, 'vars': {'sha256': sha256_s, 'emptyhash': emptyhash}}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.axon.read($sha256, offs=3, size=3))', opts=opts)

            await visi.addRule((True, ('axon', 'get')))

            q = 'return($lib.axon.read($sha256, offs=3, size=3))'
            self.eq(b'tex', await core.callStorm(q, opts=opts))
            q = 'return($lib.axon.read($sha256, offs=7, size=4))'
            self.eq(b'link', await core.callStorm(q, opts=opts))
            q = 'return($lib.axon.read($sha256, offs=11, size=1))'
            self.eq(b'', await core.callStorm(q, opts=opts))

            q = 'return($lib.axon.read($emptyhash))'
            self.eq(b'', await core.callStorm(q, opts=opts))

            q = 'return($lib.axon.read($sha256, size=0))'
            with self.raises(s_exc.BadArg):
                await core.callStorm(q, opts=opts)

            q = 'return($lib.axon.read($sha256, offs=-1, size=1))'
            with self.raises(s_exc.BadArg):
                await core.callStorm(q, opts=opts)

            q = 'return($lib.axon.read($sha256, size=2097152))'
            with self.raises(s_exc.BadArg):
                await core.callStorm(q, opts=opts)

            intdata = struct.pack('>QQQ', 1, 2, 3)
            size, sha256 = await (await core.getAxon()).put(intdata)
            sha256_s = s_common.ehex(sha256)
            opts = {'user': visi.iden, 'vars': {'sha256': sha256_s}}

            await visi.delRule((True, ('axon', 'get')))
            q = 'return($lib.axon.unpack($sha256, fmt=">Q"))'
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(q, opts=opts)

            await visi.addRule((True, ('axon', 'get')))

            q = 'return($lib.axon.unpack($sha256, fmt=">Q"))'
            self.eq((1,), await core.callStorm(q, opts=opts))
            q = 'return($lib.axon.unpack($sha256, fmt=">Q", offs=8))'
            self.eq((2,), await core.callStorm(q, opts=opts))
            q = 'return($lib.axon.unpack($sha256, fmt=">Q", offs=16))'
            self.eq((3,), await core.callStorm(q, opts=opts))
            q = 'return($lib.axon.unpack($sha256, fmt=">QQ", offs=8))'
            self.eq((2, 3), await core.callStorm(q, opts=opts))

            q = 'return($lib.axon.unpack($sha256, fmt="not a valid format"))'
            with self.raises(s_exc.BadArg):
                await core.callStorm(q, opts=opts)

            q = 'return($lib.axon.unpack($sha256, fmt=">Q", offs=24))'
            with self.raises(s_exc.BadDataValu):
                await core.callStorm(q, opts=opts)

    async def test_storm_lib_view_list_perms(self):
        # Verify that $lib.view.list() only returns views the calling user can read.
        # The default Cortex view is worldreadable, so all users can read it via the 'all' role.
        # Forked views are not worldreadable; they require an explicit view.read grant.

        async with self.getTestCore() as core:

            mainview = core.view.iden
            fork1 = await core.callStorm('return($lib.view.get().fork().iden)')
            fork2 = await core.callStorm('return($lib.view.get().fork().iden)')

            visi = await core.auth.addUser('visi')
            opts = {'user': visi.iden}

            getviewidens = '''
                $views = ()
                for $view in $lib.view.list() { $views.append($view.iden) }
                return($views)
            '''

            # Non-admin with no explicit rules: mainview is worldreadable so it is visible,
            # but the two fork views are not.
            idens = await core.callStorm(getviewidens, opts=opts)
            self.len(1, idens)
            self.isin(mainview, idens)
            self.notin(fork1, idens)
            self.notin(fork2, idens)

            # Grant read on fork1; the user now sees mainview + fork1.
            await visi.addRule((True, ('view', 'read')), gateiden=fork1)

            idens = await core.callStorm(getviewidens, opts=opts)
            self.len(2, idens)
            self.isin(mainview, idens)
            self.isin(fork1, idens)
            self.notin(fork2, idens)

            # Grant read on fork2; the user now sees all three views.
            await visi.addRule((True, ('view', 'read')), gateiden=fork2)

            idens = await core.callStorm(getviewidens, opts=opts)
            self.sorteq([mainview, fork1, fork2], idens)

            # Admin always sees all views.
            idens = await core.callStorm(getviewidens)
            self.sorteq([mainview, fork1, fork2], idens)

    async def test_storm_lib_layer_list_perms(self):
        # Verify that $lib.layer.list() only returns layers the calling user can read.
        # There is no standalone layer read permission: a layer is readable if the user
        # can read a View it is a member of (or is an admin of the layer's auth gate).

        async with self.getTestCore() as core:

            mainlayer = core.view.layers[0].iden

            # fork the default view; the fork stacks a new write layer atop mainlayer.
            forkview = await core.callStorm('return($lib.view.get().fork().iden)')
            forklayer = core.getView(forkview).layers[0].iden

            # an extra layer that is not a member of any view (orphan).
            extralayer = (await core.addLayer())['iden']

            visi = await core.auth.addUser('visi')
            opts = {'user': visi.iden}

            getlayeridens = '''
                $layers = ()
                for $layr in $lib.layer.list() { $layers.append($layr.iden) }
                return($layers)
            '''

            # The default view is worldreadable, so visi sees mainlayer. The fork view
            # is not readable to them, so its write layer is hidden, as is the orphan.
            idens = await core.callStorm(getlayeridens, opts=opts)
            self.isin(mainlayer, idens)
            self.notin(forklayer, idens)
            self.notin(extralayer, idens)

            # Granting read on the fork view exposes its write layer too.
            await visi.addRule((True, ('view', 'read')), gateiden=forkview)

            idens = await core.callStorm(getlayeridens, opts=opts)
            self.sorteq([mainlayer, forklayer], idens)
            self.notin(extralayer, idens)

            # A layer the user creates is readable to them via layer auth-gate admin,
            # even while it is not yet a member of any view.
            await visi.addRule((True, ('layer', 'add')))
            visilayer = await core.callStorm('return($lib.layer.add().iden)', opts=opts)

            idens = await core.callStorm(getlayeridens, opts=opts)
            self.sorteq([mainlayer, forklayer, visilayer], idens)
            self.notin(extralayer, idens)

            # Admin always sees all layers, including ones not in any readable view.
            idens = await core.callStorm(getlayeridens)
            self.sorteq([mainlayer, forklayer, extralayer, visilayer], idens)

    async def test_storm_lib_layer_list_asroot(self):
        # $lib.layer.list() run in an asroot context returns every layer via the
        # asroot bypass in Runtime.userCanReadLayer, even layers the calling user
        # could not otherwise read.

        async with self.getTestCore() as core:

            mainlayer = core.view.layers[0].iden
            # an orphan layer in no view: a non-admin user cannot read it.
            extralayer = (await core.addLayer())['iden']

            pkg = {
                'name': 'layrpkg',
                'version': '0.0.1',
                'modules': (
                    {
                        'name': 'layrmod',
                        'asroot:perms': [['layrpkg', 'asroot']],
                        'storm': '''
                            function listlayers() {
                                $idens = ()
                                for $layr in $lib.layer.list() { $idens.append($layr.iden) }
                                return($idens)
                            }
                        ''',
                    },
                ),
            }
            await core.addStormPkg(pkg)

            visi = await core.auth.addUser('visi')
            opts = {'user': visi.iden}

            # without asroot, visi cannot read the orphan layer...
            getlayeridens = '''
                $layers = ()
                for $layr in $lib.layer.list() { $layers.append($layr.iden) }
                return($layers)
            '''
            idens = await core.callStorm(getlayeridens, opts=opts)
            self.notin(extralayer, idens)

            # ...but the asroot module function lists every layer, orphan included.
            await visi.addRule((True, ('layrpkg', 'asroot')))
            idens = await core.callStorm('return($lib.import(layrmod).listlayers())', opts=opts)
            self.isin(mainlayer, idens)
            self.isin(extralayer, idens)

    async def test_storm_lib_dmon_list_perms(self):
        # Verify that $lib.dmon.list() only returns dmons running in views the calling user can read.
        # The default Cortex view is worldreadable so dmons running in it are visible to all users.
        # Dmons running in a forked (non-worldreadable) view require an explicit view.read grant.

        async with self.getTestCore() as core:

            mainview = core.view.iden
            forkview = await core.callStorm('return($lib.view.get().fork().iden)')

            # Admin creates a dmon running in the main view (worldreadable).
            ddef1 = await core.callStorm('return($lib.dmon.add(${$lib.print(dmon1)}))')
            # Admin creates a dmon running in the fork view (not worldreadable).
            ddef2 = await core.callStorm('return($lib.dmon.add(${$lib.print(dmon2)}))',
                                          opts={'view': forkview})

            visi = await core.auth.addUser('visi')
            opts = {'user': visi.iden}

            # Non-admin with no explicit rules sees only the dmon in the worldreadable mainview.
            ddefs = await core.callStorm('return($lib.dmon.list())', opts=opts)
            self.len(1, ddefs)
            self.eq(ddef1['iden'], ddefs[0]['iden'])

            # Grant view.read on the fork view; the user now sees both dmons.
            await visi.addRule((True, ('view', 'read')), gateiden=forkview)

            ddefs = await core.callStorm('return($lib.dmon.list())', opts=opts)
            self.len(2, ddefs)

            # Admin always sees all dmons.
            ddefs = await core.callStorm('return($lib.dmon.list())')
            self.len(2, ddefs)

            # Clean up dmons.
            await core.callStorm('$lib.dmon.del($iden)', opts={'vars': {'iden': ddef1['iden']}})
            await core.callStorm('$lib.dmon.del($iden)', opts={'vars': {'iden': ddef2['iden']}})

    async def test_storm_lib_cron_list_perms(self):
        # Verify that $lib.cron.list() only returns cron jobs in views the calling user can read.
        # The default Cortex view is worldreadable so crons running in it are visible to users
        # who already have cron.get permission.  Crons in a fork view require an explicit
        # view.read grant in addition to cron.get.

        async with self.getTestCore() as core:

            mainview = core.view.iden
            forkview = await core.callStorm('return($lib.view.get().fork().iden)')

            # Admin creates a cron job in the main view and one in the fork view.
            cdef1 = await core.callStorm('return($lib.cron.add(hourly@:00, "{$lib.print(cron1)}"))')
            self.eq(mainview, cdef1.get('view'))

            q = '$cron = $lib.cron.add(hourly@:00, "{$lib.print(cron2)}", view=$lib.view.get($fork))\nreturn($cron)'
            cdef2 = await core.callStorm(q, opts={'vars': {'fork': forkview}})
            self.eq(forkview, cdef2.get('view'))

            visi = await core.auth.addUser('visi')
            opts = {'user': visi.iden}

            # Non-admin without cron.get gets AuthDeny (unchanged pre-existing behavior).
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.cron.list())', opts=opts)

            # Grant cron.get globally; the user can now call $lib.cron.list().
            await visi.addRule((True, ('cron', 'get')))

            # The user has cron.get but no explicit view.read on the fork view.
            # mainview is worldreadable so cron1 is visible; cron2 (in forkview) is not.
            cdefs = await core.callStorm('return($lib.cron.list())', opts=opts)
            self.len(1, cdefs)
            self.eq(cdef1['iden'], cdefs[0]['iden'])

            # Grant view.read on the fork view; the user now sees both cron jobs.
            await visi.addRule((True, ('view', 'read')), gateiden=forkview)

            cdefs = await core.callStorm('return($lib.cron.list())', opts=opts)
            self.len(2, cdefs)

            # Admin always sees all cron jobs.
            cdefs = await core.callStorm('return($lib.cron.list())')
            self.len(2, cdefs)
