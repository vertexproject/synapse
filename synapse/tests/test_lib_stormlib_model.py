import asyncio
import collections

import synapse.exc as s_exc
import synapse.data as s_data
import synapse.common as s_common

import synapse.lib.cell as s_cell
import synapse.lib.time as s_time
import synapse.lib.const as s_const
import synapse.lib.layer as s_layer
import synapse.lib.spooled as s_spooled
import synapse.lib.modelrev as s_modelrev
import synapse.lib.nodefuse as s_nodefuse
import synapse.lib.stormsvc as s_stormsvc

import synapse.tools.backup as s_tools_backup

import synapse.tests.utils as s_test

from unittest import mock

class V3ReadyApi(s_stormsvc.StormSvc, s_cell.CellApi):
    _storm_svc_name = 'v3ready'

class V3ReadyCell(s_cell.Cell):
    cellapi = V3ReadyApi

    async def initServiceStorage(self):
        self.mesgs = []
        self.prepmesgs = []
        self.delay = 0

    async def _checkV3Ready(self):
        async for mesg in self._yieldMesgs(self.mesgs):
            yield mesg

        await asyncio.sleep(self.delay)

    async def _prepareV3(self):
        async for mesg in self._yieldMesgs(self.prepmesgs):
            yield mesg

    async def _yieldMesgs(self, mesgs):
        for mesg in mesgs:
            if isinstance(mesg, Exception):
                raise mesg

            yield mesg

class NoV3ReadyApi(s_stormsvc.StormSvc, s_cell.CellApi):
    _storm_svc_name = 'nov3ready'

class NoV3ReadyCell(s_cell.Cell):
    cellapi = NoV3ReadyApi

class OldV3ReadyService(s_stormsvc.StormSvc):
    _storm_svc_name = 'oldv3ready'

