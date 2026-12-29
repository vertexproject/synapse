import os
import copy
import http
import time
import shutil
import asyncio
import hashlib
import inspect
import logging
import functools

import regex

from unittest.mock import patch

import synapse.exc as s_exc
import synapse.axon as s_axon
import synapse.common as s_common
import synapse.cortex as s_cortex
import synapse.telepath as s_telepath

import synapse.lib.base as s_base
import synapse.lib.cell as s_cell
import synapse.lib.coro as s_coro
import synapse.lib.node as s_node
import synapse.lib.time as s_time
import synapse.lib.const as s_const
import synapse.lib.layer as s_layer
import synapse.lib.storm as s_storm
import synapse.lib.output as s_output
import synapse.lib.msgpack as s_msgpack
import synapse.lib.version as s_version
import synapse.lib.jsonstor as s_jsonstor
import synapse.lib.stormsvc as s_stormsvc
import synapse.lib.stormlint as s_stormlint

import synapse.tools.service.backup as s_tools_backup
import synapse.tools.service.promote as s_tools_promote

import synapse.tests.utils as s_t_utils
from synapse.tests.utils import alist

logger = logging.getLogger(__name__)

class OldV3Cell:
    '''
    An Axon or JSONStor on a release which can not be prepared for Synapse 3.x.
    '''
    async def getCellInfo(self):
        return {'cell': {}}

class CortexTest(s_t_utils.SynTest):
    '''
    The tests that should be run with different types of layers
    '''
    async def test_cortex_basics(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                with self.raises(s_exc.NoSuchProp):
                    await core.setPropLocked('newp', True)

                with self.raises(s_exc.NoSuchUniv):
                    await core.setUnivLocked('newp', True)

                with self.raises(s_exc.NoSuchTagProp):
                    await core.setTagPropLocked('newp', True)

                await core.addTagProp('score', ('int', {}), {})

                await core.setPropLocked('inet:ipv4:asn', True)
                await core.setUnivLocked('.seen', True)
                await core.setTagPropLocked('score', True)

                with self.raises(s_exc.IsDeprLocked):
                    await core.nodes('[ inet:ipv4=1.2.3.4 :asn=99 ]')
                with self.raises(s_exc.IsDeprLocked):
                    await core.nodes('[ inet:ipv4=1.2.3.4 .seen=now ]')
                with self.raises(s_exc.IsDeprLocked):
                    await core.nodes('[ inet:ipv4=1.2.3.4 +#foo:score=10 ]')

            # test persistence...
            async with self.getTestCore(dirn=dirn) as core:

                with self.raises(s_exc.IsDeprLocked):
                    await core.nodes('[ inet:ipv4=1.2.3.4 :asn=99 ]')
                with self.raises(s_exc.IsDeprLocked):
                    await core.nodes('[ inet:ipv4=1.2.3.4 .seen=now ]')
                with self.raises(s_exc.IsDeprLocked):
                    await core.nodes('[ inet:ipv4=1.2.3.4 +#foo:score=10 ]')

                await core.setPropLocked('inet:ipv4:asn', False)
                await core.setUnivLocked('.seen', False)
                await core.setTagPropLocked('score', False)

                await core.nodes('[ inet:ipv4=1.2.3.4 :asn=99 .seen=now +#foo:score=10 ]')

            conf = {'modules': [('NewpModule', {})]}
            warn = ''''modules' Cortex config value is deprecated'''
            with self.getLoggerStream('synapse.common') as stream:
                async with self.getTestCore(dirn=dirn, conf=conf) as core:
                    await stream.expect(warn, timeout=12)

    async def test_cortex_cellguid(self):
        iden = s_common.guid()
        conf = {'cell:guid': iden}
        async with self.getTestCore(conf=conf) as core00:
            async with self.getTestCore(conf=conf) as core01:
                self.eq(core00.iden, core01.iden)
                self.eq(core00.jsonstor.iden, core01.jsonstor.iden)
                self.eq(core00.jsonstor.auth.allrole.iden, core01.jsonstor.auth.allrole.iden)
                self.eq(core00.jsonstor.auth.rootuser.iden, core01.jsonstor.auth.rootuser.iden)

    async def test_cortex_handoff(self):

        with self.getTestDir() as dirn:
            async with self.getTestAha() as aha:

                conf = {'aha:provision': await aha.addAhaSvcProv('00.cortex')}

                async with self.getTestCore(conf=conf) as core00:

                    with self.raises(s_exc.BadArg):
                        await core00.handoff(core00.getLocalUrl())

                    self.false((await core00.getCellInfo())['cell']['uplink'])
                    self.none((await core00.getCellInfo())['cell']['mirror'])

                    # provision with the new hostname and mirror config
                    provinfo = {'mirror': '00.cortex'}
                    conf = {'aha:provision': await aha.addAhaSvcProv('01.cortex', provinfo=provinfo)}
                    async with self.getTestCore(conf=conf) as core01:

                        # test out connecting to the leader but having aha chose a mirror
                        async with s_telepath.loadTeleCell(core01.dirn):
                            # wait for the mirror to think it's ready...
                            await asyncio.wait_for(core01.nexsroot.ready.wait(), timeout=3)
                            async with await s_telepath.openurl('aha://cortex...?mirror=true') as proxy:
                                self.eq(await core01.getCellRunId(), await proxy.getCellRunId())

                        await core01.nodes('[ inet:ipv4=1.2.3.4 ]')
                        self.len(1, await core00.nodes('inet:ipv4=1.2.3.4'))

                        self.true(core00.isactive)
                        self.false(core01.isactive)

                        self.true(await s_coro.event_wait(core01.nexsroot.miruplink, timeout=2))
                        self.false((await core00.getCellInfo())['cell']['uplink'])
                        self.true((await core01.getCellInfo())['cell']['uplink'])
                        self.none((await core00.getCellInfo())['cell']['mirror'])
                        self.eq((await core01.getCellInfo())['cell']['mirror'], 'aha://root@00.cortex...')

                        outp = s_output.OutPutStr()
                        argv = ('--svcurl', core01.getLocalUrl())
                        ret = await s_tools_promote.main(argv, outp=outp)  # this is a graceful promotion
                        self.eq(ret, 0)

                        self.true(core01.isactive)
                        self.false(core00.isactive)

                        self.true(await s_coro.event_wait(core00.nexsroot.miruplink, timeout=2))
                        self.true((await core00.getCellInfo())['cell']['uplink'])
                        self.false((await core01.getCellInfo())['cell']['uplink'])
                        # Note: The following mirror may change when SYN-7659 is addressed and greater
                        # control over the topology update is available during the promotion process.
                        self.eq((await core00.getCellInfo())['cell']['mirror'], 'aha://root@cortex...')
                        self.none((await core01.getCellInfo())['cell']['mirror'])

                        mods00 = s_common.yamlload(core00.dirn, 'cell.mods.yaml')
                        mods01 = s_common.yamlload(core01.dirn, 'cell.mods.yaml')
                        self.eq(mods00, {'mirror': 'aha://root@cortex...'})
                        self.eq(mods01, {'mirror': None})

                        await core00.nodes('[inet:ipv4=5.5.5.5]')
                        self.len(1, await core01.nodes('inet:ipv4=5.5.5.5'))

                        # After doing the promotion, provision another mirror cortex.
                        # This pops the mirror config out of the mods file we copied
                        # from the backup.
                        provinfo = {'mirror': '01.cortex'}
                        conf = {'aha:provision': await aha.addAhaSvcProv('02.cortex', provinfo=provinfo)}
                        async with self.getTestCore(conf=conf) as core02:
                            self.false(core02.isactive)
                            self.eq(core02.conf.get('mirror'), 'aha://root@01.cortex...')
                            mods02 = s_common.yamlload(core02.dirn, 'cell.mods.yaml')
                            self.eq(mods02, {})
                            # The mirror writeback and change distribution works
                            self.len(0, await core01.nodes('inet:ipv4=6.6.6.6'))
                            self.len(0, await core00.nodes('inet:ipv4=6.6.6.6'))
                            self.len(1, await core02.nodes('[inet:ipv4=6.6.6.6]'))
                            await core00.sync()
                            self.len(1, await core01.nodes('inet:ipv4=6.6.6.6'))
                            self.len(1, await core00.nodes('inet:ipv4=6.6.6.6'))
                            # list mirrors
                            exp = ['aha://00.cortex.synapse', 'aha://02.cortex.synapse']
                            self.sorteq(exp, await core00.getMirrorUrls())
                            self.sorteq(exp, await core01.getMirrorUrls())
                            self.sorteq(exp, await core02.getMirrorUrls())
                            self.true(await s_coro.event_wait(core02.nexsroot.miruplink, timeout=2))
                            self.true((await core00.getCellInfo())['cell']['uplink'])
                            self.false((await core01.getCellInfo())['cell']['uplink'])
                            self.true((await core02.getCellInfo())['cell']['uplink'])

                            # writes queued on nexslock during a handoff land on the new leader
                            gate = asyncio.Event()
                            entered = asyncio.Event()
                            waitNexsOffs = core00.waitNexsOffs

                            async def gatedWaitNexsOffs(offs, timeout=None):
                                entered.set()
                                await gate.wait()
                                return await waitNexsOffs(offs, timeout=timeout)

                            async def waitLockQueue(size):
                                while len(core01.nexslock._waiters or ()) < size:
                                    await asyncio.sleep(0.01)

                            with patch.object(core00, 'waitNexsOffs', gatedWaitNexsOffs):

                                hand = core01.schedCoro(core01.handoff(core00.getLocalUrl()))
                                self.true(await s_coro.event_wait(entered, timeout=10))

                                tasks = [core01.schedCoro(core01.setStormVar(f'old{i}', i)) for i in range(7)]
                                tasks.append(core01.schedCoro(core01.auth.addUser('handoffuser')))
                                tasks.append(core01.schedCoro(core01.nodes('[ inet:ipv4=7.7.7.7 ]')))

                                # writes forwarded to the old leader by the promotion target and a mirror
                                fwds = [
                                    core00.schedCoro(core00.setStormVar('fwd00', 'fwd00')),
                                    core02.schedCoro(core02.setStormVar('fwd02', 'fwd02')),
                                ]

                                await asyncio.wait_for(waitLockQueue(11), timeout=10)

                                gate.set()
                                await asyncio.wait_for(hand, timeout=30)

                            retn = await asyncio.wait_for(asyncio.gather(*tasks), timeout=30)
                            self.len(1, retn[-1])
                            self.eq(('inet:ipv4', 0x07070707), retn[-1][0].ndef)

                            # promoting core00 closes its link to core01 under the in-flight forward
                            with self.raises(s_exc.LinkShutDown):
                                await asyncio.wait_for(fwds[0], timeout=30)

                            # core01 forwards the write from core02 on to the new leader
                            await asyncio.wait_for(fwds[1], timeout=30)

                            self.true(core00.isactive)
                            self.false(core01.isactive)

                            for i in range(8):
                                await core00.setStormVar(f'new{i}', i)

                            await asyncio.wait_for(core01.sync(), timeout=30)
                            await asyncio.wait_for(core02.sync(), timeout=30)

                            for core in (core00, core01, core02):
                                for i in range(7):
                                    self.eq(i, await core.getStormVar(f'old{i}'))

                                for i in range(8):
                                    self.eq(i, await core.getStormVar(f'new{i}'))

                                self.nn(await core.auth.getUserByName('handoffuser'))
                                self.len(1, await core.nodes('inet:ipv4=7.7.7.7'))
                                self.none(await core.getStormVar('fwd00'))
                                self.eq('fwd02', await core.getStormVar('fwd02'))

                            indx = await core00.getNexsIndx()
                            self.eq(indx, await core01.getNexsIndx())
                            self.eq(indx, await core02.getNexsIndx())

                            nexs00 = [item async for item in core00.getNexusChanges(0, wait=False)]
                            nexs01 = [item async for item in core01.getNexusChanges(0, wait=False)]
                            nexs02 = [item async for item in core02.getNexusChanges(0, wait=False)]
                            self.len(indx, nexs00)
                            self.eq(nexs00, nexs01)
                            self.eq(nexs00, nexs02)

    async def test_cortex_bugfix_2_80_0(self):
        async with self.getRegrCore('2.80.0-jsoniden') as core:
            self.eq(core.jsonstor.iden, s_common.guid((core.iden, 'jsonstor')))

    async def test_cortex_usernotifs(self):

        async def testUserNotifs(core):
            async with core.getLocalProxy() as proxy:
                root = core.auth.rootuser.iden
                indx = await proxy.addUserNotif(root, 'hehe', {'foo': 'bar'})
                self.nn(indx)
                item = await proxy.getUserNotif(indx)
                self.eq(root, item[0])
                self.eq('hehe', item[2])
                self.eq({'foo': 'bar'}, item[3])
                msgs = [x async for x in proxy.iterUserNotifs(root)]

                self.len(1, msgs)
                self.eq(root, msgs[0][1][0])
                self.eq('hehe', msgs[0][1][2])
                self.eq({'foo': 'bar'}, msgs[0][1][3])

                await proxy.delUserNotif(indx)
                self.none(await proxy.getUserNotif(indx))

                retn = []
                done = asyncio.Event()
                async def watcher():
                    async for item in proxy.watchAllUserNotifs():
                        retn.append(item)
                        done.set()
                        return
                core.schedCoro(watcher())
                await asyncio.sleep(0.1)
                await proxy.addUserNotif(root, 'lolz')
                await asyncio.wait_for(done.wait(), timeout=2)
                self.len(1, retn)
                self.eq(retn[0][1][0], root)
                self.eq(retn[0][1][2], 'lolz')

        # test a local jsonstor
        async with self.getTestCore() as core:
            await testUserNotifs(core)

        # test with a remote jsonstor
        async with self.getTestJsonStor() as jsonstor:
            conf = {'jsonstor': jsonstor.getLocalUrl()}
            async with self.getTestCore(conf=conf) as core:
                await testUserNotifs(core)

    async def test_cortex_jsonstor(self):

        async def testCoreJson(core):
            self.none(await core.getJsonObj('foo'))
            self.none(await core.getJsonObjProp('foo', 'bar'))
            self.none(await core.setJsonObj('foo', {'bar': 'baz'}))
            self.true(await core.setJsonObjProp('foo', 'zip', 'zop'))

            self.true(await core.hasJsonObj('foo'))
            self.false(await core.hasJsonObj('newp'))

            self.eq('baz', await core.getJsonObjProp('foo', 'bar'))
            self.eq({'bar': 'baz', 'zip': 'zop'}, await core.getJsonObj('foo'))

            self.true(await core.delJsonObjProp('foo', 'bar'))
            self.eq({'zip': 'zop'}, await core.getJsonObj('foo'))
            self.none(await core.delJsonObj('foo'))
            self.none(await core.getJsonObj('foo'))

            await core.setJsonObj('foo/bar', 'zoinks')
            items = [x async for x in core.getJsonObjs(('foo'))]
            self.eq(items, ((('bar',), 'zoinks'),))

        # test with a remote jsonstor
        async with self.getTestJsonStor() as jsonstor:
            conf = {'jsonstor': jsonstor.getLocalUrl()}
            async with self.getTestCore(conf=conf) as core:
                await testCoreJson(core)
                self.true(core.jsonready.is_set())

                # the JSONStor is checked and prepared through the Cortex
                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('Checking the JSONStor...', msgs)
                self.stormIsInPrint('This jsonstorcell has no other Synapse 3.x readiness checks.', msgs)
                self.stormNotInPrint('These services', msgs)
                self.none(await jsonstor.getV3Value('preflight', 'result', defval=None))

                msgs = await core.stormlist('v3.prepare')
                self.stormIsInPrint('Checking and preparing the JSONStor...', msgs)
                self.stormIsInPrint('This jsonstorcell has nothing to prepare for Synapse 3.x.', msgs)
                self.stormNotInPrint('These services', msgs)
                self.true((await jsonstor.getV3Value('preflight', 'result'))['ok'])

                with patch.object(core.jsonstor, 'proxy', side_effect=TimeoutError()):
                    msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('ERROR: The JSONStor is not connected.', msgs)
                self.stormIsInPrint('These services have errors blocking Synapse 3.x: JSONStor.', msgs)

            self.false(core.jsonready.is_set())

        # a JSONStor which is down is not connected, without waiting out the telepath timeout
        async with self.getTestCore(conf={'jsonstor': 'tcp://127.0.0.1:1/newp'}) as core:
            msgs = await asyncio.wait_for(core.stormlist('v3.prepare --dry-run'), timeout=5)
            self.stormIsInPrint('ERROR: The JSONStor is not connected.', msgs)
            self.stormIsInPrint('These services have errors blocking Synapse 3.x: JSONStor.', msgs)

        # an Axon or JSONStor on a release which can not be prepared for 3.x is not ready
        async with self.getTestDmon() as dmon:
            dmon.share('oldcell', OldV3Cell())
            url = f'tcp://127.0.0.1:{dmon.addr[1]}/oldcell'
            async with self.getTestCore(conf={'axon': url, 'jsonstor': url}) as core:
                await core.axready.wait()
                await core.jsonready.wait()

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('ERROR: The Axon must be upgraded to a Synapse 2.x release which can prepare it '
                                    'for Synapse 3.x.', msgs)
                self.stormIsInPrint('ERROR: The JSONStor must be upgraded to a Synapse 2.x release which can prepare '
                                    'it for Synapse 3.x.', msgs)
                self.stormIsInPrint('These services have errors blocking Synapse 3.x: Axon, JSONStor.', msgs)

        # test a local jsonstor
        async with self.getTestCore() as core:
            await testCoreJson(core)
            self.true(core.jsonready.is_set())

            # an embedded JSONStor blocks the 3.x upgrade, and is never prepared itself
            path = os.path.join(core.dirn, 'jsonstor')
            msgs = await core.stormlist('v3.prepare --dry-run')
            self.stormIsInPrint(f'ERROR: The Cortex has an embedded JSONStor in {path}. Move it to a standalone '
                                'JSONStor service and set the jsonstor config option on the Cortex.', msgs)
            self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)
            self.stormNotInPrint('Checking the JSONStor...', msgs)

        # a JSONStor directory left behind once the Cortex uses a standalone JSONStor is a warning
        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                pass

            async with self.getTestJsonStor() as jsonstor:
                async with self.getTestCore(dirn=dirn, conf={'jsonstor': jsonstor.getLocalUrl()}) as core:

                    path = os.path.join(dirn, 'jsonstor')
                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormIsInPrint(f'WARNING: The Cortex no longer uses the JSONStor in {path}, since the '
                                        'jsonstor config option is set. Remove the directory.', msgs)
                    self.stormNotInPrint('ERROR: The Cortex no longer uses', msgs)

                    shutil.rmtree(path)

                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormNotInPrint(' JSONStor in ', msgs)

        # test a local jsonstor and mirror writeback
        with self.getTestDir() as dirn:
            path00 = os.path.join(dirn, 'core00')
            path01 = os.path.join(dirn, 'core01')
            conf00 = {'nexslog:en': True}
            async with self.getTestCore(dirn=path00, conf=conf00) as core00:
                self.true(core00.isactive)

            s_tools_backup.backup(path00, path01)
            async with self.getTestCore(dirn=path00, conf=conf00) as core00:
                conf01 = {'nexslog:en': True, 'mirror': core00.getLocalUrl()}
                async with self.getTestCore(dirn=path01, conf=conf01) as core01:
                    await testCoreJson(core01)
                    self.eq(await core00.getJsonObj('foo/bar'), 'zoinks')
                    self.eq(await core01.getJsonObj('foo/bar'), 'zoinks')

        # test a local jsonstor and mirror sync
        with self.getTestDir() as dirn:
            path00 = os.path.join(dirn, 'core00')
            path01 = os.path.join(dirn, 'core01')
            conf00 = {'nexslog:en': True}
            async with self.getTestCore(dirn=path00, conf=conf00) as core00:
                self.true(core00.isactive)

            s_tools_backup.backup(path00, path01)
            async with self.getTestCore(dirn=path00, conf=conf00) as core00:
                conf01 = {'nexslog:en': True, 'mirror': core00.getLocalUrl()}
                async with self.getTestCore(dirn=path01, conf=conf01) as core01:
                    await testCoreJson(core00)
                    await core01.sync()
                    self.eq(await core00.getJsonObj('foo/bar'), 'zoinks')
                    self.eq(await core01.getJsonObj('foo/bar'), 'zoinks')

        # Test startup sequencing. We must create the child cells prior to
        # the nexus recover() call from occuring :)
        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                await core.callStorm('$lib.jsonstor.set((path,), hehe)')

            with self.getLoggerStream('synapse.lib.nexus') as stream:
                async with self.getTestCore(dirn=dirn) as core:
                    q = 'return( $lib.jsonstor.get((path,)) )'
                    self.eq('hehe', await core.callStorm(q))
            self.notin('Exception while replaying log', stream.getvalue())

    async def test_cortex_layer_mirror(self):

        # test a layer mirror from a layer
        with self.getTestDir() as dirn:
            dirn00 = s_common.genpath(dirn, 'core00')
            dirn01 = s_common.genpath(dirn, 'core01')
            dirn02 = s_common.genpath(dirn, 'core02')
            async with self.getTestCore(dirn=dirn00) as core00:
                self.len(1, await core00.nodes('[ inet:email=visi@vertex.link ]'))

                async with self.getTestCore(dirn=dirn01) as core01:

                    layr00 = await core00.addLayer()
                    layr00iden = layr00.get('iden')
                    view00 = await core00.addView({'layers': (layr00iden,)})
                    view00iden = view00.get('iden')

                    layr00url = core00.getLocalUrl(share=f'*/layer/{layr00iden}')

                    layr01 = await core01.addLayer({'mirror': layr00url})
                    layr01iden = layr01.get('iden')
                    view01 = await core01.addView({'layers': (layr01iden,)})
                    view01iden = view01.get('iden')

                    self.nn(core01.getLayer(layr01iden).leadtask)
                    self.none(core00.getLayer(layr00iden).leadtask)

                    self.len(1, await core01.nodes('[ inet:fqdn=vertex.link ]', opts={'view': view01iden}))
                    self.len(1, await core00.nodes('inet:fqdn=vertex.link', opts={'view': view00iden}))

                    info00 = await core00.callStorm(f'return($lib.layer.get({layr00iden}).getMirrorStatus())')
                    self.false(info00.get('mirror'))

                    info01 = await core01.callStorm(f'return($lib.layer.get({layr01iden}).getMirrorStatus())')
                    self.true(info01.get('mirror'))
                    self.nn(info01['local']['size'])
                    self.nn(info01['remote']['size'])
                    self.eq(info01['local']['size'], info01['remote']['size'])

                    # mangle some state for test coverage...
                    await core01.getLayer(layr01iden).initLayerActive()
                    self.nn(core01.getLayer(layr01iden).leader)
                    self.nn(core01.getLayer(layr01iden).leadtask)

                    await core01.getLayer(layr01iden).initLayerPassive()
                    self.none(core01.getLayer(layr01iden).leader)
                    self.none(core01.getLayer(layr01iden).leadtask)

                    with self.raises(s_exc.NoSuchLayer):
                        await core01.saveLayerNodeEdits(s_common.guid(), (), {})

            s_tools_backup.backup(dirn01, dirn02)

            async with self.getTestCore(dirn=dirn00) as core00:
                async with self.getTestCore(dirn=dirn01) as core01:
                    self.gt(await core01.getLayer(layr01iden)._getLeadOffs(), 0)
                    self.len(1, await core01.nodes('[ inet:ipv4=1.2.3.4 ]', opts={'view': view01iden}))
                    self.len(1, await core00.nodes('inet:ipv4=1.2.3.4', opts={'view': view00iden}))

                    # ludicrous speed!
                    lurl01 = core01.getLocalUrl()
                    conf = {'mirror': core01.getLocalUrl()}
                    async with self.getTestCore(dirn=dirn02, conf=conf) as core02:
                        self.len(1, await core02.nodes('[ inet:ipv4=55.55.55.55 ]', opts={'view': view01iden}))
                        self.len(1, await core01.nodes('inet:ipv4=55.55.55.55', opts={'view': view01iden}))
                        self.len(1, await core00.nodes('inet:ipv4=55.55.55.55', opts={'view': view00iden}))

        # test a layer mirror from a view
        async with self.getTestCore() as core00:
            self.len(1, await core00.nodes('[ inet:email=visi@vertex.link ]'))

            async with self.getTestCore() as core01:

                layr00 = await core00.addLayer()
                layr00iden = layr00.get('iden')
                view00 = await core00.addView({'layers': (layr00iden,)})
                view00iden = view00.get('iden')
                view00opts = {'view': view00iden}

                layr00url = core00.getLocalUrl(share=f'*/view/{view00iden}')

                layr01 = await core01.addLayer({'mirror': layr00url})
                layr01iden = layr01.get('iden')
                view01 = await core01.addView({'layers': (layr01iden,)})
                view01opts = {'view': view01.get('iden')}

                self.len(1, await core01.nodes('[ inet:fqdn=vertex.link ]', opts=view01opts))
                self.len(1, await core00.nodes('inet:fqdn=vertex.link', opts=view00opts))

                info00 = await core00.callStorm(f'return($lib.layer.get({layr00iden}).getMirrorStatus())')
                self.false(info00.get('mirror'))

                info01 = await core01.callStorm(f'return($lib.layer.get({layr01iden}).getMirrorStatus())')
                self.true(info01.get('mirror'))
                self.nn(info01['local']['size'])
                self.nn(info01['remote']['size'])
                self.eq(info01['local']['size'], info01['remote']['size'])

                await core00.nodes('trigger.add node:del --form inet:fqdn --query {[test:str=foo]}', opts=view00opts)

                await core01.nodes('inet:fqdn=vertex.link | delnode', opts=view01opts)

                await core00.sync()
                self.len(0, await core00.nodes('inet:fqdn=vertex.link', opts=view00opts))
                self.len(1, await core00.nodes('test:str=foo', opts=view00opts))

                layr = core01.getLayer(layr01iden)
                await layr.storNodeEdits((), {'user': s_common.guid()})

    async def test_cortex_v3_migr_queues(self):

        async with self.getTestAxon() as axon, self.getTestJsonStor() as jsonstor:

            conf = {'axon': axon.getLocalUrl(), 'jsonstor': jsonstor.getLocalUrl()}

            async with self.getTestCore(conf=conf) as core:

                def getWarns(msgs):
                    return [m[1]['mesg'] for m in msgs
                            if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: ')]

                tail = ('model migration could not migrate. The Synapse 3.x migration drops the queue along with its '
                        'nodes.')

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('Checking for nodes left in model migration queues...', msgs)
                self.stormHasNoWarnErr(msgs)

                names = [q[0] for q in s_const.V3_MIGR_QUEUES]
                self.eq(names, ['model_0_2_31:nodes', 'model_0_2_35:nodes', 'model_0_2_37:nodes',
                                'model_0_2_38:nodes'])

                # an empty queue is not a warning
                for name in names:
                    await core.addCoreQueue(name, {})

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

                for size, name in enumerate(names, start=1):
                    await core.coreQueuePuts(name, [{'formname': 'test:str', 'formvalu': str(i)} for i in range(size)])

                mesgs = (
                    'WARNING: The model_0_2_31:nodes queue holds 1 node which the it:sec:cpe ' + tail +
                    ' Review or repair them with $lib.model.migration.s.model_0_2_31 before migrating.',
                    'WARNING: The model_0_2_35:nodes queue holds 2 nodes which the inet:server, inet:client and '
                    'inet:url ' + tail + ' Review them with $lib.queue.get(model_0_2_35:nodes) before migrating.',
                    'WARNING: The model_0_2_37:nodes queue holds 3 nodes which the econ:bank:aba:rtn, '
                    'econ:bank:iban and econ:bank:swift:bic ' + tail +
                    ' Review or repair them with $lib.model.migration.s.model_0_2_37 before migrating.',
                    'WARNING: The model_0_2_38:nodes queue holds 4 nodes which the inet:url ' + tail +
                    ' Review or repair them with $lib.model.migration.s.model_0_2_38 before migrating.',
                )

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.eq(list(mesgs), getWarns(msgs))
                self.stormNotInPrint('ERROR: ', msgs)
                self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                # the warnings do not block the preparation
                msgs = await core.stormlist('v3.prepare')
                self.eq(list(mesgs), getWarns(msgs))
                self.stormNotInPrint('ERROR: ', msgs)
                self.stormIsInPrint('Your Cortex is ready for Synapse 3.x.', msgs)

                result = await core.getV3Value('preflight', 'result')
                self.true(result['ok'])

                # repairing a queued node removes it from the queue and the count
                await core.coreQueuePop('model_0_2_38:nodes', 0)

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.isin(mesgs[3].replace('holds 4 nodes', 'holds 3 nodes'), getWarns(msgs))

                # an emptied queue is not a warning
                for name in names:
                    await core.coreQueueCull(name, 10)

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

    async def test_cortex_v3_layers(self):

        async with self.getTestAxon() as axon, self.getTestJsonStor() as jsonstor:

            conf = {'axon': axon.getLocalUrl(), 'jsonstor': jsonstor.getLocalUrl()}

            async with self.getTestCore(conf=conf) as core:

                def getWarns(msgs):
                    return [m[1]['mesg'] for m in msgs
                            if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: ')]

                tail = ('Synapse 3.x keeps the layer and its data but drops the {} setting, so it stops syncing. Set up'
                        ' layer push or pull again after migrating.')

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('Checking for mirror and upstream layers, and layer push and pull configurations...',
                                    msgs)
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

                url00 = 'tcp://root:secret@127.0.0.1:1/*/layer/mirr'
                url01 = 'tcp://root:secret@127.0.0.1:1/*/layer/up00'
                url02 = 'tcp://root:secret@127.0.0.1:1/*/layer/up01'

                mirr = await core.addLayer({'name': 'mirrlayr', 'mirror': url00})
                mirrs = await core.addLayer({'mirror': [url01, url02]})
                uplayr = await core.addLayer({'upstream': [url01, url02]})
                strlayr = await core.addLayer({'upstream': url01})

                urls = 'tcp://root:****@127.0.0.1:1/*/layer/up00, tcp://root:****@127.0.0.1:1/*/layer/up01'

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.len(4, warns)

                mesg = (f"WARNING: Layer {mirr['iden']} (mirrlayr) mirrors tcp://root:****@127.0.0.1:1/*/layer/mirr. "
                        + tail.format('mirror'))
                self.isin(mesg, warns)

                mesg = f"WARNING: Layer {mirrs['iden']} mirrors {urls}. " + tail.format('mirror')
                self.isin(mesg, warns)

                mesg = f"WARNING: Layer {uplayr['iden']} pulls from upstream layers {urls}. " + tail.format('upstream')
                self.isin(mesg, warns)

                mesg = (f"WARNING: Layer {strlayr['iden']} pulls from upstream layers"
                        f" tcp://root:****@127.0.0.1:1/*/layer/up00. " + tail.format('upstream'))
                self.isin(mesg, warns)

                self.stormNotInPrint(f'Layer {core.getLayer().iden}', msgs)
                self.stormNotInPrint('secret', msgs)
                self.stormNotInPrint('ERROR: ', msgs)
                self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                for ldef in (mirr, mirrs, uplayr, strlayr):
                    await core.delLayer(ldef['iden'])

                # layer definitions do not validate mirror or upstream, so any stored value must render safely
                layr = core.getLayer()
                layr.layrinfo['mirror'] = [
                    {'host': '127.0.0.1', 'port': 1, 'user': 'root', 'passwd': 'secret'},
                    'mirralias',
                    10,
                ]
                layr.layrinfo['upstream'] = ('tcp://127.0.0.1:1/', ['nested', 'secret'])

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.len(2, warns)

                info = "{'host': '127.0.0.1', 'port': 1, 'user': 'root', 'passwd': '****'}"
                mesg = (f'WARNING: Layer {layr.iden} (default) mirrors {info}, mirralias, <int>. '
                        + tail.format('mirror'))
                self.isin(mesg, warns)

                mesg = (f'WARNING: Layer {layr.iden} (default) pulls from upstream layers tcp://127.0.0.1:1/, <list>. '
                        + tail.format('upstream'))
                self.isin(mesg, warns)

                self.stormNotInPrint('secret', msgs)
                self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                layr.layrinfo['mirror'] = {'host': '127.0.0.1', 'port': 1}
                layr.layrinfo['upstream'] = 10

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.len(2, warns)

                info = "{'host': '127.0.0.1', 'port': 1}"
                mesg = f'WARNING: Layer {layr.iden} (default) mirrors {info}. ' + tail.format('mirror')
                self.isin(mesg, warns)

                mesg = (f'WARNING: Layer {layr.iden} (default) pulls from upstream layers <int>. '
                        + tail.format('upstream'))
                self.isin(mesg, warns)

                layr.layrinfo.pop('mirror')
                layr.layrinfo.pop('upstream')

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

    async def test_cortex_v3_layers_pushpull(self):

        async with self.getTestAxon() as axon, self.getTestJsonStor() as jsonstor:

            conf = {'axon': axon.getLocalUrl(), 'jsonstor': jsonstor.getLocalUrl()}

            async with self.getTestCore(conf=conf) as core:

                def getWarns(msgs):
                    return [m[1]['mesg'] for m in msgs
                            if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: ')]

                tail = ('The Synapse 3.x migration disables it. Once both Cortexes are on 3.x, re-create it with '
                        'layer.{}.add rather than re-enabling it, so it does not resume from a 2.x offset.')

                await core.auth.rootuser.setPasswd('secret')
                host, port = await core.dmon.listen('tcp://127.0.0.1:0/')

                pushlayr = await core.addLayer({'name': 'pushlayr'})
                pulllayr = await core.addLayer({'name': 'pulllayr'})
                offlayr = await core.addLayer({'name': 'offlayr'})
                plainlayr = await core.addLayer()

                url = f'tcp://root:secret@127.0.0.1:{port}/*/layer/{plainlayr["iden"]}'
                masked = f'tcp://root:****@127.0.0.1:{port}/*/layer/{plainlayr["iden"]}'

                opts = {'vars': {'url': url, 'push': pushlayr['iden'], 'pull': pulllayr['iden'],
                                 'off': offlayr['iden']}}

                push = await core.callStorm('return($lib.layer.get($push).addPush($url))', opts=opts)
                pull = await core.callStorm('return($lib.layer.get($pull).addPull($url))', opts=opts)
                offpush = await core.callStorm('return($lib.layer.get($off).addPush($url))', opts=opts)
                offpull = await core.callStorm('return($lib.layer.get($off).addPull($url))', opts=opts)

                self.none(await core.modLayrPush(offlayr['iden'], offpush['iden'], {'enabled': False}))
                self.none(await core.modLayrPull(offlayr['iden'], offpull['iden'], {'enabled': False}))

                pushmesg = (f"WARNING: Layer {pushlayr['iden']} (pushlayr) pushes to {masked} (layer push "
                            f"{push['iden']}). " + tail.format('push'))
                pullmesg = (f"WARNING: Layer {pulllayr['iden']} (pulllayr) pulls from {masked} (layer pull "
                            f"{pull['iden']}). " + tail.format('pull'))

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.len(2, warns)
                self.isin(pushmesg, warns)
                self.isin(pullmesg, warns)

                # disabled configurations, a layer without any, and the default layer get no warning
                self.stormNotInPrint(f"Layer {offlayr['iden']}", msgs)
                self.stormNotInPrint(f"Layer {plainlayr['iden']}", msgs)
                self.stormNotInPrint(f'Layer {core.getLayer().iden}', msgs)
                self.stormNotInPrint('secret', msgs)
                self.stormNotInPrint('ERROR: ', msgs)
                self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                # the check reads the current state of each configuration
                self.none(await core.modLayrPush(offlayr['iden'], offpush['iden'], {'enabled': True}))

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.len(3, warns)
                self.isin(pushmesg, warns)
                self.isin(pullmesg, warns)
                self.isin(f"WARNING: Layer {offlayr['iden']} (offlayr) pushes to {masked} (layer push "
                          f"{offpush['iden']}). " + tail.format('push'), warns)

                self.none(await core.modLayrPush(offlayr['iden'], offpush['iden'], {'enabled': False}))

                # any stored url renders safely
                layr = core.getLayer(plainlayr['iden'])
                layr.layrinfo['pushs'] = {'newp': {'url': 10}}
                layr.layrinfo['pulls'] = {'nope': {}}

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.len(4, warns)
                self.isin(f"WARNING: Layer {plainlayr['iden']} pushes to <int> (layer push newp). "
                          + tail.format('push'), warns)
                self.isin(f"WARNING: Layer {plainlayr['iden']} pulls from <NoneType> (layer pull nope). "
                          + tail.format('pull'), warns)

                layr.layrinfo.pop('pushs')
                layr.layrinfo.pop('pulls')

                for ldef in (pushlayr, pulllayr, offlayr):
                    await core.delLayer(ldef['iden'])

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

    async def test_cortex_v3_storm(self):

        # standalone services so the result is ok when the only findings are warnings
        async with self.getTestAxon() as axon, self.getTestJsonStor() as jsonstor:

            conf = {'axon': axon.getLocalUrl(), 'jsonstor': jsonstor.getLocalUrl()}

            async with self.getTestCore(conf=conf) as core:

                def getWarns(msgs):
                    return [m[1]['mesg'] for m in msgs
                            if m[0] == 'print' and m[1]['mesg'].startswith('WARNING: ')]

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('Checking stored Storm for changes Synapse 3.x requires...', msgs)
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

                fork = await core.callStorm('return($lib.view.get().fork().iden)')

                good = '$x = (true)'
                opts = {'vars': {'q': good}}

                await core.callStorm('cron.add --name goodcron --minute 30 { $x = (true) }')
                await core.callStorm('$lib.trigger.add(({"cond": "node:add", "form": "inet:ipv4", "storm": $q}))',
                                     opts={'view': fork, 'vars': {'q': good}})
                await core.callStorm('$lib.macro.set(goodmacro, $q)', opts=opts)
                await core.callStorm('$lib.dmon.add($q, name=gooddmon)', opts=opts)
                await core.callStorm('$api = $lib.cortex.httpapi.add(good) $api.methods.get = $q', opts=opts)
                await core.callStorm('$lib.view.hook.add(goodhook, created, $q)', opts=opts)
                await core.addStormGraph({
                    'name': 'goodgraph',
                    'filters': ['+#foo'],
                    'pivots': ['-> inet:dns:a'],
                    'forms': {'inet:fqdn': {'filters': ['+#bar'], 'pivots': ['-> *']}},
                })
                await core.addStormGraph({'name': 'baregraph'})

                oauth = {
                    'scope': 'allthethings',
                    'client_id': 'root',
                    'auth_uri': 'https://127.0.0.1/authorize',
                    'token_uri': 'https://127.0.0.1/token',
                    'redirect_uri': 'https://127.0.0.1/oauth2',
                }
                callstorm = {'query': good, 'view': core.view.iden}
                await core.addOAuthProvider({
                    **oauth,
                    'iden': s_common.guid(),
                    'name': 'goodoauth',
                    'auth_scheme': 'client_assertion',
                    'client_assertion': {'cortex:callstorm': callstorm},
                })

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('Checking stored Storm for changes Synapse 3.x requires...', msgs)
                self.len(0, getWarns(msgs))
                self.stormHasNoWarnErr(msgs)

                bad = '$y = (1)\n  $x = $lib.true'
                opts = {'vars': {'q': bad}}

                await core.callStorm('cron.add --name mycron --minute 30 { $x = $lib.true }')
                await core.callStorm('cron.add --minute 30 { $y = (1)\n  $x = $lib.true }')
                crons = {appt.name: iden for iden, appt in core.agenda.list()}

                trig00 = await core.callStorm('''
                    $tdef = ({"cond": "node:add", "form": "inet:ipv4", "storm": $q, "name": "mytrig"})
                    return($lib.trigger.add($tdef).iden)
                ''', opts={'view': fork, 'vars': {'q': bad}})
                trig01 = await core.callStorm('''
                    return($lib.trigger.add(({"cond": "node:add", "form": "inet:ipv4", "storm": $q})).iden)
                ''', opts=opts)

                await core.callStorm('$lib.macro.set(mymacro, $q)', opts=opts)
                await core.addStormMacro({'name': 'badmacro', 'storm': '$x = (('})

                dmon00 = await core.callStorm('return($lib.dmon.add($q, name=mydmon).iden)', opts=opts)
                dmon01 = await core.callStorm('return($lib.dmon.add($q).iden)', opts=opts)

                http = await core.callStorm('''
                    $api = $lib.cortex.httpapi.add(mypath)
                    $api.methods.get = $q
                    return($api.iden)
                ''', opts=opts)

                hook = await core.callStorm('return($lib.view.hook.add(myhook, created, $q).iden)', opts=opts)

                prov = s_common.guid()
                await core.addOAuthProvider({
                    **oauth,
                    'iden': prov,
                    'name': 'myoauth',
                    'auth_scheme': 'client_assertion',
                    'client_assertion': {'cortex:callstorm': {**callstorm, 'query': bad}},
                })

                gdef = await core.addStormGraph({
                    'name': 'mygraph',
                    'filters': ['+#foo', '+inet:fqdn:zone=$lib.true'],
                    'pivots': ['-> inet:ipv4'],
                    'forms': {
                        '*': {'pivots': ['-> inet:ipv4']},
                        'inet:fqdn': {'filters': ['+:zone=$lib.true'], 'pivots': ['-> inet:dns:a', '-> inet:ipv4']},
                    },
                })
                graph = gdef['iden']

                # noqa lines are skipped
                noqa = {'vars': {'q': '$x = $lib.true // noqa'}}
                await core.callStorm('$lib.macro.set(noqamacro, $q)', opts=noqa)

                # Power-Up dmons are linted from the Power-Up source
                pkgdmon = s_common.guid()
                await core.addStormPkg({
                    'name': 'v3dmonpkg',
                    'version': '0.0.1',
                    'dmons': [{'iden': pkgdmon, 'name': 'pkgdmon', 'storm': '$x = $lib.true'}],
                    'graphs': [{'name': 'pkggraph', 'pivots': ['-> inet:ipv4']}],
                })
                q = '$lib.dmon.add(${ $x = $lib.true }, ddef=({"iden": $iden, "name": "pkgdmon"}))'
                await core.callStorm(q, opts={'vars': {'iden': pkgdmon}})
                self.nn(core.stormdmondefs.get(pkgdmon))

                pkggraph = s_common.guid(('v3dmonpkg', 'pkggraph'))
                self.nn(core.pkggraphs.get(pkggraph))

                # OAuth providers without a callstorm client assertion have no Storm to lint
                provsecret = s_common.guid()
                await core.addOAuthProvider({
                    **oauth,
                    'iden': provsecret,
                    'name': 'secretoauth',
                    'auth_scheme': 'basic',
                    'client_secret': 'secret',
                })

                provazure = s_common.guid()
                with self.getTestDir() as dirn:
                    tokenfile = s_common.genpath(dirn, 'token')
                    with s_common.genfile(tokenfile) as fd:
                        fd.write(b'token')

                    with self.setTstEnvars(AZURE_FEDERATED_TOKEN_FILE=tokenfile):
                        await core.addOAuthProvider({
                            **oauth,
                            'iden': provazure,
                            'name': 'azureoauth',
                            'auth_scheme': 'client_assertion',
                            'client_assertion': {'msft:azure:workloadidentity': {'token': True}},
                        })

                tail = 'line 2, column 8: R001 $lib.true was removed, use (true).'

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                warns = getWarns(msgs)
                self.len(16, warns)

                mycron = crons['mycron']
                mesg = f'WARNING: Cron job {mycron} (mycron) line 1, column 6: R001 $lib.true was removed, use (true).'
                self.isin(mesg, warns)

                self.isin(f'WARNING: Cron job {crons[""]} {tail}', warns)
                self.isin(f'WARNING: Trigger {trig00} (mytrig) in view {fork} {tail}', warns)
                self.isin(f'WARNING: Trigger {trig01} in view {core.view.iden} {tail}', warns)
                self.isin(f'WARNING: Macro mymacro {tail}', warns)
                self.isin(f'WARNING: Dmon {dmon00} (mydmon) {tail}', warns)
                self.isin(f'WARNING: Dmon {dmon01} (noname) {tail}', warns)
                self.isin(f'WARNING: Extended HTTP API {http} (mypath) GET method {tail}', warns)
                self.isin(f'WARNING: View hook {hook} (myhook) {tail}', warns)
                self.isin(f'WARNING: OAuth provider {prov} (myoauth) client assertion {tail}', warns)

                gtail = 'line 1, column 4: M001 inet:ipv4 is renamed to inet:ip in 3.x.'
                self.isin(f'WARNING: Graph projection {graph} (mygraph) pivot 0 {gtail}', warns)
                self.isin(f'WARNING: Graph projection {graph} (mygraph) form * pivot 0 {gtail}', warns)
                self.isin(f'WARNING: Graph projection {graph} (mygraph) form inet:fqdn pivot 1 {gtail}', warns)

                mesg = (f'WARNING: Graph projection {graph} (mygraph) filter 1 line 1, column 17: R001 $lib.true was'
                        ' removed, use (true).')
                self.isin(mesg, warns)

                mesg = (f'WARNING: Graph projection {graph} (mygraph) form inet:fqdn filter 0 line 1, column 8: R001'
                        ' $lib.true was removed, use (true).')
                self.isin(mesg, warns)

                mesg = "WARNING: Macro badmacro line 1, column 7: E001 Unexpected token 'end of input' at line 1"
                self.len(1, [w for w in warns if w.startswith(mesg)])

                self.stormNotInPrint('noqamacro', msgs)
                self.stormNotInPrint(pkgdmon, msgs)
                self.stormNotInPrint(pkggraph, msgs)
                self.stormNotInPrint(provsecret, msgs)
                self.stormNotInPrint(provazure, msgs)
                self.stormNotInPrint('good', msgs)

                # stored Storm without a name omits it from the warning
                core.viewhooks[hook].pop('name')
                ddef = core.stormdmondefs.get(dmon01)
                ddef.pop('name')
                core.stormdmondefs.set(dmon01, ddef)

                msgs = await core.stormlist('v3.prepare --dry-run')
                warns = getWarns(msgs)
                self.isin(f'WARNING: Dmon {dmon01} {tail}', warns)
                self.isin(f'WARNING: View hook {hook} {tail}', warns)

                # warnings alone still record an ok result
                msgs = await core.stormlist('v3.prepare')
                self.stormIsInPrint('Checking stored Storm for changes Synapse 3.x requires...', msgs)

                info = await core.getV3Value('preflight', 'result')
                self.true(info['ok'])
                self.len(0, info['errors'])
                self.len(16, info['warnings'])
                self.isin(f'Macro mymacro {tail}', info['warnings'])

                # stored Storm is collected before it is linted
                lint = s_stormlint.lintAsync
                trig = core.getView(fork).triggers.get(trig00)

                async def lintAndEdit(text, **kwargs):
                    if trig.get('storm') != good:
                        await trig.set('storm', good)
                        await core.view.delTrigger(trig01)

                    return await lint(text, **kwargs)

                with patch('synapse.lib.stormlint.lintAsync', lintAndEdit):
                    msgs = await core.stormlist('v3.prepare --dry-run')

                warns = getWarns(msgs)
                self.len(16, warns)
                self.isin(f'WARNING: Trigger {trig00} (mytrig) in view {fork} {tail}', warns)
                self.isin(f'WARNING: Trigger {trig01} in view {core.view.iden} {tail}', warns)

                self.none(core.view.triggers.get(trig01))

                msgs = await core.stormlist('v3.prepare --dry-run')
                self.len(14, getWarns(msgs))

                # an item that fails to lint is reported and the rest are still linted
                async def lintOrFail(text, **kwargs):
                    if text == bad:
                        raise RecursionError('lint failed')

                    return await lint(text, **kwargs)

                with patch('synapse.lib.stormlint.lintAsync', lintOrFail):
                    with self.getLoggerStream('synapse.cortex') as stream:
                        msgs = await core.stormlist('v3.prepare --dry-run')

                stream.seek(0)
                self.isin('Error linting stored Storm for v3.prepare: Macro mymacro', stream.read())

                self.stormHasNoErr(msgs)
                self.stormIsInPrint('Your Cortex has no errors blocking Synapse 3.x.', msgs)

                warns = getWarns(msgs)
                self.len(14, warns)
                self.isin('WARNING: Macro mymacro could not be linted: lint failed', warns)
                self.isin(f'WARNING: Cron job {crons[""]} could not be linted: lint failed', warns)
                self.isin(f'WARNING: Cron job {mycron} (mycron) line 1, column 6: R001 $lib.true was removed, use (true).',
                          warns)
                self.isin(f'WARNING: Graph projection {graph} (mygraph) pivot 0 {gtail}', warns)

    async def test_cortex_must_upgrade(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                self.nn(core.cellinfo.pop('cortex:version'))

            with self.raises(s_exc.BadStorageVersion):
                async with self.getTestCore(dirn=dirn) as core:
                    pass

    async def test_cortex_stormiface(self):
        pkgdef = {
            'name': 'foobar',
            'modules': [
                {'name': 'foobar',
                 'interfaces': ['lookup'],
                 'storm': '''
                     function lookup(tokens) {
                        $looks = ()
                        for $token in $tokens { $looks.append( (inet:fqdn, $token) ) }
                        return($looks)
                     }
                    /* coverage mop up */
                    [ ou:org=* ]
                 '''
                },
                {'name': 'search0',
                 'interfaces': ['search'],
                 'storm': '''
                     function search(tokens) {
                        emit ((0), foo)
                        emit ((10), baz)
                     }
                 '''
                },
                {'name': 'search1',
                 'interfaces': ['search'],
                 'storm': '''
                     function search(tokens) {
                        emit ((1), bar)
                        emit ((11), faz)
                     }
                    /* coverage mop up */
                    [ ou:org=* ]
                 '''
                },
                {'name': 'coverage', 'storm': ''},
                {'name': 'modro', 'interfaces': ['modro'],
                 'modconf': {'a': {'b': 1}},
                 'storm': '''
                     function modget() { return($modconf.a.b) }
                     function modset() { $modconf.a.b = 2 emit ((0), woot) }
                 '''
                },
                {'name': 'boom', 'interfaces': ['boom'], 'storm': '''
                    function boom() { $lib.raise(omg, omg) return() }
                    function boomgenr() { emit ((0), woot) $lib.raise(omg, omg) }
                '''},
            ]
        }

        async with self.getTestCore() as core:

            self.none(core.modsbyiface.get('lookup'))

            mods = await core.getStormIfaces('lookup')
            self.len(0, mods)
            self.len(0, core.modsbyiface.get('lookup'))

            core.loadStormPkg(pkgdef)

            mods = await core.getStormIfaces('lookup')
            self.len(1, mods)
            self.len(1, core.modsbyiface.get('lookup'))

            todo = s_common.todo('lookup', ('vertex.link', 'woot.com'))
            vals = [r async for r in core.view.callStormIface('lookup', todo)]
            self.eq(((('inet:fqdn', 'vertex.link'), ('inet:fqdn', 'woot.com')),), vals)

            todo = s_common.todo('newp')
            vals = [r async for r in core.view.callStormIface('lookup', todo)]
            self.eq([], vals)

            vals = [r async for r in core.view.mergeStormIface('lookup', todo)]
            self.eq([], vals)

            todo = s_common.todo('search', ('hehe', 'haha'))
            vals = [r async for r in core.view.mergeStormIface('search', todo)]
            self.eq(((0, 'foo'), (1, 'bar'), (10, 'baz'), (11, 'faz')), vals)

            with self.raises(s_exc.StormRaise):
                todo = s_common.todo('boomgenr')
                [r async for r in core.view.mergeStormIface('boom', todo)]

            todo = s_common.todo('boom')
            vals = [r async for r in core.view.callStormIface('boom', todo)]
            self.eq((), vals)

            # the iface modconf is read-only and the stored modconf is unchanged
            todo = s_common.todo('modget')
            vals = [r async for r in core.view.callStormIface('modro', todo)]
            self.eq((1,), vals)

            with self.raises(s_exc.StormRuntimeError):
                todo = s_common.todo('modset')
                [r async for r in core.view.mergeStormIface('modro', todo)]

            mods = await core.getStormIfaces('modro')
            self.eq({'a': {'b': 1}}, mods[0]['modconf'])

            core._dropStormPkg(pkgdef)
            self.none(core.modsbyiface.get('lookup'))

            mods = await core.getStormIfaces('lookup')
            self.len(0, mods)
            self.len(0, core.modsbyiface.get('lookup'))

    async def test_cortex_lookup_search_dedup(self):
        pkgdef = {
            'name': 'foobar',
            'modules': [
                {'name': 'foobar',
                 'interfaces': ['search'],
                 'storm': '''
                    function getBuid(form, valu) {
                        *$form?=$valu
                        return($lib.hex.decode($node.iden()))
                    }
                    function search(tokens) {
                        $score = (0)
                        for $tok in $tokens {
                            $buid = $getBuid("inet:email", $tok)
                            if $buid { emit ($score, $buid) }
                            $buid = $getBuid("test:str", $tok)
                            if $buid { emit ($score, $buid) }
                            $score = ($score + 10)
                        }
                    }
                 '''
                 },
            ]
        }

        async with self.getTestCore() as core:

            await core.nodes('[ inet:email=foo@bar.com ]')

            nodes = await core.nodes('foo@bar.com', opts={'mode': 'lookup'})
            buid = nodes[0].buid
            self.eq(['inet:email'], [n.ndef[0] for n in nodes])

            # scrape results are not deduplicated
            nodes = await core.nodes('foo@bar.com foo@bar.com', opts={'mode': 'lookup'})
            self.eq(['inet:email', 'inet:email'], [n.ndef[0] for n in nodes])

            core.loadStormPkg(pkgdef)
            self.len(1, await core.getStormIfaces('search'))

            todo = s_common.todo('search', ('foo@bar.com',))
            vals = [r async for r in core.view.mergeStormIface('search', todo)]
            self.eq(((0, buid),), vals)

            await core.nodes('[ test:str=hello ]')

            # search iface results *are* deduplicated against themselves
            nodes = await core.nodes('hello hello', opts={'mode': 'search'})
            self.eq(['test:str'], [n.ndef[0] for n in nodes])

    async def test_cortex_lookmiss(self):
        async with self.getTestCore() as core:
            msgs = await core.stormlist('1.2.3.4 vertex.link', opts={'mode': 'lookup'})
            miss = [m for m in msgs if m[0] == 'look:miss']
            self.len(2, miss)
            self.eq(('inet:ipv4', 16909060), miss[0][1]['ndef'])
            self.eq(('inet:fqdn', 'vertex.link'), miss[1][1]['ndef'])

    async def test_cortex_axonapi(self):

        # local axon...
        async with self.getTestCore() as core:

            async with core.getLocalProxy() as proxy:

                async with await proxy.getAxonUpload() as upload:
                    await upload.write(b'asdfasdf')
                    size, sha256 = await upload.save()
                    self.eq(8, size)

                bytelist = []
                async for byts in proxy.getAxonBytes(s_common.ehex(sha256)):
                    bytelist.append(byts)
                self.eq(b'asdfasdf', b''.join(bytelist))

        # remote axon...
        async with self.getTestAxon() as axon:
            conf = {'axon': axon.getLocalUrl()}
            async with self.getTestCore(conf=conf) as core:

                async with core.getLocalProxy() as proxy:

                    async with await proxy.getAxonUpload() as upload:
                        await upload.write(b'asdfasdf')
                        size, sha256 = await upload.save()
                        self.eq(8, size)

                    bytelist = []
                    async for byts in proxy.getAxonBytes(s_common.ehex(sha256)):
                        bytelist.append(byts)
                    self.eq(b'asdfasdf', b''.join(bytelist))

    async def test_cortex_divert(self):

        async with self.getTestCore() as core:

            storm = '''
            function x(y) {
                [ ou:org=* ou:org=* +#foo]
            }

            [ inet:fqdn=vertex.link inet:fqdn=woot.com ]

            // yield and pernode
            divert $lib.true $x($node)
            '''
            nodes = await core.nodes(storm)
            self.len(4, nodes)
            self.len(4, [n for n in nodes if n.ndef[0] == 'ou:org'])

            storm = '''
            function x(y) {
                [ ou:org=* ou:org=* +#bar]
            }

            [ inet:fqdn=vertex.link inet:fqdn=woot.com ]

            // yield and pernode
            divert $lib.false $x($node)
            '''
            nodes = await core.nodes(storm)
            self.len(2, nodes)
            self.len(2, [n for n in nodes if n.ndef[0] == 'inet:fqdn'])
            self.len(4, await core.nodes('ou:org +#bar'))

            storm = '''
            function x(y) {
                [ ou:org=* ou:org=* +#baz]
            }

            [ inet:fqdn=vertex.link inet:fqdn=woot.com ]

            // yield and pernode
            divert $lib.true $x(hithere)
            '''
            nodes = await core.nodes(storm)
            self.len(4, nodes)
            self.len(4, [n for n in nodes if n.ndef[0] == 'ou:org'])
            self.len(4, await core.nodes('ou:org +#baz'))

            storm = '''
            function x(y) {
                [ ou:org=* ou:org=* +#faz]
            }

            [ inet:fqdn=vertex.link inet:fqdn=woot.com ]

            // yield and pernode
            divert $lib.false $x(hithere)
            '''
            nodes = await core.nodes(storm)
            self.len(2, nodes)
            self.len(2, [n for n in nodes if n.ndef[0] == 'inet:fqdn'])
            self.len(4, await core.nodes('ou:org +#faz'))

            # functions that don't return a generator
            storm = '''
            function x() {
                $lst = ()
                [ ou:org=* ou:org=* +#cat ]
                $lst.append($node)
                fini { return($lst) }
            }

            divert $lib.true $x()
            '''
            with self.raises(s_exc.BadArg):
                await core.nodes(storm)

            self.len(2, await core.nodes('ou:org +#cat'))

            storm = '''
            function x() {
                $lst = ()
                [ ou:org=* ou:org=* +#dog ]
                $lst.append($node)
                fini { return($lst) }
            }

            [ inet:fqdn=vertex.link inet:fqdn=woot.com ]

            divert $lib.true $x()
            '''
            with self.raises(s_exc.BadArg):
                await core.nodes(storm)

            self.len(4, await core.nodes('ou:org +#dog'))

            # functions that return a generator
            storm = '''
            function y() {
                [ ou:org=* ou:org=* +#cow ]
            }
            function x() {
                $lib.print(heythere)
                return($y())
            }

            divert $lib.true $x()
            '''
            mesgs = await core.stormlist(storm)
            self.len(1, [m for m in mesgs if (m[0] == 'print' and m[1]['mesg'] == 'heythere')])
            self.len(2, [m for m in mesgs if (m[0] == 'node' and m[1][0][0] == 'ou:org')])
            self.len(2, await core.nodes('ou:org +#cow'))

            storm = '''
            function y() {
                [ ou:org=* ou:org=* +#camel ]
            }
            function x() {
                $lib.print(heythere)
                return($y())
            }

            [ inet:fqdn=vertex.link inet:fqdn=woot.com ]

            divert $lib.false $x()
            '''
            mesgs = await core.stormlist(storm)
            self.len(3, [m for m in mesgs if (m[0] == 'print' and m[1]['mesg'] == 'heythere')])
            self.len(2, [m for m in mesgs if (m[0] == 'node' and m[1][0][0] == 'inet:fqdn')])
            self.len(4, await core.nodes('ou:org +#camel'))

            storm = 'function foo(n) {} divert $lib.true $foo($node)'
            mesgs = await core.stormlist(storm)
            self.len(0, [mesg[1] for mesg in mesgs if mesg[0] == 'err'])

            # runtsafe with 0 nodes
            orgcount = len(await core.nodes('ou:org'))
            storm = '''
            function y() {
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
            }
            divert --size 2 $lib.true $y()
            '''
            self.len(2, await core.nodes(storm))
            self.eq(orgcount + 2, len(await core.nodes('ou:org')))

            orgcount = len(await core.nodes('ou:org'))
            storm = '''
            function y() {
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
            }
            divert --size 2 $lib.false $y()
            '''
            self.len(0, await core.nodes(storm))
            self.eq(orgcount + 2, len(await core.nodes('ou:org')))

            orgcount = len(await core.nodes('ou:org'))
            storm = '''
            function y(n) {
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
            }

            [ ps:contact=* ]
            [ ps:contact=* ]
            divert --size 2 $lib.true $y($node)
            '''
            self.len(4, await core.nodes(storm))
            self.eq(orgcount + 4, len(await core.nodes('ou:org')))

            orgcount = len(await core.nodes('ou:org'))
            storm = '''
            function y(n) {
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
                [ ou:org=* ]
            }

            [ ps:contact=* ]
            [ ps:contact=* ]
            divert --size 2 $lib.false $y($node)
            '''
            self.len(2, await core.nodes(storm))
            self.eq(orgcount + 4, len(await core.nodes('ou:org')))

            # running pernode with runtsafe args
            storm = '''
                function y(nn) { yield $nn }
                [ test:str=foo test:str=bar ]
                $n=$lib.null $n=$node divert $lib.true $y($n)
            '''
            self.sorteq(['foo', 'bar'], [n.ndef[1] for n in await core.nodes(storm)])

            # empty input with non-runtsafe args
            storm = '''
            function x(y) {
                [ ou:org=* ]
            }
            divert $lib.true $x($node)
            '''
            self.len(0, await core.nodes(storm))

    async def test_cortex_limits(self):
        async with self.getTestCore(conf={'max:nodes': 10}) as core:
            self.len(1, await core.nodes('[ ou:org=* ]'))
            with self.raises(s_exc.HitLimit):
                await core.nodes('[ inet:ipv4=1.2.3.0/24 ]')

    async def test_cortex_rawpivot(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[inet:ipv4=1.2.3.4] $ipv4=$node.value() -> { [ inet:dns:a=(woot.com, $ipv4) ] }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:dns:a', ('woot.com', 0x01020304)))

    async def test_cortex_edges(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[media:news=*]')
            self.len(1, nodes)
            news = nodes[0]

            nodes = await core.nodes('[inet:ipv4=1.2.3.4]')
            self.len(1, nodes)
            ipv4 = nodes[0]

            await news.addEdge('refs', ipv4.iden())

            n1edges = await alist(news.iterEdgesN1())
            n2edges = await alist(ipv4.iterEdgesN2())

            self.eq(n1edges, (('refs', ipv4.iden()),))
            self.eq(n2edges, (('refs', news.iden()),))

            await news.delEdge('refs', ipv4.iden())

            self.len(0, await alist(news.iterEdgesN1()))
            self.len(0, await alist(ipv4.iterEdgesN2()))

            nodes = await core.nodes('media:news [ +(refs)> {inet:ipv4=1.2.3.4} ]')
            self.eq(nodes[0].ndef[0], 'media:news')

            # check all the walk from N1 syntaxes
            nodes = await core.nodes('media:news -(refs)> *')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            self.len(0, await core.nodes('media:news -(refs)> mat:spec'))

            nodes = await core.nodes('media:news -(refs)> inet:ipv4')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('media:news -(refs)> (inet:ipv4,inet:ipv6)')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('media:news -(*)> *')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('$types = (refs,hehe) media:news -($types)> *')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('$types = (*,) media:news -($types)> *')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            # check all the walk from N2 syntaxes
            nodes = await core.nodes('inet:ipv4 <(refs)- *')
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('inet:ipv4 <(*)- *')
            self.eq(nodes[0].ndef[0], 'media:news')

            # coverage for isDestForm()
            self.len(0, await core.nodes('inet:ipv4 <(*)- mat:spec'))
            self.len(0, await core.nodes('media:news -(*)> mat:spec'))
            self.len(0, await core.nodes('inet:ipv4 <(*)- (mat:spec,)'))
            self.len(0, await core.nodes('media:news -(*)> (mat:spec,)'))
            self.len(0, await core.nodes('media:news -((refs,foos))> mat:spec'))
            self.len(0, await core.nodes('inet:ipv4 <((refs,foos))- mat:spec'))

            with self.raises(s_exc.BadSyntax):
                self.len(0, await core.nodes('inet:ipv4 <(*)- $(0)'))

            with self.raises(s_exc.BadSyntax):
                self.len(0, await core.nodes('media:news -(*)> $(0)'))

            with self.raises(s_exc.NoSuchForm):
                self.len(0, await core.nodes('media:news -(*)> test:newp'))

            nodes = await core.nodes('$types = (refs,hehe) inet:ipv4 <($types)- *')
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('$types = (*,) inet:ipv4 <($types)- *')
            self.eq(nodes[0].ndef[0], 'media:news')

            # get the edge using stormtypes
            msgs = await core.stormlist('media:news for $edge in $node.edges() { $lib.print($edge) }')
            self.stormIsInPrint('refs', msgs)

            msgs = await core.stormlist('media:news for $edge in $node.edges(verb=refs) { $lib.print($edge) }')
            self.stormIsInPrint('refs', msgs)

            # remove the refs edge
            nodes = await core.nodes('media:news [ -(refs)> {inet:ipv4=1.2.3.4} ]')
            self.len(1, nodes)

            # no walking now...
            self.len(0, await core.nodes('media:news -(refs)> *'))

            # now lets add the edge using the n2 syntax
            nodes = await core.nodes('inet:ipv4 [ <(refs)+ { media:news } ]')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('media:news -(refs)> *')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('inet:ipv4 [ <(refs)- { media:news } ]')
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            # test refs+pivs in and out
            nodes = await core.nodes('media:news [ +(refs)> { inet:ipv4=1.2.3.4 } ]')
            nodes = await core.nodes('media:news [ :rss:feed=http://www.vertex.link/rss ]')
            nodes = await core.nodes('[ inet:dns:a=(woot.com, 1.2.3.4) ]')

            # we should now be able to edge walk *and* refs out
            nodes = await core.nodes('media:news --> *')
            self.len(2, nodes)
            self.eq(nodes[0].ndef[0], 'inet:url')
            self.eq(nodes[1].ndef[0], 'inet:ipv4')

            # we should now be able to edge walk *and* refs in
            nodes = await core.nodes('inet:ipv4=1.2.3.4 <-- *')
            self.eq(nodes[0].ndef[0], 'inet:dns:a')
            self.eq(nodes[1].ndef[0], 'media:news')

            msgs = await core.stormlist('for $verb in $lib.view.get().getEdgeVerbs() { $lib.print($verb) }')
            self.stormIsInPrint('refs', msgs)

            msgs = await core.stormlist('for $edge in $lib.view.get().getEdges() { $lib.print($edge) }')
            self.stormIsInPrint('refs', msgs)
            self.stormIsInPrint(ipv4.iden(), msgs)
            self.stormIsInPrint(news.iden(), msgs)

            msgs = await core.stormlist('for $edge in $lib.view.get().getEdges(verb=refs) { $lib.print($edge) }')
            self.stormIsInPrint('refs', msgs)
            self.stormIsInPrint(ipv4.iden(), msgs)
            self.stormIsInPrint(news.iden(), msgs)

            # delete an edge that doesn't exist to bounce off the layer
            await core.nodes('media:news [ -(refs)> { [ inet:ipv4=5.5.5.5 ] } ]')

            # add an edge that exists already to bounce off the layer
            await core.nodes('media:news [ +(refs)> { inet:ipv4=1.2.3.4 } ]')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('media:news -(refs)> $(10)')

            self.eq(1, await core.callStorm('''
                $list = ()
                for $edge in $lib.view.get().getEdges() { $list.append($edge) }
                return($list.size())
            '''))

            # check that auto-deleting a node's edges works
            await core.nodes('media:news | delnode')
            self.eq(0, await core.callStorm('''
                $list = ()
                for $edge in $lib.view.get().getEdges() { $list.append($edge) }
                return($list.size())
            '''))

            # Run multiple nodes through edge creation/deletion ( test coverage for perm caching )
            await core.nodes('inet:ipv4 [ <(test)+ { meta:source:name=test }]')
            self.len(2, await core.nodes('meta:source:name=test -(test)> *'))

            await core.nodes('inet:ipv4 [ <(test)-{ meta:source:name=test }]')
            self.len(0, await core.nodes('meta:source:name=test -(test)> *'))

            # Sad path - edges must be a str/list of strs
            with self.raises(s_exc.StormRuntimeError) as cm:
                q = 'inet:ipv4 $edges=$(0) -($edges)> *'
                await core.nodes(q)
            self.eq(cm.exception.get('mesg'),
                    'walk operation expected a string or list.  got: 0.')

            await core.nodes('[media:news=*]')

            nodes = await core.nodes('$n = {[it:dev:str=foo]} media:news [ +(refs)> $n ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news -(refs)> it:dev:str')
            self.len(1, nodes)

            q = '''
            function foo() {
                for $x in $lib.range(5) {
                    [ it:dev:int=$x ]
                    emit $node
                }
            }
            media:news [ +(refs)> $foo() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news -(refs)> it:dev:int')
            self.len(5, nodes)

            nodes = await core.nodes('$n = {[it:dev:str=foo]} media:news [ -(refs)> $n ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news -(refs)> it:dev:str')
            self.len(0, nodes)

            q = '''
            function foo() {
                for $x in $lib.range(5) {
                    [ it:dev:int=$x ]
                    emit $node
                }
            }
            media:news [ -(refs)> $foo() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news -(refs)> it:dev:int')
            self.len(0, nodes)

            nodes = await core.nodes('$n = {[it:dev:str=foo]} media:news [ <(refs)+ $n ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news <(refs)- it:dev:str')
            self.len(1, nodes)

            q = '''
            function foo() {
                for $x in $lib.range(5) {
                    [ it:dev:int=$x ]
                    emit $node
                }
            }
            media:news [ <(refs)+ $foo() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news <(refs)- it:dev:int')
            self.len(5, nodes)

            nodes = await core.nodes('$n = {[it:dev:str=foo]} media:news [ <(refs)- $n ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news <(refs)- it:dev:str')
            self.len(0, nodes)

            q = '''
            function foo() {
                for $x in $lib.range(5) {
                    [ it:dev:int=$x ]
                    emit $node
                }
            }
            media:news [ <(refs)- $foo() ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'media:news')

            nodes = await core.nodes('media:news <(refs)- it:dev:int')
            self.len(0, nodes)

            await core.nodes('[media:news=*]')

            nodes = await core.nodes('$n = {[it:dev:str=foo]} $edge=refs media:news [ +($edge)> $n ]')
            self.len(2, nodes)

            nodes = await core.nodes('media:news -(refs)> it:dev:str')
            self.len(2, nodes)

            nodes = await core.nodes('$n = {[it:dev:str=foo]} $edge=refs media:news [ -($edge)> $n ]')
            self.len(2, nodes)

            nodes = await core.nodes('media:news -(refs)> it:dev:str')
            self.len(0, nodes)

    async def test_cortex_callstorm(self):

        async with self.getTestCore(conf={'auth:passwd': 'root'}) as core:

            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            self.eq('asdf', await core.callStorm('return (asdf)'))
            async with core.getLocalProxy() as proxy:
                self.eq('qwer', await proxy.callStorm('return (qwer)'))

                q = '$x=($lib.undef, 1, 2, $lib.queue.gen(beep)) return($x)'
                retn = await proxy.callStorm(q)
                self.eq(('1', '2'), retn)

                with self.raises(s_exc.StormRuntimeError):
                    q = '$foo=() $bar=$foo.index(10) return ( $bar )'
                    await proxy.callStorm(q)

                with self.raises(s_exc.SynErr) as cm:
                    q = 'return ( $lib.exit() )'
                    await proxy.callStorm(q)
                self.eq(cm.exception.get('errx'), 'StormExit')

                with self.raises(s_exc.StormRaise) as cm:
                    await proxy.callStorm('$lib.raise(Foo, bar, hehe=haha, key=(1))')

                self.eq(cm.exception.get('errname'), 'Foo')
                self.eq(cm.exception.get('mesg'), 'bar')
                self.eq(cm.exception.get('hehe'), 'haha')
                self.eq(cm.exception.get('key'), 1)

                # We convert StormLoopCtrl and StormGenrCtrl into StormRuntimeError
                opts = {'vars': {'i': 2}}
                q = 'if ($i = 2) { break }'
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.callStorm(q, opts=opts)
                self.eq(cm.exception.get('mesg'),
                        'Loop control statement "break" used outside of a loop.')

                q = 'if ($i = 2) { continue }'
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.callStorm(q, opts=opts)
                self.eq(cm.exception.get('mesg'),
                        'Loop control statement "continue" used outside of a loop.')

                q = 'if ($i = 2) { stop }'
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.callStorm(q, opts=opts)
                self.eq(cm.exception.get('mesg'),
                        'Generator control statement "stop" used outside of a generator function.')

            with self.getLoggerStream('synapse.lib.view') as stream:
                async with core.getLocalProxy() as proxy:

                    # async cancellation test
                    coro = proxy.callStorm('$lib.time.sleep(3) return ( $lib.true )')
                    try:
                        await asyncio.wait_for(coro, timeout=0.1)
                    except asyncio.TimeoutError:
                        logger.exception('Woohoo!')

                await stream.expect('callStorm cancelled', timeout=6)

            host, port = await core.addHttpsPort(0, host='127.0.0.1')

            async with self.getHttpSess(port=port, auth=('visi', 'secret')) as sess:
                body = {'query': 'return(asdf)', 'opts': {'user': core.auth.rootuser.iden}}
                async with sess.get(f'https://localhost:{port}/api/v1/storm/call', json=body) as resp:
                    self.eq(resp.status, http.HTTPStatus.FORBIDDEN)

            async with self.getHttpSess(port=port) as sess:
                resp = await sess.post(f'https://localhost:{port}/api/v1/storm/call')
                self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)

            async with self.getHttpSess() as sess:
                async with sess.post(f'https://localhost:{port}/api/v1/login',
                                     json={'user': 'root', 'passwd': 'root'}) as resp:
                    retn = await resp.json()
                    self.eq('ok', retn.get('status'))
                    self.eq('root', retn['result']['name'])

                body = {'query': 'return (asdf)'}
                async with sess.get(f'https://localhost:{port}/api/v1/storm/call', json=body) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    retn = await resp.json()
                    self.eq('ok', retn.get('status'))
                    self.eq('asdf', retn['result'])

                body = {'query': '$foo=() $bar=$foo.index(10) return ( $bar )'}
                async with sess.get(f'https://localhost:{port}/api/v1/storm/call', json=body) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    retn = await resp.json()
                    self.eq('err', retn.get('status'))
                    self.eq('StormRuntimeError', retn.get('code'))
                    self.eq('list index out of range', retn.get('mesg'))

                body = {'query': 'return ( $lib.exit() )'}
                async with sess.post(f'https://localhost:{port}/api/v1/storm/call', json=body) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    retn = await resp.json()
                    self.eq('err', retn.get('status'))
                    self.eq('StormExit', retn.get('code'))
                    self.eq('StormExit: ', retn.get('mesg'))

                # No body
                async with sess.get(f'https://localhost:{port}/api/v1/storm/call') as resp:
                    retn = await resp.json()
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    self.eq('err', retn.get('status'))
                    self.eq('SchemaViolation', retn.get('code'))

    async def test_cortex_storm_dmon_log(self):

        async with self.getTestCore() as core:

            with self.getLoggerStream('synapse.storm.log') as stream:
                iden = await core.callStorm('''
                    $que = $lib.queue.add(foo)

                    $ddef = $lib.dmon.add(${
                        $lib.print(hi)
                        $lib.warn(omg)
                        $s = `Running {$auto.type} {$auto.iden}`
                        $lib.log.info($s, ({"iden": $auto.iden}))
                        $que = $lib.queue.get(foo)
                        $que.put(done)
                    })

                    $que.get()
                    return($ddef.iden)
                ''')
                await stream.expect('Running dmon', timeout=6)

            mesg = stream.jsonlines()[0]
            self.eq(mesg.get('message'), f'Running dmon {iden}')
            self.eq(mesg['params'].get('iden'), iden)

            opts = {'vars': {'iden': iden}}
            logs = await core.callStorm('return($lib.dmon.log($iden))', opts=opts)
            self.eq(logs[0][1][0], 'print')
            self.eq(logs[0][1][1]['mesg'], 'hi')
            self.eq(logs[1][1][0], 'warn')
            self.eq(logs[1][1][1]['mesg'], 'omg')

            async with core.getLocalProxy() as prox:
                logs = await prox.getStormDmonLog(iden)
                self.eq(logs[0][1][0], 'print')
                self.eq(logs[0][1][1]['mesg'], 'hi')
                self.eq(logs[1][1][0], 'warn')
                self.eq(logs[1][1][1]['mesg'], 'omg')

                self.len(0, await prox.getStormDmonLog('newp'))

    async def test_storm_impersonate_and_sudo(self):

        async with self.getTestCore() as core:

            self.eq(core._userFromOpts(None), core.auth.rootuser)
            self.eq(core._userFromOpts({'user': None}), core.auth.rootuser)

            with self.raises(s_exc.NoSuchUser):
                opts = {'user': 'newp'}
                await core.nodes('[ inet:ipv4=1.2.3.4 ]', opts=opts)

            visi = await core.auth.addUser('visi')
            async with core.getLocalProxy(user='visi') as proxy:

                opts = {'user': core.auth.rootuser.iden}
                with self.raises(s_exc.AuthDeny):
                    await proxy.callStorm('[ inet:ipv4=1.2.3.4 ]', opts=opts)

                await visi.addRule((True, ('impersonate',)))

                opts = {'user': core.auth.rootuser.iden}
                self.eq(1, await proxy.count('[ inet:ipv4=1.2.3.4 ]', opts=opts))

                with self.raises(s_exc.AuthDeny):
                    await proxy.callStorm('return({[ it:dev:str=woot ]})')

                with self.raises(s_exc.AuthDeny):
                    await core.callStorm('return((null))', opts={'user': visi.iden, 'sudo': True})

                await visi.addRule((True, ('storm', 'sudo')))

                opts = {'sudo': True}
                self.nn(await proxy.callStorm('return({[ it:dev:str=woot ]})', opts=opts))

    async def test_nodes(self):

        async with self.getTestCore() as core:
            await core.fini()
            with self.raises(s_exc.IsFini):
                await core.nodes('[ inet:ipv4=1.2.3.4 ]')

    async def test_cortex_prop_deref(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:int=10 test:str=woot ]')
            text = '''
                for $prop in (test:int, test:str) {
                    *$prop
                }
            '''
            self.len(2, await core.nodes(text))

            text = '''
                syn:prop=test:int $prop=$node.value() *$prop=10 -syn:prop
            '''
            nodes = await core.nodes(text)
            self.eq(nodes[0].ndef, ('test:int', 10))

            guid = 'da299a896ff52ab0e605341ab910dad5'

            opts = {'vars': {'guid': guid}}
            self.len(2, await core.nodes('[ inet:dns:a=(vertex.link, 1.2.3.4) (inet:iface=$guid :ipv4=1.2.3.4) ]',
                                         opts=opts))

            text = '''
                syn:form syn:prop:ro=1 syn:prop:ro=0

                $prop = $node.value()

                *$prop?=1.2.3.4

                -syn:form
                -syn:prop
            '''
            nodes = await core.nodes(text)
            self.len(3, nodes)

            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))
            self.eq(nodes[1].ndef, ('inet:dns:a', ('vertex.link', 0x01020304)))
            self.eq(nodes[2].ndef, ('inet:iface', guid))

    async def test_cortex_tagprop(self):

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:

                await core.addTagProp('user', ('str', {}), {})
                await core.addTagProp('score', ('int', {'min': 0, 'max': 110}), {'doc': 'hi there'})
                await core.addTagProp('at', ('geo:latlong', {}), {'doc':
                                                                  'Where the node was when the tag was applied.'})

                # Lifting by a tagprop works before any writes happened
                self.len(0, await core.nodes('#foo.bar:score'))
                self.len(0, await core.nodes('#foo.bar:score=20'))

                await core.nodes('[ test:int=10 +#foo.bar:score=20 ]')
                await core.nodes('[ test:str=lulz +#blah:user=visi ]')
                await core.nodes('[ test:str=wow +#hehe:at=(10, 20) ]')

                # test all the syntax cases...
                self.len(1, await core.nodes('#foo.bar'))
                self.len(1, await core.nodes('#foo.bar:score'))
                self.len(1, await core.nodes('#foo.bar:score=20'))
                self.len(1, await core.nodes('#foo.bar:score<=30'))
                self.len(1, await core.nodes('#foo.bar:score>=10'))
                self.len(1, await core.nodes('#foo.bar:score*range=(10, 30)'))
                self.len(1, await core.nodes('$tag=foo.bar $prop=score #$tag:$prop'))
                self.len(1, await core.nodes('$tag=foo.bar $prop=score #$tag:$prop=20'))

                self.len(1, await core.nodes('#blah:user^=vi'))
                self.len(1, await core.nodes('#blah:user~=si'))

                self.len(1, await core.nodes('test:int#foo.bar:score'))
                self.len(1, await core.nodes('test:int#foo.bar:score=20'))
                self.len(1, await core.nodes('$form=test:int $tag=foo.bar *$form#$tag'))
                self.len(1, await core.nodes('$form=test:int $tag=foo.bar $prop=score *$form#$tag:$prop'))

                self.len(1, await core.nodes('test:int +#foo.bar'))
                self.len(1, await core.nodes('test:int +#foo.bar:score'))
                self.len(1, await core.nodes('test:int +#foo.bar:score=20'))
                self.len(1, await core.nodes('test:int +#foo.bar:score<=30'))
                self.len(1, await core.nodes('test:int +#foo.bar:score>=10'))
                self.len(1, await core.nodes('test:int +#foo.bar:score*range=(10, 30)'))
                self.len(1, await core.nodes('test:int +#*:score'))
                self.len(1, await core.nodes('test:int +#foo.*:score'))
                self.len(1, await core.nodes('$tag=* test:int +#*:score'))
                self.len(1, await core.nodes('$tag=foo.* test:int +#foo.*:score'))

                self.len(0, await core.nodes('test:int -#foo.bar'))
                self.len(0, await core.nodes('test:int -#foo.bar:score'))
                self.len(0, await core.nodes('test:int -#foo.bar:score=20'))
                self.len(0, await core.nodes('test:int -#foo.bar:score<=30'))
                self.len(0, await core.nodes('test:int -#foo.bar:score>=10'))
                self.len(0, await core.nodes('test:int -#foo.bar:score*range=(10, 30)'))

                self.len(1, await core.nodes('test:str +#hehe:at*near=((10, 20), 1km)'))

                # test use as a value...
                q = 'test:int $valu=#foo.bar:score [ +#foo.bar:score = $($valu + 20) ] +#foo.bar:score=40'
                self.len(1, await core.nodes(q))

                with self.raises(s_exc.BadTypeValu):
                    self.len(1, await core.nodes('test:int=10 [ +#foo.bar:score=asdf ]'))

                self.len(1, await core.nodes('test:int=10 [ +#foo.bar:score?=asdf ] +#foo.bar:score=40'))

                # test the "set existing" cases for lift indexes
                self.len(1, await core.nodes('test:int=10 [ +#foo.bar:score=100 ]'))
                self.len(1, await core.nodes('#foo.bar'))
                self.len(1, await core.nodes('#foo.bar:score'))
                self.len(1, await core.nodes('#foo.bar:score=100'))
                self.len(1, await core.nodes('#foo.bar:score<=110'))
                self.len(1, await core.nodes('#foo.bar:score>=90'))
                self.len(1, await core.nodes('#foo.bar:score*range=(90, 110)'))

                # remove the tag
                await core.nodes('test:int=10 [ -#foo.bar ]')
                self.len(0, await core.nodes('#foo.bar:score'))
                self.len(0, await core.nodes('#foo.bar:score=100'))
                self.len(1, await core.nodes('test:int=10 -#foo.bar:score'))

                # remove just the tagprop
                await core.nodes('test:int=10 [ +#foo.bar:score=100 ]')
                await core.nodes('test:int=10 [ -#foo.bar:score ]')
                self.len(0, await core.nodes('#foo.bar:score'))
                self.len(0, await core.nodes('#foo.bar:score=100'))
                self.len(1, await core.nodes('test:int=10 -#foo.bar:score'))

                # remove a higher-level tag
                await core.nodes('test:int=10 [ +#foo.bar:score=100 ]')
                nodes = await core.nodes('test:int=10 [ -#foo ]')
                self.len(0, nodes[0].tagprops)
                self.len(0, await core.nodes('#foo'))
                self.len(0, await core.nodes('#foo.bar:score'))
                self.len(0, await core.nodes('#foo.bar:score=100'))
                self.len(1, await core.nodes('test:int=10 -#foo.bar:score'))

                # test for adding two tags with the same prop to the same node
                nodes = await core.nodes('[ test:int=10 +#foo:score=20 +#bar:score=20 ]')
                self.len(1, nodes)
                self.eq(20, nodes[0].getTagProp('foo', 'score'))
                self.eq(20, nodes[0].getTagProp('bar', 'score'))

                #    remove one of the tag props and everything still works
                nodes = await core.nodes('[ test:int=10 -#bar:score ]')
                self.len(1, nodes)
                self.eq(20, nodes[0].getTagProp('foo', 'score'))
                self.false(nodes[0].hasTagProp('bar', 'score'))

                await core.nodes('[ test:int=10 -#foo:score ]')

                #    same, except for _changing_ the tagprop instead of removing
                await core.nodes('test:int=10 [ +#foo:score=20 +#bar:score=20 ]')
                nodes = await core.nodes('test:int=10 [ +#bar:score=30 ]')
                self.len(1, nodes)
                self.eq(20, nodes[0].getTagProp('foo', 'score'))
                self.eq(30, nodes[0].getTagProp('bar', 'score'))

                await core.nodes('test:int=10 [ -#foo -#bar ]')

                nodes = await core.nodes('$tag=foo $prop=score $valu=5 test:int=10 [ +#$tag:$prop=$valu ]')
                self.eq(5, nodes[0].getTagProp('foo', 'score'))

                q = '''
                    $list=(["foo", "score", 20])
                    [ test:int=10 +#$list.index(0):$list.index(1)=$list.index(2) ]
                '''
                nodes = await core.nodes(q)
                self.eq(20, nodes[0].getTagProp('foo', 'score'))

                nodes = await core.nodes('$tag=foo $prop=score test:int=10 [ -#$tag:$prop ]')
                self.false(nodes[0].hasTagProp('foo', 'score'))

                with self.raises(s_exc.NoSuchCmpr):
                    await core.nodes('test:int=10 +#foo.bar:score*newp=66')

                modl = await core.getModelDict()
                self.nn(modl['tagprops'].get('score'))

                with self.raises(s_exc.DupPropName):
                    await core.addTagProp('score', ('int', {}), {})

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes('test:int=10 [ +#bar:score=200 ]')

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes('test:int=10 [ +#bar:score=-200 ]')

                await core.delTagProp('score')

                with self.raises(s_exc.NoSuchTagProp):
                    await core.delTagProp('score')

                modl = await core.getModelDict()
                self.none(modl['tagprops'].get('score'))

                with self.raises(s_exc.NoSuchTagProp):
                    await core.nodes('#foo.bar:score')

                with self.raises(s_exc.NoSuchTagProp):
                    await core.nodes('test:int=10 [ +#foo.bar:score=66 ]')

                with self.raises(s_exc.NoSuchTagProp):
                    await core.nodes('test:int=10 +#foo.bar:score=66')

                with self.raises(s_exc.NoSuchType):
                    await core.addTagProp('derp', ('derp', {}), {})

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes("$tag=(foo, bar) test:int#$tag:prop")

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes("$tag=(foo, bar) test:int +#$tag:prop")

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes("$tag=(foo, bar) test:int +#$tag:prop=5")

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes("test:int $tag=(foo, bar) $lib.print(#$tag:prop)")

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes("test:int $tag=(foo, bar) [ +#$tag:prop=foo ]")

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes("test:int $tag=(foo, bar) [ -#$tag:prop ]")

            # Ensure that the tagprops persist
            async with self.getTestCore(dirn=dirn) as core:
                # Ensure we can still work with a tagprop, after restart, that was
                # defined with a type that came from a CoreModule model definition.
                self.len(1, await core.nodes('test:str +#hehe:at*near=((10, 20), 1km)'))

    async def test_cortex_prop_pivot(self):

        async with self.getTestReadWriteCores() as (core, wcore):
            self.len(1, await wcore.nodes('[inet:dns:a=(woot.com, 1.2.3.4)]'))

            nodes = await core.nodes('inet:dns:a :ipv4 -> *')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            self.len(1, await core.nodes('inet:dns:a :ipv4 -> *'))

    async def test_cortex_of_the_future(self):
        '''
        test "future/ongoing" time stamp.
        '''
        async with self.getTestReadWriteCores() as (core, wcore):

            nodes = await wcore.nodes('[test:str=foo +#lol=(2015,?)]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq((1420070400000, 0x7fffffffffffffff), node.getTag('lol'))

            self.len(0, await core.nodes('test:str=foo +#lol@=2014'))
            self.len(1, await core.nodes('test:str=foo +#lol@=2016'))

    async def test_cortex_noderefs(self):

        async with self.getTestCore() as core:

            sorc = s_common.guid()
            nodes = await core.nodes('[inet:dns:a=(woot.com, 1.2.3.4)]')
            self.len(1, nodes)
            node = nodes[0]

            refs = dict(node.getNodeRefs())
            self.eq(refs.get('fqdn'), ('inet:fqdn', 'woot.com'))
            self.eq(refs.get('ipv4'), ('inet:ipv4', 0x01020304))

            self.len(1, await core.nodes('[test:str=testndef :somestr=$somestr :bar=$valu]',
                                         opts={'vars': {'somestr': sorc, 'valu': node.ndef}}))

            # test un-populated properties
            nodes = await core.nodes('[ps:contact="*"]')
            self.len(1, nodes)
            node = nodes[0]
            self.len(0, node.getNodeRefs())
            # test ndef field
            nodes = await core.nodes('[geo:nloc=((inet:fqdn, woot.com), "34.1,-118.3", now)]')
            self.len(1, nodes)
            node = nodes[0]
            refs = dict(node.getNodeRefs())
            refs.get('ndef', ('inet:fqdn', 'woot.com'))
            # Test empty ndef
            nodes = await core.nodes('[test:str=woot]')
            self.len(1, nodes)
            node = nodes[0]
            refs = dict(node.getNodeRefs())
            self.none(refs.get('bar'))
            # test un-populated array prop
            nodes = await core.nodes('[test:arrayprop="*"]')
            self.len(1, nodes)
            node = nodes[0]
            refs = node.getNodeRefs()
            self.len(0, [r for r in refs if r[0] == 'ints'])
            # test array prop
            await node.set('ints', (1, 2, 3))
            refs = node.getNodeRefs()
            ints = sorted([r[1] for r in refs if r[0] == 'ints'])
            self.eq(ints, (('test:int', 1), ('test:int', 2), ('test:int', 3)))

            opts = {'vars': {'sorc': sorc}}
            nodes = await core.nodes('test:str:somestr=$sorc -> *', opts=opts)

            self.len(2, nodes)
            self.isin('inet:dns:a', {n.ndef[0] for n in nodes})

            opts = {'vars': {'sorc': sorc}}
            nodes = await core.nodes('test:str:somestr=$sorc :bar -> *', opts=opts)

            self.len(1, nodes)
            self.eq('inet:dns:a', nodes[0].ndef[0])

    async def test_cortex_lift_regex(self):

        async with self.getTestCore() as core:
            core.model.addUnivProp('favcolor', ('str', {}), {})
            self.len(1, await core.nodes('[(test:str=hezipha .favcolor=red)]'))
            self.len(1, await core.nodes('[test:compcomp=((20, lulzlulz),(40, lulz))]'))

            self.len(0, await core.nodes('test:comp:haha~="^zerg"'))
            self.len(1, await core.nodes('test:comp:haha~="^lulz$"'))
            self.len(1, await core.nodes('test:compcomp~="^lulz"'))
            self.len(0, await core.nodes('test:compcomp~="^newp"'))
            self.len(1, await core.nodes('test:str~="zip"'))
            self.len(1, await core.nodes('.favcolor~="^r"'))

    async def test_cortex_lift_reverse(self):

        async with self.getTestCore() as core:

            async def nodeVals(query, prop=None, tag=None):
                nodes = await core.nodes(query)
                if prop:
                    return [node.props.get(prop) for node in nodes]
                if tag:
                    return [node.tags.get(tag) for node in nodes]
                return [node.ndef[1] for node in nodes]

            async def buidRevEq(query):
                set1 = await nodeVals(query)
                set2 = await nodeVals(f'reverse({query})')
                set1.reverse()
                self.len(5, set1)
                self.len(5, set2)
                self.eq(set1, set2)

            await core.nodes('for $x in $lib.range(5) {[ test:int=$x ]}')

            self.eq([0, 1, 2, 3, 4], await nodeVals('test:int'))
            self.eq([4, 3, 2, 1, 0], await nodeVals('reverse(test:int)'))

            self.eq([0, 1, 2, 3], await nodeVals('test:int<=3'))
            self.eq([3, 2, 1, 0], await nodeVals('reverse(test:int<=3)'))

            self.eq([0, 1, 2], await nodeVals('test:int<3'))
            self.eq([2, 1, 0], await nodeVals('reverse(test:int<3)'))

            self.eq([2, 3, 4], await nodeVals('test:int>=2'))
            self.eq([4, 3, 2], await nodeVals('reverse(test:int>=2)'))

            self.eq([3, 4], await nodeVals('test:int>2'))
            self.eq([4, 3], await nodeVals('reverse(test:int>2)'))

            self.eq([1, 2, 3], await nodeVals('test:int*range=(1, 3)'))
            self.eq([3, 2, 1], await nodeVals('reverse(test:int*range=(1, 3))'))

            await core.nodes('for $x in $lib.range(5) {[ file:bytes=* :size=5 ]}')
            await buidRevEq('file:bytes:size=5')

            await core.nodes('for $x in $lib.range(3) {[ test:str=`foo{$x}` test:str=`bar{$x}` ]}')

            self.eq(['foo0', 'foo1', 'foo2'], await nodeVals('test:str~=foo'))
            self.eq(['foo2', 'foo1', 'foo0'], await nodeVals('reverse(test:str~=foo)'))

            await core.nodes('for $x in $lib.range(5) {[ risk:vuln=($x,) :name=eq :desc=`v{$x}` ]}')
            await buidRevEq('risk:vuln:name=eq')

            self.eq(['v2', 'v3', 'v4'], await nodeVals('risk:vuln:desc*range=(v2, v4)', prop='desc'))
            self.eq(['v4', 'v3', 'v2'], await nodeVals('reverse(risk:vuln:desc*range=(v2, v4))', prop='desc'))

            self.eq(['v0', 'v1', 'v2', 'v3', 'v4'], await nodeVals('risk:vuln:desc^=v', prop='desc'))
            self.eq(['v4', 'v3', 'v2', 'v1', 'v0'], await nodeVals('reverse(risk:vuln:desc^=v)', prop='desc'))

            await core.nodes('for $x in $lib.range(5) {[ inet:ipv4=$x :loc=`foo.bar` ]}')
            await buidRevEq('inet:ipv4:loc=foo.bar')

            await core.nodes('for $x in $lib.range(3) {[ inet:ipv4=$x :loc=`loc.{$x}` ]}')

            self.eq(['loc.0', 'loc.1', 'loc.2'], await nodeVals('inet:ipv4:loc^=loc', prop='loc'))
            self.eq(['loc.2', 'loc.1', 'loc.0'], await nodeVals('reverse(inet:ipv4:loc^=loc)', prop='loc'))

            await core.nodes('for $x in $lib.range(5) {[ inet:fqdn=`f{$x}.lk` ]}')

            self.eq(['f0.lk', 'f1.lk', 'f2.lk', 'f3.lk', 'f4.lk'], await nodeVals('inet:fqdn=*.lk'))
            self.eq(['f4.lk', 'f3.lk', 'f2.lk', 'f1.lk', 'f0.lk'], await nodeVals('reverse(inet:fqdn=*.lk)'))

            await core.nodes('for $x in $lib.range(5) {[ inet:ipv6=$x ]}')

            self.eq(['::', '::1', '::2', '::3', '::4'], await nodeVals('inet:ipv6'))
            self.eq(['::4', '::3', '::2', '::1', '::'], await nodeVals('reverse(inet:ipv6)'))

            self.eq(['::', '::1', '::2', '::3'], await nodeVals('inet:ipv6<=(3)'))
            self.eq(['::3', '::2', '::1', '::'], await nodeVals('reverse(inet:ipv6<=(3))'))

            self.eq(['::', '::1', '::2'], await nodeVals('inet:ipv6<(3)'))
            self.eq(['::2', '::1', '::'], await nodeVals('reverse(inet:ipv6<(3))'))

            self.eq(['::2', '::3', '::4'], await nodeVals('inet:ipv6>=(2)'))
            self.eq(['::4', '::3', '::2'], await nodeVals('reverse(inet:ipv6>=(2))'))

            self.eq(['::3', '::4'], await nodeVals('inet:ipv6>(2)'))
            self.eq(['::4', '::3'], await nodeVals('reverse(inet:ipv6>(2))'))

            self.eq(['::1', '::2', '::3'], await nodeVals('inet:ipv6*range=((1), (3))'))
            self.eq(['::3', '::2', '::1'], await nodeVals('reverse(inet:ipv6*range=((1), (3)))'))

            await core.nodes('for $x in $lib.range(5) {[ inet:server=`[::5]:{$x}` ]}')
            await buidRevEq('inet:server:ipv6="::5"')

            await core.nodes('for $x in $lib.range(5) {[ test:hugenum=$x ]}')

            self.eq(['0', '1', '2', '3', '4'], await nodeVals('test:hugenum'))
            self.eq(['4', '3', '2', '1', '0'], await nodeVals('reverse(test:hugenum)'))

            self.eq(['0', '1', '2', '3'], await nodeVals('test:hugenum<=3'))
            self.eq(['3', '2', '1', '0'], await nodeVals('reverse(test:hugenum<=3)'))

            self.eq(['0', '1', '2'], await nodeVals('test:hugenum<3'))
            self.eq(['2', '1', '0'], await nodeVals('reverse(test:hugenum<3)'))

            self.eq(['2', '3', '4'], await nodeVals('test:hugenum>=2'))
            self.eq(['4', '3', '2'], await nodeVals('reverse(test:hugenum>=2)'))

            self.eq(['3', '4'], await nodeVals('test:hugenum>2'))
            self.eq(['4', '3'], await nodeVals('reverse(test:hugenum>2)'))

            self.eq(['1', '2', '3'], await nodeVals('test:hugenum*range=(1, 3)'))
            self.eq(['3', '2', '1'], await nodeVals('reverse(test:hugenum*range=(1, 3))'))

            await core.nodes('for $x in $lib.range(5) {[ econ:purchase=* :price=5 ]}')
            await buidRevEq('econ:purchase:price=5')

            await core.nodes('for $x in $lib.range(5) {[ test:float=($x - 2) ]}')

            self.eq([0.0, 1.0, 2.0, -1.0, -2.0], await nodeVals('test:float'))
            self.eq([-2.0, -1.0, 2.0, 1.0, 0.0], await nodeVals('reverse(test:float)'))

            self.eq([-2.0, -1.0, 0.0, 1.0], await nodeVals('test:float<=1'))
            self.eq([1.0, 0.0, -1.0, -2.0], await nodeVals('reverse(test:float<=1)'))

            self.eq([-2.0, -1.0, 0.0], await nodeVals('test:float<1'))
            self.eq([0.0, -1.0, -2.0], await nodeVals('reverse(test:float<1)'))

            self.eq([-1.0, 0.0, 1.0, 2.0], await nodeVals('test:float>=-1'))
            self.eq([2.0, 1.0, 0.0, -1.0], await nodeVals('reverse(test:float>=-1)'))

            self.eq([0.0, 1.0, 2.0], await nodeVals('test:float>=0'))
            self.eq([2.0, 1.0, 0.0], await nodeVals('reverse(test:float>=0)'))

            self.eq([0.0, 1.0, 2.0], await nodeVals('test:float>-1'))
            self.eq([2.0, 1.0, 0.0], await nodeVals('reverse(test:float>-1)'))

            self.eq([-1.0, 0.0, 1.0], await nodeVals('test:float*range=(-1, 1)'))
            self.eq([1.0, 0.0, -1.0], await nodeVals('reverse(test:float*range=(-1, 1))'))

            self.eq([0.0, 1.0], await nodeVals('test:float*range=(0, 1)'))
            self.eq([1.0, 0.0], await nodeVals('reverse(test:float*range=(0, 1))'))

            self.eq([-2.0, -1.0], await nodeVals('test:float*range=(-2, -1)'))
            self.eq([-1.0, -2.0], await nodeVals('reverse(test:float*range=(-2, -1))'))

            await core.nodes('for $x in $lib.range(5) {[ risk:vuln=* :cvss:v3_0:score=1.0 ]}')
            await buidRevEq('risk:vuln:cvss:v3_0:score=1.0')

            await core.nodes(f'for $x in $lib.range(5) {{[ risk:vuln=* :reporter={"a" * 32} ]}}')
            await buidRevEq(f'risk:vuln:reporter={"a" * 32}')

            pref = 'a' * 31
            await core.nodes(f'for $x in $lib.range(3) {{[ test:guid=`{pref}{{$x}}` ]}}')

            self.eq([f'{pref}0', f'{pref}1', f'{pref}2'], await nodeVals(f'test:guid^={pref[:-1]}'))
            self.eq([f'{pref}2', f'{pref}1', f'{pref}0'], await nodeVals(f'reverse(test:guid^={pref[:-1]})'))

            await core.nodes('for $x in $lib.range(5) {[ ou:org=* :founded=`202{$x}` ]}')

            self.eq((1609459200000, 1640995200000),
                    await nodeVals('ou:org:founded@=(2021, 2023)', prop='founded'))
            self.eq((1640995200000, 1609459200000),
                    await nodeVals('reverse(ou:org:founded@=(2021, 2023))', prop='founded'))

            await core.nodes('for $x in $lib.range(5) {[ test:str=$x .seen=`202{$x}` ]}')

            i2021 = (1609459200000, 1609459200001)
            i2022 = (1640995200000, 1640995200001)
            self.eq([i2021, i2022], await nodeVals('test:str.seen@=(2021, 2023)', prop='.seen'))
            self.eq([i2022, i2021], await nodeVals('reverse(test:str.seen@=(2021, 2023))', prop='.seen'))

            await core.nodes('for $x in $lib.range(5) {[ test:int=$x .seen=(2025, 2026) ]}')
            await buidRevEq('test:int.seen=(2025, 2026)')

            await core.nodes('for $x in $lib.range(5) {[ inet:flow=($x,) :raw=(["foo"]) ]}')
            await buidRevEq('inet:flow:raw=(["foo"])')

            await core.nodes('for $x in $lib.range(5) {[ inet:flow=* :raw=`bar{$x}` ]}')
            await buidRevEq('inet:flow:raw~=bar')

            await core.nodes('for $x in $lib.range(5) {[ geo:telem=* :latlong=(90, 90) ]}')
            await buidRevEq('geo:telem:latlong=(90, 90)')

            await core.nodes('for $x in $lib.range(5) {[ geo:telem=* :latlong=($x, $x) ]}')

            self.eq([(0.0, 0.0), (1.0, 1.0), (2.0, 2.0)],
                    await nodeVals('geo:telem:latlong*near=((0, 0), 400km)', prop='latlong'))
            self.eq([(2.0, 2.0), (1.0, 1.0), (0.0, 0.0)],
                    await nodeVals('reverse(geo:telem:latlong*near=((0, 0), 400km))', prop='latlong'))

            await core.nodes('[ inet:dns:a=(foo.com, 0.0.0.0) inet:dns:a=(bar.com, 0.0.0.0) ]')

            self.eq([0, ('foo.com', 0), ('bar.com', 0)], await nodeVals('inet:ipv4*type=0.0.0.0'))
            self.eq([('bar.com', 0), ('foo.com', 0), 0], await nodeVals('reverse(inet:ipv4*type=0.0.0.0)'))

            await core.nodes('for $x in $lib.range(5) {[ test:int=$x +#foo=2021 ]}')
            await buidRevEq('test:int#foo')
            await buidRevEq('test:int#foo=2021')

            await core.addTagProp('test', ('int', {}), {})
            await core.nodes('for $x in $lib.range(5) {[ test:int=$x +#foo:test=10 ]}')
            await buidRevEq('#foo:test')
            await buidRevEq('test:int#foo:test=10')

    async def test_indxchop(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[test:str=$valu]', opts={'vars': {'valu': 'a' * 258}}))
            self.len(1, await core.nodes('test:str^=aa'))

    async def test_tags(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            self.len(1, await wcore.nodes('[(test:str=newp)]'))

            nodes = await wcore.nodes('[(test:str=one +#foo.bar=(2016, 2017))]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq((1451606400000, 1483228800000), node.getTag('foo.bar', ('2016', '2017')))

            nodes = await wcore.nodes('[(test:comp=(10, hehe) +#foo.bar)]')
            self.len(1, nodes)

            self.len(1, await core.nodes('syn:tag=foo'))
            self.len(1, await core.nodes('syn:tag=foo.bar'))

            nodes = await core.nodes('test:str=one')
            self.len(1, nodes)
            node = nodes[0]
            self.true(node.hasTag('foo'))
            self.true(node.hasTag('foo.bar'))

            self.len(2, await core.nodes('#foo.bar'))
            self.len(1, await core.nodes('test:str#foo.bar'))

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('test:newp#foo.bar')

            # delete a tag and it persists
            nodes = await wcore.nodes('test:str=one [-#foo]')
            self.len(1, nodes)
            node = nodes[0]
            self.false(node.hasTag('foo'))
            self.false(node.hasTag('foo.bar'))

            nodes = await wcore.nodes('test:str=one')
            self.len(1, nodes)
            node = nodes[0]
            self.false(node.hasTag('foo'))
            self.false(node.hasTag('foo.bar'))

            # Can norm a list of tag parts into a tag string and use it
            nodes = await wcore.nodes("$foo=('foo', 'bar.baz') $foo=$lib.cast('syn:tag', $foo) [test:int=0 +#$foo]")
            self.len(1, nodes)
            self.eq(set(nodes[0].tags.keys()), {'foo', 'foo.bar_baz'})

            nodes = await wcore.nodes("$foo=('foo', '...V...') $foo=$lib.cast('syn:tag', $foo) [test:int=1 +#$foo]")
            self.len(1, nodes)
            self.eq(set(nodes[0].tags.keys()), {'foo', 'foo.v'})

            # Cannot norm a list of tag parts directly when making tags on a node
            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$foo=(('foo', 'bar.baz'),) [test:int=2 +#$foo]")

            # Can set a list of tags directly
            nodes = await wcore.nodes('$foo=("foo", "bar.baz") [test:int=3 +#$foo]')
            self.len(1, nodes)
            self.eq(set(nodes[0].tags.keys()), {'foo', 'bar', 'bar.baz'})

            nodes = await wcore.nodes('$foo=(["foo", "bar.baz"]) [test:int=4 +#$foo]')
            self.len(1, nodes)
            self.eq(set(nodes[0].tags.keys()), {'foo', 'bar', 'bar.baz'})

            nodes = await wcore.nodes('$foo=$lib.set("foo", "bar") [test:int=5 +#$foo]')
            self.len(1, nodes)
            self.eq(set(nodes[0].tags.keys()), {'foo', 'bar'})

            nodes = await wcore.nodes('$tags=(foo, bar, baz) [test:str=lol +#$tags=`200{$lib.len($node.tags())}`]')
            self.len(1, nodes)
            tags = nodes[0].getTags()
            self.len(3, tags)
            for name, valu in tags:
                self.eq(valu, (946684800000, 946684800001))

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$tag='' #$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$tag='' #$tag=2020")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$tag=$lib.null #foo.$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$tag=(foo, bar) #$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$tag=(foo, bar) ##$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("$tag=(foo, bar) inet:fqdn#$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("test:int $tag=$lib.null +#foo.$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("test:int $tag=(foo, bar) $lib.print(#$tag)")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("test:int $tag=(foo, bar) +#$tag")

            with self.raises(s_exc.BadTypeValu):
                await wcore.nodes("test:int $tag=(foo, bar) +#$tag=2020")

    async def test_base_types1(self):

        async with self.getTestCore() as core:
            self.len(1, await core.nodes('[test:type10=one :intprop=21]'))
            nodes = await core.nodes('test:type10=one')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('intprop'), 21)

    async def test_cortex_pure_cmds(self):

        cdef0 = {

            'name': 'testcmd0',

            'cmdargs': (
                ('tagname', {}),
                ('--domore', {'default': False, 'action': 'store_true'}),
            ),

            'cmdconf': {
                'hehe': 'haha',
            },

            'storm': '''
                $foo=$(10)
                if $cmdopts.domore {
                    [ +#$cmdconf.hehe ]
                }
                $lib.print(TAGNAME)
                $lib.print($cmdopts)
                [ +#$cmdopts.tagname ]
            ''',
        }

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                await core.setStormCmd(cdef0)

                nodes = await core.nodes('[ inet:asn=10 ] | testcmd0 zoinks')
                self.true(nodes[0].tags.get('zoinks'))

                nodes = await core.nodes('[ inet:asn=11 ] | testcmd0 zoinks --domore')

                self.true(nodes[0].tags.get('haha'))
                self.true(nodes[0].tags.get('zoinks'))

                # test that cmdopts/cmdconf/locals dont leak
                with self.raises(s_exc.NoSuchVar):
                    q = '[ inet:asn=11 ] | testcmd0 zoinks --domore | if ($cmdopts) {[ +#hascmdopts ]}'
                    nodes = await core.nodes(q)

                with self.raises(s_exc.NoSuchVar):
                    q = '[ inet:asn=11 ] | testcmd0 zoinks --domore | if ($cmdconf) {[ +#hascmdconf ]}'
                    nodes = await core.nodes(q)

                with self.raises(s_exc.NoSuchVar):
                    q = '[ inet:asn=11 ] | testcmd0 zoinks --domore | if ($foo) {[ +#hasfoo ]}'
                    nodes = await core.nodes(q)

            # make sure it's still loaded...
            async with self.getTestCore(dirn=dirn) as core:

                await core.nodes('[ inet:asn=30 ] | testcmd0 zoinks')

                await core.delStormCmd('testcmd0')

                with self.raises(s_exc.NoSuchCmd):
                    await core.delStormCmd('newpcmd')

                with self.raises(s_exc.NoSuchName):
                    await core.nodes('[ inet:asn=31 ] | testcmd0 zoinks')

    async def test_base_types2(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            # Make sure new nodes get different creation times than nodes created in the test CoreModule
            await asyncio.sleep(0.001)

            # Test some default values
            nodes = await wcore.nodes('[test:type10=one]')
            self.len(1, nodes)
            node = nodes[0]
            tick = node.get('.created')
            created = node.repr('.created')

            self.len(2, await core.nodes('.created'))
            self.len(1, await core.nodes('.created=$tick', opts={'vars': {'tick': tick}}))
            self.len(2, await core.nodes('.created>=2010'))
            self.len(2, await core.nodes('.created>2010'))
            self.len(0, await core.nodes('.created<2010'))
            # The year the monolith returns
            self.len(2, await core.nodes('.created*range=(2010, 3001)'))
            self.len(2, await core.nodes('.created*range=("2010", "?")'))

            # The .created time is ro
            with self.raises(s_exc.ReadOnlyProp):
                await core.nodes(f'.created="{created}" [.created=3001]')

            self.len(1, await wcore.nodes('test:type10=one [:intprop=21 :strprop=qwer :locprop=us.va.reston]'))
            nodes = await wcore.nodes('[test:comp=(33, "THIRTY THREE")]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('hehe'), 33)
            self.eq(node.get('haha'), 'thirty three')

            with self.raises(s_exc.ReadOnlyProp):
                await wcore.nodes('test:comp=(33, "THIRTY THREE") [ :hehe = 80]')

            self.len(0, await wcore.nodes('test:auto=autothis'))
            q = '[test:str=woot :bar=(test:auto, autothis) :baz=(test:type10:strprop, WOOT) :tick=20160505]'
            nodes = await wcore.nodes(q)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('bar'), ('test:auto', 'autothis'))
            self.eq(node.get('baz'), ('test:type10:strprop', 'woot'))
            self.eq(node.get('tick'), 1462406400000)
            self.len(1, await wcore.nodes('test:auto=autothis'))
            # add some time range bumper nodes
            self.len(1, await wcore.nodes('[test:str=toolow :tick=2015]'))
            self.len(1, await wcore.nodes('[test:str=toohigh :tick=2018]'))
            # test lifting by prop without value
            self.len(3, await core.nodes('test:str:tick'))
            nodes = await core.nodes('test:type10=one')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('intprop'), 21)
            self.nn(node.get('.created'))
            self.len(2, await core.nodes('test:str^=too'))
            # Loc prop lookup
            nodes = await core.nodes('test:type10:locprop^=us.va')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('test:type10', 'one'))

    async def test_eval(self):
        ''' Cortex.eval test '''

        async with self.getTestCore() as core:

            # test some edit syntax
            nodes = await core.nodes('[ test:comp=(10, haha) +#foo.bar -#foo.bar ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('foo'))
            self.none(nodes[0].getTag('foo.bar'))

            # Make sure the 'view' key in optional opts parameter works
            nodes = await core.nodes('test:comp', opts={'view': core.view.iden})
            self.len(1, nodes)

            with self.raises(s_exc.NoSuchView):
                await core.nodes('test:comp', opts={'view': 'xxx'})

            nodes = await core.nodes('[ test:str="foo bar" :tick=2018]')
            self.len(1, nodes)
            self.eq(1514764800000, nodes[0].get('tick'))
            self.eq('foo bar', nodes[0].ndef[1])

            nodes = await core.nodes('test:str="foo bar" [ -:tick ]')
            self.len(1, nodes)
            self.none(nodes[0].get('tick'))

            msgs = await core.stormlist('test:str [ -:newp ]')
            self.stormIsInErr('No property named newp.', msgs)

            msgs = await core.stormlist('test:str -test:str:newp')
            self.stormIsInErr('No property named test:str:newp.', msgs)

            msgs = await core.stormlist('test:str +test:newp>newp')
            self.stormIsInErr('No property named test:newp.', msgs)

            nodes = await core.nodes('[test:guid="*" :tick=2001]')
            self.len(1, nodes)
            self.true(s_common.isguid(nodes[0].ndef[1]))
            self.nn(nodes[0].get('tick'))

            nodes = await core.nodes('test:str="foo bar" +test:str')
            self.len(1, nodes)

            nodes = await core.nodes('test:str="foo bar" -test:str:tick')
            self.len(1, nodes)

            qstr = 'test:str="foo bar" +test:str="foo bar" [ :tick=2015 ] +test:str:tick=2015'
            nodes = await core.nodes(qstr)
            self.len(1, nodes)

            # Seed new nodes via nodedefs
            ndef = ('test:comp', (10, 'haha'))
            opts = {'ndefs': (ndef,)}
            # Seed nodes in the query with ndefs
            nodes = await core.nodes('[-#foo]', opts=opts)
            self.len(1, nodes)
            self.none(nodes[0].getTag('foo'))

            # Seed nodes in the query with idens
            opts = {'idens': (s_common.ehex(s_common.buid(('test:str', 'foo bar'))),)}
            nodes = await core.nodes('', opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'foo bar'))

            # Seed nodes in the query invalid idens
            opts = {'idens': ('deadb33f',)}
            with self.raises(s_exc.NoSuchIden):
                await core.nodes('', opts=opts)

            opts = {'idens': (None,)}
            with self.raises(s_exc.NoSuchIden):
                await core.nodes('', opts=opts)

            opts = {'idens': (True,)}
            with self.raises(s_exc.NoSuchIden):
                await core.nodes('', opts=opts)

            opts = {'idens': (None,)}
            msgs = await core.stormlist('', opts=opts)
            self.stormIsInErr('Iden must be 64 hex digits', msgs)

            # init / fini messages contain tick/tock/took/count information
            msgs = await core.stormlist('{}')
            self.len(2, msgs)

            (ityp, info) = msgs[0]
            self.eq('init', ityp)
            self.gt(info.get('tick'), 0)
            self.gt(info.get('abstick'), 0)
            self.eq(info.get('text'), '{}')
            self.eq(info.get('hash'), '99914b932bd37a50b983c5e7c90ae93b')

            (ftyp, fnfo) = msgs[1]
            self.eq('fini', ftyp)
            self.eq(fnfo.get('count'), 0)
            took = fnfo.get('took')
            self.ge(took, 0)
            self.ge(fnfo.get('tock'), info.get('tick'))
            self.ge(fnfo.get('abstock'), info.get('abstick'))
            self.eq(took, fnfo.get('tock') - info.get('tick'))
            self.eq(took, fnfo.get('abstock') - info.get('abstick'))

            # count = 2
            msgs = await core.stormlist('test:comp=(10, haha) test:str="foo bar" ')
            self.len(4, msgs)

            (ftyp, fnfo) = msgs[-1]
            self.eq('fini', ftyp)
            self.eq(fnfo.get('count'), 2)

            # Test and/or/not
            await core.nodes('[test:comp=(1, test) +#meep.morp +#bleep.blorp +#cond]')
            await core.nodes('[test:comp=(2, test) +#meep.morp +#bleep.zlorp +#cond]')
            await core.nodes('[test:comp=(3, foob) +#meep.gorp +#bleep.zlorp +#cond]')

            q = 'test:comp +(:hehe<2 and :haha=test)'
            self.len(1, await core.nodes(q))

            q = 'test:comp +(:hehe<2 and :haha=foob)'
            self.len(0, await core.nodes(q))

            q = 'test:comp +(:hehe<2 or :haha=test)'
            self.len(2, await core.nodes(q))

            q = 'test:comp +(:hehe<2 or :haha=foob)'
            self.len(2, await core.nodes(q))

            q = 'test:comp +(:hehe<2 or #meep.gorp)'
            self.len(2, await core.nodes(q))
            # TODO Add not tests

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str*near=newp')
            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str +test:str@=2018')
            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str +test:str:tick*near=newp')
            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str +#test*near=newp')
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('test:str +#test*in=newp')
            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str -> # } limit 10')
            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str -> # { limit 10')
            with self.raises(s_exc.BadSyntax):
                await core.nodes(' | | ')
            with self.raises(s_exc.BadSyntax):
                await core.nodes('[-test:str]')

            # Bad syntax in messge stream
            mesgs = await alist(core.storm(' | | | '))
            self.len(1, [mesg for mesg in mesgs if mesg[0] == 'init'])
            self.len(1, [mesg for mesg in mesgs if mesg[0] == 'fini'])
            # We still get a texthash
            texthash = [mesg for mesg in mesgs if mesg[0] == 'init'][0][1].get('hash')
            self.eq(texthash, hashlib.md5(' | | | '.encode()).hexdigest())
            # Lark sensitive test
            self.stormIsInErr("Unexpected token '|'", mesgs)
            errs = [mesg[1] for mesg in mesgs if mesg[0] == 'err']
            self.eq(errs[0][0], 'BadSyntax')

            # Scrape is not a default behavior
            with self.raises(s_exc.BadSyntax):
                await core.nodes('pennywise@vertex.link')

            self.len(2, await core.nodes(('[ test:str=foo test:str=bar ]')))

            opts = {'vars': {'foo': 'bar'}}

            nodes = await core.nodes('test:str=$foo', opts=opts)
            self.len(1, nodes)
            self.eq('bar', nodes[0].ndef[1])

            # Make sure a tag=valu comparison before the tag is accessed works
            self.len(0, await core.nodes('#newp=2020'))

    async def test_cortex_delnode(self):

        data = {}

        def onPropDel(node, oldv):
            data['prop:del'] = True
            self.eq(oldv, 100)

        def onNodeDel(node):
            data['node:del'] = True

        async with self.getTestCore() as core:

            form = core.model.forms.get('test:str')

            form.onDel(onNodeDel)
            form.props.get('tick').onDel(onPropDel)

            nodes = await core.nodes('[test:pivtarg=foo]')
            self.len(1, nodes)
            targ = nodes[0]

            self.len(1, await core.nodes('[test:pivcomp=(foo, bar)]'))

            with self.raises(s_exc.CantDelNode):
                await targ.delete()

            nodes = await core.nodes('[test:str=foo]')
            self.len(1, nodes)
            targ = nodes[0]
            self.len(1, await core.nodes('[test:arrayprop=* :strs=(foo, bar)]'))

            with self.raises(s_exc.CantDelNode):
                await targ.delete()

            nodes = await core.nodes('[(test:str=baz :tick=(100) +#hehe)]')
            self.len(1, nodes)
            tstr = nodes[0]

            nodes = await core.nodes('syn:tag=hehe')
            self.len(1, nodes)
            tagnode = nodes[0]

            with self.raises(s_exc.CantDelNode):
                await tagnode.delete()

            buid = tstr.buid
            await tstr.delete()

            self.true(data.get('prop:del'))
            self.true(data.get('node:del'))

            self.len(0, await core.nodes('test:str=baz'))
            self.len(0, await core.nodes('iden $valu', opts={'vars': {'valu': s_common.ehex(buid)}}))
            self.len(0, await core.nodes('test:str:tick'))

    async def test_pivot_inout(self):

        async def getPackNodes(core, query):
            nodes = await core.nodes(query)
            nodes = sorted([n.pack() for n in nodes])
            return nodes

        async with self.getTestReadWriteCores() as (core, wcore):
            # seed a node for pivoting

            await core.nodes('[ test:pivcomp=(foo,bar) :tick=2018 ]')
            await wcore.nodes('[ edge:refs=((ou:org, "*"), (test:pivcomp,(foo,bar))) ]')

            self.len(1, await core.nodes('ou:org -> edge:refs:n1'))

            q = 'test:pivcomp=(foo,bar) -> test:pivtarg'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:pivtarg', 'foo'))

            # Regression test:  bug in implicit form pivot where absence of foreign key in source node was treated like
            # a match-any
            await wcore.nodes('[ test:int=42 ]')
            q = 'test:pivcomp -> test:int'
            nodes = await getPackNodes(core, q)
            self.len(0, nodes)

            # Multiple props of source form have type of destination form:  pivot through all the matching props.
            await wcore.nodes('[ test:pivcomp=(xxx,yyy) :width=42 ]')
            q = 'test:pivcomp -> test:int'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)

            q = 'test:pivcomp=(foo,bar) :targ -> test:pivtarg'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:pivtarg', 'foo'))

            q = 'test:pivcomp=(foo,bar) :targ -+> test:pivtarg'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:pivtarg', 'foo'))

            q = 'test:pivcomp=(foo,bar) :targ -+> *'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:pivtarg', 'foo'))

            q = 'test:str=bar -> test:pivcomp:lulz'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))

            q = 'test:str=bar -+> test:pivcomp:lulz'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:str', 'bar'))

            q = 'test:pivcomp=(foo,bar) -+> test:pivtarg'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:pivtarg', 'foo'))

            q = 'test:pivcomp=(foo,bar) -> *'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivtarg', 'foo'))
            self.eq(nodes[1][0], ('test:str', 'bar'))

            q = 'test:pivcomp=(foo,bar) -+> *'
            nodes = await getPackNodes(core, q)
            self.len(3, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:pivtarg', 'foo'))
            self.eq(nodes[2][0], ('test:str', 'bar'))

            q = 'test:pivcomp=(foo,bar) :lulz -> test:str'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:str', 'bar'))

            q = 'test:pivcomp=(foo,bar) :lulz -+> test:str'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:str', 'bar'))

            q = 'test:str=bar <- *'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))

            q = 'test:str=bar <+- *'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))
            self.eq(nodes[1][0], ('test:str', 'bar'))

            # A simple edge for testing pivotinfrom with a edge to n2
            await wcore.nodes('[ edge:has=((test:str, foobar), (test:str, foo)) ]')

            q = 'test:str=foobar -+> edge:has'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('edge:has', (('test:str', 'foobar'), ('test:str', 'foo'))))
            self.eq(nodes[1][0], ('test:str', 'foobar'))

            # traverse from node to edge:n1
            q = 'test:str=foo <- edge:has'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('edge:has', (('test:str', 'foobar'), ('test:str', 'foo'))))

            # traverse from node to edge:n1 with a join
            q = 'test:str=foo <+- edge:has'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('edge:has', (('test:str', 'foobar'), ('test:str', 'foo'))))
            self.eq(nodes[1][0], ('test:str', 'foo'))

            # Traverse from a edge to :n2
            # (this is technically a circular query)
            q = 'test:str=foobar -> edge:has <- test:str'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:str', 'foobar'))

            # Traverse from a edge to :n2 with a join
            # (this is technically a circular query)
            q = 'test:str=foobar -> edge:has <+- test:str'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('edge:has', (('test:str', 'foobar'), ('test:str', 'foo'))))
            self.eq(nodes[1][0], ('test:str', 'foobar'))

            # Add tag
            q = 'test:str=bar test:pivcomp=(foo,bar) [+#test.bar]'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            # Lift, filter, pivot in
            q = '#test.bar +test:str <- *'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:pivcomp', ('foo', 'bar')))

            # Pivot tests with optimized lifts
            q = '#test.bar +test:str <+- *'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)

            q = '#test.bar +test:pivcomp -> *'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)

            q = '#test.bar +test:pivcomp -+> *'
            nodes = await getPackNodes(core, q)
            self.len(3, nodes)

            # tag a tag
            q = '[syn:tag=biz.meta +#super.foo +#super.baz +#second.tag]'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)

            # join syn:tag to tags
            q = 'syn:tag -+> #'
            base = await getPackNodes(core, 'syn:tag')
            nodes = await getPackNodes(core, q)
            self.len(9, base)
            self.len(12, nodes)

            q = 'syn:tag:base=meta -+> #'
            nodes = await getPackNodes(core, q)
            self.len(4, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'second.tag'))
            self.eq(nodes[2][0], ('syn:tag', 'super.baz'))
            self.eq(nodes[3][0], ('syn:tag', 'super.foo'))

            q = 'syn:tag:base=meta -+> #*'
            nodes = await getPackNodes(core, q)
            self.len(6, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'second'))
            self.eq(nodes[2][0], ('syn:tag', 'second.tag'))
            self.eq(nodes[3][0], ('syn:tag', 'super'))
            self.eq(nodes[4][0], ('syn:tag', 'super.baz'))
            self.eq(nodes[5][0], ('syn:tag', 'super.foo'))

            q = 'syn:tag:base=meta -+> #test'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))

            q = 'syn:tag:base=meta -+> #second'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'second'))

            q = 'syn:tag:base=meta -+> #second.tag'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'second.tag'))

            q = 'syn:tag:base=meta -+> #super.*'
            nodes = await getPackNodes(core, q)
            self.len(3, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'super.baz'))
            self.eq(nodes[2][0], ('syn:tag', 'super.foo'))

            q = 'syn:tag:base=meta -+> #super.baz'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'super.baz'))

            # tag a node
            q = '[test:str=tagyourtags +#biz.meta]'
            nodes = await getPackNodes(core, q)
            self.len(1, nodes)
            self.eq(nodes[0][0], ('test:str', 'tagyourtags'))

            q = 'test:str -+> #'
            nodes = await getPackNodes(core, q)
            self.len(7, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[1][0], ('syn:tag', 'test.bar'))
            self.eq(nodes[2][0], ('test:str', 'bar'))
            self.eq(nodes[3][0], ('test:str', 'foo'))
            self.eq(nodes[4][0], ('test:str', 'foobar'))
            self.eq(nodes[5][0], ('test:str', 'tagyourtags'))
            self.eq(nodes[6][0], ('test:str', 'yyy'))

            q = 'test:str -+> #*'
            nodes = await getPackNodes(core, q)
            self.len(9, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'biz'))
            self.eq(nodes[1][0], ('syn:tag', 'biz.meta'))
            self.eq(nodes[2][0], ('syn:tag', 'test'))
            self.eq(nodes[3][0], ('syn:tag', 'test.bar'))
            self.eq(nodes[4][0], ('test:str', 'bar'))
            self.eq(nodes[5][0], ('test:str', 'foo'))
            self.eq(nodes[6][0], ('test:str', 'foobar'))
            self.eq(nodes[7][0], ('test:str', 'tagyourtags'))
            self.eq(nodes[8][0], ('test:str', 'yyy'))

            q = 'test:str=bar -+> #'
            nodes = await getPackNodes(core, q)
            self.len(2, nodes)
            self.eq(nodes[0][0], ('syn:tag', 'test.bar'))
            self.eq(nodes[1][0], ('test:str', 'bar'))

            # tag conditional filters followed by * pivot operators
            # These are all going to yield zero nodes but should
            # parse cleanly.
            q = '#test.bar -#test <- *'
            nodes = await getPackNodes(core, q)
            self.len(0, nodes)

            q = '#test.bar -#test <+- *'
            nodes = await getPackNodes(core, q)
            self.len(0, nodes)

            q = '#test.bar -#test -> *'
            nodes = await getPackNodes(core, q)
            self.len(0, nodes)

            q = '#test.bar -#test -+> *'
            nodes = await getPackNodes(core, q)
            self.len(0, nodes)

            # Do a PropPivotOut with a :prop value which is not a form.
            tgud = s_common.guid()
            tstr = 'boom'
            q = '[test:str=$tstr] [test:guid=$tgud] [test:edge=((test:guid, $tgud), (test:str, $tstr))]'
            self.len(3, await wcore.nodes(q, opts={'vars': {'tstr': tstr, 'tgud': tgud}}))

            q = f'test:str={tstr} <- test:edge :n1:form -> *'
            mesgs = await core.stormlist(q)
            self.stormIsInWarn('The source property "n1:form" type "str" is not a form. Cannot pivot.',
                               mesgs)
            self.len(0, [m for m in mesgs if m[0] == 'node'])

            # Do a PivotInFrom with a bad form
            with self.raises(s_exc.NoSuchForm) as cm:
                await core.nodes('.created <- test:newp')

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('test:str <- test:str')

            mesg = 'Pivot in from a specific form cannot be used with nodes of type test:str'
            self.eq(cm.exception.get('mesg'), mesg)
            self.eq(cm.exception.get('name'), 'test:str')

            # Setup a propvalu pivot where the secondary prop may fail to norm
            # to the destination prop for some of the inbound nodes.
            await wcore.nodes('[ test:comp=(127,newp) ] [test:comp=(127,127)]')
            mesgs = await core.stormlist('test:comp :haha -> test:int')

            warns = [msg for msg in mesgs if msg[0] == 'warn']
            self.len(1, warns)
            emesg = "BadTypeValu ['newp'] during pivot: invalid literal for int() with base 0: 'newp'"
            self.eq(warns[0][1], {'name': 'test:int', 'valu': 'newp',
                                  'mesg': emesg})
            nodes = [msg for msg in mesgs if msg[0] == 'node']
            self.len(1, nodes)
            self.eq(nodes[0][1][0], ('test:int', 127))

            # Setup a form pivot where the primary prop may fail to norm
            # to the destination prop for some of the inbound nodes.
            self.len(1, await core.nodes('[test:int=10]'))
            self.len(1, await core.nodes('[test:int=25]'))
            self.len(1, await core.nodes('[(test:type10=test :intprop=25)]'))
            mesgs = await core.stormlist('test:int*in=(10, 25) -> test:type10:intprop')

            warns = [msg for msg in mesgs if msg[0] == 'warn']
            self.len(1, warns)
            emesg = "BadTypeValu [10] during pivot: value is below min=20"
            self.eq(warns[0][1], {'name': 'int', 'valu': '10',
                                  'mesg': emesg})
            nodes = [msg for msg in mesgs if msg[0] == 'node']
            self.len(1, nodes)
            self.eq(nodes[0][1][0], ('test:type10', 'test'))

            msgs = await core.stormlist('test:int :loc -> test:newp')
            self.stormIsInErr('No property named test:newp', msgs)

            # ndef pivots
            await core.nodes('''
                [
                    ( test:str=ndefpivdst )
                    ( test:str=ndefpivsrc :bar=(test:str, ndefpivdst) )
                    ( test:str=ndefpivprp :bar=(test:str, ndefpivdst) )
                ]
            ''')

            nodes = await core.nodes('test:str=ndefpivsrc -> test:str')
            self.eq(['ndefpivdst'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str=ndefpivsrc -> test:str:bar')
            self.len(0, nodes)

            nodes = await core.nodes('test:str=ndefpivdst -> test:str:bar')
            self.sorteq(['ndefpivprp', 'ndefpivsrc'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str=ndefpivsrc :bar -> * +test:str')
            self.eq(['ndefpivdst'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str=ndefpivsrc :bar -> test:str:bar')
            self.sorteq(['ndefpivprp', 'ndefpivsrc'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str=ndefpivsrc :bar -> test:str')
            self.eq(['ndefpivdst'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str=ndefpivsrc :bar -> test:int')
            self.len(0, nodes)

            await core.nodes('test:str=ndefpivdst delnode')
            msgs = await core.stormlist('test:str=ndefpivsrc :bar -> test:str')
            self.len(0, [m for m in msgs if m[0] == 'node'])
            self.stormIsInWarn("Missing node corresponding to ndef ('test:str', 'ndefpivdst')", msgs)

            # Bad pivot syntax go here
            for q in ['test:pivcomp :lulz <- *',
                      'test:pivcomp :lulz <+- *',
                      'test:pivcomp :lulz <- test:str',
                      'test:pivcomp :lulz <+- test:str',
                      ]:
                with self.raises(s_exc.BadSyntax):
                    await core.nodes(q)

    async def test_cortex_storm_set_univ(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            self.len(1, await wcore.nodes('[ test:str=woot .seen=(2014,2015) ]'))
            nodes = await core.nodes('test:str=woot')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('.seen'), (1388534400000, 1420070400000))

    async def test_cortex_storm_set_tag(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            tick0 = core.model.type('time').norm('2014')[0]
            tick1 = core.model.type('time').norm('2015')[0]
            tick2 = core.model.type('time').norm('2016')[0]

            self.len(1, await wcore.nodes('[ test:str=hehe +#foo=(2014,2016) ]'))
            self.len(1, await wcore.nodes('[ test:str=haha +#bar=2015 ]'))

            nodes = await core.nodes('test:str=hehe')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.getTag('foo'), (tick0, tick2))

            nodes = await core.nodes('test:str=haha')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.getTag('bar'), (tick1, tick1 + 1))

            async with await core.snap() as snap:
                node = await snap.getNodeByNdef(('test:str', 'haha'))
                self.eq(node.getTag('bar'), (tick1, tick1 + 1))

                # FIXME Snap.strict manipulation, remove in 3.0.0
                # Sad path with snap.strict=False
                snap.strict = False
                waiter = snap.waiter(1, 'warn')
                ret = await node.addTag('newp.newpnewp', ('2001', '1999'))
                self.none(ret)
                msgs = await waiter.wait(timeout=6)
                self.len(1, msgs)
                mesg = msgs[0]
                self.eq(mesg[1].get('mesg'), "Invalid Tag Value: newp.newpnewp=('2001', '1999').")

            self.len(1, await wcore.nodes('[ test:str=haha +#bar=2016 ]'))
            nodes = await core.nodes('test:str=haha')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.getTag('bar'), (tick1, tick2 + 1))

            # Sad path
            with self.raises(s_exc.BadTypeValu) as cm:
                await core.nodes('test:str=hehe [+#newp.tag=(2022,2001)]')
            self.eq(cm.exception.get('tag'), 'newp.tag')

    async def test_cortex_storm_filt_ival(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            self.len(1, await wcore.nodes('[ test:str=woot +#foo=(2015,2018) +#bar .seen=(2014,2016) ]'))

            self.len(1, await core.nodes('test:str=woot +.seen@=2015'))
            self.len(0, await core.nodes('test:str=woot +.seen@=2012'))
            self.len(1, await core.nodes('test:str=woot +.seen@=(2012,2015)'))
            self.len(0, await core.nodes('test:str=woot +.seen@=(2012,2013)'))

            self.len(1, await core.nodes('test:str=woot +.seen@=#foo'))
            self.len(0, await core.nodes('test:str=woot +.seen@=#bar'))
            self.len(0, await core.nodes('test:str=woot +.seen@=#baz'))

            self.len(1, await core.nodes('test:str=woot $foo=#foo +.seen@=$foo'))

            self.len(1, await core.nodes('test:str +#foo@=2016'))
            self.len(1, await core.nodes('test:str +#foo@=(2015, 2018)'))
            self.len(1, await core.nodes('test:str +#foo@=(2014, 2019)'))
            self.len(0, await core.nodes('test:str +#foo@=(2014, 20141231)'))

            self.len(1, await wcore.nodes('[ inet:dns:a=(woot.com,1.2.3.4) .seen=(2015,2016) ]'))
            self.len(1, await wcore.nodes('[ inet:fqdn=woot.com +#bad=(2015,2016) ]'))

            self.len(1, await core.nodes('inet:fqdn +#bad $fqdnbad=#bad -> inet:dns:a:fqdn +.seen@=$fqdnbad'))

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str +#foo==(2022,2023)')

    async def test_cortex_storm_tagform(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            self.len(1, await wcore.nodes('[ test:str=hehe ]'))
            self.len(1, await wcore.nodes('[ test:str=haha +#foo ]'))
            self.len(1, await wcore.nodes('[ test:str=woot +#foo=(2015,2018) ]'))

            self.len(2, await core.nodes('#foo'))
            self.len(3, await core.nodes('test:str'))

            self.len(2, await core.nodes('test:str#foo'))
            self.len(1, await core.nodes('test:str#foo@=2016'))
            self.len(0, await core.nodes('test:str#foo@=2020'))

            # test the overlap variants
            self.len(0, await core.nodes('test:str#foo@=(2012,2013)'))
            self.len(0, await core.nodes('test:str#foo@=(2020,2022)'))
            self.len(1, await core.nodes('test:str#foo@=(2012,2017)'))
            self.len(1, await core.nodes('test:str#foo@=(2017,2022)'))
            self.len(1, await core.nodes('test:str#foo@=(2012,2022)'))

    async def test_cortex_int_indx(self):

        async with self.getTestReadWriteCores() as (core, wcore):

            await wcore.nodes('[test:int=20]')

            self.len(0, await core.nodes('test:int>=30'))
            self.len(1, await core.nodes('test:int>=20'))
            self.len(1, await core.nodes('test:int>=10'))

            self.len(0, await core.nodes('test:int>30'))
            self.len(0, await core.nodes('test:int>20'))
            self.len(1, await core.nodes('test:int>10'))

            self.len(0, await core.nodes('test:int<=10'))
            self.len(1, await core.nodes('test:int<=20'))
            self.len(1, await core.nodes('test:int<=30'))

            self.len(0, await core.nodes('test:int<10'))
            self.len(0, await core.nodes('test:int<20'))
            self.len(1, await core.nodes('test:int<30'))

            self.len(0, await core.nodes('test:int +test:int>=30'))
            self.len(1, await core.nodes('test:int +test:int>=20'))
            self.len(1, await core.nodes('test:int +test:int>=10'))

            self.len(0, await core.nodes('test:int +test:int>30'))
            self.len(0, await core.nodes('test:int +test:int>20'))
            self.len(1, await core.nodes('test:int +test:int>10'))

            self.len(0, await core.nodes('test:int +test:int<=10'))
            self.len(1, await core.nodes('test:int +test:int<=20'))
            self.len(1, await core.nodes('test:int +test:int<=30'))

            self.len(0, await core.nodes('test:int +test:int<10'))
            self.len(0, await core.nodes('test:int +test:int<20'))
            self.len(1, await core.nodes('test:int +test:int<30'))

            # time indx is derived from the same lift helpers
            await wcore.nodes('[test:str=foo :tick=201808021201]')

            self.len(0, await core.nodes('test:str:tick>=201808021202'))
            self.len(1, await core.nodes('test:str:tick>=201808021201'))
            self.len(1, await core.nodes('test:str:tick>=201808021200'))

            self.len(0, await core.nodes('test:str:tick>201808021202'))
            self.len(0, await core.nodes('test:str:tick>201808021201'))
            self.len(1, await core.nodes('test:str:tick>201808021200'))

            self.len(1, await core.nodes('test:str:tick<=201808021202'))
            self.len(1, await core.nodes('test:str:tick<=201808021201'))
            self.len(0, await core.nodes('test:str:tick<=201808021200'))

            self.len(1, await core.nodes('test:str:tick<201808021202'))
            self.len(0, await core.nodes('test:str:tick<201808021201'))
            self.len(0, await core.nodes('test:str:tick<201808021200'))

            self.len(0, await core.nodes('test:str +test:str:tick>=201808021202'))
            self.len(1, await core.nodes('test:str +test:str:tick>=201808021201'))
            self.len(1, await core.nodes('test:str +test:str:tick>=201808021200'))

            self.len(0, await core.nodes('test:str +test:str:tick>201808021202'))
            self.len(0, await core.nodes('test:str +test:str:tick>201808021201'))
            self.len(1, await core.nodes('test:str +test:str:tick>201808021200'))

            self.len(1, await core.nodes('test:str +test:str:tick<=201808021202'))
            self.len(1, await core.nodes('test:str +test:str:tick<=201808021201'))
            self.len(0, await core.nodes('test:str +test:str:tick<=201808021200'))

            self.len(1, await core.nodes('test:str +test:str:tick<201808021202'))
            self.len(0, await core.nodes('test:str +test:str:tick<201808021201'))
            self.len(0, await core.nodes('test:str +test:str:tick<201808021200'))

            await wcore.nodes('[test:int=99999]')
            self.len(1, await core.nodes('test:int<=20'))
            self.len(2, await core.nodes('test:int>=20'))
            self.len(1, await core.nodes('test:int>20'))
            self.len(0, await core.nodes('test:int<20'))

    async def test_cortex_univ(self):

        async with self.getTestCore() as core:

            # Ensure that the test model loads a univ property
            prop = core.model.prop('.test:univ')
            self.true(prop.isuniv)

            # Add a univprop directly via API for testing
            core.model.addUnivProp('hehe', ('int', {}), {})

            self.len(1, await core.nodes('[ test:str=woot .hehe=20 ]'))
            self.len(1, await core.nodes('.hehe'))
            self.len(1, await core.nodes('test:str.hehe=20'))
            self.len(0, await core.nodes('test:str.hehe=19'))
            self.len(1, await core.nodes('.hehe [ -.hehe ]'))
            self.len(0, await core.nodes('.hehe'))

            self.none(await core._addUnivProp('hehe', None, None))

        # ensure that we can delete univ props in a authenticated setting
        async with self.getTestCoreAndProxy() as (realcore, core):

            realcore.model.addUnivProp('hehe', ('int', {}), {})
            self.len(1, await realcore.nodes('[ test:str=woot .hehe=20 ]'))
            self.len(1, await realcore.nodes('[ test:str=pennywise .hehe=8086 ]'))

            msgs = await core.storm('test:str=woot [-.hehe]').list()
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.none(s_node.prop(podes[0], '.hehe'))
            msgs = await core.storm('test:str=pennywise [-.hehe]').list()
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.none(s_node.prop(podes[0], '.hehe'))

    async def test_storm_cond_has(self):
        async with self.getTestCore() as core:

            await core.nodes('[ inet:ipv4=1.2.3.4 :asn=20 ]')
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +:asn'))

            with self.raises(s_exc.BadSyntax):
                await core.nodes('[ inet:ipv4=1.2.3.4 +:foo ]')

    async def test_storm_cond_not(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[ test:str=foo +#bar ]'))
            self.len(1, await core.nodes('[ test:str=foo +#bar ] +(not .seen)'))
            self.len(1, await core.nodes('[ test:str=foo +#bar ] +(#baz or not .seen)'))

    async def test_storm_totags(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:str=visi +#foo.bar ] -> #')

            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'foo.bar')

            self.len(2, await core.nodes('test:str=visi -> #*'))
            self.len(1, await core.nodes('test:str=visi -> #foo.bar'))
            self.len(1, await core.nodes('test:str=visi -> #foo.*'))
            self.len(0, await core.nodes('test:str=visi -> #baz.*'))

    async def test_storm_fromtags(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=visi test:int=20 +#foo.bar ]')

            nodes = await core.nodes('syn:tag=foo.bar -> test:str')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'visi')

            self.len(2, await core.nodes('syn:tag=foo.bar -> *'))

            # Attempt a formpivot from a syn:tag node to a secondary property
            # which is not valid
            with self.getLoggerStream('synapse.lib.ast') as stream:
                self.len(0, await core.nodes('syn:tag=foo.bar -> test:str:tick'))
                await stream.expect('Unknown time format', timeout=4)

    async def test_storm_tagtags(self):

        async with self.getTestCore() as core:

            await core.nodes('[ test:str=visi +#foo.bar ] -> # [ +#baz.faz ]')

            nodes = await core.nodes('##baz.faz')

            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'visi')

            # make an icky loop of tags...
            await core.nodes('syn:tag=baz.faz [ +#foo.bar ]')

            # should still be ok...
            nodes = await core.nodes('##baz.faz')

            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'visi')

    async def test_storm_cancel(self):

        async with self.getTestCore() as core:

            evnt = asyncio.Event()

            self.len(0, core.boss.ps())

            async def todo():
                async for mesg in core.storm('[ test:str=foo test:str=bar ] | sleep 10'):
                    if mesg[0] == 'node':
                        evnt.set()

            task = core.schedCoro(todo())

            await evnt.wait()

            synts = core.boss.ps()

            self.len(1, synts)

            await synts[0].kill()

            self.len(0, core.boss.ps())

            with self.raises(asyncio.CancelledError):
                await task

    async def test_cortex_formcounts(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                nodes = await core.nodes('[ test:str=foo test:str=bar test:int=42 ]')
                self.len(3, nodes)

                self.eq(1, (await core.getFormCounts())['test:int'])
                self.eq(2, (await core.getFormCounts())['test:str'])

            # test that counts persist...
            async with self.getTestCore(dirn=dirn) as core:

                self.eq(1, (await core.getFormCounts())['test:int'])
                self.eq(2, (await core.getFormCounts())['test:str'])

                node = await core.getNodeByNdef(('test:str', 'foo'))
                await node.delete()

                self.eq(1, (await core.getFormCounts())['test:str'])

    async def test_cortex_greedy(self):
        ''' Issue a large request, and make sure we can still do stuff in a reasonable amount of time'''

        async with self.getTestCore() as core:
            # Prime the fork pool on a solo run
            self.len(0, await core.nodes('.created | spin'))
            event = asyncio.Event()
            async def add_stuff():
                vals = list(range(20000))
                event.set()
                msgs = await core.stormlist('for $i in $vals {[test:int=$i]} | spin',
                                             opts={'editformat': 'none', 'vars': {'vals': vals}})
                self.stormHasNoWarnErr(msgs)

            fut = core.schedCoro(add_stuff())

            # Wait for him to get started
            before = time.time()
            await event.wait()

            nodes = await core.nodes('[test:str=hehe]')
            self.len(1, nodes)
            delta = time.time() - before

            # Note: before latency improvement, delta was > 4 seconds
            self.lt(delta, 0.5)

        # Make sure the task in flight can be killed in a reasonable time
        delta = time.time() - before
        self.lt(delta, 1.0)

    async def test_storm_multinode_lift_edit(self):

        # Editing nodes while iterating a lift that yields multiple nodes sharing
        # the lifted value must not re-emit nodes. Overwriting an
        # already-set indexed prop deletes that prop's old index entry on the
        # same db the lift cursor walks; the storage layer must keep the lift
        # cursor consistent so each node is yielded exactly once.
        async with self.getTestCore() as core:

            self.len(2, await core.nodes('''
                [ inet:ipv4=1.2.3.4 :asn=10 :loc=us
                  inet:ipv4=1.2.3.5 :asn=10 :loc=us ]
            '''))

            # the two nodes share :loc, so this prop-value lift yields two nodes;
            # overwriting :asn deletes its old index entry mid-lift
            self.len(2, await core.nodes('inet:ipv4:loc=us'))
            self.len(2, await core.nodes('inet:ipv4:loc=us [ :asn=20 ]'))

    async def test_storm_pivprop(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[ inet:asn=200 :name=visi ]'))
            self.len(1, await core.nodes('[ inet:ipv4=1.2.3.4 :asn=200 ]'))
            self.len(1, await core.nodes('[ inet:ipv4=5.6.7.8 :asn=8080 ]'))

            self.len(1, await core.nodes('inet:asn=200 +:name=visi'))

            self.len(1, await core.nodes('inet:asn=200 +:name=visi'))
            nodes = await core.nodes('inet:ipv4 +:asn::name=visi')

            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))

            nodes = await core.nodes('inet:ipv4 +:asn::name')
            self.len(1, nodes)

            await core.nodes('[ ps:contact=* :web:acct=vertex.link/pivuser ]')
            nodes = await core.nodes('ps:contact +:web:acct::site::iszone=1')
            self.len(1, nodes)

            nodes = await core.nodes('ps:contact +:web:acct::site::iszone')
            self.len(1, nodes)

            nodes = await core.nodes('ps:contact +:web:acct::site::notaprop')
            self.len(0, nodes)

            # test pivprop with an extmodel prop
            await core.addForm('_hehe:haha', 'int', {}, {'doc': 'The hehe:haha form.'})
            await core.addFormProp('inet:asn', '_pivo', ('_hehe:haha', {}), {})

            self.len(1, await core.nodes('inet:asn=200 [ :_pivo=10 ]'))

            nodes = await core.nodes('inet:ipv4 +:asn::_pivo=10')
            self.len(1, nodes)

            nodes = await core.nodes('inet:ipv4 +:asn::_pivo')
            self.len(1, nodes)

            # try to pivot to a node that no longer exists
            await core.nodes('inet:asn | delnode --force')

            nodes = await core.nodes('inet:ipv4 +:asn::name')
            self.len(0, nodes)

            # try to pivot to deleted form/props for coverage
            self.len(1, await core.nodes('[ inet:asn=200 :_pivo=10 ]'))

            core.model.delForm('_hehe:haha')
            with self.raises(s_exc.NoSuchForm):
                await core.nodes('inet:ipv4 +:asn::_pivo::notaprop')

            core.model.delFormProp('inet:asn', '_pivo')
            with self.raises(s_exc.NoSuchProp):
                await core.nodes('inet:ipv4 +:asn::_pivo::notaprop')

            await core.nodes('[ou:org=* :hq={[ps:contact=* :email=a@v.lk]}]')
            await core.nodes('[ou:org=* :hq={[ps:contact=* :email=b@v.lk]}]')
            await core.nodes('[ou:org=* :hq={[ps:contact=* :email=c@v.lk]}]')
            await core.nodes('[ou:org=* :hq={[ps:contact=* :emails=(a@v.lk, b@v.lk)]}]')
            await core.nodes('[ou:org=* :hq={[ps:contact=* :emails=(c@v.lk, d@v.lk)]}]')
            await core.nodes('[ou:org=* :hq={[ps:contact=* :emails=(a@v.lk, d@v.lk)]}]')

            nodes = await core.nodes('ou:org:hq::email::user=a')
            self.len(1, nodes)
            for node in nodes:
                self.eq('ou:org', node.ndef[0])

            nodes = await core.nodes('ou:org:hq::email::user*in=(a, b)')
            self.len(2, nodes)
            for node in nodes:
                self.eq('ou:org', node.ndef[0])

            nodes = await core.nodes('ou:org:hq::emails*[=a@v.lk]')
            self.len(2, nodes)
            for node in nodes:
                self.eq('ou:org', node.ndef[0])

            nodes = await core.nodes('ou:org:hq::emails*[in=(a@v.lk, c@v.lk)]')
            self.len(3, nodes)
            for node in nodes:
                self.eq('ou:org', node.ndef[0])

            with self.raises(s_exc.NoSuchProp):
                nodes = await core.nodes('ou:org:hq::email::newp=a')

class CortexBasicTest(s_t_utils.SynTest):
    '''
    The tests that are unlikely to break with different types of layers installed
    '''
    async def test_cortex_bad_config(self):
        '''
        Try to load the TestModule twice
        '''
        conf = {'modules': [('synapse.tests.utils.TestModule', {'key': 'valu'})]}
        with self.raises(s_exc.ModAlreadyLoaded):
            async with self.getTestCore(conf=conf):
                await asyncio.sleep(0)

        async with self.getTestCore() as core:
            with self.raises(s_exc.ModAlreadyLoaded):
                await core.loadCoreModule('synapse.tests.utils.TestModule')

    async def test_cortex_coreinfo(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            coreinfo = await prox.getCoreInfo()

            for field in ('version', 'modeldef', 'stormcmds'):
                self.isin(field, coreinfo)

            coreinfo = await prox.getCoreInfoV2()

            for field in ('version', 'modeldict', 'stormdocs'):
                self.isin(field, coreinfo)

            layers = list(core.listLayers())
            self.len(1, layers)
            lyr = layers[0]
            info = await lyr.pack()
            self.eq(info['name'], 'default')

            views = list(core.listViews())
            self.len(1, views)
            view = views[0]
            info = await view.pack()
            self.eq(info['name'], 'default')

            depr = [x for x in coreinfo['stormdocs']['libraries'] if x['path'] == ('lib', 'ps')]
            self.len(1, depr)
            deprinfo = depr[0].get('deprecated')
            self.nn(deprinfo)
            self.eq(deprinfo.get('eolvers'), 'v3.0.0')

            depr = [x for x in coreinfo['stormdocs']['libraries'] if x['path'] == ('lib', 'infosec', 'cvss')]
            self.len(1, depr)
            self.len(4, [x for x in depr[0]['locals'] if x.get('deprecated')])

    async def test_cortex_model_dict(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            model = await prox.getModelDict()

            tnfo = model['types'].get('inet:ipv4')

            self.nn(tnfo)
            self.eq(tnfo['info']['doc'], 'An IPv4 address.')

            fnfo = model['forms'].get('inet:ipv4')
            self.nn(fnfo)

            pnfo = fnfo['props'].get('asn')

            self.nn(pnfo)
            self.eq(pnfo['type'][0], 'inet:asn')

            modelt = model['types']

            self.eq('text', model['forms']['inet:whois:rec']['props']['text']['disp']['hint'])

            fname = 'inet:dns:rev'
            cmodel = core.model.form(fname)
            modelf = model['forms'][fname]
            self.eq(cmodel.type.stortype, modelt[fname].get('stortype'))

            self.eq(cmodel.prop('ipv4').type.stortype,
                    modelt.get(modelf['props']['ipv4']['type'][0], {}).get('stortype'))

            fname = 'file:bytes'
            cmodel = core.model.form(fname)
            modelf = model['forms'][fname]
            self.eq(cmodel.type.stortype, modelt[fname].get('stortype'))

            self.eq(cmodel.prop('size').type.stortype,
                    modelt.get(modelf['props']['size']['type'][0], {}).get('stortype'))
            self.eq(cmodel.prop('sha256').type.stortype,
                    modelt.get(modelf['props']['sha256']['type'][0], {}).get('stortype'))

            fname = 'test:int'
            cmodel = core.model.form(fname)
            modelf = model['forms'][fname]
            self.eq(cmodel.type.stortype, modelt[fname].get('stortype'))

            self.eq(cmodel.prop('.test:univ').type.stortype,
                    modelt.get(modelf['props']['.test:univ']['type'][0], {}).get('stortype'))

            mimemeta = model['interfaces'].get('file:mime:meta')
            self.nn(mimemeta)
            self.isin('props', mimemeta)
            self.eq('file', mimemeta['props'][0][0])

            self.nn(model['univs'].get('.created'))
            self.nn(model['univs'].get('.seen'))

            self.true(model['types']['edge']['info'].get('deprecated'))
            self.true(model['types']['timeedge']['info'].get('deprecated'))

    async def test_storm_graph(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            await prox.addNode('inet:dns:a', ('woot.com', '1.2.3.4'))

            opts = {'graph': True}
            msgs = await prox.storm('inet:dns:a', opts=opts).list()
            nodes = [m[1] for m in msgs if m[0] == 'node']

            self.len(4, nodes)

            for node in nodes:
                if node[0][0] == 'inet:dns:a':
                    self.len(0, node[1]['path']['edges'])
                elif node[0][0] == 'inet:ipv4':
                    self.eq(node[1]['path']['edges'], (
                        ('4284a59c00dc93f3bbba5af4f983236c8f40332d5a28f1245e38fa850dbfbfa4', {'type': 'prop', 'prop': 'ipv4', 'reverse': True}),
                    ))
                elif node[0] == ('inet:fqdn', 'woot.com'):
                    self.eq(node[1]['path']['edges'], (
                        ('4284a59c00dc93f3bbba5af4f983236c8f40332d5a28f1245e38fa850dbfbfa4', {'type': 'prop', 'prop': 'fqdn', 'reverse': True}),
                    ))

            await prox.addNode('edge:refs', (('test:int', 10), ('test:int', 20)))

            msgs = await prox.storm('edge:refs', opts=opts).list()
            nodes = [m[1] for m in msgs if m[0] == 'node']

            self.len(3, nodes)
            self.len(0, nodes[0][1]['path']['edges'])
            self.len(1, nodes[1][1]['path']['edges'])
            self.len(1, nodes[2][1]['path']['edges'])

    async def test_onadd(self):
        arg_hit = {}

        async def testcb(node):
            arg_hit['hit'] = node

        async with self.getTestCore() as core:
            core.model.form('test:str').onAdd(testcb)

            nodes = await core.nodes('[test:str=hello]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node, arg_hit.get('hit'))

            arg_hit['hit'] = None
            core.model.form('test:str').offAdd(testcb)
            nodes = await core.nodes('[test:str=goodbye]')
            self.len(1, nodes)
            self.none(arg_hit.get('hit'))

    async def test_adddata(self):

        data = ('foo', 'bar', 'baz')

        async with self.getTestCore() as core:

            await core.addFeedData('com.test.record', data)

            vals = [node.ndef[1] for node in await core.nodes('test:str')]

            vals.sort()

            self.eq(vals, ('bar', 'baz', 'foo'))

    async def test_cell(self):

        data = ('foo', 'bar', 'baz')

        async with self.getTestCoreAndProxy() as (core, proxy):

            corever = core.cellinfo.get('cortex:version')
            cellver = core.cellinfo.get('synapse:version')
            self.eq(corever, s_version.version)
            self.eq(corever, cellver)

            # NOTE: addNode / addNodes are deprecated in 3.0.0
            nodes = ((('inet:user', 'visi'), {}),)

            nodes = await alist(proxy.addNodes(nodes))
            self.len(1, nodes)

            node = await proxy.addNode('test:str', 'foo')

            opts = {'ndefs': [('inet:user', 'visi')]}

            msgs = await proxy.storm('', opts=opts).list()
            nodes = [m[1] for m in msgs if m[0] == 'node']

            self.len(1, nodes)
            self.eq('visi', nodes[0][0][1])

            await proxy.addFeedData('com.test.record', data)

            # test the remote storm result counting API
            self.eq(0, await proxy.count('test:pivtarg'))
            self.eq(1, await proxy.count('inet:user'))
            self.eq(1, await core.count('inet:user'))

            # Test the getFeedFuncs command to enumerate feed functions.
            ret = await proxy.getFeedFuncs()
            resp = {rec.get('name'): rec for rec in ret}
            self.isin('com.test.record', resp)
            self.isin('syn.nodes', resp)
            rec = resp.get('syn.nodes')
            self.eq(rec.get('name'), 'syn.nodes')
            self.eq(rec.get('desc'), 'Add nodes to the Cortex via the packed node format.')
            self.eq(rec.get('fulldoc'), 'Add nodes to the Cortex via the packed node format.')

            # Test the stormpkg apis
            otherpkg = {
                'name': 'foosball',
                'version': '0.0.1',
                'synapse_version': '>=2.8.0,<3.0.0',
            }
            self.none(await proxy.addStormPkg(otherpkg))
            pkgs = await proxy.getStormPkgs()
            self.len(1, pkgs)
            self.eq(pkgs, [otherpkg])
            pkg = await proxy.getStormPkg('foosball')
            self.eq(pkg, otherpkg)
            self.none(await proxy.delStormPkg('foosball'))
            pkgs = await proxy.getStormPkgs()
            self.len(0, pkgs)
            with self.raises(s_exc.NoSuchPkg):
                await proxy.delStormPkg('foosball')

            self.none(await core._delStormPkg('foosball'))

            # This segfaults in regex < 2022.9.11
            query = '''test:str~="(?(?<=A)|(?(?![^B])C|D))"'''
            msgs = await core.stormlist(query)

            # test reqValidStorm
            self.true(await proxy.reqValidStorm('test:str=test'))
            self.true(await proxy.reqValidStorm('1.2.3.4 | spin', {'mode': 'lookup'}))
            self.true(await proxy.reqValidStorm('1.2.3.4 | spin', {'mode': 'autoadd'}))
            with self.raises(s_exc.BadSyntax):
                await proxy.reqValidStorm('1.2.3.4 ')
            with self.raises(s_exc.BadSyntax):
                await proxy.reqValidStorm('| 1.2.3.4 ', {'mode': 'lookup'})
            with self.raises(s_exc.BadSyntax):
                await proxy.reqValidStorm('| 1.2.3.4', {'mode': 'autoadd'})

            # test isValidStorm
            ok, info = await proxy.isValidStorm('test:str=test')
            self.true(ok)
            self.eq(info, {})

            ok, info = await proxy.isValidStorm('1.2.3.4 | spin', {'mode': 'lookup'})
            self.true(ok)
            self.eq(info, {})

            ok, info = await proxy.isValidStorm('1.2.3.4 | spin', {'mode': 'autoadd'})
            self.true(ok)
            self.eq(info, {})

            ok, info = await proxy.isValidStorm('1.2.3.4 ')
            self.false(ok)
            self.eq(info[0], 'BadSyntax')
            self.isin('mesg', info[1])

            ok, info = await proxy.isValidStorm('| 1.2.3.4 ', {'mode': 'lookup'})
            self.false(ok)
            self.eq(info[0], 'BadSyntax')

            ok, info = await proxy.isValidStorm('| 1.2.3.4', {'mode': 'autoadd'})
            self.false(ok)
            self.eq(info[0], 'BadSyntax')

            ok, info = await proxy.isValidStorm(12345678)
            self.false(ok)
            self.eq(info[0], 'TypeError')

    async def test_stormcmd(self):

        async with self.getTestCoreAndProxy() as (realcore, core):

            await realcore.nodes('[ inet:user=visi inet:user=whippit ]')

            self.eq(2, await core.count('inet:user'))

            # test cmd as last text syntax
            self.eq(1, await core.count('inet:user | limit 1'))

            self.eq(1, await core.count('inet:user | limit 1      '))

            # test cmd and trailing pipe and whitespace syntax
            self.eq(2, await core.count('inet:user | limit 10 | [ +#foo.bar ]'))
            self.eq(1, await core.count('inet:user | limit 10 | +inet:user=visi'))

            # test invalid option syntax
            msgs = await alist(core.storm('inet:user | limit --woot'))
            self.printed(msgs, 'Usage: limit [options] <count>')
            self.len(0, [m for m in msgs if m[0] == 'node'])

            oldverpkg = {
                'name': 'versionfail',
                'version': (0, 0, 1),
                'synapse_version': '>=1337.0.0,<2000.0.0',
                'commands': ()
            }

            with self.raises(s_exc.BadVersion):
                await core.addStormPkg(oldverpkg)

            oldverpkg = {
                'name': 'versionfail',
                'version': (0, 0, 1),
                'synapse_version': '>=1337.0.0,<2000.0.0',
                'commands': ()
            }

            with self.raises(s_exc.BadVersion):
                await core.addStormPkg(oldverpkg)

            oldverpkg = {
                'name': 'versionfail',
                'version': (0, 0, 1),
                'synapse_version': '>=0.0.1,<2.0.0',
                'commands': ()
            }

            with self.raises(s_exc.BadVersion):
                await core.addStormPkg(oldverpkg)

            noverpkg = {
                'name': 'nomin',
                'version': (0, 0, 1),
                'commands': ()
            }

            await core.addStormPkg(noverpkg)

            badcmdpkg = {
                'name': 'badcmd',
                'version': (0, 0, 1),
                'commands': ({
                    'name': 'invalidCMD',
                    'descr': 'test command',
                    'storm': '',
                },)
            }

            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(badcmdpkg)

            with self.raises(s_exc.BadArg):
                await s_common.aspin(core.storm(None))

    async def test_onsetdel(self):

        arg_hit = {}

        async def test_cb(node, oldv):
            arg_hit['hit'] = (node, oldv)

        async with self.getTestCore() as core:
            core.model.prop('test:str:hehe').onSet(test_cb)

            nodes = await core.nodes('[test:str=hi :hehe=haha]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('hehe'), 'haha')
            self.eq(node, arg_hit['hit'][0])
            self.none(arg_hit['hit'][1])

            arg_hit.clear()
            nodes = await core.nodes('test:str=hi [:hehe=weee]')
            self.len(1, nodes)
            node = nodes[0]

            self.eq(node.get('hehe'), 'weee')
            self.eq(node, arg_hit['hit'][0])
            self.eq(arg_hit['hit'][1], 'haha')

            arg_hit.clear()
            core.model.prop('test:str:hehe').onDel(test_cb)

            nodes = await core.nodes('test:str=hi [-:hehe]')
            self.len(1, nodes)
            node = nodes[0]
            self.none(node.get('hehe'))
            self.eq(node, arg_hit['hit'][0])
            self.eq(arg_hit['hit'][1], 'weee')

    async def test_storm_logging(self):
        async with self.getTestCoreAndProxy() as (realcore, core):
            view = await core.callStorm('return( $lib.view.get().iden )')
            self.nn(view)

            # Storm logging
            with self.getLoggerStream('synapse.storm') as stream:
                await alist(core.storm('help ask'))
                await stream.expect('Executing storm query {help ask} as [root]', timeout=4)

            mesg = 'Executing storm query {help foo} as [root]'
            with self.getLoggerStream('synapse.storm') as stream:
                await alist(core.storm('help foo', opts={'show': ('init', 'fini', 'print',)}))
                await stream.expect(mesg, timeout=4)

            mesg = stream.jsonlines()[0]
            self.eq(mesg['params'].get('view'), view)
            self.eq(mesg['params'].get('text'), 'help foo')
            self.eq(mesg['username'], 'root')

            udef = await core.addUser('foouser', )
            await core.setUserAdmin(udef.get('iden'), True)
            asfoo = {'user': udef.get('iden')}

            with self.getLoggerStream('synapse.storm') as stream:
                await alist(core.storm('help ask', opts=asfoo))

            mesg = stream.jsonlines()[0]
            self.eq(mesg['params'].get('view'), view)
            self.eq(mesg['params'].get('text'), 'help ask')
            self.eq(mesg['username'], 'foouser')

            q = '[test:str=hehe] [test:int=$node.value()]'
            with self.getLoggerStream('synapse.lib.view') as stream:
                await alist(core.storm(q, opts=asfoo))
            msgs = stream.jsonlines()
            emsg = [m for m in msgs if 'Error during storm execution' in m.get('message')][0]
            self.eq(emsg['params'].get('view'), view)
            self.eq(emsg['params'].get('text'), q)
            self.eq(emsg['username'], 'foouser')

    async def test_strict(self):

        async with self.getTestCore() as core:

            async with await core.snap() as snap:

                node = await snap.addNode('test:str', 'foo')

                with self.raises(s_exc.NoSuchProp):
                    await node.set('newpnewp', 10)

                with self.raises(s_exc.BadTypeValu):
                    await node.set('tick', (20, 30))

                # FIXME Snap.strict manipulation, remove in 3.0.0
                snap.strict = False
                self.none(await snap.addNode('test:str', s_common.novalu))

                self.false(await node.set('newpnewp', 10))
                self.false(await node.set('tick', (20, 30)))

    async def test_getcoremods(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            self.nn(core.getCoreMod('synapse.tests.utils.TestModule'))

            # Ensure that the module load creates a node.
            self.len(1, await core.nodes('meta:source=8f1401de15918358d5247e21ca29a814'))

            mods = dict(await prox.getCoreMods())

            conf = mods.get('synapse.tests.utils.TestModule')
            self.nn(conf)
            self.eq(conf.get('key'), 'valu')

    async def test_storm_mustquote(self):

        async with self.getTestCore() as core:
            await core.nodes('[ inet:ipv4=1.2.3.4 ]')
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4|limit 20'))

    async def test_storm_cmdname(self):

        class Bork:
            name = 'foo:bar'

        class Bawk:
            name = '.foobar'

        async with self.getTestCore() as core:

            with self.raises(s_exc.BadCmdName):
                core.addStormCmd(Bork)

            with self.raises(s_exc.BadCmdName):
                core.addStormCmd(Bawk)

    async def test_storm_comment(self):

        async with self.getTestCore() as core:

            text = '''
            /* A
               multiline
               comment */
            [ inet:ipv4=1.2.3.4 ] // this is a comment
            // and this too...

            switch $foo {

                // The bar case...

                bar: {
                    [ +#hehe.haha ]
                }

                /*
                   The
                   baz
                   case
                */
                'baz faz': {}
            }
            '''
            opts = {'vars': {'foo': 'bar'}}
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ipv4', 0x01020304))
            self.nn(nodes[0].getTag('hehe.haha'))

    async def test_storm_contbreak(self):

        async with self.getTestCore() as core:

            text = '''
            for $foo in $foos {

                [ inet:ipv4=1.2.3.4 ]

                switch $foo {
                    bar: { [ +#ohai ] break }
                    baz: { [ +#visi ] continue }
                }

                [ inet:ipv4=5.6.7.8 ]

                [ +#hehe ]
            }
            '''
            opts = {'vars': {'foos': ['baz', 'baz']}}
            await core.nodes(text, opts=opts)

            nodes = await core.nodes('inet:ipv4')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('visi'))
            self.none(nodes[0].getTag('hehe'))

            await core.nodes('inet:ipv4 | delnode')

            opts = {'vars': {'foos': ['bar', 'bar']}}
            await core.nodes(text, opts=opts)

            nodes = await core.nodes('inet:ipv4')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('ohai'))
            self.none(nodes[0].getTag('hehe'))

            await core.nodes('inet:ipv4 | delnode')

            opts = {'vars': {'foos': ['lols', 'lulz']}}
            await core.nodes(text, opts=opts)

            nodes = await core.nodes('inet:ipv4')
            for node in nodes:
                self.nn(node.getTag('hehe'))

            # Break and Continue cannot cross function boundaries and will instead raise a catchable StormRuntimeError
            keywords = ('break', 'continue')
            base_func_q = '''
            function inner(v) {
                if ( $v = 2 ) {
                    KEYWORD
                }
                return ( $v )
            }
            $N = (5)

            for $valu in $lib.range($N) {
                $lib.print(`{$inner($valu)}/{$N}`)
            }
            '''
            func_catch_q = '''
            function inner(v) {
                if ( $v = 2 ) {
                    KEYWORD
                }
                return ( $v )
            }
            $N = (5)
            try {
                for $valu in $lib.range($N) {
                    $lib.print(`{$inner($valu)}/{$N}`)
                }
            } catch StormRuntimeError as err {
                $lib.print(`caught: {$err.mesg}`)
            }
            '''
            for keyword in keywords:
                q = base_func_q.replace('KEYWORD', keyword)
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1/5', msgs)
                self.stormNotInPrint('2/5', msgs)
                self.stormIsInErr(f'function inner - Loop control statement "{keyword}" used outside of a loop.',
                                  msgs)

                q = func_catch_q.replace('KEYWORD', keyword)
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1/5', msgs)
                self.stormNotInPrint('2/5', msgs)
                self.stormIsInPrint(f'function inner - Loop control statement "{keyword}" used outside of a loop.',
                                    msgs)

            # The toplevel use of the keywords will convert them into StormRuntimeError in the message stream
            # but prevent them from being caught.
            base_top_q = '''
            $N = (5)
            for $j in $lib.range($N) {
                if ($j = 2) { break }
                $lib.print(`{$j}/{$N}`)
            }
            if ($j = 2) {
                KEYWORD
            }
            '''
            top_catch_q = '''
            $N = (5)
            for $j in $lib.range($N) {
                if ($j = 2) { break }
                $lib.print(`{$j}/{$N}`)
            }
            try {
                if ($j = 2) {
                    KEYWORD
                }
            } catch StormRuntimeError as err {
                $lib.print(`caught: {$err.mesg}`)
            }
            '''
            for keyword in keywords:
                q = base_top_q.replace('KEYWORD', keyword)
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1/5', msgs)
                self.stormNotInPrint('2/5', msgs)
                self.stormIsInErr(f'Loop control statement "{keyword}" used outside of a loop.',
                                  msgs)
                errname = [m[1][0] for m in msgs if m[0] == 'err'][0]
                self.eq(errname, 'StormRuntimeError')

                q = top_catch_q.replace('KEYWORD', keyword)
                msgs = await core.stormlist(q)
                self.stormIsInPrint('1/5', msgs)
                self.stormNotInPrint('2/5', msgs)
                self.stormIsInErr(f'Loop control statement "{keyword}" used outside of a loop.',
                                    msgs)
                errname = [m[1][0] for m in msgs if m[0] == 'err'][0]
                self.eq(errname, 'StormRuntimeError')

    async def test_storm_varcall(self):

        async with self.getTestCore() as core:

            text = '''
            for $foo in $foos {

                ($fqdn, $ipv4) = $foo.split("|")

                [ inet:dns:a=($fqdn, $ipv4) ]
            }
            '''
            opts = {'vars': {'foos': ['vertex.link|1.2.3.4']}}
            await core.nodes(text, opts=opts)
            self.len(1, await core.nodes('inet:dns:a=(vertex.link,1.2.3.4)'))

    async def test_storm_dict_deref(self):

        async with self.getTestCore() as core:

            text = '''
            [ test:int=$hehe.haha ]
            '''
            opts = {'vars': {'hehe': {'haha': 20}}}
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 20)

            text = '''
            $a=({'foo': 'bar'})
            $b=({'baz': 'foo'})
            [ test:str=$a.`{$b.baz}` ]
            '''
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'bar')

            text = '''
            $a=({'foo': 'cool'})
            $b=({'baz': 'foo'})
            [ test:str=$a.($b.baz) ]
            '''
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'cool')

            text = '''
            $foo = ({})
            $bar=({'baz': 'buzz'})
            $foo.`{$bar.baz}` = fuzz
            [ test:str=$foo.buzz ]
            '''
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'fuzz')

            text = '''
            $foo = ({})
            $bar=({'baz': 'fuzz'})
            $foo.($bar.baz) = buzz
            [ test:str=$foo.fuzz ]
            '''
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'buzz')

            self.eq('BAZ', await core.callStorm("$foo=({'bar': 'baz'}) return($foo.('bar').upper())"))
            self.eq('BAZ', await core.callStorm("$foo=({'bar': 'baz'}) return($foo.$('bar').upper())"))
            self.eq('BAZ', await core.callStorm("return(({'bar': 'baz'}).('bar').upper())"))
            self.eq('BAZ', await core.callStorm("return(({'bar': 'baz'}).$('bar').upper())"))
            self.eq('BAZ', await core.callStorm("return((({'bar': 'baz'}).('bar').upper()))"))
            self.eq('BAZ', await core.callStorm("return((({'bar': 'baz'}).$('bar').upper()))"))

            # setitem and deref both toprim the key
            text = '''
            $x = ({})
            $y = (1.23)
            $x.$y = "foo"
            for ($k, $v) in $x { return(($k, $x.$k)) }
            '''
            self.eq((1.23, 'foo'), await core.callStorm(text))

            # constructor also toprims all keys
            text = '''
            $y = (1.23)
            $x = ({
                $y: "foo"
            })
            for ($k, $v) in $x { return(($k, $x.$k)) }
            '''
            self.eq((1.23, 'foo'), await core.callStorm(text))

            text = '''
            $y=$lib.null [ inet:fqdn=foo.com ] $y=$node spin |
            $x = ({
                "cool": {
                    $y: "foo"
                }
            })
            for ($k, $v) in $x {
                for ($k2, $v2) in $v {
                    return(($k2, $x.$k.$k2))
                }
            }
            '''
            self.eq(('foo.com', 'foo'), await core.callStorm(text))

            # using a mutable key raises an exception
            text = '''
            $x = ({})
            $y = ([(1.23)])
            $x.$y = "foo"
            '''
            with self.raises(s_exc.BadArg):
                await core.nodes(text)

            text = '''
            $y = ([(1.23)])
            $x = ({
                $y: "foo"
            })
            '''
            with self.raises(s_exc.BadArg):
                await core.nodes(text)

    async def test_storm_varlist_compute(self):

        async with self.getTestCore() as core:

            text = '''
                [ test:str=foo .seen=(2014,2015) ]
                ($tick, $tock) = .seen
                [ test:int=$tick ]
                +test:int
            '''
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 1388534400000)

    async def test_storm_selfrefs(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ inet:fqdn=woot.com ] -> *')

            self.len(1, nodes)
            self.eq('com', nodes[0].ndef[1])

            await core.nodes('inet:fqdn=woot.com | delnode')

            self.len(0, await core.nodes('inet:fqdn=woot.com'))

    async def test_storm_addnode_runtsafe(self):

        async with self.getTestCore() as core:
            # test adding nodes from other nodes output
            q = '[ inet:fqdn=woot.com inet:fqdn=vertex.link ] [ inet:user = :zone ] +inet:user'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            ndefs = list(sorted([n.ndef for n in nodes]))
            self.eq(ndefs, (('inet:user', 'vertex.link'), ('inet:user', 'woot.com')))

    async def test_storm_subgraph(self):

        async with self.getTestCore() as core:

            await core.nodes('[ inet:ipv4=1.2.3.4 :asn=20 ]')
            await core.nodes('[ inet:dns:a=(woot.com, 1.2.3.4) +#yepr ]')
            await core.nodes('[ inet:dns:a=(vertex.link, 5.5.5.5) +#nope ]')

            rules = {

                'degrees': 2,

                'pivots': [],

                'filters': ['-#nope'],

                'forms': {

                    'inet:fqdn': {
                        'pivots': ['<- *', '-> *'],
                        'filters': ['-inet:fqdn:issuffix=1'],
                    },

                    'syn:tag': {
                        'pivots': ['-> *'],
                    },

                    '*': {
                        'pivots': ['-> #'],
                    },

                }
            }

            def checkGraph(seeds, alldefs):
                # our TLDs should be omits
                self.len(2, seeds)
                self.len(4, alldefs)

                self.isin(('inet:fqdn', 'woot.com'), seeds)
                self.isin(('inet:fqdn', 'vertex.link'), seeds)

                self.nn(alldefs.get(('syn:tag', 'yepr')))
                self.nn(alldefs.get(('inet:dns:a', ('woot.com', 0x01020304))))

                self.none(alldefs.get(('inet:asn', 20)))
                self.none(alldefs.get(('syn:tag', 'nope')))
                self.none(alldefs.get(('inet:dns:a', ('vertex.link', 0x05050505))))

            seeds = []
            alldefs = {}

            async with await core.snap() as snap:
                async for node, path in snap.storm('inet:fqdn', opts={'graph': rules}):

                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            checkGraph(seeds, alldefs)

            rules['name'] = 'foo'
            iden = await core.callStorm('return($lib.graph.add($rules).iden)', opts={'vars': {'rules': rules}})

            gdef = await core.addStormGraph(rules)
            iden2 = gdef['iden']

            mods = {
                'name': 'bar',
                'desc': 'foorules',
                'refs': True,
                'edges': False,
                'forms': {},
                'pivots': ['<(seen)- meta:source'],
                'degrees': 3,
                'filters': ['+#nope'],
                'filterinput': False,
                'yieldfiltered': True
            }

            await core.callStorm('$lib.graph.mod($iden, $info)', opts={'vars': {'iden': iden2, 'info': mods}})

            q = '$lib.graph.mod($iden, ({"iden": "foo"}))'
            with self.raises(s_exc.BadArg):
                await core.callStorm(q, opts={'vars': {'iden': iden2}})

            gdef['scope'] = 'power-up'
            gdef['power-up'] = 'newp'
            with self.raises(s_exc.SynErr):
                await core._addStormGraph(gdef)

            gdef = await core.callStorm('return($lib.graph.get($iden))', opts={'vars': {'iden': iden}})
            self.eq(gdef['name'], 'foo')
            self.eq(gdef['creator'], core.auth.rootuser.iden)

            gdefs = await core.callStorm('return($lib.graph.list())')
            self.len(2, gdefs)
            self.eq(gdefs[0]['name'], 'bar')
            self.eq(gdefs[0]['creator'], core.auth.rootuser.iden)
            self.eq(gdefs[1]['name'], 'foo')
            self.eq(gdefs[1]['creator'], core.auth.rootuser.iden)

            seeds = []
            alldefs = {}
            async with await core.snap() as snap:

                async for node, path in snap.storm('inet:fqdn $lib.graph.activate($iden)', opts={'vars': {'iden': iden}}):

                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            checkGraph(seeds, alldefs)

            seeds = []
            alldefs = {}
            async with await core.snap() as snap:

                async for node, path in snap.storm('inet:fqdn', opts={'graph': iden}):

                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            checkGraph(seeds, alldefs)

            # now do the same options via the command...
            text = '''
                inet:fqdn | graph
                                --degrees 2
                                --filter { -#nope }
                                --pivot {}
                                --form-pivot inet:fqdn {<- * | limit 20}
                                --form-pivot inet:fqdn {-> * | limit 20}
                                --form-filter inet:fqdn {-inet:fqdn:issuffix=1}
                                --form-pivot syn:tag {-> *}
                                --form-pivot * {-> #}
            '''

            seeds = []
            alldefs = {}

            async with await core.snap() as snap:

                async for node, path in snap.storm(text):

                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            checkGraph(seeds, alldefs)

            # filterinput=false behavior
            rules['filterinput'] = False
            seeds = []
            alldefs = {}
            async with await core.snap() as snap:
                async for node, path in snap.storm('inet:fqdn', opts={'graph': rules}):

                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            # our TLDs are no longer omits
            self.len(4, seeds)
            self.len(6, alldefs)
            self.isin(('inet:fqdn', 'com'), seeds)
            self.isin(('inet:fqdn', 'link'), seeds)
            self.isin(('inet:fqdn', 'woot.com'), seeds)
            self.isin(('inet:fqdn', 'vertex.link'), seeds)

            # yieldfiltered = True
            rules.pop('filterinput', None)
            rules['yieldfiltered'] = True

            seeds = []
            alldefs = {}
            async with await core.snap() as snap:
                async for node, path in snap.storm('inet:fqdn', opts={'graph': rules}):

                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            # The tlds are omitted, but since we are yieldfiltered=True,
            # we still get the seeds. We also get an inet:dns:a node we
            # previously omitted.
            self.len(4, seeds)
            self.len(7, alldefs)
            self.isin(('inet:dns:a', ('vertex.link', 84215045)), alldefs)

            # refs
            rules = {
                'degrees': 2,
                'refs': True,
            }

            seeds = []
            alldefs = {}
            async with await core.snap() as snap:
                async for node, path in snap.storm('inet:dns:a:fqdn=woot.com',
                                                   opts={'graph': rules}):
                    if path.metadata.get('graph:seed'):
                        seeds.append(node.ndef)

                    alldefs[node.ndef] = path.metadata.get('edges')

            self.len(1, seeds)
            self.len(5, alldefs)
            # We did make it automatically away 2 degrees with just model refs
            self.eq({('inet:dns:a', ('woot.com', 16909060)),
                     ('inet:fqdn', 'woot.com'),
                     ('inet:ipv4', 16909060),
                     ('inet:fqdn', 'com'),
                     ('inet:asn', 20)}, set(alldefs.keys()))

            # Construct a test that encounters nodes which are already
            # in the to-do queue. This is mainly a coverage test.
            q = '[inet:ipv4=0 inet:ipv4=1 inet:ipv4=2 :asn=1138 +#deathstar]'
            await core.nodes(q)

            q = '#deathstar | graph --degrees 2 --refs'
            ndefs = set()
            async with await core.snap() as snap:
                async for node, path in snap.storm(q):
                    ndefs.add(node.ndef)
            self.isin(('inet:asn', 1138), ndefs)

            # Runtsafety test
            q = '[ test:int=1 ]  | graph --degrees $node.value()'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            opts = {'vars': {'iden': iden, 'iden2': iden2}}
            q = '''
            function acti() {
                $lib.graph.activate($iden)
                return($lib.graph.get())
            }
            return($acti().iden)'''

            self.eq(iden, await core.callStorm(q, opts=opts))
            self.none(await core.callStorm('return($lib.graph.get())'))

            otherpkg = {
                'name': 'graph.powerup',
                'version': '0.0.1',
                'graphs': [{'name': 'testgraph'}]
            }
            await core.addStormPkg(otherpkg)

            visi = await core.auth.addUser('visi')
            uopts = dict(opts)
            uopts['user'] = visi.iden
            opts['vars']['useriden'] = visi.iden

            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.graph.del($iden2)', opts=uopts)

            await core.nodes('$lib.graph.grant($iden2, users, $useriden, 3)', opts=opts)

            await core.nodes('$lib.graph.mod($iden2, ({"name": "newname"}))', opts=uopts)
            gdef = await core.callStorm('return($lib.graph.get($iden2))', opts=opts)
            self.eq(gdef['name'], 'newname')

            await core.nodes('$lib.graph.revoke($iden2, users, $useriden)', opts=opts)
            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.graph.mod($iden2, ({"name": "newp"}))', opts=uopts)

            await core.nodes('$lib.graph.grant($iden2, users, $useriden, 3)', opts=opts)
            await core.nodes('$lib.graph.del($iden2)', opts=uopts)

            self.len(2, await core.callStorm('return($lib.graph.list())', opts=opts))

            q = '$lib.graph.del($lib.guid(graph.powerup, testgraph))'
            with self.raises(s_exc.AuthDeny):
                await core.nodes(q)

            await core.callStorm('pkg.del graph.powerup')
            await core.callStorm('return($lib.graph.del($iden))', opts={'vars': {'iden': iden}})

            gdefs = await core.callStorm('return($lib.graph.list())')
            self.len(0, gdefs)

            with self.raises(s_exc.NoSuchIden):
                await core.nodes('$lib.graph.del(foo)')

            with self.raises(s_exc.NoSuchIden):
                await core.nodes('$lib.graph.get(foo)')

            with self.raises(s_exc.NoSuchIden):
                await core.nodes('$lib.graph.activate(foo)')

            with self.raises(s_exc.NoSuchIden):
                await core.delStormGraph('foo')

            q = '$lib.graph.add(({"name": "foo", "forms": {"newp": {}}}))'
            with self.raises(s_exc.NoSuchForm):
                await core.nodes(q)

            iden = await core.callStorm('''
                $rules = ({
                    "name": "graph proj",
                    "forms": {
                        "biz:deal": {
                            "pivots": [" --> *", " <-- *"],
                        },
                        "pol:country": {
                            "pivots": ["--> *", "<-- *"],
                            "filters": ["-file:bytes"]
                        },
                        "*": {
                            "pivots": ["-> #"]
                        }
                    },
                })
                return($lib.graph.add($rules).iden)
            ''')

            guids = {
                'race': 'cdd9e140d78830fb46d880dd36b62961',
                'biz': 'c5352253cb13545205664e088ad210f0',
                'orgA': '2e5dcdb52552ca22fa7996158588ea01',
                'orgB': '9ea20ce1375d0ff0d16acfe807289a95',
                'pol': '111e3b57f9bbf973febe74b1e98e89f8'
            }

            await core.callStorm('''[
                (pol:country=$pol
                    :name="some government"
                    :flag=fd0a257397ee841ccd3b6ba76ad59c70310fd402ea3c9392d363f754ddaa67b5
                    <(running)+ { [ pol:race=$race ] }
                    +#some.stuff)
                (ou:org=$orgA
                   :url=https://foo.bar.com/wat.html)
                (ou:org=$orgB
                   :url=https://neato.burrito.org/stuff.html
                   +#rep.stuff)
                (biz:deal=$biz
                    :buyer:org=$orgA
                    :seller:org=$orgB
                    <(seen)+ { pol:country=$pol })
            ]''', opts={'vars': guids})

            nodes = await core.nodes('biz:deal | $lib.graph.activate($iden)', opts={'vars': {'iden': iden}})
            self.len(4, nodes)
            ndefs = set([n.ndef for n in nodes])
            self.eq(ndefs, set([
                ('biz:deal', guids['biz']),
                ('ou:org', guids['orgA']),
                ('ou:org', guids['orgB']),
                ('pol:country', guids['pol']),
            ]))

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                visi = await core.auth.addUser('visi')
                opts = {'user': visi.iden}

                await core.addStormPkg(otherpkg)
                await core.nodes('$lib.graph.add(({"name": "foo"}))', opts=opts)
                await core.nodes('$lib.graph.add(({"name": "bar"}))')
                self.len(3, await core.callStorm('return($lib.graph.list())', opts=opts))

            async with self.getTestCore(dirn=dirn) as core:
                self.len(3, await core.callStorm('return($lib.graph.list())', opts=opts))

                gdef = await core.callStorm('return($lib.graph.add(({"name": "nodef"})))')
                self.eq(1, gdef['permissions']['default'])

                gdef = await core.callStorm('return($lib.graph.add(({"name": "def", "permissions": {"default": 0}})))')
                self.eq(0, gdef['permissions']['default'])

    async def test_graph_projection_query_validation(self):
        async with self.getTestCore() as core:
            valid = {
                'name': 'valid',
                'forms': {
                    'inet:fqdn': {
                        'pivots': ['<- *'],
                        'filters': []
                    }
                }
            }

            self.nn(await core.addStormGraph(valid))

            bad_form_pivot = {
                'name': 'bad form pivot',
                'forms': {
                    'inet:fqdn': {
                        'pivots': ['<- * |||'],
                        'filters': []
                    }
                }
            }

            with self.raises(s_exc.BadSyntax):
                await core.addStormGraph(bad_form_pivot)

            bad_form_filter = {
                'name': 'bad form filter',
                'forms': {
                    'inet:fqdn': {
                        'pivots': [],
                        'filters': ['+++:wat']
                    }
                }
            }

            with self.raises(s_exc.BadSyntax):
                await core.addStormGraph(bad_form_filter)

            bad_global_filter = {
                'name': 'bad global filter',
                'filters': ['+++:wat']
            }

            with self.raises(s_exc.BadSyntax):
                await core.addStormGraph(bad_global_filter)

            bad_global_pivot = {
                'name': 'bad global pivot',
                'pivots': ['-> * |||']
            }

            with self.raises(s_exc.BadSyntax):
                await core.addStormGraph(bad_global_pivot)

    async def test_storm_two_level_assignment(self):
        async with self.getTestCore() as core:
            q = '$foo=baz $bar=$foo [test:str=$bar]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('baz', nodes[0].ndef[1])

    async def test_storm_quoted_variables(self):
        async with self.getTestCore() as core:
            q = '$"my var"=baz $bar=$"my var" [test:str=$bar]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('baz', nodes[0].ndef[1])

            q = '$d = ({"field 1": "foo", "field 2": "bar"}) [test:str=$d.\'field 1\']'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('foo', nodes[0].ndef[1])

            q = '($"a", $"#", $c) = (1, 2, 3) [test:str=$"#"]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('2', nodes[0].ndef[1])

    async def test_storm_lib_custom(self):

        async with self.getTestCore() as core:
            # Test the registered function from test utils
            q = '[ ps:person="*" :name = $lib.test.beep(loud) ]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('a loud beep!', nodes[0].get('name'))

            q = '$test = $lib.test.beep(test) [test:str=$test]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('A test beep!', nodes[0].ndef[1])

            # Regression:  variable substitution in function raises exception
            q = '$foo=baz $test = $lib.test.beep($foo) [test:str=$test]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('A baz beep!', nodes[0].ndef[1])

            q = 'return ( $lib.test.someargs(hehe, bar=haha, faz=wow) )'
            valu = await core.callStorm(q)
            self.eq(valu, 'A hehe beep which haha the wow!')

    async def test_storm_type_node(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[ ps:person="*" edge:has=($node, (inet:fqdn,woot.com)) ]')
            self.len(2, nodes)
            self.eq('edge:has', nodes[0].ndef[0])

            nodes = await core.nodes('[test:str=test] [ edge:refs=($node,(test:int, 1234)) ] -test:str')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], (('test:str', 'test'), ('test:int', 1234)))

            nodes = await core.nodes('test:int=1234 [test:str=$node.value()] -test:int')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', '1234'))

            nodes = await core.nodes('test:int=1234 [test:str=$node.form()] -test:int')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test:int'))

    async def test_storm_subq_size(self):

        async with self.getTestCore() as core:

            await core.nodes('[ inet:dns:a=(woot.com, 1.2.3.4) inet:dns:a=(vertex.link, 1.2.3.4) ]')

            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }=0 )'))

            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }=2 )'))
            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }=3 )'))

            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }!=2 )'))
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }!=3 )'))

            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }>=1 )'))
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }>=2 )'))
            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }>=3 )'))

            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }<=1 )'))
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }<=2 )'))
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +( { -> inet:dns:a }<=3 )'))

            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +{ -> inet:dns:a } < 2 '))
            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +{ -> inet:dns:a } < 3 '))

            self.len(1, await core.nodes('inet:ipv4=1.2.3.4 +{ -> inet:dns:a } > 1 '))
            self.len(0, await core.nodes('inet:ipv4=1.2.3.4 +{ -> inet:dns:a } > 2 '))

            with self.raises(s_exc.NoSuchCmpr) as cm:
                await core.nodes('inet:ipv4=1.2.3.4 +{ -> inet:dns:a } @ 2')

            await core.nodes('[ risk:attack=* +(foo)> {[ test:str=foo ]} ]')
            await core.nodes('[ risk:attack=* +(foo)> {[ test:str=bar ]} ]')

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } = 1 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack -{ -(foo)> * $valu=$node.value() } = 2 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } > 0 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack -{ -(foo)> * $valu=$node.value() } > 1 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } >= 1 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack -{ -(foo)> * $valu=$node.value() } >= 2 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } < 2 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack -{ -(foo)> * $valu=$node.value() } < 1 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } <= 1 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack -{ -(foo)> * $valu=$node.value() } <= 0 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack +{ -(foo)> * $valu=$node.value() } != 0 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

            q = 'risk:attack -{ -(foo)> * $valu=$node.value() } != 1 $lib.print($valu)'
            msgs = await core.stormlist(q)
            self.sorteq([m[1]['mesg'] for m in msgs if m[0] == 'print'], ['foo', 'bar'])

    async def test_cortex_in(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[test:str=a test:str=b test:str=c]')
            self.len(3, nodes)

            self.len(0, await core.nodes('test:str*in=()'))
            self.len(0, await core.nodes('test:str*in=(d,)'))
            self.len(2, await core.nodes('test:str*in=(a, c)'))
            self.len(1, await core.nodes('test:str*in=(a, d)'))
            self.len(3, await core.nodes('test:str*in=(a, b, c)'))

            self.len(0, await core.nodes('test:str +test:str*in=()'))
            self.len(0, await core.nodes('test:str +test:str*in=(d,)'))
            self.len(2, await core.nodes('test:str +test:str*in=(a, c)'))
            self.len(1, await core.nodes('test:str +test:str*in=(a, d)'))
            self.len(3, await core.nodes('test:str +test:str*in=(a, b, c)'))

    async def test_runt(self):
        async with self.getTestCore() as core:

            # Ensure that lifting by form/prop/values works.
            nodes = await core.nodes('test:runt')
            self.len(4, nodes)

            nodes = await core.nodes('test:runt.created')
            self.len(4, nodes)

            nodes = await core.nodes('test:runt:tick=2010')
            self.len(2, nodes)

            nodes = await core.nodes('test:runt:tick=2001')
            self.len(1, nodes)

            nodes = await core.nodes('test:runt:tick=2019')
            self.len(0, nodes)

            nodes = await core.nodes('test:runt:lulz="beep.sys"')
            self.len(1, nodes)

            nodes = await core.nodes('test:runt:lulz')
            self.len(2, nodes)

            nodes = await core.nodes('test:runt:tick=$foo', {'vars': {'foo': '2010'}})
            self.len(2, nodes)

            # Ensure that non-equality based lift comparators for the test runt nodes work.
            nodes = await core.nodes('test:runt~="b.*"')
            self.len(3, nodes)

            nodes = await core.nodes('test:runt:tick*range=(1999, 2001)')
            self.len(1, nodes)

            # Ensure that a lift by a universal property doesn't lift a runt node
            # accidentally.
            nodes = await core.nodes('.created')
            self.ge(len(nodes), 1)
            self.notin('test:ret', {node.ndef[0] for node in nodes})

            # Ensure we can do filter operations on runt nodes
            nodes = await core.nodes('test:runt +:tick*range=(1999, 2003)')
            self.len(1, nodes)

            nodes = await core.nodes('test:runt -:tick*range=(1999, 2003)')
            self.len(3, nodes)

            # Ensure we can pivot to/from runt nodes
            nodes = await core.nodes('[test:str=beep.sys]')
            self.len(1, nodes)

            nodes = await core.nodes('test:runt :lulz -> test:str')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'beep.sys'))

            nodes = await core.nodes('test:str -> test:runt:lulz')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:runt', 'beep'))

            # Lift by ndef/iden/opts does not work since runt support is not plumbed
            # into any caching which those lifts perform.
            ndef = ('test:runt', 'blah')
            iden = '15e33ccff08f9f96b5cea9bf0bcd2a55a96ba02af87f8850ba656f2a31429224'
            nodes = await core.nodes(f'iden {iden}')
            self.len(0, nodes)

            nodes = await core.nodes('', {'idens': [iden]})
            self.len(0, nodes)

            nodes = await core.nodes('', {'ndefs': [ndef]})
            self.len(0, nodes)

            # Ensure that add/edit a read-only runt prop fails, whether or not it exists.
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=beep [:tick=3001]')

            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=woah [:tick=3001]')

            # Ensure that we can add/edit secondary props which has a callback.
            nodes = await core.nodes('test:runt=beep [:lulz=beepbeep.sys]')
            self.eq(nodes[0].get('lulz'), 'beepbeep.sys')
            await nodes[0].set('lulz', 'beepbeep.sys')  # We can do no-operation edits
            self.eq(nodes[0].get('lulz'), 'beepbeep.sys')

            # We can set props which were not there previously
            nodes = await core.nodes('test:runt=woah [:lulz=woah.sys]')
            self.eq(nodes[0].get('lulz'), 'woah.sys')

            # A edit may throw an exception due to some prop-specific normalization reason.
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('test:runt=woah [:lulz=no.way]')

            # Setting a property which has no callback or ro fails.
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=woah [:newp=pennywise]')

            # Ensure that delete a read-only runt prop fails, whether or not it exists.
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=beep [-:tick]')

            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=woah [-:tick]')

            # Ensure that we can delete a secondary prop which has a callback.
            nodes = await core.nodes('test:runt=beep [-:lulz]')
            self.none(nodes[0].get('lulz'))

            nodes = await core.nodes('test:runt=woah [-:lulz]')
            self.none(nodes[0].get('lulz'))

            # Deleting a property which has no callback or ro fails.
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=woah [-:newp]')

            # # Ensure that adding tags on runt nodes fails
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=beep [+#hehe]')

            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=beep [-#hehe]')

            # Ensure that adding / deleting test runt nodes fails
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('[test:runt=" oh MY! "]')

            with self.raises(s_exc.IsRuntForm):
                await core.nodes('test:runt=beep | delnode')

            # Sad path for underlying Cortex.runRuntLift
            nodes = await alist(core.runRuntLift('test:newp', 'newp'))
            self.len(0, nodes)

    async def test_cortex_view_invalid(self):

        async with self.getTestCore() as core:

            core.view.invalid = s_common.guid()
            with self.raises(s_exc.NoSuchLayer):
                await core.nodes('[ test:str=foo ]')

            core.view.invalid = None
            self.len(1, await core.nodes('[ test:str=foo ]'))

    async def test_tag_globbing(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('[(test:str=n1 +#foo.bar.baz)] [(test:str=n2 +#foo.bad.baz)] [test:str=n3]')
            self.len(3, nodes)

            # Setup worked correct
            self.len(3, await core.nodes('test:str'))
            self.len(2, await core.nodes('test:str +#foo'))

            # Now test globbing - exact match for *
            self.len(2, await core.nodes('test:str +#*'))
            self.len(1, await core.nodes('test:str -#*'))

            # Now test globbing - single star matches one tag level
            self.len(2, await core.nodes('test:str +#foo.*.baz'))
            self.len(1, await core.nodes('test:str +#*.bad'))
            # Double stars matches a whole lot more!
            self.len(2, await core.nodes('test:str +#foo.**.baz'))
            self.len(1, await core.nodes('test:str +#**.bar.baz'))
            self.len(2, await core.nodes('test:str +#**.baz'))

    async def test_storm_lift_compute(self):
        async with self.getTestCore() as core:
            self.len(2, await core.nodes('[ inet:dns:a=(vertex.link,1.2.3.4) inet:dns:a=(woot.com,5.6.7.8)]'))
            self.len(4, await core.nodes('inet:dns:a inet:fqdn=:fqdn'))

    async def test_cortex_delnode_perms(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')

            await visi.addRule((True, ('node', 'add')))
            await visi.addRule((True, ('node', 'prop', 'set')))
            await visi.addRule((True, ('node', 'tag', 'add')))

            opts = {'user': visi.iden}

            await core.nodes('[ test:cycle0=foo :cycle1=bar ]', opts=opts)
            await core.nodes('[ test:cycle1=bar :cycle0=foo ]', opts=opts)

            await core.nodes('[ test:str=foo +#lol ]', opts=opts)

            # no perms and not elevated...
            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:str=foo | delnode', opts=opts)

            await visi.addRule((True, ('node', 'del')))

            # should still deny because node has tag we can't delete
            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:str=foo | delnode', opts=opts)

            await visi.addRule((True, ('node', 'tag', 'del', 'lol')))

            self.len(0, await core.nodes('test:str=foo | delnode', opts=opts))

            with self.raises(s_exc.CantDelNode):
                await core.nodes('test:cycle0=foo | delnode', opts=opts)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:cycle0=foo | delnode --force', opts=opts)

            await visi.setAdmin(True)

            self.len(0, await core.nodes('test:cycle0=foo | delnode --force', opts=opts))

    async def test_node_repr(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[inet:ipv4=$valu]', opts={'vars': {'valu': 0x01020304}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq('1.2.3.4', node.repr())

            nodes = await core.nodes('[inet:dns:a=(woot.com, 1.2.3.4)]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq('1.2.3.4', node.repr('ipv4'))

    async def test_coverage(self):

        # misc tests to increase code coverage
        async with self.getTestCore() as core:

            node = (('test:str', 'foo'), {})

            await alist(core.addNodes((node,)))

            self.nn(await core.getNodeByNdef(('test:str', 'foo')))
            with self.raises(s_exc.NoSuchForm):
                await core.getNodeByNdef(('test:newp', 'hehe'))

    async def test_cortex_storm_vars(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'foo': '1.2.3.4'}}

            self.len(1, await core.nodes('[ inet:ipv4=$foo ]', opts=opts))
            self.len(1, await core.nodes('$bar=5.5.5.5 [ inet:ipv4=$bar ]'))

            self.len(1, await core.nodes('[ inet:dns:a=(woot.com,1.2.3.4) ]'))

            self.len(2, await core.nodes('inet:dns:a=(woot.com,1.2.3.4) $hehe=:fqdn inet:fqdn=$hehe'))

            self.len(1, await core.nodes('inet:dns:a=(woot.com,1.2.3.4) $hehe=:fqdn +:fqdn=$hehe'))
            self.len(0, await core.nodes('inet:dns:a=(woot.com,1.2.3.4) $hehe=:fqdn -:fqdn=$hehe'))

            self.len(1, await core.nodes('[ test:pivcomp=(hehe,haha) :tick=2015 +#foo=(2014,2016) ]'))
            self.len(1, await core.nodes('test:pivtarg=hehe [ .seen=2015 ]'))

            self.len(1, await core.nodes('test:pivcomp=(hehe,haha) $ticktock=#foo -> test:pivtarg +.seen@=$ticktock'))

            self.len(1, await core.nodes('inet:dns:a=(woot.com,1.2.3.4) [ .seen=(2015,2018) ]'))

            nodes = await core.nodes('inet:dns:a=(woot.com,1.2.3.4) $seen=.seen :fqdn -> inet:fqdn [ .seen=$seen ]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('.seen'), (1420070400000, 1514764800000))

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('inet:dns:a=(woot.com,1.2.3.4) $newp=.newp')

            # Vars can also be provided as tuple
            opts = {'vars': {'foo': ('hehe', 'haha')}}
            self.len(1, await core.nodes('test:pivcomp=$foo', opts=opts))

            # Vars can also be provided as integers
            norm = core.model.type('time').norm('2015')[0]
            opts = {'vars': {'foo': norm}}
            self.len(1, await core.nodes('test:pivcomp:tick=$foo', opts=opts))

    async def test_cortex_nexslogen_off(self):
        '''
        Everything still works when no nexus log is kept
        '''
        conf = {'nexslog:en': False, 'layers:logedits': True}
        async with self.getTestCore(conf=conf) as core:
            self.len(2, await core.nodes('[test:str=foo test:str=bar]'))
            self.len(2, await core.nodes('test:str'))

    async def test_cortex_logedits_off(self):
        '''
        Everything still works when no layer log is kept
        '''
        conf = {'nexslog:en': True, 'layers:logedits': False}
        async with self.getTestCore(conf=conf) as core:
            self.len(2, await core.nodes('[test:str=foo test:str=bar]'))
            self.len(2, await core.nodes('test:str'))

            layr = core.getLayer()
            await self.agenlen(0, layr.syncNodeEdits(0, wait=False))
            await self.agenlen(0, layr.syncNodeEdits2(0, wait=False))
            # We can still generate synthetic edits though
            ndedits = await alist(layr.iterLayerNodeEdits())
            self.gt(len(ndedits), 0)

            self.eq(0, await layr.getEditIndx())

    async def test_cortex_layer_settings(self):
        '''
        Make sure settings make it down to the slab
        '''
        conf = {'layers:lockmemory': True}
        async with self.getTestCore(conf=conf) as core:
            layr = core.getLayer()
            slab = layr.layrslab

            self.true(slab.lockmemory)

    async def test_feed_syn_nodes(self):

        conf = {'modules': [('synapse.tests.utils.DeprModule', {})]}
        async with self.getTestCore(conf=copy.deepcopy(conf)) as core0:

            podes = []

            node1 = (await core0.nodes('[ test:int=1 ]'))[0]
            await node1.setData('foo', 'bar')
            pack = node1.pack()
            pack[1]['nodedata']['foo'] = 'bar'
            pack[1]['edges'] = (('refs', ('inet:ipv4', '1.2.3.4')),
                                ('newp', ('test:newp', 'newp')))
            podes.append(pack)

            node2 = (await core0.nodes('[ test:int=2 ] | [ +(refs)> { test:int=1 } ]'))[0]
            pack = node2.pack()
            pack[1]['edges'] = (('refs', node1.iden()), )
            podes.append(pack)

            node3 = (await core0.nodes('[ test:int=3 ]'))[0]
            podes.append(node3.pack())

            node = (await core0.nodes('[ test:int=4 ]'))[0]
            pack = node.pack()
            pack[1]['edges'] = [('refs', ('inet:ipv4', f'{y}')) for y in range(500)]
            podes.append(pack)

        async with self.getTestCore(conf=copy.deepcopy(conf)) as core1:

            await core1.addFeedData('syn.nodes', podes)
            self.len(4, await core1.nodes('test:int'))
            self.len(1, await core1.nodes('test:int=1 -(refs)> inet:ipv4 +inet:ipv4=1.2.3.4'))
            self.len(0, await core1.nodes('test:int=1 -(newp)> *'))

            node1 = (await core1.nodes('test:int=1'))[0]
            self.eq('bar', await node1.getData('foo'))
            self.len(1, await core1.nodes('test:int=2 -(refs)> *'))

            await core1.addTagProp('test', ('int', {}), {})

            msgs = await core1.stormlist('test:int=1 [+#beep.beep:test=1138]')
            self.stormHasNoWarnErr(msgs)
            pode = [m[1] for m in msgs if m[0] == 'node'][0]
            pode = (('test:int', 4), pode[1])

            await core1.addFeedData('syn.nodes', [pode])
            nodes = await core1.nodes('test:int=4')
            self.eq(1138, nodes[0].getTagProp('beep.beep', 'test'))

            # Put bad data in
            data = [(('test:str', 'newp'), {'tags': {'test.newp': 'newp'}})]
            await core1.addFeedData('syn.nodes', data)
            self.len(1, await core1.nodes('test:str=newp -#test.newp'))

            data = [(('test:str', 'opps'), {'tagprops': {'test.newp': {'newp': 'newp'}}})]
            await core1.addFeedData('syn.nodes', data)
            self.len(1, await core1.nodes('test:str=opps +#test.newp'))

            data = [(('test:str', 'ahh'), {'nodedata': 123})]
            await core1.addFeedData('syn.nodes', data)
            nodes = await core1.nodes('test:str=ahh')
            self.len(1, nodes)
            await self.agenlen(0, nodes[0].iterData())

            data = [(('test:str', 'baddata'), {'nodedata': {123: 'newp',
                                                            'newp': b'123'}})]
            await core1.addFeedData('syn.nodes', data)
            nodes = await core1.nodes('test:str=baddata')
            self.len(1, nodes)
            await self.agenlen(0, nodes[0].iterData())

            data = [(('test:str', 'beef'), {'edges': [(node1.iden(), {})]})]
            await core1.addFeedData('syn.nodes', data)
            nodes = await core1.nodes('test:str=beef')
            self.len(1, nodes)
            await self.agenlen(0, nodes[0].iterEdgesN1())

            data = [(('syn:cmd', 'newp'), {})]
            await core1.addFeedData('syn.nodes', data)
            self.len(0, await core1.nodes('syn:cmd=newp'))

            data = [(('test:str', 'beef'), {'edges': [('newp', ('syn:form', 'newp'))]})]
            await core1.addFeedData('syn.nodes', data)
            nodes = await core1.nodes('test:str=beef')
            self.len(1, nodes)
            await self.agenlen(0, nodes[0].iterEdgesN1())

            # Feed into a forked view
            vdef2 = await core1.view.fork()
            view2_iden = vdef2.get('iden')

            data = [(('test:int', 1), {'tags': {'noprop': [None, None]},
                                       'tagprops': {'noprop': {'test': 'newp'}}})]
            await core1.addFeedData('syn.nodes', data, viewiden=view2_iden)
            self.len(1, await core1.nodes('test:int=1 +#noprop', opts={'view': view2_iden}))

            data = [(('test:int', 1), {'tags': {'noprop': (None, None),
                                                'noprop.two': (None, None)},
                                       'tagprops': {'noprop': {'test': 1}}})]
            await core1.addFeedData('syn.nodes', data, viewiden=view2_iden)
            nodes = await core1.nodes('test:int=1 +#noprop.two', opts={'view': view2_iden})
            self.len(1, nodes)
            self.eq(1, nodes[0].getTagProp('noprop', 'test'))

            # Test a bulk add
            tags = {'tags': {'test': (2020, 2022)}}
            data = [(('test:int', x), tags) for x in range(2001)]
            await core1.addFeedData('syn.nodes', data)
            nodes = await core1.nodes('test:int#test')
            self.len(2001, nodes)

            await core1.nodes('movetag test newtag')

            data = [(('test:int', 1), {'props': {'int2': 2},
                                       'tags': {'test': [2020, 2021]},
                                       'tagprops': {'noprop': {'test': 1}}})]
            await core1.addFeedData('syn.nodes', data, viewiden=view2_iden)
            nodes = await core1.nodes('test:int=1 +#newtag', opts={'view': view2_iden})
            self.len(1, nodes)
            self.eq(2, nodes[0].props.get('int2'))
            self.eq(1, nodes[0].getTagProp('noprop', 'test'))

            data = [(('test:int', 1), {'tags': {'test': (2020, 2022)}})]
            await core1.addFeedData('syn.nodes', data, viewiden=view2_iden)
            nodes = await core1.nodes('test:int=1 +#newtag', opts={'view': view2_iden})
            self.len(1, nodes)
            self.eq((2020, 2022), nodes[0].tags.get('newtag'))

            await core1.setTagModel('test', 'regex', (None, '[0-9]{4}'))

            # This tag doesn't match the regex but should still make the node
            data = [(('test:int', 8), {'tags': {'test.12345': (None, None)}})]
            await core1.addFeedData('syn.nodes', data)
            self.len(1, await core1.nodes('test:int=8 -#test.12345'))

            data = [(('test:int', 8), {'tags': {'test.1234': (None, None)}})]
            await core1.addFeedData('syn.nodes', data)
            self.len(0, await core1.nodes('test:int=8 -#newtag.1234'))

            core1.view.layers[0].readonly = True
            with self.raises(s_exc.IsReadOnly):
                await core1.addFeedData('syn.nodes', data)

            await core1.nodes('model.deprecated.lock ou:org:sic')

            data = [(('ou:org', '*'), {'props': {'sic': 1111, 'name': 'foo'}})]
            await core1.addFeedData('syn.nodes', data, viewiden=view2_iden)
            nodes = await core1.nodes('ou:org', opts={'view': view2_iden})
            self.len(1, nodes)
            self.nn(nodes[0].props.get('name'))
            self.none(nodes[0].props.get('sic'))

            await core1.nodes('model.deprecated.lock test:deprprop')

            data = [(('test:deprform', 'dform'), {'props': {'deprprop': ['1', '2'],
                                                            'ndefprop': ('test:deprprop', 'a'),
                                                            'okayprop': 'okay'}})]
            await core1.addFeedData('syn.nodes', data, viewiden=view2_iden)
            nodes = await core1.nodes('test:deprform', opts={'view': view2_iden})
            self.len(1, nodes)
            self.nn(nodes[0].props.get('okayprop'))
            self.none(nodes[0].props.get('deprprop'))
            self.none(nodes[0].props.get('ndefprop'))
            self.len(0, await core1.nodes('test:deprprop', opts={'view': view2_iden}))

            with self.raises(s_exc.IsDeprLocked):
                q = '[test:deprform=dform :ndefprop=(test:deprprop, a)]'
                await core1.nodes(q, opts={'view': view2_iden})

            with self.raises(s_exc.IsDeprLocked):
                q = '[test:deprform=dform :deprprop=(1, 2)]'
                await core1.nodes(q, opts={'view': view2_iden})

    async def test_storm_sub_query(self):

        async with self.getTestCore() as core:
            # check that the sub-query can make changes but doesnt effect main query output
            nodes = await core.nodes('[ test:str=foo +#bar ] { [ +#baz ] -#bar }')
            node = nodes[0]
            self.nn(node.getTag('baz'))

            await core.nodes('[ test:str=oof +#bar ] { [ test:int=0xdeadbeef ] }')
            self.len(1, await core.nodes('test:int=3735928559'))

        # Test using subqueries for filtering
        async with self.getTestCore() as core:
            # Generic tests

            self.len(1, await core.nodes('[ test:str=bar +#baz ]'))
            self.len(1, await core.nodes('[ test:pivcomp=(foo,bar) ]'))

            self.len(0, await core.nodes('test:pivcomp=(foo,bar) -{ :lulz -> test:str +#baz }'))
            self.len(1, await core.nodes('test:pivcomp=(foo,bar) +{ :lulz -> test:str +#baz } +test:pivcomp'))

            # Practical real world example

            self.len(2, await core.nodes('[ inet:ipv4=1.2.3.4 :loc=us inet:dns:a=(vertex.link,1.2.3.4) ]'))
            self.len(2, await core.nodes('[ inet:ipv4=4.3.2.1 :loc=zz inet:dns:a=(example.com,4.3.2.1) ]'))
            self.len(1, await core.nodes('inet:ipv4:loc=us'))
            self.len(1, await core.nodes('inet:dns:a:fqdn=vertex.link'))
            self.len(1, await core.nodes('inet:ipv4:loc=zz'))
            self.len(1, await core.nodes('inet:dns:a:fqdn=example.com'))

            # lift all dns, pivot to ipv4 where loc=us, remove the results
            # this should return the example node because the vertex node matches the filter and should be removed
            nodes = await core.nodes('inet:dns:a -{ :ipv4 -> inet:ipv4 +:loc=us }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], ('example.com', 67305985))

            # lift all dns, pivot to ipv4 where loc=us, add the results
            # this should return the vertex node because only the vertex node matches the filter
            nodes = await core.nodes('inet:dns:a +{ :ipv4 -> inet:ipv4 +:loc=us }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], ('vertex.link', 16909060))

            # lift all dns, pivot to ipv4 where cc!=us, remove the results
            # this should return the vertex node because the example node matches the filter and should be removed
            nodes = await core.nodes('inet:dns:a -{ :ipv4 -> inet:ipv4 -:loc=us }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], ('vertex.link', 16909060))

            # lift all dns, pivot to ipv4 where cc!=us, add the results
            # this should return the example node because only the example node matches the filter
            nodes = await core.nodes('inet:dns:a +{ :ipv4 -> inet:ipv4 -:loc=us }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], ('example.com', 67305985))

            # lift all dns, pivot to ipv4 where asn=1234, add the results
            # this should return nothing because no nodes have asn=1234
            self.len(0, await core.nodes('inet:dns:a +{ :ipv4 -> inet:ipv4 +:asn=1234 }'))

            # lift all dns, pivot to ipv4 where asn!=1234, add the results
            # this should return everything because no nodes have asn=1234
            nodes = await core.nodes('inet:dns:a +{ :ipv4 -> inet:ipv4 -:asn=1234 }')
            self.len(2, nodes)

    async def test_storm_switchcase(self):

        async with self.getTestCore() as core:

            # non-runtsafe switch value
            text = '[inet:ipv4=1 :asn=22] $asn=:asn switch $asn {42: {[+#foo42]} 22: {[+#foo22]}}'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.nn(nodes[0].getTag('foo22'))
            self.none(nodes[0].getTag('foo42'))

            text = '[inet:ipv4=2 :asn=42] $asn=:asn switch $asn {42: {[+#foo42]} 22: {[+#foo22]}}'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.none(nodes[0].getTag('foo22'))
            self.nn(nodes[0].getTag('foo42'))

            text = '[inet:ipv4=3 :asn=0] $asn=:asn switch $asn {42: {[+#foo42]} 22: {[+#foo22]}}'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.none(nodes[0].getTag('foo22'))
            self.none(nodes[0].getTag('foo42'))

            # completely runsafe switch

            text = '$foo=foo switch $foo {foo: {$result=bar} nop: {$result=baz}} [test:str=$result]'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'bar')

            text = '$foo=nop switch $foo {foo: {$result=bar} nop: {$result=baz}} [test:str=$result]'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'baz')

            text = '$foo=nop switch $foo {foo: {$result=bar} *: {$result=baz}} [test:str=$result]'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'baz')

            text = '$foo=xxx $result=xxx switch $foo {foo: {$result=bar} nop: {$result=baz}} [test:str=$result]'
            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'xxx')

            text = '$foo=foo switch $foo {foo: {test:str=bar}}'
            nodes = await core.nodes(text)
            self.len(1, nodes)

            opts = {'vars': {'woot': 'hehe'}}
            text = '[test:str=a] switch $woot { hehe: {[+#baz]} }'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef[1], 'a')
                self.nn(node.getTag('baz'))
                self.none(node.getTag('faz'))
                self.none(node.getTag('jaz'))

            opts = {'vars': {'woot': 'haha hoho'}}
            text = '[test:str=b] switch $woot { hehe: {[+#baz]} "haha hoho": {[+#faz]} "lolz:lulz": {[+#jaz]} }'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef[1], 'b')
                self.none(node.getTag('baz'))
                self.nn(node.getTag('faz'))
                self.none(node.getTag('jaz'))

            opts = {'vars': {'woot': 'lolz:lulz'}}
            text = "[test:str=c] switch $woot { hehe: {[+#baz]} 'haha hoho': {[+#faz]} 'lolz:lulz': {[+#jaz]} }"
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef[1], 'c')
                self.none(node.getTag('baz'))
                self.none(node.getTag('faz'))
                self.nn(node.getTag('jaz'))

            opts = {'vars': {'woot': 'lulz'}}
            text = '[test:str=c] switch $woot { hehe: {[+#baz]} *: {[+#jaz]} }'
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef[1], 'c')
                self.none(node.getTag('baz'))
                self.nn(node.getTag('jaz'))

            opts = {'vars': {'woot': 'lulz'}}
            text = '''[test:str=c] $form=$node.form() switch $form { 'test:str': {[+#known]} *: {[+#unknown]} }'''
            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'c')
            self.nn(node.getTag('known'))
            self.none(node.getTag('unknown'))

            q = '$valu={[test:str=foo]} switch $valu { foo: {test:str=foo return($node.value()) } }'
            self.eq('foo', await core.callStorm(q))

            # multi-value switch cases
            q = '''
            [test:str=$inval]
            switch $node.value() {
                "foo": { return($node.value()) }
                ("boo", "bar"): { return($node.value()) }
                (coo, car): { return($node.value()) }
                ('doo', 'dar'): { return($node.value()) }
                ("goo", 'gar', gaz): { return($node.value()) }
            }
            $lib.raise(BadArg, `Failed match on {$inval}`)
            '''
            for inval in ('foo', 'boo', 'bar', 'coo', 'car', 'doo', 'dar', 'goo', 'gar', 'gaz'):
                valu = await core.callStorm(q, opts={'vars': {'inval': inval}})
                self.eq(valu, inval)

            # bare asterisk is allowed as a multi-value
            valu = await core.callStorm('$foo="*" switch $foo { *:{ return(default) } (someval, *): { return(multi) } }')
            self.eq(valu, 'multi')

            # multiple default cases is invalid
            msgs = await core.stormlist('$foo=foo switch $foo { *:{} *:{} }')
            self.stormIsInErr('Switch statements cannot have more than one default case. Found 2.', msgs)

            # multi-value case without a comma
            msgs = await core.stormlist('$foo=foo switch $foo { (foo bar): { $lib.print(woot) } }')
            self.stormIsInErr('Unexpected token', msgs)
            self.stormIsInErr('expecting one of: case multi-value, double-quoted string, single-quoted string', msgs)

            # multi-value case without a second value
            msgs = await core.stormlist('$foo=foo switch $foo { (foo, ): { $lib.print(woot) } }')
            self.stormIsInErr('Unexpected token', msgs)
            self.stormIsInErr('expecting one of: case multi-value, double-quoted string, single-quoted string', msgs)

            # multi-value case without a comma or second value
            msgs = await core.stormlist('$foo=foo switch $foo { (foo): { $lib.print(woot) } }')
            self.stormIsInErr('Unexpected token', msgs)
            self.stormIsInErr('expecting one of: ,', msgs)

    async def test_storm_tagvar(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'tag': 'hehe.haha', 'mtag': '', }}

            nodes = await core.nodes('[ test:str=foo +#$tag ]', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.nn(node.getTag('hehe.haha'))

            nodes = await core.nodes('#$tag', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.nn(node.getTag('hehe.haha'))

            nodes = await core.nodes('$tag=hehe.haha test:str=foo +#$tag')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.nn(node.getTag('hehe.haha'))

            nodes = await core.nodes('[test:str=foo2] $tag="*" test:str +#$tag')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.nn(node.getTag('hehe.haha'))

            nodes = await core.nodes('$tag=hehe.* test:str +#$tag')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')

            nodes = await core.nodes('[test:str=foo :hehe=newtag] $tag=:hehe [+#$tag]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.nn(node.getTag('newtag'))

            nodes = await core.nodes('#$tag [ -#$tag ]', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.none(node.getTag('hehe.haha'))

            mesgs = await core.stormlist('$var=timetag test:str=foo [+#$var=2019] $lib.print(#$var)')
            podes = [m[1] for m in mesgs if m[0] == 'node']
            self.len(1, podes)
            pode = podes[0]
            self.true(s_node.tagged(pode, '#timetag'))

            mesgs = await core.stormlist('test:str=foo $var=$node.value() [+#$var=2019] $lib.print(#$var)')
            self.stormIsInPrint('(1546300800000, 1546300800001)', mesgs)
            podes = [m[1] for m in mesgs if m[0] == 'node']
            self.len(1, podes)
            pode = podes[0]
            self.true(s_node.tagged(pode, '#foo'))

            nodes = await core.nodes('$d = ({"foo": "bar"}) [test:str=yop +#$d.foo]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('bar'))

            q = '$t="{first}.{last}" [test:str=yop +#$t.format(first=foo, last=bar)]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.nn(nodes[0].getTag('foo.bar'))

            q = '$foo=(tag1,tag2,tag3) [test:str=x +#$foo]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.nn(nodes[0].getTag('tag1'))
            self.nn(nodes[0].getTag('tag2'))
            self.nn(nodes[0].getTag('tag3'))

            nodes = await core.nodes('[ test:str=foo +?#$mtag +?#$tag ]', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[1], 'foo')
            self.nn(node.getTag('hehe.haha'))

            q = '$foo=(tag1,?,tag3) [test:str=x +?#$foo]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.nn(nodes[0].getTag('tag1'))
            self.nn(nodes[0].getTag('tag3'))

            q = '$t1="" $t2="" $t3=tag3 [test:str=x -#$t1 +?#$t2 +?#$t3]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.nn(nodes[0].getTag('tag3'))

            mesgs = await core.stormlist('test:str=foo $var=$node.value() [+?#$var=2019] $lib.print(#$var)')
            self.stormIsInPrint('(1546300800000, 1546300800001)', mesgs)
            podes = [m[1] for m in mesgs if m[0] == 'node']
            self.len(1, podes)
            pode = podes[0]
            self.true(s_node.tagged(pode, '#foo'))

            mesgs = await core.stormlist('$var="" test:str=foo [+?#$var=2019]')
            podes = [m[1] for m in mesgs if m[0] == 'node']
            self.len(1, podes)
            pode = podes[0]
            self.true(s_node.tagged(pode, '#timetag'))

            nodes = await core.nodes('$d = ({"foo": ""}) [test:str=yop +?#$d.foo +#tag1]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('foo.*'))
            self.nn(nodes[0].getTag('tag1'))

    async def test_storm_forloop(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'fqdns': ('foo.com', 'bar.com')}}

            nodes = await core.nodes('for $fqdn in $fqdns { [ inet:fqdn=$fqdn ] }', opts=opts)
            self.sorteq(('bar.com', 'foo.com'), [n.ndef[1] for n in nodes])

            opts = {'vars': {'dnsa': (('foo.com', '1.2.3.4'), ('bar.com', '5.6.7.8'))}}

            nodes = await core.nodes('for ($fqdn, $ipv4) in $dnsa { [ inet:dns:a=($fqdn,$ipv4) ] }', opts=opts)
            self.eq((('foo.com', 0x01020304), ('bar.com', 0x05060708)), [n.ndef[1] for n in nodes])

            with self.raises(s_exc.StormVarListError):
                await core.nodes('for ($fqdn,$ipv4,$boom) in $dnsa { [ inet:dns:a=($fqdn,$ipv4) ] }', opts=opts)

            q = '[ inet:ipv4=1.2.3.4 +#hehe +#haha ] for ($foo,$bar,$baz) in $node.tags() {[+#$foo]}'
            with self.raises(s_exc.StormVarListError):
                await core.nodes(q)

            await core.nodes('inet:ipv4=1.2.3.4 for $tag in $node.tags() { [ +#hoho ] { [inet:ipv4=5.5.5.5 +#$tag] } continue [ +#visi ] }')  # noqa: E501
            self.len(1, await core.nodes('inet:ipv4=5.5.5.5 +#hehe +#haha -#visi'))

            q = 'inet:ipv4=1.2.3.4 for $tag in $node.tags() { [ +#hoho ] { [inet:ipv4=6.6.6.6 +#$tag] } break [ +#visi ]}'  # noqa: E501
            self.len(1, await core.nodes(q))
            q = 'inet:ipv4=6.6.6.6 +(#hehe or #haha) -(#hehe and #haha) -#visi'
            self.len(1, await core.nodes(q))

            q = 'inet:ipv4=1.2.3.4 for $tag in $node.tags() { [test:str=$tag] }'  # noqa: E501
            nodes = await core.nodes(q)
            self.eq([n.ndef[0] for n in nodes], [*['test:str', 'inet:ipv4'] * 3])

            # non-runsafe iteration over a dictionary
            q = '''$dict=({"key1": "valu1", "key2": "valu2"}) [(test:str=test1) (test:str=test2)]
            for ($key, $valu) in $dict {
                [:hehe=$valu]
            }
            '''
            nodes = await core.nodes(q)
            # Each input node is yielded *twice* from the runtime
            self.len(4, nodes)
            self.eq({'test1', 'test2'}, {n.ndef[1] for n in nodes})
            for node in nodes:
                self.eq(node.get('hehe'), 'valu2')

            # None values don't yield anything
            q = '''$foo = ({})
            for $name in $foo.bar { [ test:str=$name ] }
            '''
            nodes = await core.nodes(q)
            self.len(0, nodes)

            # Even with a inbound node, zero loop iterations will not yield inbound nodes.
            q = '''test:str=test1 $foo = ({})
            for $name in $foo.bar { [ test:str=$name ] }
            '''
            nodes = await core.nodes(q)
            self.len(0, nodes)

            q = '''$list=([["inet:fqdn", "nest.com"]])
            for ($form, $valu) in $list { [ *$form=$valu ] }
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(('inet:fqdn', 'nest.com'), nodes[0].ndef)

            q = '''inet:fqdn=nest.com $list=([[$node.form(), $node.value()]])
            for ($form, $valu) in $list { [ *$form=$valu ] }
            '''
            nodes = await core.nodes(q)
            self.len(2, nodes)
            self.eq(('inet:fqdn', 'nest.com'), nodes[0].ndef)
            self.eq(('inet:fqdn', 'nest.com'), nodes[1].ndef)

            with self.raises(s_exc.StormRuntimeError) as err:
                await core.nodes('[ it:dev:int=1 ] for $n in $node.value() { }')
            self.isin("'int' object is not iterable: 1", err.exception.errinfo.get('mesg'))

            with self.raises(s_exc.StormRuntimeError) as err:
                await core.nodes('for $n in { .created return($node) } { }')
            self.isin("'node' object is not iterable", err.exception.errinfo.get('mesg'))

    async def test_storm_whileloop(self):

        async with self.getTestCore() as core:
            q = '$x = 0 while $($x < 10) { $x=$($x+1) [test:int=$x]}'
            nodes = await core.nodes(q)
            self.len(10, nodes)

            # It should work the same with a continue at the end
            q = '$x = 0 while $($x < 10) { $x=$($x+1) [test:int=$x] continue}'
            nodes = await core.nodes(q)
            self.len(10, nodes)

            # Non Runtsafe test
            q = '''
            test:int=4 test:int=5 $x=$node.value()
            while 1 {
                $x=$($x-1)
                if $($x=$(2)) {continue}
                elif $($x=$(1)) {break}
                $lib.print($x)
            } '''
            msgs = await core.stormlist(q)
            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(['3', '4', '3'], prints)

            # Non runtsafe yield test
            q = 'test:int=4 while $node.value() { [test:str=$node.value()] break}'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = '$x = 10 while 1 { $x=$($x-2) if $($x=$(4)) {continue} [test:int=$x]  if $($x<=0) {break} }'
            nodes = await core.nodes(q)
            self.eq([8, 6, 2, 0], [n.ndef[1] for n in nodes])

    async def test_storm_varmeth(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'blob': 'woot.com|1.2.3.4'}}
            nodes = await core.nodes('[ inet:dns:a=$blob.split("|") ]', opts=opts)

            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef[0], 'inet:dns:a')
                self.eq(node.ndef[1], ('woot.com', 0x01020304))

    async def test_storm_formpivot(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ inet:dns:a=(woot.com,1.2.3.4) ]')

            # this tests getdst()
            nodes = await core.nodes('inet:fqdn=woot.com -> inet:dns:a')
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef, ('inet:dns:a', ('woot.com', 0x01020304)))

            # this tests getsrc()
            nodes = await core.nodes('inet:fqdn=woot.com -> inet:dns:a -> inet:ipv4')
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef, ('inet:ipv4', 0x01020304))

            with self.raises(s_exc.NoSuchPivot):
                nodes = await core.nodes('[ test:int=10 ] -> test:type')

            nodes = await core.nodes('[ test:str=woot :bar=(inet:fqdn, woot.com) ] -> inet:fqdn')
            self.eq(nodes[0].ndef, ('inet:fqdn', 'woot.com'))

    async def test_storm_expressions(self):
        async with self.getTestCore() as core:

            async def _test(q, ansr):
                nodes = await core.nodes(f'[test:int={q}]')
                self.len(1, nodes)
                self.eq(nodes[0].ndef, ('test:int', ansr))

            await _test('$(42)', 42)
            await _test('$(2 + 4)', 6)
            await _test('$(4 - 2)', 2)
            await _test('$(4 -2)', 2)
            await _test('$(4- 2)', 2)
            await _test('$(4-2)', 2)
            await _test('$(2 * 4)', 8)
            await _test('$(1 + 2 * 4)', 9)
            await _test('$(1 + 2 * 4)', 9)
            await _test('$((1 + 2) * 4)', 12)
            await _test('$(1 < 1)', 0)
            await _test('$(1 <= 1)', 1)
            await _test('$(1 > 1)', 0)
            await _test('$(1 >= 1)', 1)
            await _test('$(1 >= 1 + 1)', 0)
            await _test('$(1 >= 1 + 1 * -2)', 1)
            await _test('$(1 - 1 - 1)', -1)
            await _test('$(4 / 2 / 2)', 1)
            await _test('$(1 / 2)', 0)
            await _test('$(1 != 1)', 0)
            await _test('$(2 != 1)', 1)
            await _test('$(2 = 1)', 0)
            await _test('$(2 = 2)', 1)
            await _test('$(2 = 2.0)', 1)
            await _test('$("foo" = "foo")', 1)
            await _test('$("foo" != "foo")', 0)
            await _test('$("foo2" = "foo")', 0)
            await _test('$("foo2" != "foo")', 1)
            await _test('$(0 and 1)', 0)
            await _test('$(1 and 1)', 1)
            await _test('$(1 or 1)', 1)
            await _test('$(0 or 0)', 0)
            await _test('$(1 or 0)', 1)
            await _test('$(not 0)', 1)
            await _test('$(not 1)', 0)
            await _test('$(1 or 0 and 0)', 1)  # and > or
            await _test('$(not 1 and 1)', 0)  # not > and
            await _test('$(not 1 > 1)', 1)  # cmp > not

            opts = {'vars': {'none': None}}
            # runtsafe
            nodes = await core.nodes('if $($none) {[test:str=yep]}', opts=opts)
            self.len(0, nodes)

            # non-runtsafe
            nodes = await core.nodes('[test:int=42] if $($none) {[test:str=$node]} else {spin}', opts=opts)
            self.len(0, nodes)

            nodes = await core.nodes('if $(not $none) {[test:str=yep]}', opts=opts)
            self.len(1, nodes)
            nodes = await core.nodes('[test:int=42] if $(not $none) {[test:str=yep]} else {spin}', opts=opts)
            self.len(2, nodes)

            # TODO:  implement move-along mechanism
            # await _test('$(1 / 0)', 0)

            # Test non-runtsafe
            q = '[test:type10=1 :intprop=24] $val=:intprop [test:int=$(1 + $val)]'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('test:int', 25))

            # Test invalid comparisons
            q = '$val=(1,2,3) [test:str=$("foo" >= $val)]'
            with self.raises(s_exc.BadCast):
                await core.nodes(q)

            q = '$val=(1,2,3) [test:str=$($val >= "foo")]'
            with self.raises(s_exc.BadCast):
                await core.nodes(q)

            q = '$val=42 [test:str=$(42<$val)]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'false'))

            q = '[test:str=foo :hehe=42] [test:str=$(not :hehe<42)]'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'true'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$x=(1 / 0)')
            self.eq('Cannot divide by zero', cm.exception.get('mesg'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$x=(1 % 0)')
            self.eq('Cannot divide by zero', cm.exception.get('mesg'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$x=(1.0 / 0.0)')
            self.eq('Cannot divide by zero', cm.exception.get('mesg'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('$x=(1.0 % 0.0)')
            self.eq('Invalid operation on a Number', cm.exception.get('mesg'))

    async def test_storm_filter_vars(self):
        '''
        Test variable filters (e.g. +$foo) and expression filters (e.g. +$(:hehe < 4))

        '''
        async with self.getTestCore() as core:

            # variable filter, non-runtsafe, true path
            q = '[test:type10=1 :strprop=1] $foo=:strprop +$foo'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # variable filter, non-runtsafe, false path
            q = '[test:type10=1 :strprop=1] $foo=:strprop -$foo'
            nodes = await core.nodes(q)
            self.len(0, nodes)

            # variable filter, runtsafe, true path
            q = '[test:type10=1 :strprop=1] $foo=1 +$foo'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # variable filter, runtsafe, false path
            q = '[test:type10=1 :strprop=1] $foo=$(0) -$foo'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # expression filter, non-runtsafe, true path
            q = '[test:type10=2 :strprop=1] | spin | test:type10 +$(:strprop)'
            nodes = await core.nodes(q)
            self.len(2, nodes)

            # expression filter, non-runtsafe, false path
            q = '[test:type10=1 :strprop=1] -$(:strprop + 0)'
            nodes = await core.nodes(q)
            self.len(0, nodes)

            # expression filter, runtsafe, true path
            q = '[test:type10=1 :strprop=1] +$(1)'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # expression filter, runtsafe, false path
            q = '[test:type10=1 :strprop=1] -$(0)'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = '''
            [ file:bytes=sha256:2d168c4020ba0136cd8808934c29bf72cbd85db52f5686ccf84218505ba5552e
                :mime:pe:compiled="1992/06/19 22:22:17.000"
            ]
            -(file:bytes:size <= 16384 and file:bytes:mime:pe:compiled < 2014/01/01)'''
            self.len(1, await core.nodes(q))

    async def test_storm_filter(self):
        async with self.getTestCore() as core:
            q = '[test:str=test +#test=(2018,2019)]'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'test:str=test $foo=test $bar=(2018,2019) +#$foo=$bar'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'test:str=test $foo=$node.value() $bar=(2018,2019) +#$foo=$bar'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # Filter by var as node
            q = '[ps:person=*] $person = $node { [test:edge=($person, $person)] } -ps:person test:edge +:n1=$person'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # Lift by var as node
            q = '[ps:person=*] $person = $node { [test:ndef=$person] }  test:ndef=$person'
            nodes = await core.nodes(q)
            self.len(2, nodes)

    async def test_storm_ifstmt(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[test:int=1 :int2=1] if :int2 {[+#woot]}')
            self.true(nodes[0].hasTag('woot'))
            nodes = await core.nodes('[test:int=1 :int2=0] if $(:int2) {[+#woot2]}')
            self.false(nodes[0].hasTag('woot2'))

            nodes = await core.nodes('[test:int=1 :int2=1] if $(:int2) {[+#woot3]} else {[+#nowoot3]}')
            self.true(nodes[0].hasTag('woot3'))
            self.false(nodes[0].hasTag('nowoot3'))

            nodes = await core.nodes('[test:int=2 :int2=0] if $(:int2) {[+#woot3]} else {[+#nowoot3]}')
            self.false(nodes[0].hasTag('woot3'))
            self.true(nodes[0].hasTag('nowoot3'))

            q = '[test:int=0 :int2=0] if $(:int2) {[+#woot41]} elif $($node.value()) {[+#woot42]}'
            nodes = await core.nodes(q)
            self.false(nodes[0].hasTag('woot41'))
            self.false(nodes[0].hasTag('woot42'))

            q = '[test:int=0 :int2=1] if $(:int2) {[+#woot51]} elif $($node.value()) {[+#woot52]}'
            nodes = await core.nodes(q)
            self.true(nodes[0].hasTag('woot51'))
            self.false(nodes[0].hasTag('woot52'))

            q = '[test:int=1 :int2=1] if $(:int2) {[+#woot61]} elif $($node.value()) {[+#woot62]}'
            nodes = await core.nodes(q)
            self.true(nodes[0].hasTag('woot61'))
            self.false(nodes[0].hasTag('woot62'))

            q = '[test:int=2 :int2=0] if $(:int2) {[+#woot71]} elif $($node.value()) {[+#woot72]}'
            nodes = await core.nodes(q)
            self.false(nodes[0].hasTag('woot71'))
            self.true(nodes[0].hasTag('woot72'))

            q = ('[test:int=0 :int2=0] if $(:int2) {[+#woot81]} '
                 'elif $($node.value()) {[+#woot82]} else {[+#woot83]}')
            nodes = await core.nodes(q)
            self.false(nodes[0].hasTag('woot81'))
            self.false(nodes[0].hasTag('woot82'))
            self.true(nodes[0].hasTag('woot83'))

            q = ('[test:int=0 :int2=42] if $(:int2) {[+#woot91]} '
                 'elif $($node.value()){[+#woot92]}else {[+#woot93]}')
            nodes = await core.nodes(q)
            self.true(nodes[0].hasTag('woot91'))
            self.false(nodes[0].hasTag('woot92'))
            self.false(nodes[0].hasTag('woot93'))

            q = ('[test:int=1 :int2=0] if $(:int2){[+#woota1]} '
                 'elif $($node.value()) {[+#woota2]} else {[+#woota3]}')
            nodes = await core.nodes(q)
            self.false(nodes[0].hasTag('woota1'))
            self.true(nodes[0].hasTag('woota2'))
            self.false(nodes[0].hasTag('woota3'))

            q = ('[test:int=1 :int2=1] if $(:int2) {[+#wootb1]} '
                 'elif $($node.value()) {[+#wootb2]} else{[+#wootb3]}')
            nodes = await core.nodes(q)
            self.true(nodes[0].hasTag('wootb1'))
            self.false(nodes[0].hasTag('wootb2'))
            self.false(nodes[0].hasTag('wootb3'))

            # Runtsafe condition with nodes
            nodes = await core.nodes('[test:str=yep2] if $(1) {[+#woot]}')
            self.true(nodes[0].hasTag('woot'))

            # Runtsafe condition with nodes, condition is false
            nodes = await core.nodes('[test:str=yep2] if $(0) {[+#woot2]}')
            self.false(nodes[0].hasTag('woot2'))

            # Completely runtsafe, condition is true
            q = '$foo=yawp if $foo {$bar=lol} else {$bar=rofl} [test:str=yep3 +#$bar]'
            nodes = await core.nodes(q)
            self.true(nodes[0].hasTag('lol'))
            self.false(nodes[0].hasTag('rofl'))

            # Completely runtsafe, condition is false
            q = '$foo=$(0) if $($foo) {$bar=lol} else {$bar=rofl} [test:str=yep4 +#$bar]'
            nodes = await core.nodes(q)
            self.false(nodes[0].hasTag('lol'))
            self.true(nodes[0].hasTag('rofl'))

            # Non-constant runtsafe
            q = '$vals=(1,2,3,4) for $i in $vals {if $($i="1") {[test:int=$i]}}'
            nodes = await core.nodes(q)
            self.len(1, nodes)

    async def test_storm_order(self):
        q = '''[test:str=foo :hehe=bar] $tvar=() $tvar.append(1) $tvar.append(:hehe) $lib.print(('').join($tvar)) '''
        async with self.getTestCore() as core:
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('1bar', mesgs)

    async def test_cortex_mirror(self):

        with self.getTestDir() as dirn:

            path00 = s_common.gendir(dirn, 'core00')
            path01 = s_common.gendir(dirn, 'core01')

            async with self.getTestCore(dirn=path00) as core00:
                await core00.nodes('[ inet:ipv4=1.2.3.4 ]')

            s_tools_backup.backup(path00, path01)

            async with self.getTestCore(dirn=path00) as core00:

                self.false(core00.conf.get('mirror'))

                await core00.nodes('[ inet:ipv4=1.2.3.4 ]')

                ip00 = await core00.nodes('[ inet:ipv4=3.3.3.3 ]')

                await core00.nodes('$lib.queue.add(hehe)')
                q = 'trigger.add node:add --form inet:fqdn --query {$lib.queue.get(hehe).put($node.repr())}'
                msgs = await core00.stormlist(q)

                ddef = await core00.callStorm('return($lib.dmon.add(${$lib.time.sleep(10)}, name=hehedmon))')
                await core00.callStorm('return($lib.dmon.del($iden))', opts={'vars': {'iden': ddef.get('iden')}})

                url = core00.getLocalUrl()

                core01conf = {'mirror': url}

                async with self.getTestCore(dirn=path01, conf=core01conf) as core01:

                    await core00.nodes('[ inet:fqdn=vertex.link ]')
                    await core00.nodes('queue.add visi')

                    await core01.sync()

                    ip01 = await core01.nodes('inet:ipv4=3.3.3.3')
                    self.eq(ip00[0].get('.created'), ip01[0].get('.created'))

                    self.len(1, await core01.nodes('inet:fqdn=vertex.link'))

                    q = 'for ($offs, $fqdn) in $lib.queue.get(hehe).gets(wait=0) { inet:fqdn=$fqdn }'
                    self.len(2, await core01.nodes(q))

                    msgs = await core01.stormlist('queue.list')
                    self.stormIsInPrint('visi', msgs)

                    opts = {'vars': {'iden': ddef.get('iden')}}
                    ddef1 = await core01.callStorm('return($lib.dmon.get($iden))', opts=opts)
                    self.none(ddef1)

                    # Validate that mirrors can still write
                    await core01.nodes('queue.add visi2')
                    msgs = await core01.stormlist('queue.list')
                    self.stormIsInPrint('visi2', msgs)

                    await core01.nodes('[ inet:fqdn=www.vertex.link ]')
                    self.len(1, await core01.nodes('inet:fqdn=www.vertex.link'))

                    with self.raises(s_exc.SynErr):
                        await core01.delView(core01.view.iden)

                    # view hooks replicate to the mirror with the leader's timestamps
                    vhdef = await core00.addViewHook({
                        'name': 'hook',
                        'type': 'created',
                        'storm': '$lib.print(hook)',
                        'creator': core00.auth.rootuser.iden,
                    })
                    vhiden = vhdef.get('iden')

                    vhmod = await core00.modViewHook(vhiden, {'name': 'wow'})
                    self.ge(vhmod.get('updated'), vhdef.get('updated'))

                    await core01.sync()
                    self.eq(vhmod, await core01.getViewHook(vhiden))

                    vhdef2 = await core00.addViewHook({
                        'name': 'hook2',
                        'type': 'deleted',
                        'storm': '$lib.print(hook2)',
                        'creator': core00.auth.rootuser.iden,
                    })
                    await core00.delViewHook(vhiden)

                    await core01.sync()
                    self.eq([vhdef2], await core01.getViewHooks())

                    # get the nexus index
                    nexusind = core01.nexsroot.nexslog.index()

                await core00.nodes('[ inet:ipv4=5.5.5.5 ]')

                # test what happens when we go down and come up again...
                async with self.getTestCore(dirn=path01, conf=core01conf) as core01:

                    # check that startup does not create any events
                    self.eq(nexusind, core01.nexsroot.nexslog.index())

                    await core00.nodes('[ inet:fqdn=woot.com ]')
                    await core01.sync()

                    q = 'for ($offs, $fqdn) in $lib.queue.get(hehe).gets(wait=0) { inet:fqdn=$fqdn }'
                    self.len(5, await core01.nodes(q))
                    self.len(1, await core01.nodes('inet:ipv4=5.5.5.5'))

                    opts = {'vars': {'iden': ddef.get('iden')}}
                    ddef = await core01.callStorm('return($lib.dmon.get($iden))', opts=opts)
                    self.none(ddef)

                    await core00.callStorm('queue.del hehe')
                    await core01.sync()

                    self.none(await core00.getAuthGate('queue:hehe'))
                    self.none(await core01.getAuthGate('queue:hehe'))

            # now lets start up in the opposite order...
            async with self.getTestCore(dirn=path01, conf=core01conf) as core01:

                async with self.getTestCore(dirn=path00) as core00:

                    self.len(1, await core00.nodes('[ inet:ipv4=6.6.6.6 ]'))

                    await core01.sync()

                    self.len(1, await core01.nodes('inet:ipv4=6.6.6.6'))

                # what happens if *he* goes down and comes back up again?
                async with self.getTestCore(dirn=path00) as core00:

                    await core00.nodes('[ inet:ipv4=7.7.7.7 ]')

                    await core01.sync()

                    self.len(1, (await core01.nodes('inet:ipv4=7.7.7.7')))

                # Try a write with the leader down
                with patch('synapse.lib.nexus.FOLLOWER_WRITE_WAIT_S', 2):
                    with self.raises(s_exc.LinkErr):
                        await core01.nodes('[inet:ipv4=7.7.7.8]')

                # Bring the leader back up and try again
                async with self.getTestCore(dirn=path00) as core00:
                    self.len(1, await core01.nodes('[ inet:ipv4=7.7.7.8 ]'))

                # remove the mirrorness from the Cortex and ensure that we can
                # write to the Cortex. This will move the core01 ahead of
                # core00 & core01 can become the leader. By default this is
                # not a graceful promotion.
                await core01.promote()
                self.false(core01.nexsroot._mirready.is_set())

                self.len(1, await core01.nodes('[inet:ipv4=9.9.9.8]'))
                new_url = core01.getLocalUrl()
                new_conf = {'mirror': new_url}
                async with self.getTestCore(dirn=path00, conf=new_conf) as core00:
                    await core00.sync()
                    self.len(1, await core00.nodes('inet:ipv4=9.9.9.8'))

    async def test_cortex_mirror_culled(self):

        with self.getTestDir() as dirn:

            path00 = s_common.gendir(dirn, 'core00')    # upstream
            path01 = s_common.gendir(dirn, 'core01')    # mirror
            path02 = s_common.gendir(dirn, 'core02')    # mirror of mirror
            path02b = s_common.gendir(dirn, 'core02b')  # mirror of mirror restore

            async with self.getTestCore(dirn=path00) as core00:
                await core00.nodes('[ inet:ipv4=1.2.3.4 ]')

            s_tools_backup.backup(path00, path01)
            s_tools_backup.backup(path00, path02)

            async with self.getTestCore(dirn=path00) as core00:

                url00 = core00.getLocalUrl()

                lowuser = await core00.auth.addUser('low')
                opts = {'user': lowuser.iden}
                with self.raises(s_exc.AuthDeny):
                    await core00.callStorm('$lib.cell.trimNexsLog()', opts=opts)

                async with self.getTestCore(dirn=path01, conf={'mirror': url00}) as core01:

                    url01 = core01.getLocalUrl()

                    async with self.getTestCore(dirn=path02, conf={'mirror': url01}) as core02:

                        url02 = core02.getLocalUrl()
                        consumers = [url01, url02]
                        opts = {'vars': {'cons': consumers}}
                        strim = 'return($lib.cell.trimNexsLog(consumers=$cons))'

                        await core00.nodes('[ inet:ipv4=10.0.0.0/28 ]')
                        ips00 = await core00.count('inet:ipv4')

                        await core01.sync()
                        await core02.sync()

                        self.eq(ips00, await core01.count('inet:ipv4'))
                        self.eq(ips00, await core02.count('inet:ipv4'))

                        ind = await core00.getNexsIndx()
                        ret = await core00.callStorm(strim, opts=opts)
                        self.eq(ind, ret)

                        await core01.sync()
                        await core02.sync()

                        # all the logs match
                        log00 = await alist(core00.nexsroot.nexslog.iter(0))
                        log01 = await alist(core01.nexsroot.nexslog.iter(0))
                        log02 = await alist(core02.nexsroot.nexslog.iter(0))
                        self.true(log00 == log01 == log02)

                        # simulate a waiter timing out
                        with patch('synapse.cortex.CoreApi.waitNexsOffs', return_value=False):
                            with self.raises(s_exc.SynErr):
                                await core00.callStorm(strim, opts=opts)

                    # consumer offline
                    await asyncio.sleep(0)
                    with self.raises(s_exc.LinkErr):
                        await core00.callStorm(strim, opts=opts)

                    # admin can still cull and break the mirror
                    await core00.nodes('[ inet:ipv4=127.0.0.1/28 ]')

                    ind = await core00.rotateNexsLog()
                    await core01.sync()
                    self.true(await core00.cullNexsLog(ind - 1))
                    await core01.sync()

                    log00 = await alist(core00.nexsroot.nexslog.iter(0))
                    log01 = await alist(core01.nexsroot.nexslog.iter(0))
                    self.eq(log00, log01)

                    with self.getLoggerStream('synapse.lib.nexus') as stream:
                        async with self.getTestCore(dirn=path02, conf={'mirror': url01}) as core02:
                            await stream.expect('offset is out of sync', timeout=6)
                            self.true(core02.nexsroot.isfini)

                # restore mirror
                s_tools_backup.backup(path01, path02b)

                async with self.getTestCore(dirn=path01, conf={'mirror': url00}) as core01:

                    url01 = core01.getLocalUrl()

                    async with self.getTestCore(dirn=path02b, conf={'mirror': url01}) as core02:

                        url02 = core02.getLocalUrl()
                        opts = {'vars': {'url01': url01, 'url02': url02}}
                        strim = 'return($lib.cell.trimNexsLog(consumers=($url01, $url02), timeout=$lib.null))'

                        await core00.nodes('[ inet:ipv4=11.0.0.0/28 ]')
                        ips00 = await core00.count('inet:ipv4')

                        await core01.sync()
                        await core02.sync()

                        self.eq(ips00, await core01.count('inet:ipv4'))
                        self.eq(ips00, await core02.count('inet:ipv4'))

                        # all the logs match
                        log00 = await alist(core00.nexsroot.nexslog.iter(0))
                        log01 = await alist(core01.nexsroot.nexslog.iter(0))
                        log02 = await alist(core02.nexsroot.nexslog.iter(0))
                        self.true(log00 == log01 == log02)

                        rng00 = core00.nexsroot.nexslog._ranges
                        rng01 = core01.nexsroot.nexslog._ranges
                        rng02 = core02.nexsroot.nexslog._ranges
                        self.true(rng00 == rng01 == rng02)

                        # can call trim from a mirror
                        # NOTE: core02 will have a prox to itself to wait for offset
                        ind = await core02.getNexsIndx()
                        ret = await core02.callStorm(strim, opts=opts)
                        self.eq(ind, ret)

                        await core01.sync()
                        await core02.sync()

                        # all the logs match
                        log00 = await alist(core00.nexsroot.nexslog.iter(0))
                        log01 = await alist(core01.nexsroot.nexslog.iter(0))
                        log02 = await alist(core02.nexsroot.nexslog.iter(0))
                        self.true(log00 == log01 == log02)

    async def test_cortex_mirror_of_mirror(self):

        with self.getTestDir() as dirn:

            path00 = s_common.gendir(dirn, 'core00')
            path01 = s_common.gendir(dirn, 'core01')
            path02 = s_common.gendir(dirn, 'core02')
            path02a = s_common.gendir(dirn, 'core02a')

            async with self.getTestCore(dirn=path00) as core00:
                await core00.nodes('[ inet:ipv4=1.2.3.4 ]')

            s_tools_backup.backup(path00, path01)
            s_tools_backup.backup(path01, path02)
            s_tools_backup.backup(path01, path02a)

            async with self.getTestCore(dirn=path00) as core00:

                self.false(core00.conf.get('mirror'))

                await core00.nodes('[ inet:ipv4=1.2.3.4 ]')
                await core00.nodes('$lib.queue.add(hehe)')
                q = 'trigger.add node:add --form inet:fqdn --query {$lib.queue.get(hehe).put($node.repr())}'
                await core00.nodes(q)

                url = core00.getLocalUrl()

                core01conf = {'mirror': url}
                async with self.getTestCore(dirn=path01, conf=core01conf) as core01:
                    url2 = core01.getLocalUrl()

                    core02conf = {'mirror': url2}
                    async with self.getTestCore(dirn=path02, conf=core02conf) as core02:

                        await core00.nodes('[ inet:fqdn=vertex.link ]')
                        await core00.nodes('queue.add visi')

                        await core01.sync()
                        self.len(1, await core01.nodes('inet:fqdn=vertex.link'))

                        await core02.sync()

                        self.len(1, await core02.nodes('inet:fqdn=vertex.link'))

                        # Changes from the bottom get dispersed
                        self.len(1, await core02.nodes('[ inet:fqdn=test.vertex.link ]'))
                        self.len(1, await core00.nodes('inet:fqdn=test.vertex.link'))
                        self.len(1, await core01.nodes('inet:fqdn=test.vertex.link'))

                        # Changes from the middle get dispersed
                        self.len(1, await core01.nodes('[ inet:fqdn=test2.vertex.link ]'))
                        self.len(1, await core00.nodes('inet:fqdn=test2.vertex.link'))
                        await core02.sync()
                        self.len(1, await core02.nodes('inet:fqdn=test2.vertex.link'))

                        # Bring up a sibling mirror to the bottom
                        async with self.getTestCore(dirn=path02a, conf=core02conf) as core02a:
                            self.len(1, await core02a.nodes('[ inet:fqdn=test3.vertex.link ]'))
                            self.len(1, await core02a.nodes('inet:fqdn=test2.vertex.link'))

                            # Make sure sibling can see changes from other sibling
                            await core02.sync()
                            self.len(1, await core02.nodes('inet:fqdn=test3.vertex.link'))

                            logentrycount00 = await core00.nexsroot.index()
                            logentrycount01 = await core01.nexsroot.index()
                            logentrycount02 = await core02.nexsroot.index()
                            logentrycount02a = await core02a.nexsroot.index()

                            self.eq(logentrycount00, logentrycount01)
                            self.eq(logentrycount01, logentrycount02)
                            self.eq(logentrycount02, logentrycount02a)

    async def test_norms(self):
        async with self.getTestCoreAndProxy() as (core, prox):
            # getPropNorm base tests
            norm, info = await core.getPropNorm('test:str', 1234)
            self.eq(norm, '1234')
            self.eq(info, {})

            norm, info = await core.getPropNorm('test:comp', ('1234', '1234'))
            self.eq(norm, (1234, '1234'))
            self.eq(info, {'subs': {'hehe': 1234, 'haha': '1234'}, 'adds': (('test:int', 1234, {}),)})

            with self.raises(s_exc.BadTypeValu):
                await core.getPropNorm('test:int', 'newp')

            with self.raises(s_exc.NoSuchProp):
                await core.getPropNorm('test:newp', 'newp')

            norm, info = await prox.getPropNorm('test:str', 1234)
            self.eq(norm, '1234')
            self.eq(info, {})

            norm, info = await prox.getPropNorm('test:comp', ('1234', '1234'))
            self.eq(norm, (1234, '1234'))
            self.eq(info, {'subs': {'hehe': 1234, 'haha': '1234'}, 'adds': (('test:int', 1234, {}),)})

            with self.raises(s_exc.BadTypeValu):
                await prox.getPropNorm('test:int', 'newp')

            with self.raises(s_exc.NoSuchProp):
                await prox.getPropNorm('test:newp', 'newp')

            # getTypeNorm base tests
            norm, info = await core.getTypeNorm('test:str', 1234)
            self.eq(norm, '1234')
            self.eq(info, {})

            norm, info = await core.getTypeNorm('test:comp', ('1234', '1234'))
            self.eq(norm, (1234, '1234'))
            self.eq(info, {'subs': {'hehe': 1234, 'haha': '1234'}, 'adds': (('test:int', 1234, {}),)})

            with self.raises(s_exc.BadTypeValu):
                await core.getTypeNorm('test:int', 'newp')

            with self.raises(s_exc.NoSuchType):
                await core.getTypeNorm('test:newp', 'newp')

            norm, info = await prox.getTypeNorm('test:str', 1234)
            self.eq(norm, '1234')
            self.eq(info, {})

            norm, info = await prox.getTypeNorm('test:comp', ('1234', '1234'))
            self.eq(norm, (1234, '1234'))
            self.eq(info, {'subs': {'hehe': 1234, 'haha': '1234'}, 'adds': (('test:int', 1234, {}),)})

            with self.raises(s_exc.BadTypeValu):
                await prox.getTypeNorm('test:int', 'newp')

            with self.raises(s_exc.NoSuchType):
                await prox.getTypeNorm('test:newp', 'newp')

            # getPropNorm can norm sub props
            norm, info = await core.getPropNorm('test:str:tick', '3001')
            self.eq(norm, 32535216000000)
            self.eq(info, {})
            # but getTypeNorm won't handle that
            with self.raises(s_exc.NoSuchType):
                await core.getTypeNorm('test:str:tick', '3001')

            # specify typeopts to getTypeNorm/getPropNorm
            norm, info = await prox.getTypeNorm('array', ('  TIME   ', '   pass   ', '   the  '), {'uniq': True, 'sorted': True, 'type': 'str', 'typeopts': {'strip': True, 'lower': True}})
            self.eq(norm, ('pass', 'the', 'time'))

            norm, info = await prox.getPropNorm('test:comp', "1234:comedy", {'sepr': ':'})
            self.eq(norm, (1234, "comedy"))

            # getTypeNorm can norm types which aren't defined as forms/props
            norm, info = await core.getTypeNorm('test:lower', 'ASDF')
            self.eq(norm, 'asdf')
            # but getPropNorm won't handle that
            with self.raises(s_exc.NoSuchProp):
                await core.getPropNorm('test:lower', 'ASDF')

    async def test_addview(self):
        async with self.getTestCore() as core:
            visi = await core.auth.addUser('visi')

            (await core.addLayer()).get('iden')
            deflayr = (await core.getLayerDef()).get('iden')

            vdef = {'layers': (deflayr,)}
            view = (await core.addView(vdef)).get('iden')
            self.nn(core.getView(view))
            self.false(visi.allowed(('view', 'read'), gateiden=view))

            vdef['worldreadable'] = True
            view = (await core.addView(vdef)).get('iden')
            self.nn(core.getView(view))
            self.true(visi.allowed(('view', 'read'), gateiden=view))

            # Missing layers
            vdef = {'name': 'mylayer'}
            with self.raises(s_exc.SchemaViolation):
                await core.addView(vdef)

            # Layer not a string
            vdef = {'layers': (123,)}
            with self.raises(s_exc.SchemaViolation):
                await core.addView(vdef)

    async def test_view_setlayers(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[ test:str=deflayr ]'))

            newlayr = (await core.addLayer()).get('iden')
            deflayr = (await core.getLayerDef()).get('iden')

            vdef = {'layers': (deflayr,)}
            view = (await core.addView(vdef)).get('iden')

            opts = {'view': view}
            self.len(1, await core.nodes('test:str=deflayr', opts=opts))

            await core.setViewLayers((newlayr, deflayr), iden=view)

            self.len(1, await core.nodes('[ test:str=newlayr ]', opts=opts))
            self.len(0, await core.nodes('test:str=newlayr'))

    async def test_view_set_parent(self):
        async with self.getTestCore() as core:

            layer1 = (await core.addLayer()).get('iden')
            layer2 = (await core.addLayer()).get('iden')
            layer3 = (await core.addLayer()).get('iden')
            layer4 = (await core.addLayer()).get('iden')

            videna = (await core.addView(
                {'layers': (layer1,)}
            )).get('iden')

            videnb = (await core.addView(
                {'layers': (layer2, layer3)}
            )).get('iden')

            videnc = (await core.addView(
                {'layers': (layer4,)}
            )).get('iden')

            viewa = core.getView(videna)
            viewb = core.getView(videnb)

            self.len(1, viewa.layers)
            self.len(2, viewb.layers)

            await viewa.setViewInfo('parent', videnb)

            # Make sure View A has all the layers we expect it to have - one
            # from itself and two from View B. Also make sure they're in the
            # order we expect.
            self.len(3, viewa.layers)
            self.eq(layer1, viewa.layers[0].iden)
            self.eq(layer2, viewa.layers[1].iden)
            self.eq(layer3, viewa.layers[2].iden)

            self.len(2, viewb.layers)

            # This fails because viewb has more than one layer
            with self.raises(s_exc.BadArg):
                await viewb.setViewInfo('parent', videnc)

    async def test_cortex_lockmemory(self):
        '''
        Verify that dedicated configuration setting impacts the layer
        '''
        conf = {'layers:lockmemory': False}
        async with self.getTestCore(conf=conf) as core:
            layr = core.view.layers[0]
            self.false(layr.lockmemory)

        conf = {'layers:lockmemory': True}
        async with self.getTestCore(conf=conf) as core:
            layr = core.view.layers[0]
            self.true(layr.lockmemory)

    async def test_cortex_storm_lib_dmon(self):

        with self.getTestDir() as dirn:

            async with self.getTestCoreAndProxy(dirn=dirn) as (core, prox):
                nodes = await core.nodes('''

                    $lib.print(hi)

                    $tx = $lib.queue.add(tx)
                    $rx = $lib.queue.add(rx)

                    $ddef = $lib.dmon.add(${

                        $rx = $lib.queue.get(tx)
                        $tx = $lib.queue.get(rx)

                        $ipv4 = nope
                        for ($offs, $ipv4) in $rx.gets(wait=1) {
                            [ inet:ipv4=$ipv4 ]
                            $rx.cull($offs)
                            $tx.put($ipv4)
                        }
                    })

                    $tx.put(1.2.3.4)

                    for ($xoff, $xpv4) in $rx.gets(size=1, wait=1) { }

                    $lib.print(xed)

                    inet:ipv4=$xpv4

                    $lib.dmon.del($ddef.iden)

                    $lib.queue.del(tx)
                    $lib.queue.del(rx)
                ''')
                self.len(1, nodes)
                self.len(0, await prox.getStormDmons())

                with self.raises(s_exc.NoSuchIden):
                    await core.nodes('$lib.dmon.del(newp)')

                await core.stormlist('auth.user.add user')
                user = await core.auth.getUserByName('user')
                asuser = {'user': user.iden}

                ddef = await core.callStorm('return($lib.dmon.add(${$lib.print(bar)}))')
                stopped = ddef.get('iden')
                ddef = await core.callStorm('return($lib.dmon.add(${$lib.print(baz)}))')
                running = ddef.get('iden')
                self.true(await core.callStorm('return($lib.dmon.stop($iden))', opts={'vars': {'iden': stopped}}))

                # a ddef persisted without an enabled key loads as enabled
                ddef = await core.callStorm('return($lib.dmon.add(${$lib.print(faz)}))')
                legacy = ddef.get('iden')
                ddef = core.stormdmondefs.get(legacy)
                ddef.pop('enabled')
                core.stormdmondefs.set(legacy, ddef)

                ddef = await core.callStorm('return($lib.dmon.add(${$lib.print(foo)}))')
                iden = ddef.get('iden')
                asuser['vars'] = {'iden': iden}

                with self.raises(s_exc.AuthDeny):
                    await core.callStorm('$lib.dmon.del($iden)', opts=asuser)

                # remove the dmon without a nexus entry to verify recover works
                await core._delStormDmon(iden)
                self.none(await core.callStorm('return($lib.dmon.get($iden))', opts=asuser))
                self.eq('storm:dmon:add', (await core.nexsroot.nexslog.last())[1][1])

            async with self.getTestCoreAndProxy(dirn=dirn) as (core, prox):

                # nexus recover() previously failed on adding to the hive
                # although the dmon would get successfully started
                self.nn(await core.callStorm('return($lib.dmon.get($iden))', opts=asuser))
                self.nn(core.stormdmondefs.get(iden))

                dmon = core.stormdmons.getDmon(stopped)
                self.false(dmon.enabled)
                self.none(dmon.task)
                self.nn(core.stormdmons.getDmon(running).task)

                dmon = core.stormdmons.getDmon(legacy)
                self.true(dmon.enabled)
                self.nn(dmon.task)
                self.notin('enabled', core.stormdmondefs.get(legacy))

                task = dmon.task
                self.true(await core.bumpStormDmon(legacy))
                self.nn(dmon.task)
                self.ne(task, dmon.task)

    async def test_cortex_storm_dmon_view(self):

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                # twiddle the dmon manager
                self.true(core.stormdmons.enabled)
                await core.stormdmons.stop()
                await core.stormdmons.start()
                self.len(1, await core.nodes('[test:int=1]'))
                await core.nodes('$q=$lib.queue.add(dmon)')
                vdef2 = await core.view.fork()
                view2_iden = vdef2.get('iden')

                q = '''
                $lib.dmon.add(${
                    $q = $lib.queue.get(dmon)
                     for ($offs, $item) in $q.gets(size=3, wait=12)
                        {
                            [ test:int=$item ]
                            $lib.print("made {ndef}", ndef=$node.ndef())
                            $q.cull($offs)
                        }
                    }, name=viewdmon)
                '''
                # Iden is captured from the current snap
                await core.nodes(q, opts={'view': view2_iden})
                await asyncio.sleep(0)

                q = '''$q = $lib.queue.get(dmon) $q.puts((1, 3, 5))'''
                with self.getLoggerStream('synapse.lib.storm') as stream:
                    await core.nodes(q)
                    await stream.expect("made ('test:int', 5)", timeout=6)

                nodes = await core.nodes('test:int', opts={'view': view2_iden})
                self.len(3, nodes)
                nodes = await core.nodes('test:int')
                self.len(1, nodes)

                visi = await core.auth.addUser('visi')
                await visi.setAdmin(True)
                await visi.setProfileValu('cortex:view', view2_iden)

                await core.nodes('$q=$lib.queue.add(dmon2)')
                q = '''
                $q = $lib.queue.get(dmon2)
                for ($offs, $item) in $q.gets(size=3, wait=12) {
                    [ test:str=$item ]
                    $lib.print("made {ndef}", ndef=$node.ndef())
                    $q.cull($offs)
                }
                '''
                ddef = {'user': visi.iden, 'storm': q, 'iden': s_common.guid()}
                await core.addStormDmon(ddef)

                with self.raises(s_exc.DupIden):
                    await core.addStormDmon(ddef)

                q = '''$q = $lib.queue.get(dmon2) $q.puts((1, 3, 5))'''
                with self.getLoggerStream('synapse.lib.storm') as stream:
                    await core.nodes(q)
                    await stream.expect("made ('test:str', '5')", timeout=6)

                nodes = await core.nodes('test:str', opts={'view': view2_iden})
                self.len(3, nodes)
                nodes = await core.nodes('test:str')
                self.len(0, nodes)

                # Kill the dmon and remove view2
                await core.stormdmons.stop()

                await core.delView(view2_iden)
                with self.raises(s_exc.NoSuchView):
                    await core.nodes('test:int', opts={'view': view2_iden})

            with self.getLoggerStream('synapse.lib.storm') as stream:
                async with self.getTestCore(dirn=dirn) as core:
                    await stream.expect('Dmon View is invalid. Stopping Dmon', timeout=6)
                    msgs = await core.stormlist('dmon.list')
                    self.stormIsInPrint('fatal error: invalid view', msgs)

    async def test_cortex_storm_dmon_add_view(self):

        async with self.getTestCore() as core:

            await core.nodes('$lib.queue.add(dmon)')
            vdef2 = await core.view.fork()
            view2_iden = vdef2.get('iden')

            # Specify an alternate view via ddef and verify stormopts.view is set
            dmonq = '''
                $q = $lib.queue.get(dmon)
                for ($offs, $item) in $q.gets(size=3, wait=12) {
                    [ test:int=$item ]
                    $lib.print("made {ndef}", ndef=$node.ndef())
                    $q.cull($offs)
                }
            '''
            ddef = await core.callStorm(
                'return($lib.dmon.add($storm, name=viewdmon, ddef=({"stormopts": {"view": $view}})))',
                opts={'vars': {'storm': dmonq, 'view': view2_iden}},
            )
            self.eq(ddef['stormopts']['view'], view2_iden)

            await asyncio.sleep(0)

            q = '''$q = $lib.queue.get(dmon) $q.puts((10, 20, 30))'''
            with self.getLoggerStream('synapse.lib.storm') as stream:
                await core.nodes(q)
                await stream.expect("made ('test:int', 30)")

            # Nodes should be in the forked view
            nodes = await core.nodes('test:int', opts={'view': view2_iden})
            self.len(3, nodes)

            # Nodes should not be in the default view
            nodes = await core.nodes('test:int')
            self.len(0, nodes)

            # Specifying an invalid view raises NoSuchView
            with self.raises(s_exc.NoSuchView):
                await core.callStorm(
                    '$lib.dmon.add($storm, name=baddmon, ddef=({"stormopts": {"view": $view}}))',
                    opts={'vars': {'storm': '$lib.print(hi)', 'view': 'newp'}},
                )

            # Verify permission check uses the specified view gateiden
            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('dmon', 'add')), gateiden=core.view.iden)

            async with core.getLocalProxy(user='visi') as proxy:
                # visi has dmon.add on default view but not on view2
                with self.raises(s_exc.AuthDeny):
                    await proxy.callStorm(
                        '$lib.dmon.add($storm, name=testperm, ddef=({"stormopts": {"view": $view}}))',
                        opts={'vars': {'storm': '$lib.print(hi)', 'view': view2_iden}},
                    )

                # Grant on view2 and it should work
                await visi.addRule((True, ('dmon', 'add')), gateiden=view2_iden)
                await proxy.callStorm(
                    '$lib.dmon.add($storm, name=testperm, ddef=({"stormopts": {"view": $view}}))',
                    opts={'vars': {'storm': '$lib.print(hi)', 'view': view2_iden}},
                )

    async def test_cortex_storm_cmd_bads(self):

        async with self.getTestCore() as core:

            with self.raises(s_exc.BadCmdName):
                await core.setStormCmd({'name': ')(*&#$)*', 'storm': ''})

            with self.raises(s_exc.CantDelCmd):
                await core.delStormCmd('sleep')

            self.none(await core._delStormCmd('newp'))

    async def test_cortex_storm_lib_dmon_cmds(self):
        async with self.getTestCore() as core:
            await core.nodes('''
                $q = $lib.queue.add(visi)
                $lib.queue.add(boom)

                $lib.dmon.add(${
                    $lib.print('Starting wootdmon')
                    $lib.queue.get(visi).put(blah)
                    for ($offs, $item) in $lib.queue.get(boom).gets(wait=1) {
                        [ inet:ipv4=$item ]
                    }
                }, name=wootdmon)

                for ($offs, $item) in $q.gets(size=1) { $q.cull($offs) }
            ''')

            await asyncio.sleep(0)

            # dmon is now fully running
            msgs = await core.stormlist('dmon.list')
            self.stormIsInPrint('(wootdmon            ): running', msgs)

            dmon = list(core.stormdmons.dmons.values())[0]

            # make the dmon blow up
            await core.nodes('''
                $lib.queue.get(boom).put(hehe)
                $q = $lib.queue.get(visi)
                for ($offs, $item) in $q.gets(size=1) { $q.cull($offs) }
            ''')

            self.true(await s_coro.event_wait(dmon.err_evnt, 6))

            msgs = await core.stormlist('dmon.list')
            self.stormIsInPrint('(wootdmon            ): error', msgs)

            # invalid storm query
            with self.raises(s_exc.BadSyntax):
                await core.nodes('$lib.dmon.add(" | | | ")')

    async def test_cortex_storm_dmon_exit(self):

        async with self.getTestCore() as core:

            await core.nodes('''
                $q = $lib.queue.add(visi)
                $lib.user.vars.set(foo, $(10))

                $lib.dmon.add(${

                    $foo = $lib.user.vars.get(foo)

                    $lib.queue.get(visi).put(step)

                    if $( $foo = 20 ) {
                        for $tick in $lib.time.ticker(10) {
                            $lib.print(woot)
                        }
                    }

                    $lib.user.vars.set(foo, $(20))

                }, name=wootdmon)

            ''')
            # wait for him to exit once and loop...
            await core.nodes('for $x in $lib.queue.get(visi).gets(size=2) {}')
            await core.stormlist('for $x in $lib.queue.get(visi).gets(size=2) { $lib.print(hehe) }')

    async def test_cortex_ext_model(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                with self.raises(s_exc.BadFormDef):
                    await core.addForm('inet:ipv4', 'int', {}, {})

                with self.raises(s_exc.NoSuchForm):
                    await core.delForm('_newp')

                with self.raises(s_exc.NoSuchType):
                    await core.addForm('_inet:ipv4', 'foo', {}, {})

                # blowup for bad names
                with self.raises(s_exc.BadPropDef):
                    await core.addFormProp('inet:ipv4', 'visi', ('int', {}), {})

                with self.raises(s_exc.BadPropDef):
                    await core.addUnivProp('woot', ('str', {'lower': True}), {})

                with self.raises(s_exc.NoSuchForm):
                    await core.addFormProp('inet:newp', '_visi', ('int', {}), {})

                await core.addFormProp('inet:ipv4', '_visi', ('int', {}), {})
                await core.addUnivProp('_woot', ('str', {'lower': True}), {})

                nodes = await core.nodes('[inet:ipv4=1.2.3.4 :_visi=30 ._woot=HEHE ]')
                self.len(1, nodes)

                self.len(1, await core.nodes('syn:prop:base="_visi"'))
                self.len(1, await core.nodes('syn:prop=inet:ipv4._woot'))
                self.len(1, await core.nodes('._woot=hehe'))

                await core.addForm('_hehe:haha', 'int', {}, {'doc': 'The hehe:haha form.', 'deprecated': True})
                self.len(1, await core.nodes('[ _hehe:haha=10 ]'))

                with self.raises(s_exc.DupFormName):
                    await core.addForm('_hehe:haha', 'int', {}, {'doc': 'The hehe:haha form.', 'deprecated': True})

                await core.addForm('_hehe:array', 'array', {'type': 'int'}, {})

                await core.addFormProp('_hehe:haha', 'visi', ('str', {}), {})
                self.len(1, await core.nodes('_hehe:haha [ :visi=lolz ]'))

                await core.addEdge(('test:int', '_goes', None), {})
                await core._addEdge(('test:int', '_goes', None), {})

                with self.raises(s_exc.DupEdgeType):
                    await core.addEdge(('test:int', '_goes', None), {})

                await core.addType('_test:type', 'str', {}, {'interfaces': ['taxonomy']})
                self.eq(['meta:taxonomy'], core.model.type('_test:type').info.get('interfaces'))

                with self.raises(s_exc.NoSuchType):
                    await core.addType('_test:newp', 'newp', {}, {})

                with self.raises(s_exc.BadTypeDef):
                    await core.addType('_test:newp', 'array', {'type': 'newp'}, {})

                # manually edit in borked entries
                core.exttypes.set('_type:bork', ('_type:bork', None, None, None))
                core.extforms.set('_hehe:bork', ('_hehe:bork', None, None, None))
                core.extedges.set(s_common.guid('newp'), ((None, '_does', 'newp'), {}))

            async with self.getTestCore(dirn=dirn) as core:

                self.none(core.model.form('_hehe:bork'))
                self.none(core.model.edge((None, '_does', 'newp')))

                self.nn(core.model.edge(('test:int', '_goes', None)))

                self.len(1, await core.nodes('_hehe:haha=10'))
                self.len(1, await core.nodes('_hehe:haha:visi=lolz'))

                nodes = await core.nodes('[inet:ipv4=5.5.5.5 :_visi=100]')
                self.len(1, nodes)

                nodes = await core.nodes('inet:ipv4:_visi>30')
                self.len(1, nodes)

                nodes = await core.nodes('._woot=hehe')
                self.len(1, nodes)

                with self.raises(s_exc.CantDelUniv):
                    await core.delUnivProp('_woot')

                await core.nodes('._woot [ -._woot ]')

                self.nn(core.model.type('_test:type'))
                self.nn(core.model.prop('._woot'))
                self.nn(core.model.prop('inet:ipv4._woot'))
                self.nn(core.model.form('inet:ipv4').prop('._woot'))

                await core.delUnivProp('_woot')

                with self.raises(s_exc.NoSuchUniv):
                    await core.delUnivProp('_woot')

                self.none(core.model.prop('._woot'))
                self.none(core.model.prop('inet:ipv4._woot'))
                self.none(core.model.form('inet:ipv4').prop('._woot'))

                self.nn(core.model.prop('inet:ipv4:_visi'))
                self.nn(core.model.form('inet:ipv4').prop('_visi'))

                await core.nodes('inet:ipv4:_visi [ -:_visi ]')
                await core.delFormProp('inet:ipv4', '_visi')

                with self.raises(s_exc.NoSuchProp):
                    await core.delFormProp('inet:ipv4', '_visi')

                with self.raises(s_exc.CantDelProp):
                    await core.delFormProp('_hehe:haha', 'visi')

                with self.raises(s_exc.NoSuchForm):
                    await core.delForm('_hehe:newpnewp')

                with self.raises(s_exc.CantDelForm):
                    await core.delForm('_hehe:haha')

                with self.raises(s_exc.BadFormDef):
                    await core.delForm('hehe:haha')

                with self.raises(s_exc.NoSuchEdge):
                    await core.delEdge(('newp', 'newp', 'newp'))

                with self.raises(s_exc.NoSuchType):
                    await core.delType('_newp')

                await core._delEdge(('newp', 'newp', 'newp'))

                await core.nodes('_hehe:haha [ -:visi ]')
                await core.delFormProp('_hehe:haha', 'visi')

                await core.nodes('_hehe:haha | delnode')
                await core.delForm('_hehe:haha')
                await core.delForm('_hehe:array')

                self.none(core.model.form('_hehe:haha'))
                self.none(core.model.type('_hehe:haha'))
                self.none(core.model.form('_hehe:array'))
                self.none(core.model.type('_hehe:array'))
                self.none(core.model.prop('_hehe:haha:visi'))
                self.none(core.model.prop('inet:ipv4._visi'))
                self.none(core.model.form('inet:ipv4').prop('._visi'))

                vdef2 = await core.view.fork()
                opts = {'view': vdef2.get('iden')}

                await core.addTagProp('added', ('time', {}), {})

                await core.nodes('inet:ipv4=1.2.3.4 [ +#foo.bar ]')
                await core.nodes('inet:ipv4=1.2.3.4 [ +#foo.bar:added="2049" ]', opts=opts)

                with self.raises(s_exc.CantDelProp):
                    await core.delTagProp('added')

                await core.nodes('inet:ipv4=1.2.3.4 [ -#foo.bar:added ]', opts=opts)
                await core.delTagProp('added')

                await core.addForm('_hehe:array', 'array', {'type': 'int'}, {})
                await core.nodes('[ _hehe:array=(1,2,3) ]')
                self.len(1, await core.nodes('_hehe:array=(1,2,3)'))

                # test the remote APIs
                async with core.getLocalProxy() as prox:

                    await prox.addUnivProp('_r100', ('str', {}), {})
                    self.len(1, await core.nodes('inet:ipv4=1.2.3.4 [ ._r100=woot ]'))

                    with self.raises(s_exc.CantDelUniv):
                        await prox.delUnivProp('_r100')

                    self.len(1, await core.nodes('._r100 [ -._r100 ]'))
                    await prox.delUnivProp('_r100')

                    await prox.addFormProp('inet:ipv4', '_blah', ('int', {}), {})
                    self.len(1, await core.nodes('inet:ipv4=1.2.3.4 [ :_blah=10 ]'))

                    self.len(1, await core.nodes('inet:ipv4=1.2.3.4 [ -:_blah ]'))
                    await prox.delFormProp('inet:ipv4', '_blah')

                    with self.raises(s_exc.NoSuchProp):
                        await prox.delFormProp('inet:ipv4', 'asn')

                    with self.raises(s_exc.NoSuchUniv):
                        await prox.delUnivProp('seen')

                    await prox.addTagProp('added', ('time', {}), {})

                    with self.raises(s_exc.NoSuchTagProp):
                        await core.nodes('inet:ipv4=1.2.3.4 [ +#foo.bar:time="2049" ]')

                    self.len(1, await core.nodes('inet:ipv4=1.2.3.4 [ +#foo.bar:added="2049" ]'))

                    await core.nodes('#foo.bar [ -#foo ]')
                    await prox.delTagProp('added')

                    await prox.addForm('_hehe:hoho', 'str', {}, {})
                    self.nn(core.model.form('_hehe:hoho'))
                    self.len(1, await core.nodes('[ _hehe:hoho=lololol ]'))

                    await core.nodes('_hehe:hoho | delnode')
                    await prox.delForm('_hehe:hoho')
                    self.none(core.model.form('_hehe:hoho'))

                    with self.raises(s_exc.BadPropDef):
                        await prox.addFormProp('test:str', '_blah:blah^blah', ('int', {}), {})
                    with self.raises(s_exc.BadPropDef):
                        await prox.addUnivProp('_blah:blah^blah', ('int', {}), {})
                    with self.raises(s_exc.BadPropDef):
                        await prox.addTagProp('_blah:blah^blah', ('int', {}), {})

        # Mirrors on newer model versions should not be able to add extended model elements
        # based on model elements the leader doesn't have
        async with self.getTestAha() as aha:

            conf = {'aha:provision': await aha.addAhaSvcProv('00.cortex')}
            core00 = await aha.enter_context(self.getTestCore(conf=conf))

            conf = {'aha:provision': await aha.addAhaSvcProv('01.cortex', {'mirror': 'cortex'})}
            core01 = await aha.enter_context(self.getTestCore(conf=conf))

            # Add a type directly to the mirror's model to simulate different model version
            core01.model.addType('_newmodel:type', 'str', {}, {})

            with self.raises(s_exc.NoSuchType):
                await core01.addType('_test:type', '_newmodel:type', {}, {})

            await core01.sync()
            self.none(core01.model.type('_test:type'))

            with self.raises(s_exc.NoSuchType):
                await core01.addUnivProp('_woot', ('_newmodel:type', {}), {})

            await core01.sync()
            self.none(core01.model.prop('._woot'))

            with self.raises(s_exc.NoSuchType):
                await core01.addForm('_hehe:haha', '_newmodel:type', {}, {})

            await core01.sync()
            self.none(core01.model.form('_hehe:haha'))

            with self.raises(s_exc.NoSuchType):
                await core01.addFormProp('inet:asn', '_newer', ('_newmodel:type', {}), {})

            await core01.sync()
            self.none(core01.model.prop('inet:asn:_newer'))

            with self.raises(s_exc.NoSuchType):
                await core01.addTagProp('user', ('_newmodel:type', {}), {})

            await core01.sync()
            self.none(core01.model.tagprop('user'))

            core01.model.addForm('_newmodel:type', {}, {})

            with self.raises(s_exc.NoSuchForm):
                await core01.addEdge(('_newmodel:type', '_foo', None), {})

            await core01.sync()
            self.none(core01.model.edge(('_newmodel:type', '_foo', None)))

    async def test_cortex_axon(self):
        async with self.getTestCore() as core:
            # By default, a cortex has a local Axon instance available
            await core.axready.wait()
            size, sha2 = await core.axon.put(b'asdfasdf')
            self.eq(size, 8)
            self.eq(s_common.ehex(sha2), '2413fb3709b05939f04cf2e92f7d0897fc2596f9ad0b8a9ea855c7bfebaae892')
            self.true(core.nexsroot is core.axon.nexsroot)
            self.eq(await core.getAxon(), core.axon.iden)

            info = await core.getCellInfo()
            self.true(info['cell']['axon:ready'])
            self.notin('axon:version', info['cell'])

            # an embedded Axon blocks the 3.x upgrade, and is never prepared itself
            path = os.path.join(core.dirn, 'axon')
            msgs = await core.stormlist('v3.prepare --dry-run')
            self.stormIsInPrint('Checking for an embedded Axon or JSONStor...', msgs)
            self.stormIsInPrint(f'ERROR: The Cortex has an embedded Axon in {path}. Move it to a standalone Axon '
                                'service and set the axon config option on the Cortex.', msgs)
            self.stormIsInPrint('Your Cortex has errors blocking Synapse 3.x.', msgs)
            self.stormNotInPrint('Checking the Axon...', msgs)

            await core.stormlist('v3.prepare')
            self.false((await core.getV3Value('preflight', 'result'))['ok'])

        self.true(core.axon.isfini)
        self.false(core.axready.is_set())

        # an Axon directory left behind once the Cortex uses a standalone Axon is a warning
        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                pass

            async with self.getTestAxon() as axon:
                async with self.getTestCore(dirn=dirn, conf={'axon': axon.getLocalUrl()}) as core:

                    await core.axready.wait()

                    path = os.path.join(dirn, 'axon')
                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormIsInPrint(f'WARNING: The Cortex no longer uses the Axon in {path}, since the axon config '
                                        'option is set. Remove the directory.', msgs)
                    self.stormNotInPrint('ERROR: The Cortex no longer uses', msgs)
                    self.stormIsInPrint('Checking the Axon...', msgs)

                    shutil.rmtree(path)

                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormNotInPrint(' Axon in ', msgs)

        with self.getTestDir() as dirn:

            async with self.getTestAxon(dirn=dirn) as axon:
                aurl = axon.getLocalUrl()

            conf = {'axon': aurl}
            async with self.getTestCore(conf=conf) as core:
                async with self.getTestAxon(dirn=dirn) as axon:
                    self.true(await asyncio.wait_for(core.axready.wait(), 10))

                    # Use dyncalls, not direct object access.
                    asdfhash_h = '2413fb3709b05939f04cf2e92f7d0897fc2596f9ad0b8a9ea855c7bfebaae892'
                    size, sha2 = await core.callStorm('return( $lib.axon.put($buf) )',
                                                      {'vars': {'buf': b'asdfasdf'}})
                    self.eq(size, 8)
                    self.eq(sha2, asdfhash_h)
                    self.true(await core.callStorm('return( $lib.axon.has($hash) )',
                                                   {'vars': {'hash': asdfhash_h}}))

                    # the Axon is checked and prepared through the Cortex
                    msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormIsInPrint('Checking the Axon...', msgs)
                    self.stormIsInPrint('This axon has no other Synapse 3.x readiness checks.', msgs)
                    self.stormNotInPrint('These services', msgs)
                    self.none(await axon.getV3Value('preflight', 'result', defval=None))

                    msgs = await core.stormlist('v3.prepare')
                    self.stormIsInPrint('Checking and preparing the Axon...', msgs)
                    self.stormIsInPrint('This axon has nothing to prepare for Synapse 3.x.', msgs)
                    self.stormNotInPrint('These services', msgs)
                    self.true((await axon.getV3Value('preflight', 'result'))['ok'])

                    axon.isactive = False
                    msgs = await core.stormlist('v3.prepare --dry-run')
                    axon.isactive = True
                    self.stormIsInPrint('ERROR: The Axon is connected to a mirror (cell://', msgs)
                    self.stormIsInPrint("set the axon config option to its leader's name.", msgs)
                    self.stormNotInPrint('Checking the Axon...', msgs)
                    self.stormIsInPrint('These services have errors blocking Synapse 3.x: Axon.', msgs)

                    with patch.object(core.axon, 'proxy', side_effect=TimeoutError()):
                        msgs = await core.stormlist('v3.prepare --dry-run')
                    self.stormIsInPrint('ERROR: The Axon is not connected.', msgs)

                    axon.v3running = True
                    try:
                        msgs = await core.stormlist('v3.prepare --dry-run')
                    finally:
                        axon.v3running = False

                    self.stormIsInPrint('The Axon could not be checked: This axon is already being prepared for '
                                        'Synapse 3.x.', msgs)
                    self.stormIsInPrint('These services are already being prepared, so run it again once they '
                                        'finish: Axon.', msgs)

                    async def nope():
                        raise s_exc.BadArg(mesg='Nope.')
                        yield None  # pragma: no cover

                    with patch.object(axon, '_checkV3Ready', nope):
                        msgs = await core.stormlist('v3.prepare')
                    self.stormIsInPrint('ERROR: The Axon could not be prepared: Nope.', msgs)
                    self.stormIsInPrint('These services are not ready for Synapse 3.x: Axon.', msgs)

                    async def hang():
                        yield ('print', 'Hanging...')
                        await asyncio.sleep(60)

                    # cancelling a dry run stops the check of the Axon, however long it takes
                    with patch.object(axon, '_checkV3Ready', hang):
                        task = core.schedCoro(core.stormlist('v3.prepare --dry-run'))

                        async def busy():
                            while not axon.v3running:
                                await asyncio.sleep(0.01)

                        async def idle():
                            while axon.v3running:
                                await asyncio.sleep(0.01)

                        await s_common.wait_for(busy(), timeout=10)

                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        await s_common.wait_for(idle(), timeout=10)

                unset = False
                for _ in range(20):
                    aset = core.axready.is_set()
                    if aset is False:
                        unset = True
                        break
                    await asyncio.sleep(0.1)
                self.true(unset)

                async with self.getTestAxon(dirn=dirn) as axon:
                    self.true(await asyncio.wait_for(core.axready.wait(), 10))
                    # ensure we can use the proxy
                    self.eq(await axon.metrics(),
                            await core.axon.metrics())

    async def test_cortex_v3_carve_out(self):

        # the procedure in the devops guide to move an embedded Axon and JSONStor to standalone services
        with self.getTestDir() as dirn:

            coredirn = s_common.gendir(dirn, 'core')
            async with self.getTestCore(dirn=coredirn) as core:
                size, sha256 = await core.axon.put(b'visi')
                await core.setJsonObj('foo/bar', {'hehe': 'haha'})
                axiden = core.axon.iden
                jsiden = core.jsonstor.iden

            axdirn = s_common.gendir(dirn, 'axon')
            jsdirn = s_common.gendir(dirn, 'jsonstor')
            s_tools_backup.backup(os.path.join(coredirn, 'axon'), axdirn)
            s_tools_backup.backup(os.path.join(coredirn, 'jsonstor'), jsdirn)

            async with self.getTestAha() as aha:
                async with self.addSvcToAha(aha, '00.axon', s_axon.Axon, dirn=axdirn) as axon:
                    async with self.addSvcToAha(aha, '00.jsonstor', s_jsonstor.JsonStorCell, dirn=jsdirn) as jsonstor:

                        self.eq(axiden, axon.iden)
                        self.eq(jsiden, jsonstor.iden)

                        shutil.rmtree(os.path.join(coredirn, 'axon'))
                        shutil.rmtree(os.path.join(coredirn, 'jsonstor'))

                        conf = {'axon': 'aha://axon...', 'jsonstor': 'aha://jsonstor...'}
                        async with self.addSvcToAha(aha, '00.cortex', s_cortex.Cortex, dirn=coredirn,
                                                    conf=conf) as core:

                            await core.axready.wait()
                            self.true(await core.axon.has(sha256))
                            self.eq(b'visi', b''.join([byts async for byts in core.axon.get(sha256)]))
                            self.eq({'hehe': 'haha'}, await core.getJsonObj('foo/bar'))

                            msgs = await core.stormlist('v3.prepare')
                            self.stormNotInPrint('ERROR: ', msgs)
                            self.stormIsInPrint('Checking and preparing the Axon...', msgs)
                            self.stormIsInPrint('Checking and preparing the JSONStor...', msgs)
                            self.stormIsInPrint('Your Cortex is ready for Synapse 3.x.', msgs)
                            self.stormNotInPrint('These services', msgs)

                            self.true((await core.getV3Value('preflight', 'result'))['ok'])
                            self.true((await axon.getV3Value('preflight', 'result'))['ok'])
                            self.true((await jsonstor.getV3Value('preflight', 'result'))['ok'])

    async def test_cortex_axon_ready_timeout(self):

        with self.getTestDir() as dirn:

            async with self.getTestAxon(dirn=dirn) as axon:
                aurl = axon.getLocalUrl()

            async with self.getTestCore(conf={'axon': aurl}) as core:

                self.false(core.axready.is_set())
                self.eq(core.axoninfo, {})

                info = await core.getCellInfo()
                self.false(info['cell']['axon:ready'])

                sha256 = s_common.ehex(hashlib.sha256(b'vertex').digest())
                opts = {'vars': {'sha256': sha256, 'url': 'http://127.0.0.1:1/'}}
                queries = (
                    'return($lib.axon.wget($url))',
                    'return($lib.axon.wput($sha256, $url))',
                    'return($lib.axon.unpack($sha256, fmt=">Q"))',
                    'yield $lib.axon.urlfile($url)',
                    '''
                    $fields = ([{"name": "file", "sha256": $sha256}])
                    return($lib.inet.http.post($url, fields=$fields))
                    ''',
                    'for $line in $lib.axon.readlines($sha256) {}',
                    'for $item in $lib.axon.jsonlines($sha256) {}',
                    'for $row in $lib.axon.csvrows($sha256) {}',
                    'for $item in $lib.axon.list() {}',
                    'return($lib.axon.dels(($sha256,)))',
                    'return($lib.axon.del($sha256))',
                    'return($lib.axon.upload(([])))',
                    'return($lib.axon.has($sha256))',
                    'return($lib.axon.size($sha256))',
                    'return($lib.axon.put($buf))',
                    'return($lib.axon.hashset($sha256))',
                    'return($lib.axon.read($sha256))',
                    'return($lib.axon.metrics())',
                    'return($lib.feed.fromAxon($sha256))',
                    'return($lib.bytes.put($buf))',
                    'return($lib.bytes.has($sha256))',
                    'return($lib.bytes.size($sha256))',
                    'return($lib.bytes.hashset($sha256))',
                    'return($lib.bytes.upload(([])))',
                )
                opts['vars']['buf'] = b'vertex'

                # $lib.bytes permissions are allowed by default, so deny them explicitly
                visi = await core.auth.addUser('visi')
                await visi.addRule((False, ('axon',)))
                visiopts = {'user': visi.iden, 'vars': opts['vars']}

                timeout = inspect.signature(core.getAxon).parameters['timeout'].default
                self.eq(timeout, s_const.AXON_READY_TIMEOUT)

                with self.raises(s_exc.TimeOut) as cm:
                    await core.getAxon(timeout=0.1)
                self.eq(cm.exception.get('mesg'), 'Timed out waiting 0.1 seconds for the Axon to be ready.')
                self.eq(cm.exception.get('timeout'), 0.1)

                with patch.object(core, 'getAxon', functools.partial(core.getAxon, timeout=0.1)):

                    async with core.getLocalProxy() as proxy:

                        with self.raises(s_exc.TimeOut):
                            await proxy.getAxonUpload()

                        with self.raises(s_exc.TimeOut):
                            async for byts in proxy.getAxonBytes(sha256):
                                pass

                        with self.raises(s_exc.TimeOut):
                            await proxy.feedFromAxon(sha256)

                    for query in queries:
                        with self.raises(s_exc.TimeOut):
                            await core.callStorm(query, opts=opts)

                    # permission checks run before waiting on the Axon
                    for query in queries:
                        with self.raises(s_exc.AuthDeny):
                            await core.callStorm(query, opts=visiopts)

                    # an export has no permission of its own to check first
                    with self.raises(s_exc.TimeOut):
                        await core.callStorm('return($lib.export.toaxon("inet:fqdn"))')

                async with self.getTestAxon(dirn=dirn) as axon:

                    self.true(await s_coro.event_wait(core.axready, timeout=10))
                    self.nn(core.axoninfo['synapse']['version'])

                    info = await core.callStorm('return($lib.cell.getCellInfo())')
                    self.true(info['cell']['axon:ready'])

                    await core.axon.put(b'vertex')

                    self.eq(await core.getAxon(), axon.iden)
                    self.eq(await core.getAxon(timeout=None), axon.iden)

                    originfo = core.axoninfo
                    try:
                        for axoninfo in ({}, {'cell': {}}):
                            core.axoninfo = axoninfo
                            self.none(await core.getAxon())

                    finally:
                        core.axoninfo = originfo

                    resp = await core.callStorm(queries[0], opts=opts)
                    self.false(resp.get('ok'))

                    resp = await core.callStorm(queries[1], opts=opts)
                    self.false(resp.get('ok'))

                    resp = await core.callStorm(queries[4], opts=opts)
                    self.eq(resp.get('code'), -1)

                # the Axon is reported as not ready after it disconnects
                for _ in range(20):
                    if not core.axready.is_set():
                        break
                    await asyncio.sleep(0.1)

                info = await core.getCellInfo()
                self.false(info['cell']['axon:ready'])

    async def test_cortex_delLayerView(self):

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:

                # Can't delete the default view
                with self.raises(s_exc.SynErr):
                    await core.delView(core.view.iden)

                with self.raises(s_exc.SynErr):
                    await core._delViewWithLayer(core.view.iden, None, None)

                # Can't delete a layer in a view
                with self.raises(s_exc.SynErr):
                    await core.delLayer(core.view.layers[0].iden)

                # Can't delete a nonexistent view
                with self.raises(s_exc.NoSuchView):
                    await core.delView('XXX')

                with self.raises(s_exc.NoSuchView):
                    await core.delViewWithLayer('XXX')

                # Can't delete a nonexistent layer
                with self.raises(s_exc.NoSuchLayer):
                    await core.delLayer('XXX')

                # Fork the main view
                vdef2 = await core.view.fork()
                view2_iden = vdef2.get('iden')

                # Can't delete a view twice
                await core.delView(view2_iden)
                with self.raises(s_exc.NoSuchView):
                    await core.delView(view2_iden)

                layr = await core.addLayer()
                layriden = layr['iden']
                vdef3 = {'layers': (layriden,)}
                view3_iden = (await core.addView(vdef3)).get('iden')

                opts = {'view': view3_iden}
                await core.callStorm('$lib.view.get().set(protected, $lib.true)', opts=opts)

                with self.raises(s_exc.CantDelView):
                    await core.delViewWithLayer(view3_iden)

                await core.callStorm('$lib.view.get().set(protected, $lib.false)', opts=opts)

                view3 = core.getView(view3_iden)
                vdef4 = await view3.fork()

                deadlayr = view3.layers[0].iden
                view4_iden = vdef4.get('iden')
                view4 = core.getView(view4_iden)

                self.eq(view4.parent, view3)
                self.len(2, view4.layers)

                await core.auth.rootuser.setPasswd('secret')
                host, port = await core.dmon.listen('tcp://127.0.0.1:0/')
                layr2 = await core.callStorm('$layer=$lib.layer.add() return($layer)')
                varz = {'iden': layriden, 'tgt': layr2.get('iden'), 'port': port}
                opts = {'vars': varz, 'view': view3_iden}

                pullq = '$layer=$lib.layer.get($iden).addPull(`tcp://root:secret@127.0.0.1:{$port}/*/layer/{$tgt}`)'
                pushq = '$layer=$lib.layer.get($iden).addPush(`tcp://root:secret@127.0.0.1:{$port}/*/layer/{$tgt}`)'
                msgs = await core.stormlist(pullq, opts=opts)
                self.stormHasNoWarnErr(msgs)

                msgs = await core.stormlist(pushq, opts=opts)
                self.stormHasNoWarnErr(msgs)

                coros = len(core.activecoros)

                layridens = [lyr.iden for lyr in view4.layers if lyr.iden != view3.layers[0].iden]
                events = [
                    {'event': 'view:setlayers', 'info': {'iden': view4.iden, 'layers': layridens}},
                    {'event': 'view:set', 'info': {'iden': view4.iden, 'name': 'parent', 'valu': None}}
                ]
                task = core.schedCoro(s_t_utils.waitForBehold(core, events))

                await core.delViewWithLayer(view3_iden)

                await asyncio.wait_for(task, timeout=1)

                # push/pull activecoros have been deleted
                self.len(coros - 2, core.activecoros)

                self.none(view4.parent)
                self.len(1, view4.layers)
                self.none(core.getLayer(deadlayr))

                vdef5 = await view4.fork()
                view5 = core.getView(vdef5.get('iden'))

                usedlayr = view4.layers[0].iden
                vdef6 = {'layers': (usedlayr,)}
                view6 = core.getView((await core.addView(vdef6)).get('iden'))

                await core.delViewWithLayer(view4_iden)

                self.none(view5.parent)
                self.len(1, view5.layers)

                self.nn(core.getLayer(usedlayr))
                self.eq([usedlayr], [lyr.iden for lyr in view6.layers])

                layrs = list(core.layers.keys())
                viewdefs = {}
                for vdef in await core.getViewDefs():
                    vdef['layers'] = [layr['iden'] for layr in vdef['layers']]
                    viewdefs[vdef['iden']] = vdef

            async with self.getTestCore(dirn=dirn) as core:
                self.sorteq(layrs, list(core.layers.keys()))

                viewdefs2 = {}
                for vdef in await core.getViewDefs():
                    vdef['layers'] = [layr['iden'] for layr in vdef['layers']]
                    viewdefs2[vdef['iden']] = vdef

                self.eq(len(viewdefs), len(viewdefs2))

                for iden, vdef in viewdefs.items():
                    self.eq(vdef, viewdefs2.get(iden))

    async def test_cortex_view_opts(self):
        '''
        Test that the view opts work
        '''
        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:int=11 ]')
            self.len(1, nodes)
            viewiden = core.view.iden

            nodes = await core.nodes('test:int=11', opts={'view': viewiden})
            self.len(1, nodes)

            with self.raises(s_exc.NoSuchView):
                await core.nodes('test:int=11', opts={'view': 'NOTAVIEW'})

    async def test_cortex_getLayer(self):
        async with self.getTestCore() as core:
            layr = core.view.layers[0]
            self.eq(layr, core.getLayer())
            self.eq(layr, core.getLayer(core.iden))
            self.none(core.getLayer('XXX'))

            view = core.view
            self.eq(view, core.getView())
            self.eq(view, core.getView(view.iden))
            self.eq(view, core.getView(core.iden))
            self.none(core.getView('xxx'))

    async def test_cortex_cron_deluser(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')
            await visi.setAdmin(True)

            asvisi = {'user': visi.iden}
            await core.stormlist('cron.add --daily 13:37 {$lib.print(woot)}', opts=asvisi)
            await core.auth.delUser(visi.iden)

            self.len(1, await core.callStorm('return($lib.cron.list())'))
            msgs = await core.stormlist('cron.list')
            self.stormIsInPrint('$lib.print(woot)', msgs)

    async def test_cortex_behold(self):
        async with self.getTestCore() as core:
            async with core.getLocalProxy() as prox:
                class TstServ(s_stormsvc.StormSvc):
                    _storm_svc_name = 'tstserv'
                    _storm_svc_vers = (0, 0, 2)
                    _storm_svc_pkgs = [
                        {  # type: ignore
                            'name': 'foo',
                            'version': (0, 0, 1),
                            'synapse_version': '>=2.100.0,<3.0.0',
                            'modules': [],
                            'commands': []
                        }
                    ]

                async def action():
                    await asyncio.sleep(0.1)
                    await core.callStorm('return($lib.view.get().fork())')
                    await core.callStorm('return($lib.cron.add(query="{meta:note=*}", hourly=30).pack())')
                    tdef = {'cond': 'node:add', 'storm': '[test:str="foobar"]', 'form': 'test:int'}
                    opts = {'vars': {'tdef': tdef}}
                    trig = await core.callStorm('return($lib.trigger.add($tdef))', opts=opts)
                    opts = {'vars': {'trig': trig['iden']}}

                    await core.callStorm('$lib.trigger.disable($trig)', opts=opts)
                    await core.callStorm('return($lib.trigger.del($trig))', opts=opts)

                    async with self.getTestDmon() as dmon:
                        dmon.share('tstservone', TstServ())
                        host, port = dmon.addr
                        surl = f'tcp://127.0.0.1:{port}/tstservone'
                        await core.callStorm(f'service.add alegitservice {surl}')
                        await core.callStorm('$lib.service.wait(alegitservice)')

                task = core.schedCoro(action())
                replay = s_common.envbool('SYNDEV_NEXUS_REPLAY')
                dlen = 9 if replay else 8

                data = []
                async for mesg in prox.behold():
                    data.append(mesg)
                    if len(data) == dlen:
                        break

                await asyncio.wait_for(task, timeout=1)
                self.eq(data[0]['event'], 'layer:add')
                self.gt(data[0]['offset'], 0)
                self.len(1, data[0]['gates'])
                self.true(type(data[0]['info']) is dict)
                self.true(type(data[0]['gates']) is tuple)
                self.len(1, data[0]['gates'])

                self.eq(data[1]['event'], 'view:add')
                self.gt(data[1]['offset'], data[0]['offset'])
                self.true(type(data[1]['info']) is dict)
                self.true(type(data[1]['gates']) is tuple)
                self.len(1, data[1]['gates'])

                self.eq(data[2]['event'], 'cron:add')
                self.gt(data[2]['offset'], data[1]['offset'])
                self.true(type(data[2]['info']) is dict)
                self.true(type(data[2]['gates']) is tuple)
                self.len(1, data[2]['gates'])

                view = await core.callStorm('return($lib.view.get().iden)')

                self.eq(data[3]['event'], 'trigger:add')
                self.gt(data[3]['offset'], data[2]['offset'])
                self.len(1, data[3]['gates'])
                self.false(data[3]['info']['async'])
                self.eq(data[3]['info']['cond'], 'node:add')
                self.true(data[3]['info']['enabled'])
                self.eq(data[3]['info']['form'], 'test:int')
                self.eq(data[3]['info']['storm'], '[test:str="foobar"]')
                self.eq(data[3]['info']['username'], 'root')
                self.eq(data[3]['info']['view'], view)

                self.eq(data[4]['event'], 'trigger:set')
                self.gt(data[4]['offset'], data[3]['offset'])
                self.len(1, data[4]['gates'])
                self.eq(data[4]['info']['name'], 'enabled')
                self.false(data[4]['info']['valu'])
                self.eq(data[4]['info']['view'], view)

                off = 5
                if replay:
                    self.eq(data[off]['event'], 'trigger:set')
                    self.gt(data[off]['offset'], data[3]['offset'])
                    self.len(1, data[off]['gates'])
                    self.eq(data[off]['info']['name'], 'enabled')
                    self.false(data[off]['info']['valu'])
                    self.eq(data[off]['info']['view'], view)
                    off += 1

                self.eq(data[off]['event'], 'trigger:del')
                self.gt(data[off]['offset'], data[4]['offset'])
                self.len(1, data[off]['gates'])
                self.nn(data[off]['info'].get('iden'))
                self.eq(data[off]['info']['view'], view)
                off += 1

                self.eq(data[off]['event'], 'svc:add')
                self.eq(data[off]['info']['name'], 'alegitservice')
                off += 1

                self.eq(data[off]['event'], 'svc:set')
                self.eq(data[off]['info']['name'], 'alegitservice')
                self.eq(data[off]['info']['svcname'], 'tstserv')
                self.eq(data[off]['info']['version'], (0, 0, 2))
                self.eq(data[off]['info']['iden'], data[off - 1]['info']['iden'])

    async def test_stormpkg_sad(self):
        base_pkg = {
            'name': 'boom',
            'desc': 'The boom Module',
            'version': (0, 0, 1),
            'synapse_version': '>=2.8.0,<3.0.0',
            'modules': [
                {
                    'name': 'boom.mod',
                    'storm': '''
                    function f(a) {return ($a)}
                    ''',
                },
            ],
            'commands': [
                {
                    'name': 'boom.cmd',
                    'storm': '''
                    $boomlib = $lib.import(boom.mod)
                    $retn = $boomlib.f($arg)
                    ''',
                },
            ],
        }
        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                pkg = copy.deepcopy(base_pkg)
                pkg.pop('name')
                with self.raises(s_exc.SchemaViolation) as cm:
                    await core.addStormPkg(pkg)
                self.eq(cm.exception.errinfo.get('mesg'),
                        "data must contain ['name'] properties")

                pkg = copy.deepcopy(base_pkg)
                pkg.pop('version')
                with self.raises(s_exc.SchemaViolation) as cm:
                    await core.addStormPkg(pkg)
                self.eq(cm.exception.errinfo.get('mesg'),
                        "data must contain ['version'] properties")

                pkg = copy.deepcopy(base_pkg)
                pkg['modules'][0].pop('name')
                with self.raises(s_exc.SchemaViolation) as cm:
                    await core.addStormPkg(pkg)
                self.eq(cm.exception.errinfo.get('mesg'),
                        "data.modules[0] must contain ['name'] properties")

                pkg = copy.deepcopy(base_pkg)
                pkg['commands'][0]['cmdargs'] = ((
                    '--debug',
                    {'default': False},
                    {'help': 'Words'},
                ),)
                with self.raises(s_exc.SchemaViolation) as cm:
                    await core.addStormPkg(pkg)
                self.eq(cm.exception.errinfo.get('mesg'),
                        "data.commands[0].cmdargs[0] must contain only specified items")

                pkg = copy.deepcopy(base_pkg)
                pkg['configvars'] = (
                    {'name': 'foo', 'varname': 'foo', 'desc': 'foo', 'scopes': ['self'],
                     'type': 'newp'},
                )
                with self.raises(s_exc.NoSuchType) as cm:
                    await core.addStormPkg(pkg)
                self.eq(cm.exception.errinfo.get('mesg'),
                        "Storm package boom has unknown config var type newp.")

                pkg = copy.deepcopy(base_pkg)
                pkg['configvars'] = (
                    {'name': 'foo', 'varname': 'foo', 'desc': 'foo', 'scopes': ['self'],
                     'type': ['inet:fqdn', ['str', 'newp']]},
                )
                with self.raises(s_exc.NoSuchType) as cm:
                    await core.addStormPkg(pkg)
                self.eq(cm.exception.errinfo.get('mesg'),
                        "Storm package boom has unknown config var type newp.")

                # Check no synapse_version and synapse_minversion > cortex version
                minver = list(s_version.version)
                minver[1] += 1
                minver = tuple(minver)

                pkg = copy.deepcopy(base_pkg)
                pkg.pop('synapse_version')
                pkg['synapse_minversion'] = minver
                pkgname = pkg.get('name')

                with self.raises(s_exc.BadVersion) as cm:
                    await core.addStormPkg(pkg)
                mesg = f'Storm package {pkgname} requires Synapse {minver} but Cortex is running {s_version.version}'
                self.eq(cm.exception.errinfo.get('mesg'), mesg)

    async def test_stormpkg_logs(self):
        '''
        Loading and unloading a Storm package logs an operator-visible message
        carrying the package name and version as structured log fields.
        '''
        def pkgmsgs(stream):
            return [m for m in stream.jsonlines() if 'Storm package: ' in m['message']]

        pkgdef = {
            'name': 'pkglogs',
            'version': '0.0.1',
            'synapse_version': '>=2.8.0,<3.0.0',
        }

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:

                # loading a package logs a structured message an operator can
                # watch for, carrying the package name and version
                with self.getLoggerStream('synapse.cortex') as stream:
                    await core.addStormPkg(pkgdef)

                msgs = pkgmsgs(stream)
                self.len(1, msgs)
                self.eq('Loaded Storm package: pkglogs@0.0.1.', msgs[0]['message'])
                self.eq({'pkg': 'pkglogs', 'vers': '0.0.1'}, msgs[0]['params'])

                # re-adding an identical def bounces before load/unload and logs nothing
                with self.getLoggerStream('synapse.cortex') as stream:
                    await core.addStormPkg(pkgdef)

                self.len(0, pkgmsgs(stream))

                # adding a changed def for the same package unloads the old
                # version and loads the new one
                newpkgdef = copy.deepcopy(pkgdef)
                newpkgdef['version'] = '0.0.2'

                with self.getLoggerStream('synapse.cortex') as stream:
                    await core.addStormPkg(newpkgdef)

                msgs = pkgmsgs(stream)
                self.len(2, msgs)
                self.eq('Unloaded Storm package: pkglogs@0.0.1.', msgs[0]['message'])
                self.eq({'pkg': 'pkglogs', 'vers': '0.0.1'}, msgs[0]['params'])
                self.eq('Loaded Storm package: pkglogs@0.0.2.', msgs[1]['message'])
                self.eq({'pkg': 'pkglogs', 'vers': '0.0.2'}, msgs[1]['params'])

                # dropping the package logs the unload
                with self.getLoggerStream('synapse.cortex') as stream:
                    await core.delStormPkg('pkglogs')

                msgs = pkgmsgs(stream)
                self.len(1, msgs)
                self.eq('Unloaded Storm package: pkglogs@0.0.2.', msgs[0]['message'])
                self.eq({'pkg': 'pkglogs', 'vers': '0.0.2'}, msgs[0]['params'])

                # a package stored from a prior run logs its load again at boot
                await core.addStormPkg(newpkgdef)

            with self.getLoggerStream('synapse.cortex') as stream:
                async with self.getTestCore(dirn=dirn) as core:
                    pass

            msgs = pkgmsgs(stream)
            self.len(1, msgs)
            self.eq('Loaded Storm package: pkglogs@0.0.2.', msgs[0]['message'])
            self.eq({'pkg': 'pkglogs', 'vers': '0.0.2'}, msgs[0]['params'])

    async def test_cortex_view_persistence(self):
        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                view = core.view
                NKIDS = 3
                for _ in range(NKIDS):
                    await view.fork()

                self.len(NKIDS + 1, core.layers)

            async with self.getTestCore(dirn=dirn) as core:
                self.len(NKIDS + 1, core.layers)
                for view in core.views.values():
                    if view == core.view:
                        continue
                    self.eq(core.view, view.parent)

    async def test_cortex_vars(self):

        async with self.getTestCore() as core:

            await core.auth.addUser('visi')
            async with core.getLocalProxy(user='visi') as proxy:
                with self.raises(s_exc.AuthDeny):
                    await proxy.setStormVar('hehe', 'haha')
                with self.raises(s_exc.AuthDeny):
                    await proxy.getStormVar('hehe')
                with self.raises(s_exc.AuthDeny):
                    await proxy.popStormVar('hehe')

            async with core.getLocalProxy() as proxy:
                self.eq('haha', await proxy.setStormVar('hehe', 'haha'))
                self.eq('haha', await proxy.getStormVar('hehe'))
                self.eq('hoho', await proxy.getStormVar('lolz', default='hoho'))
                self.eq('haha', await proxy.popStormVar('hehe'))
                self.eq('hoho', await proxy.popStormVar('lolz', default='hoho'))

    async def test_cortex_synclayersevents(self):
        async with self.getTestCoreAndProxy() as (core, proxy):
            baseoffs = await core.getNexsIndx()
            baselayr = core.getLayer()
            items = await alist(proxy.syncLayersEvents({}, wait=False))
            self.len(1, items)

            offsdict = {baselayr.iden: baseoffs}
            genr = core.syncLayersEvents(offsdict=offsdict, wait=True)
            nodes = await core.nodes('[ test:str=foo ]')
            node = nodes[0]

            item0 = await genr.__anext__()
            expect = (baseoffs, baselayr.iden, s_cortex.SYNC_NODEEDITS)
            expectedits = ((node.buid, 'test:str',
                            ((s_layer.EDIT_NODE_ADD, ('foo', 1), ()),
                             (s_layer.EDIT_PROP_SET, ('.created', node.props['.created'], None,
                                                      s_layer.STOR_TYPE_MINTIME), ()))),)
            self.eq(expect, item0[:3])
            self.eq(expectedits, item0[3])
            self.isin('time', item0[4])
            self.isin('user', item0[4])

            layr = await core.addLayer()
            layriden = layr['iden']
            await core.delLayer(layriden)

            item1 = await genr.__anext__()
            expect = (baseoffs + 1, layriden, s_cortex.SYNC_LAYR_ADD, (), {})
            self.eq(expect, item1)

            item1 = await genr.__anext__()
            expect = (baseoffs + 2, layriden, s_cortex.SYNC_LAYR_DEL, (), {})
            self.eq(expect, item1)

            layr = await core.addLayer()
            layriden = layr['iden']
            layr = core.getLayer(layriden)

            vdef = {'layers': (layriden,)}
            view = (await core.addView(vdef)).get('iden')

            item3 = await genr.__anext__()
            expect = (baseoffs + 3, layriden, s_cortex.SYNC_LAYR_ADD, (), {})
            self.eq(expect, item3)

            items = []
            syncevent = asyncio.Event()

            async def keep_pulling():
                syncevent.set()
                while True:
                    try:
                        item = await genr.__anext__()  # NOQA
                        items.append(item)
                    except Exception as e:
                        items.append(str(e))
                        break

            core.schedCoro(keep_pulling())
            await syncevent.wait()

            self.len(0, items)

            opts = {'view': view}
            nodes = await core.nodes('[ test:str=bar ]', opts=opts)
            node = nodes[0]

            self.len(1, items)
            item4 = items[0]

            expect = (baseoffs + 5, layr.iden, s_cortex.SYNC_NODEEDITS)
            expectedits = ((node.buid, 'test:str',
                            [(s_layer.EDIT_NODE_ADD, ('bar', 1), ()),
                             (s_layer.EDIT_PROP_SET, ('.created', node.props['.created'], None,
                                                      s_layer.STOR_TYPE_MINTIME), ())]),)

            self.eq(expect, item4[:3])
            self.eq(expectedits, item4[3])
            self.isin('time', item4[4])
            self.isin('user', item4[4])

        # Avoid races in cleanup, but do this after cortex is fini'd for coverage
        del genr

    async def test_cortex_syncindexevents(self):
        async with self.getTestCoreAndProxy() as (core, proxy):
            baseoffs = await core.getNexsIndx()
            baselayr = core.getLayer()

            # Make sure an empty log works with wait=False
            items = await alist(core.syncIndexEvents({}, wait=False))
            self.eq(items, [])

            # Test wait=True

            mdef = {'forms': ['test:str']}
            offsdict = {baselayr.iden: baseoffs}
            genr = core.syncIndexEvents(mdef, offsdict=offsdict, wait=True)
            nodes = await core.nodes('[ test:str=foo ]')
            node = nodes[0]

            item0 = await genr.__anext__()
            expectadd = (baseoffs, baselayr.iden, s_cortex.SYNC_NODEEDIT,
                         (node.buid, 'test:str', s_layer.EDIT_NODE_ADD, ('foo', s_layer.STOR_TYPE_UTF8), ()))
            self.eq(expectadd, item0)

            layr = await core.addLayer()
            layriden = layr['iden']
            await core.delLayer(layriden)

            item1 = await genr.__anext__()
            expectadd = (baseoffs + 1, layriden, s_cortex.SYNC_LAYR_ADD, ())
            self.eq(expectadd, item1)

            item2 = await genr.__anext__()
            expectdel = (baseoffs + 2, layriden, s_cortex.SYNC_LAYR_DEL, ())
            self.eq(expectdel, item2)

            layr = await core.addLayer()
            layriden = layr['iden']
            layr = core.getLayer(layriden)

            vdef = {'layers': (layriden,)}
            view = (await core.addView(vdef)).get('iden')
            opts = {'view': view}
            nodes = await core.nodes('[ test:str=bar ]', opts=opts)
            node = nodes[0]

            item3 = await genr.__anext__()
            expectadd = (baseoffs + 3, layriden, s_cortex.SYNC_LAYR_ADD, ())
            self.eq(expectadd, item3)

            item4 = await genr.__anext__()
            expectadd = (baseoffs + 5, layr.iden, s_cortex.SYNC_NODEEDIT,
                         (node.buid, 'test:str', s_layer.EDIT_NODE_ADD, ('bar', s_layer.STOR_TYPE_UTF8), ()))
            self.eq(expectadd, item4)

            # Make sure progress every 1000 layer log entries works
            await core.nodes('[inet:ipv4=192.168.1/20]')

            offsdict = {baselayr.iden: baseoffs + 1, layriden: baseoffs + 1}

            items = await alist(proxy.syncIndexEvents(mdef, offsdict=offsdict, wait=False))

            expect = (9999, baselayr.iden, s_cortex.SYNC_NODEEDIT,
                      (None, None, s_layer.EDIT_PROGRESS, (), ()))
            self.eq(expect[1:], items[1][1:])

            # Make sure that genr wakes up if a new layer occurs after it is already waiting
            offs = await core.getNexsIndx()
            offsdict = {baselayr.iden: offs, layriden: offs}

            event = asyncio.Event()

            async def taskfunc():
                items = []
                count = 0
                async for item in proxy.syncIndexEvents(mdef, offsdict=offsdict):
                    event.set()
                    items.append(item)
                    count += 1
                    if count >= 3:
                        return items

            task = core.schedCoro(taskfunc())
            nodes = await core.nodes('[ test:str=bar3 ]', opts=opts)
            await event.wait()

            # Add a layer and a new node to the layer
            layr = await core.addLayer()
            layriden = layr['iden']
            layr = core.getLayer(layriden)

            vdef = {'layers': (layriden,)}
            view = (await core.addView(vdef)).get('iden')
            opts = {'view': view}
            nodes = await core.nodes('[ test:str=bar2 ]', opts=opts)
            node = nodes[0]

            await asyncio.wait_for(task, 5.0)

            items = task.result()
            self.len(3, items)
            self.eq(items[1][1:], (layriden, s_cortex.SYNC_LAYR_ADD, ()))
            self.eq(items[2][1:3], (layriden, s_cortex.SYNC_NODEEDIT))

            # Avoid races in cleanup
            del genr

    async def test_syncindexevents_edits(self):
        # NOTE: This test was ported from test_lib_layer

        async with self.getTestCore() as core:
            layr = core.getLayer()
            await core.addTagProp('score', ('int', {}), {})
            offsdict = {
                layr.iden: await core.getNexsIndx(),
            }

            nodes = await core.nodes('[ test:str=foo ]')
            strnode = nodes[0]
            q = '[ inet:ipv4=1.2.3.4 :asn=42 .seen=(2012,2014) +#mytag:score=99 +#foo.bar=(2012, 2014) ]'
            nodes = await core.nodes(q)
            ipv4node = nodes[0]

            await core.nodes('inet:ipv4=1.2.3.4 test:str=foo | delnode')

            mdef = {'forms': ['test:str']}
            events = [e[3] for e in await alist(core.syncIndexEvents(mdef, offsdict=offsdict, wait=False))]
            self.eq(events, [
                (strnode.buid, 'test:str', s_layer.EDIT_NODE_ADD, ('foo', s_layer.STOR_TYPE_UTF8), ()),
                (strnode.buid, 'test:str', s_layer.EDIT_NODE_DEL, ('foo', s_layer.STOR_TYPE_UTF8), ()),
            ])

            mdef = {'props': ['.seen']}
            events = [e[3] for e in await alist(core.syncIndexEvents(mdef, offsdict=offsdict, wait=False))]
            ival = tuple([s_time.parse(x) for x in ('2012', '2014')])
            self.eq(events, [
                (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_PROP_SET, ('.seen', ival, None, s_layer.STOR_TYPE_IVAL), ()),
                (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_PROP_DEL, ('.seen', ival, s_layer.STOR_TYPE_IVAL), ()),
            ])

            mdef = {'props': ['inet:ipv4:asn']}
            events = [e[3] for e in await alist(core.syncIndexEvents(mdef, offsdict=offsdict, wait=False))]
            self.len(2, events)
            self.eq(events, [
                (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_PROP_SET, ('asn', 42, None, s_layer.STOR_TYPE_I64), ()),
                (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_PROP_DEL, ('asn', 42, s_layer.STOR_TYPE_I64), ()),
            ])

            mdef = {'tags': ['foo.bar']}
            events = [e[3] for e in await alist(core.syncIndexEvents(mdef, offsdict=offsdict, wait=False))]
            self.eq(events, [
                (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_TAG_SET, ('foo.bar', ival, None), ()),
                (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_TAG_DEL, ('foo.bar', ival), ()),
            ])

            mdefs = ({'tagprops': ['score']}, {'tagprops': ['mytag:score']})
            events = [e[3] for e in await alist(core.syncIndexEvents(mdef, offsdict=offsdict, wait=False))]
            for mdef in mdefs:
                events = [e[3] for e in await alist(core.syncIndexEvents(mdef, offsdict=offsdict, wait=False))]
                self.eq(events, [
                    (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_TAGPROP_SET,
                     ('mytag', 'score', 99, None, s_layer.STOR_TYPE_I64), ()),
                    (ipv4node.buid, 'inet:ipv4', s_layer.EDIT_TAGPROP_DEL,
                     ('mytag', 'score', 99, s_layer.STOR_TYPE_I64), ()),
                ])

    async def test_cortex_synclayersevents_slow(self):

        async with self.getTestCore() as core:

            layr00 = core.getLayer().iden
            layr01 = (await core.addLayer())['iden']
            view01 = (await core.addView({'layers': (layr01,)}))['iden']

            indx = await core.getNexsIndx()

            offsdict = {
                layr00: indx,
                layr01: indx,
            }

            genr = None

            try:

                # test that a slow consumer can continue to stream edits
                # even if a layer exceeds the window maxsize

                oldv = s_layer.WINDOW_MAXSIZE
                s_layer.WINDOW_MAXSIZE = 2

                genr = core.syncLayersEvents(offsdict=offsdict, wait=True)

                nodes = await core.nodes('[ test:str=foo ]')
                item = await asyncio.wait_for(genr.__anext__(), timeout=2)
                self.eq(s_common.uhex(nodes[0].iden()), item[3][0][0])

                # we should now be in live sync
                # and the empty layer will be pulling from the window

                nodes = await core.nodes('[ test:str=bar ]')
                item = await asyncio.wait_for(genr.__anext__(), timeout=2)
                self.eq(s_common.uhex(nodes[0].iden()), item[3][0][0])

                # add more nodes than the window size without consuming from the genr

                opts = {
                    'view': view01,
                    'vars': {
                        'cnt': (cnt := s_layer.WINDOW_MAXSIZE * 10 + 2),
                    },
                }
                nodes = await core.nodes('for $i in $lib.range($cnt) { [ test:str=$i ] }', opts=opts)
                items = [await asyncio.wait_for(genr.__anext__(), timeout=2) for _ in range(cnt)]
                self.sorteq(
                    [s_common.uhex(n.iden()) for n in nodes],
                    [item[3][0][0] for item in items],
                )

            finally:
                s_layer.WINDOW_MAXSIZE = oldv
                if genr is not None:
                    del genr

    async def test_synclayersevents_layerdel_catchup(self):

        genr = None

        async with self.getTestCore() as core:

            layr00 = core.getLayer().iden
            layr01 = (await core.addLayer())['iden']
            view01 = (await core.addView({'layers': (layr01,)}))['iden']

            indx = await core.getNexsIndx()

            offsdict = {
                layr00: indx,
                layr01: indx,
            }

            buid00 = await core.callStorm('[ test:str=00 ] return($lib.hex.decode($node.iden()))')
            buid01 = await core.callStorm('[ test:str=01 ] return($lib.hex.decode($node.iden()))', opts={'view': view01})
            buid02 = await core.callStorm('[ test:str=02 ] return($lib.hex.decode($node.iden()))', opts={'view': view01})
            buid03 = await core.callStorm('[ test:str=03 ] return($lib.hex.decode($node.iden()))')

            genr = core.syncLayersEvents(offsdict=offsdict, wait=True)

            # catch-up sync

            item = await asyncio.wait_for(genr.__anext__(), timeout=2)
            self.eq([layr00, buid00], [item[1], item[3][0][0]])

            item = await asyncio.wait_for(genr.__anext__(), timeout=2)
            self.eq([layr01, buid01], [item[1], item[3][0][0]])

            await core.delView(view01)
            await core.delLayer(layr01)

            item = await asyncio.wait_for(genr.__anext__(), timeout=2)
            self.eq([layr00, buid03], [item[1], item[3][0][0]])

            item = await asyncio.wait_for(genr.__anext__(), timeout=2)
            self.eq([layr01, s_cortex.SYNC_LAYR_DEL], [item[1], item[2]])

            wind = tuple(core.nodeeditwindows)[0]
            self.len(1, wind.linklist)  # the del event

            buid04 = await core.callStorm('[ test:str=04 ] return($lib.hex.decode($node.iden()))')
            self.len(2, wind.linklist)  # ...plus the new node

            # live sync

            item = await asyncio.wait_for(genr.__anext__(), timeout=2)
            self.eq([layr00, buid04], [item[1], item[3][0][0]])
            self.len(0, wind.linklist) # del event gets skipped since it was already sent

        del genr

    async def test_cortex_all_layr_read(self):
        async with self.getTestCore() as core:
            layr = core.getView().layers[0].iden
            visi = await core.auth.addUser('visi')
            visi.confirm(('layer', 'read'), gateiden=layr)

        async with self.getRegrCore('2.0-layerv2tov3') as core:
            layr = core.getView().layers[0].iden
            visi = await core.auth.addUser('visi')
            visi.confirm(('layer', 'read'), gateiden=layr)

    async def test_cortex_export(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            await core.auth.rootuser.setPasswd('secret')

            host, port = await core.addHttpsPort(0, host='127.0.0.1')

            altview = await core.callStorm('$layr = $lib.layer.add() return($lib.view.add(layers=($layr.iden,)).iden)')

            await core.addTagProp('user', ('str', {}), {'doc': 'real nice tagprop ya got there'})
            await core.addTagProp('rank', ('int', {}), {'doc': 'be a shame if'})
            await core.addTagProp('file', ('file:path', {}), {'doc': 'something happened to it'})

            await core.nodes('[ inet:email=visi@vertex.link +#visi.woot:rank=43 +#foo.bar:user=vertex ]')
            await core.nodes('[ inet:fqdn=hehe.com ]')
            await core.nodes('[ media:news=* :title="Vertex Project Winning" +#visi:file="/foo/bar/baz" +#visi.woot:rank=1 +(refs)> { inet:email=visi@vertex.link inet:fqdn=hehe.com } ]')

            async with core.getLocalProxy() as proxy:

                opts = {'scrub': {'include': {'tags': ('visi',)}}}
                podes = []
                async for p in proxy.exportStorm('media:news inet:email', opts=opts):
                    if not podes:
                        tasks = [t for t in core.boss.tasks.values() if t.name == 'storm:export']
                        self.true(len(tasks) == 1 and tasks[0].info.get('view') == core.view.iden)
                    podes.append(p)

                self.len(2, podes)
                news = [p for p in podes if p[0][0] == 'media:news'][0]
                email = [p for p in podes if p[0][0] == 'inet:email'][0]

                self.nn(email[1]['tags']['visi'])
                self.nn(email[1]['tags']['visi.woot'])
                self.none(email[1]['tags'].get('foo'))
                self.none(email[1]['tags'].get('foo.bar'))
                self.len(1, email[1]['tagprops'])
                self.eq(email[1]['tagprops'], {'visi.woot': {'rank': 43}})
                self.len(2, news[1]['tagprops'])
                self.eq(news[1]['tagprops'], {'visi': {'file': '/foo/bar/baz'}, 'visi.woot': {'rank': 1}})
                self.len(1, news[1]['edges'])
                self.eq(news[1]['edges'][0], ('refs', '2346d7bed4b0fae05e00a413bbf8716c9e08857eb71a1ecf303b8972823f2899'))

                # concat the bytes and add back to the axon
                byts = b''.join(s_msgpack.en(p) for p in podes)
                size, sha256b = await core.axon.put(byts)
                sha256 = s_common.ehex(sha256b)

                opts = {'view': altview, 'vars': {'sha256': sha256}}
                self.eq(2, await proxy.callStorm('return($lib.feed.fromAxon($sha256))', opts=opts))
                self.len(1, await core.nodes('media:news -(refs)> *', opts={'view': altview}))
                self.eq(2, await proxy.feedFromAxon(sha256))

                opts['limit'] = 1
                self.len(1, await alist(proxy.exportStorm('media:news inet:email', opts=opts)))

            async with self.getHttpSess(port=port) as sess:
                resp = await sess.post(f'https://localhost:{port}/api/v1/storm/export')
                self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)

            async with self.getHttpSess(port=port, auth=('visi', 'secret')) as sess:
                body = {'query': 'inet:ipv4', 'opts': {'user': core.auth.rootuser.iden}}
                async with sess.get(f'https://localhost:{port}/api/v1/storm/export', json=body) as resp:
                    self.eq(resp.status, http.HTTPStatus.FORBIDDEN)

            async with self.getHttpSess(port=port, auth=('root', 'secret')) as sess:

                resp = await sess.post(f'https://localhost:{port}/api/v1/storm/export')
                self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                reply = await resp.json()
                self.eq('err', reply.get('status'))
                self.eq('SchemaViolation', reply.get('code'))

                body = {
                    'query': 'media:news inet:email',
                    'opts': {'scrub': {'include': {'tags': ('visi',)}}},
                }
                resp = await sess.post(f'https://localhost:{port}/api/v1/storm/export', json=body)
                self.eq(resp.status, http.HTTPStatus.OK)
                byts = await resp.read()

                podes = [i[1] for i in s_msgpack.Unpk().feed(byts)]

                news = [p for p in podes if p[0][0] == 'media:news'][0]
                email = [p for p in podes if p[0][0] == 'inet:email'][0]

                self.nn(email[1]['tags']['visi'])
                self.nn(email[1]['tags']['visi.woot'])
                self.none(email[1]['tags'].get('foo'))
                self.none(email[1]['tags'].get('foo.bar'))
                self.len(1, news[1]['edges'])
                self.eq(news[1]['edges'][0], ('refs', '2346d7bed4b0fae05e00a413bbf8716c9e08857eb71a1ecf303b8972823f2899'))

                body = {'query': 'inet:ipv4=asdfasdf'}
                resp = await sess.post(f'https://localhost:{port}/api/v1/storm/export', json=body)
                retval = await resp.json()
                self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                self.eq('err', retval['status'])
                self.eq('BadTypeValu', retval['code'])

            async def boom(*args, **kwargs):
                for x in (): yield x
                raise s_exc.BadArg()

            core.axon.iterMpkFile = boom
            with self.raises(s_exc.BadArg):
                await core.feedFromAxon(s_common.ehex(sha256b))

    async def test_cortex_export_toaxon(self):
        async with self.getTestCore() as core:
            await core.nodes('[inet:dns:a=(vertex.link, 1.2.3.4)]')
            size, sha256 = await core.exportStormToAxon('.created')
            byts = b''.join([b async for b in core.axon.get(s_common.uhex(sha256))])
            self.isin(b'vertex.link', byts)

    async def test_cortex_lookup_mode(self):
        async with self.getTestCoreAndProxy() as (_core, proxy):
            retn = await proxy.count('[inet:email=foo.com@vertex.link]')
            self.eq(1, retn)

            opts = {'mode': 'lookup'}
            retn = await proxy.count('foo.com@vertex.link', opts=opts)
            self.eq(1, retn)

    async def test_tag_model(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')
            asvisi = {'user': visi.iden}

            self.len(0, await core.callStorm('return($lib.model.tags.list())'))

            self.none(await core.callStorm('return($lib.model.tags.get(foo.bar))'))
            self.none(await core.callStorm('return($lib.model.tags.pop(foo.bar, regex))'))

            with self.raises(s_exc.SchemaViolation):
                await core.nodes('$lib.model.tags.set(cno.cve, newp, newp)')

            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.model.tags.set(cno.cve, regex, ())', opts=asvisi)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.model.tags.pop(cno.cve, regex)', opts=asvisi)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.model.tags.del(cno.cve)', opts=asvisi)

            await core.nodes('''
                $regx = ($lib.null, $lib.null, "[0-9]{4}", "[0-9]{5}")
                $lib.model.tags.set(cno.cve, regex, $regx)
            ''')

            nodes = await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.12345 ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.foo ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.hehe ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.123456 ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.12345 ]')

            nodes = await core.nodes('[ test:str=beep +?#cno.cve.12345 ]')
            self.len(1, nodes)
            self.none(nodes[0].get('#cno'))
            self.none(nodes[0].get('#cno.cve'))
            self.none(nodes[0].get('#cno.cve.12345'))

            self.eq((None, None, '[0-9]{4}', '[0-9]{5}'), await core.callStorm('''
                return($lib.model.tags.pop(cno.cve, regex))
            '''))

            self.none(await core.callStorm('return($lib.model.tags.pop(cno.cve, regex))'))

            await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.hehe ]')

            await core.setTagModel('cno.cve', 'regex', (None, None, '[0-9]{4}', '[0-9]{5}'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.haha ]')

            self.eq((False, None), await core.callStorm('return($lib.trycast(syn:tag, cno.cve.2021.haha))'))

            with self.raises(s_exc.BadTypeValu):
                await core.callStorm('return($lib.cast(syn:tag, cno.cve.2021.haha))')

            self.none(await core.callStorm('$lib.model.tags.del(cno.cve)'))
            self.none(await core.callStorm('return($lib.model.tags.get(cno.cve))'))

            await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.haha ]')

            # clear out the #cno.cve tags and test prune behavior.
            await core.nodes('#cno.cve [ -#cno.cve ]')

            await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.12345.foo +#cno.cve.2021.55555.bar ]')

            await core.nodes('$lib.model.tags.set(cno.cve, prune, (2))')

            # test that the pruning behavior detects non-leaf boundaries
            nodes = await core.nodes('[ inet:ipv4=1.2.3.4 -#cno.cve.2021.55555 ]')
            self.sorteq(('cno', 'cno.cve', 'cno.cve.2021', 'cno.cve.2021.12345', 'cno.cve.2021.12345.foo'), [t[0] for t in nodes[0].getTags()])

            # double delete shouldn't prune
            nodes = await core.nodes('[ inet:ipv4=1.2.3.4 -#cno.cve.2021.55555 ]')
            self.sorteq(('cno', 'cno.cve', 'cno.cve.2021', 'cno.cve.2021.12345', 'cno.cve.2021.12345.foo'), [t[0] for t in nodes[0].getTags()])

            # test that the pruning behavior stops at the correct level
            nodes = await core.nodes('[ inet:ipv4=1.2.3.4 -#cno.cve.2021.12345.foo ]')
            self.sorteq(('cno', 'cno.cve', 'cno.cve.2021', 'cno.cve.2021.12345'), [t[0] for t in nodes[0].getTags()])

            # test that the pruning behavior detects when it needs to prune
            nodes = await core.nodes('[ inet:ipv4=1.2.3.4 -#cno.cve.2021.12345 ]')
            self.len(1, nodes)
            self.eq((('cno', (None, None)),), nodes[0].getTags())

            # test that the prune caches get cleared correctly
            await core.nodes('$lib.model.tags.pop(cno.cve, prune)')
            await core.nodes('[ inet:ipv4=1.2.3.4 +#cno.cve.2021.12345 ]')
            nodes = await core.nodes('[ inet:ipv4=1.2.3.4 -#cno.cve.2021.12345 ]')
            self.len(1, nodes)
            self.sorteq(('cno', 'cno.cve', 'cno.cve.2021'), [t[0] for t in nodes[0].getTags()])

            with self.raises(s_exc.SchemaViolation):
                await core.nodes('$lib.model.tags.set(cno.cve, prune, (0))')

    async def test_cortex_iterrows(self):

        async with self.getTestCoreAndProxy() as (core, prox):
            await core.addTagProp('score', ('int', {}), {})

            nodes = await core.nodes('[(inet:ipv4=1 :asn=10 .seen=(2016, 2017) +#foo=(2020,2021) +#foo:score=42)]')
            self.len(1, nodes)
            buid1 = nodes[0].buid

            nodes = await core.nodes('[(inet:ipv4=2 :asn=20 .seen=(2015, 2016) +#foo=(2019,2020) +#foo:score=41)]')
            self.len(1, nodes)
            buid2 = nodes[0].buid

            nodes = await core.nodes('[(inet:ipv4=3 :asn=30 .seen=(2015, 2016) +#foo=(2018, 2020) +#foo:score=99)]')
            self.len(1, nodes)
            buid3 = nodes[0].buid

            self.len(1, await core.nodes('[test:str=yolo]'))
            self.len(1, await core.nodes('[test:str=$valu]', opts={'vars': {'valu': 'z' * 500}}))

            badiden = 'xxx'
            with self.raises(s_exc.NoSuchLayer):
                await alist(prox.iterPropRows(badiden, 'inet:ipv4', 'asn'))

            # rows are (buid, valu) tuples
            layriden = core.view.layers[0].iden
            rows = await alist(prox.iterPropRows(layriden, 'inet:ipv4', 'asn'))

            self.eq((10, 20, 30), tuple(sorted([row[1] for row in rows])))

            with self.raises(s_exc.NoSuchLayer):
                await alist(prox.iterUnivRows(badiden, '.seen'))

            # rows are (buid, valu) tuples
            rows = await alist(prox.iterUnivRows(layriden, '.seen'))

            tm = lambda x, y: (s_time.parse(x), s_time.parse(y))  # NOQA
            ivals = (tm('2015', '2016'), tm('2015', '2016'), tm('2016', '2017'))
            self.eq(ivals, tuple(sorted([row[1] for row in rows])))

            # iterFormRows
            with self.raises(s_exc.NoSuchLayer):
                await alist(prox.iterFormRows(badiden, 'inet:ipv4'))

            rows = await alist(prox.iterFormRows(layriden, 'inet:ipv4'))
            self.eq([(buid1, 1), (buid2, 2), (buid3, 3)], rows)

            # iterTagRows
            expect = sorted(
                [
                    (buid1, (tm('2020', '2021'), 'inet:ipv4')),
                    (buid2, (tm('2019', '2020'), 'inet:ipv4')),
                    (buid3, (tm('2018', '2020'), 'inet:ipv4')),
                ], key=lambda x: x[0])

            with self.raises(s_exc.NoSuchLayer):
                await alist(prox.iterTagRows(badiden, 'foo', form='newpform', starttupl=(expect[1][0], 'newpform')))

            rows = await alist(prox.iterTagRows(layriden, 'foo', form='newpform', starttupl=(expect[1][0], 'newpform')))
            self.eq([], rows)

            rows = await alist(prox.iterTagRows(layriden, 'foo', form='inet:ipv4'))
            self.eq(expect, rows)

            rows = await alist(prox.iterTagRows(layriden, 'foo', form='inet:ipv4', starttupl=(expect[1][0],
                                                'inet:ipv4')))
            self.eq(expect[1:], rows)

            expect = [
                (buid2, 41,),
                (buid1, 42,),
                (buid3, 99,),
            ]

            with self.raises(s_exc.NoSuchLayer):
                await alist(prox.iterTagPropRows(badiden, 'foo', 'score', form='inet:ipv4', stortype=s_layer.STOR_TYPE_I64, startvalu=42))

            rows = await alist(prox.iterTagPropRows(layriden, 'foo', 'score', form='inet:ipv4',
                                                    stortype=s_layer.STOR_TYPE_I64, startvalu=42))
            self.eq(expect[1:], rows)

    async def test_cortex_storage_v1(self):

        async with self.getRegrCore('cortex-storage-v1') as core:

            mdef = await core.callStorm('return($lib.macro.get(woot))')
            self.true(core.cellvers.get('cortex:storage') >= 1)

            self.eq(core.auth.rootuser.iden, mdef['user'])
            self.eq(core.auth.rootuser.iden, mdef['creator'])

            self.eq(1673371514938, mdef['created'])
            self.eq(1673371514938, mdef['updated'])
            self.eq('$lib.print("hi there")', mdef['storm'])

            msgs = await core.stormlist('macro.exec woot')
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('hi there', msgs)

    async def test_cortex_depr_props_warning(self):

        conf = {
            'modules': [
                'synapse.tests.test_datamodel.DeprecatedModel',
            ]
        }

        with self.getTestDir() as dirn:
            with self.getLoggerStream('synapse.cortex') as stream:

                async with self.getTestCore(conf=conf, dirn=dirn) as core:

                    # Create a test:deprprop so it doesn't generate a warning
                    await core.callStorm('[test:dep:easy=foobar :guid=*]')

                    # Lock test:deprprop:ext and .pdep so they don't generate a warning
                    await core.callStorm('model.deprecated.lock test:dep:str')
                    await core.callStorm('model.deprecated.lock ".pdep"')

                # Check that we saw the warnings
                data = stream.getvalue()
                self.eq(1, data.count('deprecated properties unlocked'))
                self.isin('deprecated properties unlocked and not in use', data)

                match = regex.search(r'Detected (?P<count>\d+) deprecated properties', data)
                count = int(match.groupdict().get('count'))

                stream.clear()

                async with self.getTestCore(conf=conf, dirn=dirn) as core:
                    pass

                # Check that the warnings are gone now
                data = stream.getvalue()
                self.eq(1, data.count('deprecated properties unlocked'))
                self.isin(f'Detected {count - 4} deprecated properties', data)

    async def test_cortex_stor_migr_dmon_ddef_view(self):

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:
                iden = s_common.guid()
                ddef = {
                    'iden': iden,
                    'user': core.auth.rootuser.iden,
                    'storm': '$lib.print(hi)',
                    'view': core.getView().iden,
                    'enabled': True,
                    'extra': 'shouldberemoved',
                }
                core.cortexdata.getSubKeyVal('storm:dmons:').set(iden, ddef)
                # Regress the storage version so migration 7 runs on next start
                core.cellvers.set('cortex:storage', 6)

            async with self.getTestCore(dirn=dirn) as core:
                subkv = core.cortexdata.getSubKeyVal('storm:dmons:')
                migrated = subkv.get(iden)
                self.nn(migrated)
                self.notin('view', migrated)
                self.notin('extra', migrated)
                self.eq(migrated['iden'], iden)
                self.eq(migrated['storm'], '$lib.print(hi)')
                self.eq(migrated['user'], core.auth.rootuser.iden)
                self.true(migrated['enabled'])

    async def test_cortex_stor_migr_backfill_created(self):

        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn) as core:

                deflayr = core.getLayer().iden
                defview = core.getView().iden

                layr00 = (await core.addLayer()).get('iden')
                layr01 = (await core.addLayer()).get('iden')

                view00 = (await core.addView({'layers': (layr00,)})).get('iden')
                view01 = (await core.addView({'layers': (layr01,)})).get('iden')

                q = 'return($lib.trigger.add(({"cond": "node:add", "form": "inet:fqdn", "storm": "[ +#foo ]"})).iden)'
                trig00 = await core.callStorm(q, opts={'view': view00})
                trig01 = await core.callStorm(q, opts={'view': view00})
                trig02 = await core.callStorm(q, opts={'view': view01})

                q = 'return($lib.cron.add(query="$lib.print(hi)", hourly=30).iden)'
                cron00 = await core.callStorm(q)
                cron01 = await core.callStorm(q)
                cron02 = await core.callStorm(q)

                layrdefs = core.cortexdata.getSubKeyVal('layer:info:')
                viewdefs = core.cortexdata.getSubKeyVal('view:info:')
                apptdefs = core.cortexdata.getSubKeyVal('agenda:appt:')
                trigdefs00 = core.cortexdata.getSubKeyVal(f'view:{view00}:trigger:')
                trigdefs01 = core.cortexdata.getSubKeyVal(f'view:{view01}:trigger:')

                created = {
                    'layr01': layrdefs.get(layr01)['created'],
                    'view01': viewdefs.get(view01)['created'],
                    'trig01': trigdefs00.get(trig01)['created'],
                    'cron02': apptdefs.get(cron02)['created'],
                }
                self.true(all(v > 0 for v in created.values()))

                def strip(subkv, iden, delkey=True):
                    info = subkv.get(iden)
                    if delkey:
                        info.pop('created')
                    else:
                        info['created'] = None
                    subkv.set(iden, info)

                strip(layrdefs, deflayr)
                strip(layrdefs, layr00)
                strip(viewdefs, defview)
                strip(viewdefs, view00)
                strip(trigdefs00, trig00)
                strip(trigdefs01, trig02)
                strip(apptdefs, cron00, delkey=False)
                strip(apptdefs, cron01)

                self.notin('created', layrdefs.get(layr00))
                self.none(apptdefs.get(cron00)['created'])

                # Regress the storage version so migration 8 runs on next start
                core.cellvers.set('cortex:storage', 7)

            async with self.getTestCore(dirn=dirn) as core:

                self.eq(8, core.cellvers.get('cortex:storage'))

                layrdefs = core.cortexdata.getSubKeyVal('layer:info:')
                viewdefs = core.cortexdata.getSubKeyVal('view:info:')
                apptdefs = core.cortexdata.getSubKeyVal('agenda:appt:')
                trigdefs00 = core.cortexdata.getSubKeyVal(f'view:{view00}:trigger:')
                trigdefs01 = core.cortexdata.getSubKeyVal(f'view:{view01}:trigger:')

                for iden in (deflayr, layr00):
                    self.eq(0, layrdefs.get(iden)['created'])
                    self.eq(0, core.getLayer(iden).layrinfo['created'])

                self.eq(created['layr01'], layrdefs.get(layr01)['created'])
                self.eq(created['layr01'], core.getLayer(layr01).layrinfo['created'])

                for iden in (defview, view00):
                    self.eq(0, viewdefs.get(iden)['created'])
                    self.eq(0, core.getView(iden).info['created'])

                self.eq(created['view01'], viewdefs.get(view01)['created'])
                self.eq(created['view01'], core.getView(view01).info['created'])

                self.eq(0, trigdefs00.get(trig00)['created'])
                self.eq(0, trigdefs01.get(trig02)['created'])
                self.eq(created['trig01'], trigdefs00.get(trig01)['created'])

                self.eq(0, core.getView(view00).triggers.get(trig00).tdef['created'])
                self.eq(0, core.getView(view01).triggers.get(trig02).tdef['created'])
                self.eq(created['trig01'], core.getView(view00).triggers.get(trig01).tdef['created'])

                self.eq(0, apptdefs.get(cron00)['created'])
                self.eq(0, apptdefs.get(cron01)['created'])
                self.eq(created['cron02'], apptdefs.get(cron02)['created'])

                self.eq(0, core.agenda.appts[cron00].created)
                self.eq(0, core.agenda.appts[cron01].created)
                self.eq(created['cron02'], core.agenda.appts[cron02].created)

                nodes = await core.nodes(f'syn:cron={cron00}')
                self.eq(0, nodes[0].get('.created'))

                nodes = await core.nodes(f'syn:cron={cron02}')
                self.eq(created['cron02'], nodes[0].get('.created'))

                nodes = await core.nodes(f'syn:trigger={trig00}', opts={'view': view00})
                self.eq(0, nodes[0].get('.created'))

                nodes = await core.nodes(f'syn:trigger={trig01}', opts={'view': view00})
                self.eq(created['trig01'], nodes[0].get('.created'))

    async def test_cortex_taxonomy_migr(self):

        async with self.getRegrCore('2.157.0-taxonomy-rename') as core:

            self.true(core.cellvers.get('cortex:extmodel') >= 1)

            self.len(4, await core.nodes('meta:taxonomy'))

            nodes = await core.nodes('meta:taxonomy:desc')
            self.len(2, nodes)
            self.eq(nodes[0].props.get('desc'), 'another old interface')
            self.eq(nodes[1].props.get('desc'), 'old interface')

            self.none(core.model.ifaces.get('taxonomy'))
            self.none(core.model.formsbyiface.get('taxonomy'))

            q = '''
            $typeinfo = ({'interfaces': ['taxonomy']})
            $lib.model.ext.addForm(_auto:taxonomy, taxonomy, ({}), $typeinfo)
            [ _auto:taxonomy=auto.foo :desc='automatically updated']
            '''
            await core.nodes(q)

            self.len(1, await core.nodes('meta:taxonomy:desc="automatically updated"'))

            self.none(core.model.ifaces.get('taxonomy'))
            self.none(core.model.formsbyiface.get('taxonomy'))
            self.isin('_auto:taxonomy', core.model.formsbyiface.get('meta:taxonomy'))

    async def test_cortex_modelrev_task(self):

        async def dummy(self):
            await asyncio.Future()

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core00:
                await self.waitForActiveMigration(core00)

            with patch('synapse.lib.modelrev.ModelRev.revCoreLayers', dummy):
                conf01 = {'mirror': 'tcp://root:root@127.0.0.1:0'}
                async with self.getTestCore(dirn=dirn, conf=conf01) as core01:

                    await core01.promote(graceful=False)
                    await asyncio.sleep(0)

                    task = await core01.callStorm('''
                        for $task in $lib.task.list() {
                            if ($task.name = "cortex:migration:layers") {
                                return($task)
                            }
                        }
                    ''')
                    self.nn(task)
                    self.true(task['protected'])
                    self.true(task['background'])

                    self.true(await core01.isCellActive())

                    # automation tasks start concurrently with the migration
                    self.nn(core01.view.trigtask)

                    emesg = 'Task cortex:migration:layers is protected.'

                    # cannot kill through exposed Storm APIs

                    opts = {'vars': {'iden': task['iden']}}

                    with self.raises(s_exc.SynErr) as cm:
                        await core01.nodes('task.kill $iden', opts=opts)
                    self.eq(cm.exception.get('mesg'), emesg)

                    with self.raises(s_exc.SynErr) as cm:
                        await core01.nodes('ps.kill $iden', opts=opts)
                    self.eq(cm.exception.get('mesg'), emesg)

                    # cannot kill through exposed Telepath APIs

                    async with core01.getLocalProxy() as proxy:

                        with self.raises(s_exc.SynErr) as cm:
                            await proxy.killTask(task['iden'])
                        self.eq(cm.exception.get('mesg'), emesg)

                        with self.raises(s_exc.SynErr) as cm:
                            await proxy.kill(task['iden'])
                        self.eq(cm.exception.get('mesg'), emesg)

                    # internal kill still works

                    self.nn(rtask := core01.boss.get(task['iden']))
                    await rtask.kill(safe=False)
                    self.none(core01.boss.get(task['iden']))

    async def test_cortex_automation_during_migration(self):

        evnt = asyncio.Event()

        async def dummy(self):
            await evnt.wait()

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core00:
                tdef = {'cond': 'node:add', 'form': 'inet:fqdn', 'storm': '[test:str=triggered]'}
                await core00.view.addTrigger(tdef)
                await self.waitForActiveMigration(core00)

            with patch('synapse.lib.modelrev.ModelRev.revCoreLayers', dummy):
                conf01 = {'mirror': 'tcp://root:root@127.0.0.1:0'}
                async with self.getTestCore(dirn=dirn, conf=conf01) as core01:

                    await core01.promote(graceful=False)
                    await asyncio.sleep(0)

                    # trigger fires during migration (not silently dropped)
                    await core01.nodes('[inet:fqdn=vertex.link]')
                    self.len(1, await core01.nodes('test:str=triggered'))

                    # trigger task is alive while migration is blocked
                    self.nn(core01.view.trigtask)

                    evnt.set()
                    await self.waitForActiveMigration(core01)

    async def test_cortex_vaults(self):
        '''
        Simple usage testing.
        '''
        async with self.getTestCore() as core:

            vtype1 = 'synapse-test1'
            vtype2 = 'synapse-test2'

            # Create some test users
            visi1 = await core.auth.addUser('visi1')
            visi2 = await core.auth.addUser('visi2')
            contributor = await core.auth.addRole('contributor')
            await visi1.grant(contributor.iden)

            gvault = {
                'name': 'global1',
                'type': vtype1,
                'scope': 'global',
                'owner': None,
                'configs': {},
                'secrets': {},
            }
            giden = await core.addVault(gvault)

            rvault = {
                'name': 'role1',
                'type': vtype1,
                'scope': 'role',
                'owner': contributor.iden,
                'configs': {},
                'secrets': {},
            }
            riden = await core.addVault(rvault)

            uvault = {
                'name': 'user1',
                'type': vtype1,
                'scope': 'user',
                'owner': visi1.iden,
                'configs': {},
                'secrets': {},
            }
            uiden = await core.addVault(uvault)

            svault = {
                'name': 'unscoped1',
                'type': vtype1,
                'scope': None,
                'owner': visi1.iden,
                'configs': {},
                'secrets': {},
            }
            siden = await core.addVault(svault)

            vault = await core.getVault(giden)
            self.eq(vault.get('iden'), giden)

            vault = await core.getVaultByName('global1')
            self.eq(vault.get('iden'), giden)

            vault = await core.getVaultByType(vtype1, visi1.iden, scope='global')
            self.eq(vault.get('iden'), giden)

            vault = await core.getVaultByType(vtype1, visi1.iden, scope='role')
            self.eq(vault.get('iden'), riden)

            vault = await core.getVaultByType(vtype1, visi1.iden, scope='user')
            self.eq(vault.get('iden'), uiden)

            vault = await core.reqVault(giden)
            self.eq(vault.get('iden'), giden)

            vault = await core.reqVaultByName('global1')
            self.eq(vault.get('iden'), giden)
            self.eq(vault.get('name'), 'global1')

            vault = await core.reqVaultByType(vtype1, visi1.iden, scope='global')
            self.eq(vault.get('iden'), giden)

            self.true(await core.setVaultConfigs(giden, 'color', 'orange'))
            self.true(await core.setVaultSecrets(giden, 'apikey', 'foobar'))

            await core.replaceVaultConfigs(giden, {'rubiks': 'cube'})
            vault = await core.reqVault(giden)
            self.eq({'rubiks': 'cube'}, vault['configs'])

            await core.replaceVaultSecrets(giden, {'secret': 'squirrel'})
            vault = await core.reqVault(giden)
            self.eq({'secret': 'squirrel'}, vault['secrets'])

            vaults = await core.getVaults()
            self.len(4, vaults)

            self.true(await core.setVaultPerm(giden, visi1.iden, s_cell.PERM_EDIT))

            self.true(await core.renameVault(giden, 'global2'))
            vault = await core.reqVaultByName('global2')
            self.eq(vault.get('iden'), giden)
            self.eq(vault.get('name'), 'global2')

            with self.raises(s_exc.DupName):
                await core.renameVault(giden, 'global2')

            self.none(await core.delVault('asdf'))

            await core.delVault(giden)
            vaults = await core.getVaults()
            self.len(3, vaults)

            # permission checks when a user is given
            await core.setVaultSecrets(riden, 'apikey', 'rolesecret')
            await core.setVaultSecrets(uiden, 'apikey', 'usersecret')

            newp = s_common.guid()
            self.none(await core.getVault(newp, user=visi2))
            self.none(await core.getVaultByName('newp', user=visi2))
            self.none(await core.getVaultByType(vtype1, visi2.iden, scope='user', user=visi2))

            with self.raises(s_exc.NoSuchIden):
                await core.reqVault(newp, user=visi2)

            with self.raises(s_exc.NoSuchName):
                await core.reqVaultByName('newp', user=visi2)

            with self.raises(s_exc.NoSuchName):
                await core.reqVaultByType(vtype1, visi2.iden, scope='global', user=visi2)

            with self.raises(s_exc.AuthDeny) as cm:
                await core.getVault(uiden, user=visi2)
            self.eq(f'User requires read permission on vault: {uiden}.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.reqVault(uiden, user=visi2)
            self.eq(f'User requires read permission on vault: {uiden}.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.getVaultByName('user1', user=visi2)
            self.eq('User requires read permission on vault: user1.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.reqVaultByName('user1', user=visi2)
            self.eq('User requires read permission on vault: user1.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.getVaultByType(vtype1, visi1.iden, scope='user', user=visi2)
            self.eq(f'User requires read permission on vault: {uiden}.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny):
                await core.reqVaultByType(vtype1, visi1.iden, scope='user', user=visi2)

            self.eq([], await core.getVaults(user=visi2))

            # read permission hides secrets without mutating the stored vault
            vault = await core.getVault(riden, user=visi1)
            self.eq(riden, vault['iden'])
            self.notin('secrets', vault)
            self.notin('secrets', await core.getVaultByName('role1', user=visi1))
            self.notin('secrets', await core.getVaultByType(vtype1, visi1.iden, scope='role', user=visi1))
            self.notin('secrets', await core.reqVaultByType(vtype1, visi1.iden, scope='role', user=visi1))
            self.eq({'apikey': 'rolesecret'}, (await core.getVault(riden))['secrets'])

            vault = await core.getVault(uiden, user=visi1)
            self.eq({'apikey': 'usersecret'}, vault['secrets'])
            self.eq(uiden, (await core.getVaultByType(vtype1, visi1.iden, user=visi1))['iden'])

            vaults = {v['iden']: v for v in await core.getVaults(user=visi1)}
            self.sorteq((riden, uiden, siden), vaults.keys())
            self.notin('secrets', vaults[riden])
            self.eq({'apikey': 'usersecret'}, vaults[uiden]['secrets'])

            # a user iden may be used in place of a user
            self.eq(vault, await core.getVault(uiden, user=visi1.iden))
            self.notin('secrets', await core.getVaultByName('role1', user=visi1.iden))
            self.eq(uiden, (await core.getVaultByType(vtype1, user=visi1.iden))['iden'])
            self.eq(riden, (await core.getVaultByType(vtype1, scope='role', user=visi1))['iden'])
            self.eq(vaults, {v['iden']: v for v in await core.getVaults(user=visi1.iden)})

            with self.raises(s_exc.AuthDeny):
                await core.getVault(uiden, user=visi2.iden)

            with self.raises(s_exc.NoSuchUser) as cm:
                await core.getVault(uiden, user=newp)
            self.eq(f'No user with iden {newp}.', cm.exception.get('mesg'))

            with self.raises(s_exc.NoSuchUser):
                await core.getVaults(user=newp)

            with self.raises(s_exc.BadArg) as cm:
                await core.getVaultByType(vtype1)
            self.eq('A useriden or user is required to get a vault by type.', cm.exception.get('mesg'))

            # read permission is not enough to edit, set perms, or delete
            rvdef = await core.reqVault(riden)
            rvdef['configs'] = {'color': 'blue'}
            with self.raises(s_exc.AuthDeny) as cm:
                await core.modVault(rvdef, user=visi1)
            self.eq(f'User requires edit permission on vault: {riden}.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.setVaultPerm(riden, visi2.iden, s_cell.PERM_READ, user=visi1)
            self.eq(f'User requires admin permission on vault: {riden}.', cm.exception.get('mesg'))

            with self.raises(s_exc.AuthDeny) as cm:
                await core.delVault(riden, user=visi1)
            self.eq(f'User requires admin permission on vault: {riden}.', cm.exception.get('mesg'))

            with self.raises(s_exc.NoSuchIden):
                await core.modVault(dict(rvdef, iden=newp), user=visi1)

            with self.raises(s_exc.SchemaViolation):
                await core.modVault('newp', user=visi1)

            # edit permission allows data changes but not permission changes
            await core.setVaultPerm(riden, visi1.iden, s_cell.PERM_EDIT)

            rvdef = await core.reqVault(riden)
            rvdef['configs'] = {'color': 'blue'}
            vault = await core.modVault(rvdef, user=visi1)
            self.eq({'color': 'blue'}, vault['configs'])
            self.eq({'apikey': 'rolesecret'}, vault['secrets'])
            self.eq({'apikey': 'rolesecret'}, (await core.getVault(riden, user=visi1))['secrets'])

            # an edit-level modVault keeps a permission change applied after its check
            rvdef = await core.reqVault(riden)
            rvdef['configs'] = {'color': 'green'}

            reqidens = core._reqVaultPermIdens
            async def revoke(vdef, cur):
                await core.setVaultPerm(riden, visi1.iden, s_cell.PERM_READ)
                return await reqidens(vdef, cur)

            with patch.object(core, '_reqVaultPermIdens', revoke):
                vault = await core.modVault(rvdef, user=visi1)

            self.eq({'color': 'green'}, vault['configs'])
            self.notin('secrets', vault)
            self.eq(s_cell.PERM_READ, vault['permissions']['users'][visi1.iden])

            vault = await core.getVault(riden)
            self.eq({'color': 'green'}, vault['configs'])
            self.eq({'apikey': 'rolesecret'}, vault['secrets'])
            self.eq(s_cell.PERM_READ, vault['permissions']['users'][visi1.iden])

            await core.setVaultPerm(riden, visi1.iden, s_cell.PERM_EDIT)

            rvdef = await core.reqVault(riden)
            rvdef['permissions']['users'][visi2.iden] = s_cell.PERM_READ
            with self.raises(s_exc.AuthDeny) as cm:
                await core.modVault(rvdef, user=visi1)
            self.eq(f'User requires admin permission on vault: {riden}.', cm.exception.get('mesg'))

            # admin permission allows permission changes and deletion
            uvdef = await core.reqVault(uiden)
            uvdef['permissions']['users'][visi2.iden] = s_cell.PERM_READ
            vault = await core.modVault(uvdef, user=visi1)
            self.eq(s_cell.PERM_READ, vault['permissions']['users'][visi2.iden])
            self.eq(uvdef['permissions'], (await core.getVault(uiden))['permissions'])

            vault = await core.getVault(uiden, user=visi2)
            self.eq(uiden, vault['iden'])
            self.notin('secrets', vault)

            vault = await core.setVaultPerm(uiden, visi2.iden, s_cell.PERM_EDIT, user=visi1)
            self.eq(s_cell.PERM_EDIT, vault['permissions']['users'][visi2.iden])
            self.eq({'apikey': 'usersecret'}, (await core.getVault(uiden, user=visi2))['secrets'])

            self.none(await core.delVault(newp, user=visi1))

            with self.raises(s_exc.AuthDeny):
                await core.delVault(siden, user=visi2)

            await core.delVault(siden, user=visi1)
            self.none(await core.getVault(siden))

            # non-admins may only add unscoped vaults and user vaults they own
            vdef = {'name': 'global2', 'type': vtype2, 'scope': 'global', 'owner': None, 'configs': {}, 'secrets': {}}
            with self.raises(s_exc.AuthDeny) as cm:
                await core.addVault(dict(vdef), user=visi2)
            self.eq('User visi2 cannot create global vaults.', cm.exception.get('mesg'))

            vdef = {'name': 'role2', 'type': vtype2, 'scope': 'role', 'owner': contributor.iden, 'configs': {}, 'secrets': {}}
            with self.raises(s_exc.AuthDeny) as cm:
                await core.addVault(dict(vdef), user=visi2)
            self.eq('User visi2 cannot create role vaults.', cm.exception.get('mesg'))

            vdef = {'name': 'user2', 'type': vtype2, 'scope': 'user', 'owner': visi1.iden, 'configs': {}, 'secrets': {}}
            with self.raises(s_exc.AuthDeny) as cm:
                await core.addVault(dict(vdef), user=visi2)
            self.eq(f'User visi2 cannot create vaults for user {visi1.iden}.', cm.exception.get('mesg'))

            vdef['owner'] = visi2.iden
            self.nn(await core.getVault(await core.addVault(vdef, user=visi2), user=visi2))

            vdef = {'name': 'unscoped2', 'type': vtype2, 'scope': None, 'owner': visi2.iden, 'configs': {}, 'secrets': {}}
            xiden = await core.addVault(vdef, user=visi2)
            self.nn(xiden)

            # permission levels and extra keys are rejected by the schema
            admin = {visi2.iden: s_cell.PERM_ADMIN}
            for perms in (
                {'users': {**admin, visi1.iden: 'x'}, 'roles': {}},
                {'users': {**admin, visi1.iden: 9}, 'roles': {}},
                {'users': {**admin, visi1.iden: -1}, 'roles': {}},
                {'users': admin, 'roles': {contributor.iden: 'x'}},
                {'users': admin, 'roles': {contributor.iden: 4}},
                {'users': admin, 'roles': {}, 'default': 'x'},
                {'users': admin, 'roles': {}, 'default': 9},
                {'users': admin, 'roles': {}, 'junk': 1},
            ):
                xvdef = await core.reqVault(xiden)
                xvdef['permissions'] = perms
                with self.raises(s_exc.SchemaViolation):
                    await core.modVault(xvdef, user=visi2)

            # new or changed user and role idens must exist
            xvdef = await core.reqVault(xiden)
            xvdef['permissions']['users'][newp] = s_cell.PERM_READ
            with self.raises(s_exc.NoSuchUser):
                await core.modVault(xvdef, user=visi2)

            xvdef = await core.reqVault(xiden)
            xvdef['permissions']['roles'][newp] = s_cell.PERM_READ
            with self.raises(s_exc.NoSuchRole):
                await core.modVault(xvdef, user=visi2)

            # an unchanged entry for a deleted user does not block an update
            xuser = await core.auth.addUser('xuser')
            await core.setVaultPerm(xiden, xuser.iden, s_cell.PERM_READ)
            await core.auth.delUser(xuser.iden)

            xvdef = await core.reqVault(xiden)
            xvdef['configs'] = {'color': 'green'}
            xvdef['permissions']['roles'][contributor.iden] = s_cell.PERM_READ
            vault = await core.modVault(xvdef, user=visi2)
            self.eq({'color': 'green'}, vault['configs'])
            self.eq(s_cell.PERM_READ, vault['permissions']['users'][xuser.iden])
            self.eq(s_cell.PERM_READ, vault['permissions']['roles'][contributor.iden])

            xvdef['permissions']['users'][xuser.iden] = s_cell.PERM_EDIT
            with self.raises(s_exc.NoSuchUser):
                await core.modVault(xvdef, user=visi2)

            vaults = {v['iden']: v for v in await core.getVaults(user=visi1)}
            self.isin(xiden, vaults)
            self.isin(uiden, vaults)
            self.eq(s_cell.PERM_DENY, vaults[xiden]['permissions']['default'])

            vdef = {'name': 'global2', 'type': vtype2, 'scope': 'global', 'owner': None, 'configs': {}, 'secrets': {}}
            self.nn(await core.addVault(vdef, user=core.auth.rootuser))

            # CoreApi methods check permissions for the caller
            async with core.getLocalProxy(user='visi1') as prox:

                vaults = {v['iden']: v for v in await prox.getVaults()}
                self.isin(riden, vaults)
                self.isin(uiden, vaults)

                self.none(await prox.getVault(newp))
                self.eq(uiden, (await prox.getVault(uiden))['iden'])
                self.eq(uiden, (await prox.getVault(uiden, user=visi1.iden))['iden'])
                self.eq(uiden, (await prox.getVaultByName('user1'))['iden'])
                self.eq(uiden, (await prox.getVaultByType(vtype1))['iden'])
                self.eq(riden, (await prox.getVaultByType(vtype1, scope='role'))['iden'])

                with self.raises(s_exc.AuthDeny):
                    await prox.getVaultByName('user2')

                vdef = {'name': 'user3', 'type': vtype2, 'scope': 'user', 'owner': visi1.iden, 'configs': {}, 'secrets': {}}
                iden = await prox.addVault(vdef)

                vdef = await prox.getVault(iden)
                vdef['configs'] = {'color': 'red'}
                vault = await prox.modVault(vdef)
                self.eq({'color': 'red'}, vault['configs'])

                vault = await prox.setVaultPerm(iden, visi2.iden, s_cell.PERM_READ)
                self.eq(s_cell.PERM_READ, vault['permissions']['users'][visi2.iden])

                u2iden = (await core.getVaultByName('user2'))['iden']
                with self.raises(s_exc.AuthDeny):
                    await prox.delVault(u2iden)
                self.nn(await core.getVault(u2iden))

                self.none(await prox.delVault(iden))
                self.none(await core.getVault(iden))

                # a non-admin may not act as another user
                with self.raises(s_exc.AuthDeny):
                    await prox.getVaults(user=visi2.iden)

                with self.raises(s_exc.AuthDeny):
                    await prox.getVault(uiden, user=visi2.iden)

            # an admin may act as another user, whose permissions are checked
            async with core.getLocalProxy() as prox:

                vaults = {v['iden']: v for v in await prox.getVaults(user=visi2.iden)}
                self.isin(uiden, vaults)
                self.notin(riden, vaults)

                with self.raises(s_exc.AuthDeny):
                    await prox.getVault(riden, user=visi2.iden)

                with self.raises(s_exc.AuthDeny):
                    await prox.getVaultByName('role1', user=visi2.iden)

                self.none(await prox.getVaultByType(vtype1, scope='role', user=visi2.iden))

                await core.setVaultPerm((await core.getVaultByName('global2'))['iden'], visi2.iden, s_cell.PERM_DENY)
                with self.raises(s_exc.AuthDeny):
                    await prox.getVaultByType(vtype2, scope='global', user=visi2.iden)

                self.eq(riden, (await prox.getVaultByType(vtype1, scope='role', user=visi1.iden))['iden'])

                vdef = {'name': 'global3', 'type': vtype1, 'scope': 'global', 'owner': None, 'configs': {}, 'secrets': {}}
                with self.raises(s_exc.AuthDeny):
                    await prox.addVault(vdef, user=visi2.iden)

                vdef = await core.reqVault(riden)
                vdef['configs'] = {'color': 'green'}
                with self.raises(s_exc.AuthDeny):
                    await prox.modVault(vdef, user=visi2.iden)

                with self.raises(s_exc.AuthDeny):
                    await prox.setVaultPerm(riden, visi2.iden, s_cell.PERM_READ, user=visi2.iden)

                with self.raises(s_exc.AuthDeny):
                    await prox.delVault(riden, user=visi2.iden)

                self.nn(await core.getVault(riden))

                with self.raises(s_exc.NoSuchUser):
                    await prox.getVaults(user=newp)

            # modVault is a validated full replace with an immutable type, scope, and owner
            vdef = await core.reqVault(riden)
            vdef['name'] = 'role1renamed'
            vdef['configs'] = {'color': 'purple'}
            vault = await core.modVault(vdef)
            self.eq({'color': 'purple'}, vault['configs'])
            self.eq(riden, (await core.reqVaultByName('role1renamed'))['iden'])
            self.none(await core.getVaultByName('role1'))

            for field, valu in (('type', vtype2), ('scope', 'global'), ('owner', visi1.iden)):
                vdef = await core.reqVault(riden)
                vdef[field] = valu
                with self.raises(s_exc.BadArg) as cm:
                    await core.modVault(vdef)
                self.eq(f'Cannot change vault {field} on update.', cm.exception.get('mesg'))

            vdef = await core.reqVault(riden)
            vdef['name'] = 'user1'
            with self.raises(s_exc.DupName):
                await core.modVault(vdef)

            vdef = await core.reqVault(riden)
            vdef['secrets'] = {'newp': self}
            with self.raises(s_exc.BadArg) as cm:
                await core.modVault(vdef)
            self.eq('Vault definition must be msgpack safe.', cm.exception.get('mesg'))

            vdef = await core.reqVault(riden)
            vdef.pop('secrets')
            with self.raises(s_exc.SchemaViolation):
                await core.modVault(vdef)

            with self.raises(s_exc.SchemaViolation):
                await core.modVault({'name': 'newp'}, user=visi1)

            # the vault:mod handler is a no-op when the vault is missing
            self.none(await core._modVault({'iden': s_common.guid()}))

    async def test_cortex_vaults_errors(self):
        '''
        Simple argument checking and simple permission checking tests.
        '''
        async with self.getTestCore() as core:

            vtype1 = 'synapse-test1'
            vtype2 = 'synapse-test2'

            # Create some test users
            visi1 = await core.auth.addUser('visi1')
            visi2 = await core.auth.addUser('visi2')
            contributor = await core.auth.addRole('contributor')
            await visi1.grant(contributor.iden)

            gvault = {
                'name': 'global1',
                'type': vtype1,
                'scope': 'global',
                'owner': None,
                'configs': {},
                'secrets': {},
            }
            giden = await core.addVault(gvault)

            rvault = {
                'name': 'role1',
                'type': vtype1,
                'scope': 'role',
                'owner': contributor.iden,
                'configs': {},
                'secrets': {},
            }
            riden = await core.addVault(rvault)

            self.none(await core.getVault('asdf'))

            with self.raises(s_exc.DupName) as exc:
                # type/scope/iden collision
                await core.addVault(gvault)
            self.eq(f'Vault already exists for type {vtype1}, scope global, owner None.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # vdef is not a dict
                await core.addVault([])
            self.eq('Invalid vault definition provided.', exc.exception.get('mesg'))

            with self.raises(s_exc.DupName) as exc:
                # name collision
                vault = s_msgpack.deepcopy(gvault)
                vault['scope'] = None
                vault['owner'] = visi1.iden
                await core.addVault(vault)
            self.eq('A config already exists with the name global1.', exc.exception.get('mesg'))

            with self.raises(s_exc.DupName) as exc:
                # name collision
                vault = s_msgpack.deepcopy(gvault)
                vault['scope'] = 'global'
                vault['owner'] = visi1.iden
                vault['type'] = 'vtest2'
                await core.addVault(vault)
            self.eq('A global config already exists with the name global1.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchName) as exc:
                # Non-existent vault name
                await core.reqVaultByName('newp')
            self.eq('Vault not found for name: newp.', exc.exception.get('mesg'))

            with self.raises(s_exc.SchemaViolation):
                # len(name) == 0
                vault = s_msgpack.deepcopy(gvault)
                vault['name'] = ''
                await core.addVault(vault)

            with self.raises(s_exc.SchemaViolation):
                # len(name) > 256
                vault = s_msgpack.deepcopy(gvault)
                vault['name'] = 'A' * 257
                await core.addVault(vault)

            with self.raises(s_exc.SchemaViolation):
                # len(vtype) == 0
                vault = s_msgpack.deepcopy(gvault)
                vault['type'] = ''
                await core.addVault(vault)

            with self.raises(s_exc.SchemaViolation):
                # len(vtype) > 256
                vault = s_msgpack.deepcopy(gvault)
                vault['type'] = 'A' * 257
                await core.addVault(vault)

            with self.raises(s_exc.SchemaViolation):
                # scope not in (None, 'user', 'role', 'global')
                vault = s_msgpack.deepcopy(gvault)
                vault['scope'] = 'newp'
                await core.addVault(vault)

            with self.raises(s_exc.SchemaViolation):
                # data != dict
                vault = s_msgpack.deepcopy(gvault)
                vault['data'] = self
                await core.addVault(vault)

            with self.raises(s_exc.BadArg) as exc:
                # configs not msgpack safe
                vault = {
                    'name': 'unscoped1',
                    'type': vtype1,
                    'scope': None,
                    'owner': visi1.iden,
                    'configs': {'foo': self},
                    'secrets': {},
                }
                await core.addVault(vault)
            self.eq('Vault configs must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # secrets not msgpack safe
                vault = {
                    'name': 'unscoped1',
                    'type': vtype1,
                    'scope': None,
                    'owner': visi1.iden,
                    'configs': {},
                    'secrets': {'foo': self},
                }
                await core.addVault(vault)
            self.eq('Vault secrets must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # Iden == None, scope != 'global'
                vault = s_msgpack.deepcopy(gvault)
                vault['owner'] = None
                vault['scope'] = None
                await core.addVault(vault)
            self.eq('Owner required for unscoped, user, and role vaults.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchUser) as exc:
                # user with iden does not exist
                vault = {
                    'name': 'global2',
                    'type': 'type2',
                    'scope': 'user',
                    'owner': '0123456789abcdef0123456789abcdef',
                    'configs': {},
                    'secrets': {},
                }
                await core.addVault(vault)
            self.eq('User with iden 0123456789abcdef0123456789abcdef not found.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchRole) as exc:
                # role with iden does not exist
                vault = s_msgpack.deepcopy(gvault)
                vault['name'] = 'role2'
                vault['scope'] = 'role'
                vault['owner'] = visi1.iden
                await core.addVault(vault)
            self.eq(f'Role with iden {visi1.iden} not found.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                await core.setVaultSecrets(giden, 'newp', s_common.novalu)
            self.eq('Key newp not found in vault secrets.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                await core.setVaultConfigs(giden, 'newp', s_common.novalu)
            self.eq('Key newp not found in vault configs.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # Invalid vault iden format
                await core.setVaultSecrets('1234', 'foo', 'bar')
            self.eq('Iden is not a valid iden: 1234.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # Invalid vault iden format
                await core.setVaultConfigs('1234', 'foo', 'bar')
            self.eq('Iden is not a valid iden: 1234.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchIden) as exc:
                # vault with iden does not exist
                await core.setVaultSecrets(visi1.iden, 'foo', 'bar')
            self.eq(f'Vault not found for iden: {visi1.iden}.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchIden) as exc:
                # vault with iden does not exist
                await core.setVaultConfigs(visi1.iden, 'foo', 'bar')
            self.eq(f'Vault not found for iden: {visi1.iden}.', exc.exception.get('mesg'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                # data not msgpack safe
                await core.setVaultSecrets(giden, 'foo', self)
            self.eq('Vault secrets must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                # data not msgpack safe
                await core.setVaultConfigs(giden, 'foo', self)
            self.eq('Vault configs must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                # data not msgpack safe
                await core.setVaultSecrets(giden, self, 'bar')
            self.eq('Vault secrets must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                # data not msgpack safe
                await core.setVaultConfigs(giden, self, 'bar')
            self.eq('Vault configs must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchIden) as exc:
                # iden not valid
                await core.setVaultPerm(giden, '1234', s_cell.PERM_EDIT)
            self.eq('Iden 1234 is not a valid user or role.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # Invalid scope
                core._getVaultByTSI('vtype', 'newp', 'iden')
            self.eq('Invalid scope: newp.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                # Invalid scope
                await core.getVaultByType(vtype1, 'iden', 'newp')
            self.eq('Invalid scope: newp.', exc.exception.get('mesg'))

            with self.raises(s_exc.NoSuchUser) as exc:
                # Invalid user iden
                await core.getVaultByType(vtype1, contributor.iden, 'role')
            self.eq(f'No user with iden {contributor.iden}.', exc.exception.get('mesg'))

            # User in role but no perm to vault
            await core.setVaultPerm(riden, visi2.iden, s_cell.PERM_DENY)
            await visi2.grant(contributor.iden)
            self.none(await core.getVaultByType(vtype1, visi2.iden, 'role'))

            # Requested type/scope doesn't exist
            self.none(await core.getVaultByType(vtype1, visi1.iden, 'user'))

            # Requested type doesn't exist
            self.none(await core.getVaultByType(vtype2, visi1.iden))

            with self.raises(s_exc.NoSuchName) as exc:
                # Requested type/scope doesn't exist
                await core.reqVaultByType(vtype1, visi1.iden, 'user')
            self.eq(f'Vault not found for type: {vtype1}.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                await core.replaceVaultSecrets(giden, self)
            self.eq('valu must be a dictionary.', exc.exception.get('mesg'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                await core.replaceVaultSecrets(giden, {'foo': self})
            self.eq('Vault secrets must be msgpack safe.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                await core.replaceVaultConfigs(giden, self)
            self.eq('valu must be a dictionary.', exc.exception.get('mesg'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                await core.replaceVaultConfigs(giden, {'foo': self})
            self.eq('Vault configs must be msgpack safe.', exc.exception.get('mesg'))

            class LongRepr:
                def __repr__(self):
                    return 'Abcd. ' * 1000

            valu = {'foo': LongRepr()}

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                await core.replaceVaultSecrets(giden, valu)
            self.eq(
                "{'foo': Abcd. Abcd. Abcd. Abcd. Abcd. Abcd. Abcd. Abcd. [...]",
                exc.exception.get('valu'))

            with self.raises(s_exc.NotMsgpackSafe) as exc:
                await core.replaceVaultConfigs(giden, {'foo': LongRepr()})
            self.eq(
                "{'foo': Abcd. Abcd. Abcd. Abcd. Abcd. Abcd. Abcd. Abcd. [...]",
                exc.exception.get('valu'))

    async def test_cortex_user_scope(self):
        async with self.getTestCore() as core:  # type: s_cortex.Cortex
            udef = await core.addUser('admin')
            admin = udef.get('iden')
            await core.setUserAdmin(admin, True)
            async with core.getLocalProxy() as prox:

                # Proxy our storm requests as the admin user
                opts = {'user': admin}

                self.eq('admin', await prox.callStorm('return( $lib.user.name()  )', opts=opts))

                with self.getLoggerStream('synapse.lib.cell') as stream:

                    q = 'return( ($lib.user.name(), $lib.auth.users.add(lowuser) ))'
                    (whoami, udef) = await prox.callStorm(q, opts=opts)
                    self.eq('admin', whoami)
                    self.eq('lowuser', udef.get('name'))

                msgs = stream.jsonlines()
                mesg = [m for m in msgs if 'Added user' in m.get('message')][0]
                self.eq('Added user=lowuser', mesg.get('message'))
                self.eq('admin', mesg.get('username'))
                self.eq('lowuser', mesg['params'].get('target_username'))

                with self.getLoggerStream('synapse.lib.cell') as stream:

                    q = 'auth.user.mod lowuser --admin $lib.true'
                    msgs = []
                    async for mesg in prox.storm(q, opts=opts):
                        msgs.append(mesg)
                    self.stormHasNoWarnErr(msgs)

                msgs = stream.jsonlines()
                mesg = [m for m in msgs if 'Set admin' in m.get('message')][0]
                self.isin('Set admin=True for lowuser', mesg.get('message'))
                self.eq('admin', mesg.get('username'))
                self.eq('lowuser', mesg['params'].get('target_username'))

    async def test_cortex_ext_httpapi(self):
        # Cortex API tests for Extended HttpAPI
        async with self.getTestCore() as core:  # type: s_cortex.Cortex

            newp = s_common.guid()
            with self.raises(s_exc.SynErr):
                await core.setHttpApiIndx(newp, 0)

            unfo = await core.getUserDefByName('root')
            view = core.getView()
            info = await core.addHttpExtApi({
                'path': 'test/path/(hehe|haha)/(.*)',
                'owner': unfo.get('iden'),
                'view': view.iden,
            })

            info2 = await core.addHttpExtApi({
                'path': 'something/else',
                'owner': unfo.get('iden'),
                'view': view.iden,
            })

            info3 = await core.addHttpExtApi({
                'path': 'something/else/goes/here',
                'owner': unfo.get('iden'),
                'view': view.iden,
            })

            othr = s_common.guid()
            info4 = await core.addHttpExtApi({
                'iden': othr,
                'path': 'another/item',
                'owner': unfo.get('iden'),
                'view': view.iden,
            })
            self.eq(info4.get('iden'), othr)

            iden = info.get('iden')

            adef = await core.getHttpExtApi(iden)
            self.eq(adef, info)

            adef = await core.getHttpExtApi(othr)
            self.eq(adef, info4)

            adef, args = await core.getHttpExtApiByPath('test/path/hehe/wow')
            self.eq(adef, info)
            self.eq(args, ('hehe', 'wow'))

            adef, args = await core.getHttpExtApiByPath('test/path/hehe/wow/more/')
            self.eq(adef, info)
            self.eq(args, ('hehe', 'wow/more/'))

            adef, args = await core.getHttpExtApiByPath('test/path/HeHe/wow')
            self.none(adef)
            self.eq(args, ())

            async with core.getLocalProxy() as prox:
                adef, args = await prox.getHttpExtApiByPath('test/path/haha/words')
                self.eq(adef, info)
                self.eq(args, ('haha', 'words'))

            self.len(4, core._exthttpapicache)

            # Reordering / safety
            self.eq(1, await core.setHttpApiIndx(info4.get('iden'), 1))

            # Cache is cleared when reloading
            self.len(0, core._exthttpapicache)
            adef, args = await core.getHttpExtApiByPath('test/path/hehe/wow')
            self.eq(adef, info)
            self.len(1, core._exthttpapicache)

            self.eq([adef.get('iden') for adef in await core.getHttpExtApis()],
                    [info.get('iden'), info4.get('iden'), info2.get('iden'), info3.get('iden')])

            items = await core.getHttpExtApis()
            self.eq(items, (info, info4, info2, info3))

            # Tiny sleep to ensure that updated ticks forward when modified
            created = adef.get('created')
            updated = adef.get('updated')
            await asyncio.sleep(0.005)
            adef = await core.modHttpExtApi(iden, 'name', 'wow')
            self.eq(adef.get('created'), created)
            self.gt(adef.get('updated'), updated)

            # Sad path

            with self.raises(s_exc.SchemaViolation):
                await core.addHttpExtApi({
                    'iden': 'lolnope',
                    'path': 'not/gonna/happen',
                    'owner': unfo.get('iden'),
                    'view': view.iden
                })

            with self.raises(s_exc.DupIden) as ectx:
                await core.addHttpExtApi({
                    'iden': othr,
                    'path': 'bad/dup',
                    'owner': unfo.get('iden'),
                    'view': view.iden
                })
            self.eq(ectx.exception.get('iden'), othr)

            with self.raises(s_exc.SynErr):
                await core.setHttpApiIndx(newp, 0)

            with self.raises(s_exc.BadArg):
                await core.setHttpApiIndx(newp, -1)

            with self.raises(s_exc.NoSuchUser):
                await core.modHttpExtApi(iden, 'owner', newp)

            with self.raises(s_exc.NoSuchView):
                await core.modHttpExtApi(iden, 'view', newp)

            with self.raises(s_exc.BadArg):
                await core.modHttpExtApi(iden, 'created', 1234)

            with self.raises(s_exc.BadArg):
                await core.modHttpExtApi(iden, 'updated', 1234)

            with self.raises(s_exc.BadArg):
                await core.modHttpExtApi(iden, 'creator', s_common.guid())

            with self.raises(s_exc.BadArg):
                await core.modHttpExtApi(iden, 'newp', newp)

            with self.raises(s_exc.NoSuchIden):
                await core.modHttpExtApi(newp, 'path', 'a/new/path/')

            with self.raises(s_exc.NoSuchIden):
                await core.getHttpExtApi(newp)

            self.none(await core.delHttpExtApi(newp))

            with self.raises(s_exc.BadArg):
                await core.delHttpExtApi('notAGuid')

    async def test_cortex_viewhooks(self):

        storm = '$lib.queue.gen(hooks).put(($name, $lib.auth.users.get().name, $lib.view.get().iden))'
        popq = '''
            $retn = ()
            $queue = $lib.queue.gen(hooks)
            for ($offs, $item) in $queue.gets(wait=(false)) { $retn.append($item) }
            if $retn { $queue.cull($offs) }
            return($retn)
        '''

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                root = core.auth.rootuser.iden
                visi = await core.auth.addUser('visi')
                await visi.setAdmin(True)

                self.eq([], await core.getViewHooks())

                hdef00 = await core.addViewHook({
                    'name': 'hook00',
                    'type': 'created',
                    'storm': f'$name=hook00 {storm}',
                    'creator': visi.iden,
                })
                iden00 = hdef00.get('iden')
                self.true(s_common.isguid(iden00))
                self.true(hdef00.get('enabled'))
                self.eq(hdef00.get('created'), hdef00.get('updated'))
                self.eq(visi.iden, hdef00.get('creator'))
                self.eq(hdef00, await core.getViewHook(iden00))

                iden01 = s_common.guid()
                hdef01 = await core.addViewHook({
                    'iden': iden01,
                    'name': 'hook01',
                    'type': 'merging',
                    'storm': f'$name=hook01 {storm}',
                    'enabled': False,
                    'creator': root,
                })
                self.eq(iden01, hdef01.get('iden'))
                self.false(hdef01.get('enabled'))

                self.eq([iden00, iden01], [h.get('iden') for h in await core.getViewHooks()])
                self.eq([iden01], [h.get('iden') for h in await core.getViewHooks(type='merging')])
                self.eq([], await core.getViewHooks(type='deleted'))

                # readers return copies
                (await core.getViewHook(iden00))['name'] = 'newp'
                (await core.getViewHooks())[0]['name'] = 'newp'
                self.eq('hook00', (await core.getViewHook(iden00)).get('name'))

                # validation
                with self.raises(s_exc.DupIden):
                    await core.addViewHook({'iden': iden00, 'name': 'dup', 'type': 'created', 'storm': '', 'creator': root})

                with self.raises(s_exc.SchemaViolation):
                    await core.addViewHook({'name': 'newp', 'type': 'newp', 'storm': '', 'creator': root})

                with self.raises(s_exc.SchemaViolation):
                    await core.addViewHook({'name': '', 'type': 'created', 'storm': '', 'creator': root})

                with self.raises(s_exc.SchemaViolation):
                    await core.addViewHook({'name': 'newp', 'type': 'created', 'storm': ''})

                with self.raises(s_exc.SchemaViolation):
                    await core.addViewHook({'name': 'newp', 'type': 'created', 'storm': '', 'creator': root, 'newp': 1})

                with self.raises(s_exc.NoSuchUser):
                    await core.addViewHook({'name': 'newp', 'type': 'created', 'storm': '', 'creator': s_common.guid()})

                with self.raises(s_exc.BadSyntax):
                    await core.addViewHook({'name': 'newp', 'type': 'created', 'storm': '| | |', 'creator': root})

                self.len(2, await core.getViewHooks())

                newp = s_common.guid()
                with self.raises(s_exc.NoSuchIden):
                    await core.getViewHook(newp)

                with self.raises(s_exc.NoSuchIden):
                    await core.delViewHook(newp)

                with self.raises(s_exc.NoSuchIden):
                    await core.modViewHook(newp, {'name': 'newp'})

                for name in ('iden', 'creator', 'created', 'updated', 'newp'):
                    with self.raises(s_exc.BadArg):
                        await core.modViewHook(iden00, {name: 'newp'})

                    with self.raises(s_exc.BadArg):
                        await core.modViewHook(iden00, {'name': 'hook00b', name: 'newp'})

                with self.raises(s_exc.BadArg):
                    await core.modViewHook(iden00, {})

                with self.raises(s_exc.SchemaViolation):
                    await core.modViewHook(iden00, {'type': 'newp'})

                with self.raises(s_exc.SchemaViolation):
                    await core.modViewHook(iden00, {'enabled': 'newp'})

                with self.raises(s_exc.SchemaViolation):
                    await core.modViewHook(iden00, {'name': ''})

                with self.raises(s_exc.BadSyntax):
                    await core.modViewHook(iden00, {'storm': '| | |'})

                # a bad value in any field changes nothing
                with self.raises(s_exc.SchemaViolation):
                    await core.modViewHook(iden00, {'name': 'hook00b', 'enabled': False, 'type': 'newp'})

                with self.raises(s_exc.BadSyntax):
                    await core.modViewHook(iden00, {'name': 'hook00b', 'storm': '| | |'})

                self.eq(hdef00, await core.getViewHook(iden00))

                # a replayed mod for a deleted hook is a no-op
                self.none(await core._modViewHook(newp, {'name': 'newp', 'updated': s_common.now()}))

                hdef = await core.modViewHook(iden01, {'enabled': True})
                self.true(hdef.get('enabled'))
                self.ge(hdef.get('updated'), hdef01.get('updated'))
                self.eq(hdef01.get('created'), hdef.get('created'))

                hdef = await core.modViewHook(iden01, {'type': 'created'})
                self.eq('created', hdef.get('type'))

                # several fields update together with one updated time
                prev = hdef
                hdef = await core.modViewHook(iden01, {'name': 'hook01b', 'storm': f'$name=hook01b {storm}'})
                self.eq('hook01b', hdef.get('name'))
                self.eq(f'$name=hook01b {storm}', hdef.get('storm'))
                self.eq('created', hdef.get('type'))
                self.true(hdef.get('enabled'))
                self.ge(hdef.get('updated'), prev.get('updated'))
                self.eq(hdef, await core.getViewHook(iden01))

                iden02 = (await core.addViewHook({
                    'name': 'hook02',
                    'type': 'created',
                    'storm': '$lib.raise(HookFail, nope)',
                    'enabled': False,
                    'creator': root,
                })).get('iden')

                iden03 = (await core.addViewHook({
                    'name': 'hook03',
                    'type': 'deleted',
                    'storm': f'$name=hook03 {storm}',
                    'creator': root,
                })).get('iden')

                # the runner runs enabled hooks of the type, by created, as root in the view
                view = core.getView()
                fork = await view.fork()
                forkiden = fork.get('iden')
                fork = core.getView(forkiden)

                # the fork already ran the created hooks
                self.eq([
                    ('hook00', 'root', forkiden),
                    ('hook01b', 'root', forkiden),
                ], await core.callStorm(popq))

                await core._runViewHooks('created', fork)
                self.eq([
                    ('hook00', 'root', forkiden),
                    ('hook01b', 'root', forkiden),
                ], await core.callStorm(popq))

                await core._runViewHooks('deleted', view)
                self.eq([('hook03', 'root', view.iden)], await core.callStorm(popq))

                await core._runViewHooks('merging', fork)
                self.eq([], await core.callStorm(popq))

                # exceptions propagate to the caller after earlier hooks run
                await core.modViewHook(iden02, {'enabled': True})
                with self.raises(s_exc.StormRaise):
                    await core._runViewHooks('created', fork)

                self.len(2, await core.callStorm(popq))
                self.eq(0, s_cortex.ViewHookDepth.get())

                # errok logs the exception and runs the remaining hooks
                await core.modViewHook(iden02, {'storm': f'$lib.raise(HookFail, nope) $name=hook02 {storm}'})
                await core.modViewHook(iden00, {'storm': f'$lib.raise(HookFail, nope) $name=hook00 {storm}'})
                with self.getLoggerStream('synapse.cortex') as stream:
                    await core._runViewHooks('created', fork, errok=True)

                self.eq([('hook01b', 'root', forkiden)], await core.callStorm(popq))
                self.isin(f'Error running created view hook {iden00} in view {forkiden}', stream.getvalue())
                self.isin(f'Error running created view hook {iden02} in view {forkiden}', stream.getvalue())

                await core.modViewHook(iden00, {'storm': f'$name=hook00 {storm}'})
                await core.modViewHook(iden02, {'enabled': False})

                # hooks run from within running hooks up to the nesting limit
                token = s_cortex.ViewHookDepth.set(s_const.VIEW_HOOK_MAX_DEPTH - 1)
                try:
                    await core._runViewHooks('created', fork)
                    self.len(2, await core.callStorm(popq))

                    s_cortex.ViewHookDepth.set(s_const.VIEW_HOOK_MAX_DEPTH)
                    with self.raises(s_exc.RecursionLimitHit) as cm:
                        await core._runViewHooks('created', fork)

                    mesg = f'View hooks exceeded the maximum nesting depth of {s_const.VIEW_HOOK_MAX_DEPTH}.'
                    self.eq(mesg, cm.exception.get('mesg'))
                    self.eq(s_const.VIEW_HOOK_MAX_DEPTH, cm.exception.get('limit'))
                    self.eq(s_const.VIEW_HOOK_MAX_DEPTH, s_cortex.ViewHookDepth.get())

                    # a view whose created hooks would exceed the limit is not created
                    videns = set(core.views.keys())
                    lidens = set(core.layers.keys())

                    with self.raises(s_exc.RecursionLimitHit) as cm:
                        await view.fork()

                    self.eq('created', cm.exception.get('type'))

                    with self.raises(s_exc.RecursionLimitHit):
                        await core.addView({'layers': [view.layers[0].iden]})

                    with self.raises(s_exc.RecursionLimitHit):
                        await fork.insertParentFork(root)

                    with self.raises(s_exc.RecursionLimitHit):
                        await fork.insertChildFork(root)

                    self.eq(videns, set(core.views.keys()))
                    self.eq(lidens, set(core.layers.keys()))

                    # hook types with no enabled hooks do not check the limit
                    self.false(await core._runViewHooks('merging', fork))

                finally:
                    s_cortex.ViewHookDepth.reset(token)

                self.eq([], await core.callStorm(popq))

                # hooks whose creator is locked or deleted still run as root
                hooks = [('hook00', 'root', forkiden), ('hook01b', 'root', forkiden)]

                await visi.setLocked(True)
                await core._runViewHooks('created', fork)
                self.eq(hooks, await core.callStorm(popq))

                await core.auth.delUser(visi.iden)
                await core._runViewHooks('created', fork)
                self.eq(hooks, await core.callStorm(popq))
                self.eq(visi.iden, (await core.getViewHook(iden00)).get('creator'))

                await core.delViewHook(iden02)
                with self.raises(s_exc.NoSuchIden):
                    await core.getViewHook(iden02)

                hdefs = await core.getViewHooks()
                self.eq([iden00, iden01, iden03], [h.get('iden') for h in hdefs])

            # hooks persist across restart, ordered by created
            async with self.getTestCore(dirn=dirn) as core:
                self.eq(hdefs, await core.getViewHooks())

                await core.delViewHook(iden00)
                self.eq([iden01, iden03], [h.get('iden') for h in await core.getViewHooks()])

            async with self.getTestCore(dirn=dirn, conf={'safemode': True}) as core:
                self.eq([iden01, iden03], [h.get('iden') for h in await core.getViewHooks()])

                # hooks do not run in safemode
                await core._runViewHooks('created', core.getView(forkiden))
                self.eq([], await core.callStorm(popq))

                # views are created at the nesting limit when no created hooks run
                token = s_cortex.ViewHookDepth.set(s_const.VIEW_HOOK_MAX_DEPTH)
                try:
                    self.nn(core.getView((await core.getView().fork()).get('iden')))

                finally:
                    s_cortex.ViewHookDepth.reset(token)

    async def test_cortex_query_offload(self):

        async def _hang(*args, **kwargs):
            await asyncio.sleep(6)
            return

        async with self.getTestAha() as aha:

            ahanet = aha.conf.req('aha:network')

            async with await s_base.Base.anit() as base:

                with self.getTestDir() as dirn:

                    dirn00 = s_common.genpath(dirn, 'cell00')
                    dirn01 = s_common.genpath(dirn, 'cell01')

                    core00 = await base.enter_context(self.addSvcToAha(aha, '00.core', s_cortex.Cortex, dirn=dirn00))
                    provinfo = {'mirror': 'core'}
                    core01 = await base.enter_context(self.addSvcToAha(aha, '01.core', s_cortex.Cortex, dirn=dirn01, provinfo=provinfo))

                    self.len(1, await core00.nodes('[inet:asn=0]'))
                    await core01.sync()
                    self.len(1, await core01.nodes('inet:asn=0'))

                    msgs = await core00.stormlist('cortex.storm.pool.get')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('No Storm pool configuration found.', msgs)

                    msgs = await core00.stormlist('aha.pool.add pool00...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Created AHA service pool: pool00.synapse', msgs)

                    msgs = await core00.stormlist('aha.pool.svc.add pool00... 01.core...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('AHA service (01.core...) added to service pool (pool00.synapse)', msgs)

                    msgs = await core00.stormlist('cortex.storm.pool.set newp')
                    self.stormIsInErr(':// not found in [newp]', msgs)

                    msgs = await core00.stormlist('cortex.storm.pool.set --connection-timeout 1 --sync-timeout 1 aha://pool00...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Storm pool configuration set.', msgs)

                    await core00.fini()
                    await core01.fini()

                    core00 = await base.enter_context(self.getTestCore(dirn=dirn00))
                    core01 = await base.enter_context(self.getTestCore(dirn=dirn01, conf={'storm:log': True}))

                    await core00.stormpool.waitready(timeout=12)

                    # storm()
                    q = 'inet:asn=0'
                    qhash = s_storm.queryhash(q)
                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core00.storm(q))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.notin('Timeout', data)
                    msgs = stream.jsonlines()
                    self.len(2, msgs)

                    self.eq(msgs[0].get('message'), f'Offloading Storm query to mirror 01.core.{ahanet}.')
                    self.eq(msgs[0]['params'].get('hash'), qhash)
                    self.eq(msgs[0]['params'].get('mirror'), f'01.core.{ahanet}')

                    self.eq(msgs[1].get('message'), f'Executing storm query {{{q}}} as [root]')
                    self.eq(msgs[1]['params'].get('hash'), qhash)
                    self.eq(msgs[1]['params'].get('pool:from'), f'00.core.{ahanet}')

                    # callStorm()
                    q = 'inet:asn=0 return($lib.true)'
                    qhash = s_storm.queryhash(q)
                    with self.getLoggerStream('synapse') as stream:
                        self.true(await core00.callStorm(q))

                    data = stream.getvalue()
                    self.notin('Timeout', data)
                    msgs = stream.jsonlines()
                    self.len(2, msgs)

                    self.eq(msgs[0].get('message'), f'Offloading Storm query to mirror 01.core.{ahanet}.')
                    self.eq(msgs[0]['params'].get('hash'), qhash)
                    self.eq(msgs[0]['params'].get('mirror'), f'01.core.{ahanet}')

                    self.eq(msgs[1].get('message'), f'Executing storm query {{{q}}} as [root]')
                    self.eq(msgs[1]['params'].get('hash'), qhash)
                    self.eq(msgs[1]['params'].get('pool:from'), f'00.core.{ahanet}')

                    # exportStorm()
                    q = 'inet:asn=0'
                    qhash = s_storm.queryhash(q)
                    with self.getLoggerStream('synapse') as stream:
                        self.len(1, await alist(core00.exportStorm(q)))

                    data = stream.getvalue()
                    self.notin('Timeout', data)
                    msgs = stream.jsonlines()
                    self.len(2, msgs)

                    self.eq(msgs[0].get('message'), f'Offloading Storm query to mirror 01.core.{ahanet}.')
                    self.eq(msgs[0]['params'].get('hash'), qhash)
                    self.eq(msgs[0]['params'].get('mirror'), f'01.core.{ahanet}')

                    self.eq(msgs[1].get('message'), f'Executing storm query {{{q}}} as [root]')
                    self.eq(msgs[1]['params'].get('hash'), qhash)
                    self.eq(msgs[1]['params'].get('pool:from'), f'00.core.{ahanet}')

                    # count()
                    q = 'inet:asn=0'
                    qhash = s_storm.queryhash(q)
                    with self.getLoggerStream('synapse') as stream:
                        self.eq(1, await core00.count(q))

                    data = stream.getvalue()
                    self.notin('Timeout', data)
                    msgs = stream.jsonlines()
                    self.len(2, msgs)

                    self.eq(msgs[0].get('message'), f'Offloading Storm query to mirror 01.core.{ahanet}.')
                    self.eq(msgs[0]['params'].get('hash'), qhash)
                    self.eq(msgs[0]['params'].get('mirror'), f'01.core.{ahanet}')

                    self.eq(msgs[1].get('message'), f'Executing storm query {{{q}}} as [root]')
                    self.eq(msgs[1]['params'].get('hash'), qhash)
                    self.eq(msgs[1]['params'].get('pool:from'), f'00.core.{ahanet}')

                    with self.getLoggerStream('synapse') as stream:
                        core01.boss.is_shutdown = True
                        self.stormHasNoWarnErr(await core00.stormlist('inet:asn=0'))
                        core01.boss.is_shutdown = False

                    self.isin('Proxy for pool mirror [01.core.synapse] is shutting down. Skipping.', stream.getvalue())

                    with patch('synapse.cortex.CoreApi.getNexsIndx', _hang):

                        with self.getLoggerStream('synapse') as stream:
                            msgs = await alist(core00.storm('inet:asn=0'))
                            self.len(1, [m for m in msgs if m[0] == 'node'])

                        data = stream.getvalue()
                        self.notin('Offloading Storm query', data)
                        self.isin('Timeout waiting for pool mirror [01.core.synapse] Nexus offset', data)
                        self.notin('Timeout waiting for query mirror', data)

                    await core00.stormpool.waitready(timeout=12)

                    with patch('synapse.telepath.Proxy.getPoolLink', _hang):

                        with self.getLoggerStream('synapse') as stream:
                            msgs = await alist(core00.storm('inet:asn=0'))
                            self.len(1, [m for m in msgs if m[0] == 'node'])

                        data = stream.getvalue()
                        self.notin('Offloading Storm query', data)
                        self.isin('Timeout waiting for pool mirror [01.core.synapse] Nexus offset', data)
                        self.notin('Timeout waiting for query mirror', data)

                    await core00.stormpool.waitready(timeout=12)

                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core00.storm('inet:asn=0'))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.isin('Offloading Storm query', data)
                    self.notin('Timeout waiting for pool mirror', data)
                    self.notin('Timeout waiting for query mirror', data)

                    orig = s_telepath.ClientV2.proxy
                    async def finidproxy(self, timeout=None):
                        prox = await orig(self, timeout=timeout)
                        await prox.fini()
                        return prox

                    with patch('synapse.telepath.ClientV2.proxy', finidproxy):
                        with self.getLoggerStream('synapse') as stream:
                            msgs = await alist(core00.storm('inet:asn=0'))
                            self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.isin('Proxy for pool mirror [01.core.synapse] was shutdown. Skipping.', data)

                    msgs = await core00.stormlist('cortex.storm.pool.set --connection-timeout 1 --sync-timeout 1 aha://pool00...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Storm pool configuration set.', msgs)
                    await core00.stormpool.waitready(timeout=12)

                    core01.nexsroot.nexslog.indx = 0

                    with patch('synapse.cortex.MAX_NEXUS_DELTA', 1):

                        nexsoffs = await core00.getNexsIndx()

                        with self.getLoggerStream('synapse') as stream:
                            msgs = await alist(core00.storm('inet:asn=0'))
                            self.len(1, [m for m in msgs if m[0] == 'node'])

                        data = stream.getvalue()
                        explog = ('Pool mirror [01.core.synapse] is too far out of sync. Skipping.')
                        self.isin(explog, data)
                        self.notin('Offloading Storm query', data)

                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core00.storm('inet:asn=0'))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.isin('Offloading Storm query', data)
                    self.isin('Timeout waiting for query mirror', data)

                    with self.getLoggerStream('synapse') as stream:
                        self.true(await core00.callStorm('inet:asn=0 return($lib.true)'))

                    data = stream.getvalue()
                    self.isin('Offloading Storm query', data)
                    self.isin('Timeout waiting for query mirror', data)

                    with self.getLoggerStream('synapse') as stream:
                        self.len(1, await alist(core00.exportStorm('inet:asn=0')))

                    data = stream.getvalue()
                    self.isin('Offloading Storm query', data)
                    self.isin('Timeout waiting for query mirror', data)

                    with self.getLoggerStream('synapse') as stream:
                        self.eq(1, await core00.count('inet:asn=0'))

                    data = stream.getvalue()
                    self.isin('Offloading Storm query', data)
                    self.isin('Timeout waiting for query mirror', data)

                    opts = {'nexsoffs': 1000000, 'nexstimeout': 0}
                    with self.raises(s_exc.TimeOut):
                        await alist(core01.storm('inet:asn=0', opts=opts))

                    with self.raises(s_exc.TimeOut):
                        await core00.callStorm('inet:asn=0', opts=opts)

                    with self.raises(s_exc.TimeOut):
                        await alist(core00.exportStorm('inet:asn=0', opts=opts))

                    with self.raises(s_exc.TimeOut):
                        await core00.count('inet:asn=0', opts=opts)

                    core00.stormpool.ready.clear()

                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core00.storm('inet:asn=0'))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.isin('Timeout waiting for pool mirror proxy.', data)
                    self.isin('Pool members exhausted. Running query locally.', data)

                    await core01.fini()

                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core00.storm('inet:asn=0'))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.isin('Storm query mirror pool is empty, running query locally.', data)

                    with self.getLoggerStream('synapse') as stream:
                        self.true(await core00.callStorm('inet:asn=0 return($lib.true)'))

                    data = stream.getvalue()
                    self.isin('Storm query mirror pool is empty, running query locally.', data)

                    with self.getLoggerStream('synapse') as stream:
                        self.len(1, await alist(core00.exportStorm('inet:asn=0')))

                    data = stream.getvalue()
                    self.isin('Storm query mirror pool is empty, running query locally.', data)

                    with self.getLoggerStream('synapse') as stream:
                        self.eq(1, await core00.count('inet:asn=0'))

                    data = stream.getvalue()
                    self.isin('Storm query mirror pool is empty, running query locally.', data)

                    core01 = await base.enter_context(self.getTestCore(dirn=dirn01))
                    await core01.promote(graceful=True)

                    self.true(core01.isactive)
                    self.false(core00.isactive)

                    # Let the mirror reconnect
                    self.true(await asyncio.wait_for(core01.stormpool.ready.wait(), timeout=12))

                    with self.getLoggerStream('synapse') as stream:
                        self.true(await core01.callStorm('inet:asn=0 return($lib.true)'))

                    data = stream.getvalue()
                    # test that it reverts to local when referencing self
                    self.notin('Offloading Storm query', data)
                    self.notin('Timeout waiting for query mirror', data)

                    waiter = core01.stormpool.waiter(1, 'svc:del')
                    msgs = await core01.stormlist('aha.pool.svc.del pool00... 01.core...', opts={'mirror': False})
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('AHA service (01.core.synapse) removed from service pool (pool00.synapse)', msgs)

                    # TODO: this wait should not return None
                    await waiter.wait(timeout=3)
                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core01.storm('inet:asn=0'))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.isin('Storm query mirror pool is empty', data)

                    with self.getLoggerStream('synapse') as stream:
                        msgs = await alist(core01.storm('inet:asn=0', opts={'mirror': False}))
                        self.len(1, [m for m in msgs if m[0] == 'node'])

                    data = stream.getvalue()
                    self.notin('Storm query mirror pool is empty', data)

                    msgs = await core00.stormlist('cortex.storm.pool.get')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Storm Pool URL: aha://pool00...', msgs)

                    msgs = await core00.stormlist('cortex.storm.pool.del')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Storm pool configuration removed.', msgs)

                    msgs = await core00.stormlist('cortex.storm.pool.get')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('No Storm pool configuration found.', msgs)

                    msgs = await alist(core01.storm('inet:asn=0', opts={'mirror': False}))
                    self.len(1, [m for m in msgs if m[0] == 'node'])

    async def test_cortex_authgate(self):
        # TODO - Remove this in 3.0.0
        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:  # type: s_cortex.Cortex

                unfo = await core.addUser('lowuser')
                lowuser = unfo.get('iden')

                msgs = await core.stormlist('auth.user.addrule lowuser --gate cortex node')
                self.stormIsInWarn('Adding rule on the "cortex" authgate. This authgate is not used', msgs)
                msgs = await core.stormlist('auth.role.addrule all --gate cortex hehe')
                self.stormIsInWarn('Adding rule on the "cortex" authgate. This authgate is not used', msgs)

                aslow = {'user': lowuser}

                # The cortex authgate does nothing
                with self.raises(s_exc.AuthDeny) as cm:
                    await core.nodes('[test:str=hello]', opts=aslow)

                # Coverage for nonexistent users/roles
                core.auth.stor.set('gate:cortex:user:newp', {'iden': 'newp'})
                core.auth.stor.set('gate:cortex:role:newp', {'iden': 'newp'})

            with self.getLoggerStream('synapse.cortex') as stream:
                async with self.getTestCore(dirn=dirn) as core:  # type: s_cortex.Cortex
                    # The cortex authgate still does nothing
                    with self.raises(s_exc.AuthDeny) as cm:
                        await core.nodes('[test:str=hello]', opts=aslow)

            buf = stream.getvalue()
            self.isin(r'(lowuser) has a rule on the \"cortex\" authgate', buf)
            self.isin(r'(all) has a rule on the \"cortex\" authgate', buf)

    async def test_cortex_check_nexus_init(self):
        # This test is a simple safety net for making sure no nexus events
        # happen before the nexus subsystem is initialized (initNexusSubsystem).
        # It's possible for code which calls nexus APIs to run but not do
        # anything which wouldn't be caught here. I don't think there's a good
        # way to check for that condition though.

        class Cortex(s_cortex.Cortex):
            async def initServiceStorage(self):
                self._test_pre_service_storage_index = await self.nexsroot.index()
                ret = await super().initServiceStorage()
                self._test_post_service_storage_index = await self.nexsroot.index()
                return ret

            async def initNexusSubsystem(self):
                self._test_pre_nexus_index = await self.nexsroot.index()
                ret = await super().initNexusSubsystem()
                self._test_post_nexus_index = await self.nexsroot.index()
                return ret

        conf = {
            'nexslog:en': True,
            'layers:logedits': True,
        }

        with self.getTestDir() as dirn:
            async with await Cortex.anit(dirn, conf=conf) as core:
                offs = core._test_pre_service_storage_index
                self.eq(core._test_post_service_storage_index, offs)
                self.eq(core._test_pre_nexus_index, offs)
                self.ge(core._test_post_nexus_index, core._test_pre_nexus_index)

    async def test_cortex_safemode(self):
        safemode = {'safemode': True}
        nosafe = {'safemode': False}

        # Cortex safemode disables the following functionality:
        # - crons
        # - triggers
        # - dmons
        # - storm package onloads
        # - merge tasks (e.g. for quorum)
        # - storm pools

        # Make sure we're logging the message
        with self.getLoggerStream('synapse.lib.cell') as stream:
            async with self.getTestCore(conf=safemode) as core:
                self.true(core.safemode)
                await stream.expect('Booting cortex in safe-mode.', timeout=10)
        msgs = stream.jsonlines()
        self.len(1, msgs)
        self.eq(msgs[0].get('message'), 'Booting cortex in safe-mode. Some functionality may be disabled.')
        self.eq(msgs[0].get('level'), 'WARNING')

        # Check crons, triggers, dmons in this section
        with self.getTestDir() as dirn:

            # Setup the cortex
            async with self.getTestCore(dirn=dirn) as core:
                await core.addCoreQueue('queue:safemode:done', {})
                # Add a cron job and immediately disable it
                q = '''
                cron.add --minute +1 {
                    $now = $lib.cast(time, now)
                    $lib.log.warning(`SAFEMODE CRON: {$now}`)
                    [ test:str=CRON :tick=$now ]
                } |
                $job = $lib.cron.list().0
                cron.disable $job.iden
                '''
                await core.callStorm(q)
                jobs = await core.listCronJobs()
                self.len(1, jobs)
                self.eq(jobs[0].get('enabled'), False)

                # Add a regular trigger
                q = '''
                $lib.log.warning(`SAFEMODE TRIGGER: {$node}`)
                $tick = :tick
                $str = { [( test:str=TRIGGER :hehe=$tick )] }
                $queue = $lib.queue.gen(queue:safemode)
                $queue.put($tick)
                '''
                opts = {'vars': {'query': q}}
                await core.callStorm(f'trigger.add prop:set --prop test:str:tick --query {{{q}}}')

                # Add an async trigger
                q = '''
                $lib.log.warning(`SAFEMODE ATRIGGER: {$node}`)
                $tick = :tick
                $str = { [( test:str=ATRIGGER :hehe=$tick )] }
                $queue = $lib.queue.gen(queue:safemode)
                $queue.put($tick)
                '''
                opts = {'vars': {'query': q}}
                await core.callStorm(f'trigger.add prop:set --prop test:str:tick --async --query {{{q}}}')

                # Add a dmon
                q = '''
                $queue = $lib.queue.gen(queue:safemode)
                $queue2 = $lib.queue.gen(queue:safemode:done)
                while (true) {
                    ($offs, $item) = $queue.get()
                    $lib.log.warning(`SAFEMODE DMON: {$item}`)
                    [ test:str=DMON :hehe=$item ]
                    $queue2.put($item)
                }
                '''
                await core.callStorm(f'$iden = $lib.dmon.add(${{{q}}}) $lib.dmon.start($iden)')

                nodes = await core.nodes('test:str')
                self.len(0, nodes)

            # Run in safemode and verify cron, trigger, and dmons don't execute
            with self.getLoggerStream('synapse.storm') as stream:
                async with self.getTestCore(dirn=dirn, conf=safemode) as core:
                    await core.callStorm('cron.enable $lib.cron.list().0.iden')
                    # Increment the cron tick to get it to fire
                    core.agenda._addTickOff(60)

                    # Add a test:str:tick to get the trigger to fire
                    await core.callStorm('[ test:str=newp :tick=1234 ]')

                    # Check for test:strs
                    nodes = await core.nodes('test:str')
                    self.len(1, nodes)
                    self.eq(nodes[0].repr(), 'newp')

                    with self.raises(TimeoutError):
                        await s_common.wait_for(core.coreQueueGet('queue:safemode:done', wait=True), timeout=2)

                    # Add a dmon to make sure it doesn't start
                    await core.addCoreQueue('queue:safemode:started', {})
                    q = '''
                    $queue = $lib.queue.gen(queue:safemode)
                    $queue2 = $lib.queue.get(queue:safemode:started)
                    while (true) {
                        $queue2.put(foo)
                        $lib.log.warning(`SAFEMODE DMON START`)
                        ($offs, $item) = $queue.get()
                    }
                    '''
                    await core.callStorm(f'$iden = $lib.dmon.add(${{{q}}}) $lib.dmon.start($iden)')

                    with self.raises(TimeoutError):
                        await s_common.wait_for(core.coreQueueGet('queue:safemode:started', wait=True), timeout=2)

                stream.seek(0)
                data = stream.read()
                self.notin('SAFEMODE CRON', data)
                self.notin('SAFEMODE TRIGGER', data)
                self.notin('SAFEMODE ATRIGGER', data)
                self.notin('SAFEMODE DMON', data)

            with self.getLoggerStream('synapse.storm') as stream:
                async with self.getTestCore(dirn=dirn) as core:
                    core.agenda._addTickOff(60)

                    item = await s_common.wait_for(core.coreQueueGet('queue:safemode:done', wait=True), timeout=5)
                    self.len(2, item)

                    nodes = await core.nodes('test:str')
                    self.len(5, nodes)
                    self.sorteq(
                        ['newp', 'CRON', 'TRIGGER', 'DMON', 'ATRIGGER'],
                        [k.repr() for k in nodes]
                    )

                stream.seek(0)
                data = stream.read()
                self.isin('SAFEMODE CRON', data)
                self.isin('SAFEMODE TRIGGER', data)
                self.isin('SAFEMODE ATRIGGER', data)
                self.isin('SAFEMODE DMON', data)

        # Check storm package onload handlers are not executed
        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn, conf=safemode) as core:
                pkgdef = {
                    'name': 'foopkg',
                    'version': (0, 0, 1),
                    'onload': '$lib.import(foo.setup).onload()',
                    'modules': (
                        {
                            'name': 'foo.setup',
                            'storm': '''
                                function onload() {
                                    $lib.warn('foopkg onload')
                                }
                            ''',
                        },
                    )
                }

                waiter = core.waiter(1, 'core:pkg:onload:skipped')
                await core.addStormPkg(pkgdef)
                events = await waiter.wait(timeout=10)
                self.nn(events)
                self.len(1, events)
                self.eq(events, (('core:pkg:onload:skipped', {'pkg': 'foopkg', 'reason': 'safemode'}),))

            with self.getLoggerStream('synapse.cortex') as stream:
                async with self.getTestCore(dirn=dirn, conf=nosafe) as core:
                    self.false(core.safemode)
                    await stream.expect('foopkg onload output: foopkg onload', timeout=10)

        # Check merge tasks are not executed
        with self.getTestDir() as dirn:
            async with self.getTestCore(dirn=dirn, conf=safemode) as core:
                alliden = core.auth.allrole.iden

                blackout = await core.auth.addUser('blackout')
                await blackout.allow(('view', 'read'))

                await core.auth.rootuser.grant(alliden)

                view = core.getView()
                qnfo = {
                    'count': 1,
                    'roles': [alliden],
                }
                await view.setViewInfo('quorum', qnfo)

                forkiden = (await view.fork()).get('iden')

                opts = {'view': forkiden}

                nodes = await core.nodes('[ test:str=fork ]', opts=opts)
                self.len(1, nodes)

                await core.callStorm('$lib.view.get().setMergeRequest()', opts=opts)
                await core.callStorm('$lib.view.get().setMergeVote()', opts=opts | {'user': blackout.iden})

                fork = core.getView(forkiden)

                self.true(await fork.isMergeReady())
                self.none(fork.mergetask)

                self.len(0, await core.nodes('test:str'))

            async with self.getTestCore(dirn=dirn, conf=nosafe) as core:
                nodes = await core.nodes('test:str')
                self.len(1, nodes)
                self.eq(nodes[0].repr(), 'fork')

        # Check storm pools are not enabled
        async with self.getTestAha() as aha:

            ahanet = aha.conf.req('aha:network')

            async with await s_base.Base.anit() as base:

                with self.getTestDir() as dirn:

                    dirn00 = s_common.genpath(dirn, 'cell00')
                    dirn01 = s_common.genpath(dirn, 'cell01')

                    core00 = await base.enter_context(self.addSvcToAha(aha, '00.core', s_cortex.Cortex, dirn=dirn00,
                                                                       conf=safemode))
                    provinfo = {'mirror': 'core'}
                    core01 = await base.enter_context(self.addSvcToAha(aha, '01.core', s_cortex.Cortex, dirn=dirn01,
                                                                       provinfo=provinfo))

                    msgs = await core01.stormlist('aha.pool.add pool00...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Created AHA service pool: pool00.synapse', msgs)

                    msgs = await core01.stormlist('aha.pool.svc.add pool00... 01.core...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('AHA service (01.core...) added to service pool (pool00.synapse)', msgs)

                    msgs = await core00.stormlist('cortex.storm.pool.set --connection-timeout 1 --sync-timeout 1 aha://pool00...')
                    self.stormHasNoWarnErr(msgs)
                    self.stormIsInPrint('Storm pool configuration set.', msgs)

                    # Make sure queries still work
                    nodes = await core00.nodes('[ it:dev:str="stormpools!" ]', opts={'mirror': True})
                    self.len(1, nodes)

                    self.none(core00.stormpool)

                    await core00.fini()

                    # Now disable safemode and check that the stormpool is enabled
                    core00 = await base.enter_context(self.getTestCore(dirn=dirn00, conf=nosafe))

                    nodes = await core00.nodes('it:dev:str', opts={'mirror': True})
                    self.len(1, nodes)

                    self.nn(core00.stormpool)

                    await core00.fini()
                    await core01.fini()

    async def test_cortex_queue_mirror_authgates(self):
        async with self.getRegrCore('2.213.0-queue-authgates') as core:
            self.nn(await core.getAuthGate('queue:stillhere'))
            self.none(await core.getAuthGate('queue:authtest'))

    async def test_cortex_prop_copy(self):
        async with self.getTestCore() as core:
            q = '[test:arrayprop=(ap0,) :strs=(foo, bar, baz)]'
            self.len(1, await core.nodes(q))

            q = 'test:arrayprop=(ap0,) $l=:strs $r=$l.rem(baz) return(($r, $l))'
            valu = await core.callStorm(q)
            self.true(valu[0])
            self.sorteq(valu[1], ['foo', 'bar'])

            # modifying the property value shouldn't update the node
            nodes = await core.nodes('test:arrayprop=(ap0,) $l=:strs $l.rem(baz)')
            self.len(1, nodes)
            self.sorteq(nodes[0].get('strs'), ['foo', 'bar', 'baz'])

            data = {
                'str': 'strval',
                'int': 1,
                'dict': {'dictkey': 'dictval'},
                'list': ('listval0', 'listval1'),
                'tuple': ('tupleval0', 'tupleval1'),
            }

            opts = {
                'vars': {
                    'data': data,
                }
            }
            q = '''
                [ test:guid=(d0,)
                    :data=$data
                    :comp=(1, foo)
                    :mutcomp=(foo, (1, 2, 3))
                ]
            '''
            self.len(1, await core.nodes(q, opts=opts))

            q = '''
                test:guid=(d0,)
                $d=:data
                $d.list.rem(listval0)
                $d.str = foo
                $d.int = ($d.int + 1)
                $d.dict.foo = bar
                $d.tuple.append(tupleval2)
                return($d)
            '''
            valu = await core.callStorm(q)
            self.eq(valu, {
                    'str': 'foo',
                    'int': 2,
                    'dict': {'dictkey': 'dictval', 'foo': 'bar'},
                    'list': ('listval1',),
                    'tuple': ('tupleval0', 'tupleval1', 'tupleval2'),
            })

            # modifying the property value shouldn't update the node
            q = '''
                test:guid=(d0,)
                $d=:data
                $d.dict = $lib.undef
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].get('data')['dict'], {'dictkey': 'dictval'})

            q = '''
                test:guid=(d0,)
                $c=:comp
                $c.rem((1))
                $m=:mutcomp
                $m.1.rem((3))
                return(($c, :comp, $m, :mutcomp))
            '''
            valu = await core.callStorm(q)
            self.eq(valu, (
                (1, 'foo'),
                (1, 'foo'),
                ('foo', (1, 2)),
                ('foo', (1, 2, 3)),
            ))

            # Nodeprops could have mutable types in them so make sure modifying
            # them doesn't cause modifications to the node
            q = '''
                $data = { test:guid=(d0,) return(:data) }
                [ test:str=foobar :baz=(test:guid:data, $data) ]
                ($prop, $valu) = :baz
                $valu.list.rem(listval0)
                return((:baz, $valu))
            '''
            valu = await core.callStorm(q)

            exp = {
                'str': 'strval',
                'int': 1,
                'dict': {'dictkey': 'dictval'},
                'list': ('listval1',),
                'tuple': ('tupleval0', 'tupleval1'),
            }

            self.eq(valu, (('test:guid:data', data), exp))

            # Make sure $node.props aren't modifiable either
            nodes = await core.nodes('test:str=foobar $node.props.baz.1.list.rem(listval0)')
            self.len(1, nodes)
            self.eq(nodes[0].get('baz'), ('test:guid:data', data))

            # Dereferencing mutable types from $node.props should
            # return mutable instances without mutating the original prop valu
            valu = await core.callStorm('test:str=foobar ($prop, $valu) = :baz $valu.list.rem(listval0) return((:baz, $valu))')
            self.eq(valu, (('test:guid:data', data), exp))

    async def test_cortex_cron_authgates(self):
        async with self.getRegrCore('2.225.0-cron-authgates') as core:
            self.len(1, await core.listCronJobs())

            gates = []
            for gate in core.auth.getAuthGates():
                if gate.type == 'cronjob':
                    gates.append(gate)
            self.len(1, gates)

            # Allow the cortex to perform a txn and close down cleanly.
            await core.sync()
