import os
import http
import socket
import asyncio
import contextlib

from unittest import mock

import cryptography.hazmat.primitives.hashes as c_hashes

import synapse.exc as s_exc
import synapse.axon as s_axon
import synapse.common as s_common
import synapse.cortex as s_cortex
import synapse.telepath as s_telepath

import synapse.lib.aha as s_aha
import synapse.lib.base as s_base
import synapse.lib.cell as s_cell
import synapse.lib.link as s_link
import synapse.lib.const as s_const
import synapse.lib.certdir as s_certdir
import synapse.lib.logging as s_logging
import synapse.lib.msgpack as s_msgpack
import synapse.lib.stormsvc as s_stormsvc
import synapse.lib.provision as s_provision

import synapse.tools.aha.list as s_a_list

import synapse.tools.aha.enroll as s_tools_enroll
import synapse.tools.aha.provision.user as s_tools_provision_user
import synapse.tools.aha.provision.service as s_tools_provision_service

import synapse.tests.utils as s_test

realaddsvc = s_aha.AhaCell.addAhaSvc

async def getTopoCerts(genr):
    # collect the revocations replayed before the topology sync sentinel
    infos = []
    async with contextlib.aclosing(genr.__aiter__()) as items:
        async for mesg in items:

            if mesg[0] == 'svc:sync':
                return infos

            if mesg[0] == 'cert:revoke':
                infos.append(mesg[1]['info'])

def getDuraInfo(cell):
    # the revocation record of the last durable message the cell has handled
    last = cell.slab.last(db='cell:aha:durable')
    if last is None:
        return None

    return s_msgpack.un(last[1])[1]['info']

async def mockaddsvc(self, name, info):
    if getattr(self, 'testerr', False):
        raise s_exc.SynErr(mesg='newp')
    return await realaddsvc(self, name, info)

class ExecTeleCallerApi(s_cell.CellApi):
    async def exectelecall(self, url, meth, *args, **kwargs):
        return await self.cell.exectelecall(url, meth, *args, **kwargs)

class ExecTeleCaller(s_cell.Cell):
    cellapi = ExecTeleCallerApi

    async def exectelecall(self, url, meth, *args, **kwargs):

        async with await s_telepath.openurl(url) as prox:
            meth = getattr(prox, meth)
            resp = await meth(*args, **kwargs)
            return resp

class SpecialPathApi(s_cell.CellApi):
    async def __anit__(self, cell, link, user, path):
        await super().__anit__(cell, link, user)
        self.path = path

    async def getTestPath(self):
        return self.path

class PathAwareCell(s_cell.Cell):
    async def getCellApi(self, link, user, path):
        if not path:
            return await self.cellapi.anit(self, link, user)
        return await SpecialPathApi.anit(self, link, user, path)

class AhaStormSvcApi(s_cell.CellApi, s_stormsvc.StormSvc):
    _storm_svc_pkg = {  # type: ignore
        'name': 'ahastormsvc',
        'version': '0.0.1',
        'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
        'commands': (
            {
                'name': 'ahastormsvc.hi',
                'storm': '$lib.print(hello)',
            },
        ),
    }

class AhaStormSvcCell(s_cell.Cell):
    celltype = 'ahastormsvc'
    cellapi = AhaStormSvcApi

class AhaStormSvc2Api(s_cell.CellApi, s_stormsvc.StormSvc):
    _storm_svc_pkg = {  # type: ignore
        'name': 'ahastormsvc2',
        'version': '0.0.1',
        'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
        'commands': (
            {
                'name': 'ahastormsvc2.hi',
                'storm': '$lib.print(hello2)',
            },
        ),
    }

class AhaStormSvc2Cell(s_cell.Cell):
    celltype = 'ahastormsvc2'
    cellapi = AhaStormSvc2Api

async def waitAhaTopo(aha, name, check, timeout=10):
    # consume the AHA topology stream until the named service satisfies check
    async def wait():
        genr = aha.getAhaTopo()
        try:
            async for mesg, info in genr:
                entry = info.get('entry')
                if entry is not None and entry.get('name') == name and check(entry):
                    return await aha.getAhaSvc(name)

        finally:
            await genr.aclose()

    return await asyncio.wait_for(wait(), timeout=timeout)

def isAhaSvcHeld(aha, name):
    # the service is held online by a session on this AHA
    sessions = {s_common.guid(iden) for iden in aha.dmon.sessions.keys()}
    return aha._getSvcSess(name) in sessions