class StormlibModelTest(s_test.SynTest):

    async def test_stormlib_model_basics(self):

        async with self.getTestCore() as core:

            q = '$val = $lib.model.type(inet:ipv4).repr(42) [test:str=$val]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', '0.0.0.42'))

            q = '$val = $lib.model.type(bool).repr(1) [test:str=$val]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'true'))

            self.eq('inet:dns:a', await core.callStorm('return($lib.model.form(inet:dns:a).type.name)'))
            self.eq('inet:ipv4', await core.callStorm('return($lib.model.prop(inet:dns:a:ipv4).type.name)'))
            self.eq(s_layer.STOR_TYPE_U32, await core.callStorm('return($lib.model.prop(inet:dns:a:ipv4).type.stortype)'))
            self.eq('inet:dns:a', await core.callStorm('return($lib.model.type(inet:dns:a).name)'))

            self.eq('1.2.3.4', await core.callStorm('return($lib.model.type(inet:ipv4).repr($(0x01020304)))'))
            self.eq('123', await core.callStorm('return($lib.model.type(int).repr((1.23 *100)))'))
            self.eq((123, {}), await core.callStorm('return($lib.model.type(int).norm((1.23 *100)))'))
            self.eq(0x01020304, await core.callStorm('return($lib.model.type(inet:ipv4).norm(1.2.3.4).index(0))'))
            self.eq({'subs': {'type': 'unicast'}}, await core.callStorm('return($lib.model.type(inet:ipv4).norm(1.2.3.4).index(1))'))
            self.eq('inet:dns:a:ipv4', await core.callStorm('return($lib.model.form(inet:dns:a).prop(ipv4).full)'))
            self.eq('inet:dns:a', await core.callStorm('return($lib.model.prop(inet:dns:a:ipv4).form.name)'))

            await core.addTagProp('score', ('int', {}), {})
            self.eq('score', await core.callStorm('return($lib.model.tagprop(score).name)'))
            self.eq('int', await core.callStorm('return($lib.model.tagprop(score).type.name)'))

            self.true(await core.callStorm('return(($lib.model.prop(".created").form = $lib.null))'))

            mesgs = await core.stormlist('$lib.print($lib.model.form(ou:name))')
            self.stormIsInPrint("model:form: {'name': 'ou:name'", mesgs)

            mesgs = await core.stormlist('$lib.pprint($lib.model.form(ou:name))')
            self.stormIsInPrint("{'name': 'ou:name'", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.model.form(ou:name).type)')
            self.stormIsInPrint("model:type: ('ou:name'", mesgs)

            mesgs = await core.stormlist('$lib.pprint($lib.model.form(ou:name).type)')
            self.stormIsInPrint("('ou:name'", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.model.prop(ps:contact:orgname))')
            self.stormIsInPrint("model:property: {'name': 'orgname'", mesgs)

            mesgs = await core.stormlist('$lib.pprint($lib.model.prop(ps:contact:orgname))')
            self.stormIsInPrint("'type': ('ou:name'", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.model.tagprop(score))')
            self.stormIsInPrint("model:tagprop: {'name': 'score'", mesgs)

            mesgs = await core.stormlist('$lib.pprint($lib.model.tagprop(score))')
            self.stormIsInPrint("'name': 'score'", mesgs)

            mesgs = await core.stormlist('$lib.print($lib.model.type(int))')
            self.stormIsInPrint("model:type: ('int', ('base'", mesgs)

            mesgs = await core.stormlist("$item=$lib.model.tagprop('score') $lib.pprint($item.type)")
            self.stormIsInPrint("('int',\n ('base',", mesgs)

            mesgs = await core.stormlist("$item=$lib.model.tagprop('score') $lib.print($item.type)")
            self.stormIsInPrint("model:type: ('int', ('base'", mesgs)

            self.false(await core.callStorm('return($lib.model.type(int).mutable)'))
            self.false(await core.callStorm('return($lib.model.type(str).mutable)'))
            self.true(await core.callStorm('return($lib.model.type(data).mutable)'))
            self.true(await core.callStorm('return($lib.model.type(array).mutable)'))

    async def test_stormlib_model_edge(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                user = await core.auth.addUser('ham')
                asuser = {'user': user.iden}

                mesgs = await core.stormlist('model.edge.list', opts=asuser)
                self.stormIsInPrint('No edge verbs found in the current view', mesgs)

                await core.nodes('[ media:news="*" ]')
                await core.nodes('[ inet:ipv4=1.2.3.4 ]')

                await core.nodes('media:news [ +(refs)> {inet:ipv4=1.2.3.4} ]')

                # Basics
                mesgs = await core.stormlist('model.edge.list', opts=asuser)
                self.stormIsInPrint('refs', mesgs)

                mesgs = await core.stormlist('model.edge.set refs doc "foobar"', opts=asuser)
                self.stormIsInPrint('Set edge key: verb=refs key=doc', mesgs)

                mesgs = await core.stormlist('model.edge.list', opts=asuser)
                self.stormIsInPrint('foobar', mesgs)

                mesgs = await core.stormlist('model.edge.get refs', opts=asuser)
                self.stormIsInPrint('foobar', mesgs)

                await core.stormlist('model.edge.set refs doc "boom bam"', opts=asuser)
                mesgs = await core.stormlist('model.edge.get refs')
                self.stormIsInPrint('boom bam', mesgs)

                # This test will need to change if we add more valid keys.
                keys = await core.callStorm('return( $lib.model.edge.validkeys() )')
                self.eq(keys, ('doc', ))

                # Multiple verbs
                await core.nodes('media:news [ +(cat)> {inet:ipv4=1.2.3.4} ]')
                await core.nodes('media:news [ <(dog)+ {inet:ipv4=1.2.3.4} ]')
                await core.nodes('model.edge.set cat doc "ran up a tree"')

                mesgs = await core.stormlist('model.edge.list')
                self.stormIsInPrint('boom bam', mesgs)
                self.stormIsInPrint('cat', mesgs)
                self.stormIsInPrint('ran up a tree', mesgs)
                self.stormIsInPrint('dog', mesgs)

                mesgs = await core.stormlist('model.edge.get dog')
                self.stormIsInPrint('verb=dog', mesgs)

                # Multiple adds on a verb
                await core.nodes('[ media:news="*" +(refs)> { [inet:ipv4=2.3.4.5] } ]')
                await core.nodes('[ media:news="*" +(refs)> { [inet:ipv4=3.4.5.6] } ]')
                elist = await core.callStorm('return($lib.model.edge.list())')
                self.sorteq(['refs', 'cat', 'dog'], [e[0] for e in elist])

                # Delete entry
                mesgs = await core.stormlist('model.edge.del refs doc', opts=asuser)
                self.stormIsInPrint('Deleted edge key: verb=refs key=doc', mesgs)

                elist = await core.callStorm('return($lib.model.edge.list())')
                self.isin('refs', [e[0] for e in elist])
                self.notin('boom bam', [e[1].get('doc', '') for e in elist])

                # If the edge is no longer in the view it will not show in the list
                await core.nodes('media:news [ -(cat)> {inet:ipv4=1.2.3.4} ]')
                elist = await core.callStorm('return($lib.model.edge.list())')
                self.notin('cat', [e[0] for e in elist])

                # Hive values persist even if all edges were deleted
                await core.nodes('media:news [ +(cat)> {inet:ipv4=1.2.3.4} ]')
                mesgs = await core.stormlist('model.edge.list')
                self.stormIsInPrint('ran up a tree', mesgs)

                # Forked view
                vdef2 = await core.view.fork()
                view2opts = {'view': vdef2.get('iden')}

                await core.nodes('[ ou:org="*" ] [ <(seen)+ { [inet:ipv4=5.5.5.5] } ]', opts=view2opts)

                elist = await core.callStorm('return($lib.model.edge.list())', opts=view2opts)
                self.sorteq([('cat', 'ran up a tree'), ('dog', ''), ('refs', ''), ('seen', '')],
                            [(e[0], e[1].get('doc', '')) for e in elist])

                elist = await core.callStorm('return($lib.model.edge.list())')
                self.sorteq([('cat', 'ran up a tree'), ('dog', ''), ('refs', '')],
                            [(e[0], e[1].get('doc', '')) for e in elist])

                # Error conditions - set
                mesgs = await core.stormlist('model.edge.set missing')
                self.stormIsInErr('The argument <key> is required', mesgs)

                with self.raises(s_exc.NoSuchProp):
                    await core.nodes('model.edge.set refs newp foo')

                mesgs = await core.stormlist('model.edge.set refs doc')
                self.stormIsInErr('The argument <valu> is required', mesgs)

                with self.raises(s_exc.NoSuchName):
                    await core.nodes('model.edge.set newp doc yowza')

                # Error conditions - get
                mesgs = await core.stormlist('model.edge.get')
                self.stormIsInErr('The argument <verb> is required', mesgs)

                with self.raises(s_exc.NoSuchName):
                    await core.nodes('model.edge.get newp')

                # Error conditions - del
                mesgs = await core.stormlist('model.edge.del missing')
                self.stormIsInErr('The argument <key> is required', mesgs)

                with self.raises(s_exc.NoSuchProp):
                    await core.nodes('model.edge.del refs newp')

                with self.raises(s_exc.NoSuchProp):
                    await core.nodes('model.edge.del dog doc')

                with self.raises(s_exc.NoSuchName):
                    await core.nodes('model.edge.del newp doc')

            # edge defintions persist
            async with self.getTestCore(dirn=dirn) as core:
                elist = await core.callStorm('return($lib.model.edge.list())')
                self.sorteq([('cat', 'ran up a tree'), ('dog', ''), ('refs', '')],
                            [(e[0], e[1].get('doc', '')) for e in elist])

    async def test_stormlib_model_depr(self):

        with self.getTestDir() as dirn:

            async with self.getTestAxon() as axon, self.getTestJsonStor() as jsonstor:

                conf = {'axon': axon.getLocalUrl(), 'jsonstor': jsonstor.getLocalUrl()}

                async with self.getTestCore(dirn=dirn, conf=conf) as core:

                    # create both a deprecated form and a node with a deprecated prop
                    await core.nodes('[ ou:org=* :sic=1234 ou:hasalias=($node.repr(), foobar) ]')
                    await core.nodes('[ biz:deal=* :buyer:org=* ]')

                    with self.raises(s_exc.NoSuchProp):
                        await core.nodes('model.deprecated.lock newp:newp')

                    # lock a prop and a form/type
                    await core.nodes('model.deprecated.lock ou:org:sic')
                    await core.nodes('model.deprecated.lock ou:hasalias')

                    with self.raises(s_exc.IsDeprLocked):
                        await core.nodes('ou:org [ :sic=5678 ]')

                    with self.raises(s_exc.IsDeprLocked):
                        await core.nodes('[ou:hasalias=(*, hehe)]')

                    with self.getLoggerStream('synapse.lib.snap') as stream:
                        data = (
                            (('ou:org', ('t0',)), {'props': {'sic': '5678'}}),
                        )
                        await core.addFeedData('syn.nodes', data)
                        await stream.expect('Prop ou:org:sic is locked due to deprecation', timeout=1)
                        nodes = await core.nodes('ou:org=(t0,)')
                        self.none(nodes[0].get('sic'))

                    # Coverage test for node.set()
                    async with await core.snap() as snap:
                        snap.strict = False
                        _msgs = []
                        def append(evnt):
                            _msgs.append(evnt)
                        snap.link(append)
                        nodes = await snap.nodes('ou:org=(t0,) [ :sic=5678 ]')
                        snap.unlink(append)
                        self.stormIsInWarn('Prop ou:org:sic is locked due to deprecation', _msgs)
                        self.none(nodes[0].get('sic'))

                        snap.strict = True
                        with self.raises(s_exc.IsDeprLocked):
                            await snap.nodes('ou:org=(t0,) [ :sic=5678 ]')

                    # End coverage test

                    mesgs = await core.stormlist('model.deprecated.locks')
                    self.stormIsInPrint('ou:org:sic: true', mesgs)
                    self.stormIsInPrint('ou:hasalias: true', mesgs)
                    self.stormIsInPrint('it:reveng:funcstr: false', mesgs)

                    await core.nodes('model.deprecated.lock --unlock ou:org:sic')
                    await core.nodes('ou:org [ :sic=5678 ]')
                    await core.nodes('model.deprecated.lock ou:org:sic')

                # ensure that the locks persisted and got loaded correctly
                async with self.getTestCore(dirn=dirn, conf=conf) as core:

                    mesgs = await core.stormlist('model.deprecated.check')
                    # warn due to unlocked
                    self.stormIsInWarn('it:reveng:funcstr', mesgs)
                    # warn due to existing
                    self.stormIsInWarn('ou:org:sic', mesgs)
                    self.stormIsInWarn('ou:hasalias', mesgs)
                    layr = core.getLayer().iden
                    self.stormIsInWarn(f'Layer {layr} still contains biz:deal:buyer:org', mesgs)
                    self.stormIsInPrint('Your cortex contains deprecated model elements', mesgs)

                    layr00 = core.getLayer()
                    layr = layr00.iden
                    maxvers = '.'.join(str(v) for v in s_modelrev.maxvers)

                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormIsInPrint(f'ERROR: Layer {layr} contains deprecated model element ou:org:sic', msgs)
                    self.stormIsInPrint(f'ERROR: Layer {layr} contains deprecated model element ou:hasalias', msgs)
                    self.stormNotInPrint('it:reveng:funcstr', msgs)
                    self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)

                    # inbound nodes pass through
                    nodes = await core.nodes('ou:org=(t0,) | v3.prepare --dry-run')
                    self.len(1, nodes)
                    self.eq('ou:org', nodes[0].ndef[0])

                    nodes = await core.nodes('ou:org=(t0,) | v3.prepare')
                    self.len(1, nodes)
                    self.eq('ou:org', nodes[0].ndef[0])

                    # a run with errors records them, and the Cortex has no preparation to skip
                    msgs = await core.stormlist('v3.prepare')
                    self.stormIsInPrint(f'ERROR: Layer {layr} contains deprecated model element ou:org:sic', msgs)
                    self.stormNotInPrint('was not prepared', msgs)
                    self.stormIsInPrint('Your Cortex is not ready for Synapse 3.x.', msgs)
                    self.false((await core.getV3Value('preflight', 'result'))['ok'])

                    # even a dry run clears the recorded result
                    with self.raises(s_exc.IsReadOnly):
                        await core.nodes('v3.prepare --dry-run', opts={'readonly': True})

                    lowuser = await core.auth.addUser('lowuser')
                    with self.raises(s_exc.AuthDeny):
                        await core.nodes('v3.prepare --dry-run', opts={'user': lowuser.iden})

                    await core.nodes('model.deprecated.lock *')

                    mesgs = await core.stormlist('model.deprecated.locks')
                    self.stormIsInPrint('it:reveng:funcstr: true', mesgs)

                    await core.nodes('ou:org [ -:sic ]')
                    await core.nodes('biz:deal [ -:buyer:org ]')
                    await core.nodes('ou:hasalias | delnode')

                    mesgs = await core.stormlist('model.deprecated.check')
                    self.stormIsInPrint('Congrats!', mesgs)

                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormHasNoWarnErr(msgs)
                    self.stormNotInPrint('ERROR: ', msgs)
                    self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                    await core.addStormPkg({'name': 'foopkg', 'version': '1.2.3'})

                    vers = {'foopkg': '1.3.0', 'newppkg': '1.0.0'}
                    with mock.patch.dict(s_const.V3_READY_PKG_VERSIONS, vers):
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: Power-Up foopkg version 1.2.3 is not 3.x ready; upgrade to 1.3.0 or later.', msgs)
                        self.stormNotInPrint('newppkg', msgs)
                        self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)

                    with mock.patch.dict(s_const.V3_READY_PKG_VERSIONS, {'foopkg': '1.2.3'}):
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormHasNoWarnErr(msgs)
                        self.stormNotInPrint('ERROR: ', msgs)
                        self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                    vtxauthor = {'url': 'https://vertex.link', 'name': 'The Vertex Project, LLC.'}
                    await core.addStormPkg({'name': 'vtxpkg', 'version': '2.0.0', 'author': vtxauthor})
                    await core.addStormPkg({'name': 'thirdpkg', 'version': '1.0.0',
                                            'author': {'url': 'https://example.com', 'name': 'Example'}})
                    await core.addStormPkg({'name': 'noauthpkg', 'version': '1.0.0'})

                    with mock.patch.dict(s_const.V3_READY_PKG_VERSIONS, {'foopkg': '1.2.3'}):
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: Power-Up vtxpkg is not yet available for Synapse 3.x.', msgs)
                        self.len(1, [m for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: ')])
                        self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)

                    vers = {'foopkg': '1.2.3', 'vtxpkg': '2.0.0'}
                    with mock.patch.dict(s_const.V3_READY_PKG_VERSIONS, vers):
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormHasNoWarnErr(msgs)
                        self.stormNotInPrint('ERROR: ', msgs)
                        self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)
                        self.stormIsInPrint('Checking for incomplete migrations...', msgs)

                        await layr00.setModelVers((0, 2, 0))
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        mesg = f'Layer {layr} has not completed model migrations yet (version 0.2.0, expected {maxvers}).'
                        self.stormIsInPrint(f'ERROR: {mesg}', msgs)
                        self.len(1, [m for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: ')])
                        self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)
                        await layr00.setModelVers(s_modelrev.maxvers)

                        core.migration = True
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: The layer model migration is still running.', msgs)
                        self.len(1, [m for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: ')])
                        self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)
                        core.migration = False

                        pkgdef = {
                            'name': 'initpkg',
                            'version': '1.0.0',
                            'inits': {'versions': [
                                {'version': 1, 'name': 'one', 'inaugural': True, 'query': '$x = (1)'},
                                {'version': 2, 'name': 'two', 'inaugural': True, 'query': '$lib.raise(Fail, nope)'},
                            ]},
                        }
                        waiter = core.waiter(1, 'core:pkg:onload:complete')
                        await core.addStormPkg(pkgdef)
                        self.nn(await waiter.wait(timeout=10))

                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: Power-Up initpkg has not completed its inits yet (version 1, expected 2).', msgs)
                        self.len(1, [m for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: ')])
                        self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)

                        await core.setStormPkgVar('initpkg', 'storage:version', 2)
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormHasNoWarnErr(msgs)
                        self.stormNotInPrint('ERROR: ', msgs)
                        self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                        self.stormNotInPrint('These services have errors', msgs)

                        # a retired Power-Up is a warning, even with its inits incomplete, never an error
                        pkgdef = {
                            'name': 'oldvtxpkg',
                            'version': '1.0.0',
                            'author': vtxauthor,
                            'inits': {'versions': [
                                {'version': 1, 'name': 'one', 'inaugural': True, 'query': '$lib.raise(Fail, nope)'},
                            ]},
                        }
                        waiter = core.waiter(1, 'core:pkg:onload:complete')
                        await core.addStormPkg(pkgdef)
                        self.nn(await waiter.wait(timeout=10))

                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: Power-Up oldvtxpkg is not yet available for Synapse 3.x.', msgs)
                        self.stormIsInPrint('ERROR: Power-Up oldvtxpkg has not completed its inits yet', msgs)

                        await core.addStormPkg({'name': 'oldthirdpkg', 'version': '1.0.0',
                                                'author': {'url': 'https://example.com', 'name': 'Example'}})

                        retired = frozenset(('oldvtxpkg', 'oldthirdpkg', 'notinstalledpkg'))
                        with mock.patch.object(s_const, 'V3_RETIRED_PKGS', retired):
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormNotInPrint('ERROR: ', msgs)
                            self.stormNotInPrint('notinstalledpkg', msgs)
                            warns = [m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: ')]
                            self.sorteq(warns, [
                                'WARNING: Power-Up oldthirdpkg is retired and has no Synapse 3.x release. The 3.x migration '
                                'removes it, along with its vaults, variables and package data.',
                                'WARNING: Power-Up oldvtxpkg is retired and has no Synapse 3.x release. The 3.x migration '
                                'removes it, along with its vaults, variables and package data.',
                            ])
                            self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                        await core.delStormPkg('oldvtxpkg')
                        await core.delStormPkg('oldthirdpkg')

                        # a renamed Power-Up is a warning rather than not yet available for 3.x
                        await core.addStormPkg({'name': 'renamedpkg', 'version': '1.0.0', 'author': vtxauthor})

                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: Power-Up renamedpkg is not yet available for Synapse 3.x.', msgs)

                        renamed = {'renamedpkg': 'synapse-enterprise-renamed', 'notinstalledpkg': 'newp'}
                        with mock.patch.dict(s_const.V3_RENAMED_PKGS, renamed):
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormNotInPrint('ERROR: ', msgs)
                            self.stormNotInPrint('notinstalledpkg', msgs)
                            warns = [m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: ')]
                            self.eq(warns, [
                                'WARNING: Power-Up renamedpkg is renamed to synapse-enterprise-renamed in Synapse 3.x. '
                                'The 3.x migration moves its vaults, queues and package state to the new name.',
                            ])
                            self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                        await core.delStormPkg('renamedpkg')

                        # the package the 2.x Optic service installs
                        await core.addStormPkg({'name': 'optic', 'version': '2.144.0', 'author': vtxauthor})

                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormNotInPrint('ERROR: ', msgs)
                        self.stormIsInPrint('WARNING: Power-Up optic is renamed to synapse-enterprise-optic in Synapse '
                                            '3.x. The 3.x migration moves its vaults, queues and package state to the '
                                            'new name.', msgs)
                        self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                        await core.delStormPkg('optic')

                        msgs = await core.stormlist('v3.prepare --help')
                        self.stormIsInPrint('retired and has no Synapse 3.x release, which the Synapse 3.x migration', msgs)
                        self.stormIsInPrint('whose Storm package is renamed in Synapse 3.x, which', msgs)

                        # each Storm service is checked and prepared in a section of its own
                        async with self.getTestCell(V3ReadyCell) as ready, self.getTestCell(NoV3ReadyCell) as noready:

                            await self.addSvcToCore(ready, core, svcname='v3ready')
                            await self.addSvcToCore(noready, core, svcname='nov3ready')

                            ready.mesgs = [('print', 'Checking the widgets...'), ('warning', 'Something to know.')]
                            ready.prepmesgs = [('print', 'Preparing the widgets...'), ('warning', 'Widget 2 failed.')]

                            # a dry run only checks each one, and records nothing
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormHasNoWarnErr(msgs)
                            self.stormIsInPrint('Checking service v3ready...', msgs)
                            self.stormIsInPrint('Checking the widgets...', msgs)
                            self.stormIsInPrint('WARNING: Something to know.', msgs)
                            self.stormNotInPrint('Preparing the widgets...', msgs)
                            self.stormIsInPrint('Checking service nov3ready...', msgs)
                            self.stormIsInPrint('This nov3readycell has no other Synapse 3.x readiness checks.', msgs)
                            self.stormNotInPrint('ERROR: ', msgs)
                            self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)
                            self.stormNotInPrint('These services have errors', msgs)
                            self.stormIsInPrint('This was a dry run, so nothing was prepared.', msgs)
                            self.none(await ready.getV3Value('preflight', 'result', defval=None))
                            self.none(await noready.getV3Value('preflight', 'result', defval=None))

                            # a run checks, then prepares, each one, which records the result
                            msgs = await core.stormlist('v3.prepare')
                            self.stormHasNoWarnErr(msgs)
                            self.stormIsInPrint('This cortex has nothing to prepare for Synapse 3.x.', msgs)
                            self.stormIsInPrint('Checking and preparing service v3ready...', msgs)
                            self.stormIsInPrint('Checking the widgets...', msgs)
                            self.stormIsInPrint('Preparing the widgets...', msgs)
                            self.stormIsInPrint('WARNING: Widget 2 failed.', msgs)
                            self.stormIsInPrint('This nov3readycell has nothing to prepare for Synapse 3.x.', msgs)
                            self.stormIsInPrint('Your Cortex is ready for Synapse 3.x.', msgs)
                            self.stormNotInPrint('These services are not ready', msgs)
                            self.stormNotInPrint('dry run', msgs)

                            info = await ready.getV3Value('preflight', 'result')
                            self.true(info['ok'])
                            self.eq(['Something to know.', 'Widget 2 failed.'], info['warnings'])

                            self.true((await noready.getV3Value('preflight', 'result'))['ok'])
                            self.true((await core.getV3Value('preflight', 'result'))['ok'])

                            await core.delStormSvc(core.svcsbyname['nov3ready'].iden)

                            # errors in a service skip its preparation, and never fail the Cortex
                            ready.mesgs = [('error', 'Not ready at all.')]
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormIsInPrint('ERROR: Not ready at all.', msgs)
                            self.len(1, [m for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: ')])
                            self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)
                            self.stormIsInPrint('These services have errors blocking Synapse 3.x: v3ready.', msgs)

                            # the pass recorded before the errors is cleared
                            self.none(await ready.getV3Value('preflight', 'result', defval=None))

                            msgs = await core.stormlist('v3.prepare')
                            self.stormIsInPrint('ERROR: Not ready at all.', msgs)
                            self.stormIsInPrint('This v3readycell was not prepared for Synapse 3.x, as its check has errors.',
                                                msgs)
                            self.stormNotInPrint('Preparing the widgets...', msgs)
                            self.stormIsInPrint('Your Cortex is ready for Synapse 3.x.', msgs)
                            self.stormIsInPrint('These services are not ready for Synapse 3.x: v3ready.', msgs)
                            self.false((await ready.getV3Value('preflight', 'result'))['ok'])

                            ready.mesgs = []
                            ready.prepmesgs = [('error', 'The widgets are broken.')]
                            msgs = await core.stormlist('v3.prepare')
                            self.stormIsInPrint('ERROR: The widgets are broken.', msgs)
                            self.stormIsInPrint('These services are not ready for Synapse 3.x: v3ready.', msgs)
                            self.false((await ready.getV3Value('preflight', 'result'))['ok'])

                            # a run which raises, or sends something other than a message, fails
                            ready.prepmesgs = [s_exc.AuthDeny(mesg='Nope.')]
                            msgs = await core.stormlist('v3.prepare')
                            self.stormIsInPrint('ERROR: Service v3ready could not be prepared: Nope.', msgs)
                            self.stormIsInPrint('These services are not ready for Synapse 3.x: v3ready.', msgs)
                            self.none(await ready.getV3Value('preflight', 'result', defval=None))

                            ready.prepmesgs = [None]
                            msgs = await core.stormlist('v3.prepare')
                            self.stormIsInPrint('ERROR: Service v3ready could not be prepared: ', msgs)

                            ready.prepmesgs = []

                            ready.mesgs = [s_exc.AuthDeny(mesg='Nope.')]
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormIsInPrint('ERROR: Service v3ready could not be checked: Nope.', msgs)

                            ready.mesgs = []

                            # a dry run waits for a slow check, which is not an error
                            ready.mesgs = [('print', 'Checking the widgets...')]
                            ready.delay = 0.2
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormIsInPrint('Checking the widgets...', msgs)
                            self.stormNotInPrint('could not be checked', msgs)
                            self.stormNotInPrint('These services have errors', msgs)
                            self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                            async def busy():
                                while not ready.v3running:
                                    await asyncio.sleep(0.01)

                            async def idle():
                                while ready.v3running:
                                    await asyncio.sleep(0.01)

                            # cancelling a dry run stops the check of the service, however long it takes
                            ready.delay = 60
                            task = core.schedCoro(core.stormlist('v3.prepare --dry-run'))
                            await s_common.wait_for(busy(), timeout=10)

                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
                            await s_common.wait_for(idle(), timeout=10)

                            # killing the Storm task of a dry run also stops the check of the service
                            taskiden = s_common.guid()
                            task = core.schedCoro(core.stormlist('v3.prepare --dry-run', opts={'task': taskiden}))
                            await s_common.wait_for(busy(), timeout=10)

                            await core.stormlist('ps.kill $iden', opts={'vars': {'iden': taskiden}})
                            await s_common.wait_for(idle(), timeout=10)
                            await s_common.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)

                            ready.mesgs = []
                            ready.delay = 0

                            # a dry run after the cancelled ones finds the service idle, not busy
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormNotInPrint('already being prepared', msgs)
                            self.stormNotInPrint('These services', msgs)

                            # a service which is already being prepared is busy, not blocked
                            ready.v3running = True
                            try:
                                msgs = await core.stormlist('v3.prepare --dry-run')
                            finally:
                                ready.v3running = False

                            self.stormIsInPrint('Service v3ready could not be checked: This v3readycell is already being '
                                                'prepared for Synapse 3.x.', msgs)
                            self.stormNotInPrint('ERROR: ', msgs)
                            self.stormNotInPrint('These services have errors', msgs)
                            self.stormIsInPrint('These services are already being prepared, so run it again once they '
                                                'finish: v3ready.', msgs)

                            # a service connected to a mirror is not run
                            ready.isactive = False
                            msgs = await core.stormlist('v3.prepare --dry-run')
                            ready.isactive = True
                            self.stormIsInPrint("ERROR: Service v3ready is connected to a mirror (tcp://root:****@", msgs)
                            self.stormIsInPrint("add it by its leader's name.", msgs)
                            self.stormNotInPrint('Checking service v3ready...', msgs)
                            self.stormIsInPrint('These services have errors blocking Synapse 3.x: v3ready.', msgs)

                            msgs = await core.stormlist('v3.prepare --dry-run')
                            self.stormNotInPrint('ERROR: ', msgs)

                            lowuser = await core.auth.getUserByName('lowuser')
                            with self.raises(s_exc.AuthDeny):
                                await core.nodes('v3.prepare', opts={'user': lowuser.iden})

                            # a Cortex mirror refuses, as each service is prepared through the leader
                            core.isactive = False
                            try:
                                with self.raises(s_exc.BadState) as cm:
                                    await core.nodes('v3.prepare')
                                self.eq('This cortex is a mirror. Prepare it for Synapse 3.x on its leader.',
                                        cm.exception.get('mesg'))

                                with self.raises(s_exc.BadState):
                                    await core.nodes('v3.prepare --dry-run')

                            finally:
                                core.isactive = True

                            # a service on a Synapse version without the 3.x API, or not connected, is not ready
                            async with self.getTestDmon() as dmon:
                                dmon.share('oldv3ready', OldV3ReadyService())
                                port = dmon.addr[1]

                                await core.nodes(f'service.add oldv3ready tcp://127.0.0.1:{port}/oldv3ready')
                                await core.nodes('$lib.service.wait(oldv3ready)')

                                msgs = await core.stormlist('v3.prepare')
                                self.stormIsInPrint('ERROR: Service oldv3ready must be upgraded to a Synapse 2.x release '
                                                    'which can prepare it for Synapse 3.x.', msgs)
                                self.stormIsInPrint('These services are not ready for Synapse 3.x: oldv3ready.', msgs)

                                with mock.patch.object(core.svcsbyname['v3ready'].proxy, 'proxy', side_effect=TimeoutError()):
                                    msgs = await core.stormlist('v3.prepare --dry-run')
                                self.stormIsInPrint('ERROR: Service v3ready is not connected.', msgs)

                                waiter = core.waiter(1, 'stormsvc:client:unready')

                            self.nn(await waiter.wait(timeout=10))

                            await core.delStormSvc(core.svcsbyname['v3ready'].iden)

                        await core.nodes('service.add v3gone tcp://127.0.0.1:1/newp')
                        msgs = await core.stormlist('v3.prepare --dry-run')
                        self.stormIsInPrint('ERROR: Service v3gone is not connected.', msgs)
                        self.stormIsInPrint('ERROR: Service oldv3ready is not connected.', msgs)
                        self.stormNotInPrint('Checking service', msgs)
                        self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)
                        self.stormIsInPrint('These services have errors blocking Synapse 3.x: oldv3ready, v3gone.', msgs)

    async def test_stormlib_model_depr_check(self):

        conf = {
            'modules': [
                'synapse.tests.test_datamodel.DeprecatedModel',
            ]
        }

        with self.getTestDir() as dirn:
            async with self.getTestCore(conf=conf, dirn=dirn) as core:
                mesgs = await core.stormlist('model.deprecated.check')

                self.stormIsInWarn('.pdep is not yet locked', mesgs)
                self.stormNotInWarn('test:dep:easy.pdep is not yet locked', mesgs)

                deflayr = core.getLayer().iden
                await core.nodes('[ test:dep:easy=foo :guid=* .pdep=haha ]')

                fork = await core.callStorm('return($lib.view.get().fork().iden)')
                forklayr = core.getView(fork).layers[0].iden
                forkopts = {'vars': {'layr': forklayr}}
                await core.nodes('[ test:dep:easy=bar ]', opts={'view': fork})

                # test:dep:str is unlocked and present in no layer
                await core.nodes('model.deprecated.lock *')
                await core.nodes('model.deprecated.lock --unlock test:dep:easy')
                await core.nodes('model.deprecated.lock --unlock test:dep:str')

                header = 'Checking the cortex for model flag day readiness...'
                lockhead = 'Checking deprecated model locks:'
                existhead = 'Checking for existence of deprecated model elements:'
                notready = 'Your cortex contains deprecated model elements.'
                ready = 'Congrats! Your Cortex is fully future-model compliant!'

                # a trailing newline or "..." keeps test:dep:easy from matching test:dep:easy:guid
                mesgs = await core.stormlist('model.deprecated.check')
                self.stormHasNoErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInWarn('test:dep:easy is not yet locked', mesgs)
                self.stormIsInWarn('test:dep:str is not yet locked', mesgs)
                self.stormNotInWarn('.pdep is not yet locked', mesgs)
                self.stormNotInWarn('test:dep:easy:guid is not yet locked', mesgs)
                self.stormIsInPrint('.pdep...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains .pdep', mesgs)
                self.stormNotInWarn(f'Layer {forklayr} still contains .pdep', mesgs)
                self.stormIsInPrint('test:dep:easy...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains test:dep:easy\n', mesgs)
                self.stormIsInWarn(f'Layer {forklayr} still contains test:dep:easy\n', mesgs)
                self.stormIsInPrint('test:dep:easy:guid...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains test:dep:easy:guid', mesgs)
                self.stormNotInWarn(f'Layer {forklayr} still contains test:dep:easy:guid', mesgs)
                self.stormIsInPrint(notready, mesgs)
                self.stormNotInPrint(ready, mesgs)
                self.stormNotInPrint(lockhead, mesgs)
                self.stormNotInPrint(existhead, mesgs)
                self.stormNotInPrint('is locked', mesgs)
                self.stormNotInPrint('auth:creds:web:acct...', mesgs)
                self.stormNotInPrint('test:dep:str...', mesgs)

                mesgs = await core.stormlist('model.deprecated.check --verbose')
                self.stormHasNoErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInPrint(lockhead, mesgs)
                self.stormIsInWarn('test:dep:easy is not yet locked', mesgs)
                self.stormIsInWarn('test:dep:str is not yet locked', mesgs)
                self.stormNotInPrint('test:dep:easy is locked', mesgs)
                self.stormNotInPrint('test:dep:str is locked', mesgs)
                self.stormIsInPrint('.pdep is locked', mesgs)
                self.stormIsInPrint('auth:creds:web:acct is locked', mesgs)
                self.stormIsInPrint('test:dep:easy:guid is locked', mesgs)
                self.stormIsInPrint(existhead, mesgs)
                self.stormIsInPrint('.pdep...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains .pdep', mesgs)
                self.stormIsInPrint('test:dep:easy...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains test:dep:easy\n', mesgs)
                self.stormIsInWarn(f'Layer {forklayr} still contains test:dep:easy\n', mesgs)
                self.stormIsInPrint('test:dep:easy:guid...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains test:dep:easy:guid', mesgs)
                self.stormIsInPrint(notready, mesgs)

                # elements in no layer are listed whether they sort between or after those which are present
                self.stormIsInPrint('auth:creds:web:acct...', mesgs)
                self.stormNotInWarn('still contains auth:creds:web:acct', mesgs)
                self.stormIsInPrint('test:dep:str...', mesgs)
                self.stormNotInWarn('still contains test:dep:str', mesgs)

                mesgs = await core.stormlist('model.deprecated.check --verbose --prop test:dep:easy')
                self.stormHasNoErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInPrint(lockhead, mesgs)
                self.stormIsInWarn('test:dep:easy is not yet locked', mesgs)
                self.stormIsInPrint(existhead, mesgs)
                self.stormIsInPrint('test:dep:easy...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains test:dep:easy', mesgs)
                self.stormIsInWarn(f'Layer {forklayr} still contains test:dep:easy', mesgs)
                self.stormIsInPrint(notready, mesgs)
                self.stormNotInPrint('is locked', mesgs)
                self.stormNotInPrint('test:dep:easy:guid', mesgs)
                self.stormNotInWarn('test:dep:easy:guid', mesgs)
                self.stormNotInPrint('test:dep:str', mesgs)
                self.stormNotInWarn('test:dep:str', mesgs)
                self.stormNotInPrint('.pdep', mesgs)
                self.stormNotInWarn('.pdep', mesgs)

                mesgs = await core.stormlist('model.deprecated.check --prop test:dep:easy:guid')
                self.stormHasNoErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInPrint('test:dep:easy:guid...', mesgs)
                self.stormIsInWarn(f'Layer {deflayr} still contains test:dep:easy:guid', mesgs)
                self.stormIsInPrint(notready, mesgs)
                self.stormNotInPrint(lockhead, mesgs)
                self.stormNotInPrint(existhead, mesgs)
                self.stormNotInPrint('is locked', mesgs)
                self.stormNotInWarn('is not yet locked', mesgs)
                self.stormNotInPrint('test:dep:easy...', mesgs)
                self.stormNotInPrint('.pdep', mesgs)
                self.stormNotInWarn('.pdep', mesgs)
                self.stormNotInWarn(forklayr, mesgs)

                # lock state applies to the whole Cortex, so --layer only narrows the existence check
                mesgs = await core.stormlist('model.deprecated.check --layer $layr', opts=forkopts)
                self.stormHasNoErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInWarn('test:dep:easy is not yet locked', mesgs)
                self.stormIsInWarn('test:dep:str is not yet locked', mesgs)
                self.stormIsInPrint('test:dep:easy...', mesgs)
                self.stormIsInWarn(f'Layer {forklayr} still contains test:dep:easy', mesgs)
                self.stormIsInPrint(notready, mesgs)
                self.stormNotInPrint('test:dep:easy:guid', mesgs)
                self.stormNotInWarn('test:dep:easy:guid', mesgs)
                self.stormNotInPrint('.pdep', mesgs)
                self.stormNotInWarn(deflayr, mesgs)

                mesgs = await core.stormlist('model.deprecated.check --prop test:dep:str')
                self.stormHasNoErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInWarn('test:dep:str is not yet locked', mesgs)
                self.stormIsInPrint(notready, mesgs)
                self.stormNotInPrint('test:dep:', mesgs)
                self.stormNotInWarn('test:dep:easy', mesgs)
                self.stormNotInWarn('still contains', mesgs)

                q = 'model.deprecated.check --prop test:dep:easy:guid --layer $layr'
                mesgs = await core.stormlist(q, opts=forkopts)
                self.stormHasNoWarnErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInPrint(ready, mesgs)
                self.stormNotInPrint(notready, mesgs)
                self.stormNotInPrint('test:dep:', mesgs)

                q = 'model.deprecated.check --verbose --prop test:dep:easy:guid --layer $layr'
                mesgs = await core.stormlist(q, opts=forkopts)
                self.stormHasNoWarnErr(mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInPrint(lockhead, mesgs)
                self.stormIsInPrint('test:dep:easy:guid is locked', mesgs)
                self.stormIsInPrint(existhead, mesgs)
                self.stormIsInPrint('test:dep:easy:guid...', mesgs)
                self.stormIsInPrint(ready, mesgs)
                self.stormNotInPrint(notready, mesgs)
                self.stormNotInPrint('test:dep:easy...', mesgs)

                # errors are raised when the existence check starts, and an invalid prop has no lock status
                mesgs = await core.stormlist('model.deprecated.check --prop newp:newp')
                self.stormIsInErr('No property named newp:newp', mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormNotInPrint(lockhead, mesgs)
                self.stormNotInPrint(existhead, mesgs)
                self.stormNotInWarn('is not yet locked', mesgs)
                self.stormNotInWarn('still contains', mesgs)
                self.stormNotInPrint(ready, mesgs)
                self.stormNotInPrint(notready, mesgs)

                mesgs = await core.stormlist('model.deprecated.check --verbose --prop test:str')
                self.stormIsInErr('Property test:str is not deprecated.', mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInPrint(lockhead, mesgs)
                self.stormIsInPrint(existhead, mesgs)
                self.stormNotInPrint('is locked', mesgs)
                self.stormNotInWarn('is not yet locked', mesgs)
                self.stormNotInWarn('still contains', mesgs)
                self.stormNotInPrint(ready, mesgs)
                self.stormNotInPrint(notready, mesgs)

                mesgs = await core.stormlist('model.deprecated.check --layer newp')
                self.stormIsInErr('No layer found with iden: newp', mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInWarn('test:dep:easy is not yet locked', mesgs)
                self.stormIsInWarn('test:dep:str is not yet locked', mesgs)
                self.stormNotInWarn('still contains', mesgs)
                self.stormNotInPrint(ready, mesgs)
                self.stormNotInPrint(notready, mesgs)

                lowuser = await core.auth.addUser('lowuser')
                opts = {'user': lowuser.iden, 'vars': {'layr': forklayr}}
                mesgs = await core.stormlist('model.deprecated.check --layer $layr', opts=opts)
                self.stormIsInErr('User (lowuser) can not read layer.', mesgs)
                self.stormIsInPrint(header, mesgs)
                self.stormIsInWarn('test:dep:easy is not yet locked', mesgs)
                self.stormIsInWarn('test:dep:str is not yet locked', mesgs)
                self.stormNotInWarn('still contains', mesgs)
                self.stormNotInPrint(ready, mesgs)
                self.stormNotInPrint(notready, mesgs)

    async def test_stormlib_model_depr_check_api(self):

        conf = {
            'modules': [
                'synapse.tests.test_datamodel.DeprecatedModel',
            ]
        }

        async with self.getTestCore(conf=conf) as core:

            q = '''
                $retn = ([])
                for $item in $lib.model.deprecated.check(prop=$prop, layer=$layer) { $retn.append($item) }
                return($retn)
            '''

            async def check(prop=None, layer=None, user=None):
                opts = {'vars': {'prop': prop, 'layer': layer}}
                if user is not None:
                    opts['user'] = user.iden

                return await core.callStorm(q, opts=opts)

            defview = core.getView().iden
            deflayr = core.getLayer().iden

            await core.nodes('[ test:dep:easy=foo :guid=* .pdep=haha ]')

            fork = await core.callStorm('return($lib.view.get().fork().iden)')
            forklayr = core.getView(fork).layers[0].iden
            await core.nodes('[ test:dep:easy=bar ]', opts={'view': fork})

            # views which share a write layer
            sharelayr = await core.callStorm('return($lib.layer.add().iden)')
            shareopts = {'vars': {'layr': sharelayr}}
            shares = [await core.callStorm('return($lib.view.add(($layr,)).iden)', opts=shareopts) for _ in range(3)]
            sharemin = min(shares)
            await core.nodes('[ test:str=shared .pdep=haha ]', opts={'view': shares[0]})

            # a layer which is only in the middle of a view stack
            midlayr = await core.callStorm('return($lib.layer.add().iden)')
            toplayr = await core.callStorm('return($lib.layer.add().iden)')
            tmpview = await core.callStorm('return($lib.view.add(($layr,)).iden)', opts={'vars': {'layr': midlayr}})
            await core.nodes('[ test:dep:easy=mid ]', opts={'view': tmpview})
            await core.callStorm('$lib.view.del($view)', opts={'vars': {'view': tmpview}})
            stack = await core.callStorm('return($lib.view.add(($top, $mid)).iden)',
                                         opts={'vars': {'top': toplayr, 'mid': midlayr}})
            await core.nodes('[ test:str=top ]', opts={'view': stack})

            # an orphan layer which is in no view
            orphlayr = await core.callStorm('return($lib.layer.add().iden)')
            tmpview = await core.callStorm('return($lib.view.add(($layr,)).iden)', opts={'vars': {'layr': orphlayr}})
            await core.nodes('[ test:dep:easy=orph :guid=* ]', opts={'view': tmpview})
            await core.callStorm('$lib.view.del($view)', opts={'vars': {'view': tmpview}})

            expect = [
                ('.pdep', deflayr, defview),
                ('.pdep', sharelayr, sharemin),
                ('test:dep:easy', deflayr, defview),
                ('test:dep:easy', forklayr, fork),
                ('test:dep:easy', midlayr, None),
                ('test:dep:easy', orphlayr, None),
                ('test:dep:easy:guid', deflayr, defview),
                ('test:dep:easy:guid', orphlayr, None),
            ]
            self.eq(expect, await check())

            self.eq([
                ('test:dep:easy:guid', deflayr, defview),
                ('test:dep:easy:guid', orphlayr, None),
            ], await check(prop='test:dep:easy:guid'))

            self.eq([('.pdep', sharelayr, sharemin)], await check(layer=sharelayr))
            self.eq([('test:dep:easy', forklayr, fork)], await check(prop='test:dep:easy', layer=forklayr))
            self.eq([], await check(layer=toplayr))
            self.eq([], await check(prop='.pdep', layer=midlayr))

            with self.raises(s_exc.NoSuchProp):
                await check(prop='newp:newp')

            with self.raises(s_exc.BadArg) as cm:
                await check(prop='test:str')

            self.eq('Property test:str is not deprecated.', cm.exception.get('mesg'))

            # universal props on a specific form are covered by the bare universal prop
            with self.raises(s_exc.BadArg):
                await check(prop='test:dep:easy.pdep')

            with self.raises(s_exc.NoSuchLayer):
                await check(layer='newp')

            # permissions match reading every layer, as the model.deprecated.check command does
            lowuser = await core.auth.addUser('lowuser')

            self.eq([
                ('.pdep', deflayr, defview),
                ('test:dep:easy', deflayr, defview),
                ('test:dep:easy:guid', deflayr, defview),
            ], await check(layer=deflayr, user=lowuser))

            with self.raises(s_exc.AuthDeny):
                await check(layer=forklayr, user=lowuser)

            msgs = await core.stormlist('for $item in $lib.model.deprecated.check() { $lib.print($item) }',
                                        opts={'user': lowuser.iden})
            self.eq(['init', 'err', 'fini'], [m[0] for m in msgs])
            self.eq('AuthDeny', msgs[1][1][0])

            for view in (fork, stack, *shares):
                await lowuser.addRule((True, ('view', 'read')), gateiden=view)

            with self.raises(s_exc.AuthDeny):
                await check(user=lowuser)

            await lowuser.addRule((True, ('layer', 'read')), gateiden=orphlayr)
            self.eq(expect, await check(user=lowuser))

    async def test_stormlib_model_v3prepare_model(self):

        conf = {
            'modules': [
                'synapse.tests.test_datamodel.DeprecatedModel',
            ]
        }

        with self.getTestDir() as dirn:
            async with self.getTestCore(conf=conf, dirn=dirn) as core:
                await core.nodes('[ test:dep:easy=foo test:str=bar .pdep=baz ]')
                await core.nodes('[ test:dep:str=a :beep=b ]')

                layr = core.getLayer().iden

                msgs = await core.stormlist('v3.prepare --dry-run')
                errs = [m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: ')]
                self.isin(f'ERROR: Layer {layr} contains deprecated model element test:dep:easy', errs)
                self.isin(f'ERROR: Layer {layr} contains deprecated model element .pdep', errs)
                self.isin(f'ERROR: Layer {layr} contains deprecated model element test:dep:str', errs)
                self.isin(f'ERROR: Layer {layr} contains deprecated model element test:dep:str:beep', errs)
                self.stormNotInPrint('test:dep:easy.pdep', msgs)
                self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)

                # the extended model elements the Synapse 3.x migration cannot migrate are errors
                await core.addType('_t:good', 'int', {'minval': 0}, {})
                await core.addType('_t:nameopt', 'inet:dns:name', {'lower': True}, {})
                await core.addType('_t:keys', 'crypto:key', {}, {})
                await core.addType('_t:sub', '_t:keys', {}, {})

                # and those of the types named in their options, which 3.x converts where it renamed them
                await core.addType('_t:comp', 'comp', {'fields': (('a', 'ou:alias'), ('b', 'int'))}, {})
                await core.addType('_t:ipcomp', 'comp', {'fields': (('ip', 'inet:ipv4'), ('b', 'int'))}, {})
                await core.addType('_t:keycomp', 'comp', {'fields': (('k', 'crypto:key'),)}, {})
                await core.addType('_t:optcomp', 'comp', {'fields': (('s', ('str', {'lower': True})),)}, {})
                await core.addType('_t:nestcomp', 'comp', {'fields': (('a', '_t:comp'),)}, {})
                await core.addType('_t:range', 'range', {'type': ('ou:alias', {})}, {})
                await core.addType('_t:array', 'array', {'type': 'int'}, {})
                await core.addType('_t:subarray', '_t:array', {'uniq': True}, {})
                await core.addType('_t:gonearray', 'array', {'type': 'ou:alias'}, {})
                await core.addType('_t:arraycomp', 'comp', {'fields': (('a', '_t:array'),)}, {})

                await core.addForm('_f:good', 'str', {}, {})
                await core.addForm('_f:keys', '_t:keys', {}, {})

                # a form of a type 3.x renamed, or with options 2.x ignored, migrates
                await core.addForm('_f:prio', 'meta:priority', {}, {})
                await core.addForm('_f:minval', 'int', {'minval': 0}, {})
                await core.addForm('_f:dns', 'inet:dns:name', {}, {})
                await core.addForm('_f:array', '_t:array', {}, {})

                # one with interfaces 3.x has, renamed, does not have all of the properties of, or cannot add
                await core.addForm('_f:tax', 'guid', {}, {'interfaces': ('meta:taxonomy',)})
                await core.addForm('_f:act', 'guid', {}, {'interfaces': ('it:host:activity', 'phys:object')})
                await core.addForm('_f:task', 'guid', {}, {'interfaces': ('proj:task',)})
                await core.addForm('_f:svc', 'guid', {}, {'interfaces': ('inet:service:action',)})
                await core.addForm('_f:doc', 'guid', {}, {'interfaces': ('doc:document',), 'template': {'type': 'str'}})
                await core.addType('_f:doc2:type:taxonomy', 'taxonomy', {}, {})
                await core.addForm('_f:doc2', 'guid', {}, {'interfaces': ('doc:document',),
                                                           'template': {'type': '_f:doc2:type:taxonomy'}})

                # based on a 2.x form whose 3.x form names a type after the form, which one has, and on an
                # extended form 3.x cannot migrate
                await core.addForm('_f:news', 'media:news', {}, {})
                await core.addType('_f:news2:type:taxonomy', 'taxonomy', {}, {})
                await core.addForm('_f:news2', 'media:news', {}, {})
                await core.addForm('_f:keychild', '_f:keys', {}, {})
                await core.addForm('_f:fqdn', 'inet:fqdn', {}, {})
                await core.addForm('_f:req', 'guid', {}, {'interfaces': ('inet:proto:request',)})

                # types which name each other, and options 3.x does not allow together
                await core.addType('_t:cyca', 'comp', {'fields': (('b', '_t:cycb'),)}, {})
                await core.addType('_t:cycb', 'comp', {'fields': (('a', '_t:cyca'),)}, {})
                await core.addType('_t:minmax', 'int', {'ismin': True, 'ismax': True}, {})

                await core.addFormProp('_f:good', '_name', ('str', {}), {})
                await core.addFormProp('econ:acquired', '_gone', ('str', {}), {})
                await core.addFormProp('inet:ipv4', '_clash', ('int', {}), {})
                await core.addFormProp('inet:ipv6', '_clash', ('str', {}), {})
                await core.addFormProp('inet:ipv4', '_same', ('str', {}), {})
                await core.addFormProp('inet:ipv6', '_same', ('str', {}), {})
                await core.addFormProp('inet:fqdn', '_alias', ('ou:alias', {}), {})
                await core.addFormProp('inet:fqdn', '_aliases', ('array', {'type': 'ou:alias'}), {})
                await core.addFormProp('inet:fqdn', '_lower', ('str', {'lower': True}), {})
                await core.addFormProp('inet:fqdn', '_prio', ('meta:priority', {'minval': 0}), {})
                await core.addFormProp('inet:fqdn', '_keys', ('crypto:key', {}), {})
                await core.addFormProp('inet:fqdn', '_hostopts', ('it:host', {'newp': True}), {})
                await core.addFormProp('inet:fqdn', '_named', ('str', {'lower': True}), {})
                await core.addFormProp('inet:fqdn', '_namedext', ('_t:good', {'min': 1}), {})
                await core.addFormProp('inet:fqdn', '_retyped', ('ou:alias', {}), {})
                await core.addFormProp('inet:fqdn', '_dropped', ('ou:alias', {}), {})
                await core.addFormProp('inet:fqdn', '_old', ('ou:alias', {}), {'deprecated': True})
                await core.addFormProp('it:host', '_kind', ('str', {}), {})
                await core.addFormProp('inet:fqdn', '_minmax', ('int', {'ismin': True, 'ismax': True}), {})
                # of child forms, which 3.x migrates after those of their parent forms, and of merged forms which
                # have the same type
                await core.addFormProp('it:app:yara:rule', '_kid', ('str', {}), {})
                await core.addFormProp('meta:rule', '_kid', ('int', {}), {})
                await core.addForm('_f:ip', 'inet:ipv4', {}, {})
                await core.addFormProp('inet:ipv4', '_extkid', ('str', {}), {})
                await core.addFormProp('_f:ip', '_extkid', ('int', {}), {})
                await core.addFormProp('inet:ipv4', '_note', ('str', {}), {'doc': 'A note.'})
                await core.addFormProp('inet:ipv6', '_note', ('str', {}), {'doc': 'Another note.'})
                # and of merged forms with 2.x types which 3.x declares as the same type
                await core.addFormProp('inet:ipv4', '_peer', ('inet:ipv4', {}), {})
                await core.addFormProp('inet:ipv6', '_peer', ('inet:ipv6', {}), {})
                await core.addFormProp('inet:ipv4', '_count', ('int', {}), {})
                await core.addFormProp('inet:ipv6', '_count', ('int', {'minval': 0}), {})
                await core.addFormProp('inet:ipv4', '_level', ('meta:priority', {}), {})
                await core.addFormProp('inet:ipv6', '_level', ('meta:activity', {}), {})
                # a Power-Up property whose 3.x release no longer ingests it, and one of a retired Power-Up
                await core.addFormProp('media:news', '_intel471:admiralty', ('str', {}), {})
                await core.addFormProp('hash:md5', '_mandiant:icscore', ('int', {}), {})
                # of an extended form, with type options 3.x does not allow for its builtin type, or 2.x ignored
                await core.addFormProp('inet:fqdn', '_viaform', ('_f:dns', {'lower': True}), {})
                await core.addFormProp('inet:fqdn', '_formtypo', ('_f:minval', {'minval': 1}), {})
                await core.addFormProp('inet:fqdn', '_task', ('_f:task', {}), {})
                await core.addFormProp('inet:fqdn', '_doc', ('_f:doc', {}), {})
                await core.addFormProp('inet:fqdn', '_comp', ('_t:comp', {}), {})
                # of an extended type based on an array, which is declared as an array of its type
                await core.addFormProp('inet:fqdn', '_ints', ('_t:subarray', {}), {})
                await core.addFormProp('inet:fqdn', '_aliasarray', ('_t:gonearray', {}), {})

                await core.addTagProp('tlp', ('int', {}), {})
                await core.addTagProp('_role', ('ou:role', {}), {})
                await core.addTagProp('_host', ('it:host', {}), {})
                await core.addTagProp('_attendee', ('ou:attendee', {}), {})
                await core.addTagProp('_score', ('int', {'minval': 0}), {})
                await core.addTagProp('_teststr', ('test:str', {'lower': True}), {})
                await core.addTagProp('_testtype', ('test:type', {}), {})
                await core.addTagProp('_txn', ('crypto:currency:transaction', {}), {})

                await core.addUnivProp('_univ', ('int', {}), {})

                # a property 2.x kept after its form was removed
                core.extprops.set('newp:form:_stale', ('newp:form', '_stale', ('str', {}), {}))

                # a deleted extended type which type options, a tag property, and an array property still name
                await core.addType('_t:del', 'int', {}, {})
                await core.addType('_t:delcomp', 'comp', {'fields': (('a', '_t:del'), ('b', 'int'))}, {})
                await core.addType('_t:delrange', 'range', {'type': ('_t:del', {})}, {})
                await core.addFormProp('inet:fqdn', '_dels', ('array', {'type': '_t:del'}), {})
                await core.delType('_t:del')
                # delType() refuses a type a tag property uses, but a stored definition may still name one
                core.exttagprops.set('_del', ('_del', ('_t:del', {}), {}))

                # with Power-Up properties which the migration moves, migrates to another type, or declares a
                # named type for
                v3info = s_data.getJSON('v3extmodel')
                v3info['propmigrs']['inet:fqdn'] = ['_dropped']
                v3info['retypes']['_retyped'] = 'ou:alias'
                v3info['proptypes']['_named'] = 'str'
                v3info['proptypes']['_namedext'] = 'int'
                # and a 2.x form, and an interface, which 3.x cannot have an extended form of at all
                v3info['formtypes']['inet:fqdn'] = None
                v3info['ifaces']['inet:proto:request'] = None

                with mock.patch('synapse.data.getJSON', return_value=v3info):
                    msgs = await core.stormlist('v3.prepare --dry-run')

                self.stormIsInPrint('Checking the extended model for elements Synapse 3.x cannot migrate...', msgs)

                errs = sorted(m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('ERROR: The extended'))
                self.eq([
                    'ERROR: The extended form _f:array is based on the type _t:array, which is an array, and Synapse 3.x only allows an array on a property.',
                    'ERROR: The extended form _f:doc needs the extended types _f:doc:type:taxonomy, which Synapse 3.x names after it for the form it is based on or its interfaces.',
                    'ERROR: The extended form _f:fqdn is based on inet:fqdn, which Synapse 3.x cannot base an extended form on.',
                    'ERROR: The extended form _f:keychild is based on the extended form _f:keys, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended form _f:keys is based on the extended type _t:keys, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended form _f:news needs the extended types _f:news:type:taxonomy, which Synapse 3.x names after it for the form it is based on or its interfaces.',
                    'ERROR: The extended form _f:req has the interfaces inet:proto:request, which Synapse 3.x cannot add to an extended form.',
                    'ERROR: The extended property _f:ip:_extkid is migrated onto the same Synapse 3.x property as inet:ipv4:_extkid, which has another type.',
                    'ERROR: The extended property inet:fqdn:_alias has the type ou:alias, which Synapse 3.x has no type for.',
                    'ERROR: The extended property inet:fqdn:_aliasarray has the extended type _t:gonearray, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended property inet:fqdn:_aliases has the type ou:alias, which Synapse 3.x has no type for.',
                    'ERROR: The extended property inet:fqdn:_comp has the extended type _t:comp, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended property inet:fqdn:_dels has the type _t:del, which the data model does not have.',
                    'ERROR: The extended property inet:fqdn:_doc has the extended form _f:doc, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended property inet:fqdn:_hostopts has type options on it:host, which Synapse 3.x splits into the forms it:host, it:cloud:host, it:virtual:host, and it:physical:host, and type options need a single type to apply to.',
                    'ERROR: The extended property inet:fqdn:_minmax has both the type options ismin and ismax, which Synapse 3.x does not allow together.',
                    'ERROR: The extended property inet:fqdn:_viaform has the type options lower, which Synapse 3.x does not allow for _f:dns.',
                    'ERROR: The extended property inet:ipv6:_clash is migrated onto the same Synapse 3.x property as inet:ipv4:_clash, which has another type.',
                    'ERROR: The extended property it:app:yara:rule:_kid is migrated onto the same Synapse 3.x property as meta:rule:_kid, which has another type.',
                    'ERROR: The extended property newp:form:_stale is on a form which the data model does not have.',
                    'ERROR: The extended tag property _attendee has the type ou:attendee, which Synapse 3.x splits into the forms entity:attended and entity:registered, and a tag property must have a single type.',
                    'ERROR: The extended tag property _del has the type _t:del, which the data model does not have.',
                    'ERROR: The extended tag property _host has the type it:host, which Synapse 3.x splits into the forms it:host, it:cloud:host, it:virtual:host, and it:physical:host, and a tag property must have a single type.',
                    'ERROR: The extended tag property _role has the type ou:role, which Synapse 3.x has no type for.',
                    'ERROR: The extended tag property _txn has the type crypto:currency:transaction, which Synapse 3.x splits into the forms crypto:currency:transaction and crypto:currency:evm:transaction, and a tag property must have a single type.',
                    'ERROR: The extended type _t:arraycomp names the type _t:array, which is an array, and Synapse 3.x only allows an array on a property.',
                    'ERROR: The extended type _t:comp names the type ou:alias, which Synapse 3.x has no type for.',
                    'ERROR: The extended type _t:cyca names an extended type which names it in turn, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended type _t:cycb names an extended type which names it in turn, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended type _t:delcomp names the type _t:del, which the data model does not have.',
                    'ERROR: The extended type _t:delrange names the type _t:del, which the data model does not have.',
                    'ERROR: The extended type _t:gonearray names the type ou:alias, which Synapse 3.x has no type for.',
                    'ERROR: The extended type _t:keycomp names the type crypto:key, which Synapse 3.x splits into the forms crypto:key:base, crypto:key:dsa, crypto:key:ecdsa, crypto:key:rsa, and crypto:key:secret, and a type option must name a single type.',
                    'ERROR: The extended type _t:keys is based on crypto:key, which Synapse 3.x splits into the forms crypto:key:base, crypto:key:dsa, crypto:key:ecdsa, crypto:key:rsa, and crypto:key:secret, so there is no single type to base it on.',
                    'ERROR: The extended type _t:minmax has both the type options ismin and ismax, which Synapse 3.x does not allow together.',
                    'ERROR: The extended type _t:nameopt has the type options lower, which Synapse 3.x does not allow for inet:dns:name.',
                    'ERROR: The extended type _t:nestcomp names the extended type _t:comp, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended type _t:optcomp has type options on its field s, which Synapse 3.x does not allow.',
                    'ERROR: The extended type _t:range names the type ou:alias, which Synapse 3.x has no type for.',
                    'ERROR: The extended type _t:sub is based on the extended type _t:keys, which Synapse 3.x cannot migrate.',
                    'ERROR: The extended universal property _univ is not migrated, since Synapse 3.x has no universal properties.',
                ], errs)

                warns = sorted(m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: The extended'))
                self.eq([
                    'WARNING: The extended form _f:doc2 has the interface properties author, contributors, name, text, '
                    'which Synapse 3.x does not have on it. The migration keeps their values in its deleted database.',
                    'WARNING: The extended form _f:svc has the interface properties error:code, error:reason, rule, success, '
                    'which Synapse 3.x does not have on it. The migration keeps their values in its deleted database.',
                    'WARNING: The extended property econ:acquired:_gone is on a form which Synapse 3.x removes. '
                    'The migration keeps its values in its deleted database.',
                    'WARNING: The extended property hash:md5:_mandiant:icscore is removed, since no Synapse 3.x Power-Up '
                    'ingests it. The migration keeps its values in its deleted database.',
                    'WARNING: The extended property media:news:_intel471:admiralty is removed, since no Synapse 3.x Power-Up '
                    'ingests it. The migration keeps its values in its deleted database.',
                ], warns)

    async def test_stormlib_model_migration(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:str=src test:str=dst test:str=deny test:str=other ]')
            otheriden = nodes[3].iden()

            lowuser = await core.auth.addUser('lowuser')
            aslow = {'user': lowuser.iden}

            # copy node data

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=src $lib.model.migration.copyData($node, newp)')

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=dst $lib.model.migration.copyData(newp, $node)')

            nodes = await core.nodes('''
                test:str=src
                $node.data.set(a, a-src)
                $node.data.set(b, b-src)
                $n=$node -> {
                    test:str=dst
                    $node.data.set(a, a-dst)
                    $lib.model.migration.copyData($n, $node)
                }
            ''')
            self.len(1, nodes)
            self.sorteq(
                [('a', 'a-dst'), ('b', 'b-src')],
                [data async for data in nodes[0].iterData()]
            )

            nodes = await core.nodes('''
                test:str=src $n=$node -> {
                    test:str=dst
                    $lib.model.migration.copyData($n, $node, overwrite=$lib.true)
                }
            ''')
            self.len(1, nodes)
            self.sorteq(
                [('a', 'a-src'), ('b', 'b-src')],
                [data async for data in nodes[0].iterData()]
            )

            q = 'test:str=src $n=$node -> { test:str=deny $lib.model.migration.copyData($n, $node) }'
            with self.raises(s_exc.AuthDeny):
                await core.nodes(q, opts=aslow)

            # copy edges

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=src $lib.model.migration.copyEdges($node, newp)')

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=dst $lib.model.migration.copyEdges(newp, $node)')

            nodes = await core.nodes('''
                test:str=src
                [ <(foo)+ { test:str=other } +(bar)> { test:str=other } ]
                $n=$node -> {
                    test:str=dst
                    $lib.model.migration.copyEdges($n, $node)
                }
            ''')
            self.len(1, nodes)
            self.eq([('bar', otheriden)], [edge async for edge in nodes[0].iterEdgesN1()])
            self.eq([('foo', otheriden)], [edge async for edge in nodes[0].iterEdgesN2()])

            q = 'test:str=src $n=$node -> { test:str=deny $lib.model.migration.copyEdges($n, $node) }'
            with self.raises(s_exc.AuthDeny):
                await core.nodes(q, opts=aslow)

            # copy tags

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=src $lib.model.migration.copyTags($node, newp)')

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=dst $lib.model.migration.copyTags(newp, $node)')

            await core.nodes('$lib.model.ext.addTagProp(test, (str, ({})), ({}))')

            nodes = await core.nodes('''
                test:str=src
                [ +#foo=(2010, 2012) +#foo.bar +#baz:test=src ]
                $n=$node -> {
                    test:str=dst
                    [ +#foo=(2010, 2011) +#baz:test=dst ]
                    $lib.model.migration.copyTags($n, $node)
                }
            ''')
            self.len(1, nodes)
            self.sorteq([
                ('baz', (None, None)),
                ('foo', (s_time.parse('2010'), s_time.parse('2012'))),
                ('foo.bar', (None, None))
            ], nodes[0].getTags())
            self.eq([], nodes[0].getTagProps('foo'))
            self.eq([], nodes[0].getTagProps('foo.bar'))
            self.eq([('test', 'dst')], [(k, nodes[0].getTagProp('baz', k)) for k in nodes[0].getTagProps('baz')])

            nodes = await core.nodes('''
                test:str=src $n=$node -> {
                    test:str=dst
                    $lib.model.migration.copyTags($n, $node, overwrite=$lib.true)
                }
            ''')
            self.len(1, nodes)
            self.eq([('test', 'src')], [(k, nodes[0].getTagProp('baz', k)) for k in nodes[0].getTagProps('baz')])

            q = 'test:str=src $n=$node -> { test:str=deny $lib.model.migration.copyTags($n, $node) }'
            with self.raises(s_exc.AuthDeny):
                await core.nodes(q, opts=aslow)

            # copy extended properties
            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=src $lib.model.migration.copyExtProps($node, newp)')

            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=dst $lib.model.migration.copyExtProps(newp, $node)')

            await core.addFormProp('test:str', '_foo', ('str', {}), {})

            srciden = s_common.guid()
            dstiden = s_common.guid()

            opts = {'vars': {'srciden': srciden, 'dstiden': dstiden}}
            await core.callStorm('''
                [ test:str=$srciden :_foo=foobarbaz ]
                $n=$node -> {
                    [ test:str=$dstiden ]
                    $lib.model.migration.copyExtProps($n, $node)
                }
            ''', opts=opts)

            nodes = await core.nodes('test:str=$dstiden', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].get('_foo'), 'foobarbaz')

            # migration loop

            def getPrints(mesgs):
                return [m[1]['mesg'] for m in mesgs if m[0] == 'print']

            # onview is required
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$lib.model.migration.loop()')
            self.isin("missing 1 required positional argument: 'onview'", cm.exception.get('mesg'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$lib.model.migration.loop(onlayer=${ $lib.print(newp) })')
            self.isin("missing 1 required positional argument: 'onview'", cm.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as cm:
                await core.nodes('$lib.model.migration.loop($lib.null, onlayer=${ $lib.print(newp) })')
            self.eq('$lib.model.migration.loop() requires an onview query.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.nodes('$lib.model.migration.loop(${ $lib.print(newp) })', opts=aslow)
            self.eq('$lib.model.migration.loop() requires global admin.', cm.exception.get('mesg'))

            defview = core.getView()

            ldef = await core.addLayer({'name': 'looplayr'})
            lowdef = await core.addLayer({'name': 'lowlayr'})
            freedef = await core.addLayer({'name': 'freelayr'})
            vdef = await core.addView({'layers': (ldef['iden'], lowdef['iden']), 'name': 'loopview'})
            fdef = await core.getView(vdef['iden']).fork()

            layr00 = ldef['iden']
            view00 = vdef['iden']
            view01 = fdef['iden']
            layr01 = fdef['layers'][0]['iden']
            layrlow = lowdef['iden']
            layrfree = freedef['iden']

            # views first with parents before children, then layers which are not the write layer
            # of a view; events are passed through but variables from the caller, or captured by
            # an embedded query, are not
            q = """
                $x = hehe
                $y = haha
                $onview = ${ $lib.print(`view {$lib.view.get().iden} {$lib.vars.get(y)} {$lib.vars.get(view)}`) test:str=src }
                $lib.model.migration.loop(
                    $onview,
                    onlayer="$lib.print(`layer {$layer} {$lib.vars.get(x)} {$lib.vars.get(view)}`) $z = newp",
                )
                $lib.print(`caller {$lib.vars.get(z)}`)
            """
            mesgs = await core.stormlist(q)
            self.stormHasNoWarnErr(mesgs)
            self.eq([
                f'view {defview.iden} $lib.null $lib.null',
                f'view {view00} $lib.null $lib.null',
                f'view {view01} $lib.null $lib.null',
                f'layer {layrlow} $lib.null $lib.null',
                f'layer {layrfree} $lib.null $lib.null',
                'caller $lib.null',
            ], getPrints(mesgs))

            with self.raises(s_exc.NoSuchVar):
                await core.nodes('$x = hehe $lib.model.migration.loop(${ }, onlayer=${ $lib.print($x) })')

            with self.raises(s_exc.NoSuchVar):
                await core.nodes('$x = hehe $lib.model.migration.loop("$lib.print($x)")')

            # onview callbacks run in the view, so $view is not set
            with self.raises(s_exc.NoSuchVar):
                await core.nodes('$lib.model.migration.loop(${ $lib.print($view) })')

            # callbacks can not see the caller's variables, so pass values to them using globals
            await core.setStormVar('view00', view00)
            await core.setStormVar('view01', view01)
            await core.setStormVar('layr00', layr00)
            await core.setStormVar('layr01', layr01)
            await core.setStormVar('layrlow', layrlow)
            await core.setStormVar('layrfree', layrfree)

            # read-only layers and views are skipped unless readonly is set, and the write layer
            # of a view is never passed to onlayer
            await core.getLayer(layr01).setLayerInfo('readonly', True)
            await core.getLayer(layrfree).setLayerInfo('readonly', True)

            q = """
                $lib.model.migration.loop(
                    ${ $lib.print(`view {$lib.view.get().iden}`) },
                    onlayer=${ $lib.print(`layer {$layer}`) },
                    readonly=$readonly,
                )
            """
            mesgs = await core.stormlist(q, opts={'vars': {'readonly': False}})
            self.stormIsInWarn(f'Layer {layrfree} (freelayr) is read-only and was skipped.', mesgs)
            self.stormIsInWarn(f'View {view01} has a read-only write layer and was skipped.', mesgs)
            self.stormNotInWarn(f'Layer {layr01}', mesgs)
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'layer {layrlow}',
            ], getPrints(mesgs))

            mesgs = await core.stormlist(q, opts={'vars': {'readonly': True}})
            self.stormHasNoWarnErr(mesgs)
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'view {view01}',
                f'layer {layrlow}',
                f'layer {layrfree}',
            ], getPrints(mesgs))

            # errors from writing to a layer which was already read-only are raised
            q = """
                $lib.model.migration.loop(${ if ($lib.view.get().iden = $lib.globals.get(view01)) { [ test:str=ro ] } }, readonly=$lib.true)
            """
            with self.raises(s_exc.IsReadOnly):
                await core.nodes(q)

            q = """
                $lib.model.migration.loop(${ },
                    onlayer=${ if ($layer = $lib.globals.get(layrfree)) { $lib.layer.get($layer).set(desc, newp) } },
                    readonly=$lib.true,
                )
            """
            with self.raises(s_exc.IsReadOnly):
                await core.nodes(q)

            await core.getLayer(layr01).setLayerInfo('readonly', False)
            await core.getLayer(layrfree).setLayerInfo('readonly', False)

            # a layer set read-only by an earlier callback is skipped
            q = """
                $lib.model.migration.loop(
                    ${
                        $lib.print(`view {$lib.view.get().iden}`)
                        $lib.layer.get($lib.globals.get(layr01)).set(readonly, $lib.true)
                        $lib.layer.get($lib.globals.get(layrfree)).set(readonly, $lib.true)
                    },
                    onlayer=${ $lib.print(`layer {$layer}`) },
                )
            """
            mesgs = await core.stormlist(q)
            self.stormIsInWarn(f'Layer {layrfree} (freelayr) is read-only and was skipped.', mesgs)
            self.stormIsInWarn(f'View {view01} has a read-only write layer and was skipped.', mesgs)
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'layer {layrlow}',
            ], getPrints(mesgs))

            await core.getLayer(layr01).setLayerInfo('readonly', False)
            await core.getLayer(layrfree).setLayerInfo('readonly', False)

            # a layer which becomes read-only during its own callback is warned about
            q = """
                $lib.model.migration.loop(
                    ${
                        $iden = $lib.view.get().iden
                        $lib.print(`view {$iden}`)
                        if ($iden = $lib.globals.get(view01)) {
                            $lib.layer.get($lib.globals.get(layr01)).set(readonly, $lib.true)
                            [ test:str=ro ]
                        }
                    },
                    onlayer=${
                        $lib.print(`layer {$layer}`)
                        if ($layer = $lib.globals.get(layrlow)) {
                            $lib.layer.get($layer).set(readonly, $lib.true)
                            $lib.layer.get($layer).set(desc, newp)
                        }
                    },
                )
            """
            mesgs = await core.stormlist(q)
            self.stormIsInWarn(f'View {view01} became read-only while being migrated.', mesgs)
            self.stormIsInWarn(f'Layer {layrlow} (lowlayr) became read-only while being migrated.', mesgs)
            self.stormNotInWarn(f'Layer {layr01}', mesgs)
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'view {view01}',
                f'layer {layrlow}',
                f'layer {layrfree}',
            ], getPrints(mesgs))
            self.len(0, await core.nodes('test:str=ro', opts={'view': view01}))

            await core.getLayer(layrlow).setLayerInfo('readonly', False)
            await core.getLayer(layr01).setLayerInfo('readonly', False)

            # any other error in a view or layer which still exists is raised
            q = '$lib.model.migration.loop(${ $lib.view.get($lib.guid()) })'
            with self.raises(s_exc.NoSuchView):
                await core.nodes(q)

            q = '$lib.model.migration.loop(${ }, onlayer=${ $lib.layer.get($lib.guid()) })'
            with self.raises(s_exc.NoSuchIden):
                await core.nodes(q)

            q = """
                $lib.model.migration.loop(${ }, onlayer=${
                    if ($layer = $lib.globals.get(layrlow)) { $lib.layer.get($layer).set(readonly, $lib.true) }
                    $lib.raise(NewpErr, newp)
                })
            """
            with self.raises(s_exc.StormRaise):
                await core.nodes(q)

            await core.getLayer(layrlow).setLayerInfo('readonly', False)

            # views and layers deleted by an earlier callback are warned about, and the write
            # layer of a view deleted before it was migrated is passed to onlayer
            ldef02 = await core.addLayer()
            ldef03 = await core.addLayer({'name': 'loopdel'})
            layr02 = ldef02['iden']
            layr03 = ldef03['iden']
            await core.setStormVar('layr02', layr02)
            await core.setStormVar('layr03', layr03)

            q = """
                $lib.model.migration.loop(
                    ${
                        $iden = $lib.view.get().iden
                        $lib.print(`view {$iden}`)
                        if ($iden = $lib.globals.get(view00)) { $lib.view.del($lib.globals.get(view01)) }
                    },
                    onlayer=${
                        $lib.print(`layer {$layer}`)
                        if ($layer = $lib.globals.get(layr02)) { $lib.layer.del($lib.globals.get(layr03)) }
                    },
                )
            """
            mesgs = await core.stormlist(q)
            self.stormIsInWarn(f'Layer {layr03} (loopdel) was deleted before it could be migrated.', mesgs)
            self.stormIsInWarn(f'View {view01} was deleted before it could be migrated.', mesgs)
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'layer {layrlow}',
                f'layer {layrfree}',
                f'layer {layr01}',
                f'layer {layr02}',
            ], getPrints(mesgs))
            self.none(core.getView(view01))
            self.none(core.getLayer(layr03))

            # views and layers deleted by their own callback are warned about, and the write
            # layer of a view which was migrated is not passed to onlayer once it is deleted
            await core.delLayer(layr01)

            vdef01 = await core.getView(view00).fork({'name': 'loopfork'}, {'name': 'loopfork'})
            view01 = vdef01['iden']
            layr01 = vdef01['layers'][0]['iden']
            await core.setStormVar('view01', view01)

            q = """
                $lib.model.migration.loop(
                    ${
                        $iden = $lib.view.get().iden
                        $lib.print(`view {$iden}`)
                        if ($iden = $lib.globals.get(view01)) {
                            $lib.view.del($iden)
                            $lib.view.get($iden)
                        }
                    },
                    onlayer=${
                        $lib.print(`layer {$layer}`)
                        if ($layer = $lib.globals.get(layr02)) {
                            $lib.layer.del($layer)
                            $lib.layer.get($layer)
                        }
                    },
                )
            """
            mesgs = await core.stormlist(q)
            self.stormIsInWarn(f'Layer {layr02} was deleted while being migrated.', mesgs)
            self.stormIsInWarn(f'View {view01} (loopfork) was deleted while being migrated.', mesgs)
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'view {view01}',
                f'layer {layrlow}',
                f'layer {layrfree}',
                f'layer {layr02}',
            ], getPrints(mesgs))
            self.none(core.getView(view01))
            self.none(core.getLayer(layr02))
            self.nn(core.getLayer(layr01))

            # views and layers created by a callback are visited by a later pass, and a layer
            # which became the write layer of a new view is passed to onview instead of onlayer
            q = """
                $lib.model.migration.loop(
                    ${
                        $view = $lib.view.get()
                        $lib.print(`view {$view.get(name)}`)
                        if ($view.iden = $lib.globals.get(view00)) { $lib.view.add(($lib.globals.get(layr00),), name=loopnew) }
                    },
                    onlayer=${
                        $lib.print(`layer {$lib.layer.get($layer).get(name)}`)
                        if ($layer = $lib.globals.get(layrlow)) {
                            $lib.layer.add(({"name": "loopnew"}))
                            $lib.view.add(($lib.globals.get(layrfree),), name=freeview)
                        }
                    },
                )
            """
            mesgs = await core.stormlist(q)
            self.stormHasNoWarnErr(mesgs)
            prints = getPrints(mesgs)
            self.eq(['view loopnew', 'view freeview', 'layer loopnew'], prints[-3:])
            self.lt(prints.index('view loopview'), prints.index('layer lowlayr'))
            self.notin('layer freelayr', prints)
            self.notin('layer looplayr', prints)
            self.len(1, [p for p in prints if p == 'layer loopnew'])
            self.len(1, [p for p in prints if p == 'view loopnew'])

            # reverse runs onview for child views before their parents, without changing the
            # onlayer order
            for view in list(core.views.values()):
                if view.info.get('name') in ('loopnew', 'freeview'):
                    await core.delView(view.iden)

            vdef01 = await core.getView(view00).fork()
            view01 = vdef01['iden']
            vdef02 = await core.getView(view01).fork()
            view02 = vdef02['iden']
            await core.setStormVar('view02', view02)

            q = """
                $lib.model.migration.loop(
                    ${ $lib.print(`view {$lib.view.get().iden}`) },
                    onlayer=${ $lib.print(`layer {$layer}`) },
                    reverse=$reverse,
                )
            """
            mesgs = await core.stormlist(q, opts={'vars': {'reverse': False}})
            self.stormHasNoWarnErr(mesgs)
            fwdprints = getPrints(mesgs)
            fwdlayrs = [p for p in fwdprints if p.startswith('layer ')]
            self.eq([
                f'view {defview.iden}',
                f'view {view00}',
                f'view {view01}',
                f'view {view02}',
            ], fwdprints[:4])
            self.eq(fwdprints[4:], fwdlayrs)
            self.isin(f'layer {layrlow}', fwdlayrs)

            mesgs = await core.stormlist(q, opts={'vars': {'reverse': True}})
            self.stormHasNoWarnErr(mesgs)
            self.eq([
                f'view {view02}',
                f'view {view01}',
                f'view {view00}',
                f'view {defview.iden}',
            ] + fwdlayrs, getPrints(mesgs))

            # views created by a callback during a reverse loop are visited by a later pass
            q = """
                $lib.model.migration.loop(
                    ${
                        $view = $lib.view.get()
                        $lib.print(`view {$view.iden}`)
                        if ($view.iden = $lib.globals.get(view02)) { $view.fork(name=revfork) }
                    },
                    onlayer=${ $lib.print(`layer {$layer}`) },
                    reverse=$lib.true,
                )
            """
            mesgs = await core.stormlist(q)
            self.stormHasNoWarnErr(mesgs)
            prints = getPrints(mesgs)
            self.eq([
                f'view {view02}',
                f'view {view01}',
                f'view {view00}',
                f'view {defview.iden}',
            ] + fwdlayrs, prints[:-1])
            revfork = [v for v in core.views.values() if v.info.get('name') == 'revfork']
            self.len(1, revfork)
            self.eq(f'view {revfork[0].iden}', prints[-1])

    async def test_stormlib_model_migrations_risk_hasvuln_vulnerable(self):

        async with self.getTestCore() as core:

            await core.nodes('$lib.model.ext.addTagProp(test, (str, ({})), ({}))')
            await core.nodes('$lib.model.ext.addFormProp(risk:hasvuln, _test, (ps:contact, ({})), ({}))')

            await core.nodes('[ risk:vuln=* it:prod:softver=* +#test ]')

            opts = {
                'vars': {
                    'guid00': (guid00 := 'c6f158a4d8e267a023b06415a04bf583'),
                    'guid01': (guid01 := 'e98f7eada5f5057bc3181ab3fab1f7d5'),
                    'guid02': (guid02 := '99b27f37f5cc1681ad0617e7c97a4094'),
                }
            }

            # nodes with 1 vulnerable node get matching guids
            # all data associated with hasvuln (except ext props) are migrated

            nodes = await core.nodes('''
                [ risk:hasvuln=$guid00
                    :software={ it:prod:softver#test }
                    :vuln={ risk:vuln#test }
                    :_test={[ ps:contact=* ]}
                    .seen=(2010, 2011)
                    +#test=(2012, 2013)
                    +#test.foo:test=hi
                    <(seen)+ {[ meta:source=* :name=foo ]}
                    +(refs)> {[ ps:contact=* :name=bar ]}
                ]
                $node.data.set(baz, bam)
                $n=$node -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n) }
            ''', opts=opts)
            self.len(1, nodes)
            self.eq(guid00, nodes[0].ndef[1])
            self.eq([
                ('test', (s_time.parse('2012'), s_time.parse('2013'))),
                ('test.foo', (None, None))
            ], nodes[0].getTags())
            self.eq('hi', nodes[0].getTagProp('test.foo', 'test'))
            self.eq('bam', await nodes[0].getData('baz'))

            self.len(1, await core.nodes('risk:vulnerable#test <(seen)- meta:source +:name=foo'))
            self.len(1, await core.nodes('risk:vulnerable#test -(refs)> ps:contact +:name=bar'))
            self.len(1, await core.nodes('risk:vulnerable#test :vuln -> risk:vuln +#test'))
            self.len(1, await core.nodes('risk:vulnerable#test :node -> * +it:prod:softver +#test'))

            # migrate guids - node existence not required

            nodes = await core.nodes('''
                [ risk:hasvuln=$guid01
                    :software=$lib.guid()
                    :vuln=$lib.guid()
                ]
                $n=$node -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n) }
            ''', opts=opts)
            self.len(1, nodes)
            self.eq(guid01, nodes[0].ndef[1])
            self.nn(nodes[0].get('node'))
            self.nn(nodes[0].get('vuln'))

            # multi-prop - unique guids by prop

            nodes = await core.nodes('''
                [ risk:hasvuln=$guid02
                    :hardware={[ it:prod:hardware=* ]}
                    :host={[ it:host=* ]}
                    :item={[ mat:item=* ]}
                    :org={[ ou:org=* ]}
                    :person={[ ps:person=* ]}
                    :place={[ geo:place=* ]}
                    :software={ it:prod:softver#test }
                    :spec={[ mat:spec=* ]}
                    :vuln={ risk:vuln#test }
                    +#test2
                ]
                $n=$node -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n) }
            ''', opts=opts)
            self.len(8, nodes)
            self.false(any(n.ndef[1] == guid02 for n in nodes))
            self.true(all(n.hasTag('test2') for n in nodes))
            nodes.sort(key=lambda n: n.get('node'))
            self.eq(
                ['geo:place', 'it:host', 'it:prod:hardware', 'it:prod:softver',
                 'mat:item', 'mat:spec', 'ou:org', 'ps:person'],
                [n.get('node')[0] for n in nodes]
            )

            self.len(2, await core.nodes('it:prod:softver#test -> risk:vulnerable +{ :vuln -> risk:vuln +#test }'))

            # nodata

            self.len(1, await core.nodes('risk:vulnerable=$guid00 $node.data.pop(baz)', opts=opts))

            nodes = await core.nodes('''
                risk:hasvuln=$guid00 $n=$node
                -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n, nodata=$lib.true) }
            ''', opts=opts)
            self.len(1, nodes)
            self.none(await nodes[0].getData('baz'))

            # no-ops

            self.len(0, await core.nodes('''
                [ risk:hasvuln=* ]
                $n=$node -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n) }
            '''))

            self.len(0, await core.nodes('''
                [ risk:hasvuln=* :vuln={[ risk:vuln=* ]} ]
                $n=$node -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n) }
            '''))

            self.len(0, await core.nodes('''
                [ risk:hasvuln=* :host={[ it:host=* ]} ]
                $n=$node -> { yield $lib.model.migration.s.riskHasVulnToVulnerable($n) }
            '''))

            # perms

            lowuser = await core.auth.addUser('low')
            aslow = {'user': lowuser.iden}

            await lowuser.addRule((True, ('node', 'tag', 'add')))

            await core.nodes('''
                [ risk:hasvuln=*
                    :vuln={[ risk:vuln=* ]}
                    :host={[ it:host=* ]}
                    .seen=2010
                    +#test.low
                ]
            ''')

            scmd = '''
                risk:hasvuln#test.low $n=$node
                -> {
                   yield $lib.model.migration.s.riskHasVulnToVulnerable($n)
                }
            '''

            with self.raises(s_exc.AuthDeny) as ectx:
                await core.nodes(scmd, opts=aslow)
            self.eq(perm := 'node.add.risk:vulnerable', ectx.exception.errinfo['perm'])
            await lowuser.addRule((True, perm.split('.')))

            with self.raises(s_exc.AuthDeny) as ectx:
                await core.nodes(scmd, opts=aslow)
            self.eq(perm := 'node.prop.set.risk:vulnerable.vuln', ectx.exception.errinfo['perm'])
            await lowuser.addRule((True, perm.split('.')))

            with self.raises(s_exc.AuthDeny) as ectx:
                await core.nodes(scmd, opts=aslow)
            self.eq(perm := 'node.prop.set.risk:vulnerable.node', ectx.exception.errinfo['perm'])
            await lowuser.addRule((True, perm.split('.')))

            with self.raises(s_exc.AuthDeny) as ectx:
                await core.nodes(scmd, opts=aslow)
            self.eq(perm := 'node.prop.set.risk:vulnerable..seen', ectx.exception.errinfo['perm'])
            await lowuser.addRule((True, perm.split('.', maxsplit=4)))

            self.len(1, await core.nodes(scmd, opts=aslow))

            # bad inputs

            with self.raises(s_exc.BadArg) as ectx:
                await core.nodes('[ it:host=* ] $lib.model.migration.s.riskHasVulnToVulnerable($node)')
            self.isin('only accepts risk:hasvuln nodes', ectx.exception.errinfo['mesg'])

            with self.raises(s_exc.BadArg) as ectx:
                await core.nodes('$lib.model.migration.s.riskHasVulnToVulnerable(newp)')
            self.isin('must be a node', ectx.exception.errinfo['mesg'])

    async def test_stormlib_model_migration_s_inet_ssl_to_tls_servercert(self):
        async with self.getRegrCore('inet_ssl_to_tls_servercert') as core:
            nodes = await core.nodes('meta:source')
            self.len(1, nodes)

            nodes = await core.nodes('meta:source -(seen)> *')
            self.len(3, nodes)
            for node in nodes:
                self.eq(node.ndef[0], 'inet:ssl:cert')

            nodes = await core.nodes('inet:ssl:cert')
            self.len(3, nodes)

            nodes = await core.nodes('file:bytes')
            self.len(3, nodes)

            nodes = await core.nodes('crypto:x509:cert')
            self.len(2, nodes)

            nodes = await core.nodes('inet:tls:servercert')
            self.len(0, nodes)

            q = 'inet:ssl:cert | $lib.model.migration.s.inetSslCertToTlsServerCert($node)'
            await core.nodes(q)

            nodes = await core.nodes('file:bytes')
            self.len(3, nodes)

            nodes = await core.nodes('crypto:x509:cert')
            self.len(3, nodes)

            nodes = await core.nodes('inet:tls:servercert')
            self.len(3, nodes)

            nodes = await core.nodes('crypto:x509:cert=(cert1,)')
            self.len(1, nodes)
            cert1 = nodes[0]

            nodes = await core.nodes('inet:tls:servercert:server="tcp://1.2.3.4:443"')
            self.len(1, nodes)
            self.eq(nodes[0].get('.seen'), (1688947200000, 1688947200001))
            self.eq(nodes[0].get('server'), 'tcp://1.2.3.4:443')
            self.eq(nodes[0].get('cert'), cert1.ndef[1])
            self.isin('ssl.migration.one', nodes[0].tags)

            nodes = await core.nodes('crypto:x509:cert=(cert2,)')
            self.len(1, nodes)
            cert2 = nodes[0]

            nodes = await core.nodes('inet:tls:servercert:server="tcp://[fe80::1]:8080"')
            self.len(1, nodes)
            self.none(nodes[0].get('.seen'))
            self.eq(nodes[0].get('server'), 'tcp://[fe80::1]:8080')
            self.eq(nodes[0].get('cert'), cert2.ndef[1])
            self.isin('ssl.migration.two', nodes[0].tags)

            sha256 = 'aa0366ffb013ba2053e45cd7e4bcc8acd6a6c1bafc82eddb4e155876734c5e25'
            opts = {'vars': {'sha256': sha256}}

            nodes = await core.nodes('file:bytes=$sha256', opts=opts)
            self.len(1, nodes)
            file = nodes[0]

            # This cert was created by the migration code so do a little extra
            # checking
            nodes = await core.nodes('crypto:x509:cert:file=$sha256', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].get('file'), file.ndef[1])
            self.eq(nodes[0].ndef, ('crypto:x509:cert', s_common.guid(sha256)))
            cert3 = nodes[0]

            nodes = await core.nodes('inet:tls:servercert:server="tcp://8.8.8.8:53" $node.data.load(foo)')
            self.len(1, nodes)
            self.none(nodes[0].get('.seen'))
            self.eq(nodes[0].get('server'), 'tcp://8.8.8.8:53')
            self.eq(nodes[0].get('cert'), cert3.ndef[1])
            self.isin('ssl.migration.three', nodes[0].tags)
            self.eq(nodes[0].nodedata, {'foo': 'bar'})

            # Check that edges were migrated
            nodes = await core.nodes('meta:source -(seen)> *')
            self.len(6, nodes)
            self.sorteq(
                [k.ndef[0] for k in nodes],
                (
                    'inet:ssl:cert', 'inet:ssl:cert', 'inet:ssl:cert',
                    'inet:tls:servercert', 'inet:tls:servercert', 'inet:tls:servercert',
                )
            )

            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('inet:server | $lib.model.migration.s.inetSslCertToTlsServerCert($node)')
            self.isin(', not inet:server', exc.exception.get('mesg'))

        async with self.getRegrCore('inet_ssl_to_tls_servercert') as core:
            q = 'inet:ssl:cert | $lib.model.migration.s.inetSslCertToTlsServerCert($node, nodata=$lib.true)'
            await core.nodes(q)

            nodes = await core.nodes('inet:tls:servercert:server="tcp://8.8.8.8:53" $node.data.load(foo)')
            self.len(1, nodes)
            self.none(nodes[0].get('.seen'))
            self.eq(nodes[0].get('server'), 'tcp://8.8.8.8:53')
            self.eq(nodes[0].get('cert'), cert3.ndef[1])
            self.isin('ssl.migration.three', nodes[0].tags)
            self.eq(nodes[0].nodedata, {'foo': None})

    async def test_stormlib_model_migrations_inet_service_message_client(self):

        async with self.getTestCore() as core:

            await core.nodes('''[
                (inet:service:message=* :client:address=1.2.3.4 :client=2.3.4.5)
                (inet:service:message=* :client:address=3.4.5.6)
                (inet:service:message=* :client=4.5.6.7)
            ]''')

            nodes = await core.nodes('''
                inet:service:message
                $lib.model.migration.s.inetServiceMessageClientAddress($node)
            ''')

            self.len(3, nodes)

            for node in nodes:
                self.none(node.get('client:address'))

            exp = ['tcp://2.3.4.5', 'tcp://3.4.5.6', 'tcp://4.5.6.7']
            self.sorteq(exp, [n.get('client') for n in nodes])

            ndata = [n for n in nodes if await n.getData('migration:inet:service:message:client:address')]
            self.len(1, ndata)
            self.eq(ndata[0].get('client'), 'tcp://2.3.4.5')
            self.eq(await ndata[0].getData('migration:inet:service:message:client:address'), 'tcp://1.2.3.4')

            await core.addTagProp('score', ('int', {}), {})
            await core.addFormProp('risk:alert', '_foo:instance', ('inet:service:instance', {}), {})
            await core.addFormProp('risk:alert', '_bar:instance', ('inet:service:instance', {}), {})
            await core.addFormProp('risk:alert', '_bar:platform', ('inet:service:platform', {}), {})

            await core.nodes('''
                [
                    (inet:service:platform=(slack,) :name=slack)
                    (inet:service:platform=(other,) :name=other)
                    (inet:service:account=(visi,))
                    (inet:service:tenant=(vtx,))
                    (inet:service:app=(app,))
                    (meta:source=(src,))
                    (inet:service:instance=(bare,))
                    (inet:web:instance=(webinst,))
                ]
                | spin |

                [ inet:service:instance=(vtx,)
                    :id=T1234
                    :platform=(slack,)
                    :url=https://vertex.slack.com
                    :name="vertex slack"
                    :desc="the vertex slack"
                    :period=(2020, 2021)
                    :status=available
                    :creator=(visi,)
                    :owner=(visi,)
                    :tenant=(vtx,)
                    :app=(app,)
                    .seen=(2022, 2023)
                    +#foo.bar
                    +#foo:score=10
                    <(refs)+ { meta:source=(src,) }
                    +(refs)> { inet:service:account=(visi,) }
                ]
                $node.data.set(hehe, haha)
                | spin |

                [
                    (inet:service:account=(acct,) :instance=(vtx,) :platform=(slack,)
                        :id=24156b84d7dcb4517c5b5444f00cd25e)
                    (inet:service:message=(mesg,) :instance=(vtx,))
                    (inet:service:login=(login,) :instance=(vtx,) :platform=(other,))
                    (risk:alert=(alert,) :service:instance=(vtx,) :service:platform=(slack,)
                        :_foo:instance=(vtx,) :_bar:instance=(vtx,) :_bar:platform=(other,))
                    (it:log:event=(event,) :service:instance=(vtx,))
                    (it:exec:query=(query,) :service:instance=(vtx,) :service:platform=(other,))
                    (inet:service:account=(acct2,) :instance=(bare,))
                ]
            ''')

            q = '''
                inet:service:instance=(vtx,)
                $plat = $lib.model.migration.s.inetServiceInstanceToPlatform($node)
                return(($plat.form(), $plat.value()))
            '''
            instiden = s_common.guid(('vtx',))
            self.eq(('inet:service:platform', instiden), await core.callStorm(q))

            nodes = await core.nodes('inet:service:platform=(vtx,)')
            self.len(1, nodes)
            plat = nodes[0]
            self.eq(plat.get('parent'), s_common.guid(('slack',)))
            self.eq(plat.get('id'), 'T1234')
            self.eq(plat.get('url'), 'https://vertex.slack.com')
            self.eq(plat.get('name'), 'vertex slack')
            self.eq(plat.get('desc'), 'the vertex slack')
            self.eq(plat.get('period'), (1577836800000, 1609459200000))
            self.eq(plat.get('status'), 30)
            self.eq(plat.get('creator'), s_common.guid(('visi',)))
            self.eq(plat.get('tenant'), s_common.guid(('vtx',)))
            self.eq(plat.get('.seen'), (1640995200000, 1672531200000))
            self.nn(plat.getTag('foo.bar'))
            self.eq(plat.getTagProp('foo', 'score'), 10)
            self.eq(await plat.getData('hehe'), 'haha')
            self.eq(await plat.getData('migration:inet:service:instance:owner'), s_common.guid(('visi',)))
            self.eq(await plat.getData('migration:inet:service:instance:app'), s_common.guid(('app',)))
            self.len(1, await core.nodes('inet:service:platform=(vtx,) <(refs)- meta:source'))
            self.len(1, await core.nodes('inet:service:platform=(vtx,) -(refs)> inet:service:account'))

            # the instance node is left in place
            self.len(1, await core.nodes('inet:service:instance=(vtx,)'))

            nodes = await core.nodes('inet:service:account=(acct,)')
            self.none(nodes[0].get('instance'))
            self.eq(nodes[0].get('id'), instiden)
            self.eq(nodes[0].get('platform'), instiden)

            nodes = await core.nodes('inet:service:message=(mesg,)')
            self.none(nodes[0].get('instance'))
            self.eq(nodes[0].get('platform'), instiden)

            nodes = await core.nodes('inet:service:login=(login,)')
            self.none(nodes[0].get('instance'))
            self.eq(nodes[0].get('platform'), s_common.guid(('other',)))
            self.eq(await nodes[0].getData('migration:inet:service:login:instance'), instiden)

            nodes = await core.nodes('risk:alert=(alert,)')
            self.none(nodes[0].get('service:instance'))
            self.eq(nodes[0].get('service:platform'), instiden)
            self.eq(nodes[0].get('_foo:instance'), instiden)
            self.none(nodes[0].get('_bar:instance'))
            self.eq(nodes[0].get('_bar:platform'), s_common.guid(('other',)))
            self.eq(await nodes[0].getData('migration:risk:alert:_bar:instance'), instiden)
            self.none(await nodes[0].getData('migration:risk:alert:service:instance'))

            nodes = await core.nodes('it:log:event=(event,)')
            self.none(nodes[0].get('service:instance'))
            self.eq(nodes[0].get('service:platform'), instiden)

            nodes = await core.nodes('it:exec:query=(query,)')
            self.none(nodes[0].get('service:instance'))
            self.eq(nodes[0].get('service:platform'), s_common.guid(('other',)))
            self.eq(await nodes[0].getData('migration:it:exec:query:service:instance'), instiden)

            nodes = await core.nodes('inet:service:account=(acct2,)')
            self.eq(nodes[0].get('instance'), s_common.guid(('bare',)))

            # re-running is idempotent
            self.eq(('inet:service:platform', instiden), await core.callStorm(q))
            self.len(1, await core.nodes('inet:service:platform=(vtx,)'))
            self.len(1, await core.nodes('inet:service:platform=(vtx,) <(refs)- meta:source'))
            self.len(4, await core.nodes('inet:service:platform=(vtx,) <- *'))
            nodes = await core.nodes('risk:alert=(alert,)')
            self.eq(nodes[0].get('_foo:instance'), instiden)

            # an instance with no props and nodata
            q = '''
                inet:service:instance=(bare,) $node.data.set(nope, nope)
                return($lib.model.migration.s.inetServiceInstanceToPlatform($node, nodata=(true)))
            '''
            await core.callStorm(q)
            nodes = await core.nodes('inet:service:platform=(bare,)')
            self.len(1, nodes)
            self.none(nodes[0].get('parent'))
            self.none(nodes[0].get('name'))
            self.none(await nodes[0].getData('nope'))
            self.none(await nodes[0].getData('migration:inet:service:instance:owner'))

            nodes = await core.nodes('inet:service:account=(acct2,)')
            self.none(nodes[0].get('instance'))
            self.eq(nodes[0].get('platform'), s_common.guid(('bare',)))

            # an instance whose :platform shares its guid does not become its own parent
            acme = await core.callStorm('''
                $plat = {[ inet:service:platform=({"name": "acme chat"}) ]}
                $inst = {[ inet:service:instance=({"name": "acme chat"}) :platform=$plat :name="acme chat" ]}
                [ inet:service:account=(acmeacct,) :instance=$inst :platform=$plat ]
                return($plat.value())
            ''')
            nodes = await core.nodes('inet:service:instance=({"name": "acme chat"})')
            self.eq(acme, nodes[0].ndef[1])
            self.eq(acme, nodes[0].get('platform'))

            msgs = await core.stormlist('''
                inet:service:instance=({"name": "acme chat"})
                $lib.model.migration.s.inetServiceInstanceToPlatform($node)
            ''')
            self.stormIsInWarn(f'inet:service:instance={acme} has the same guid as the instance', msgs)
            self.stormIsInWarn(':parent was not set', msgs)

            nodes = await core.nodes('inet:service:platform=({"name": "acme chat"})')
            self.len(1, nodes)
            self.eq(acme, nodes[0].ndef[1])
            self.none(nodes[0].get('parent'))
            self.eq(nodes[0].get('name'), 'acme chat')

            nodes = await core.nodes('inet:service:account=(acmeacct,)')
            self.none(nodes[0].get('instance'))
            self.eq(nodes[0].get('platform'), acme)
            self.none(await nodes[0].getData('migration:inet:service:account:instance'))

            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('inet:web:instance | $lib.model.migration.s.inetServiceInstanceToPlatform($node)')
            self.isin(', not inet:web:instance', exc.exception.get('mesg'))

    async def test_stormlib_model_migrations_inet_whois_email(self):

        async with self.getTestCore() as core:

            text = '''
                Registrant: Bob@Vertex.LINK
                Admin: jimbob@vertex.link
                Tech: bob@vertex.link.au
                Abuse: carol@vertex.link
            '''
            opts = {'vars': {'text': text}}

            # the edges which the :text hook adds are the edges the helper adds
            nodes = await core.nodes('[ inet:whois:rec=(hook.link, 2020) :text=$text ] -(refs)> inet:email', opts=opts)
            hookrefs = sorted(n.ndef[1] for n in nodes)
            self.eq(hookrefs, ['bob@vertex.link', 'bob@vertex.link.au', 'carol@vertex.link', 'jimbob@vertex.link'])

            await core.nodes('''[
                (inet:whois:rec=(vertex.link, 2020) :text=$text)
                (inet:whois:rec=(vertex.link, 2021) :text="jimbob@vertex.link bob@vertex.link.au")
                (inet:whois:rec=(vertex.link, 2022) :text="no emails here")
                (inet:whois:rec=(vertex.link, 2023))
                (inet:whois:rec=(woot.com, 2020) :text="bob@vertex.link")
            ]''', opts=opts)

            # records whose :text was set before the hook added edges
            await core.nodes('inet:whois:rec [ -(refs)> { inet:email } ]')
            self.len(0, await core.nodes('inet:whois:rec -(refs)> *'))

            q = '''
                [ inet:whois:email=(vertex.link, $email) ]
                return($lib.model.migration.s.inetWhoisEmailToRefs($node))
            '''

            # an email matches regardless of case, and not as part of a longer email
            for email in ('bob@vertex.link', 'carol@vertex.link', 'jimbob@vertex.link', 'bob@vertex.link.au'):
                self.true(await core.callStorm(q, opts={'vars': {'email': email}}))

            nodes = await core.nodes('inet:whois:rec=(vertex.link, 2020) -(refs)> inet:email')
            self.eq(hookrefs, sorted(n.ndef[1] for n in nodes))

            nodes = await core.nodes('inet:whois:rec=(vertex.link, 2021) -(refs)> inet:email')
            self.eq(['bob@vertex.link.au', 'jimbob@vertex.link'], sorted(n.ndef[1] for n in nodes))

            self.len(0, await core.nodes('inet:whois:rec=(vertex.link, 2022) -(refs)> *'))
            self.len(0, await core.nodes('inet:whois:rec=(vertex.link, 2023) -(refs)> *'))
            self.len(0, await core.nodes('inet:whois:rec:fqdn=woot.com -(refs)> *'))

            # the inet:whois:email nodes are not deleted
            self.len(4, await core.nodes('inet:whois:email'))

            # running it again changes nothing
            self.true(await core.callStorm(q, opts={'vars': {'email': 'bob@vertex.link'}}))
            self.len(4, await core.nodes('inet:whois:rec=(vertex.link, 2020) -(refs)> inet:email'))

            # no record holds the email
            msgs = await core.stormlist('''
                [ inet:whois:email=(vertex.link, nobody@vertex.link) ]
                $lib.print(`linked={$lib.model.migration.s.inetWhoisEmailToRefs($node)}`)
            ''')
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('linked=false', msgs)
            self.stormIsInWarn('so no edge was added for inet:whois:email=(vertex.link, nobody@vertex.link)', msgs)
            self.len(1, await core.nodes('inet:whois:email=(vertex.link, nobody@vertex.link)'))
            self.len(0, await core.nodes('inet:email=nobody@vertex.link <(refs)- *'))

            # a fqdn with no records
            msgs = await core.stormlist('''
                [ inet:whois:email=(newp.link, visi@newp.link) ]
                $lib.model.migration.s.inetWhoisEmailToRefs($node)
            ''')
            self.stormIsInWarn('inet:whois:email=(newp.link, visi@newp.link)', msgs)

            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm('inet:fqdn=vertex.link return($lib.model.migration.s.inetWhoisEmailToRefs($node))')
            self.isin('only accepts inet:whois:email nodes, not inet:fqdn', exc.exception.get('mesg'))

            # each view is migrated in its own write layer
            fork = (await core.view.fork())['iden']
            forkopts = {'view': fork}

            await core.nodes('''
                [ inet:whois:rec=(vertex.link, 2024) :text="dave@vertex.link" ]
                [ -(refs)> { inet:email } ]
                [ inet:whois:email=(vertex.link, dave@vertex.link) ]
            ''', opts=forkopts)

            await core.nodes('''
                $lib.model.migration.loop(${
                    inet:whois:email
                    $lib.model.migration.s.inetWhoisEmailToRefs($node)
                })
            ''')

            self.len(1, await core.nodes('inet:whois:rec=(vertex.link, 2024) -(refs)> inet:email=dave@vertex.link',
                                         opts=forkopts))
            self.len(0, await core.nodes('inet:email=dave@vertex.link'))
            self.len(0, await core.nodes('inet:whois:email=(vertex.link, dave@vertex.link)'))

            # the fork's write layer only holds the edge of the record it holds
            forklayr = core.getView(fork).layers[0]
            edges = [e async for e in forklayr.getEdges(verb='refs')]
            self.len(1, edges)

    async def test_stormlib_model_migration_fuse(self):

        async with self.getTestCore() as core:

            # --- Validation errors ---

            await core.nodes('[ test:str=fuse-src00 test:str=fuse-dst00 ]')

            # src must be a node
            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=fuse-src00 $lib.model.migration.fuse($node, newp)')

            # dst must be a node
            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=fuse-src00 $lib.model.migration.fuse(newp, $node)')

            # src and dst must be the same form
            guidval = s_common.guid()
            opts = {'vars': {'guidval': guidval}}
            await core.nodes('[ test:guid=$guidval ]', opts=opts)
            with self.raises(s_exc.BadArg):
                await core.nodes('test:str=fuse-src00 $n=$node -> { test:guid=$guidval $lib.model.migration.fuse($n, $node) }', opts=opts)

            # src runt form raises IsRuntForm
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=beep $n=$node -> { test:runt=boop $lib.model.migration.fuse($n, $node) }')

            # self-fuse warns and no-ops
            mesgs = await core.stormlist(
                'test:str=fuse-src00 $lib.model.migration.fuse($node, $node)')
            self.stormIsInWarn('src and dst are the same node', mesgs)
            self.len(1, await core.nodes('test:str=fuse-src00'))

            # --- Basic happy path ---

            await core.addTagProp('tp', ('str', {}), {})
            await core.addFormProp('test:str', '_efoo', ('str', {}), {})

            opts = {'vars': {'hsrc': 'hp-src', 'hdst': 'hp-dst'}}

            await core.nodes('''
                [ test:str=$hsrc
                    :hehe=srcval
                    :tick=2020
                    .seen=(2010, 2020)
                    +#foo.bar=(2015, 2016)
                    +#foo.bar:tp=src-tp
                    +#src.only
                    :_efoo=srcext
                ]
                $node.data.set(k1, src-k1)
                $node.data.set(k2, src-k2)
            ''', opts=opts)

            await core.nodes('''
                [ test:str=$hdst
                    :hehe=dstval
                    :tick=2019
                    .seen=(2015, 2025)
                    +#foo.bar=(2018, 2022)
                    +#foo.bar:tp=dst-tp
                    +#dst.only
                    :_efoo=dstext
                ]
                $node.data.set(k1, dst-k1)
                $node.data.set(k3, dst-k3)
            ''', opts=opts)

            dstcreated = (await core.nodes('test:str=$hdst', opts=opts))[0].get('.created')
            self.nn(dstcreated)

            # set up N1 and N2 edges on src
            await core.nodes('[ test:str=hp-edge-other ]')
            await core.nodes('test:str=$hsrc [ +(refs)> { test:str=hp-edge-other } ]', opts=opts)
            await core.nodes('test:str=hp-edge-other [ +(seen)> { test:str=$hsrc } ]', opts=opts)

            await core.nodes('test:str=$hsrc $n=$node -> { test:str=$hdst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            # src is deleted
            self.len(0, await core.nodes('test:str=$hsrc', opts=opts))

            nodes = await core.nodes('test:str=$hdst', opts=opts)
            self.len(1, nodes)
            dst = nodes[0]

            # primary props: dst wins on conflict, since dst is the survivor
            self.eq('dstval', dst.get('hehe'))
            self.eq(s_time.parse('2019'), dst.get('tick'))

            # .created is preserved from dst, since it is read only
            self.eq(dstcreated, dst.get('.created'))

            # .seen is unioned by the storage layer regardless of conflict policy:
            # (min(2010,2015), max(2020,2025))
            self.eq((s_time.parse('2010'), s_time.parse('2025')), dst.get('.seen'))

            # tags: both sets present
            self.isin('foo.bar', dst.tags)
            self.isin('dst.only', dst.tags)
            self.isin('src.only', dst.tags)

            # tag ival: union (min(2015,2018), max(2016,2022))
            self.eq((s_time.parse('2015'), s_time.parse('2022')), dst.tags.get('foo.bar'))

            # tagprop: dst wins on conflict
            self.eq('dst-tp', dst.getTagProp('foo.bar', 'tp'))

            # nodedata: dst wins k1 on conflict, additive k2 and k3
            self.eq('dst-k1', await dst.getData('k1'))
            self.eq('src-k2', await dst.getData('k2'))
            self.eq('dst-k3', await dst.getData('k3'))

            # ext prop: dst wins on conflict
            self.eq('dstext', dst.get('_efoo'))

            # N1 edge (src -(refs)> other) becomes dst -(refs)> other
            edgeother = (await core.nodes('test:str=hp-edge-other'))[0]
            n1edges = [e async for e in dst.iterEdgesN1()]
            self.isin(('refs', edgeother.iden()), n1edges)

            # N2 edge (other -(seen)> src) becomes other -(seen)> dst
            n2edges = [e async for e in dst.iterEdgesN2()]
            self.isin(('seen', edgeother.iden()), n2edges)

            # --- .seen when src has it and dst does not ---

            opts = {'vars': {'ssrc': 'seen-src', 'sdst': 'seen-dst'}}
            await core.nodes('[ test:str=$ssrc .seen=(2020, 2021) test:str=$sdst ]', opts=opts)

            await core.nodes('test:str=$ssrc $n=$node -> { test:str=$sdst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$ssrc', opts=opts))
            nodes = await core.nodes('test:str=$sdst', opts=opts)
            self.len(1, nodes)
            self.eq((s_time.parse('2020'), s_time.parse('2021')), nodes[0].get('.seen'))

            # --- Form-typed scalar ref rewrite ---

            opts = {'vars': {'r1src': 'ref-scalar-src', 'r1dst': 'ref-scalar-dst',
                             'r1guid': s_common.guid()}}
            await core.nodes('[ test:str=$r1src test:str=$r1dst ]', opts=opts)
            await core.nodes('[ test:guid=$r1guid :name=$r1src ]', opts=opts)

            await core.nodes('test:str=$r1src $n=$node -> { test:str=$r1dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$r1src', opts=opts))
            nodes = await core.nodes('test:guid=$r1guid', opts=opts)
            self.len(1, nodes)
            self.eq('ref-scalar-dst', nodes[0].get('name'))

            # --- Form-typed array ref rewrite ---
            # test:arrayprop:strsnosplit is neither uniq nor sorted, so each reference to src
            # is swapped in place and the array keeps its length and its element order. A
            # uniq array would collapse the duplicate; this one has opted out of that.

            opts = {'vars': {'r2src': 'arr-src', 'r2dst': 'arr-dst', 'r2ap': s_common.guid()}}
            await core.nodes('[ test:str=$r2src test:str=$r2dst ]', opts=opts)
            await core.nodes('[ test:arrayprop=$r2ap :strsnosplit=($r2src, $r2dst) ]', opts=opts)

            await core.nodes('test:str=$r2src $n=$node -> { test:str=$r2dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$r2src', opts=opts))
            nodes = await core.nodes('test:arrayprop=$r2ap', opts=opts)
            self.len(1, nodes)
            arrv = nodes[0].get('strsnosplit')
            self.notin('arr-src', arrv)
            self.eq(('arr-dst', 'arr-dst'), arrv)

            # --- Form-typed array ref rewrite (src only, dst appended) ---

            opts = {'vars': {'r2bsrc': 'arr2-src', 'r2bdst': 'arr2-dst', 'r2bap': s_common.guid()}}
            await core.nodes('[ test:str=$r2bsrc test:str=$r2bdst ]', opts=opts)
            await core.nodes('[ test:arrayprop=$r2bap :strsnosplit=($r2bsrc,) ]', opts=opts)

            await core.nodes('test:str=$r2bsrc $n=$node -> { test:str=$r2bdst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$r2bsrc', opts=opts))
            nodes = await core.nodes('test:arrayprop=$r2bap', opts=opts)
            self.len(1, nodes)
            arrv = nodes[0].get('strsnosplit')
            self.notin('arr2-src', arrv)
            self.isin('arr2-dst', arrv)

            # --- Ndef scalar ref rewrite (via the byndef reverse index) ---

            opts = {'vars': {'r3src': 'ndef-src', 'r3dst': 'ndef-dst', 'r3ref': 'ndef-ref'}}
            await core.nodes('[ test:str=$r3src test:str=$r3dst ]', opts=opts)
            await core.nodes('[ test:str=$r3ref :bar=(test:str, $r3src) ]', opts=opts)

            await core.nodes('test:str=$r3src $n=$node -> { test:str=$r3dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$r3src', opts=opts))
            nodes = await core.nodes('test:str=$r3ref', opts=opts)
            self.len(1, nodes)
            self.eq(('test:str', 'ndef-dst'), nodes[0].get('bar'))

            # --- Ndef array ref rewrite + dedup ---

            opts = {'vars': {'r4src': 'ndefa-src', 'r4dst': 'ndefa-dst', 'r4ref': 'ndefa-ref'}}
            await core.nodes('[ test:str=$r4src test:str=$r4dst ]', opts=opts)
            await core.nodes('[ test:str=$r4ref :ndefs=((test:str, $r4src), (test:str, $r4dst)) ]', opts=opts)

            await core.nodes('test:str=$r4src $n=$node -> { test:str=$r4dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$r4src', opts=opts))
            nodes = await core.nodes('test:str=$r4ref', opts=opts)
            self.len(1, nodes)
            ndefs = nodes[0].get('ndefs')
            self.notin(('test:str', 'ndefa-src'), ndefs)
            self.isin(('test:str', 'ndefa-dst'), ndefs)

            # --- Non-comp read-only ref is rewritten in place ---
            # test:rostr:strref is test:str-typed and read-only but not a comp sub-prop.
            # There is no read-only enforcement in the storage layer, so it is rewritten
            # rather than left dangling at a deleted node. This is documented fuse()
            # behavior and is not warned about.

            opts = {'vars': {'nc1src': 'ncomp-src', 'nc1dst': 'ncomp-dst', 'nc1guid': s_common.guid()}}
            await core.nodes('[ test:str=$nc1src test:str=$nc1dst ]', opts=opts)
            await core.nodes('[ test:rostr=$nc1guid :strref=$nc1src ]', opts=opts)

            mesgs = await core.stormlist(
                'test:str=$nc1src $n=$node -> { test:str=$nc1dst $lib.model.migration.fuse($n, $node) }',
                opts=opts)
            self.stormNotInWarn('rewrote read-only property', mesgs)

            self.len(0, await core.nodes('test:str=$nc1src', opts=opts))

            nodes = await core.nodes('test:rostr=$nc1guid', opts=opts)
            self.len(1, nodes)
            self.eq('ncomp-dst', nodes[0].get('strref'))

            # --- Comp-form read-only ref causes a comp rename ---
            # test:pivcomp:lulz is test:str-typed and read-only, so the comp's primary
            # value changes and the old comp node is fused into the renamed one.

            opts = {'vars': {'c1src': 'comp-src', 'c1dst': 'comp-dst', 'c1targ': 'comp-pivtarg'}}
            await core.nodes('[ test:str=$c1src test:str=$c1dst ]', opts=opts)
            await core.nodes('[ test:pivcomp=($c1targ, $c1src) +#comptag ]', opts=opts)

            await core.nodes('test:str=$c1src $n=$node -> { test:str=$c1dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$c1src', opts=opts))
            self.len(0, await core.nodes('test:pivcomp=($c1targ, $c1src)', opts=opts))
            nodes = await core.nodes('test:pivcomp=($c1targ, $c1dst)', opts=opts)
            self.len(1, nodes)
            self.eq('comp-dst', nodes[0].get('lulz'))

            # the renamed comp carried the old comp's tags over
            self.isin('comptag', nodes[0].tags)

            # --- Cycle: src references dst ---

            opts = {'vars': {'cy1src': 'cycle1-src', 'cy1dst': 'cycle1-dst'}}
            await core.nodes('[ test:str=$cy1src :somestr=$cy1dst test:str=$cy1dst ]', opts=opts)

            await core.nodes('test:str=$cy1src $n=$node -> { test:str=$cy1dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$cy1src', opts=opts))
            nodes = await core.nodes('test:str=$cy1dst', opts=opts)
            self.len(1, nodes)
            self.eq('cycle1-dst', nodes[0].get('somestr'))

            # --- Cycle: dst references src, becoming a self reference ---

            opts = {'vars': {'cy2src': 'cycle2-src', 'cy2dst': 'cycle2-dst'}}
            await core.nodes('[ test:str=$cy2src test:str=$cy2dst :somestr=$cy2src ]', opts=opts)

            await core.nodes('test:str=$cy2src $n=$node -> { test:str=$cy2dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$cy2src', opts=opts))
            nodes = await core.nodes('test:str=$cy2dst', opts=opts)
            self.len(1, nodes)
            self.eq('cycle2-dst', nodes[0].get('somestr'))

            # --- Cycle: src references itself, so the reference follows the node ---

            opts = {'vars': {'cy3src': 'cycle3-src', 'cy3dst': 'cycle3-dst'}}
            await core.nodes(
                '[ test:str=$cy3src :somestr=$cy3src :bar=(test:str, $cy3src) test:str=$cy3dst ]', opts=opts)

            await core.nodes('test:str=$cy3src $n=$node -> { test:str=$cy3dst $lib.model.migration.fuse($n, $node) }',
                             opts=opts)

            self.len(0, await core.nodes('test:str=$cy3src', opts=opts))
            nodes = await core.nodes('test:str=$cy3dst', opts=opts)
            self.len(1, nodes)

            # src referenced itself, so dst references itself rather than the node which is
            # now gone. leaving these pointed at src would dangle, and would also mean a
            # repeat of the same fuse still had references to rewrite.
            self.eq('cycle3-dst', nodes[0].get('somestr'))
            self.eq(('test:str', 'cycle3-dst'), nodes[0].get('bar'))

            # --- A comp form which cannot be re-normalized refuses the fuse ---

            opts = {'vars': {'bnsrc': 'badnorm-src', 'bndst': 'badnorm-dst', 'bntarg': 'badnorm-targ'}}
            await core.nodes('[ test:str=$bnsrc test:str=$bndst ]', opts=opts)
            await core.nodes('[ test:pivcomp=($bntarg, $bnsrc) ]', opts=opts)

            comptype = core.model.form('test:pivcomp').type

            def badnorm(valu):
                raise s_exc.BadTypeValu(mesg='comp norm go boom')

            # Every destination is computed before a single edit is queued, so this refuses
            # the fuse outright. Skipping just that one rename would delete src anyway and
            # leave the comp node's own primary value naming it, since _rewriteRefs() defers
            # a comp key reference to the cascade which just failed.
            with mock.patch.object(comptype, 'norm', badnorm):
                with self.raises(s_exc.BadTypeValu) as cm:
                    await core.nodes(
                        'test:str=$bnsrc $n=$node -> { test:str=$bndst $lib.model.migration.fuse($n, $node) }',
                        opts=opts)

            self.isin('cannot re-normalize comp form', cm.exception.get('mesg'))

            # nothing was applied at all - src, dst and the comp are as they were
            self.len(1, await core.nodes('test:str=$bnsrc', opts=opts))
            self.len(1, await core.nodes('test:str=$bndst', opts=opts))
            self.len(1, await core.nodes('test:pivcomp=($bntarg, $bnsrc)', opts=opts))
            self.len(0, await core.nodes('test:pivcomp=($bntarg, $bndst)', opts=opts))

    async def test_stormlib_model_migration_fuse_ival_merge(self):

        # Interval typed properties and tag properties are unioned by the storage layer
        # rather than one side winning, and this generalizes beyond the special-cased
        # .seen property to any ival-typed prop or tagprop.
        async with self.getTestCore() as core:

            await core.addTagProp('ivaltp', ('ival', {}), {})

            opts = {'vars': {'isrc': (100, 200), 'idst': (300, 400)}}

            await core.nodes('''
                [ test:ival=$isrc :interval=(2020, 2021) +#foo:ivaltp=(2020, 2021) ]
            ''', opts=opts)

            await core.nodes('''
                [ test:ival=$idst :interval=(2022, 2023) +#foo:ivaltp=(2022, 2023) ]
            ''', opts=opts)

            await core.nodes(
                'test:ival=$isrc $n=$node -> { test:ival=$idst $lib.model.migration.fuse($n, $node) }',
                opts=opts)

            self.len(0, await core.nodes('test:ival=$isrc', opts=opts))
            nodes = await core.nodes('test:ival=$idst', opts=opts)
            self.len(1, nodes)

            self.eq((s_time.parse('2020'), s_time.parse('2023')), nodes[0].get('interval'))
            self.eq((s_time.parse('2020'), s_time.parse('2023')), nodes[0].getTagProp('foo', 'ivaltp'))

    async def test_stormlib_model_migration_fuse_multilayer(self):

        async with self.getTestCore() as core:

            # two layers which each independently hold src, and a view over both of them.
            # The fuse must remove src from each layer it lives in, not just the first one
            # the view resolves it from.
            layr0 = await core.callStorm('return($lib.layer.add().iden)')
            layr1 = await core.callStorm('return($lib.layer.add().iden)')

            opts = {'vars': {'layr0': layr0, 'layr1': layr1}}
            view0 = await core.callStorm('return($lib.view.add(($layr0,)).iden)', opts=opts)
            view1 = await core.callStorm('return($lib.view.add(($layr1,)).iden)', opts=opts)
            both = await core.callStorm('return($lib.view.add(($layr1, $layr0)).iden)', opts=opts)

            await core.nodes('[ test:str=ml-src test:str=ml-dst ]', opts={'view': view0})
            await core.nodes('[ test:str=ml-src test:str=ml-dst ]', opts={'view': view1})

            # src really is in both of the view's layers
            nodes = await core.nodes('test:str=ml-src', opts={'view': both})
            self.len(1, nodes)
            self.len(2, [sode for sode in await nodes[0].getStorNodes() if sode.get('valu')])

            tdef = {'cond': 'node:del', 'form': 'test:str', 'storm': '$lib.queue.gen(mlq).put(deleted)'}
            await core.callStorm('return($lib.trigger.add($tdef))',
                                 opts={'vars': {'tdef': tdef}, 'view': both})

            await core.nodes(
                'test:str=ml-src $n=$node -> { test:str=ml-dst $lib.model.migration.fuse($n, $node) }',
                opts={'view': both})

            self.len(0, await core.nodes('test:str=ml-src', opts={'view': both}))
            self.len(0, await core.nodes('test:str=ml-src', opts={'view': view0}))
            self.len(0, await core.nodes('test:str=ml-src', opts={'view': view1}))

            # a fuse fires no triggers, not even where the same edit landed in two of the
            # view's layers. See test_stormlib_model_migration_fuse_no_triggers().
            self.eq(0, await core.callStorm('return($lib.queue.gen(mlq).size())'))

    async def test_stormlib_model_migration_fuse_isnew_per_layer(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=inl-src test:str=inl-dst ]')

            # two independent forks, sharing no layer of their own. dst's comp form already
            # exists in forka (created directly there), but nowhere else. src's comp form,
            # whose rename cascades onto that same dst value, exists only in forkb.
            vdef = await core.view.fork()
            forka = vdef.get('iden')
            vdef = await core.view.fork()
            forkb = vdef.get('iden')

            await core.nodes('[ test:pivcomp=(inl-targ, inl-dst) ]', opts={'view': forka})
            await core.nodes('[ test:pivcomp=(inl-targ, inl-src) ]', opts={'view': forkb})

            await core.nodes(
                'test:str=inl-src $n=$node -> { test:str=inl-dst $lib.model.migration.fuse($n, $node) }')

            # forkb's own copy of the renamed comp node needs its own read-only sub filled in.
            # It cannot fall back to forka's copy: the two forks share no layer, so whether
            # dst already existed in some other, unrelated fork must not matter here.
            nodes = await core.nodes('test:pivcomp=(inl-targ, inl-dst)', opts={'view': forkb})
            self.len(1, nodes)
            self.eq('inl-dst', nodes[0].get('lulz'))

    async def test_stormlib_model_migration_fuse_comp_toplevel_isnew(self):

        # When the fuse's own (srcndef, dstndef) pair is itself a comp form - not a comp
        # rename reached via a cascade - a freshly created dst in some layer still needs its
        # read-only subs filled in from dst's own primary value. getLayerEdits() seeds the
        # initial rename with subs=None, since only _discoverCascades() computes subs, and
        # only for the cascades it finds - not for the fuse's own top-level rename.
        async with self.getTestCore() as core:

            # dst lives only in base. src lives only in a fork of base, so applyLayerEdits()
            # must create dst fresh when it processes the fork's own layer.
            await core.nodes('[ test:pivcomp=(tl-targ, tl-dst) ]')

            vdef = await core.view.fork()
            forkiden = vdef.get('iden')
            forklayr = core.getView(forkiden).layers[0]

            await core.nodes('[ test:pivcomp=(tl-targ, tl-src) ]', opts={'view': forkiden})

            # both nodes are visible from the fork's view - src directly, dst inherited from
            # base - so the fork is where this query runs.
            await core.nodes(
                '''test:pivcomp=(tl-targ, tl-src) $n=$node ->
                    { test:pivcomp=(tl-targ, tl-dst) $lib.model.migration.fuse($n, $node) }''',
                opts={'view': forkiden})

            # read the fork's own layer directly rather than the merged view: the merged view
            # would fall back to base's already-correct copy of these props and hide a fork
            # layer which is missing them.
            dstbuid = s_common.buid(('test:pivcomp', ('tl-targ', 'tl-dst')))
            sode = await forklayr.getStorNode(dstbuid)
            self.eq('tl-targ', sode['props']['targ'][0])
            self.eq('tl-dst', sode['props']['lulz'][0])

    async def test_stormlib_model_migration_fuse_toplevel_subs_noncomp(self):

        # subs are not exclusive to comp forms - any type's norm() may derive read-only subs,
        # not just Comp.norm(). test:ndef is ndef-typed, not a comp, and Ndef.norm() derives
        # a read-only :form sub from its own primary value. A fuse whose own top-level
        # (srcndef, dstndef) pair is such a non-comp form still needs that sub filled in for
        # a dst which is new to some layer.
        async with self.getTestCore() as core:

            opts = {'vars': {'form': 'test:str', 'src': 'tns-src', 'dst': 'tns-dst'}}

            # dst lives only in base. src lives only in a fork of base, so applyLayerEdits()
            # must create dst fresh when it processes the fork's own layer.
            await core.nodes('[ test:str=$dst ]', opts=opts)
            await core.nodes('test:str=$dst $n=$node { [ test:ndef=$n ] }', opts=opts)

            vdef = await core.view.fork()
            forkiden = vdef.get('iden')
            forklayr = core.getView(forkiden).layers[0]

            forkopts = {'view': forkiden, 'vars': opts['vars']}

            await core.nodes('[ test:str=$src ]', opts=forkopts)
            await core.nodes('test:str=$src $n=$node { [ test:ndef=$n ] }', opts=forkopts)

            # both nodes are visible from the fork's view - src directly, dst inherited from
            # base - so the fork is where this query runs.
            await core.nodes(
                '''test:ndef=($form, $src) $n=$node ->
                    { test:ndef=($form, $dst) $lib.model.migration.fuse($n, $node) }''',
                opts=forkopts)

            # read the fork's own layer directly rather than the merged view: the merged view
            # would fall back to base's already-correct copy of this prop and hide a fork
            # layer which is missing it.
            dstbuid = s_common.buid(('test:ndef', ('test:str', 'tns-dst')))
            sode = await forklayr.getStorNode(dstbuid)
            self.eq('test:str', sode['props']['form'][0])

    async def test_stormlib_model_migration_fuse_shared_comp(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=sc-src test:str=sc-dst ]')

            # the same comp node written into two different fork layers. Both layers hold
            # the comp's read-only :lulz prop, so the rename is discovered twice and the
            # second one must be skipped.
            vdef = await core.view.fork()
            forka = vdef.get('iden')
            vdef = await core.view.fork()
            forkb = vdef.get('iden')

            await core.nodes('[ test:pivcomp=(sc-targ, sc-src) ]', opts={'view': forka})
            await core.nodes('[ test:pivcomp=(sc-targ, sc-src) ]', opts={'view': forkb})

            await core.nodes(
                'test:str=sc-src $n=$node -> { test:str=sc-dst $lib.model.migration.fuse($n, $node) }')

            for viewiden in (forka, forkb):
                self.len(0, await core.nodes('test:str=sc-src', opts={'view': viewiden}))
                self.len(0, await core.nodes('test:pivcomp=(sc-targ, sc-src)', opts={'view': viewiden}))
                nodes = await core.nodes('test:pivcomp=(sc-targ, sc-dst)', opts={'view': viewiden})
                self.len(1, nodes)
                self.eq('sc-dst', nodes[0].get('lulz'))

    async def test_stormlib_model_migration_fuse_comp_cascade_edge(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=cce-src test:str=cce-dst ]')

            # a comp node whose read-only :lulz prop references src, triggering a cascade
            # rename of the comp node, and which also holds a light edge straight to src.
            # the cascade must redirect that edge too, not just its own self-edges, or it is
            # left pointing at src once src is deleted.
            await core.nodes('[ test:pivcomp=(cce-targ, cce-src) +(refs)> { test:str=cce-src } ]')

            await core.nodes(
                'test:str=cce-src $n=$node -> { test:str=cce-dst $lib.model.migration.fuse($n, $node) }')

            self.len(0, await core.nodes('test:str=cce-src'))
            self.len(0, await core.nodes('test:pivcomp=(cce-targ, cce-src)'))

            nodes = await core.nodes('test:pivcomp=(cce-targ, cce-dst)')
            self.len(1, nodes)
            self.eq('cce-dst', nodes[0].get('lulz'))

            # the edge followed the rename onto dst rather than being copied over as-is
            self.len(0, await core.nodes('test:pivcomp=(cce-targ, cce-dst) -(refs)> test:str=cce-src'))
            self.len(1, await core.nodes('test:pivcomp=(cce-targ, cce-dst) -(refs)> test:str=cce-dst'))

    async def test_stormlib_model_migration_fuse_cascade_array(self):

        # A comp-form cascade discovered from the fuse's own rename means self.ndefmap holds
        # more than one rename for this single fuse() call. An array property elsewhere which
        # references *both* of the nodes being fused away must end up with every stale entry
        # repointed, not just whichever one the currently processed rename happens to be -
        # otherwise the second rename's rewrite of that same array, computed from a fresh read
        # of the still-unmodified array, clobbers the first rename's fix with a stale entry.
        async with self.getTestCore() as core:

            opts = {'vars': {'src': 'casc-src', 'dst': 'casc-dst', 'targ': 'casc-targ', 'other': 'casc-other'}}

            await core.nodes('[ test:str=$src test:str=$dst test:str=$other ]', opts=opts)

            # test:pivcomp:lulz is test:str-typed and read-only, so fusing $src into $dst
            # cascades into a rename of this comp node too.
            await core.nodes('[ test:pivcomp=($targ, $src) ]', opts=opts)

            # $other's array references both nodes this one fuse() call fuses away: $src
            # itself, and the pivcomp node the cascade renames.
            await core.nodes(
                'test:str=$other [ :ndefs=((test:str, $src), (test:pivcomp, ($targ, $src))) ]', opts=opts)

            await core.nodes(
                'test:str=$src $n=$node -> { test:str=$dst $lib.model.migration.fuse($n, $node) }', opts=opts)

            self.len(0, await core.nodes('test:str=$src', opts=opts))
            self.len(0, await core.nodes('test:pivcomp=($targ, $src)', opts=opts))
            self.len(1, await core.nodes('test:pivcomp=($targ, $dst)', opts=opts))

            nodes = await core.nodes('test:str=$other', opts=opts)
            self.len(1, nodes)
            ndefs = nodes[0].get('ndefs')

            # every stale reference is gone...
            self.notin(('test:str', 'casc-src'), ndefs)
            self.notin(('test:pivcomp', ('casc-targ', 'casc-src')), ndefs)

            # ...and both were repointed at what they were fused into
            self.isin(('test:str', 'casc-dst'), ndefs)
            self.isin(('test:pivcomp', ('casc-targ', 'casc-dst')), ndefs)

    async def test_stormlib_model_migration_fuse_comp_multislot(self):

        # A comp form may embed more than one node a single fuse renames: test:compcomp has
        # two read only test:comp slots, and fusing a test:int cascades both of them when
        # both comps are built on that same int. Discovery is deduped on the comp's own
        # value, which is identical whichever slot found it, so a comp's destination cannot
        # be derived from the one slot which happened to find it first - every slot has to
        # be remapped, or the surviving node's own primary value still names a node this
        # fuse deleted.
        async with self.getTestCore() as core:

            await core.nodes('[ test:int=10 test:int=20 ]')
            await core.nodes('[ test:comp=(10, aaa) test:comp=(10, bbb) ]')
            await core.nodes('[ test:compcomp=((10, aaa), (10, bbb)) ]')

            await core.nodes('test:int=10 $n=$node -> { test:int=20 $lib.model.migration.fuse($n, $node) }')

            # both comps cascaded
            self.len(0, await core.nodes('test:comp=(10, aaa)'))
            self.len(0, await core.nodes('test:comp=(10, bbb)'))
            self.len(1, await core.nodes('test:comp=(20, aaa)'))
            self.len(1, await core.nodes('test:comp=(20, bbb)'))

            # ...and the comp of comps had *both* of its slots remapped
            self.len(0, await core.nodes('test:compcomp=((10, aaa), (10, bbb))'))

            nodes = await core.nodes('test:compcomp')
            self.len(1, nodes)
            self.eq(((20, 'aaa'), (20, 'bbb')), nodes[0].ndef[1])

            # the read only subs are derived from the destination's own value, so they
            # follow the fully remapped value rather than a half remapped one
            self.eq((20, 'aaa'), nodes[0].get('comp1'))
            self.eq((20, 'bbb'), nodes[0].get('comp2'))

    async def test_stormlib_model_migration_fuse_cascade_fixpoint(self):

        # _computeRenames() resolves each rename's destination by remapping its comp key
        # slots through the renames already resolved, so a rename whose own slots name a
        # comp which is not resolved yet has nothing to remap on that pass and is left for
        # a later one. Recording it as-is instead would record a node renaming to itself.
        #
        # Discovery is breadth first, so insertion order always reaches a comp's slots
        # before the comp. That inverts once the rename map spills to disk and iterates in
        # key order instead, which is the case a fuse large enough to spill actually hits -
        # so the spool is forced to spill here, and test:acomp is named to sort ahead of the
        # shallower test:comp and test:compcomp it is built from.
        async with self.getTestCore() as core:

            await core.nodes('[ test:int=10 test:int=20 test:int=99 ]')
            await core.nodes('[ test:comp=(10, aaa) test:comp=(99, zzz) ]')
            await core.nodes('[ test:compcomp=((10, aaa), (99, zzz)) ]')
            await core.nodes('[ test:acomp=(((10, aaa), (99, zzz)), nnn) ]')

            orig = s_spooled.Spooled.__anit__

            async def __anit__(self, dirn=None, size=s_spooled.MAX_SPOOL_SIZE, cell=None):
                await orig(self, dirn=dirn, size=1, cell=cell)

            with mock.patch('synapse.lib.spooled.Spooled.__anit__', __anit__):
                await core.nodes(
                    'test:int=10 $n=$node -> { test:int=20 $lib.model.migration.fuse($n, $node) }')

            # every level of the chain was remapped, however many passes that took
            self.len(0, await core.nodes('test:comp=(10, aaa)'))
            self.len(1, await core.nodes('test:comp=(20, aaa)'))

            self.len(0, await core.nodes('test:compcomp=((10, aaa), (99, zzz))'))
            self.len(1, await core.nodes('test:compcomp=((20, aaa), (99, zzz))'))

            nodes = await core.nodes('test:acomp')
            self.len(1, nodes)
            self.eq((((20, 'aaa'), (99, 'zzz')), 'nnn'), nodes[0].ndef[1])

            # and the deepest node's read only sub follows the fully resolved value
            self.eq(((20, 'aaa'), (99, 'zzz')), nodes[0].get('cc'))

    async def test_stormlib_model_migration_fuse_comp_array_slot(self):

        # A comp key slot may itself be an array of a form, in which case the slot's value
        # is the whole array. Remapping it means replacing the one element which names the
        # node being fused, not overwriting the slot with that node's replacement, which
        # would discard every other member of the array.
        async with self.getTestCore() as core:

            await core.nodes('[ test:int=10 test:int=20 test:int=99 ]')
            await core.nodes('[ test:arraycomp=((10, 99), zzz) ]')

            await core.nodes('test:int=10 $n=$node -> { test:int=20 $lib.model.migration.fuse($n, $node) }')

            self.len(0, await core.nodes('test:arraycomp=((10, 99), zzz)'))

            nodes = await core.nodes('test:arraycomp')
            self.len(1, nodes)

            # only the element which named the fused node moved, and the array is still
            # normalized by its own type rather than rebuilt by hand
            self.eq(((20, 99), 'zzz'), nodes[0].ndef[1])
            self.eq((20, 99), nodes[0].get('ints'))

    async def test_stormlib_model_migration_fuse_tag_bounds(self):

        # dst is the survivor, so an unbounded tag on src must not overwrite an interval
        # dst already holds. Layer._editTagSet() only unions two tag values when both are
        # real intervals, and otherwise stores whatever the edit carries.
        async with self.getTestCore() as core:

            await core.nodes('[ test:str=tb-src +#foo +#bar=(2015, 2016) ]')
            await core.nodes('[ test:str=tb-dst +#foo=(2018, 2022) +#bar ]')

            bounds = (await core.nodes('test:str=tb-dst'))[0].getTag('foo')
            self.nn(bounds[0])

            await core.nodes('test:str=tb-src $n=$node -> { test:str=tb-dst $lib.model.migration.fuse($n, $node) }')

            nodes = await core.nodes('test:str=tb-dst')
            self.len(1, nodes)

            # src's unbounded #foo did not wipe dst's interval...
            self.eq(bounds, nodes[0].getTag('foo'))

            # ...and src's real interval still transferred onto dst's unbounded #bar
            self.eq(s_time.parse('2015'), nodes[0].getTag('bar')[0])

    async def test_stormlib_model_migration_fuse_cascade_doomed_refs(self):

        # A node which is itself being fused away in this same operation must not be written
        # to by any other rename's pass: its own transfer already redirects everything it
        # holds, and the storage layer does not no-op an edit against a node which has
        # already been torn down earlier in that same coalesced nodeedit. A prop set would
        # leave a sode holding props with no valu, and an edge add would strand edge rows
        # under a buid which no longer resolves to a node - neither reachable by any lift,
        # and neither cleaned up by re-running the fuse.
        #
        # The cascade is nested two deep on purpose. Renames are discovered breadth first,
        # so test:compcomp is always processed after the test:comp nodes its own value is
        # built from, which makes the ordering that exposes this deterministic rather than
        # dependent on the order two sibling comps happen to lift in.
        async with self.getTestCore() as core:

            await core.addFormProp('test:comp', '_cc', ('test:compcomp', {}), {})

            # only one slot of each comp names the node being fused, so this exercises the
            # ordering on its own rather than also depending on multi-slot remapping
            await core.nodes('[ test:int=10 test:int=20 test:int=99 ]')
            await core.nodes('[ test:comp=(10, aaa) test:comp=(99, zzz) ]')
            await core.nodes('[ test:compcomp=((10, aaa), (99, zzz)) ]')

            # a mutable reference from the shallower rename to the deeper one, and a light
            # edge in the same direction. Both are found while the deeper rename is being
            # processed, by which point the shallower node has already been torn down.
            await core.nodes('test:comp=(10, aaa) [ :_cc=((10, aaa), (99, zzz)) ]')
            await core.nodes('test:comp=(10, aaa) [ +(refs)> { test:compcomp } ]')

            layr = core.getView().layers[0]

            oldaaa = s_common.buid(('test:comp', (10, 'aaa')))
            oldcc = s_common.buid(('test:compcomp', ((10, 'aaa'), (99, 'zzz'))))

            await core.nodes('test:int=10 $n=$node -> { test:int=20 $lib.model.migration.fuse($n, $node) }')

            # no torn down buid was left holding anything at all: this is what the missing
            # guards produced - a props-but-no-valu sode from the prop set, and stranded
            # edge rows from the edge add
            for buid in (oldaaa, oldcc):
                self.false(bool(await layr.getStorNode(buid)))
                self.len(0, [edge async for edge in layr.iterNodeEdgesN1(buid)])
                self.len(0, [edge async for edge in layr.iterNodeEdgesN2(buid)])

            # the reference and the edge both followed the cascade
            nodes = await core.nodes('test:comp=(20, aaa)')
            self.len(1, nodes)
            self.eq(((20, 'aaa'), (99, 'zzz')), nodes[0].get('_cc'))

            self.len(1, await core.nodes('test:comp=(20, aaa) -(refs)> test:compcomp'))

    async def test_stormlib_model_migration_fuse_admin_first(self):

        # fuse() writes to every layer in the Cortex, so a caller without global admin is
        # denied before the arguments are validated rather than being told anything about
        # the model or about the nodes they named.
        async with self.getTestCore() as core:

            await core.nodes('[ test:str=af-src test:str=af-dst ]')

            user = await core.auth.addUser('affuser')
            await user.addRule((True, ('node',)))

            opts = {'user': user.iden}

            # fusing a node into itself is a warn-and-return no-op for an admin, but a
            # caller without permission is still denied rather than reaching it
            with self.raises(s_exc.AuthDeny) as cm:
                await core.nodes('test:str=af-src $n=$node $lib.model.migration.fuse($n, $n)', opts=opts)

            self.isin('requires global admin', cm.exception.get('mesg'))

            # ...and so is a caller who passes something which is not a node at all
            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.model.migration.fuse(newp, newp)', opts=opts)

    async def test_stormlib_model_migration_fuse_selfref_other_form(self):

        # A mutable prop on src, typed as some other form entirely (not src's own form, and
        # not ndef), can still hold a reference to a node this same fuse cascades away, since
        # the ndefmap this fuse populates is not scoped to renames of src's own form. That
        # reference must follow along the same way a literal self reference does.
        async with self.getTestCore() as core:

            await core.addFormProp('test:str', '_pivref', ('test:pivcomp', {}), {})

            opts = {'vars': {'src': 'orf-src', 'dst': 'orf-dst', 'targ': 'orf-targ'}}

            await core.nodes('[ test:str=$dst ]', opts=opts)

            # test:pivcomp:lulz is test:str-typed and read-only, so fusing $src into $dst
            # cascades into a rename of this comp node too. $src's own _pivref, typed as
            # test:pivcomp rather than test:str, points at that same comp node - which this
            # fuse is about to rename out from under it.
            await core.nodes('[ test:pivcomp=($targ, $src) ]', opts=opts)
            await core.nodes('[ test:str=$src :_pivref=($targ, $src) ]', opts=opts)

            await core.nodes(
                'test:str=$src $n=$node -> { test:str=$dst $lib.model.migration.fuse($n, $node) }', opts=opts)

            self.len(0, await core.nodes('test:str=$src', opts=opts))
            self.len(0, await core.nodes('test:pivcomp=($targ, $src)', opts=opts))

            nodes = await core.nodes('test:str=$dst', opts=opts)
            self.len(1, nodes)
            self.eq(('orf-targ', 'orf-dst'), nodes[0].get('_pivref'))

    async def test_stormlib_model_migration_fuse_readonly_array(self):

        # A read-only array reference which is not part of a comp key is rewritten in place,
        # same as a mutable array reference - every stale item must be remapped rather than
        # the whole array being overwritten with a single scalar value.
        async with self.getTestCore() as core:

            await core.addFormProp('test:str', '_rorefs', ('array', {'type': 'ndef'}), {'ro': True})

            opts = {'vars': {'src': 'ro-arr-src', 'dst': 'ro-arr-dst', 'other': 'ro-arr-other',
                              'ref': 'ro-arr-ref'}}

            await core.nodes('[ test:str=$src test:str=$dst test:str=$other ]', opts=opts)
            await core.nodes(
                '[ test:str=$ref :_rorefs=((test:str, $src), (test:str, $other)) ]', opts=opts)

            await core.nodes(
                'test:str=$src $n=$node -> { test:str=$dst $lib.model.migration.fuse($n, $node) }', opts=opts)

            self.len(0, await core.nodes('test:str=$src', opts=opts))

            nodes = await core.nodes('test:str=$ref', opts=opts)
            self.len(1, nodes)
            rorefs = nodes[0].get('_rorefs')

            self.isin(('test:str', 'ro-arr-dst'), rorefs)
            self.isin(('test:str', 'ro-arr-other'), rorefs)
            self.notin(('test:str', 'ro-arr-src'), rorefs)

    async def test_stormlib_model_migration_fuse_chunked(self):

        async with self.getTestCore() as core:

            # a node with enough inbound light edges that a realistic fuse needs many edits
            await core.nodes('[ test:str=deg-src :hehe=srcval +#degtag test:str=deg-dst ]')
            await core.nodes('for $i in $lib.range(40) { [ test:int=$i +(refs)> { test:str=deg-src } ] }')

            self.len(40, await core.nodes('test:str=deg-src <(refs)- test:int'))

            offs = await core.nexsroot.index()

            # A fuse is never refused for being too large. Force the chunk size low enough that
            # it must span several nexus operations, and it still completes.
            with mock.patch.object(s_nodefuse, 'maxchunkedits', 4):
                await core.nodes(
                    'test:str=deg-src $n=$node -> { test:str=deg-dst $lib.model.migration.fuse($n, $node) }')

            self.true(await core.nexsroot.index() - offs > 1)

            # every chunk applied, so the fuse is complete
            self.len(0, await core.nodes('test:str=deg-src'))

            nodes = await core.nodes('test:str=deg-dst')
            self.len(1, nodes)
            self.eq('srcval', nodes[0].get('hehe'))
            self.isin('degtag', nodes[0].tags)

            # and every inbound edge was repointed at dst
            self.len(40, await core.nodes('test:str=deg-dst <(refs)- test:int'))

    async def test_stormlib_model_migration_fuse_chunk_interrupted(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=int-src :hehe=srcval :somestr=int-src +#inttag test:str=int-dst ]')
            await core.nodes('for $i in $lib.range(20) { [ test:int=$i +(refs)> { test:str=int-src } ] }')

            q = 'test:str=int-src $n=$node -> { test:str=int-dst $lib.model.migration.fuse($n, $node) }'

            # fail every chunk after the first, so the fuse is interrupted part way through
            realsave = s_layer.Layer.storNodeEditsNoLift
            calls = []

            async def failsave(self, nodeedits, meta):
                calls.append(nodeedits)
                if len(calls) > 1:
                    raise s_exc.SynErr(mesg='layer go boom')

                return await realsave(self, nodeedits, meta)

            with mock.patch.object(s_nodefuse, 'maxchunkedits', 4):
                with mock.patch.object(s_layer.Layer, 'storNodeEditsNoLift', failsave):
                    mesgs = await core.stormlist(q)

            self.stormIsInWarn('failed to apply edits to layer', mesgs)
            self.stormIsInErr('failed to apply edits to some layers', mesgs)

            # more than one chunk was attempted, so this really was a partial apply
            self.true(len(calls) > 1)

            # Nothing is removed from src until dst holds it, so the interruption cannot have
            # lost any of src's state.
            nodes = await core.nodes('test:str=int-src')
            self.len(1, nodes)
            self.eq('srcval', nodes[0].get('hehe'))
            self.isin('inttag', nodes[0].tags)

            # re-running completes it, with nothing lost along the way
            await core.nodes(q)

            self.len(0, await core.nodes('test:str=int-src'))

            nodes = await core.nodes('test:str=int-dst')
            self.len(1, nodes)
            self.eq('srcval', nodes[0].get('hehe'))
            self.eq('int-dst', nodes[0].get('somestr'))
            self.isin('inttag', nodes[0].tags)

            self.len(20, await core.nodes('test:str=int-dst <(refs)- test:int'))

    async def test_stormlib_model_migration_fuse_one_chunk(self):

        async with self.getTestCore() as core:

            await core.nodes('''[
                test:str=atom-src :hehe=srcval +#atomtag
                test:str=atom-dst
            ]''')

            # fork so that the fuse writes to more than one layer
            vdef = await core.view.fork()
            forkopts = {'view': vdef.get('iden')}
            await core.nodes('test:str=atom-src [ :tick=2020 ]', opts=forkopts)

            # A layer whose edits fit in one chunk is written by a single nexus operation, so
            # this fuse is one operation per layer it touches. Note that this is not
            # atomicity: each layer is written separately, and a layer whose edits span
            # several chunks takes several operations, so a failure part way through can leave
            # some of it applied. See test_stormlib_model_migration_fuse_chunked() for the
            # multi chunk case.
            offs = await core.nexsroot.index()

            await core.nodes(
                'test:str=atom-src $n=$node -> { test:str=atom-dst $lib.model.migration.fuse($n, $node) }',
                opts=forkopts)

            # the base layer holds src's props and tags, and the fork holds :tick
            self.eq(2, await core.nexsroot.index() - offs)

            self.len(0, await core.nodes('test:str=atom-src', opts=forkopts))

            nodes = await core.nodes('test:str=atom-dst', opts=forkopts)
            self.len(1, nodes)
            self.eq('srcval', nodes[0].get('hehe'))
            self.eq(s_time.parse('2020'), nodes[0].get('tick'))
            self.isin('atomtag', nodes[0].tags)

    async def test_stormlib_model_migration_fuse_nexus_payload(self):

        async with self.getTestCore() as core:

            await core.nodes('''[
                test:str=pay-src :hehe=srcval +#paytag
                test:str=pay-dst
            ]''')

            # fork so that the fuse writes to more than one layer
            vdef = await core.view.fork()
            forkopts = {'view': vdef.get('iden')}
            await core.nodes('test:str=pay-src [ :tick=2020 ]', opts=forkopts)

            baselayr = core.getView().layers[0]
            forklayr = core.getView(vdef.get('iden')).layers[0]

            offs = await core.nexsroot.index()

            await core.nodes(
                'test:str=pay-src $n=$node -> { test:str=pay-dst $lib.model.migration.fuse($n, $node) }',
                opts=forkopts)

            # A fuse writes to each layer the same way anything else does, so each layer gets
            # its own nexus operation with the node edits themselves as the payload, rather
            # than the operation being a request for a mirror to recompute them from its own
            # state. A mirror therefore applies exactly the edits which were computed here.
            changes = [item async for item in core.getNexusChanges(offs, wait=False)]
            self.len(2, changes)

            # one operation per layer, in layer iden order so the edits do not depend on layer
            # iteration order
            self.eq(sorted([baselayr.iden, forklayr.iden]),
                    [nexsiden for (_, (nexsiden, _, _, _, _)) in changes])

            # and each one carries real (buid, form, edits) tuples for that layer. these came
            # back out of the nexus log, so they have already round tripped through msgpack.
            srcbuid = s_common.buid(('test:str', 'pay-src'))
            dstbuid = s_common.buid(('test:str', 'pay-dst'))

            for (chngoffs, (nexsiden, event, args, kwargs, _)) in changes:

                self.eq('edits', event)

                (nodeedits, meta) = args
                self.eq(core.auth.rootuser.iden, meta.get('user'))
                self.nn(meta.get('time'))

                self.true(len(nodeedits) > 0)

                for (buid, formname, edits) in nodeedits:
                    self.isin(buid, (srcbuid, dstbuid))
                    self.eq('test:str', formname)
                    self.true(len(edits) > 0)

            # the same tick is recorded for every layer, so the leader and every mirror agree
            self.len(1, {args[1].get('time') for (_, (_, _, args, _, _)) in changes})

    async def test_stormlib_model_migration_fuse_nexus_mirror(self):

        # a fuse is applied as layer nexus operations which carry the edits, so a mirror
        # applies exactly those edits and must end up with the same state as the leader
        with self.getTestDir() as dirn:

            path00 = s_common.gendir(dirn, 'core00')
            path01 = s_common.gendir(dirn, 'core01')

            async with self.getTestCore(dirn=path00) as core00:
                pass

            s_tools_backup.backup(path00, path01)

            async with self.getTestCore(dirn=path00) as core00:

                await core00.nodes('''[
                    test:str=mir-src :hehe=srcval :somestr=mir-src +#mirtag=(2020, 2021)
                    test:str=mir-dst
                ]''')
                await core00.nodes('test:str=mir-src [ +(refs)> { test:str=mir-dst } ]')
                await core00.nodes('[ test:arrayprop="*" :strs=(mir-src,) ]')

                core01conf = {'mirror': core00.getLocalUrl()}

                async with self.getTestCore(dirn=path01, conf=core01conf) as core01:

                    await core01.sync()

                    # count the computes so we can prove the mirror does not do one of its own
                    computes = []

                    realedits = s_nodefuse.NodeFuser.getLayerEdits

                    async def countedits(self, srcndef, dstndef):
                        await realedits(self, srcndef, dstndef)
                        computes.append(len(self.ndefmap))

                    with mock.patch.object(s_nodefuse.NodeFuser, 'getLayerEdits', countedits):

                        await core00.nodes(
                            'test:str=mir-src $n=$node -> { test:str=mir-dst $lib.model.migration.fuse($n, $node) }')

                        await core01.sync()

                    # the leader computed the edits once. the mirror replayed them from the
                    # nexus log rather than recomputing them, so it did not add a second.
                    self.len(1, computes)
                    self.true(computes[0] > 0)

                    for core in (core00, core01):

                        self.len(0, await core.nodes('test:str=mir-src'))

                        nodes = await core.nodes('test:str=mir-dst')
                        self.len(1, nodes)
                        self.eq('srcval', nodes[0].get('hehe'))
                        self.eq('mir-dst', nodes[0].get('somestr'))
                        self.isin('mirtag', nodes[0].tags)

                        # the edge from src to dst became a self edge on dst
                        edges = await core.nodes('test:str=mir-dst -(refs)> test:str')
                        self.len(1, edges)
                        self.eq(('test:str', 'mir-dst'), edges[0].ndef)

                        # the inbound array reference was rewritten
                        nodes = await core.nodes('test:arrayprop')
                        self.len(1, nodes)
                        self.eq(('mir-dst',), nodes[0].get('strs'))

    async def test_stormlib_model_migration_fuse_selfref_array(self):

        async with self.getTestCore() as core:

            # --- an array which references src has that entry repointed at dst ---

            opts = {'vars': {'src': 'arr-src', 'dst': 'arr-dst', 'other': 'arr-other'}}
            await core.nodes('[ test:str=$other test:str=$dst ]', opts=opts)
            await core.nodes('[ test:str=$src :ndefs=((test:str, $src), (test:str, $other)) ]', opts=opts)

            await core.nodes(
                'test:str=$src $n=$node -> { test:str=$dst $lib.model.migration.fuse($n, $node) }', opts=opts)

            self.len(0, await core.nodes('test:str=$src', opts=opts))

            nodes = await core.nodes('test:str=$dst', opts=opts)
            self.len(1, nodes)

            ndefs = nodes[0].get('ndefs')
            self.isin(('test:str', 'arr-dst'), ndefs)
            self.isin(('test:str', 'arr-other'), ndefs)
            self.notin(('test:str', 'arr-src'), ndefs)

            # --- an array which does not reference src is transferred unchanged ---

            opts = {'vars': {'src': 'arr2-src', 'dst': 'arr2-dst', 'other': 'arr-other'}}
            await core.nodes('[ test:str=$dst ]', opts=opts)
            await core.nodes('[ test:str=$src :ndefs=((test:str, $other),) ]', opts=opts)

            await core.nodes(
                'test:str=$src $n=$node -> { test:str=$dst $lib.model.migration.fuse($n, $node) }', opts=opts)

            self.len(0, await core.nodes('test:str=$src', opts=opts))

            nodes = await core.nodes('test:str=$dst', opts=opts)
            self.len(1, nodes)
            self.eq((('test:str', 'arr-other'),), nodes[0].get('ndefs'))

    async def test_stormlib_model_migration_fuse_array_norm(self):

        # An array type may be uniq and/or sorted, and the storage layer stores what it is
        # given rather than re-normalizing it. A rewritten array reference therefore has to be
        # re-normalized, or the node stops lifting by its own array value.
        async with self.getTestCore() as core:

            # --- inbound reference into a uniq and sorted array ---

            opts = {'vars': {'ap': s_common.guid()}}

            await core.nodes('[ test:strregex="#aab" test:strregex="#mmm" ]')
            await core.nodes('[ test:arrayprop=$ap :strregexs=("#bbb", "#mmm", "#zzz") ]', opts=opts)

            await core.nodes(
                'test:strregex="#mmm" $n=$node -> { test:strregex="#aab" $lib.model.migration.fuse($n, $node) }')

            nodes = await core.nodes('test:arrayprop=$ap', opts=opts)
            self.len(1, nodes)
            self.eq(('#aab', '#bbb', '#zzz'), nodes[0].get('strregexs'))

            # the whole-array index is built from the stored value, so an array which was not
            # re-normalized cannot be lifted by its own value
            self.len(1, await core.nodes('test:arrayprop:strregexs=("#aab", "#bbb", "#zzz")'))
            self.len(1, await core.nodes('test:arrayprop:strregexs*[="#aab"]'))

            # --- self reference in a uniq and sorted array ---
            # the test model has no uniq/sorted array of its own form, so one is added here

            await core.addFormProp('test:str', '_selfs',
                                   ('array', {'type': 'test:str', 'uniq': True, 'sorted': True}), {})

            await core.nodes('[ test:str=aaa-dst ]')
            await core.nodes('[ test:str=mmm-src :_selfs=(zzz-other, mmm-src) ]')

            await core.nodes(
                'test:str=mmm-src $n=$node -> { test:str=aaa-dst $lib.model.migration.fuse($n, $node) }')

            self.len(0, await core.nodes('test:str=mmm-src'))

            nodes = await core.nodes('test:str=aaa-dst')
            self.len(1, nodes)
            self.eq(('aaa-dst', 'zzz-other'), nodes[0].get('_selfs'))

            self.len(1, await core.nodes('test:str:_selfs=(aaa-dst, zzz-other)'))

            # --- an array which cannot be re-normalized is warned about, and the reference is
            #     still repointed rather than left pointing at a node which no longer exists ---

            opts = {'vars': {'ap2': s_common.guid()}}

            await core.nodes('[ test:strregex="#nnn" test:strregex="#ooo" ]')
            await core.nodes('[ test:arrayprop=$ap2 :strregexs=("#nnn",) ]', opts=opts)

            arraytype = core.model.prop('test:arrayprop:strregexs').type

            def badnorm(valu):
                raise s_exc.BadTypeValu(mesg='array norm go boom')

            with mock.patch.object(arraytype, 'norm', badnorm):
                mesgs = await core.stormlist(
                    'test:strregex="#nnn" $n=$node -> { test:strregex="#ooo" $lib.model.migration.fuse($n, $node) }')

            self.stormIsInWarn('cannot re-normalize array property', mesgs)

            nodes = await core.nodes('test:arrayprop=$ap2', opts=opts)
            self.len(1, nodes)
            self.isin('#ooo', nodes[0].get('strregexs'))

    async def test_stormlib_model_migration_fuse_spooled(self):

        # Each layer's computed edits are accumulated in a spooled dict scoped to that layer,
        # so a large fuse spills to disk rather than being held whole in memory. The coalescing
        # and ordering guarantees must survive the msgpack round trip that spilling puts each
        # nodeedit through.
        async with self.getTestCore() as core:

            await core.nodes('[ test:str=spool-src :hehe=woot +#spooltag test:str=spool-dst ]')
            await core.nodes('[ test:int=1 +(refs)> { test:str=spool-src } ]')
            await core.nodes('[ test:int=1 +(seen)> { test:str=spool-src } ]')
            await core.nodes('[ test:arrayprop="*" :strs=(spool-src,) ]')

            srcbuid = s_common.buid(('test:str', 'spool-src'))
            dstbuid = s_common.buid(('test:str', 'spool-dst'))
            edgebuid = s_common.buid(('test:int', 1))

            orig = s_spooled.Spooled.__anit__

            async def __anit__(self, dirn=None, size=s_spooled.MAX_SPOOL_SIZE, cell=None):
                await orig(self, dirn=dirn, size=1, cell=cell)

            captured = []

            realiter = s_nodefuse.NodeFuser._iterNodeEdits

            def capture(self):
                # this layer's per-layer spool is fully populated by the time
                # applyLayerEdits() calls this, right before it applies it, so this is the
                # moment to check it spilled and to capture the ordering it produced.
                fellback = self.nodeedits.fallback
                nodeedits = list(realiter(self))
                captured.append((fellback, nodeedits))
                return iter(nodeedits)

            with mock.patch('synapse.lib.spooled.Spooled.__anit__', __anit__):
                with mock.patch.object(s_nodefuse.NodeFuser, '_iterNodeEdits', capture):

                    # and the fuse still applies correctly with the accumulator spilled
                    await core.nodes(
                        'test:str=spool-src $n=$node -> '
                        '{ test:str=spool-dst $lib.model.migration.fuse($n, $node) }')

            self.true(len(captured) > 0)

            for (fellback, nodeedits) in captured:

                if not nodeedits:
                    continue

                # the layer's accumulator spilled
                self.true(fellback)

                buids = [nodeedit[0] for nodeedit in nodeedits]

                # dst is still ordered ahead of src
                self.lt(buids.index(dstbuid), buids.index(srcbuid))

                # both of the one referrer's edges are still coalesced into a single
                # nodeedit, each add still ahead of its own del
                edgeedits = [(edit[0], edit[1][0]) for edit in nodeedits[buids.index(edgebuid)][2]]
                self.eq([
                    (s_layer.EDIT_EDGE_ADD, 'refs'),
                    (s_layer.EDIT_EDGE_DEL, 'refs'),
                    (s_layer.EDIT_EDGE_ADD, 'seen'),
                    (s_layer.EDIT_EDGE_DEL, 'seen'),
                ], edgeedits)

            self.len(0, await core.nodes('test:str=spool-src'))
            self.len(1, await core.nodes('test:str=spool-dst <(refs)- test:int'))
            self.len(1, await core.nodes('test:str=spool-dst <(seen)- test:int'))
            self.len(1, await core.nodes('test:arrayprop:strs*[=spool-dst]'))

    async def test_stormlib_model_migration_fuse_selfedge(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=se-src test:str=se-dst ]')
            await core.nodes('test:str=se-src [ +(refs)> { test:str=se-src } ]')

            self.len(1, await core.nodes('test:str=se-src -(refs)> test:str'))

            await core.nodes(
                'test:str=se-src $n=$node -> { test:str=se-dst $lib.model.migration.fuse($n, $node) }')

            self.len(0, await core.nodes('test:str=se-src'))

            # src had an edge to itself, so dst has an edge to itself rather than a dangling
            # edge to the node which is now gone
            nodes = await core.nodes('test:str=se-dst -(refs)> test:str')
            self.len(1, nodes)
            self.eq(('test:str', 'se-dst'), nodes[0].ndef)

            self.len(0, await core.nodes('test:str -(refs)> test:str +test:str=se-src'))

    async def test_stormlib_model_migration_fuse_admin(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=perm-src :hehe=srcval test:str=perm-dst ]')

            user = await core.auth.addUser('fuser')

            # every node rule in the book is still not enough, fuse() writes to layers
            # well outside the scope of any single view
            await user.addRule((True, ('node',)))
            await user.addRule((True, ('view',)))

            opts = {'user': user.iden}

            with self.raises(s_exc.AuthDeny) as cm:
                await core.nodes(
                    'test:str=perm-src $n=$node -> { test:str=perm-dst $lib.model.migration.fuse($n, $node) }',
                    opts=opts)

            self.isin('requires global admin', cm.exception.get('mesg'))

            # nothing was changed
            self.len(1, await core.nodes('test:str=perm-src'))

            # an admin can do it
            await user.setAdmin(True)
            await core.nodes(
                'test:str=perm-src $n=$node -> { test:str=perm-dst $lib.model.migration.fuse($n, $node) }',
                opts=opts)

            self.len(0, await core.nodes('test:str=perm-src'))
            self.eq('srcval', (await core.nodes('test:str=perm-dst'))[0].get('hehe'))

    async def test_stormlib_model_migration_fuse_layers(self):

        async with self.getTestCore() as core:

            baselayr = core.getView().layers[0]

            await core.nodes('[ test:str=lyr-src :hehe=basehehe test:str=lyr-dst ]')

            vdef = await core.view.fork()
            forkiden = vdef.get('iden')
            forkopts = {'view': forkiden}
            forklayr = core.getView(forkiden).layers[0]

            # :tick, node data and an N1 light edge on src are written to the fork's write
            # layer, while src's primary property stays in the base layer. That leaves the
            # fork layer holding state for src without holding src itself.
            await core.nodes('[ test:str=lyr-other ]')
            await core.nodes('''
                test:str=lyr-src [ :tick=2020 +(refs)> { test:str=lyr-other } ]
                $node.data.set(forkkey, forkval)
            ''', opts=forkopts)

            await core.nodes(
                'test:str=lyr-src $n=$node -> { test:str=lyr-dst $lib.model.migration.fuse($n, $node) }',
                opts=forkopts)

            # --- Cortex wide: src is gone from the fork AND from the parent view ---
            self.len(0, await core.nodes('test:str=lyr-src', opts=forkopts))
            self.len(0, await core.nodes('test:str=lyr-src'))

            # --- Per layer placement: each prop stays in the layer it was stored in ---
            nodes = await core.nodes('test:str=lyr-dst', opts=forkopts)
            self.len(1, nodes)
            self.eq('basehehe', nodes[0].get('hehe'))
            self.eq(s_time.parse('2020'), nodes[0].get('tick'))
            self.eq(baselayr.iden, nodes[0].bylayer['props']['hehe'])
            self.eq(forklayr.iden, nodes[0].bylayer['props']['tick'])

            # the node data and light edge which lived in the fork layer moved to dst, and
            # were cleaned off src even though src's primary property was in another layer
            self.eq('forkval', await nodes[0].getData('forkkey'))
            self.len(1, await core.nodes('test:str=lyr-dst -(refs)> test:str', opts=forkopts))

            # the parent view only sees the prop which lives in the base layer
            nodes = await core.nodes('test:str=lyr-dst')
            self.len(1, nodes)
            self.eq('basehehe', nodes[0].get('hehe'))
            self.none(nodes[0].get('tick'))
            self.none(await nodes[0].getData('forkkey'))

    async def test_stormlib_model_migration_fuse_shared_layer(self):

        async with self.getTestCore() as core:

            baselayr = core.getView().layers[0]

            await core.nodes('[ test:str=shr-src :hehe=woot test:str=shr-dst ]')

            # three forks all sharing the one base layer
            for _ in range(3):
                await core.view.fork()

            self.len(3, core.viewsbylayer[baselayr.iden][1:])

            counts = collections.defaultdict(int)
            realsave = s_layer.Layer.storNodeEditsNoLift

            async def storNodeEditsNoLift(self, nodeedits, meta):
                counts[self.iden] += 1
                return await realsave(self, nodeedits, meta)

            with mock.patch.object(s_layer.Layer, 'storNodeEditsNoLift', storNodeEditsNoLift):
                await core.nodes(
                    'test:str=shr-src $n=$node -> { test:str=shr-dst $lib.model.migration.fuse($n, $node) }')

            # A fuse iterates layers rather than views, so the shared base layer is written
            # exactly once no matter how many views include it.
            self.eq(1, counts[baselayr.iden])

            self.len(0, await core.nodes('test:str=shr-src'))
            self.eq('woot', (await core.nodes('test:str=shr-dst'))[0].get('hehe'))

    async def test_stormlib_model_migration_fuse_readonly(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=ro-src :hehe=basehehe test:str=ro-dst ]')

            vdef = await core.view.fork()
            forkiden = vdef.get('iden')
            forkopts = {'view': forkiden}
            forklayr = core.getView(forkiden).layers[0]

            await core.nodes('test:str=ro-src [ :tick=2020 ]', opts=forkopts)

            baselayr = core.getView().layers[0]
            await baselayr.setLayerInfo('readonly', True)

            mesgs = await core.stormlist(
                'test:str=ro-src $n=$node -> { test:str=ro-dst $lib.model.migration.fuse($n, $node) }',
                opts=forkopts)

            self.stormIsInWarn('because it is read only', mesgs)
            self.stormIsInWarn('will still be visible', mesgs)

            # the read only layer was not touched, so src survives there
            self.len(1, await core.nodes('test:str=ro-src'))
            self.eq('basehehe', (await core.nodes('test:str=ro-src'))[0].get('hehe'))

            # but the writable fork layer was fused, so src lost its fork-layer prop
            # and dst gained it
            nodes = await core.nodes('test:str=ro-dst', opts=forkopts)
            self.len(1, nodes)
            self.eq(s_time.parse('2020'), nodes[0].get('tick'))
            self.eq(forklayr.iden, nodes[0].bylayer['props']['tick'])

            await baselayr.setLayerInfo('readonly', False)

    async def test_stormlib_model_migration_fuse_mirror(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=mir-src :hehe=woot test:str=mir-dst ]')

            baselayr = core.getView().layers[0]

            # a mirrored layer would forward our edits upstream, so it is skipped
            baselayr.ismirror = True
            try:
                mesgs = await core.stormlist(
                    'test:str=mir-src $n=$node -> { test:str=mir-dst $lib.model.migration.fuse($n, $node) }')

                self.stormIsInWarn('because it is a mirror', mesgs)
                self.stormIsInWarn('will still be visible', mesgs)

            finally:
                baselayr.ismirror = False

            # nothing was changed
            self.len(1, await core.nodes('test:str=mir-src'))
            self.none((await core.nodes('test:str=mir-dst'))[0].get('hehe'))

    async def test_stormlib_model_migration_fuse_no_triggers(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=trig-src :hehe=srcval +#trigtag test:str=trig-dst ]')

            vdef = await core.view.fork()
            forkiden = vdef.get('iden')
            forkopts = {'view': forkiden}

            await core.nodes('test:str=trig-src [ :tick=2020 ]', opts=forkopts)

            # A fuse writes straight to each layer, so none of the Snap() write path callbacks
            # run and no trigger fires for any of its edits. Cover every condition a fuse could
            # plausibly trip, in both the base view and a fork which shares its layer.
            tdefs = (
                {'cond': 'node:add', 'form': 'test:str', 'storm': '$lib.queue.gen(trigq).put(add)'},
                {'cond': 'node:del', 'form': 'test:str', 'storm': '$lib.queue.gen(trigq).put(del)'},
                {'cond': 'prop:set', 'prop': 'test:str:hehe', 'storm': '$lib.queue.gen(trigq).put(set)'},
                {'cond': 'tag:add', 'tag': 'trigtag', 'storm': '$lib.queue.gen(trigq).put(tagadd)'},
                {'cond': 'tag:del', 'tag': 'trigtag', 'storm': '$lib.queue.gen(trigq).put(tagdel)'},
            )

            for tdef in tdefs:
                opts = {'vars': {'tdef': tdef}}
                await core.callStorm('return($lib.trigger.add($tdef))', opts=opts)

                opts = {'vars': {'tdef': tdef}, 'view': forkiden}
                await core.callStorm('return($lib.trigger.add($tdef))', opts=opts)

            await core.nodes(
                'test:str=trig-src $n=$node -> { test:str=trig-dst $lib.model.migration.fuse($n, $node) }',
                opts=forkopts)

            # the fuse itself landed
            self.len(0, await core.nodes('test:str=trig-src', opts=forkopts))

            nodes = await core.nodes('test:str=trig-dst', opts=forkopts)
            self.len(1, nodes)
            self.eq('srcval', nodes[0].get('hehe'))
            self.eq(s_time.parse('2020'), nodes[0].get('tick'))
            self.isin('trigtag', nodes[0].tags)

            # and not one trigger fired, in either view
            self.eq(0, await core.callStorm('return($lib.queue.gen(trigq).size())'))
            self.eq(0, await core.callStorm('return($lib.queue.gen(trigq).size())', opts=forkopts))

    async def test_stormlib_model_migration_fuse_recovery(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=rec-src :hehe=srcval +#rectag test:str=rec-dst ]')

            q = 'test:str=rec-src $n=$node -> { test:str=rec-dst $lib.model.migration.fuse($n, $node) }'

            # --- a layer which fails is warned about and then raises ---
            async def badsave(self, nodeedits, meta):
                raise s_exc.SynErr(mesg='layer go boom')

            with mock.patch.object(s_layer.Layer, 'storNodeEditsNoLift', badsave):
                mesgs = await core.stormlist(q)

            self.stormIsInWarn('failed to apply edits to layer', mesgs)
            self.stormIsInErr('failed to apply edits to some layers', mesgs)

            # nothing was applied
            self.len(1, await core.nodes('test:str=rec-src'))
            self.none((await core.nodes('test:str=rec-dst'))[0].get('hehe'))

            # --- re-running completes it ---
            await core.nodes(q)

            self.len(0, await core.nodes('test:str=rec-src'))
            nodes = await core.nodes('test:str=rec-dst')
            self.len(1, nodes)
            self.eq('srcval', nodes[0].get('hehe'))
            self.isin('rectag', nodes[0].tags)

            # --- running it again is a clean no-op ---
            mesgs = await core.stormlist(q)
            self.stormNotInWarn('failed to apply edits', mesgs)

            self.len(0, await core.nodes('test:str=rec-src'))
            self.eq('srcval', (await core.nodes('test:str=rec-dst'))[0].get('hehe'))

    async def test_stormlib_model_migration_fuse_apply_readonly(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=arc-src :hehe=srcval test:str=arc-dst ]')

            q = 'test:str=arc-src $n=$node -> { test:str=arc-dst $lib.model.migration.fuse($n, $node) }'

            baselayr = core.getView().layers[0]

            # A layer can stop being writable between its edits being computed and them being
            # applied, so the apply re-checks rather than writing to a layer it is no longer
            # allowed to touch.
            realedits = s_nodefuse.NodeFuser.getLayerEdits

            async def roedits(self, srcndef, dstndef):

                await realedits(self, srcndef, dstndef)
                if len(self.ndefmap):
                    await baselayr.setLayerInfo('readonly', True)

            with mock.patch.object(s_nodefuse.NodeFuser, 'getLayerEdits', roedits):
                mesgs = await core.stormlist(q)

            self.stormIsInWarn('because it became read only', mesgs)

            await baselayr.setLayerInfo('readonly', False)

            # the layer was not modified, so src is intact and dst did not gain anything
            self.len(1, await core.nodes('test:str=arc-src'))
            self.none((await core.nodes('test:str=arc-dst'))[0].get('hehe'))

            # A layer is checked once rather than once per chunk of its edits, so a layer whose
            # edits span several chunks still only warns the caller once.
            with mock.patch.object(s_nodefuse, 'maxchunkedits', 1):
                with mock.patch.object(s_nodefuse.NodeFuser, 'getLayerEdits', roedits):
                    mesgs = await core.stormlist(q)

            warns = [mesg for (mtyp, mesg) in mesgs
                     if mtyp == 'warn' and 'because it became read only' in mesg['mesg']]
            self.len(1, warns)

            await baselayr.setLayerInfo('readonly', False)

            self.len(1, await core.nodes('test:str=arc-src'))

    def test_nodefuse_edit_chunks(self):

        def mkedit(buid, count):
            return (buid, 'test:str', [('edit', indx) for indx in range(count)])

        # no edits yields nothing at all, so a layer with nothing to do is never written to
        self.eq([], list(s_nodefuse.iterEditChunks([])))

        # edits which fit stay as one chunk
        nodeedits = [mkedit(b'a', 2), mkedit(b'b', 2)]
        self.eq([nodeedits], list(s_nodefuse.iterEditChunks(nodeedits, chunk=100)))

        # 1. a nodeedit is never split, even when it alone exceeds the chunk size, because
        #    the edits for one buid are order dependent
        nodeedits = [mkedit(b'a', 5), mkedit(b'b', 5)]
        chunks = list(s_nodefuse.iterEditChunks(nodeedits, chunk=2))

        self.len(2, chunks)
        self.eq([mkedit(b'a', 5)], chunks[0])
        self.eq([mkedit(b'b', 5)], chunks[1])

        # 2. the order of the nodeedits is preserved, so "dst gains" stays ahead of "src loses"
        buids = [bytes([indx]) for indx in range(10)]
        nodeedits = [mkedit(buid, 3) for buid in buids]

        chunks = list(s_nodefuse.iterEditChunks(nodeedits, chunk=4))
        self.true(len(chunks) > 1)

        # and nothing is dropped or duplicated across the chunks
        self.eq(nodeedits, [nodeedit for chunk in chunks for nodeedit in chunk])

    async def test_nodefuse_edit_order(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=ord-src :hehe=woot +#ordtag test:str=ord-dst ]')

            # two inbound light edges from the one node, and an inbound array property
            # reference
            await core.nodes('[ test:int=1 +(refs)> { test:str=ord-src } ]')
            await core.nodes('[ test:int=1 +(seen)> { test:str=ord-src } ]')
            await core.nodes('[ test:arrayprop="*" :strs=(ord-src,) ]')

            srcbuid = s_common.buid(('test:str', 'ord-src'))
            dstbuid = s_common.buid(('test:str', 'ord-dst'))
            edgebuid = s_common.buid(('test:int', 1))

            captured = []

            realiter = s_nodefuse.NodeFuser._iterNodeEdits

            def capture(self):
                # this is called from applyLayerEdits() right before it applies this layer's
                # edits, once its per-layer spool is fully populated, so this is the moment
                # to capture the ordering it produced.
                nodeedits = list(realiter(self))
                captured.append(nodeedits)
                return iter(nodeedits)

            with mock.patch.object(s_nodefuse.NodeFuser, '_iterNodeEdits', capture):

                # applying them repoints both edges and leaves none behind on src
                await core.nodes(
                    'test:str=ord-src $n=$node -> { test:str=ord-dst $lib.model.migration.fuse($n, $node) }')

            self.true(len(captured) > 0)

            for nodeedits in captured:

                if not nodeedits:
                    continue

                buids = [nodeedit[0] for nodeedit in nodeedits]

                self.isin(srcbuid, buids)
                self.isin(dstbuid, buids)

                # a chunk boundary can fall between any two nodeedits, so everything which
                # adds to dst or repoints a reference must be ordered before src is torn down
                srcindx = buids.index(srcbuid)

                self.lt(buids.index(dstbuid), srcindx)

                # the inbound array reference is repointed before src is deleted, so it can
                # never be left pointing at a node which no longer exists
                refbuids = [buid for buid in buids if buid not in (srcbuid, dstbuid, edgebuid)]
                self.true(len(refbuids) > 0)

                for refbuid in refbuids:
                    self.lt(buids.index(refbuid), srcindx)

                # src is torn down last, and its own edits are one nodeedit which is never
                # split, so the delete cannot be separated from the prop and tag removals
                self.eq(len(buids) - 1, srcindx)

                edits = [edit[0] for edit in nodeedits[srcindx][2]]
                self.isin(s_layer.EDIT_NODE_DEL, edits)
                self.isin(s_layer.EDIT_PROP_DEL, edits)
                self.isin(s_layer.EDIT_TAG_DEL, edits)

                # Each light edge repoint is add-then-delete inside a single nodeedit, so it is
                # applied atomically and the edge is never pointing at neither node. All of one
                # referrer's edges are coalesced into that one nodeedit, so a node with several
                # edges to src has them all repointed together.
                edgeedits = [(edit[0], edit[1][0]) for edit in nodeedits[buids.index(edgebuid)][2]]
                self.eq([
                    (s_layer.EDIT_EDGE_ADD, 'refs'),
                    (s_layer.EDIT_EDGE_DEL, 'refs'),
                    (s_layer.EDIT_EDGE_ADD, 'seen'),
                    (s_layer.EDIT_EDGE_DEL, 'seen'),
                ], edgeedits)

            self.len(0, await core.nodes('test:str=ord-src'))

            self.len(1, await core.nodes('test:str=ord-dst <(refs)- test:int'))
            self.len(1, await core.nodes('test:str=ord-dst <(seen)- test:int'))
            self.len(1, await core.nodes('test:arrayprop:strs*[=ord-dst]'))