class AhaTest(s_test.SynTest):

    async def test_lib_aha_clone(self):

        zoinks = 'zoinks.aha.loop.vertex.link'

        with self.getTestDir() as dirn:

            dir0 = s_common.gendir(dirn, 'aha0')
            dir1 = s_common.gendir(dirn, 'aha1')

            async with self.getTestAha(dirn=dir0) as aha0:

                ahacount = len(await aha0.getAhaUrls())
                async with aha0.getLocalProxy() as proxy0:
                    self.len(ahacount, await proxy0.getAhaUrls())
                    self.len(ahacount, await proxy0.getAhaServers())

                    purl = await proxy0.addAhaClone(zoinks, port=0)

                # pass the clone's real dns:name so the test fixture's dmon cert
                # matches it ( otherwise getTestAha defaults the dmon hostname and
                # the promoted clone's self-registration self-connect hits a cert
                # mismatch; in production the clone's dns:name and dmon hostname
                # are consistent ).
                conf1 = {'clone': purl, 'dns:name': zoinks}
                async with self.getTestAha(conf=conf1, dirn=dir1) as aha1:

                    await aha1.sync()

                    self.eq(aha0.iden, aha1.iden)
                    self.nn(aha1.conf.get('parent'))

                    # the completed backup stream used up the clone URL
                    cloniden = s_telepath.chopurl(purl)['path'].strip('/')
                    self.none(await aha0.getAhaClone(cloniden))
                    self.none(await aha1.getAhaClone(cloniden))

                    with self.raises(s_exc.NoSuchName):
                        async with await s_telepath.openurl(purl):
                            self.fail('Connected to a used clone URL')  # pragma: no cover

                    # the clone is assigned the next sequential aha:name and
                    # registers itself as a mirror with the leader.
                    self.eq('001.aha', aha1.conf.get('aha:name'))
                    self.false(aha1.isactive)

                    svc = await waitAhaTopo(aha0, '001.aha.synapse', lambda e: e['online'] and e['info'].get('ready'))
                    self.false(svc.get('leader'))
                    self.eq('aha', svc['info'].get('type'))
                    self.eq(aha0.iden, svc['info'].get('iden'))
                    self.eq(zoinks, svc['info']['urlinfo'].get('hostname'))
                    self.nn(svc['info']['urlinfo'].get('host'))

                    names = [s['name'] async for s in aha0.getAhaSvcs()]
                    self.isin('000.aha.synapse', names)
                    self.isin('001.aha.synapse', names)

                    mirrors = await aha0.getAhaSvcMirrors(aha0.iden)
                    self.eq(['001.aha.synapse'], [m['name'] for m in mirrors])

                    mirror = await aha0.getAhaSvc('aha...', filters={'mirror': True})
                    self.eq('001.aha.synapse', mirror.get('name'))

                    # the mirror can be resolved and connected to by its aha:name.
                    proxy = await aha0.getAhaSvcProxy(svc)
                    cellinfo = await proxy.getCellInfo()
                    self.eq(aha1.runid, cellinfo['cell']['run'])

                    await aha1.sync()
                    svc = await aha1.getAhaSvc('001.aha...')
                    self.true(svc.get('online'))
                    self.false(svc.get('leader'))

                    # the follower registration runs as a passive coro.
                    self.len(1, aha1.passivecoros)
                    self.true(all(c.get('task') is not None for c in aha1.passivecoros.values()))

                    # a mirror re-registers when its link drops and reports ready
                    # once its nexus enters the real-time window.
                    aha1.nexsroot.ready.clear()
                    await aha0.setAhaSvcDown('001.aha...', aha0._getSvcSess('001.aha.synapse'))

                    await waitAhaTopo(aha0, '001.aha.synapse', lambda e: e['online'] and not e['info'].get('ready'))

                    aha1.nexsroot.ready.set()
                    await waitAhaTopo(aha0, '001.aha.synapse', lambda e: e['online'] and e['info'].get('ready'))

                    serv0 = await aha0.getAhaServers()
                    serv1 = await aha1.getAhaServers()

                    self.len(ahacount + 1, serv0)
                    self.eq(serv0, serv1)

                    # ensure some basic functionality is being properly mirrored

                    iden = s_common.guid()
                    # Adding, downing, and removing service is also nexusified
                    info = {'urlinfo': {'host': '127.0.0.1', 'port': 8080,
                                        'scheme': 'tcp'},
                            'session': iden}

                    await aha0.addAhaSvc('test...', info)
                    await aha1.sync()
                    mnfo = await aha1.getAhaSvc('test...')
                    self.eq(mnfo.get('name'), 'test.synapse')

                    async with aha0.waiter(1, 'aha:svc:down', timeout=6):
                        await aha0.setAhaSvcDown('test...', iden)

                    await aha1.sync()

                    mnfo = await aha1.getAhaSvc('test...')
                    self.false(mnfo.get('online'))

                    await aha0.delAhaSvc('test...')
                    await aha1.sync()

                    mnfo = await aha1.getAhaSvc('test...')
                    self.none(mnfo)

                    # cert revocations are replicated with the same nexus offs
                    hash00 = 'a' * 64
                    hash01 = 'b' * 64
                    info00 = await aha0.revokeAhaCert(hash00, reason='lost')
                    info01 = await aha0.revokeAhaCert(hash01)
                    await aha1.sync()

                    self.true(aha1.isCertRevoked(hash00))
                    self.eq(info00, aha1.getRevokedCert(hash00))
                    self.eq(info01, aha1.getRevokedCert(hash01))
                    durable = await s_test.alist(aha0._getTopoDurable())
                    self.len(2, durable)
                    self.eq(durable, await s_test.alist(aha1._getTopoDurable()))

                    # a durahash taken against the leader is valid against the mirror
                    dura00 = durable[0][1][1]['durahash']
                    dura01 = durable[1][1][1]['durahash']
                    self.eq([info01], await getTopoCerts(aha1.getAhaTopo(durahash=dura00)))

                    # a client using a durahash from the leader catches up from the mirror
                    async with await s_telepath.AhaClient.anit(aha1.getLocalUrl(), durahash=dura00) as client:
                        certs = []
                        async def oncert(mesg):
                            certs.append(mesg[1]['info'])

                        client.on('cert:revoke', oncert)
                        await client.waitTopoReady(timeout=10)
                        self.eq([info01], certs)
                        self.eq(dura01, client.durahash)

                    # a client with no local store replays everything for an unknown durahash
                    with self.getLoggerStream('synapse.telepath') as stream:
                        async with await s_telepath.AhaClient.anit(aha1.getLocalUrl(), durahash='f' * 64) as client:
                            certs = []
                            client.on('cert:revoke', oncert)
                            await client.waitTopoReady(timeout=10)
                            await stream.expect(f'AHA has no durable topology message {"f" * 64}')
                            self.eq([info00, info01], certs)
                            self.eq(dura01, client.durahash)

                    # a mirror lagging the leader syncs before looking up a durahash again
                    syncs = []
                    realsync = aha1.sync
                    async def countsync():
                        syncs.append(True)
                        return await realsync()

                    misses = [dura00]
                    realoffs = aha1._getTopoDuraOffs
                    def lagoffs(durahash):
                        if durahash in misses:
                            misses.remove(durahash)
                            return None

                        return realoffs(durahash)

                    with mock.patch.object(aha1, 'sync', countsync):
                        with mock.patch.object(aha1, '_getTopoDuraOffs', lagoffs):
                            self.eq([info01], await getTopoCerts(aha1.getAhaTopo(durahash=dura00)))
                            self.len(1, syncs)

                        # a durahash the leader does not have either is still a miss
                        with self.raises(s_exc.BadDuraHash):
                            await getTopoCerts(aha1.getAhaTopo(durahash='f' * 64))

                        self.len(2, syncs)

                    # a mirror which cannot sync raises a retryable error and the client keeps its durahash
                    async def failsync():
                        raise s_exc.LinkErr(mesg='Mirror cannot reach leader for write request')

                    pops = []
                    async def popdurable():
                        pops.append(True)

                    with mock.patch.object(aha1, 'sync', failsync):

                        with self.raises(s_exc.LinkErr):
                            await getTopoCerts(aha1.getAhaTopo(durahash='f' * 64))

                        with self.getLoggerStream('synapse.telepath') as stream:
                            async with await s_telepath.AhaClient.anit(aha1.getLocalUrl(), durahash='f' * 64,
                                                                       popdurable=popdurable) as client:
                                await stream.expect('AHA topology sync task restarting')
                                self.eq('f' * 64, client.durahash)
                                self.len(0, pops)
                                self.false(client.topoready.is_set())

                    self.true(aha0.isactive)
                    self.false(aha1.isactive)

                    async with aha1.getLocalProxy() as proxy:
                        await proxy.promote()

                    self.false(aha0.isactive)
                    self.true(aha1.isactive)

                    # the promoted clone now registers itself as the leader AHA.
                    svc = await waitAhaTopo(aha1, '001.aha.synapse',
                                            lambda e: e['online'] and isAhaSvcHeld(aha1, '001.aha.synapse'))
                    self.eq('001.aha.synapse', svc.get('name'))
                    self.true(svc.get('leader'))

                    # the demoted leader re-registers as a mirror with the new leader.
                    svc = await waitAhaTopo(aha1, '000.aha.synapse', lambda e: e['online'] and e['info'].get('ready') and
                                            isAhaSvcHeld(aha1, '000.aha.synapse'))
                    self.false(svc.get('leader'))

                    mirrors = await aha1.getAhaSvcMirrors(aha1.iden)
                    self.eq(['000.aha.synapse'], [m['name'] for m in mirrors])

                    # we connect to the promoted clone using the dns:name it
                    # advertises rather than the 001.aha.synapse name we filed it
                    # under, which is the only name it presents a cert for.
                    svc = await aha1.getAhaSvc('001.aha...')
                    proxy = await aha1.getAhaSvcProxy(svc)
                    cellinfo = await proxy.getCellInfo()
                    self.eq(aha1.iden, cellinfo['cell']['iden'])

                    # a mirror shutting down is marked offline on the leader.
                    await aha0.fini()
                    svc = await aha1._waitAhaSvcDown('000.aha...', timeout=10)
                    self.false(svc.get('online'))
                    self.false(svc['info'].get('ready'))

            # Remove 000.aha.loop.vertex.link since we're done with him + coverage
            async with self.getTestAha(conf={'dns:name': zoinks}, dirn=dir1) as aha1:

                # on reboot the clone keeps its own 001.aha name rather than
                # reverting to the leader's 000.aha inherited via the backup.
                self.eq('001.aha', aha1.conf.get('aha:name'))

                async with aha1.getLocalProxy() as proxy1:
                    srvs = await proxy1.getAhaServers()
                    self.len(2, srvs)
                    aha00 = [info for info in srvs if info.get('host') == '000.aha.loop.vertex.link'][0]
                    data = await proxy1.delAhaServer(aha00.get('host'), aha00.get('port'))
                    self.eq(data.get('host'), aha00.get('host'))
                    self.eq(data.get('port'), aha00.get('port'))

                    srvs = await proxy1.getAhaServers()
                    self.len(1, srvs)
                    urls = await proxy1.getAhaUrls()
                    self.len(1, urls)

    async def test_lib_aha_offon(self):

        with self.getTestDir() as dirn:
            cell0_dirn = s_common.gendir(dirn, 'cell0')
            async with self.getTestAha(dirn=dirn) as aha:

                replaymult = 1
                if s_common.envbool('SYNDEV_NEXUS_REPLAY'):
                    replaymult = 2

                purl = await aha.addAhaSvcProv('0.cell')

                conf = {'aha:provision': purl}
                async with self.getTestCell(s_test.TestCell00, dirn=cell0_dirn, conf=conf) as cell:

                    await aha._waitAhaSvcOnline('0.cell...', timeout=10)

                    svc = await aha.getAhaSvc('0.cell...')
                    linkiden = aha._getSvcSess(svc.get('name'))

                    # a generic test cell reports its service type
                    self.eq('testcell00', svc['info']['type'])

                    # Tear down the Aha cell.
                    await aha.__aexit__(None, None, None)

            with self.getLoggerStream('synapse.lib.aha') as stream:
                async with self.getTestAha(dirn=dirn) as aha:
                    await stream.expect('Set [0.cell.synapse] offline.', timeout=12)
                    svc = await aha.getAhaSvc('0.cell...')
                    self.false(svc.get('online'))

                    # Try setting something down a second time
                    await aha.setAhaSvcDown('0.cell...', linkiden)
                    svc = await aha.getAhaSvc('0.cell...')
                    self.false(svc.get('online'))

                    # a down write carrying a stale session iden ( the service has
                    # already reconnected and re-registered under a new one ) must
                    # change nothing and must announce nothing.
                    info = {
                        'iden': s_common.guid(),
                        'run': s_common.guid(),
                        'type': 'downtype',
                        'ready': True,
                        'session': 'sess00',
                        'urlinfo': {'scheme': 'ssl', 'host': '127.0.0.1', 'port': 4443},
                    }

                    await aha.addAhaSvc('00.down...', info)
                    self.eq('sess00', aha._getSvcSess('00.down.synapse'))

                    info['session'] = 'sess01'
                    await aha.addAhaSvc('00.down...', info)
                    self.eq('sess01', aha._getSvcSess('00.down.synapse'))

                    # stand in for AHA's cached telepath client to the service so
                    # that a regression which pops and finis it is caught.
                    client = await s_base.Base.anit()
                    aha.clients['00.down.synapse'] = client

                    # the entry is still online, so the pre-push guard does not skip
                    # the write and the compare-and-set is what must decline it.
                    waiter = aha.waiter(1, 'aha:svc:down')

                    stream.clear()
                    await aha.setAhaSvcDown('00.down...', 'sess00')

                    # the push is awaited to completion, so the event would already
                    # have fired by the time we get here.
                    self.none(await waiter.wait(timeout=0.1))
                    self.notin('Set [00.down.synapse] offline.', stream.getvalue())

                    svc = await aha.getAhaSvc('00.down...')
                    self.true(svc.get('online'))
                    self.true(svc['info'].get('ready'))
                    self.eq('sess01', aha._getSvcSess('00.down.synapse'))

                    self.eq(client, aha.clients.get('00.down.synapse'))
                    self.false(client.isfini)

                    # the down which does match the current session behaves as it
                    # always has.
                    stream.clear()
                    async with aha.waiter(1, 'aha:svc:down', timeout=6):
                        await aha.setAhaSvcDown('00.down...', 'sess01')

                    await stream.expect('Set [00.down.synapse] offline.', timeout=6)

                    svc = await aha.getAhaSvc('00.down...')
                    self.false(svc.get('online'))
                    self.false(svc['info'].get('ready'))
                    self.none(aha._getSvcSess('00.down.synapse'))

                    self.none(aha.clients.get('00.down.synapse'))
                    self.true(client.isfini)

    async def test_lib_aha_basics(self):

        with self.raises(s_exc.NoSuchName):
            await s_telepath.getAhaProxy({})

        with self.raises(s_exc.NotReady):
            await s_telepath.getAhaProxy({'host': 'hehe.haha'})

        # We do inprocess reference counting for urls and clients.
        urls = ['newp://newp@newp', 'newp://newp@newp']
        info = await s_telepath.addAhaUrl(urls)
        self.eq(info.get('refs'), 1)
        # There is not yet a telepath client which is using these urls.
        self.none(info.get('client'))
        info = await s_telepath.addAhaUrl(urls)
        self.eq(info.get('refs'), 2)

        await s_telepath.delAhaUrl(urls)
        self.len(1, s_telepath.aha_clients)
        await s_telepath.delAhaUrl(urls)
        self.len(0, s_telepath.aha_clients)

        self.eq(0, await s_telepath.delAhaUrl('newp'))

        async with self.getTestAha() as aha:

            cell0_dirn = s_common.gendir(aha.dirn, 'cell0')

            ahaurls = await aha.getAhaUrls()

            conf = {'aha:provision': await aha.addAhaSvcProv('0.cell')}
            async with self.getTestCell(s_test.TestCell00, dirn=cell0_dirn, conf=conf) as cell:

                await aha._waitAhaSvcOnline('0.cell...', timeout=10)

                with self.raises(s_exc.NoSuchName):
                    await s_telepath.getAhaProxy({'host': 'hehe.haha'})

                async with await s_telepath.openurl('aha://testcell00...') as proxy:
                    self.nn(await proxy.getCellIden())

                # connection failures name the address the aha url resolved to
                orig = s_link.connect
                svcport = cell.sockaddr[1]

                async def connect(host, port, *args, **kwargs):
                    if port == svcport:
                        raise ConnectionRefusedError(111, 'newp')
                    return await orig(host, port, *args, **kwargs)

                with mock.patch('synapse.lib.link.connect', connect):
                    with self.raises(s_exc.LinkErr) as cm:
                        await s_telepath.openurl('aha://testcell00...')

                self.isin(f':{svcport}', cm.exception.get('url'))
                self.isin('Unable to connect to ', cm.exception.get('mesg'))
                self.isin(cm.exception.get('url'), cm.exception.get('mesg'))
                self.isinstance(cm.exception.__cause__, ConnectionRefusedError)

                with self.raises(s_exc.BadArg):
                    _proxy = await cell.ahaclient.proxy(timeout=2)
                    await _proxy.modAhaSvcInfo('cell...', {'newp': 'newp'})

                async with await s_telepath.openurl('aha://0.cell...') as proxy:
                    self.nn(await proxy.getCellIden())

                # force a reconnect...
                proxy = await cell.ahaclient.proxy(timeout=2)
                # re-registration fires a single aha:svc:add ( no separate
                # leader-alias registration ); a timeout avoids a hang if it changes.
                async with aha.waiter(1, 'aha:svc:add', timeout=6):
                    await proxy.fini()

                async with await s_telepath.openurl('aha://testcell00...') as proxy:
                    self.nn(await proxy.getCellIden())

                # force the service into passive mode; it remains the term
                # leader for its type and stays resolvable by type once online.
                # re-registration happens in place ( no disconnect ) so the
                # service never goes down.
                await cell.setCellActive(False)

                await aha._waitAhaSvcOnline('testcell00...', timeout=6)
                async with await s_telepath.openurl('aha://testcell00...') as proxy:
                    self.nn(await proxy.getCellIden())

                async with await s_telepath.openurl('aha://0.cell...') as proxy:
                    self.nn(await proxy.getCellIden())

                await cell.setCellActive(True)

                await aha._waitAhaSvcOnline('testcell00...', timeout=6)
                async with await s_telepath.openurl('aha://testcell00...') as proxy:
                    self.nn(await proxy.getCellIden())

            conf = {'aha:provision': await aha.addAhaSvcProv('0.cell')}
            async with self.getTestCell(ctor=PathAwareCell, conf=conf) as cell:

                info = await cell.getCellInfo()
                celliden = info['cell']['iden']

                self.eq(info['cell']['aha'], {'name': '0.cell', 'network': 'synapse'})

                await aha._waitAhaSvcOnline('pathawarecell...', timeout=10)
                await aha._waitAhaSvcOnline('0.cell...', timeout=10)

                async with await s_telepath.openurl('aha://pathawarecell.synapse') as proxy:
                    self.eq(celliden, await proxy.getCellIden())

                async with await s_telepath.openurl('aha://0.cell.synapse') as proxy:
                    self.eq(celliden, await proxy.getCellIden())

                async with await s_telepath.openurl('aha://0.cell.synapse/*/hehe/haha') as proxy:
                    self.eq(celliden, await proxy.getCellIden())
                    self.eq(('hehe', 'haha'), await proxy.getTestPath())

                async with aha.getLocalProxy() as ahaproxy:

                    svcs = [x async for x in ahaproxy.getAhaSvcs()]
                    self.len(2, svcs)
                    names = [s['name'] for s in svcs]
                    self.sorteq(('000.aha.synapse', '0.cell.synapse'), names)

                    self.nn(await ahaproxy.getCaCert())

            # We can use HTTP API to get the registered services
            await aha.addUser('lowuser', passwd='lowuser')
            await aha.auth.rootuser.setPasswd('secret')

            host, httpsport = await aha.addHttpsPort(0)
            svcsurl = f'https://localhost:{httpsport}/api/v3/aha/services'

            async with self.getHttpSess(auth=('root', 'secret'), port=httpsport) as sess:

                async with sess.get(svcsurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info.get('status'), 'ok')
                    result = info.get('result')
                    self.len(2, result)
                    self.eq({'000.aha.synapse', '0.cell.synapse'},
                            {svcentry.get('name') for svcentry in result})

                async with sess.get(svcsurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info.get('status'), 'ok')
                    result = info.get('result')
                    self.len(2, result)
                    self.eq({'000.aha.synapse', '0.cell.synapse'},
                            {svcentry.get('name') for svcentry in result})

                # Sad path
                async with sess.get(svcsurl, json={'newp': 'hehe'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'BadArg')

                # revoke a certificate by its SHA256 hash
                revokeurl = f'https://localhost:{httpsport}/api/v3/aha/certs/revoke'
                revokedurl = f'https://localhost:{httpsport}/api/v3/aha/certs/revoked'

                async with sess.get(revokedurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    self.eq(await resp.json(), {'status': 'ok', 'result': []})

                certhash = 'a' * 64
                async with sess.post(revokeurl, json={'certhash': certhash, 'reason': 'key leaked'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info.get('status'), 'ok')
                    record = info.get('result')
                    self.eq(record['certhash'], certhash)
                    self.eq(record['reason'], 'key leaked')
                    self.eq(record['user'], aha.auth.rootuser.iden)
                    self.nn(record['time'])
                    self.nn(record['offs'])
                    self.eq(record, aha.getRevokedCert(certhash))

                # already revoked
                async with sess.post(revokeurl, json={'certhash': certhash}) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    self.eq(await resp.json(), {'status': 'ok', 'result': None})

                certhash2 = 'b' * 64
                async with sess.post(revokeurl, json={'certhash': certhash2}) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.none(info['result']['reason'])

                async with sess.get(revokedurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info.get('status'), 'ok')
                    self.eq([certhash, certhash2], [r['certhash'] for r in info.get('result')])

                async with sess.post(revokeurl, json={'certhash': 'd' * 64, 'reason': 'a' * 1024}) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info['result']['reason'], 'a' * 1024)

                async with sess.get(revokedurl, json={'newp': 'hehe'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('code'), 'BadArg')

                for badhash in ('A' * 64, 'a' * 63, 'a' * 64 + '\n', 'g' * 64, 10):
                    async with sess.post(revokeurl, json={'certhash': badhash}) as resp:
                        self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                        info = await resp.json()
                        self.eq(info.get('status'), 'err')
                        self.eq(info.get('code'), 'SchemaViolation')

                for badreason in ('a' * 1025, 10, ['hehe']):
                    async with sess.post(revokeurl, json={'certhash': 'c' * 64, 'reason': badreason}) as resp:
                        self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                        info = await resp.json()
                        self.eq(info.get('code'), 'SchemaViolation')

                self.false(aha.isCertRevoked('c' * 64))

                with mock.patch.object(aha, 'revokeAhaCert', side_effect=s_exc.BadState(mesg='newp')):
                    async with sess.post(revokeurl, json={'certhash': 'c' * 64}) as resp:
                        self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                        info = await resp.json()
                        self.eq(info.get('code'), 'BadState')
                        self.eq(info.get('mesg'), 'newp')

                async with sess.post(revokeurl, json={'certhash': certhash, 'newp': 'hehe'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('code'), 'SchemaViolation')

                async with sess.post(revokeurl, json={'reason': 'hehe'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('code'), 'SchemaViolation')

                async with sess.post(revokeurl, data=b'newp') as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('code'), 'SchemaViolation')

            async with self.getHttpSess(port=httpsport) as sess:
                async with sess.post(revokeurl, json={'certhash': 'c' * 64}) as resp:
                    self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)
                    info = await resp.json()
                    self.eq(info.get('code'), 'AuthDeny')

                async with sess.get(revokedurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)

            # Sad path
            async with self.getHttpSess(auth=('lowuser', 'lowuser'), port=httpsport) as sess:
                async with sess.get(svcsurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.FORBIDDEN)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'AuthDeny')

                async with sess.post(revokeurl, json={'certhash': 'c' * 64}) as resp:
                    self.eq(resp.status, http.HTTPStatus.FORBIDDEN)
                    info = await resp.json()
                    self.eq(info.get('code'), 'AuthDeny')

                async with sess.get(revokedurl) as resp:
                    self.eq(resp.status, http.HTTPStatus.FORBIDDEN)
                    info = await resp.json()
                    self.eq(info.get('code'), 'AuthDeny')

                self.false(aha.isCertRevoked('c' * 64))

            async with aha.getLocalProxy() as ahaproxy:
                await ahaproxy.delAhaSvc('0.cell.synapse')
                self.none(await ahaproxy.getAhaSvc('0.cell.synapse'))
                # the AHA service itself remains registered
                self.eq(['000.aha.synapse'], [s['name'] async for s in ahaproxy.getAhaSvcs()])

            # test that services get updated aha server list
            with self.getTestDir() as dirn:

                conf = {'aha:provision': await aha.addAhaSvcProv('00.cell')}

                # can't assume just one due to enterprise tests with raft...
                ahacount = len(await aha.getAhaUrls())

                async with self.getTestCell(s_test.TestCell00, conf=conf, dirn=dirn) as cell:
                    self.len(ahacount, cell.conf.get('aha:servers'))

                await aha.addAhaServer({'host': 'zoinks.aha.loop.vertex.link'})

                self.len(ahacount + 1, await aha.getAhaServers())

                # the refreshed server list arrives on the topology sync stream
                # ( ahead of the svc:sync sentinel ) rather than with the proxy,
                # so wait for the sync before reading the updated conf.
                async with self.getTestCell(s_test.TestCell00, conf=conf, dirn=dirn) as cell:
                    await cell.ahaclient.waitTopoReady(timeout=10)
                    self.len(ahacount + 1, cell.conf.get('aha:servers'))

                self.nn(await aha.delAhaServer('zoinks.aha.loop.vertex.link', 27492))
                self.len(ahacount, await aha.getAhaServers())

                async with self.getTestCell(s_test.TestCell00, conf=conf, dirn=dirn) as cell:
                    await cell.ahaclient.waitTopoReady(timeout=10)
                    self.len(ahacount, cell.conf.get('aha:servers'))
                    s_common.yamlsave({'aha:servers': [cell.conf.get('aha:servers')[0]]}, dirn, 'cell.mods.yaml')

                async with self.getTestCell(s_test.TestCell00, conf=conf, dirn=dirn) as cell:
                    await cell.ahaclient.proxy()

                # aha:servers must be a list; a bare string is rejected
                with self.raises(s_exc.BadConfValu) as cm:
                    s_common.yamlsave({'aha:servers': 'ssl://newp'}, dirn, 'cell.mods.yaml')
                    async with self.getTestCell(s_test.TestCell00, conf=conf, dirn=dirn) as cell:
                        pass
                self.isin('Invalid config for aha:servers', cm.exception.get('mesg'))

                with self.raises(s_exc.BadConfValu) as cm:
                    s_common.yamlsave({'aha:servers': ['ssl://okay.com', 'tcp://newp']}, dirn, 'cell.mods.yaml')
                    async with self.getTestCell(s_test.TestCell00, conf=conf, dirn=dirn) as cell:
                        pass
                self.isin('Invalid config for aha:servers', cm.exception.get('mesg'))

                # dns:name is required for AhaCell. Use a fresh dirn (rather than
                # the one shared by the TestCell00 boots above) so this cell
                # bootstraps its own CA instead of reusing a certdir that only
                # holds a trusted CA cert (no private key) from provisioning.
                ahadirn = s_common.gendir(dirn, 'ahacell')
                ahaconf = {'aha:network': 'synapse', 'dns:name': 'zz.aha.loop.vertex.link'}

                with self.raises(s_exc.BadConfValu) as cm:
                    s_common.yamlsave({'dmon:listen': 'tcp://newp'}, ahadirn, 'cell.mods.yaml')
                    async with self.getTestCell(s_aha.AhaCell, conf=ahaconf, dirn=ahadirn) as cell:
                        pass
                self.isin('AHA bind URLs must begin with ssl://', cm.exception.get('mesg'))

                with self.raises(s_exc.BadConfValu) as cm:
                    s_common.yamlsave({'provision:listen': 'tcp://newp'}, ahadirn, 'cell.mods.yaml')
                    async with self.getTestCell(s_aha.AhaCell, conf=ahaconf, dirn=ahadirn) as cell:
                        pass
                self.isin('Invalid config for provision:listen', cm.exception.get('mesg'))

    async def test_lib_aha_loadenv(self):

        with self.getTestDir() as dirn:

            async with self.getTestAha() as aha:
                host, port = await aha.dmon.listen('tcp://127.0.0.1:0')
                await aha.auth.rootuser.setPasswd('hehehaha')

                conf = {
                    'version': 1,
                    'aha:servers': [
                        f'tcp://root:hehehaha@127.0.0.1:{port}/',
                    ],
                }

                path = s_common.genpath(dirn, 'telepath.yaml')
                s_common.yamlsave(conf, path)

                # No clients have been loaded yet.
                with self.raises(s_exc.NotReady) as cm:
                    await s_telepath.openurl('aha://visi@foo.bar.com')
                self.eq(cm.exception.get('mesg'),
                        'No aha servers registered to lookup foo.bar.com')

                fini = await s_telepath.loadTeleEnv(path)

                # Should be one uninitialized aha client
                self.len(1, s_telepath.aha_clients)
                [info] = s_telepath.aha_clients.values()
                self.none(info.get('client'))

                with self.raises(s_exc.NoSuchName):
                    await s_telepath.openurl('aha://visi@foo.bar.com')

                # Connecting to an aha url should have initialized the client
                self.len(1, s_telepath.aha_clients)
                self.nn(info.get('client'))
                await fini()

    async def test_lib_aha_finid_cell(self):

        async with self.getTestAha() as aha:

            conf = {'aha:provision': await aha.addAhaSvcProv('0.cell')}

            async with self.getTestCell(s_test.TestCell00, conf=conf) as cell:

                await aha._waitAhaSvcOnline('0.cell...', timeout=10)

                async with await s_telepath.openurl('aha://0.cell...') as proxy:
                    self.nn(await proxy.getCellIden())

                proxy = await cell.ahaclient.proxy()

                # the AhaClient ( ClientV2 ) clears its ready state as part of
                # the proxy fini callbacks, so waitfini avoids the notify race.
                await aha.fini()
                self.true(await proxy.waitfini(timeout=10))

                with self.raises(asyncio.TimeoutError):
                    await cell.ahaclient.proxy(timeout=0.1)

    async def test_lib_aha_onlink_fail(self):

        with mock.patch('synapse.lib.aha.AhaCell.addAhaSvc', mockaddsvc):

            async with self.getTestAha() as aha:

                replaymult = 1
                if s_common.envbool('SYNDEV_NEXUS_REPLAY'):
                    replaymult = 2

                aha.testerr = True
                conf = {'aha:provision': await aha.addAhaSvcProv('0.cell')}
                async with self.getTestCell(s_test.TestCell00, conf=conf) as cell:

                    svc = await aha.getAhaSvc('0.cell...')
                    self.none(svc)

                    aha.testerr = False
                    await aha._waitAhaSvcOnline('0.cell...', timeout=10)

                    svc = await aha.getAhaSvc('0.cell...')
                    self.nn(svc)
                    self.true(svc.get('online'))

                    async with await s_telepath.openurl('aha://0.cell...') as proxy:
                        self.nn(await proxy.getCellIden())

    async def test_lib_aha_logging(self):

        s_logging.setup()

        # The default test AHA is an inaugural leader, so it mints its own
        # 'aha:name' ( 000.aha ) and the 'service' log key uses the standard
        # '{name}.{network}' form. ( The 'dns:name' fallback in getSvcName is
        # still exercised earlier in boot, before the name is minted. )
        async with self.getTestAha() as aha:
            self.eq(aha.conf.get('aha:name'), '000.aha')
            self.eq(aha.ahasvcname, '000.aha.synapse')
            self.eq(aha.getSvcName(), '000.aha.synapse')

            with self.getLoggerStream('synapse.lib.aha') as stream:
                s_aha.logger.warning('aha test message')
                mesg = stream.jsonlines()[0]
                self.eq(mesg['service'], '000.aha.synapse')

        # An explicit 'aha:name' uses the standard '{name}.{network}' form.
        conf = {'aha:name': 'aha00'}
        async with self.getTestAha(conf=conf) as aha:
            self.eq(aha.ahasvcname, 'aha00.synapse')
            self.eq(aha.getSvcName(), 'aha00.synapse')

            with self.getLoggerStream('synapse.lib.aha') as stream:
                s_aha.logger.warning('aha test message')
                mesg = stream.jsonlines()[0]
                self.eq(mesg['service'], 'aha00.synapse')

    async def test_lib_aha_bootstrap(self):

        with self.getTestDir() as dirn:
            certdirn = s_common.gendir('certdir')
            with self.getTestCertDir(certdirn):

                conf = {
                    'aha:name': 'aha',
                    'aha:admin': 'root@do.vertex.link',
                    'aha:network': 'do.vertex.link',
                }

                async with self.getTestAha(dirn=dirn, conf=conf) as aha:

                    dnsname = aha.conf.req('dns:name')

                    self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'cas', 'do.vertex.link.crt')))
                    self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'cas', 'do.vertex.link.key')))
                    self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'hosts', f'{dnsname}.crt')))
                    self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'hosts', f'{dnsname}.key')))
                    self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'users', 'root@do.vertex.link.crt')))
                    self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'users', 'root@do.vertex.link.key')))

                    # we mint host certs for our dns:name only
                    self.none(aha.certdir.getHostCertPath('aha.do.vertex.link'))

                    host, port = await aha.dmon.listen(f'ssl://127.0.0.1:0?hostname={dnsname}&ca=do.vertex.link')

                    url = f'ssl://root@127.0.0.1:{port}?hostname={dnsname}&certname=root@do.vertex.link'
                    async with await s_telepath.openurl(url) as proxy:
                        await proxy.getCellInfo()

    async def test_lib_aha_noconf(self):

        # dns:name (SYN_AHA_DNS_NAME) is a required config option. Omitting it
        # entirely fails at boot with NeedConfValu.
        with self.getTestDir() as dirn:
            with self.raises(s_exc.NeedConfValu):
                async with await s_aha.AhaCell.anit(dirn, conf={'aha:network': 'synapse'}):
                    pass

        # Explicitly setting it to None fails schema validation with BadConfValu.
        with self.getTestDir() as dirn:
            conf = {'aha:network': 'synapse', 'dns:name': None}
            with self.raises(s_exc.BadConfValu):
                async with await s_aha.AhaCell.anit(dirn, conf=conf):
                    pass

    async def test_lib_aha_network_default(self):

        # the Aha cell defaults 'aha:network' to 'syn' when it is not configured
        # and bootstraps the network CA from that default.
        with self.getTestDir() as dirn:
            conf = {'health:sysctl:checks': False, 'dns:name': 'aha.syn'}
            async with await s_aha.AhaCell.anit(dirn, conf=conf) as aha:
                self.eq('syn', aha.conf.get('aha:network'))
                self.true(os.path.isfile(os.path.join(aha.dirn, 'certs', 'cas', 'syn.crt')))

        # the default is scoped to the Aha cell: the base Cell has no default
        self.eq('syn', s_aha.AhaCell.confbase['aha:network'].get('default'))
        self.none(s_cell.Cell.confbase['aha:network'].get('default'))

    def _freeUdpPort(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('', 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    async def test_lib_aha_svctype_index(self):

        async with self.getTestAha() as aha:

            # fetch-and-increment returns the next index per service type
            self.eq(0, await aha.getSvcTypeIndex('footype'))
            self.eq(1, await aha.getSvcTypeIndex('footype'))
            self.eq(2, await aha.getSvcTypeIndex('footype'))

            # each service type has an independent index
            self.eq(0, await aha.getSvcTypeIndex('bartype'))

            # the index may be set explicitly
            self.eq(10, await aha.setAhaSvcTypeIndex('footype', 10))
            self.eq(10, await aha.getSvcTypeIndex('footype'))

            # the interlocked check-and-set rejects a stale current value
            self.false(await aha._push('aha:svc:type:index:set', 'footype', 0, 99))
            self.eq(11, await aha.getSvcTypeIndex('footype'))

            # the setter is exposed via telepath
            async with aha.getLocalProxy() as proxy:
                await proxy.setAhaSvcTypeIndex('bartype', 5)

            self.eq(5, await aha.getSvcTypeIndex('bartype'))

    async def test_lib_aha_selfreg(self):

        followregs = []
        followreg = s_aha.AhaCell._runAhaFollowReg

        async def countFollowReg(cell):
            followregs.append(cell)
            return await followreg(cell)

        self.enterContext(mock.patch.object(s_aha.AhaCell, '_runAhaFollowReg', countFollowReg))

        with self.getTestDir() as dirn:

            async with self.getTestAha(dirn=dirn) as aha:

                # an inaugural AHA leader mints its own 000.aha name and
                # registers itself in its own registry.
                self.true(aha.isactive)
                self.true(aha.inaugural)
                self.eq('000.aha', aha.conf.get('aha:name'))
                self.eq('000.aha.synapse', aha.ahasvcname)

                # the self-registration active coro registers us asynchronously.
                svc = await aha._waitAhaSvcOnline('000.aha...', timeout=10)
                self.nn(svc)
                self.eq('000.aha.synapse', svc.get('name'))
                self.true(svc.get('online'))
                self.true(svc.get('leader'))
                self.eq('aha', svc['info'].get('type'))
                self.eq(aha.iden, svc['info'].get('iden'))

                # the reachable host is stamped from the dns:name link
                # ( loopback in tests, a routable address in production ).
                self.nn(svc['info']['urlinfo'].get('host'))

                # the AHA service is included in the service list.
                names = [s['name'] async for s in aha.getAhaSvcs()]
                self.isin('000.aha.synapse', names)

                # the celltype leader-alias resolves to the leader AHA.
                byt = await aha.getAhaSvcByType('aha')
                self.eq('000.aha.synapse', byt.get('name'))

                alias = await aha.getAhaSvc('aha...')
                self.eq('000.aha.synapse', alias.get('name'))

                # we advertise our dns:name, which is the name we present a host
                # cert for. our AHA service name is never a TLS identity.
                self.eq('000.aha.loop.vertex.link', alias['info']['urlinfo'].get('hostname'))

                # a client cannot resolve its user cert by walking up that name, so
                # we hand it the network to resolve from instead. the hint is added
                # for the calling user at read time, so it is not in the stored
                # entry the cell method returns above.
                async with aha.getLocalProxy() as proxy:

                    svc = await proxy.getAhaSvc('aha...')
                    self.eq('synapse', svc['info']['urlinfo'].get('certhost'))
                    self.eq('root', svc['info']['urlinfo'].get('user'))

                    byt = await proxy.getAhaSvcByType('aha')
                    self.eq('synapse', byt['info']['urlinfo'].get('certhost'))

                # ...so a service may resolve and connect to the AHA service.
                core = await aha.enter_context(self.addSvcToAha(aha, '00.cortex', s_cortex.Cortex))

                opts = {'vars': {'url': 'aha://aha...'}}
                q = '$prox = $lib.telepath.open($url) return($prox.getCellInfo().cell.iden)'
                self.eq(aha.iden, await core.callStorm(q, opts=opts))

                opts = {'vars': {'url': 'aha://000.aha...'}}
                self.eq(aha.iden, await core.callStorm(q, opts=opts))

                # the hint is added even for an entry we did not build the urlinfo
                # for, such as a statically configured aha:svcinfo or one which was
                # registered by hand.
                info = {'iden': s_common.guid(), 'type': 'newp',
                        'urlinfo': {'scheme': 'ssl', 'host': '127.0.0.1', 'port': 27492,
                                    'hostname': 'newp.vertex.link'}}
                await aha.addAhaSvc('00.newp...', info)

                async with aha.getLocalProxy() as proxy:
                    svc = await proxy.getAhaSvc('00.newp...')
                    self.eq('newp.vertex.link', svc['info']['urlinfo'].get('hostname'))
                    self.eq('synapse', svc['info']['urlinfo'].get('certhost'))

                # we build our peer connections against the hostname a service
                # advertises rather than the name we filed it under, since the CN
                # check is exact. an entry with no advertised hostname falls back.
                svcurl = aha.getAhaSvcUrl(alias)
                self.isin('hostname=000.aha.loop.vertex.link', svcurl)
                self.isin('certname=root@synapse', svcurl)

                nohost = {'name': '00.nohost.synapse',
                          'info': {'urlinfo': {'host': '127.0.0.1', 'port': 27492}}}
                self.isin('hostname=00.nohost.synapse', aha.getAhaSvcUrl(nohost))

                # the leader re-registers when its link drops.
                selfsess = aha._getSvcSess('000.aha.synapse')
                self.nn(selfsess)

                await aha.setAhaSvcDown('000.aha...', selfsess)

                def reregd(entry):
                    return (entry['online'] and entry['info'].get('ready') and
                            aha._getSvcSess('000.aha.synapse') not in (None, selfsess))

                svc = await waitAhaTopo(aha, '000.aha.synapse', reregd)
                self.true(isAhaSvcHeld(aha, '000.aha.synapse'))
                self.true(svc.get('leader'))

                # the leader never runs its follower registration, even at boot;
                # a following AHA logs and retries when it cannot reach its parent.
                self.len(1, aha.passivecoros)
                self.true(all(c.get('task') is None for c in aha.passivecoros.values()))
                self.len(0, followregs)

                with self.getLoggerStream('synapse.lib.aha') as stream:
                    aha.isfollower = True
                    aha.conf['parent'] = 'tcp://127.0.0.1:1/'
                    task = aha.schedCoro(aha._runAhaFollowReg())
                    await stream.expect('Error registering AHA mirror 000.aha with tcp://127.0.0.1:1/', timeout=12)

                task.cancel()
                aha.isfollower = False
                aha.conf.pop('parent')

                # a legacy AHA with no minted aha:name does not self-register:
                # inaugural-only naming leaves an already-deployed AHA out of the
                # registry until it is redeployed. clearing the name in-memory and
                # invoking the coros exercises their early-return guards.
                aha.conf.pop('aha:name')
                await aha._runAhaSelfReg()
                await aha._runAhaFollowReg()
                self.len(2, followregs)

            # on reboot the minted name persists and the type index is not
            # re-consumed ( the leader keeps 000.aha rather than taking 001.aha ).
            async with self.getTestAha(dirn=dirn) as aha:
                self.false(aha.inaugural)
                self.eq('000.aha', aha.conf.get('aha:name'))
                self.eq('000.aha.synapse', aha.ahasvcname)
                self.eq(1, await aha.getSvcTypeIndex('aha'))

    async def test_lib_aha_lead_term(self):

        async with self.getTestAha() as aha:

            svctype = 'cortex'
            svc00 = '00.cortex.synapse'
            svc01 = '01.cortex.synapse'

            # no term exists for a fresh service type
            self.none(await aha.getLeadTerm(svctype))

            # the first service to register takes leadership at its nexus offset
            t0 = await aha.regLeadTerm(svctype, svc00, 10)
            self.eq(t0['name'], svc00)
            self.eq(t0['nexsoffs'], 10)
            self.nn(t0['iden'])
            self.nn(t0['id'])
            self.eq(t0, await aha.getLeadTerm(svctype))

            # a second service booting behind the leader joins as a follower and
            # receives the current ( leader's ) term
            t1 = await aha.regLeadTerm(svctype, svc01, 5)
            self.eq(t1['name'], svc00)
            self.eq(t1['iden'], t0['iden'])

            # the current leader re-registering ( e.g. after a restart ) creates
            # a new term at its updated nexus offset
            t2 = await aha.regLeadTerm(svctype, svc00, 15, term=t0)
            self.eq(t2['name'], svc00)
            self.eq(t2['nexsoffs'], 15)
            self.ne(t2['iden'], t0['iden'])

            # a follower handing back an old svc00 term ( it only ever followed
            # svc00, which re-registered as t2 ) must not falsely detect a schism
            # even when its offset is past the newer same-leader term boundary.
            tf = await aha.regLeadTerm(svctype, svc01, 16, term=t0)
            self.eq(tf['name'], svc00)

            # an API driven ( forced ) promotion of svc01 records a new term
            t3 = await aha.setLeadTerm(svctype, svc01, 20)
            self.eq(t3['name'], svc01)
            self.eq(t3['nexsoffs'], 20)
            self.eq(t3, await aha.getLeadTerm(svctype))

            # the old leader returns having written past the new term boundary and
            # is detected as a schism ( it must be restored from a backup )
            with self.raises(s_exc.LeaderSchism):
                await aha.regLeadTerm(svctype, svc00, 25, term=t2)

            # the schism is signalled to the nexus handler as a None return
            self.none(await aha._push('aha:lead:term:reg', svctype, svc00, 25, t2, s_common.now()))

            # the old leader returning behind the new term boundary safely rejoins
            t4 = await aha.regLeadTerm(svctype, svc00, 18, term=t2)
            self.eq(t4['name'], svc01)
            self.eq(t4['iden'], t3['iden'])

            # a follower which has adopted the current term rejoins without schism
            t5 = await aha.regLeadTerm(svctype, svc00, 22, term=t3)
            self.eq(t5['name'], svc01)

            # with no known term the caller has no anchor and joins as a follower
            # rather than falsely detecting a schism
            t6 = await aha.regLeadTerm(svctype, svc00, 12)
            self.eq(t6['name'], svc01)

            # historical terms are retained in chronological order
            terms = aha._getLeadTerms(svctype)
            self.eq([t['name'] for t in terms], [svc00, svc00, svc01])
            self.eq([t['nexsoffs'] for t in terms], [10, 15, 20])

            # the APIs are exposed via telepath
            async with aha.getLocalProxy() as proxy:
                self.eq(svc01, (await proxy.getLeadTerm(svctype))['name'])
                p0 = await proxy.setLeadTerm(svctype, svc00, 30)
                self.eq(p0['name'], svc00)
                p1 = await proxy.regLeadTerm(svctype, svc00, 31, term=p0)
                self.eq(p1['name'], svc00)

            # removing the last service of a type pops the current term
            axoninfo = {
                'iden': 'a' * 32,
                'type': 'axon',
                'urlinfo': {'scheme': 'ssl', 'host': '127.0.0.1', 'port': 1234},
            }
            await aha.addAhaSvc('00.axon...', axoninfo)
            await aha.setLeadTerm('axon', '00.axon.synapse', 3)
            self.nn(await aha.getLeadTerm('axon'))

            self.true(await aha.delAhaSvc('00.axon...'))
            self.none(await aha.getLeadTerm('axon'))

            # a service which took the term but failed to boot before registering
            # leaves a term with no service entry
            tj0 = await aha.regLeadTerm('jsonstor', '00.jsonstor.synapse', 5)
            self.eq('00.jsonstor.synapse', tj0['name'])

            # removing an unregistered service the term does not name keeps it
            # and makes no nexus change
            nexsindx = await aha.getNexsIndx()
            self.false(await aha.delAhaSvc('01.jsonstor...'))
            self.eq(nexsindx, await aha.getNexsIndx())
            self.eq(tj0, await aha.getLeadTerm('jsonstor'))

            # removing the unregistered service the term names pops it
            self.true(await aha.delAhaSvc('00.jsonstor...'))
            self.none(await aha.getLeadTerm('jsonstor'))

            # so the next service of that type takes leadership
            tj1 = await aha.regLeadTerm('jsonstor', '01.jsonstor.synapse', 7)
            self.eq('01.jsonstor.synapse', tj1['name'])
            self.eq(7, tj1['nexsoffs'])

            # a term naming an unregistered service is kept while another service
            # of its type remains registered
            await aha.addAhaSvc('01.axon...', axoninfo)
            ta0 = await aha.regLeadTerm('axon', '00.axon.synapse', 9)
            self.eq('00.axon.synapse', ta0['name'])

            self.false(await aha.delAhaSvc('00.axon...'))
            self.eq(ta0, await aha.getLeadTerm('axon'))

    async def test_lib_aha_lead_term_schism_offset_order(self):

        # A lagging peer force-promoted at a lower service nexus offset creates a
        # term *after* one at a higher offset. The earlier high-offset leader
        # returning must still be detected as a schism even though the
        # superseding term sorts below it by service nexus offset. Regression:
        # history keyed by service nexus offset missed the sequentially-later,
        # lower-offset term and let the diverged former leader rejoin as a
        # mirror. The history is now keyed by AHA's monotonic nexus offset.
        async with self.getTestAha() as aha:

            svctype = 'cortex'
            svc00 = '00.cortex.synapse'
            svc01 = '01.cortex.synapse'

            # svc00 leads and advances to a high service nexus offset
            t0 = await aha.regLeadTerm(svctype, svc00, 200)
            self.eq(t0['name'], svc00)
            self.eq(t0['nexsoffs'], 200)

            # svc00 crashes and the lagging svc01 is force-promoted well behind
            # it, creating a superseding term at a lower service offset but a
            # later ( higher ) AHA nexus offset ( the term id ).
            t1 = await aha.setLeadTerm(svctype, svc01, 150)
            self.eq(t1['name'], svc01)
            self.eq(t1['nexsoffs'], 150)
            self.true(t1['id'] > t0['id'])

            # svc00 returns ( handing back its own t0 ) having led past the new
            # term boundary: schism
            with self.raises(s_exc.LeaderSchism):
                await aha.regLeadTerm(svctype, svc00, 200, term=t0)

            # a peer which only ever *followed* t0 ( never led it ) rejoins as a
            # mirror of the current leader without a false schism.
            tf = await aha.regLeadTerm(svctype, '02.cortex.synapse', 175, term=t0)
            self.eq(tf['name'], svc01)
            self.eq(tf['iden'], t1['iden'])

            # history is retained in creation ( AHA nexus offset ) order, not
            # service nexus offset order
            self.eq([t['nexsoffs'] for t in aha._getLeadTerms(svctype)], [200, 150])

    async def test_lib_aha_provision_mcast(self):

        port = self._freeUdpPort()
        group = '239.192.10.1'
        secret = 'test-provision-secret'

        with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port), \
             mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
             mock.patch.dict(os.environ, {'SYN_PROVISION_SECRET': secret}):

            async with self.getTestAha() as aha:

                # the multicast discovery listener is running
                self.nn(aha.provmcast)

                # each instance provisions as NNN.<type>; the first to register a
                # leadership term becomes the leader and the rest follow it.
                self.eq('000.newtype', await aha._getProvMcastName('newtype'))
                self.eq('001.newtype', await aha._getProvMcastName('newtype'))

                with self.getTestDir() as dirn:

                    async with await s_test.TestCell00.anit(dirn, conf=self.getCellConf()) as svc:

                        await aha._waitAhaSvcOnline('000.testcell00...', timeout=10)

                        # the service discovered AHA, provisioned as the 000 leader, and registered
                        self.true(os.path.isfile(os.path.join(dirn, 'prov.done')))
                        self.eq('synapse', svc.conf.get('aha:network'))

                        svcentry = await aha.getAhaSvcByType('testcell00')
                        self.eq('000.testcell00.synapse', svcentry.get('name'))

                        # a dead first aha:servers url does not stop first boot from
                        # finding the leader, for followers or not
                        ahaurls = svc.conf.get('aha:servers')
                        svc.conf['aha:servers'] = ('ssl://127.0.0.1:1/', *ahaurls)

                        async with s_telepath.loadTeleCell(dirn):

                            self.eq('aha://testcell00...', await svc._getBootParentUrl())

                            with mock.patch.dict(os.environ, {'SYN_PROVISION_FOLLOWER': '1'}), \
                                 mock.patch.object(s_cell, 'PROV_FOLLOWER_WAIT_INTERVAL', 0.0):
                                self.eq('aha://testcell00...', await svc._getBootParentUrl())

                        svc.conf['aha:servers'] = ahaurls

                        # a discovery request for the existing type mints the next peer URL
                        key = s_provision.deriveKey(secret)
                        async with await s_provision.ProvCast.anit(key, port, group=group) as cli:

                            cli.send({'type': 'service', 'data': {'type': 'testcell00'}})

                            item = await cli.recv(timeout=10)
                            self.nn(item)
                            self.true(item[0]['data'][0])
                            self.isin('ssl://', item[0]['data'][1].get('url'))

                        # the leader consumed index 0 and the mirror request index 1
                        self.eq(2, await aha.getSvcTypeIndex('testcell00'))

    async def test_lib_aha_provision_mcast_errors(self):

        port = self._freeUdpPort()
        group = '239.192.10.2'
        secret = 'test-provision-secret'

        with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port), \
             mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
             mock.patch.dict(os.environ, {'SYN_PROVISION_SECRET': secret}):

            async with self.getTestAha() as aha:

                self.nn(aha.provmcast)

                key = s_provision.deriveKey(secret)

                async with await s_provision.ProvCast.anit(key, port, group=group) as cli:

                    # a valid request whose provisioning fails ( hostname too long )
                    # gets an error response
                    cli.send({'type': 'service', 'data': {'type': 'x' * 70}})

                    item = await cli.recv(timeout=10)
                    self.nn(item)
                    self.false(item[0]['data'][0])
                    self.eq('BadArg', item[0]['data'][1][0])

                    # a schema-invalid request ( missing service type ) is silently ignored
                    cli.send({'type': 'service', 'data': {}})
                    self.none(await cli.recv(timeout=1))

                # a request encrypted with the wrong secret is dropped by AHA
                async with await s_provision.ProvCast.anit(s_provision.deriveKey('nope'), port, group=group) as bad:
                    bad.send({'type': 'service', 'data': {'type': 'cortex'}})
                    self.none(await bad.recv(timeout=1))

    async def test_lib_aha_provision_mcast_clone(self):

        port = self._freeUdpPort()
        group = '239.192.10.3'
        secret = 'test-provision-secret'

        with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port), \
             mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
             mock.patch.dict(os.environ, {'SYN_PROVISION_SECRET': secret}):

            async with self.getTestAha() as aha:

                self.nn(aha.provmcast)

                key = s_provision.deriveKey(secret)
                async with await s_provision.ProvCast.anit(key, port, group=group) as cli:

                    # an 'aha' discovery request enrolls the sender as an AHA clone
                    cli.send({'type': 'aha', 'data': {'host': 'aha01.synapse'}})

                    item = await cli.recv(timeout=10)
                    self.nn(item)
                    self.true(item[0]['data'][0])
                    url = item[0]['data'][1].get('url')
                    self.isin('ssl://', url)

                    # the enrolled clone carries an explicit parent to the leader AHA
                    iden = s_telepath.chopurl(url).get('path').strip('/')
                    clone = await aha.getAhaClone(iden)
                    self.eq('aha01.synapse', clone.get('host'))
                    self.eq(aha.getMyUrl(), clone.get('conf').get('parent'))

    async def test_lib_aha_provision_mcast_unicast_follower(self):

        zoinks = 'zoinks.aha.loop.vertex.link'
        secret = 'test-provision-secret'
        group = '239.192.10.4'

        # both discovery listeners bind the wildcard address, so give the two AHA
        # instances separate ports. A unicast datagram to a port they shared would
        # be delivered to only one of them, and which one is the kernel's choice.
        port0 = self._freeUdpPort()
        port1 = self._freeUdpPort()

        with self.getTestDir() as dirn:

            dir0 = s_common.gendir(dirn, 'aha0')
            dir1 = s_common.gendir(dirn, 'aha1')

            with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port0), \
                 mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
                 mock.patch.dict(os.environ, {'SYN_PROVISION_SECRET': secret}):

                async with self.getTestAha(dirn=dir0) as aha0:

                    async with aha0.getLocalProxy() as proxy0:
                        purl = await proxy0.addAhaClone(zoinks, port=0)

                    # see test_lib_aha_clone for why the clone is given its real
                    # dns:name here.
                    conf1 = {'clone': purl, 'dns:name': zoinks}

                    with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port1):

                        async with self.getTestAha(conf=conf1, dirn=dir1) as aha1:

                            await aha1.sync()

                            async with aha1.getLocalProxy() as proxy1:
                                await proxy1.promote()

                            # aha0 is now a follower and aha1 is the leader.
                            self.false(aha0.isactive)
                            self.true(aha1.isactive)

                            key = s_provision.deriveKey(secret)

                            async with await s_provision.ProvCast.anit(key, port0, group=group) as cli:

                                # a request addressed directly to the demoted aha0 is
                                # serviced, with the mint forwarded to the leader aha1.
                                cli.send({'type': 'service', 'data': {'type': 'testcell00'}},
                                         ('127.0.0.1', port0))

                                item = await cli.recv(timeout=10)
                                self.nn(item)
                                self.true(item[0]['data'][0])

                                url = item[0]['data'][1].get('url')

                            # the URL names the leader, not the follower which
                            # answered, so it is redeemed against aha1's ProvDmon.
                            urlinfo = s_telepath.chopurl(url)
                            self.eq(zoinks, urlinfo.get('host'))
                            self.eq(aha1.provaddr[1], urlinfo.get('port'))
                            self.ne(aha0.conf.req('dns:name'), urlinfo.get('host'))

                            # and the provisioning entry it names is real
                            iden = urlinfo.get('path').strip('/')
                            self.nn(await aha1.getAhaSvcProv(iden))

                            # only the one request consumed a name
                            self.eq(1, aha1._getSvcTypeIndex('testcell00'))

    async def test_lib_aha_provision_mcast_unicast_follower_clone(self):

        zoinks = 'zoinks.aha.loop.vertex.link'
        secret = 'test-provision-secret'
        group = '239.192.10.7'

        # separate ports so a unicast datagram reaches a known instance; see
        # test_lib_aha_provision_mcast_unicast_follower.
        port0 = self._freeUdpPort()
        port1 = self._freeUdpPort()

        with self.getTestDir() as dirn:

            dir0 = s_common.gendir(dirn, 'aha0')
            dir1 = s_common.gendir(dirn, 'aha1')

            with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port0), \
                 mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
                 mock.patch.dict(os.environ, {'SYN_PROVISION_SECRET': secret}):

                async with self.getTestAha(dirn=dir0) as aha0:

                    async with aha0.getLocalProxy() as proxy0:
                        purl = await proxy0.addAhaClone(zoinks, port=0)

                    conf1 = {'clone': purl, 'dns:name': zoinks}

                    with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port1):

                        async with self.getTestAha(conf=conf1, dirn=dir1) as aha1:

                            await aha1.sync()

                            async with aha1.getLocalProxy() as proxy1:
                                await proxy1.promote()

                            # aha0 is now a follower and aha1 is the leader.
                            self.false(aha0.isactive)
                            self.true(aha1.isactive)

                            key = s_provision.deriveKey(secret)

                            async with await s_provision.ProvCast.anit(key, port0, group=group) as cli:

                                # a clone enrollment addressed directly to the demoted
                                # aha0 is serviced, forwarded to the leader aha1.
                                cli.send({'type': 'aha', 'data': {'host': 'aha02.synapse'}},
                                         ('127.0.0.1', port0))

                                item = await cli.recv(timeout=10)
                                self.nn(item)
                                self.true(item[0]['data'][0])
                                url = item[0]['data'][1].get('url')

                            # the URL names the leader, not the follower which answered
                            urlinfo = s_telepath.chopurl(url)
                            self.eq(zoinks, urlinfo.get('host'))
                            self.eq(aha1.provaddr[1], urlinfo.get('port'))
                            self.ne(aha0.conf.req('dns:name'), urlinfo.get('host'))

                            # the enrolled clone parents off the leader, not the
                            # follower which received the request.
                            iden = urlinfo.get('path').strip('/')
                            clone = await aha1.getAhaClone(iden)
                            self.eq('aha02.synapse', clone.get('host'))
                            self.eq(aha1.getMyUrl(), clone.get('conf').get('parent'))
                            self.ne(aha0.getMyUrl(), clone.get('conf').get('parent'))

    async def test_lib_aha_provision_mcast_membership(self):

        # membership follows leadership: the leader has joined the discovery group
        # and a follower has dropped it. In shared network namespaces ( the test
        # environment ) the kernel still delivers group traffic to a non-member
        # socket on the same port, so the emergent "only the leader answers a group
        # request" behaviour is validated on a real cluster; this asserts the
        # mechanism that produces it.
        zoinks = 'zoinks.aha.loop.vertex.link'
        secret = 'test-provision-secret'
        group = '239.192.10.5'

        port = self._freeUdpPort()

        with self.getTestDir() as dirn:

            dir0 = s_common.gendir(dirn, 'aha0')
            dir1 = s_common.gendir(dirn, 'aha1')

            with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port), \
                 mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
                 mock.patch.dict(os.environ, {'SYN_PROVISION_SECRET': secret}):

                async with self.getTestAha(dirn=dir0) as aha0:

                    # a lone leader has joined the group.
                    self.true(aha0.isactive)
                    self.true(aha0.provmcast.joined)

                    async with aha0.getLocalProxy() as proxy0:
                        purl = await proxy0.addAhaClone(zoinks, port=0)

                    conf1 = {'clone': purl, 'dns:name': zoinks}

                    async with self.getTestAha(conf=conf1, dirn=dir1) as aha1:

                        await aha1.sync()

                        # the clone boots as a follower and has not joined.
                        self.false(aha1.isactive)
                        self.false(aha1.provmcast.joined)

                        async with aha1.getLocalProxy() as proxy1:
                            await proxy1.promote()

                        # promotion flips membership: aha1 joins, aha0 drops.
                        self.true(aha1.isactive)
                        self.true(aha1.provmcast.joined)
                        self.false(aha0.isactive)
                        self.false(aha0.provmcast.joined)

    async def test_aha_boot_clone_mcast(self):

        port = self._freeUdpPort()
        group = '239.192.11.2'
        secret = 'test-provision-secret'
        key = s_provision.deriveKey(secret)

        secretenv = {'SYN_PROVISION_SECRET': secret}
        followerenv = {'SYN_PROVISION_SECRET': secret, 'SYN_PROVISION_FOLLOWER': '1'}
        notfollowerenv = {'SYN_PROVISION_SECRET': secret, 'SYN_PROVISION_FOLLOWER': '0'}

        with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port), \
             mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
             mock.patch.object(s_provision, 'MCAST_ATTEMPTS', 1):

            # the leader AHA is created without the discovery listener ( no secret
            # env at boot ) so only our fake responder is on the group.
            async with self.getTestAha() as aha:

                self.none(aha.provmcast)

                # a clone conf short circuits discovery
                aha.conf['clone'] = 'ssl://leader/deadb33f'
                with mock.patch.dict(os.environ, followerenv):
                    await aha._bootCloneMcast()
                self.eq('ssl://leader/deadb33f', aha.conf.get('clone'))
                aha.conf.pop('clone', None)

                # a non-inaugural boot ( cell.guid present ) skips discovery
                with mock.patch.dict(os.environ, followerenv):
                    await aha._bootCloneMcast()
                self.none(aha.conf.get('clone'))

                # remove cell.guid so the method treats this as an inaugural boot
                os.unlink(s_common.genpath(aha.dirn, 'cell.guid'))

                # without SYN_PROVISION_FOLLOWER no discovery is attempted
                with mock.patch.dict(os.environ, secretenv):
                    await aha._bootCloneMcast()
                self.none(aha.conf.get('clone'))

                # SYN_PROVISION_FOLLOWER=0 is envbool-false -> no discovery either
                with mock.patch.dict(os.environ, notfollowerenv):
                    await aha._bootCloneMcast()
                self.none(aha.conf.get('clone'))

                # follower env but no dns:name -> fatal
                aha.conf.pop('dns:name', None)
                with mock.patch.dict(os.environ, followerenv):
                    with self.raises(s_exc.FatalErr):
                        await aha._bootCloneMcast()

                aha.conf['dns:name'] = 'aha01.synapse'

                # a fake leader AHA replies with a clone provisioning url
                async with await s_provision.ProvCast.anit(key, port, group=group, listen=True) as srv:
                    # fake leader: join the group so it receives the discovery request.
                    srv.joinGroup()

                    requests = []

                    async def serve():
                        while not srv.isfini:
                            mesg, addr = await srv.recv()
                            requests.append(mesg)
                            srv.send({'type': 'retn', 'data': (True, {'url': 'ssl://leader/deadb33f'})}, addr)

                    srv.schedCoro(serve())

                    with mock.patch.dict(os.environ, followerenv):
                        await aha._bootCloneMcast()

                    self.eq('ssl://leader/deadb33f', aha.conf.get('clone'))
                    self.gt(len(requests), 0)
                    self.eq('aha', requests[-1].get('type'))
                    self.eq('aha01.synapse', requests[-1]['data'].get('host'))

                aha.conf.pop('clone', None)

                # follower env + dns:name set: discovery is retried until the leader
                # AHA responds, logging a warning while it remains unresolved
                async with await s_provision.ProvCast.anit(key, port, group=group, listen=True) as srv:
                    # fake leader: join the group so it receives the discovery request.
                    srv.joinGroup()

                    reqs = []

                    async def servelate():
                        while not srv.isfini:
                            mesg, addr = await srv.recv()
                            reqs.append(mesg)

                            # ignore the first request to force at least one retry
                            if len(reqs) < 2:
                                continue

                            srv.send({'type': 'retn', 'data': (True, {'url': 'ssl://leader/l8'})}, addr)

                    srv.schedCoro(servelate())

                    with mock.patch.object(s_provision, 'MCAST_TIMEOUT', 0.2), \
                         mock.patch.object(s_cell, 'PROV_FOLLOWER_WARN_TIMEOUT', 0.0):
                        with self.getLoggerStream('synapse.lib.cell') as stream:
                            with mock.patch.dict(os.environ, followerenv):
                                await aha._bootCloneMcast()
                            await stream.expect('waiting for the leader AHA')

                    self.eq('ssl://leader/l8', aha.conf.get('clone'))
                    self.ge(len(reqs), 2)

    async def test_lib_aha_provision(self):

        with self.getTestDir() as dirn:

            conf = {'dns:name': 'aha.loop.vertex.link'}
            async with self.getTestAha(dirn=dirn, conf=conf) as aha:
                await aha.enter_context(self.withSetLoggingMock())

                outp = self.getTestOutp()
                await s_tools_provision_service.main(('--url', aha.getLocalUrl(), 'foobar'), outp=outp)
                self.isin('one-time use URL: ', str(outp))

                provurl = str(outp).split(':', 1)[1].strip()

                async with await s_telepath.openurl(provurl) as prov:
                    provinfo = await prov.getProvInfo()
                    self.isinstance(provinfo, dict)
                    conf = provinfo.get('conf')
                    # Default https port is not set; dmon is port 0
                    self.notin('https:port', conf)
                    dmon_listen = conf.get('dmon:listen')
                    parts = s_telepath.chopurl(dmon_listen)
                    self.eq(parts.get('port'), 0)
                    self.nn(await prov.getCaCert())

                with self.raises(s_exc.NoSuchName):
                    await s_telepath.openurl(provurl)

                async with aha.getLocalProxy() as proxy:
                    onebork = await proxy.addAhaSvcProv('bork')
                    await proxy.delAhaSvcProv(onebork)

                    onenewp = await proxy.addAhaSvcProv('newp')
                    async with await s_telepath.openurl(onenewp) as provproxy:

                        byts = aha.certdir.genHostCsr('lalala')
                        with self.raises(s_exc.BadArg):
                            await provproxy.signHostCsr(byts)

                        byts = aha.certdir.genUserCsr('lalala')
                        with self.raises(s_exc.BadArg):
                            await provproxy.signUserCsr(byts)

                    onebork = await proxy.addAhaUserEnroll('bork00')
                    await proxy.delAhaUserEnroll(onebork)

                    onebork = await proxy.addAhaUserEnroll('bork01')
                    async with await s_telepath.openurl(onebork) as provproxy:

                        byts = aha.certdir.genUserCsr('zipzop')
                        with self.raises(s_exc.BadArg):
                            await provproxy.signUserCsr(byts)

                onetime = await aha.addAhaSvcProv('00.axon')

                axonpath = s_common.gendir(dirn, 'axon')
                axonconf = {
                    'aha:provision': onetime,
                }
                s_common.yamlsave(axonconf, axonpath, 'cell.yaml')

                argv = (axonpath, '--auth-passwd', 'rootbeer', '--https', '0')
                async with await s_axon.Axon.initFromArgv(argv) as axon:

                    # opts were copied through successfully
                    self.true(await axon.auth.rootuser.tryPasswd('rootbeer'))

                    # test that nobody set aha:admin
                    self.none(await axon.auth.getUserByName('root@loop.vertex.link'))
                    self.none(await axon.auth.getUserByName('axon@loop.vertex.link'))

                    self.true(os.path.isfile(s_common.genpath(axon.dirn, 'prov.done')))
                    self.true(os.path.isfile(s_common.genpath(axon.dirn, 'certs', 'cas', 'synapse.crt')))
                    self.true(os.path.isfile(s_common.genpath(axon.dirn, 'certs', 'hosts', '00.axon.synapse.crt')))
                    self.true(os.path.isfile(s_common.genpath(axon.dirn, 'certs', 'hosts', '00.axon.synapse.key')))
                    self.true(os.path.isfile(s_common.genpath(axon.dirn, 'certs', 'users', 'root@synapse.crt')))
                    self.true(os.path.isfile(s_common.genpath(axon.dirn, 'certs', 'users', 'root@synapse.key')))

                    yamlconf = s_common.yamlload(axon.dirn, 'cell.yaml')
                    self.eq('00.axon', yamlconf.get('aha:name'))
                    self.eq('synapse', yamlconf.get('aha:network'))
                    self.none(yamlconf.get('aha:admin'))

                    self.eq(await aha.getAhaUrls(), yamlconf.get('aha:servers'))
                    self.eq('ssl://0.0.0.0:0?hostname=00.axon.synapse&ca=synapse', yamlconf.get('dmon:listen'))

                    unfo = await axon.addUser('visi')

                    outp = self.getTestOutp()
                    await s_tools_provision_user.main(('--url', aha.getLocalUrl(), 'visi'), outp=outp)
                    self.isin('one-time use URL:', str(outp))

                    provurl = str(outp).split(':', 1)[1].strip()
                    with self.getTestSynDir() as syndir:

                        capath = s_common.genpath(syndir, 'certs', 'cas', 'synapse.crt')
                        crtpath = s_common.genpath(syndir, 'certs', 'users', 'visi@synapse.crt')
                        keypath = s_common.genpath(syndir, 'certs', 'users', 'visi@synapse.key')

                        for path in (capath, crtpath, keypath):
                            s_common.genfile(path)

                        outp = self.getTestOutp()
                        await s_tools_enroll.main((provurl,), outp=outp)

                        for path in (capath, crtpath, keypath):
                            self.gt(os.path.getsize(path), 0)

                        teleyaml = s_common.yamlload(syndir, 'telepath.yaml')
                        self.eq(teleyaml.get('version'), 1)
                        self.sorteq(teleyaml.get('aha:servers'), await aha.getAhaUrls(user='visi'))

                        certdir = s_telepath.s_certdir.CertDir(os.path.join(syndir, 'certs'))
                        async with await s_telepath.openurl('aha://visi@axon...', certdir=certdir) as prox:
                            self.eq(axon.iden, await prox.getCellIden())

                        # Lock the user
                        await axon.setUserLocked(unfo.get('iden'), True)

                        with self.raises(s_exc.AuthDeny) as cm:
                            async with await s_telepath.openurl('aha://visi@axon...', certdir=certdir) as prox:
                                self.eq(axon.iden, await prox.getCellIden())
                        self.isin('locked', cm.exception.get('mesg'))

                    outp = self.getTestOutp()
                    await s_tools_provision_user.main(('--url', aha.getLocalUrl(), 'visi'), outp=outp)
                    self.isin('Need --again', str(outp))

                    outp = self.getTestOutp()
                    await s_tools_provision_user.main(('--url', aha.getLocalUrl(), '--again', 'visi'), outp=outp)
                    self.isin('one-time use URL:', str(outp))

                onetime = await aha.addAhaSvcProv('00.axon')
                axonconf = {
                    'https:port': None,
                    'aha:provision': onetime,
                }
                s_common.yamlsave(axonconf, axonpath, 'cell.yaml')

                # Populate data in the overrides file that will be removed from the
                # provisioning data
                overconf = {
                    'dmon:listen': 'tcp://0.0.0.0:0',  # This is removed
                }
                s_common.yamlsave(overconf, axonpath, 'cell.mods.yaml')

                # force a re-provision... (because the providen is different)
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    async with await s_axon.Axon.initFromArgv((axonpath,)) as axon:
                        await stream.expect('Provisioning axon from AHA service', timeout=6)
                        self.ne(axon.conf.get('dmon:listen'), 'tcp://0.0.0.0:0')

                overconf2 = s_common.yamlload(axonpath, 'cell.mods.yaml')
                self.eq(overconf2, {})

                # tests startup logic that recognizes it's already done
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    async with await s_axon.Axon.initFromArgv((axonpath,)) as axon:
                        pass
                    self.notin('Provisioning axon from AHA service', stream.getvalue())

                async with await s_axon.Axon.initFromArgv((axonpath,)) as axon:
                    # testing second run...
                    pass

                # With one axon up, we can provision a mirror of him.
                axn2path = s_common.genpath(dirn, 'axon2')

                argv = ['--url', aha.getLocalUrl(), '01.axon', '--only-url']
                outp = self.getTestOutp()
                retn = await s_tools_provision_service.main(argv, outp=outp)
                self.eq(0, retn)
                provurl = str(outp).strip()
                self.notin('one-time use URL: ', provurl)
                self.isin('ssl://', provurl)
                urlinfo = s_telepath.chopurl(provurl)
                providen = urlinfo.get('path').strip('/')

                async with await s_axon.Axon.initFromArgv((axonpath,)) as axon:
                    with s_common.genfile(axonpath, 'prov.done') as fd:
                        axonproviden = fd.read().decode().strip()
                    self.ne(axonproviden, providen)

                    # Punch the provisioning URL in like a environment variable
                    with self.setTstEnvars(SYN_AXON_AHA_PROVISION=provurl):

                        async with await s_axon.Axon.initFromArgv((axn2path,)) as axon2:
                            await axon2.sync()
                            self.true(axon.isactive)
                            self.false(axon2.isactive)

                            with s_common.genfile(axn2path, 'prov.done') as fd:
                                axon2providen = fd.read().decode().strip()
                            self.eq(providen, axon2providen)

                        # Turn the mirror back on with the provisioning url in the config
                        async with await s_axon.Axon.initFromArgv((axn2path,)) as axon2:
                            await axon2.sync()
                            self.true(axon.isactive)
                            self.false(axon2.isactive)

                # Provision a mirror using aha:provision in the mirror cell.yaml as well.
                # This is similar to the previous test block.
                axn3path = s_common.genpath(dirn, 'axon3')

                argv = ['--url', aha.getLocalUrl(), '02.axon']
                outp = self.getTestOutp()
                await s_tools_provision_service.main(argv, outp=outp)
                self.isin('one-time use URL: ', str(outp))
                provurl = str(outp).split(':', 1)[1].strip()
                urlinfo = s_telepath.chopurl(provurl)
                providen = urlinfo.get('path').strip('/')

                async with await s_axon.Axon.initFromArgv((axonpath,)) as axon:

                    with s_common.genfile(axonpath, 'prov.done') as fd:
                        axonproviden = fd.read().decode().strip()
                    self.ne(axonproviden, providen)

                    axon2conf = {
                        'aha:provision': provurl,
                    }
                    s_common.yamlsave(axon2conf, axn3path, 'cell.yaml')
                    async with await s_axon.Axon.initFromArgv((axn3path,)) as axon03:
                        await axon03.sync()
                        self.true(axon.isactive)
                        self.false(axon03.isactive)

                        with s_common.genfile(axn3path, 'prov.done') as fd:
                            axon3providen = fd.read().decode().strip()
                        self.eq(providen, axon3providen)

                    # Ensure that the aha:provision value was popped from the cell.yaml file,
                    # since that would have mismatched what was used to provision the mirror.
                    copied_conf = s_common.yamlload(axn3path, 'cell.yaml')
                    self.notin('aha:provision', copied_conf)

                    # Turn the mirror back on with the provisioning url removed from the config
                    async with await s_axon.Axon.initFromArgv((axn3path,)) as axon3:
                        await axon3.sync()
                        self.true(axon.isactive)
                        self.false(axon3.isactive)

                        retn, outp = await self.execToolMain(s_a_list.main, ['--url', aha.getLocalUrl()])
                        self.eq(retn, 0)
                        outp.expect('Service Leader', whitespace=False)
                        outp.expect('00.axon.synapse  True', whitespace=False)
                        outp.expect('01.axon.synapse  False', whitespace=False)
                        outp.expect('02.axon.synapse  False', whitespace=False)

                # Ensure we can provision a service on a given listening ports
                outp.clear()
                args = ('--url', aha.getLocalUrl(), 'bazfaz', '--dmon-port', '123456')
                ret = await s_tools_provision_service.main(args, outp=outp)
                self.eq(1, ret)
                outp.expect('ERROR: Invalid dmon port: 123456')

                outp.clear()
                args = ('--url', aha.getLocalUrl(), 'bazfaz', '--https-port', '123456')
                ret = await s_tools_provision_service.main(args, outp=outp)
                outp.expect('ERROR: Invalid HTTPS port: 123456')
                self.eq(1, ret)

                outp = self.getTestOutp()
                argv = ('--url', aha.getLocalUrl(), 'bazfaz', '--dmon-port', '1234', '--https-port', '443')
                await s_tools_provision_service.main(argv, outp=outp)
                self.isin('one-time use URL: ', str(outp))
                provurl = str(outp).split(':', 1)[1].strip()
                async with await s_telepath.openurl(provurl) as proxy:
                    provconf = await proxy.getProvInfo()
                    conf = provconf.get('conf')
                    dmon_listen = conf.get('dmon:listen')
                    parts = s_telepath.chopurl(dmon_listen)
                    self.eq(parts.get('port'), 1234)
                    https_port = conf.get('https:port')
                    self.eq(https_port, 443)

                # We can generate urls and then drop them en-mass. They will not usable.
                provurls = []
                enrlursl = []
                clonurls = []
                async with aha.getLocalProxy() as proxy:
                    provurls.append(await proxy.addAhaSvcProv('00.cell'))
                    provurls.append(await proxy.addAhaSvcProv('01.cell'))
                    enrlursl.append(await proxy.addAhaUserEnroll('bob'))
                    enrlursl.append(await proxy.addAhaUserEnroll('alice'))
                    clonurls.append(await proxy.addAhaClone('hehe.haha.com'))
                    clonurls.append(await proxy.addAhaClone('wow.haha.com', port='12345'))

                    await proxy.clearAhaSvcProvs()
                    await proxy.clearAhaUserEnrolls()
                    await proxy.clearAhaClones()

                for url in provurls:
                    with self.raises(s_exc.NoSuchName) as cm:
                        async with await s_telepath.openurl(url) as client:
                            self.fail(f'Connected to an expired provisioning URL {url}')  # pragma: no cover
                for url in enrlursl:
                    with self.raises(s_exc.NoSuchName) as cm:
                        async with await s_telepath.openurl(url) as prox:
                            self.fail(f'Connected to an expired enrollment URL {url}')  # pragma: no cover
                for url in clonurls:
                    with self.raises(s_exc.NoSuchName) as cm:
                        async with await s_telepath.openurl(url) as prox:
                            self.fail(f'Connected to an expired clone URL {url}')  # pragma: no cover

                # every URL is stamped with an expiration of the default provision:ttl
                self.eq(86400, aha.conf.get('provision:ttl'))

                tick = s_common.now()
                async with aha.getLocalProxy() as proxy:
                    provurl = await proxy.addAhaSvcProv('00.ttl')
                    enrlurl = await proxy.addAhaUserEnroll('ttluser')
                    clonurl = await proxy.addAhaClone('ttl.haha.com')
                tock = s_common.now()

                provinfo = await aha.getAhaSvcProv(s_telepath.chopurl(provurl)['path'].strip('/'))
                userinfo = await aha.getAhaUserEnroll(s_telepath.chopurl(enrlurl)['path'].strip('/'))
                clone = await aha.getAhaClone(s_telepath.chopurl(clonurl)['path'].strip('/'))
                for info in (provinfo, userinfo, clone):
                    self.ge(info['expires'], tick + 86400 * s_const.second)
                    self.le(info['expires'], tock + 86400 * s_const.second)

    async def test_lib_aha_provision_ttl(self):

        def getIden(url):
            return s_telepath.chopurl(url)['path'].strip('/')

        for valu in (0, -1):
            with self.raises(s_exc.BadConfValu):
                async with self.getTestAha(conf={'provision:ttl': valu}):
                    pass

        async with self.getTestAha(conf={'provision:ttl': 1}) as aha:

            # keep the leader from retiring these so the listener sees them expired
            wake = mock.patch.object(aha, '_wakeProvExpire')
            wake.start()

            tick = s_common.now()
            async with aha.getLocalProxy() as proxy:
                provurl = await proxy.addAhaSvcProv('00.cell')
                enrlurl = await proxy.addAhaUserEnroll('bob')
                clonurl = await proxy.addAhaClone('hehe.haha.com')
            tock = s_common.now()

            provinfo = await aha.getAhaSvcProv(getIden(provurl))
            userinfo = await aha.getAhaUserEnroll(getIden(enrlurl))
            clone = await aha.getAhaClone(getIden(clonurl))
            for info in (provinfo, userinfo, clone):
                self.ge(info['expires'], tick + s_const.second)
                self.le(info['expires'], tock + s_const.second)

            # a later provision:ttl change does not alter existing URLs
            aha.conf['provision:ttl'] = 86400
            liveurl = await aha.addAhaSvcProv('01.cell')
            self.ge((await aha.getAhaSvcProv(getIden(liveurl)))['expires'], tock + 86400 * s_const.second)

            await asyncio.sleep((max(provinfo['expires'], userinfo['expires'], clone['expires']) - s_common.now()) / s_const.second + 0.1)

            # nothing woke the leader, so expired URLs remain until used
            self.none(aha.provnext)
            self.nn(await aha.getAhaSvcProv(getIden(provurl)))
            self.nn(await aha.getAhaUserEnroll(getIden(enrlurl)))
            self.nn(await aha.getAhaClone(getIden(clonurl)))

            for url in (provurl, enrlurl, clonurl):
                with self.raises(s_exc.NoSuchName) as cm:
                    async with await s_telepath.openurl(url):
                        self.fail(f'Connected to an expired URL {url}')  # pragma: no cover
                self.isin('expiration of a provisioning URL', cm.exception.get('mesg'))

            self.none(await aha.getAhaSvcProv(getIden(provurl)))
            self.none(await aha.getAhaUserEnroll(getIden(enrlurl)))
            self.none(await aha.getAhaClone(getIden(clonurl)))

            wake.stop()

            # an unexpired clone URL remains usable until a backup stream completes
            async with aha.getLocalProxy() as proxy:
                clonurl = await proxy.addAhaClone('wow.haha.com')

            cloniden = getIden(clonurl)

            for _ in range(2):
                async with await s_telepath.openurl(clonurl) as prox:
                    self.eq('wow.haha.com', (await prox.getCloneDef())['host'])

            # an interrupted backup stream leaves the clone URL usable
            async def cutStream(self):
                yield ('init', {})
                raise s_exc.LinkShutDown(mesg='newp')

            with mock.patch.object(s_cell.CellApi, 'initBackupStream', cutStream):
                async with await s_telepath.openurl(clonurl) as prox:
                    with self.raises(s_exc.LinkShutDown):
                        await s_test.alist(prox.initBackupStream())

            self.nn(await aha.getAhaClone(cloniden))

            # as does a backup stream which ends in an error
            async def errStream(self):
                yield ('init', {})
                yield ('err', {'errmsg': 'newp'})

            with mock.patch.object(s_cell.CellApi, 'initBackupStream', errStream):
                async with await s_telepath.openurl(clonurl) as prox:
                    mesgs = await s_test.alist(prox.initBackupStream())

            self.eq(('init', 'err'), tuple(m[0] for m in mesgs))
            self.nn(await aha.getAhaClone(cloniden))

            # a completed backup stream deletes the clone URL
            with self.getLoggerStream('synapse.lib.aha') as stream:

                async with await s_telepath.openurl(clonurl) as prox:
                    mesgs = await s_test.alist(prox.initBackupStream())

                self.eq('init', mesgs[0][0])
                self.eq('fini', mesgs[-1][0])
                await stream.expect(f'Deleted used AHA clone enrollment iden={cloniden}')

            self.none(await aha.getAhaClone(cloniden))

            with self.raises(s_exc.NoSuchName):
                async with await s_telepath.openurl(clonurl):
                    self.fail('Connected to a used clone URL')  # pragma: no cover

            async with await s_telepath.openurl(liveurl) as prox:
                self.eq('01.cell', (await prox.getProvInfo())['conf']['aha:name'])

    async def test_lib_aha_provision_ttl_waiter(self):

        def getIden(url):
            return s_telepath.chopurl(url)['path'].strip('/')

        def expiresIn(msec):
            return lambda: s_common.now() + msec * 1000

        zoinks = 'zoinks.aha.loop.vertex.link'

        with self.getTestDir() as dirn:

            dir0 = s_common.gendir(dirn, 'aha0')
            dir1 = s_common.gendir(dirn, 'aha1')

            async with self.getTestAha(dirn=dir0) as aha0:

                # nothing is awaited without entries
                self.none(aha0.provnext)
                self.false(aha0.provwake.is_set())

                purl = await aha0.addAhaClone(zoinks, port=0)
                cloninfo = await aha0.getAhaClone(getIden(purl))
                self.eq(cloninfo['expires'], aha0.provnext)

                conf1 = {'clone': purl, 'dns:name': zoinks}
                async with self.getTestAha(conf=conf1, dirn=dir1) as aha1:

                    # the waiter only runs on the leader
                    self.false(aha1.isactive)

                    live = (
                        getIden(await aha0.addAhaClone('live0.haha.com')),
                        getIden(await aha0.addAhaSvcProv('00.live')),
                        getIden(await aha0.addAhaUserEnroll('livuser')),
                        getIden(await aha0.addAhaClone('live.haha.com')),
                    )

                    # later expirations do not change the awaited one
                    self.eq(cloninfo['expires'], aha0.provnext)

                    with self.getLoggerStream('synapse.lib.aha') as stream:

                        # each earlier expiration wakes the waiter
                        with mock.patch.object(aha0, '_getProvExpires', expiresIn(2000)):
                            provurl = await aha0.addAhaSvcProv('00.dead')

                        provinfo = await aha0.getAhaSvcProv(getIden(provurl))
                        self.eq(provinfo['expires'], aha0.provnext)

                        with mock.patch.object(aha0, '_getProvExpires', expiresIn(1200)):
                            clonurl = await aha0.addAhaClone('dead.haha.com')

                        cloninfo = await aha0.getAhaClone(getIden(clonurl))
                        self.eq(cloninfo['expires'], aha0.provnext)

                        with mock.patch.object(aha0, '_getProvExpires', expiresIn(400)):
                            enrlurl = await aha0.addAhaUserEnroll('deaduser')

                        userinfo = await aha0.getAhaUserEnroll(getIden(enrlurl))
                        self.eq(userinfo['expires'], aha0.provnext)

                        dead = (getIden(provurl), getIden(enrlurl), getIden(clonurl))

                        # entries are retired in expiration order, each scheduling the next
                        await stream.expect(f'Deleted expired user enrollment iden={dead[1]}')
                        self.ge(s_common.now(), userinfo['expires'])
                        self.eq(cloninfo['expires'], aha0.provnext)
                        self.nn(await aha0.getAhaClone(dead[2]))

                        await stream.expect(f'Deleted expired AHA clone enrollment iden={dead[2]}')
                        self.ge(s_common.now(), cloninfo['expires'])
                        self.eq(provinfo['expires'], aha0.provnext)
                        self.nn(await aha0.getAhaSvcProv(dead[0]))

                        await stream.expect(f'Deleted expired service provisioning iden={dead[0]}')
                        self.ge(s_common.now(), provinfo['expires'])

                    self.eq((await aha0.getAhaClone(live[0]))['expires'], aha0.provnext)

                    # the mirror applied the deletes through the nexus without a waiter of its own
                    await aha1.sync()
                    self.true(aha1.provwake.is_set())

                    dels = [(item[1], item[2][0]) async for offs, item in aha1.getNexusChanges(0, wait=False)
                            if item[1] in ('aha:svc:prov:del', 'aha:enroll:del', 'aha:clone:del')]
                    self.eq(dels, [
                        ('aha:clone:del', getIden(purl)),
                        ('aha:enroll:del', dead[1]),
                        ('aha:clone:del', dead[2]),
                        ('aha:svc:prov:del', dead[0]),
                    ])

                    for aha in (aha0, aha1):
                        self.none(await aha.getAhaSvcProv(dead[0]))
                        self.none(await aha.getAhaUserEnroll(dead[1]))
                        self.none(await aha.getAhaClone(dead[2]))

                        self.nn(await aha.getAhaClone(live[0]))
                        self.nn(await aha.getAhaSvcProv(live[1]))
                        self.nn(await aha.getAhaUserEnroll(live[2]))
                        self.nn(await aha.getAhaClone(live[3]))

                    for url in (provurl, enrlurl, clonurl):
                        with self.raises(s_exc.NoSuchName):
                            async with await s_telepath.openurl(url):
                                self.fail(f'Connected to an expired URL {url}')  # pragma: no cover

                    # an entry added while retiring, in a db already scanned, is still awaited
                    added = []
                    delclone = aha1.delAhaClone

                    async def delAndAdd(iden):
                        with mock.patch.object(aha1, '_getProvExpires', expiresIn(300)):
                            added.append(getIden(await aha1.addAhaSvcProv('01.dead')))
                        await delclone(iden)

                    # a promoted mirror starts the waiter
                    with mock.patch.object(aha1, 'delAhaClone', delAndAdd):

                        async with aha1.getLocalProxy() as proxy:
                            await proxy.promote()

                        self.true(aha1.isactive)
                        self.false(aha0.isactive)

                        with self.getLoggerStream('synapse.lib.aha') as stream:

                            with mock.patch.object(aha1, '_getProvExpires', expiresIn(300)):
                                clonurl = await aha1.addAhaClone('dead.hehe.com')

                            await stream.expect(f'Deleted expired AHA clone enrollment iden={getIden(clonurl)}')
                            self.len(1, added)

                            await stream.expect(f'Deleted expired service provisioning iden={added[0]}')

                    self.none(await aha1.getAhaClone(getIden(clonurl)))
                    self.none(await aha1.getAhaSvcProv(added[0]))
                    self.eq((await aha1.getAhaClone(live[0]))['expires'], aha1.provnext)

    async def test_lib_aha_provision_ttl_migration(self):

        with self.getTestDir() as dirn:

            async with self.getTestAha(dirn=dirn) as aha:

                self.eq(1, aha.cellvers.get('aha:storage'))

                provurl = await aha.addAhaSvcProv('00.legacy')
                enrlurl = await aha.addAhaUserEnroll('legacy')
                clonurl = await aha.addAhaClone('legacy.haha.com')
                liveurl = await aha.addAhaSvcProv('00.live')

                provkey = s_telepath.chopurl(provurl)['path'].strip('/').encode()
                enrlkey = s_telepath.chopurl(enrlurl)['path'].strip('/').encode()
                clonkey = s_common.uhex(s_telepath.chopurl(clonurl)['path'].strip('/'))
                livekey = s_telepath.chopurl(liveurl)['path'].strip('/')

                # mimic URLs created before provision:ttl existed
                for db, lkey in (('aha:provs', provkey), ('aha:enrolls', enrlkey), ('aha:clones', clonkey)):
                    info = s_msgpack.un(aha.slab.get(lkey, db=db))
                    info.pop('expires')
                    await aha.slab.put(lkey, s_msgpack.en(info), db=db)

                aha.cellvers.set('aha:storage', 0)

            with self.getLoggerStream('synapse.lib.aha') as stream:

                async with self.getTestAha(dirn=dirn) as aha:

                    await stream.expect('Removed 3 AHA provisioning URLs which had no expiration.')
                    self.eq(1, aha.cellvers.get('aha:storage'))

                    self.none(aha.slab.get(provkey, db='aha:provs'))
                    self.none(aha.slab.get(enrlkey, db='aha:enrolls'))
                    self.none(aha.slab.get(clonkey, db='aha:clones'))
                    self.nn(await aha.getAhaSvcProv(livekey))

    async def test_lib_aha_mirrors(self):

        async with self.getTestAha() as aha:
            async with await s_base.Base.anit() as base:
                with self.getTestDir() as dirn:
                    dirn00 = s_common.genpath(dirn, 'cell00')
                    dirn01 = s_common.genpath(dirn, 'cell01')

                    core00 = await base.enter_context(self.addSvcToAha(aha, '00.cortex', s_cortex.Cortex, dirn=dirn00))

                    core01 = await base.enter_context(self.addSvcToAha(aha, '01.cortex', s_cortex.Cortex, dirn=dirn01))

                    await asyncio.wait_for(core01.nexsroot.ready.wait(), timeout=8)

                    async with aha.getLocalProxy() as ahaproxy:
                        self.eq(None, await ahaproxy.getAhaSvcMirrors('99.bogus'))
                        self.len(1, await ahaproxy.getAhaSvcMirrors('00.cortex.synapse'))
                        self.nn(await ahaproxy.getAhaServer(host=aha.conf.req('dns:name'), port=aha.sockaddr[1]))

                        todo = s_common.todo('getCellInfo')
                        res = await asyncio.wait_for(await aha.callAhaSvcApi('00.cortex.synapse', todo, timeout=3), 3)
                        self.nn(res)

    async def test_aha_topo(self):

        async with self.getTestAha() as aha:

            # ensure the AHA's own self-registration has landed so it is a
            # deterministic part of the topology snapshot below.
            await aha._waitAhaSvcOnline('000.aha...', timeout=10)

            hash00 = 'a' * 64
            hash01 = 'b' * 64
            hash02 = 'c' * 64

            # a revocation made before the stream opens is replayed in the snapshot
            info00 = await aha.revokeAhaCert(hash00, reason='lost')
            self.eq(hash00, info00['certhash'])
            self.eq('lost', info00['reason'])
            self.eq(aha.auth.rootuser.iden, info00['user'])

            queue = asyncio.Queue()

            async def consume():
                async for mesg in aha.getAhaTopo():
                    await queue.put(mesg)

            task = aha.schedCoro(consume())

            async def nextmatch(func):
                # match on the expected state, tolerating duplicate/interleaved
                # events under SYNDEV_NEXUS_REPLAY.
                while True:
                    mesg = await asyncio.wait_for(queue.get(), timeout=6)
                    if func(mesg):
                        return mesg

            # the snapshot begins with the aha:servers message ( current AHA
            # urls ), then a svc:add for the AHA's own self-registration, then
            # the sync sentinel.
            mesg = await asyncio.wait_for(queue.get(), timeout=6)
            self.eq('aha:servers', mesg[0])
            self.isinstance(mesg[1]['urls'], (list, tuple))
            mesg = await nextmatch(lambda m: m[0] == 'svc:add')
            self.eq('000.aha.synapse', mesg[1]['entry']['name'])
            mesg = await nextmatch(lambda m: m[0] in ('cert:revoke', 'svc:sync'))
            dura00 = s_telepath.getDuraHash('cert:revoke', {'prevhash': None, 'info': info00})
            self.eq(('cert:revoke', {'prevhash': None, 'info': info00, 'durahash': dura00}), mesg)
            await nextmatch(lambda m: m[0] == 'svc:sync')
            self.len(1, aha.topowindows)

            # a new revocation is delivered live
            info01 = await aha.revokeAhaCert(hash01)
            mesg = await nextmatch(lambda m: m[0] == 'cert:revoke')
            self.eq(info01, mesg[1]['info'])
            self.eq(dura00, mesg[1]['prevhash'])
            dura01 = mesg[1]['durahash']
            self.eq(dura01, s_telepath.getDuraHash('cert:revoke', {'prevhash': dura00, 'info': info01}))

            # the durahash does not depend on key order
            info01r = dict(reversed(list(info01.items())))
            self.eq(dura01, s_telepath.getDuraHash('cert:revoke', {'info': info01r, 'prevhash': dura00}))
            self.none(info01['reason'])
            self.lt(info00['offs'], info01['offs'])

            # the snapshot replays only revocations after the durahash
            self.eq([info00, info01], await getTopoCerts(aha.getAhaTopo()))
            self.eq([info01], await getTopoCerts(aha.getAhaTopo(durahash=dura00)))
            self.eq([], await getTopoCerts(aha.getAhaTopo(durahash=dura01)))

            # a durahash AHA does not have ( e.g. AHA was restored from a backup ) raises
            with self.raises(s_exc.BadDuraHash) as cm:
                await getTopoCerts(aha.getAhaTopo(durahash='f' * 64))

            self.eq('f' * 64, cm.exception.get('durahash'))

            with self.raises(s_exc.BadArg):
                await getTopoCerts(aha.getAhaTopo(durahash=10))

            async with aha.getLocalProxy() as proxy:
                self.eq([info01], await getTopoCerts(proxy.getAhaTopo(durahash=dura00)))

                with self.raises(s_exc.BadDuraHash):
                    await getTopoCerts(proxy.getAhaTopo(durahash='f' * 64))

            # a live revocation made via the API carries the caller
            async with aha.getLocalProxy() as proxy:
                info02 = await proxy.revokeAhaCert(hash02, reason='retired')

            mesg = await nextmatch(lambda m: m[0] == 'cert:revoke' and m[1]['info']['certhash'] == hash02)
            self.eq(info02, mesg[1]['info'])

            onln = s_common.guid()
            info = {
                'iden': s_common.guid(),
                'run': s_common.guid(),
                'type': 'testcell00',
                'session': onln,
                'urlinfo': {'scheme': 'ssl', 'host': '127.0.0.1', 'port': 4443},
            }

            # a newly added service produces svc:add with a boolean online flag
            await aha.addAhaSvc('00.foo...', info)
            mesg = await nextmatch(lambda m: m[0] == 'svc:add')
            self.eq('00.foo.synapse', mesg[1]['entry']['name'])
            self.true(mesg[1]['entry'].get('online'))

            # a service info update is reflected via svc:mod carrying the update
            await aha.modAhaSvcInfo('00.foo...', {'ready': True})
            mesg = await nextmatch(lambda m: m[0] == 'svc:mod' and m[1]['entry']['info'].get('ready'))
            self.true(mesg[1]['entry']['info']['ready'])

            # a leadership term change produces a svc:lead message enveloping the term
            await aha.setLeadTerm('testcell00', '00.foo.synapse', 30)
            mesg = await nextmatch(lambda m: m[0] == 'svc:lead')
            self.eq('testcell00', mesg[1]['type'])
            self.eq('00.foo.synapse', mesg[1]['term']['name'])

            # a service going offline produces svc:mod with the online flag cleared
            await aha.setAhaSvcDown('00.foo...', onln)
            mesg = await nextmatch(lambda m: m[0] == 'svc:mod' and not m[1]['entry'].get('online'))
            self.false(mesg[1]['entry'].get('online'))

            # deleting a service produces svc:del
            await aha.delAhaSvc('00.foo...')
            mesg = await nextmatch(lambda m: m[0] == 'svc:del')
            self.eq({'name': '00.foo.synapse'}, mesg[1])

            # a new AHA server ( e.g. a clone calling in ) produces aha:servers
            await aha.addAhaServer({'host': 'ahaclone.loop.vertex.link', 'port': 12345})
            mesg = await nextmatch(lambda m: m[0] == 'aha:servers' and
                                   any('ahaclone.loop.vertex.link' in u for u in m[1]['urls']))
            self.true(any('ahaclone.loop.vertex.link' in u for u in mesg[1]['urls']))

            # removing the AHA server produces another aha:servers without it
            await aha.delAhaServer('ahaclone.loop.vertex.link', 12345)
            await nextmatch(lambda m: m[0] == 'aha:servers' and
                            not any('ahaclone.loop.vertex.link' in u for u in m[1]['urls']))

            # closing the consumer removes the window from the registry
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.len(0, aha.topowindows)

            # a durable message which races the replay is not delivered twice
            durable = await s_test.alist(aha._getTopoDurable())
            dura02 = durable[-1][1][1]['durahash']

            mesgs = []
            async with contextlib.aclosing(aha.getAhaTopo(durahash=dura02)) as items:
                async for mesg in items:

                    if mesg[0] == 'aha:servers':
                        info03 = await aha.revokeAhaCert('d' * 64)

                    elif mesg[0] == 'svc:sync':
                        info04 = await aha.revokeAhaCert('e' * 64)

                    elif mesg[0] == 'cert:revoke':
                        mesgs.append(mesg)
                        if mesg[1]['info']['certhash'] == 'e' * 64:
                            break

            self.eq([info03, info04], [m[1]['info'] for m in mesgs])
            self.eq(dura02, mesgs[0][1]['prevhash'])
            self.len(0, aha.topowindows)

    async def test_aha_cert_revoke(self):

        async with self.getTestAha() as aha:

            hash00 = 'a' * 64
            hash01 = 'b' * 64

            lowuser = await aha.addUser('lowuser')

            async with aha.getLocalProxy(user='lowuser') as proxy:

                # revoking a certificate and reading the records are admin only
                with self.raises(s_exc.AuthDeny):
                    await proxy.revokeAhaCert(hash00)

                with self.raises(s_exc.AuthDeny):
                    await proxy.getRevokedCert(hash00)

                await aha.setUserAdmin(lowuser['iden'], True)

                for bad in ('A' * 64, 'a' * 63, 'a' * 65, 'a' * 64 + '\n', 'g' * 64, '', 10):
                    with self.raises(s_exc.BadArg):
                        await proxy.revokeAhaCert(bad)

                with self.raises(s_exc.BadArg) as cm:
                    await proxy.revokeAhaCert(hash00, reason='a' * 1025)
                self.eq(cm.exception.get('mesg'), 'The revocation reason must be at most 1024 characters.')
                self.eq(cm.exception.get('size'), 1025)

                for bad in (10, ['hehe'], b'hehe'):
                    with self.raises(s_exc.BadArg) as cm:
                        await proxy.revokeAhaCert(hash00, reason=bad)
                    self.eq(cm.exception.get('mesg'), 'The revocation reason must be a string.')

                self.false(aha.isCertRevoked(hash00))

                waiter = aha.waiter(1, 'aha:cert:revoke')
                info = await proxy.revokeAhaCert(hash00, reason='compromised')
                events = await waiter.wait(timeout=6)
                self.eq(info, events[0][1]['info'])
                self.eq(hash00, info['certhash'])
                self.eq('compromised', info['reason'])
                self.eq(lowuser['iden'], info['user'])
                self.isinstance(info['time'], int)
                self.isinstance(info['offs'], int)

                self.true(aha.isCertRevoked(hash00))
                self.false(aha.isCertRevoked(hash01))
                self.eq(info, aha.getRevokedCert(hash00))
                durahash = s_telepath.getDuraHash('cert:revoke', {'prevhash': None, 'info': info})
                mesg = ('cert:revoke', {'prevhash': None, 'info': info, 'durahash': durahash})
                self.eq([(info['offs'], mesg)], await s_test.alist(aha._getTopoDurable()))
                self.eq(info['offs'], aha._getTopoDuraOffs(durahash))
                self.none(aha._getTopoDuraOffs('f' * 64))

                # revoking an already revoked cert makes no nexus change
                nexsindx = await aha.getNexsIndx()
                self.none(await proxy.revokeAhaCert(hash00, reason='newp'))
                self.eq(nexsindx, await aha.getNexsIndx())
                self.eq(info, aha.getRevokedCert(hash00))

            async with aha.getLocalProxy() as proxy:
                self.eq(info, await proxy.getRevokedCert(hash00))
                self.eq([info], await s_test.alist(proxy.getRevokedCerts()))

    async def test_aha_topo_client(self):

        async with self.getTestAha() as aha:
            async with await s_base.Base.anit() as base:
                with self.getTestDir() as dirn:

                    dirn00 = s_common.genpath(dirn, 'cell00')
                    dirn01 = s_common.genpath(dirn, 'cell01')

                    cell00 = await base.enter_context(self.addSvcToAha(aha, '00', s_test.TestCell00, dirn=dirn00))

                    client = cell00.ahaclient
                    self.isinstance(client, s_telepath.AhaClient)

                    # the cache is eventually consistent, so poll for a condition
                    async def waitCache(func):
                        for _ in range(200):
                            if func():
                                return True
                            await asyncio.sleep(0.05)
                        return False  # pragma: no cover

                    # the client keeps a live view including its own registration
                    await client.waitTopoReady(timeout=10)
                    self.true(await waitCache(lambda: '00.synapse' in client.svcs))

                    # callers may subscribe to topology updates via the client
                    waiter = client.waiter(1, 'svc:add', timeout=10)
                    async with self.addSvcToAha(aha, '01', s_test.TestCell01, dirn=dirn01) as cell01:

                        # the svc:add event fires and the service becomes visible
                        self.nn(await waiter.wait())
                        self.true(await waitCache(lambda: '01.synapse' in client.svcs))

                        # the cached entry carries the server-provided info
                        svcentry = client.svcs.get('01.synapse')
                        self.eq(cell01.iden, svcentry['info'].get('iden'))
                        self.true(svcentry.get('online'))

                    # exiting the context fini's cell01 which marks it offline
                    self.true(await waitCache(
                        lambda: not client.svcs.get('01.synapse', {}).get('online')))

                    # deleting the offline service is reflected via svc:del
                    await aha.delAhaSvc('01...')
                    self.true(await waitCache(lambda: '01.synapse' not in client.svcs))

                    # the client is in sync once the durable message is stored and its durahash set
                    def synced(cell, info):
                        if getDuraInfo(cell) != info:
                            return False

                        return cell.ahaclient.durahash == cell._getAhaDuraHash()

                    # a client with no revocations requests the topology without a durahash
                    self.none(client.durahash)
                    self.none(cell00._getAhaDuraHash())

                    # a revocation reaches the service with a record identical to AHA's
                    hash00 = 'a' * 64
                    waiter = client.waiter(1, 'cert:revoke', timeout=10)
                    info00 = await aha.revokeAhaCert(hash00, reason='lost')
                    self.nn(await waiter.wait())
                    self.true(await waitCache(lambda: synced(cell00, info00)))
                    self.eq(info00, cell00.getRevokedCert(hash00))

                    # a failure to store a revocation leaves the durahash and restarts the sync
                    calls = []
                    evnt = asyncio.Event()
                    addrevoked = cell00._addRevokedCert
                    async def failonce(info):
                        calls.append(info)
                        if len(calls) == 1:
                            raise s_exc.SynErr(mesg='newp')

                        await evnt.wait()
                        return await addrevoked(info)

                    hash05 = 'f' * 64
                    with mock.patch.object(cell00, '_addRevokedCert', failonce):
                        with self.getLoggerStream('synapse.telepath') as stream:
                            info05 = await aha.revokeAhaCert(hash05)
                            await stream.expect("AHA topology sync task restarting: SynErr: mesg='newp'")

                        # the reconnected sync re-delivers the revocation after the old durahash
                        self.true(await waitCache(lambda: len(calls) == 2))
                        self.true(synced(cell00, info00))
                        self.false(cell00.isCertRevoked(hash05))

                        evnt.set()
                        self.true(await waitCache(lambda: synced(cell00, info05)))

                    self.eq(info05, cell00.getRevokedCert(hash05))

                    certs = []
                    async def oncert(mesg):
                        certs.append(mesg[1]['info']['certhash'])

                    client.on('cert:revoke', oncert)

                    # a revocation fins a live link which uses the revoked user cert
                    await cell00.addUser('visi')

                    certpath = s_common.gendir(dirn, 'visicerts')
                    certdir = s_certdir.CertDir(path=(certpath,))
                    certdir.saveCaCertByts(aha.certdir.getCaCertBytes('synapse'))

                    pkey, cert = aha.certdir.genUserCert('visi@synapse', signas='synapse', save=False)
                    certdir.savePkeyPem(pkey, s_common.genpath(certpath, 'users', 'visi@synapse.key'))
                    certdir.saveCertPem(cert, s_common.genpath(certpath, 'users', 'visi@synapse.crt'))
                    certhash = s_common.ehex(cert.fingerprint(c_hashes.SHA256()))

                    port = cell00.sockaddr[1]
                    url = f'ssl://127.0.0.1:{port}?hostname=00.synapse&certname=visi@synapse'
                    async with await s_telepath.openurl(url, certdir=certdir) as proxy:

                        self.eq('visi', (await proxy.getCellUser())['name'])

                        links = [link for link in cell00.dmon.links if link.peerhash == certhash]
                        self.true(links)

                        with self.getLoggerStream('synapse.lib.cell') as stream:
                            info01 = await aha.revokeAhaCert(certhash, reason='stolen')
                            self.true(await proxy.waitfini(timeout=10))
                            await stream.expect('Closing a Telepath link using revoked certificate')

                        self.true(all(link.isfini for link in links))
                        self.eq(info01, cell00.getRevokedCert(certhash))
                        self.true(await waitCache(lambda: synced(cell00, info01)))

                    # a revocation fins an outgoing link to a service which uses the revoked server cert
                    dirn02 = s_common.genpath(dirn, 'cell02')
                    async with self.addSvcToAha(aha, '02', s_test.TestCell01, dirn=dirn02) as cell02:

                        hash04 = cell02.certdir.getHostCertHash('02.synapse')
                        async with await s_telepath.openurl('aha://02...', reqvalidcert=cell00.reqValidCert) as proxy:

                            self.eq(hash04, proxy.link.peerhash)
                            self.isin(proxy.link, cell00.certlinks.get(hash04))

                            with self.getLoggerStream('synapse.lib.cell') as stream:
                                info04 = await aha.revokeAhaCert(hash04, reason='retired')
                                self.true(await proxy.waitfini(timeout=10))
                                await stream.expect(f'Closing a Telepath link using revoked certificate [{hash04}]')

                        self.notin(hash04, cell00.certlinks)
                        self.true(await waitCache(lambda: synced(cell00, info04)))

                    # a new link using the revoked user cert is refused
                    revmesg = (f'Refusing a Telepath link from visi@synapse: '
                               f'Certificate has been revoked certhash={certhash}.')
                    with self.getLoggerStream('synapse.daemon') as stream:
                        with self.raises(s_exc.LinkShutDown):
                            await s_telepath.openurl(url, certdir=certdir)

                        await stream.expect(revmesg)

                    # reconnect catch-up: drop the AHA link and only newer revocations are replayed
                    hash02 = 'c' * 64
                    waiter = client.waiter(1, 'svc:sync', timeout=10)
                    await (await client.proxy()).fini()
                    info02 = await aha.revokeAhaCert(hash02)
                    self.nn(await waiter.wait())
                    await client.waitTopoReady(timeout=10)

                    self.true(await waitCache(lambda: cell00.getRevokedCert(hash02) is not None))
                    self.eq(info02, cell00.getRevokedCert(hash02))
                    self.eq([certhash, hash04, hash02], certs)
                    self.true(await waitCache(lambda: synced(cell00, info02)))
                    dura02 = client.durahash

                    # the revocations and the durable messages survive a restart
                    await cell00.fini()

                    # offline catch-up: revoke while the service is down
                    hash03 = 'd' * 64
                    info03 = await aha.revokeAhaCert(hash03)

                    seeds = []
                    anit = s_telepath.AhaClient.__anit__
                    async def seedanit(self, urlinfo, onlink=None, durahash=None, reqvalidcert=None, ondurable=None,
                                       popdurable=None):
                        seeds.append(durahash)
                        return await anit(self, urlinfo, onlink=onlink, durahash=durahash, reqvalidcert=reqvalidcert,
                                          ondurable=ondurable, popdurable=popdurable)

                    with mock.patch.object(s_telepath.AhaClient, '__anit__', seedanit):
                        cell00 = await s_test.TestCell00.anit(dirn00)

                    async with cell00:

                        self.eq([dura02], seeds)
                        self.eq(info00, cell00.getRevokedCert(hash00))
                        self.eq(info01, cell00.getRevokedCert(certhash))
                        self.true(cell00.isCertRevoked(certhash))

                        # the revocation is enforced after a restart
                        url = f'ssl://127.0.0.1:{cell00.sockaddr[1]}?hostname=00.synapse&certname=visi@synapse'
                        with self.getLoggerStream('synapse.daemon') as stream:
                            with self.raises(s_exc.LinkShutDown):
                                await s_telepath.openurl(url, certdir=certdir)

                            await stream.expect(revmesg)

                        # the AHA client validates server certs using the service
                        self.eq(cell00.reqValidCert, cell00.ahaclient.reqvalidcert)

                        await cell00.ahaclient.waitTopoReady(timeout=10)

                        # an aha:// lookup passes the reqvalidcert callback to the resolved link
                        self.true(await waitCache(lambda: cell00.ahaclient.svcs.get('00.synapse', {}).get('online')))

                        seen = []
                        refuse = set()
                        hosthash = cell00.certdir.getHostCertHash('00.synapse')
                        async def reqvalidcert(certhash, certinfo, link=None):
                            seen.append(certhash)
                            if certhash in refuse:
                                raise s_exc.LinkBadCert(mesg='newp', certhash=certhash)

                        refuse.add(hosthash)
                        with self.raises(s_exc.LinkBadCert) as cm:
                            await s_telepath.openurl('aha://00...', reqvalidcert=reqvalidcert)

                        self.eq(hosthash, cm.exception.get('certhash'))

                        # the shared AHA lookup client checks the AHA server cert with the callback
                        ahahash = seen[0]
                        self.ne(hosthash, ahahash)

                        refuse.add(ahahash)
                        with self.raises(s_exc.LinkBadCert) as cm:
                            await s_telepath.openurl('aha://00...', reqvalidcert=reqvalidcert)

                        self.eq(ahahash, cm.exception.get('certhash'))
                        self.eq(info03, cell00.getRevokedCert(hash03))
                        self.true(await waitCache(lambda: synced(cell00, info03)))
                        infos = await s_test.alist(cell00.getRevokedCerts())
                        self.eq([info00, info05, info01, info04, info02, info03],
                                sorted(infos, key=lambda i: i['offs']))

                        # the client rejects a durable message which does not follow its durahash
                        dura03 = cell00.ahaclient.durahash
                        badmesg = ('cert:revoke', {'prevhash': 'newp', 'info': {}, 'durahash': 'newp'})
                        with self.raises(s_exc.BadState) as cm:
                            cell00.ahaclient._reqDuraChain(badmesg)

                        self.eq(dura03, cm.exception.get('lasthash'))

                        # or does not match its hash
                        badmesg = ('cert:revoke', {'prevhash': dura03, 'info': {}, 'durahash': 'newp'})
                        with self.raises(s_exc.BadState) as cm:
                            cell00.ahaclient._reqDuraChain(badmesg)

                        self.eq('Durable AHA topology message newp does not match its hash.', cm.exception.get('mesg'))

                        # simulate AHA restored from a backup taken before info02 which then
                        # made different changes reusing the nexus offs of info02 and info03
                        durable = await s_test.alist(aha._getTopoDurable())
                        self.eq([info00, info05, info01, info04, info02, info03], [m[1]['info'] for _, m in durable])

                        for offs, mesg in durable[-2:]:
                            aha.slab.pop(s_common.int64en(offs), db='aha:topo:durable')
                            aha.slab.pop(mesg[1]['durahash'].encode(), db='aha:topo:durahash')
                            aha.slab.pop(mesg[1]['info']['certhash'].encode(), db='cell:certs:revoked')

                        dura04 = durable[-3][1][1]['durahash']
                        info06 = dict(info02, certhash='1' * 64)
                        info07 = dict(info03, certhash='2' * 64)

                        with self.getLoggerStream('synapse.telepath') as tstream:
                            with self.getLoggerStream('synapse.lib.cell') as cstream:

                                await aha._addTopoDurable(info02['offs'], 'cert:revoke', {'info': info06})
                                await aha._addTopoDurable(info03['offs'], 'cert:revoke', {'info': info07})

                                # the reconnected client walks back past the messages AHA does not have
                                await (await cell00.ahaclient.proxy()).fini()

                                await tstream.expect(f'AHA has no durable topology message {dura03}')
                                await tstream.expect(f'AHA has no durable topology message {dura02}')
                                await cstream.expect(f'Dropped durable AHA topology message cert:revoke [{dura03}]')
                                await cstream.expect(f'Dropped durable AHA topology message cert:revoke [{dura02}]')

                                self.true(await waitCache(lambda: synced(cell00, info07)))

                        # the client picked up the missing revocations from the common durahash
                        stored = [s_msgpack.un(b)[1] for _, b in cell00.slab.scanByFull(db='cell:aha:durable')]
                        self.eq([info00, info05, info01, info04, info06, info07], [m['info'] for m in stored])
                        self.eq(dura04, stored[4]['prevhash'])
                        self.eq(info06, cell00.getRevokedCert(info06['certhash']))
                        self.eq(info07, cell00.getRevokedCert(info07['certhash']))

                        # revocations AHA no longer has stay applied
                        self.true(cell00.isCertRevoked(hash02))
                        self.true(cell00.isCertRevoked(hash03))

    async def test_aha_topo_consumers(self):

        async with self.getTestAha() as aha:
            async with await s_base.Base.anit() as base:
                with self.getTestDir() as dirn:

                    dirn00 = s_common.genpath(dirn, 'cell00')
                    dirn01 = s_common.genpath(dirn, 'cell01')

                    core00 = await base.enter_context(self.addSvcToAha(aha, '00.cortex', s_cortex.Cortex, dirn=dirn00))
                    core01 = await base.enter_context(self.addSvcToAha(aha, '01.cortex', s_cortex.Cortex, dirn=dirn01,
                                                                       provinfo={'mirror': '00.cortex'}))

                    await asyncio.wait_for(core01.nexsroot.ready.wait(), timeout=8)

                    # topology reads that must be authoritative ( mirror URL
                    # enumeration and promotion peer discovery ) query the AHA
                    # server directly rather than the eventually-consistent
                    # AhaClient cache.
                    urls = await core00.getMirrorUrls()
                    self.eq(['aha://01.cortex.synapse'], urls)

                    peers = await core00._getDemotePeers(timeout=6)
                    self.len(1, peers)
                    self.eq('01.cortex.synapse', peers[0]['name'])

    async def test_aha_httpapi(self):

        async with self.getTestAha() as aha:

            await aha.auth.rootuser.setPasswd('secret')

            host, httpsport = await aha.addHttpsPort(0)
            url = f'https://localhost:{httpsport}/api/v3/aha/provision/service'

            async with self.getHttpSess(auth=('root', 'secret'), port=httpsport) as sess:
                # Simple request works
                async with sess.post(url, json={'name': '00.foosvc'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info.get('status'), 'ok')
                    result = info.get('result')
                    provurl = result.get('url')

                async with await s_telepath.openurl(provurl) as prox:
                    provconf = await prox.getProvInfo()
                    self.isin('iden', provconf)
                    conf = provconf.get('conf')
                    self.none(conf.get('aha:user'))
                    dmon_listen = conf.get('dmon:listen')
                    parts = s_telepath.chopurl(dmon_listen)
                    self.eq(parts.get('port'), 0)
                    self.none(conf.get('https:port'))

                # Full api works as well
                data = {'name': '01.foosvc',
                        'provinfo': {
                            'dmon:port': 12345,
                            'https:port': 8443,
                        }
                        }
                async with sess.post(url, json=data) as resp:
                    self.eq(resp.status, http.HTTPStatus.OK)
                    info = await resp.json()
                    self.eq(info.get('status'), 'ok')
                    result = info.get('result')
                    provurl = result.get('url')
                async with await s_telepath.openurl(provurl) as prox:
                    provconf = await prox.getProvInfo()
                    conf = provconf.get('conf')
                    dmon_listen = conf.get('dmon:listen')
                    parts = s_telepath.chopurl(dmon_listen)
                    self.eq(parts.get('port'), 12345)
                    self.eq(conf.get('https:port'), 8443)

                # Sad path
                async with sess.post(url) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'SchemaViolation')
                async with sess.post(url, json={}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'SchemaViolation')
                async with sess.post(url, json={'name': 1234}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'SchemaViolation')
                async with sess.post(url, json={'name': ''}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'SchemaViolation')
                async with sess.post(url, json={'name': '00.newp', 'provinfo': 5309}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'SchemaViolation')
                async with sess.post(url, json={'name': '00.newp', 'provinfo': {'dmon:port': -1}}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'SchemaViolation')
                async with sess.post(url, json={'name': 'doom' * 16}) as resp:
                    self.eq(resp.status, http.HTTPStatus.BAD_REQUEST)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'BadArg')

            # Not an admin
            await aha.addUser('lowuser', passwd='lowuser')
            async with self.getHttpSess(auth=('lowuser', 'lowuser'), port=httpsport) as sess:
                async with sess.post(url, json={'name': '00.newp'}) as resp:
                    self.eq(resp.status, http.HTTPStatus.FORBIDDEN)
                    info = await resp.json()
                    self.eq(info.get('status'), 'err')
                    self.eq(info.get('code'), 'AuthDeny')

    async def test_aha_connect_back(self):

        async with self.getTestAha() as aha:  # type: s_aha.AhaCell

            async with self.addSvcToAha(aha, '00.exec', ExecTeleCaller) as conn:
                ahaurl = aha.getMyUrl()
                await conn.exectelecall(ahaurl, 'getNexsIndx')

            self.true(conn.ahaclient.isfini)

    async def test_aha_util_helpers(self):

        # Mainly for test helper coverage.
        async with self.getTestAha() as aha:
            async with self.addSvcToAha(aha, '00.cell', s_test.TestCell00) as cell00:  # type: s_cell.Cell
                async with self.addSvcToAha(aha, '01.cell', s_test.TestCell00) as cell01:  # type: s_cell.Cell
                    await cell01.sync()
                    # This should teardown cleanly.

    async def test_aha_restart(self):

        with self.getTestDir() as dirn:

            ahadirn = s_common.gendir(dirn, 'aha')
            svc0dirn = s_common.gendir(dirn, 'svc00')
            svc1dirn = s_common.gendir(dirn, 'svc01')

            async with await s_base.Base.anit() as cm:

                async with self.getTestAha(dirn=ahadirn) as aha:

                    onetime = await aha.addAhaSvcProv('00.svc', provinfo=None)
                    conf = {'aha:provision': onetime}
                    svc0 = await cm.enter_context(self.getTestCell(s_test.TestCell00, conf=conf))
                    await aha._waitAhaSvcOnline('00.svc...')

                    onetime = await aha.addAhaSvcProv('01.svc')
                    conf = {'aha:provision': onetime}
                    svc1 = await cm.enter_context(self.getTestCell(s_test.TestCell00, conf=conf))
                    await aha._waitAhaSvcOnline('01.svc...')

                    # Ensure that services have connected
                    await asyncio.wait_for(svc1.nexsroot._mirready.wait(), timeout=6)
                    await svc1.sync()

                    # Get Aha services
                    snfo = await aha.getAhaSvc('01.svc...')
                    self.true(snfo['info']['ready'])

                    self.true(snfo.get('online'))

                    linkiden = aha._getSvcSess(snfo.get('name'))

                # Restart aha. the boot time sweep marks the stale service entries
                # down and the services reconnect as soon as the listener is back,
                # both of which may complete before the fixture hands back control
                # ( it waits for the AHA leader to self-register ). observe the
                # sweep from the log rather than racing it with _waitAhaSvcDown().
                with self.getLoggerStream('synapse.lib.aha') as stream:

                    async with self.getTestAha(dirn=ahadirn) as aha:

                        await stream.expect('Set [01.svc.synapse] offline.', timeout=10)

                        # svc01 has reconnected and the ready state has been re-registered
                        snfo = await aha._waitAhaSvcOnline('01.svc...', timeout=10)
                        self.true(snfo.get('online'))
                        self.true(snfo['info']['ready'])

                        # the stale session was cleared by the sweep, so the entry is
                        # online under the session from svc01's reconnect.
                        self.ne(linkiden, aha._getSvcSess(snfo.get('name')))

    async def test_aha_svc_api_exception(self):

        async with self.getTestAha() as aha:

            async def mockGetAhaSvcProxy(*args, **kwargs):
                raise s_exc.SynErr(mesg='proxy error')

            aha.getAhaSvcProxy = mockGetAhaSvcProxy
            name = '00.cortex.synapse'
            todo = ('bogus', (), {})
            retn = await asyncio.wait_for(await aha.callAhaSvcApi(name, todo), 3)

            self.false(retn[0])
            self.eq('SynErr', retn[1].get('err'))
            self.eq('proxy error', retn[1].get('errinfo').get('mesg'))

            bad_info = {
                'urlinfo': {
                    'host': 'nonexistent.host',
                    'port': 12345,
                    'scheme': 'ssl'
                }
            }

            await aha.addAhaSvc(name, bad_info)
            async for ok, info in aha.callAhaPeerGenr(name, ('nonexistent.method', (), {})):
                self.false(ok)
                self.isin('err', info)

    async def test_aha_reprovision(self):

        with self.withNexusReplay() as stack:
            with self.getTestDir() as dirn:

                aha00dirn = s_common.gendir(dirn, 'aha00')
                aha01dirn = s_common.gendir(dirn, 'aha01')
                svc0dirn = s_common.gendir(dirn, 'svc00')
                svc1dirn = s_common.gendir(dirn, 'svc01')

                async with await s_base.Base.anit() as cm:

                    aha = await cm.enter_context(self.getTestAha(dirn=aha00dirn))

                    purl = await aha.addAhaSvcProv('00.svc')
                    svc0 = await s_test.TestCell00.anit(svc0dirn, conf={'aha:provision': purl})
                    await cm.enter_context(svc0)
                    await aha._waitAhaSvcOnline('00.svc...', timeout=10)

                    purl = await aha.addAhaSvcProv('01.svc')
                    svc1 = await s_test.TestCell00.anit(svc1dirn, conf={'aha:provision': purl})
                    await cm.enter_context(svc1)
                    await aha._waitAhaSvcOnline('01.svc...', timeout=10)

                    await asyncio.wait_for(svc1.nexsroot._mirready.wait(), timeout=6)
                    await svc1.sync()

                    snfo = self.nn(await aha.getAhaSvc('01.svc...'))
                    self.true(snfo['info']['ready'])

                # Now re-deploy the AHA Service and re-provision the two cells
                # with the same AHA configuration
                async with await s_base.Base.anit() as cm:

                    aha = await cm.enter_context(self.getTestAha(dirn=aha01dirn))

                    purl = await aha.addAhaSvcProv('00.svc')
                    svc0 = await s_test.TestCell00.anit(svc0dirn, conf={'aha:provision': purl})
                    await cm.enter_context(svc0)
                    await aha._waitAhaSvcOnline('00.svc...', timeout=10)

                    purl = await aha.addAhaSvcProv('01.svc')
                    svc1 = await s_test.TestCell00.anit(svc1dirn, conf={'aha:provision': purl})
                    await cm.enter_context(svc1)
                    await aha._waitAhaSvcOnline('01.svc...', timeout=10)

                    await asyncio.wait_for(svc1.nexsroot._mirready.wait(), timeout=6)
                    await svc1.sync()

                    # Get Aha services
                    snfo = self.nn(await aha.getAhaSvc('01.svc...'))
                    self.true(snfo['info']['ready'])

    async def test_aha_provision_longname(self):
        # Run a long network name and try provisioning with values that would exceed CSR
        # and certificate functionality.
        with self.withNexusReplay() as stack:

            with self.getTestDir() as dirn:
                aha00dirn = s_common.gendir(dirn, 'aha00')
                svc0dirn = s_common.gendir(dirn, 'svc00')
                async with await s_base.Base.anit() as cm:
                    # Add enough space to allow aha CA bootstraping.
                    basenet = 'loop.vertex.link'
                    networkname = f'{"x" * (64 - 7 - len(basenet))}.{basenet}'
                    name = 'aha'
                    netw = networkname
                    dnsname = f'{name}.{netw}'
                    aconf = {
                        'aha:name': name,
                        'aha:network': netw,
                        'dns:name': dnsname,
                        'dmon:listen': f'ssl://aha.{networkname}:0',
                        'provision:listen': f'ssl://aha.{networkname}:0',
                    }

                    aha = await s_aha.AhaCell.anit(aha00dirn, conf=aconf)
                    await cm.enter_context(aha)

                    with self.raises(s_exc.BadArg) as errcm:
                        await aha.addAhaSvcProv('00.svc', provinfo=None)
                    self.isin('Hostname value must not exceed 64 characters in length.',
                              errcm.exception.get('mesg'))
                    self.isin('len=65', errcm.exception.get('mesg'))

                    # We can generate a 64 character names though.
                    onetime = await aha.addAhaSvcProv('00.sv', provinfo=None)

                    # Cannot generate a user cert that would be a problem for signing
                    with self.raises(s_exc.BadArg) as errcm:
                        await aha.addAhaUserEnroll('ruhroh')
                    self.isin('Username value must not exceed 64 characters in length.',
                              errcm.exception.get('mesg'))
                    self.isin('len=65', errcm.exception.get('mesg'))

                    # We can generate a name that is 64 characters in length and have its csr signed
                    onetime = await aha.addAhaUserEnroll('vvvvv')
                    async with await s_telepath.openurl(onetime) as prox:
                        userinfo = await prox.getUserInfo()
                        ahauser = userinfo.get('aha:user')
                        ahanetw = userinfo.get('aha:network')
                        username = f'{ahauser}@{ahanetw}'
                        byts = aha.certdir.genUserCsr(username)
                        byts = await prox.signUserCsr(byts)
                        self.nn(byts)

                    # 0 length inputs
                    with self.raises(s_exc.BadArg) as errcm:
                        await aha.addAhaSvcProv('')
                    self.isin('Empty name values are not allowed for provisioning.', errcm.exception.get('mesg'))
                    with self.raises(s_exc.BadArg) as errcm:
                        await aha.addAhaUserEnroll('')
                    self.isin('Empty name values are not allowed for provisioning.', errcm.exception.get('mesg'))

            # add an aha bootstrapping test failure
            with self.getTestDir() as dirn:
                aha00dirn = s_common.gendir(dirn, 'aha00')
                async with await s_base.Base.anit() as cm:
                    # Make the network too long that we cannot bootstrap the CA
                    basenet = 'loop.vertex.link'
                    networkname = f'{"x" * (64 - len(basenet))}.{basenet}'
                    aconf = {
                        'aha:name': 'aha',
                        'aha:network': networkname,
                        'provision:listen': f'ssl://aha.{networkname}:0'
                    }
                    with self.raises(s_exc.CryptoErr) as errcm:
                        await s_aha.AhaCell.anit(aha00dirn, conf=aconf)
                    self.isin('Certificate name values must be between 1-64 bytes when utf8-encoded.',
                              errcm.exception.get('mesg'))

    async def test_aha_prov_with_user(self):

        async with self.getTestAha() as aha:
            async with await s_base.Base.anit() as base:
                with self.getTestDir() as dirn:
                    dirn00 = s_common.genpath(dirn, 'cell00')
                    dirn01 = s_common.genpath(dirn, 'cell01')

                    axon00 = await base.enter_context(self.addSvcToAha(aha, '00.axon', s_axon.Axon, dirn=dirn00))
                    core00 = await base.enter_context(self.addSvcToAha(aha, '00.core', s_cortex.Cortex, dirn=dirn01))
                    # Svc to svc connections authenticate as the root user.
                    prox = self.nn(await asyncio.wait_for(core00.getAxon(), timeout=12))
                    unfo = await prox.getCellUser()
                    self.eq(unfo.get('name'), 'root')

    async def test_aha_svc_by_type(self):

        def mkinfo(iden, celltype, online=True):
            return {
                'iden': iden,
                'run': iden + 'run',
                'type': celltype,
                'ready': True,
                'session': ('sess' + iden) if online else None,
                'urlinfo': {'scheme': 'ssl', 'host': '127.0.0.1', 'port': 1234},
            }

        async with self.getTestAha() as aha:

            await aha.addAhaSvc('01.core...', mkinfo('aaa', 'cortex'))
            # leadership is assigned exclusively by the leadership terms.
            await aha.setLeadTerm('cortex', '01.core.synapse', 1)

            # by-type lookup returns the online leader
            svcentry = await aha.getAhaSvcByType('cortex')
            self.eq(svcentry['info']['iden'], 'aaa')
            self.true(svcentry['leader'])

            svcs = [s async for s in aha.getAhaSvcsByType('cortex')]
            self.len(1, svcs)

            # aha://cortex... resolves by cell type when no service is named cortex
            byname = await aha.getAhaSvc('cortex...')
            self.eq(byname['info']['iden'], 'aaa')

            # re-registration of the same iden is allowed
            await aha.addAhaSvc('01.core...', mkinfo('aaa', 'cortex'))

            # a different iden of the same type is rejected
            with self.raises(s_exc.BadArg):
                await aha.addAhaSvc('02.core...', mkinfo('bbb', 'cortex'))

            # deleting the existing instance ( by ... suffixed name ) frees the
            # type so a new instance may register.
            await aha.delAhaSvc('01.core...')
            await aha.addAhaSvc('02.core...', mkinfo('bbb', 'cortex'))
            await aha.setLeadTerm('cortex', '02.core.synapse', 2)
            self.eq('bbb', (await aha.getAhaSvcByType('cortex'))['info']['iden'])

            # every service type is unique; a second instance of any type
            # ( with a different iden ) is rejected.
            await aha.addAhaSvc('w0...', mkinfo('w0', 'fileparser:worker'))
            with self.raises(s_exc.BadArg):
                await aha.addAhaSvc('w1...', mkinfo('w1', 'fileparser:worker'))
            self.len(1, [s async for s in aha.getAhaSvcsByType('fileparser:worker')])

            # unknown types resolve to nothing
            self.none(await aha.getAhaSvcByType('newp'))
            self.none(await aha.getAhaSvc('newp...'))

            # the base cell service type may not register; implementers must
            # override the service type.
            with self.raises(s_exc.BadArg):
                await aha.addAhaSvc('base...', mkinfo('baseiden', 'cell'))

            # a service of a new type registers alongside existing types
            await aha.addAhaSvc('00.axon...', mkinfo('axn', 'axon'))
            await aha.setLeadTerm('axon', '00.axon.synapse', 1)
            self.eq('axn', (await aha.getAhaSvcByType('axon'))['info']['iden'])

            # a type with no leadership term ( no leader ) resolves to nothing
            await aha.addAhaSvc('00.jsonstor...', mkinfo('js0', 'jsonstor'))
            self.none(await aha.getAhaSvcByType('jsonstor'))

            # a leader with a registered mirror ( same iden ) dedups to one
            # instance by type and supports the mirror filter.
            await aha.addAhaSvc('01.axon...', mkinfo('axn', 'axon'))
            self.len(1, [s async for s in aha.getAhaSvcsByType('axon')])
            self.true((await aha.getAhaSvcByType('axon'))['leader'])
            mirror = await aha.getAhaSvcByType('axon', filters={'mirror': True})
            self.false(mirror['leader'])

            # the mirror filter falls back to the leader when no mirror exists
            self.eq('bbb', (await aha.getAhaSvcByType('cortex', filters={'mirror': True}))['info']['iden'])

            # additional axon mirrors ( same iden ) exercise the mirror
            # selection filters: an offline mirror and an online-but-not-ready
            # mirror are both skipped.
            await aha.addAhaSvc('02.axon...', mkinfo('axn', 'axon', online=False))
            notready = mkinfo('axn', 'axon')
            notready['ready'] = False
            await aha.addAhaSvc('03.axon...', notready)

            mirrors = await aha.getAhaSvcMirrors('axn')
            self.len(1, mirrors)
            self.false(mirrors[0]['leader'])
            self.true(mirrors[0]['info']['ready'])

            # resolving a named service with the mirror filter returns a mirror
            axonmirror = await aha.getAhaSvc('00.axon...', filters={'mirror': True})
            self.false(axonmirror['leader'])

            # deleting a service that does not exist is a no-op
            await aha.delAhaSvc('nosuch...')

            # modifying a service that does not exist returns False
            self.false(await aha.modAhaSvcInfo('nosuch...', {'ready': False}))

            # multi-label and non-network-suffixed names do not resolve by type
            self.none(await aha.getAhaSvc('foo.bar...'))
            self.none(await aha.getAhaSvc('nonetwork.example.com'))

            # offline instances are skipped by both by-type lookups
            await aha.addAhaSvc('off.svc...', mkinfo('offiden', 'offtype', online=False))
            self.none(await aha.getAhaSvcByType('offtype'))
            self.len(0, [s async for s in aha.getAhaSvcsByType('offtype')])

            # a service that advertises no type skips uniqueness checks
            notype = mkinfo('ntiden', 'placeholder')
            notype.pop('type')
            await aha.addAhaSvc('notype...', notype)

            # setting a service down that was never registered is a no-op
            await aha.setAhaSvcDown('nosuch...', 'sess00')

            # the AhaApi wrappers expose the by-type lookups over telepath
            async with aha.getLocalProxy() as prox:
                self.eq('bbb', (await prox.getAhaSvcByType('cortex'))['info']['iden'])
                self.len(1, [s async for s in prox.getAhaSvcsByType('cortex')])
                self.none(await prox.getAhaSvcByType('newp'))

    async def test_aha_provision_listen_dns_name(self):
        # Ensure that we use the dns:name for the provisioning listener when
        # the provision:listen value is not provided.
        conf = {
            'aha:network': 'synapse',
            'dns:name': 'here.loop.vertex.link',
            'dmon:listen': 'ssl://0.0.0.0:0?hostname=here.loop.vertex.link&ca=synapse',
        }

        orig = s_aha.AhaCell._getProvListen
        def _getProvListen(_self):
            ret = orig(_self)
            self.eq(ret, 'ssl://0.0.0.0:27272?hostname=here.loop.vertex.link')
            return 'ssl://0.0.0.0:0?hostname=here.loop.vertex.link'

        with mock.patch('synapse.lib.aha.AhaCell._getProvListen', _getProvListen):
            async with self.getTestCell(s_aha.AhaCell, conf=conf) as aha:
                # And the URL works with our listener :)
                provurl = await aha.addAhaUserEnroll('bob.grey')
                async with await s_telepath.openurl(provurl) as prox:
                    info = await prox.getUserInfo()
                    self.eq(info.get('aha:user'), 'bob.grey')

    async def test_aha_gather(self):

        async with self.getTestAha() as aha:

            conf = {'aha:provision': await aha.addAhaSvcProv('00.cell')}
            cell00 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf=conf))
            await aha._waitAhaSvcOnline('00.cell...', timeout=10)

            conf = {'aha:provision': await aha.addAhaSvcProv('01.cell')}
            cell01 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf=conf))
            await aha._waitAhaSvcOnline('00.cell...', timeout=10)

            await cell01.sync()

            async with cell01.getLocalProxy() as proxy:
                self.true(proxy._hasTeleMeth('getNexsIndx'))

            nexsindx = await cell00.getNexsIndx()

            # test the call endpoint
            todo = s_common.todo('getCellInfo')
            items = dict([item async for item in aha.callAhaPeerApi(cell00.iden, todo, timeout=3)])
            self.sorteq(items.keys(), ('00.cell.synapse', '01.cell.synapse'))
            self.true(all(item[0] for item in items.values()))
            self.eq(cell00.runid, items['00.cell.synapse'][1]['cell']['run'])
            self.eq(cell01.runid, items['01.cell.synapse'][1]['cell']['run'])

            todo = s_common.todo('newp')
            items = dict([item async for item in aha.callAhaPeerApi(cell00.iden, todo, timeout=3)])
            self.false(any(item[0] for item in items.values()))
            self.sorteq(items.keys(), ('00.cell.synapse', '01.cell.synapse'))

            # test the genr endpoint
            reals = [item async for item in cell00.getNexusChanges(0, wait=False)]
            todo = s_common.todo('getNexusChanges', 0, wait=False)
            items = [item async for item in aha.callAhaPeerGenr(cell00.iden, todo, timeout=3) if item[1]]
            self.len(nexsindx * 2, items)

            # ensure we handle down services correctly
            async with aha.waiter(1, 'aha:svc:down', timeout=10):
                await cell01.fini()

            # test the call endpoint
            todo = s_common.todo('getCellInfo')
            items = dict([item async for item in aha.callAhaPeerApi(cell00.iden, todo, timeout=3)])
            self.sorteq(items.keys(), ('00.cell.synapse',))
            self.true(all(item[0] for item in items.values()))
            self.eq(cell00.runid, items['00.cell.synapse'][1]['cell']['run'])

            # test the genr endpoint
            todo = s_common.todo('getNexusChanges', 0, wait=False)
            items = [item async for item in aha.callAhaPeerGenr(cell00.iden, todo, timeout=3) if item[1]]
            self.len(nexsindx, items)
            self.true(all(item[1][0] for item in items))

    async def test_lib_aha_peer_api(self):

        async with self.getTestAha() as aha:

            purl00 = await aha.addAhaSvcProv('0.cell')
            purl01 = await aha.addAhaSvcProv('1.cell')
            purl02 = await aha.addAhaSvcProv('2.cell')

            cell00 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf={'aha:provision': purl00}))
            cell01 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf={'aha:provision': purl01}))
            cell02 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf={'aha:provision': purl02}))

            await cell01.sync()
            await cell02.sync()

            todo = s_common.todo('getCellInfo')
            items = [item async for item in cell00.callPeerApi(todo)]
            self.len(2, items)

    async def test_lib_aha_peer_genr(self):

        async with self.getTestAha() as aha:

            purl00 = await aha.addAhaSvcProv('0.cell')
            purl01 = await aha.addAhaSvcProv('1.cell')

            cell00 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf={'aha:provision': purl00}))
            cell01 = await aha.enter_context(self.getTestCell(s_test.TestCell00, conf={'aha:provision': purl01}))

            await cell01.sync()

            todo = s_common.todo('getNexusChanges', 0, wait=False)
            items = dict([item async for item in cell00.callPeerGenr(todo)])
            self.len(1, items)

            todo = s_common.todo('getNexusChanges', 0, wait=False)
            items = dict([item async for item in cell00.callPeerGenr(todo, timeout=2)])
            self.len(1, items)

    async def test_lib_aha_call_aha_peer_api_isactive(self):

        async with self.getTestAha() as aha0:

            conf = {'aha:provision': await aha0.addAhaSvcProv('00.cell')}
            cell00 = await aha0.enter_context(self.getTestCell(s_test.TestCell00, conf=conf))
            await aha0._waitAhaSvcOnline('00.cell...', timeout=10)

            conf = {'aha:provision': await aha0.addAhaSvcProv('01.cell')}
            cell01 = await aha0.enter_context(self.getTestCell(s_test.TestCell00, conf=conf))
            await aha0._waitAhaSvcOnline('00.cell...', timeout=10)

            await cell01.sync()

            # test active AHA peer
            todo = s_common.todo('getCellInfo')
            items = [item async for item in aha0.callAhaPeerApi(cell00.iden, todo, timeout=3)]
            self.len(2, items)
            self.sorteq([item[0] for item in items], ('00.cell.synapse', '01.cell.synapse'))

            todo = s_common.todo('getNexusChanges', 0, wait=False)
            items = dict([item async for item in aha0.callAhaPeerGenr(cell00.iden, todo, timeout=3)])
            self.sorteq(items.keys(), ('00.cell.synapse', '01.cell.synapse'))

            async with aha0.getLocalProxy() as proxy0:
                purl = await proxy0.addAhaClone('01.aha.loop.vertex.link', port=0)

            conf1 = {'clone': purl}
            async with self.getTestAha(conf=conf1) as aha1:

                await aha1.sync()

                self.eq(aha0.iden, aha1.iden)
                self.nn(aha1.conf.get('parent'))

                self.true(aha0.isactive)
                self.false(aha1.isactive)

                # test non-active AHA peer
                todo = s_common.todo('getCellInfo')
                items = [item async for item in aha1.callAhaPeerApi(cell00.iden, todo, timeout=3)]
                self.len(2, items)
                self.sorteq([item[0] for item in items], ('00.cell.synapse', '01.cell.synapse'))

                # the follower forwards to the leader and must not also fan out locally
                todo = s_common.todo('getNexusChanges', 0, wait=False)
                names0 = [n async for n, i in aha0.callAhaPeerGenr(cell00.iden, todo, timeout=3)]
                names1 = [n async for n, i in aha1.callAhaPeerGenr(cell00.iden, todo, timeout=3)]
                self.sorteq(set(names1), ('00.cell.synapse', '01.cell.synapse'))
                self.sorteq(names0, names1)

    async def test_aha_storm_svc_discovery(self):

        async with self.getTestAha() as aha:
            async with await s_base.Base.anit() as base:

                # a storm service capable cell advertises the feature. it is
                # registered before the cortex so the cortex discovers it from
                # the initial AHA service listing.
                svc = await base.enter_context(self.addSvcToAha(aha, '00.ahastormsvc', AhaStormSvcCell))
                self.eq('1.0.0', svc.features.get('stormservice'))

                core = await base.enter_context(self.addSvcToAha(aha, '00.cortex', s_cortex.Cortex))

                # a plain ( non storm service ) cell does not advertise the
                # feature and is not auto added by the cortex.
                testcell = await base.enter_context(self.addSvcToAha(aha, '00.testcell', s_test.TestCell00))
                self.notin('stormservice', testcell.features)

                # the cortex discovered the pre-existing storm service from the
                # initial service listing and added it as aha://<type>...
                ssvc = await self.waitCoreStormSvc(core, 'ahastormsvc')
                self.nn(ssvc)
                self.eq('ahastormsvc', ssvc.sdef.get('name'))
                self.eq('aha://ahastormsvc...', ssvc.sdef.get('url'))

                # a service is identified by its cell type, so it has no iden
                self.none(ssvc.sdef.get('iden'))

                # the auto added aha://<type>... url resolves to the running
                # service and its packages / commands are usable.
                self.true(await core.callStorm('return($lib.service.wait(ahastormsvc))'))
                self.stormIsInPrint('hello', await core.stormlist('ahastormsvc.hi'))

                # a storm service which registers AFTER the cortex is discovered
                # via a live svc:add topology update.
                svc2 = await base.enter_context(self.addSvcToAha(aha, '00.ahastormsvc2', AhaStormSvc2Cell))
                ssvc2 = await self.waitCoreStormSvc(core, 'ahastormsvc2')
                self.nn(ssvc2)
                self.eq('aha://ahastormsvc2...', ssvc2.sdef.get('url'))
                self.true(await core.callStorm('return($lib.service.wait(ahastormsvc2))'))
                self.stormIsInPrint('hello2', await core.stormlist('ahastormsvc2.hi'))

                # the non storm service cell was not added.
                self.none(core.getStormSvc('testcell00'))

                # re-discovery ( eg a reconnect / re-check-in ) is idempotent
                # and does not add a duplicate service.
                svccount = len(core.getStormSvcs())
                entry = {'info': {'type': 'ahastormsvc', 'features': {'stormservice': '1.0.0'}}}
                await core._addAhaStormSvc(entry)
                await core._onAhaStormSvc(('svc:add', {'entry': entry}))
                self.len(svccount, core.getStormSvcs())

    async def test_aha_storm_svc_discovery_guards(self):

        # a cortex with no AHA client still runs the discovery active coro,
        # which simply idles until fini.
        async with self.getTestCore() as core:

            self.none(core.ahaclient)

            # a topology message with no service entry is ignored.
            await core._onAhaStormSvc(('svc:add', {}))

            # a service which does not expose a storm service API is skipped.
            await core._addAhaStormSvc({'info': {'type': 'nope', 'features': {}}})
            self.none(core.getStormSvc('nope'))

            # a manually added service using the type as its name blocks the
            # automatic add so we never clobber operator configuration.
            await core.addStormSvc({'name': 'manual', 'url': 'tcp://127.0.0.1:1/svc'})
            await core._addAhaStormSvc({'info': {'type': 'manual', 'features': {'stormservice': '1.0.0'}}})
            self.notin('manual', core.ahastormsvcs)
            self.len(1, core.getStormSvcs())
