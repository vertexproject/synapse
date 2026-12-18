import http
import os
import ssl
import sys
import time
import base64
import signal
import socket
import asyncio
import hashlib
import logging
import zipfile
import collections
import multiprocessing

from unittest import mock

import cryptography.x509 as c_x509

import synapse.exc as s_exc
import synapse.axon as s_axon
import synapse.common as s_common
import synapse.cortex as s_cortex
import synapse.daemon as s_daemon
import synapse.telepath as s_telepath

import synapse.lib.aha as s_aha
import synapse.lib.base as s_base
import synapse.lib.cell as s_cell
import synapse.lib.coro as s_coro
import synapse.lib.link as s_link
import synapse.lib.const as s_const
import synapse.lib.nexus as s_nexus
import synapse.lib.certdir as s_certdir
import synapse.lib.logging as s_logging
import synapse.lib.msgpack as s_msgpack
import synapse.lib.schemas as s_schemas
import synapse.lib.version as s_version
import synapse.lib.jsonstor as s_jsonstor
import synapse.lib.lmdbslab as s_lmdbslab
import synapse.lib.provision as s_provision
import synapse.lib.platforms.linux as s_linux

import synapse.tools.service.backup as s_tools_backup

import synapse.tests.utils as s_t_utils

logger = logging.getLogger(__name__)

# Defective versions of spawned backup processes
def _sleeperProc(datasock, srcdir, logconf, info):
    time.sleep(3.0)

def _exiterProc(datasock, srcdir, logconf, info):
    with datasock.makefile('wb') as fd:
        fd.write(s_msgpack.en(('init', info)))
    datasock.close()
    sys.exit(1)

def _boomProc(datasock, srcdir, logconf, info):
    with datasock.makefile('wb') as fd:
        fd.write(s_msgpack.en(('init', info)))
        try:
            raise RuntimeError('boom')
        except RuntimeError as e:
            fd.write(s_msgpack.en(('err', s_common.excinfo(e))))
    datasock.close()

def _deadProc(datasock, srcdir, logconf, info):
    # exit without pinning (no 'init' message)
    datasock.close()

# Defective versions of the direct-to-caller (telepath handoff) backup process. These
# write telepath t2:yield frames to callersock and the capture handshake to ctrlsock.
def _sleeperProcHandoff(ctrlsock, callersock, srcdir, logconf, info):
    time.sleep(3.0)

def _deadProcHandoff(ctrlsock, callersock, srcdir, logconf, info):
    # exit without capturing (no 'captured' signal)
    ctrlsock.close()
    callersock.close()

def _exiterProcHandoff(ctrlsock, callersock, srcdir, logconf, info):
    # capture, emit an init item, then exit abnormally without a terminal frame
    with ctrlsock.makefile('wb') as fd:
        fd.write(s_msgpack.en(('captured', None)))
    with callersock.makefile('wb') as fd:
        fd.write(s_msgpack.en(('t2:yield', {'retn': (True, ('init', info))})))
    ctrlsock.close()
    callersock.close()
    sys.exit(1)

async def _waitHoldsZero(cell):
    # on the handoff path the leader releases its slab-file hold once it reaps the
    # subprocess, which can lag the client observing stream completion by a tick.
    for _ in range(1000):
        if cell.slabfileholds == 0:
            return True
        await asyncio.sleep(0.01)
    return False

def _boomProcHandoff(ctrlsock, callersock, srcdir, logconf, info):
    # capture, emit init, then surface an in-band err item plus the terminal frame
    with ctrlsock.makefile('wb') as fd:
        fd.write(s_msgpack.en(('captured', None)))
    with callersock.makefile('wb') as fd:
        fd.write(s_msgpack.en(('t2:yield', {'retn': (True, ('init', info))})))
        try:
            raise RuntimeError('boom')
        except RuntimeError as e:
            fd.write(s_msgpack.en(('t2:yield', {'retn': (True, ('err', s_common.excinfo(e)))})))
        fd.write(s_msgpack.en(('t2:yield', {'retn': None})))
    ctrlsock.close()
    callersock.close()

def _backupSleep(path, linkinfo):
    time.sleep(3.0)

async def _doEOFBackup(path):
    # This function has to be detected as an async generator
    if False:
        yield
    return

async def _iterBackupEOF(path, linkinfo):
    link = await s_link.fromspawn(linkinfo)
    await s_daemon.t2call(link, _doEOFBackup, (path,), {}, first=False)
    link.writer.write_eof()
    await link.fini()

def _backupEOF(path, linkinfo, logconf):
    asyncio.run(_iterBackupEOF(path, linkinfo))

def lock_target(dirn, evt1):  # pragma: no cover
    '''
    Function to make a cell in a directory and wait to be shut down.
    Used as a Process target for advisory locking tests.

    Args:
        dirn (str): Cell directory.
        evt1 (multiprocessing.Event): event to twiddle
    '''
    async def main():
        cell = await s_cell.Cell.anit(dirn)
        await cell.addSignalHandlers()
        evt1.set()
        await cell.waitfini(timeout=60)

    asyncio.run(main())
    sys.exit(137)

def reload_target(dirn, evt1, evt2):  # pragma: no cover
    '''
    Function to make a cell in a directory and wait to be shut down.
    Used as a Process target for reload SIGHUP locking tests.

    Args:
        dirn (str): Cell directory.
        evt1 (multiprocessing.Event): event to signal the cell is ready to receive sighup
        evt2 (multiprocessing.Event): event to signal the cell has been reset
    '''
    async def main():
        cell = await s_t_utils.ReloadCell.anit(dirn)
        await cell.addSignalHandlers()
        await cell.addTestReload()
        cell._reloadevt = evt2
        evt1.set()
        await cell.waitfini(timeout=60)

    asyncio.run(main())
    sys.exit(137)

class EchoAuthApi(s_cell.CellApi):

    def isadmin(self):
        return self.user.isAdmin()

    async def icando(self, *path):
        await self._reqUserAllowed(path)
        return True

    @s_cell.adminapi()
    async def adminOnly(self):
        return True

    @s_cell.adminapi(log=True)
    async def adminOnlyLog(self, arg1, arg2, **kwargs):
        return arg1, arg2, kwargs

class EchoAuth(s_cell.Cell):
    cellapi = EchoAuthApi
    # non-default commit / version
    COMMIT = 'mycommit'
    VERSION = '1.2.3'

    async def answer(self):
        return 42

    async def badanswer(self):
        raise s_exc.BadArg(mesg='ad hominem')

    async def stream(self, doraise=False):
        yield 1
        yield 2
        if doraise:
            raise s_exc.BadTime(mesg='call again later')

class CellWithoutType(s_cell.Cell):
    # Don't do this in a real cell. getCellType() is documented as a classmethod (its
    # default falls back to the class name, computable with no instance), so an override
    # must stay a classmethod too -- callers besides self.getCellType() (e.g.
    # _getUserAgentProd()) call it as cls.getCellType() during __anit__.
    @classmethod
    def getCellType(cls):
        return None

class CellTest(s_t_utils.SynTest):

    async def test_cell_nopoolapi(self):

        async def meth(self):
            return 1

        self.true(s_cell.nopoolapi(meth) is meth)
        self.true(meth._nopoolapi)

        names = ('getCellInfo', 'getCellRunId', 'isCellActive', 'getHealthCheck', 'ps', 'kill',
                 'getTasks', 'getTask', 'killTask')
        for name in names:
            self.true(getattr(s_cell.CellApi, name)._nopoolapi, msg=name)

        for name in ('put', 'puts', 'del_', 'dels', 'wget', 'upload'):
            self.true(getattr(s_axon.AxonApi, name)._nopoolapi, msg=name)

        self.true(s_cortex.CoreApi.getAxonUpload._nopoolapi)
        self.false(hasattr(s_axon.AxonApi.get, '_nopoolapi'))

    async def test_cell_fini_dmon_before_slab(self):

        # the dmon-drain fini is registered before _initCellSlab() boots the
        # slab, so it must tolerate fini() running before self.dmon even
        # exists ( eg a boot failure between the two ) rather than raising
        # AttributeError.
        realInitCellSlab = s_cell.Cell._initCellSlab

        async def boomInitCellSlab(self, readonly=False):
            await realInitCellSlab(self, readonly=readonly)
            raise s_exc.SynErr(mesg='boom')

        with mock.patch.object(s_cell.Cell, '_initCellSlab', boomInitCellSlab):
            with self.getTestDir() as dirn:
                with self.raises(s_exc.SynErr):
                    async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()):
                        pass  # pragma: no cover

    async def test_cell_prov_mcast_gates(self):

        secret = {'SYN_PROVISION_SECRET': 'test-provision-secret'}

        # a cell whose getCellType() returns None skips discovery
        with mock.patch.dict(os.environ, secret):
            with self.getTestDir() as dirn:
                async with await CellWithoutType.anit(dirn, conf=self.getCellConf()) as cell:
                    self.none(cell.conf.get('aha:provision'))

        with self.getTestDir() as dirn:

            # celltype set but the secret is unset, so discovery is skipped
            async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:

                self.none(cell.conf.get('aha:provision'))

                # an explicitly configured aha:provision short circuits discovery
                cell.conf['aha:provision'] = 'ssl://haha/deadb33f'
                with mock.patch.dict(os.environ, secret):
                    await cell._bootCellProvMcast()

                self.eq('ssl://haha/deadb33f', cell.conf.get('aha:provision'))

                # a non-inaugural boot ( cell.guid present ) skips discovery
                cell.conf.pop('aha:provision', None)
                with mock.patch.dict(os.environ, secret):
                    await cell._bootCellProvMcast()

                self.none(cell.conf.get('aha:provision'))

    async def test_cell_prov_mcast_failures(self):

        port = self._freeUdpPort()
        group = '239.192.11.1'
        secret = 'test-provision-secret'
        key = s_provision.deriveKey(secret)

        # the secret env wraps only the manual discovery calls so it does not
        # trigger ( and raise from ) discovery during the cell's inaugural anit.
        secretenv = {'SYN_PROVISION_SECRET': secret}
        hostenv = {'SYN_PROVISION_SECRET': secret, 'SYN_PROVISION_HOST': '127.0.0.1'}

        with mock.patch.object(s_provision, 'DEFAULT_MCAST_PORT', port), \
             mock.patch.object(s_provision, 'DEFAULT_MCAST_GROUP', group), \
             mock.patch.object(s_provision, 'MCAST_ATTEMPTS', 1):

            # an error response from AHA is raised as the named exception
            async with await s_provision.ProvCast.anit(key, port, group=group, listen=True) as srv:
                # fake leader: join the group so it receives the discovery request.
                srv.joinGroup()

                async def serve():
                    while not srv.isfini:
                        mesg, addr = await srv.recv()
                        srv.send({'type': 'retn', 'data': (False, ('BadArg', {'mesg': 'nope'}))}, addr)

                srv.schedCoro(serve())

                with self.getTestDir() as dirn:
                    async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:
                        os.unlink(s_common.genpath(dirn, 'cell.guid'))
                        with mock.patch.dict(os.environ, secretenv):
                            with self.raises(s_exc.BadArg):
                                await cell._bootCellProvMcast()
                        self.none(cell.conf.get('aha:provision'))

            # with no AHA responding, a single discovery pass returns None ( the
            # inaugural boot loop in _bootCellProvMcast retries such passes until
            # AHA replies rather than booting un-provisioned )
            with self.getTestDir() as dirn:
                async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:
                    mesg = {'type': 'service', 'data': {'type': cell.celltype}}
                    with mock.patch.dict(os.environ, secretenv):
                        self.none(await cell._runProvMcastDiscover(mesg))

            # SYN_PROVISION_HOST unicasts the request directly to a specific AHA host;
            # an unknown error name falls back to a generic SynErr
            async with await s_provision.ProvCast.anit(key, port, group=group, listen=True) as srv:
                # fake leader: join the group so it receives the discovery request.
                srv.joinGroup()

                requests = []

                async def replyerr():
                    while not srv.isfini:
                        mesg, addr = await srv.recv()
                        requests.append(mesg)
                        srv.send({'type': 'retn', 'data': (False, ('NopeErr', {'mesg': 'nope'}))}, addr)

                srv.schedCoro(replyerr())

                with self.getTestDir() as dirn:
                    async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:
                        os.unlink(s_common.genpath(dirn, 'cell.guid'))
                        with mock.patch.dict(os.environ, hostenv):
                            with self.raises(s_exc.SynErr):
                                await cell._bootCellProvMcast()

                        # the unicast request reached AHA and no url was adopted
                        self.gt(len(requests), 0)
                        self.eq('service', requests[-1].get('type'))
                        self.eq('testcell00', requests[-1]['data'].get('type'))
                        self.none(cell.conf.get('aha:provision'))

    async def test_cell_prov_mcast_wait(self):

        # a stand-in for _runProvMcastDiscover that returns a preset sequence of
        # results, tracking how many discovery passes were attempted.
        def mockdiscover(results):
            state = {'calls': 0}

            async def discover(mesg):
                indx = min(state['calls'], len(results) - 1)
                state['calls'] += 1
                return results[indx]

            return state, discover

        secretenv = {'SYN_PROVISION_SECRET': 'test-provision-secret'}

        with self.getTestDir() as dirn:
            async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:

                # treat this as an inaugural boot so discovery is attempted
                os.unlink(s_common.genpath(dirn, 'cell.guid'))

                # setting the secret declares that AHA must provision us: discovery
                # retries indefinitely until AHA responds ( logging a warning while
                # unresolved ) rather than ever booting un-provisioned, and then
                # adopts the minted provisioning url
                state, discover = mockdiscover([None, None, {'url': 'ssl://aha/deadb33f'}])
                with mock.patch.object(cell, '_runProvMcastDiscover', discover), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WARN_TIMEOUT', 0.0):
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        with mock.patch.dict(os.environ, secretenv):
                            await cell._bootCellProvMcast()
                        await stream.expect('waiting for the AHA service to appear')
                self.eq('ssl://aha/deadb33f', cell.conf.get('aha:provision'))
                self.gt(state['calls'], 1)

    async def test_cell_log_follower_wait(self):
        # PROV_FOLLOWER_WARN_TIMEOUT is in seconds; the anchor is a s_common.now() microsecond tick
        async with self.getTestCell() as cell:

            # a warning within the timeout is suppressed and the anchor is unchanged
            lastwarn = s_common.now() - 10 * s_const.second
            self.eq(lastwarn, cell._logFollowerWait(lastwarn, 'waiting'))

            # once the timeout has elapsed the warning is logged and the anchor advances
            lastwarn = s_common.now() - (s_cell.PROV_FOLLOWER_WARN_TIMEOUT + 1) * s_const.second
            with self.getLoggerStream('synapse.lib.cell') as stream:
                self.gt(cell._logFollowerWait(lastwarn, 'waiting'), lastwarn)
                await stream.expect('waiting')

    async def test_cell_req_aha_servers(self):

        with self.getTestDir() as dirn:
            async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:

                # with no aha:servers configured, the helper refuses to proceed
                self.none(cell.conf.get('aha:servers'))
                with self.raises(s_exc.NeedConfValu):
                    cell._reqAhaServers()

                # with aha:servers configured, it returns without raising
                cell.conf['aha:servers'] = ('ssl://aha00.synapse',)
                cell._reqAhaServers()

    def _freeUdpPort(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('', 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    async def test_cell_readonly_and_pulse(self):
        '''
        A readonly cell shares a writer's dirn: it opens its storage readonly,
        binds neither the shared local sock nor external listeners, and follows
        the leader's nexus-log rotation rather than rotating the shared files
        itself. A writable cell binds its dmon listeners only once.
        '''
        with self.getTestDir() as dirn:

            # a writer creates the dirn (so the readonly opener has files to
            # attach to) and listens so sockaddr is set.
            conf = {'dmon:listen': 'tcp://127.0.0.1:0/'}
            async with await s_cell.Cell.anit(dirn, conf=conf) as cell:

                # binding the dmon listeners again is a no-op (sockaddr is set)
                self.nn(cell.sockaddr)
                await cell._bindDmonListen()

            # reopen the same dirn readonly
            async with await s_cell.Cell.anit(dirn, readonly=True) as cell:

                self.true(cell.readonly)

                # storage opened readonly, and neither the local sock nor the
                # external listeners were bound (those belong to the writer)
                self.true(cell.drive_slab.readonly)
                self.none(cell.sockaddr)

                # _bindLocalSock is a no-op on a readonly cell
                await cell._bindLocalSock()
                self.false(cell._localsockbound)

                # a readonly cell follows the leader's nexslog:rotate by adopting
                # the new tail slab (the offset after the rotate event) rather
                # than rotating the shared files itself.
                calls = []

                async def _setTailSlab(indx):
                    calls.append(indx)

                with mock.patch.object(cell.nexsroot.nexslog, 'setTailSlab', _setTailSlab):
                    self.none(await cell._rotateNexsLog(nexsitem=(41, None)))

                self.eq([42], calls)

                # a readonly cell has no write txn to commit, so syncCellSlab returns
                # without touching the slab (or taking nexslock to do it).
                async def _boom():
                    raise s_exc.SynErr(mesg='must not sync a readonly slab')

                with mock.patch.object(cell.slab, 'sync', _boom):
                    self.none(await cell.syncCellSlab())

    async def test_cell_commitpulse_base(self):
        # every cell commits its dirty slabs per nexus transaction, so its slabs opt out
        # of the periodic pulse and _eat hands each committed offset to setPulseIndx.
        async with self.getTestCell() as cell:

            # the slabs opened through Cell._initSlabFile opt out of the timed pulse
            self.false(cell.slab.commitpulse)
            self.false(cell.drive_slab.commitpulse)
            self.false(cell.nexsroot.nexsslab.commitpulse)

            # as does the nexus log itself, which _eat commits before the state slabs
            self.false(cell.nexsroot.nexslog.tailslab.commitpulse)

            # with nothing pulsing, the periodic sync loop is never even started
            self.none(s_lmdbslab.Slab.synctask)

            offsets = []
            cell.nexsroot.setPulseIndx = offsets.append

            # a nexus write (addUser) is committed and pulsed before it returns
            await cell.auth.addUser('bob')

            offs = await cell.getNexsIndx() - 1
            self.isin(offs, offsets)
            self.eq(offsets, sorted(offsets))

            # the write is durable without any timer having run
            self.false(cell.slab.dirty)

            # nexs:indx is buffered, and the commit which ends the transaction flushes it
            nexshot = cell.nexsroot.nexshot
            self.len(0, nexshot.dirty)
            self.eq(await cell.getNexsIndx(), nexshot.getFresh('nexs:indx'))

    async def test_cell_synccellslab_holds_nexslock(self):
        # syncCellSlab callers run concurrently with _eat (the AHA registration loop is a
        # scheduled coro), and _eat applies a handler before committing the log entry
        # describing it. A commit landing in that window would make state durable ahead of
        # its log entry, so syncCellSlab takes nexslock the same way _eat does.
        async with self.getTestCell(conf={'nexslog:en': True}) as cell:

            inhandler = asyncio.Event()
            release = asyncio.Event()

            realfunc, passitem = cell._nexshands['meta:set']

            async def _setMeta(self, name, valu):
                retn = await realfunc(self, name, valu)
                # stall where a real handler would await, after mutating the cell slab
                inhandler.set()
                await release.wait()
                return retn

            cell._nexshands['meta:set'] = (_setMeta, passitem)

            try:
                task = cell.schedCoro(cell.setMeta('hehe', 'haha'))

                await asyncio.wait_for(inhandler.wait(), timeout=10)

                # the handler has applied but neither slab has committed
                self.true(cell.slab.dirty)
                self.true(cell.nexsroot.nexslog.tailslab.dirty)

                synctask = cell.schedCoro(cell.syncCellSlab())

                # it must block on nexslock rather than commit the applied state
                await asyncio.sleep(0.2)
                self.false(synctask.done())
                self.true(cell.slab.dirty)

                release.set()

                await asyncio.wait_for(task, timeout=10)
                await asyncio.wait_for(synctask, timeout=10)

            finally:
                cell._nexshands['meta:set'] = (realfunc, passitem)

            self.false(cell.slab.dirty)

    async def test_cell_initcellvers(self):
        # a version stamp is deliberately not a nexus event, so _eat will not commit it
        # and the timed pulse skips the cell slab. initCellVers must sync it itself.
        async with self.getTestCell() as cell:

            # an inaugural cell is stamped with the number of updates, without
            # running any of them
            await cell.initCellVers('woot:storage', (self.fail, self.fail, self.fail))

            self.eq(3, cell.cellvers.get('woot:storage'))

            # read it back from the committed slab rather than the SafeKeyVal cache
            self.false(cell.slab.dirty)
            self.eq(3, s_msgpack.un(cell.slab.get(b'woot:storage', db=cell.cellvers.valudb)))

            # a name with no updates yet is version 0
            await cell.initCellVers('newp:storage')
            self.eq(0, cell.cellvers.get('newp:storage'))

    async def test_cell_initcellvers_updates(self):
        # a cell which is not inaugural runs the updates newer than its stored version
        with self.getTestDir() as dirn:

            async with self.getTestCell(dirn=dirn) as cell:
                pass

            async with self.getTestCell(dirn=dirn) as cell:

                calls = []

                async def updone():
                    calls.append(1)

                async def updtwo():
                    calls.append(2)

                # a cell which has never been stamped reads as 0 and runs everything
                await cell.initCellVers('woot:storage', (updone, updtwo))

                self.eq([1, 2], calls)
                self.eq(2, cell.cellvers.get('woot:storage'))
                self.false(cell.slab.dirty)

                # appending an update runs only the new one
                calls.clear()

                async def updthree():
                    calls.append(3)

                await cell.initCellVers('woot:storage', (self.fail, self.fail, updthree))

                self.eq([3], calls)
                self.eq(3, cell.cellvers.get('woot:storage'))

                # with nothing to do the version is untouched and no commit is needed
                await cell.initCellVers('woot:storage', (self.fail, self.fail, self.fail))
                self.eq(3, cell.cellvers.get('woot:storage'))

                # a cell written by a newer release has updates this one does not
                with self.raises(s_exc.BadStorageVersion) as cexc:
                    await cell.initCellVers('woot:storage', (self.fail, self.fail))

                self.isin('Got woot:storage version 3.  Expected 2.', cexc.exception.get('mesg'))
                self.eq(3, cexc.exception.get('vers'))

    async def test_prov_request_schema(self):

        # both request types validate
        s_schemas.reqValidProvRequest({'type': 'service', 'data': {'type': 'cortex'}})
        s_schemas.reqValidProvRequest({'type': 'aha', 'data': {'host': 'aha01.foo'}})
        s_schemas.reqValidProvRequest({'type': 'aha', 'data': {'host': 'aha01.foo', 'port': 27492}})

        # cross-typed data, unknown types, extra keys and missing required keys are rejected
        for bad in (
            {'type': 'service', 'data': {'host': 'x'}},
            {'type': 'aha', 'data': {'type': 'cortex'}},
            {'type': 'newp', 'data': {'type': 'x'}},
            {'type': 'aha', 'data': {'host': 'x', 'extra': 1}},
            {'type': 'aha', 'data': {}},
        ):
            with self.raises(s_exc.SchemaViolation):
                s_schemas.reqValidProvRequest(bad)

    async def test_cell_boot_parent_follower(self):

        svcdef = {'name': '00.testcell00.synapse', 'info': {'iden': 'aaa'}}

        class FakeAhaProxy:
            def __init__(self, results):
                self.results = results
                self.calls = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def getAhaSvcByType(self, celltype, **kwargs):
                self.calls += 1
                indx = min(self.calls - 1, len(self.results) - 1)
                return self.results[indx]

        def mockopen(results, failopens=0, dead=()):
            proxy = FakeAhaProxy(results)
            proxy.urls = []
            state = {'opens': 0}

            async def openurl(url, **kwargs):
                state['opens'] += 1
                proxy.urls.append(url)

                if state['opens'] <= failopens or url in dead:
                    raise ConnectionError('nope')

                return proxy

            return proxy, openurl

        follower = {'SYN_PROVISION_FOLLOWER': '1'}
        notfollower = {'SYN_PROVISION_FOLLOWER': '0'}

        with self.getTestDir() as dirn:
            async with await s_t_utils.TestCell00.anit(dirn, conf=self.getCellConf()) as cell:

                # no follower + no aha:servers -> fresh boot
                self.none(await cell._getBootParentUrl())

                # an explicit parent always wins
                cell.conf['parent'] = 'aha://leader...'
                self.eq('aha://leader...', await cell._getBootParentUrl())
                cell.conf.pop('parent', None)

                # follower + no aha:servers -> fatal
                with mock.patch.dict(os.environ, follower):
                    with self.raises(s_exc.FatalErr):
                        await cell._getBootParentUrl()

                # SYN_PROVISION_FOLLOWER=0 is envbool-false -> treated as not a
                # follower, so no aha:servers is a fresh boot rather than fatal
                with mock.patch.dict(os.environ, notfollower):
                    self.none(await cell._getBootParentUrl())

                cell.conf['aha:servers'] = ('ssl://aha00.synapse',)

                # not follower + leader present -> clone url
                proxy, openurl = mockopen([svcdef])
                with mock.patch.object(s_telepath, 'openurl', openurl):
                    self.eq('aha://testcell00...', await cell._getBootParentUrl())

                # not follower + no leader -> fresh boot
                proxy, openurl = mockopen([None])
                with mock.patch.object(s_telepath, 'openurl', openurl):
                    self.none(await cell._getBootParentUrl())

                # follower + leader present immediately -> clone url ( single poll )
                proxy, openurl = mockopen([svcdef])
                with mock.patch.object(s_telepath, 'openurl', openurl):
                    with mock.patch.dict(os.environ, follower):
                        self.eq('aha://testcell00...', await cell._getBootParentUrl())
                self.eq(1, proxy.calls)

                # follower + leader appears after polling -> clone url ( >1 poll );
                # the warn timeout has not elapsed so no warning is logged
                proxy, openurl = mockopen([None, None, svcdef])
                with mock.patch.object(s_telepath, 'openurl', openurl), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WAIT_INTERVAL', 0.0):
                    with mock.patch.dict(os.environ, follower):
                        self.eq('aha://testcell00...', await cell._getBootParentUrl())
                self.gt(proxy.calls, 1)

                # a warning is logged while the leader remains unresolved
                proxy, openurl = mockopen([None, svcdef])
                with mock.patch.object(s_telepath, 'openurl', openurl), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WAIT_INTERVAL', 0.0), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WARN_TIMEOUT', 0.0):
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        with mock.patch.dict(os.environ, follower):
                            self.eq('aha://testcell00...', await cell._getBootParentUrl())
                        await stream.expect('no leader has registered')

                # follower + transient AHA connection error is retried until resolved
                proxy, openurl = mockopen([svcdef], failopens=1)
                with mock.patch.object(s_telepath, 'openurl', openurl), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WAIT_INTERVAL', 0.0), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WARN_TIMEOUT', 0.0):
                    with mock.patch.dict(os.environ, follower):
                        self.eq('aha://testcell00...', await cell._getBootParentUrl())

                # a dead first aha:servers url falls through to the next one
                deadurl = 'ssl://dead.synapse'
                cell.conf['aha:servers'] = (deadurl, 'ssl://aha00.synapse')

                proxy, openurl = mockopen([svcdef], dead=(deadurl,))
                with mock.patch.object(s_telepath, 'openurl', openurl):
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        self.eq('aha://testcell00...', await cell._getBootParentUrl())
                        await stream.expect('Unable to query AHA server ssl://dead.synapse')
                self.eq([deadurl, 'ssl://aha00.synapse'], proxy.urls)

                # an AHA server with no leader is an answer: later urls are not tried
                proxy, openurl = mockopen([None])
                with mock.patch.object(s_telepath, 'openurl', openurl):
                    self.none(await cell._getBootParentUrl())
                self.eq([deadurl], proxy.urls)

                # every aha:servers url unreachable -> the last error is raised
                proxy, openurl = mockopen([svcdef], dead=cell.conf['aha:servers'])
                with mock.patch.object(s_telepath, 'openurl', openurl):
                    with self.raises(ConnectionError):
                        await cell._getBootParentUrl()
                self.eq(list(cell.conf['aha:servers']), proxy.urls)

                # follower + dead first aha:servers url rotates to the next one
                proxy, openurl = mockopen([None, svcdef], dead=(deadurl,))
                with mock.patch.object(s_telepath, 'openurl', openurl), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WAIT_INTERVAL', 0.0):
                    with mock.patch.dict(os.environ, follower):
                        self.eq('aha://testcell00...', await cell._getBootParentUrl())
                self.eq([deadurl, 'ssl://aha00.synapse'], proxy.urls)
                self.eq(2, proxy.calls)

                # follower + every url dead cycles back to the first url
                proxy, openurl = mockopen([svcdef], failopens=3)
                with mock.patch.object(s_telepath, 'openurl', openurl), \
                     mock.patch.object(s_cell, 'PROV_FOLLOWER_WAIT_INTERVAL', 0.0):
                    with mock.patch.dict(os.environ, follower):
                        self.eq('aha://testcell00...', await cell._getBootParentUrl())
                self.eq([deadurl, 'ssl://aha00.synapse', deadurl, 'ssl://aha00.synapse'], proxy.urls)

    async def test_cell_getLocalUrl(self):
        with self.getTestDir() as dirn:
            async with self.getTestCell(dirn=dirn) as cell:
                url = cell.getLocalUrl()
                self.eq(url, f'cell://root@{dirn}')

                url = cell.getLocalUrl(share='*/layer')
                self.eq(url, f'cell://root@{dirn}:*/layer')

                url = cell.getLocalUrl(user='lowuser', share='*/view')
                self.eq(url, f'cell://lowuser@{dirn}:*/view')

    async def test_cell_auth(self):

        with self.getTestDir() as dirn:

            async with await EchoAuth.anit(dirn) as echo:

                echo.dmon.share('echo00', echo)
                root = await echo.auth.getUserByName('root')
                await root.setPasswd('secretsauce')

                self.eq('root', echo.getUserName(root.iden))
                self.eq('<unknown>', echo.getUserName('derp'))

                host, port = await echo.dmon.listen('tcp://127.0.0.1:0/')

                url = f'tcp://127.0.0.1:{port}/echo00'
                with self.raises(s_exc.AuthDeny):
                    await s_telepath.openurl(url)

                url = f'tcp://fake@127.0.0.1:{port}/echo00'
                with self.raises(s_exc.NoSuchUser):
                    await s_telepath.openurl(url)

                url = f'tcp://root@127.0.0.1:{port}/echo00'
                with self.raises(s_exc.AuthDeny):
                    await s_telepath.openurl(url)

                url = f'tcp://root:newpnewp@127.0.0.1:{port}/echo00'
                with self.raises(s_exc.AuthDeny):
                    await s_telepath.openurl(url)

                root_url = f'tcp://root:secretsauce@127.0.0.1:{port}/echo00'
                async with await s_telepath.openurl(root_url) as proxy:
                    self.true(await proxy.isadmin())
                    self.true(await proxy.allowed(('hehe', 'haha')))

                    # Auth data is reflected in the Dmon session
                    resp = await proxy.getDmonSessions()
                    self.len(1, resp)
                    info = resp[0]
                    self.eq(info.get('items'), {None: 'synapse.tests.test_lib_cell.EchoAuthApi'})
                    self.eq(info.get('user').get('name'), 'root')
                    self.eq(info.get('user').get('iden'), root.iden)

                    # @adminApi methods are allowed
                    self.true(await proxy.adminOnly())
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        self.eq(await proxy.adminOnlyLog(1, 2, three=4), (1, 2, {'three': 4}))
                        mesg = "Executing [EchoAuthApi.adminOnlyLog] as [root] with args [(1, 2)[{'three': 4}]"
                        await stream.expect('Admin API invoked', timeout=10)
                    msgs = stream.jsonlines()
                    self.len(1, msgs)
                    self.eq('EchoAuthApi.adminOnlyLog', msgs[0]['params'].get('func'))

                visi = await echo.auth.addUser('visi')
                await visi.setPasswd('foo')
                await visi.addRule((True, ('foo', 'bar')))
                testrole = await echo.auth.addRole('testrole')
                await echo.auth.addRole('privrole')
                await visi.grant(testrole.iden)

                visi_url = f'tcp://visi:foo@127.0.0.1:{port}/echo00'
                async with await s_telepath.openurl(visi_url) as proxy:  # type: EchoAuthApi
                    self.true(await proxy.allowed(('foo', 'bar')))
                    self.false(await proxy.isadmin())
                    self.false(await proxy.allowed(('hehe', 'haha')))

                    # User can get authinfo data for themselves and their roles
                    uatm = await proxy.getUserInfo('visi')
                    self.eq(uatm.get('name'), 'visi')
                    self.eq(uatm.get('iden'), visi.iden)
                    self.eq(uatm.get('roles'), ('all', 'testrole'))
                    self.eq(uatm.get('rules'), ((True, ('foo', 'bar')),))
                    ratm = await proxy.getRoleInfo('testrole')
                    self.eq(ratm.get('name'), 'testrole')
                    self.eq(ratm.get('iden'), testrole.iden)

                    with self.raises(s_exc.NoSuchUser):
                        await proxy.getUserInfo('newp')

                    # @adminApi methods are not allowed
                    with self.raises(s_exc.AuthDeny) as cm:
                        await proxy.adminOnly()
                    self.eq(cm.exception.get('mesg'), 'User is not an admin [visi]')
                    self.eq(cm.exception.get('user'), visi.iden)
                    self.eq(cm.exception.get('username'), visi.name)
                    with self.raises(s_exc.AuthDeny) as cm:
                        await proxy.adminOnlyLog(1, 2, three=4)

                    # User cannot get authinfo for other items since they are
                    # not an admin or do not have those roles.
                    with self.raises(s_exc.AuthDeny):
                        await proxy.getUserInfo('root')

                    with self.raises(s_exc.AuthDeny):
                        await proxy.getRoleInfo('privrole')

                    # Basic auth checks
                    self.true(await proxy.icando('foo', 'bar'))
                    with self.raises(s_exc.AuthDeny):
                        await proxy.icando('foo', 'newp')

                    # visi user can change visi user pass
                    await proxy.setUserPasswd(visi.iden, 'foobar')
                    # non admin visi user cannot change root user pass
                    with self.raises(s_exc.AuthDeny):
                        await proxy.setUserPasswd(echo.auth.rootuser.iden, 'coolstorybro')
                    # cannot change a password for a non existent user
                    with self.raises(s_exc.NoSuchUser):
                        await proxy.setUserPasswd('newp', 'new[')

                # onepass support in the cell
                async with await s_telepath.openurl(root_url) as proxy:
                    onep = await proxy.genUserOnepass(visi.iden)

                onep_url = f'tcp://visi:{onep}@127.0.0.1:{port}/echo00'
                async with await s_telepath.openurl(onep_url) as proxy:  # type: EchoAuthApi
                    udef = await proxy.getCellUser()
                    self.eq(visi.iden, udef.get('iden'))

                with self.raises(s_exc.AuthDeny):
                    async with await s_telepath.openurl(onep_url) as proxy:  # type: EchoAuthApi
                        pass

                # setRoles() allows arbitrary role ordering
                extra_role = await echo.auth.addRole('extrarole')
                await visi.setRoles((extra_role.iden, testrole.iden, echo.auth.allrole.iden))
                visi_url = f'tcp://visi:foobar@127.0.0.1:{port}/echo00'
                async with await s_telepath.openurl(visi_url) as proxy:  # type: EchoAuthApi
                    uatm = await proxy.getUserInfo('visi')
                    self.eq(uatm.get('roles'), ('extrarole', 'testrole', 'all',))

                    # setRoles are wholesale replacements
                    await visi.setRoles((echo.auth.allrole.iden, testrole.iden))
                    uatm = await proxy.getUserInfo('visi')
                    self.eq(uatm.get('roles'), ('all', 'testrole'))

                # coverage test - nops short circuit
                await visi.setRoles((echo.auth.allrole.iden, testrole.iden))

                # grants must have the allrole in place
                with self.raises(s_exc.BadArg):
                    await visi.setRoles((extra_role.iden, testrole.iden))

                # New password works
                visi_url = f'tcp://visi:foobar@127.0.0.1:{port}/echo00'
                async with await s_telepath.openurl(visi_url) as proxy:  # type: EchoAuthApi
                    info = await proxy.getCellUser()
                    self.eq(info.get('name'), 'visi')

                async with await s_telepath.openurl(root_url) as proxy:  # type: EchoAuthApi

                    # root user can change visi user pass
                    await proxy.setUserPasswd(visi.iden, 'foo')
                    visi_url = f'tcp://visi:foo@127.0.0.1:{port}/echo00'

                    await proxy.setUserLocked(visi.iden, True)
                    info = await proxy.getUserInfo('visi')
                    self.true(info.get('locked'))
                    with self.raises(s_exc.AuthDeny):
                        await s_telepath.openurl(visi_url)

                    await proxy.setUserLocked(visi.iden, False)
                    info = await proxy.getUserInfo('visi')
                    self.false(info.get('locked'))
                    async with await s_telepath.openurl(visi_url) as visi_proxy:
                        self.false(await visi_proxy.isadmin())

                async with await s_telepath.openurl(root_url) as proxy:  # type: EchoAuthApi

                    with self.raises(s_exc.NoSuchUser):
                        await proxy.setUserArchived('newp', True)

                    await proxy.setUserArchived(visi.iden, True)
                    info = await proxy.getUserInfo('visi')
                    self.true(info.get('archived'))
                    self.true(info.get('locked'))
                    users = await proxy.getAuthUsers()
                    self.len(1, users)
                    users = await proxy.getAuthUsers(archived=True)
                    self.len(2, users)
                    with self.raises(s_exc.AuthDeny):
                        await s_telepath.openurl(visi_url)

                    await proxy.setUserArchived(visi.iden, False)
                    info = await proxy.getUserInfo('visi')
                    self.false(info.get('archived'))
                    self.true(info.get('locked'))
                    users = await proxy.getAuthUsers(archived=True)
                    self.len(2, users)

                    with self.raises(s_exc.AuthDeny):
                        await s_telepath.openurl(visi_url)

                # Ensure we can delete a rule by its item and index position
                async with echo.getLocalProxy() as proxy:  # type: EchoAuthApi
                    rule = (True, ('foo', 'bar'))
                    self.isin(rule, visi.info.get('rules'))
                    await proxy.delUserRule(visi.iden, rule)
                    self.notin(rule, visi.info.get('rules'))
                    # Removing a non-existing rule by *rule* has no consequence
                    await proxy.delUserRule(visi.iden, rule)

                self.eq(echo.getDmonUser(), echo.auth.rootuser.iden)

                with self.raises(s_exc.NeedConfValu):
                    await echo.reqAhaProxy()

    async def test_cell_unix_sock(self):

        async with self.getTestCore() as core:
            # This directs the connection through the cell:// handler.
            async with core.getLocalProxy() as prox:
                user = await prox.getCellUser()
                self.eq('root', user.get('name'))
                self.true(await prox.isCellActive())

            with self.raises(s_exc.NoSuchUser):
                url = f'cell://{core.dirn}/?user=newp'
                async with await s_telepath.openurl(url) as prox:
                    pass

        # Explicit use of the unix:// handler
        async with self.getTestCore() as core:
            dirn = core.dirn
            url = f'unix://{dirn}/sock:cortex'
            async with await s_telepath.openurl(url) as prox:
                user = await prox.getCellUser()
                self.eq('root', user.get('name'))
                iden = await prox.getCellIden()

            url = f'unix://{dirn}/sock:*'
            async with await s_telepath.openurl(url) as prox:
                self.eq(iden, await prox.getCellIden())

    async def test_cell_authpasswd(self):
        conf = {
            'auth:passwd': 'cottoncandy',
        }
        pconf = {'user': 'root', 'passwd': 'cottoncandy'}

        with self.getTestDir() as dirn:

            s_common.yamlsave(conf, dirn, 'cell.yaml')
            async with await EchoAuth.anit(dirn) as echo:

                # start a regular network listener so we can auth
                host, port = await echo.dmon.listen('tcp://127.0.0.1:0/')
                async with await s_telepath.openurl(f'tcp://127.0.0.1:{port}/', **pconf) as proxy:

                    self.true(await proxy.isadmin())
                    self.true(await proxy.allowed(('hehe', 'haha')))

                url = f'tcp://root@127.0.0.1:{port}/'
                with self.raises(s_exc.AuthDeny):
                    await s_telepath.openurl(url)

            os.unlink(s_common.genpath(dirn, 'cell.yaml'))
            # Pass the auth data in via conf directly
            async with await EchoAuth.anit(dirn,
                                           conf={'auth:passwd': 'pennywise'}) as echo:

                # start a regular network listener so we can auth
                host, port = await echo.dmon.listen('tcp://127.0.0.1:0/')
                url = f'tcp://root:pennywise@127.0.0.1:{port}/'
                async with await s_telepath.openurl(url) as proxy:

                    self.true(await proxy.isadmin())
                    self.true(await proxy.allowed(('hehe', 'haha')))

        # Ensure the cell and its auth have been fini'd
        self.true(echo.isfini)
        self.true(echo.auth.isfini)

    async def test_cell_userapi(self):

        async with self.getTestCore() as core:
            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')
            await visi.addRule((True, ('foo', 'bar')))

            async with core.getLocalProxy() as proxy:

                self.none(await proxy.tryUserPasswd('newpnewp', 'newp'))
                self.none(await proxy.tryUserPasswd('visi', 'newp'))
                udef = await proxy.tryUserPasswd('visi', 'secret')
                self.eq(visi.iden, udef['iden'])

                self.true(await proxy.isUserAllowed(visi.iden, ('foo', 'bar')))
                self.false(await proxy.isUserAllowed(visi.iden, ('hehe', 'haha')))
                self.false(await proxy.isUserAllowed('newpnewp', ('hehe', 'haha')))
                self.false(await proxy.isRoleAllowed('newpnewp', ('foo', 'bar')))

                await proxy.setUserProfInfo(visi.iden, 'hehe', 'haha')
                self.eq('haha', await proxy.getUserProfInfo(visi.iden, 'hehe'))
                await proxy.setUserProfInfo(visi.iden, 'woah', 'dude')
                self.eq('haha', (await proxy.getUserProfile(visi.iden))['hehe'])
                self.eq('haha', await proxy.popUserProfInfo(visi.iden, 'hehe'))
                self.eq('newp', await proxy.popUserProfInfo(visi.iden, 'hehe', default='newp'))
                self.eq({'woah': 'dude'}, await proxy.getUserProfile(visi.iden))

                iden = s_common.guid(('foo', 101))
                udef = await proxy.addUser('foo', iden=iden)
                self.eq(udef.get('iden'), iden)

    async def test_longpath(self):
        # This is similar to the DaemonTest::test_unixsock_longpath
        # but exercises the long-path failure inside of the cell's daemon
        # instead.
        with self.getTestDir() as dirn:
            extrapath = s_const.UNIX_SOCKET_PATH_MAX * 'A'
            longdirn = s_common.genpath(dirn, extrapath)
            with self.getLoggerStream('synapse.lib.cell') as stream:
                async with self.getTestCell(s_cell.Cell, dirn=longdirn) as cell:
                    self.none(cell.dmon.addr)
                await stream.expect('LOCAL UNIX SOCKET WILL BE UNAVAILABLE', timeout=1)

    async def test_cell_setuser(self):

        async with self.getTestCell(s_cell.Cell) as cell:

            async with cell.getLocalProxy() as prox:

                self.eq('root', (await prox.getCellUser())['name'])
                snfo = await prox.getDmonSessions()
                self.len(1, snfo)
                self.eq(snfo[0].get('user').get('name'), 'root')

                with self.raises(s_exc.NoSuchUser):
                    await prox.setCellUser(s_common.guid())

                visi = await prox.addUser('visi')
                visiiden = visi.get('iden')

                self.true(await prox.setCellUser(visiiden))
                self.eq('visi', (await prox.getCellUser())['name'])

                # setCellUser propagates his change to the Daemon Sess object.
                # But we have to use the daemon directly to get that info
                snfo = await cell.dmon.getSessInfo()
                self.len(1, snfo)
                self.eq(snfo[0].get('user').get('name'), 'visi')

                with self.raises(s_exc.AuthDeny):
                    await prox.setCellUser(s_common.guid())

            # Cannot change to a locked user
            await cell.setUserLocked(visiiden, True)
            async with cell.getLocalProxy() as prox:
                with self.raises(s_exc.AuthDeny):
                    await prox.setCellUser(visiiden)

    async def test_cell_deluser_held(self):

        # an open link that resolved the user before the delete must fail
        # closed afterwards, at least as it would when locked
        async with self.getTestCell(s_cell.Cell) as cell:

            adm = await cell.auth.addUser('adm')
            await adm.setAdmin(True)

            visi = await cell.auth.addUser('visi')
            await visi.addRule((True, ('health',)))

            async with cell.getLocalProxy(user='adm') as asadm, cell.getLocalProxy(user='visi') as asvisi:

                self.nn(await asadm.getCellUser())
                self.nn(await asvisi.getHealthCheck())

                await cell.auth.delUser(adm.iden)
                await cell.auth.delUser(visi.iden)

                with self.raises(s_exc.AuthDeny):
                    await asadm.addUser('newp')

                with self.raises(s_exc.AuthDeny):
                    await asadm.setCellUser(cell.auth.rootuser.iden)

                with self.raises(s_exc.AuthDeny):
                    await asvisi.getHealthCheck()

            self.none(await cell.auth.getUserByName('newp'))

    async def test_cell_getinfo(self):
        async with self.getTestCore() as cell:
            cell.COMMIT = 'mycommit'
            cell.VERSION = '1.2.3'

            cell.features.update({
                'testvalu': 2
            })

            http_info = []
            host, port = await cell.addHttpsPort(0)
            http_info.append({'host': host, 'port': port})
            host, port = await cell.addHttpsPort(0, host='127.0.0.1')
            http_info.append({'host': host, 'port': port})

            async with cell.getLocalProxy() as prox:
                info = await prox.getCellInfo()
                # Cell information
                cnfo = info.get('cell')
                nxfo = cnfo.get('nexus')
                snfo = info.get('synapse')
                self.eq(cnfo.get('commit'), 'mycommit')
                self.eq(cnfo.get('version'), '1.2.3')
                self.eq(cnfo.get('type'), 'cortex')
                self.true(cnfo.get('active'))
                self.none(cnfo.get('parent', True))
                # Nexus info
                self.ge(nxfo.get('indx'), 0)
                self.false(nxfo.get('uplink:ready'))
                self.true(nxfo.get('ready'))
                self.false(nxfo.get('readonly'))
                self.eq(nxfo.get('holds'), [])

                # A Cortex populated cellvers
                self.isin('cortex:defaults', cnfo.get('cellvers', {}))

                self.eq(info.get('features'), cell.features)
                self.eq(info.get('features', {}).get('testvalu'), 2)

                self.none(info.get('optimized'))

                # Defaults aha data is
                self.eq(cnfo.get('aha'), {'name': None, 'network': None})

                # Synapse information
                self.eq(snfo.get('version'), s_version.version)
                self.eq(snfo.get('version'), s_version.version),
                self.eq(snfo.get('commit'), s_version.commit)

                netw = cnfo.get('network')
                https = netw.get('https')
                self.eq(https, http_info)

                # Write hold information is reflected through cell info
                await cell.nexsroot.addWriteHold('boop')
                await cell.nexsroot.addWriteHold('beep')
                info = await prox.getCellInfo()
                nxfo = info.get('cell').get('nexus')
                self.true(nxfo.get('readonly'))
                self.eq(nxfo.get('holds'), [{'reason': 'beep'}, {'reason': 'boop'}])

                await cell.nexsroot.delWriteHold('boop')
                await cell.nexsroot.delWriteHold('beep')
                info = await prox.getCellInfo()
                nxfo = info.get('cell').get('nexus')
                self.false(nxfo.get('readonly'))
                self.eq(nxfo.get('holds'), [])

        # Mirrors & ready flags
        async with self.getTestAha() as aha:  # type: s_aha.AhaCell

            with self.getTestDir() as dirn:
                cdr0 = s_common.genpath(dirn, 'cell00')
                cdr1 = s_common.genpath(dirn, 'cell01')
                cell00 = await aha.enter_context(self.addSvcToAha(aha, '00.cell', EchoAuth,
                                                                  dirn=cdr0))  # type: EchoAuth
                # Ensure we have a nexus transaction
                await cell00.sync()
                cell01 = await aha.enter_context(self.addSvcToAha(aha, '01.cell', EchoAuth,
                                                                  dirn=cdr1))  # type: EchoAuth

                self.true(await asyncio.wait_for(cell01.nexsroot.ready.wait(), timeout=12))
                await cell01.sync()

                cnfo0 = await cell00.getCellInfo()
                nxfo0 = cnfo0['cell']['nexus']
                cnfo1 = await cell01.getCellInfo()
                nxfo1 = cnfo1['cell']['nexus']
                self.none(cnfo0['cell']['parent'])
                self.eq(cnfo0['cell']['version'], '1.2.3')
                self.false(nxfo0.get('uplink:ready'))
                self.true(nxfo0.get('ready'))

                # a follower's parent is resolved dynamically by cell type.
                self.eq(cnfo1['cell']['parent'], 'aha://echoauth...')
                self.eq(cnfo1['cell']['version'], '1.2.3')

                self.true(nxfo1.get('uplink:ready'))
                self.true(nxfo1.get('ready'))

                self.eq(nxfo0['indx'], nxfo1['indx'])

    async def test_cell_celltype(self):

        # By default the cell type is the lower-cased class name.
        self.none(s_cell.Cell.celltype)
        self.eq('cell', s_cell.Cell.getCellType())

        # An explicit celltype class variable overrides the default.
        class FooCell(s_cell.Cell):
            celltype = 'foo:bar'

        self.eq('foo:bar', FooCell.getCellType())

        # The core services declare explicit, consistent celltype values.
        self.eq('cortex', s_cortex.Cortex.getCellType())
        self.eq('axon', s_axon.Axon.getCellType())
        self.eq('aha', s_aha.AhaCell.getCellType())
        self.eq('jsonstor', s_jsonstor.JsonStorCell.getCellType())

    async def test_cell_useragent(self):

        synver = s_version.version

        # default: celltype=None -> classname-derived product token
        self.eq(f'Synapse-Cell/{synver} (Synapse/{synver}; https://vertex.link)',
                s_cell.Cell.getDefaultUserAgent())

        # an explicit celltype is title-cased into the product token
        class FooCell(s_cell.Cell):
            celltype = 'cortex'

        self.eq(f'Synapse-Cortex/{synver} (Synapse/{synver}; https://vertex.link)',
                FooCell.getDefaultUserAgent())

        # non-alphanumeric separators in celltype (e.g. "foo:bar") split into
        # multiple title-cased, hyphen-joined tokens, since ":" is not a valid HTTP
        # header token character
        class FooBarCell(s_cell.Cell):
            celltype = 'foo:bar'

        self.eq(f'Synapse-Foo-Bar/{synver} (Synapse/{synver}; https://vertex.link)',
                FooBarCell.getDefaultUserAgent())

        # USER_AGENT_PREFIX overrides the "Synapse" prefix (this is the hook EnterpriseCellMixin uses)
        class PrefixCell(s_cell.Cell):
            celltype = 'cortex'
            USER_AGENT_PREFIX = 'Synapse-Enterprise'

        self.eq(f'Synapse-Enterprise-Cortex/{synver} (Synapse/{synver}; https://vertex.link)',
                PrefixCell.getDefaultUserAgent())

        # USER_AGENT_PROD wins outright, ignoring celltype and USER_AGENT_PREFIX entirely
        class ProdCell(s_cell.Cell):
            celltype = 'cortex'
            USER_AGENT_PREFIX = 'Synapse-Enterprise'
            USER_AGENT_PROD = 'Synapse-Enterprise-Vertex-Hub'

        self.eq(f'Synapse-Enterprise-Vertex-Hub/{synver} (Synapse/{synver}; https://vertex.link)',
                ProdCell.getDefaultUserAgent())

        # an overridden VERSION (as enterprise cells do) is reflected in the product version,
        # while the synapse version in the parenthetical stays synapse's own
        class VersCell(s_cell.Cell):
            celltype = 'cortex'
            VERSION = '3.0.0'

        self.eq(f'Synapse-Cortex/3.0.0 (Synapse/{synver}; https://vertex.link)',
                VersCell.getDefaultUserAgent())

        # a getCellType() override that returns None (used by some boot-time gates to opt
        # out of type-based behavior, e.g. CellWithoutType / _bootCellProvMcast()) falls
        # back to the class name, same as getCellType() itself does for an unset celltype
        self.none(CellWithoutType.getCellType())
        self.eq(f'Synapse-Cellwithouttype/{synver} (Synapse/{synver}; https://vertex.link)',
                CellWithoutType.getDefaultUserAgent())

        # the instance accessor returns the same value computed (once, in __anit__) by the classmethod
        async with self.getTestCore() as core:
            self.eq(core.getDefaultUserAgent(), core.getUserAgent())
            self.eq(f'Synapse-Cortex/{core.VERSION} (Synapse/{synver}; https://vertex.link)',
                    core.getUserAgent())

    async def test_cell_dyncall(self):

        with self.getTestDir() as dirn:
            async with await EchoAuth.anit(dirn) as cell, cell.getLocalProxy() as prox:
                cell.dynitems['self'] = cell

                s_common.deprdate.cache_clear()
                with self.getLoggerStream('synapse.common') as stream:
                    self.eq(42, await prox.dyncall('self', s_common.todo('answer')))
                    await stream.expect('Cell.dyncall() is deprecated and will be removed on 2027-01-01.')

                with self.raises(s_exc.BadArg):
                    await prox.dyncall('self', s_common.todo('badanswer'))

                self.eq([1, 2], await s_t_utils.alist(await prox.dyncall('self', s_common.todo('stream'))))

                todo = s_common.todo('stream', doraise=True)
                genr = await prox.dyncall('self', todo)
                with self.raises(s_exc.BadTime):
                    await s_t_utils.alist(genr)

                items = []
                todo = s_common.todo('stream', doraise=False)
                with self.getLoggerStream('synapse.common') as stream:
                    async for item in prox.dyniter('self', todo):
                        items.append(item)
                    await stream.expect('Cell.dyniter() is deprecated and will be removed on 2027-01-01.')
                self.eq(items, [1, 2])

                # Sad path
                with self.raises(s_exc.NoSuchIden):
                    await cell.dyncall('newp', s_common.todo('getCellInfo'))
                with self.raises(s_exc.NoSuchIden):
                    async for _ in cell.dyniter('newp', s_common.todo('getCellInfo')):
                        pass

    async def test_cell_promote(self):

        async with self.getTestCell(s_cell.Cell) as cell:
            async with cell.getLocalProxy() as proxy:
                # a standalone leader is not a follower and cannot promote.
                with self.raises(s_exc.BadState):
                    await proxy.promote()

                # a service with an explicit parent is a pinned follower and
                # refuses promotion rather than override the configuration.
                cell.conf['parent'] = 'aha://someupstream...'
                with self.raises(s_exc.BadState) as cm:
                    await proxy.promote()
                self.isin('explicit parent', cm.exception.get('mesg'))
                cell.conf.pop('parent', None)

            # _waitAhaRegOnline is a no-op when AHA is not configured
            self.none(cell.ahaclient)
            await cell._waitAhaRegOnline(timeout=1)

    async def test_cell_on_aha_lead_term(self):

        async with self.getTestCell(s_cell.Cell) as cell:

            svctype = cell.getCellType()

            evt = asyncio.Event()
            async def fakestartup():
                evt.set()
            cell.nexsroot.startup = fakestartup

            # a svc:lead for a different service type is ignored
            await cell._onAhaLeadTerm(('svc:lead', {'type': 'othertype', 'term': {'name': 'x'}}))

            # our type but we are the leader ( not a follower ) is ignored
            self.false(cell.isfollower)
            await cell._onAhaLeadTerm(('svc:lead', {'type': svctype, 'term': {'name': 'x'}}))

            # a pinned follower ( explicit parent ) does not dynamically re-follow
            cell.isfollower = True
            cell.conf['parent'] = 'aha://someupstream...'
            await cell._onAhaLeadTerm(('svc:lead', {'type': svctype, 'term': {'name': 'x'}}))
            cell.conf.pop('parent', None)

            self.false(evt.is_set())

            # a dynamic follower re-follows the new leader by restarting the nexus
            await cell._onAhaLeadTerm(('svc:lead', {'type': svctype, 'term': {'name': 'x'}}))
            self.true(await asyncio.wait_for(evt.wait(), timeout=6))

    async def test_cell_on_aha_servers(self):

        async with self.getTestCell(s_cell.Cell) as cell:

            urls = ('ssl://aha00.loop.vertex.link:0/', 'ssl://aha01.loop.vertex.link:0/')

            # a pushed server list is persisted to the aha:servers conf
            await cell._onAhaServers(('aha:servers', {'urls': urls}))
            self.eq(list(urls), list(cell.conf.get('aha:servers')))

            # an empty list is ignored
            await cell._onAhaServers(('aha:servers', {'urls': ()}))
            self.eq(list(urls), list(cell.conf.get('aha:servers')))

            # an unchanged list is a no-op ( accepts str/list/tuple stored forms )
            cell.conf['aha:servers'] = list(urls)
            await cell._onAhaServers(('aha:servers', {'urls': urls}))
            self.eq(list(urls), cell.conf.get('aha:servers'))

    async def test_cell_telepath_port(self):

        async with self.getTestCell(s_cell.Cell) as cell:

            # telepath:port overrides only the port on an explicit dmon:listen
            cell.conf['dmon:listen'] = 'ssl://0.0.0.0:0?hostname=00.cell.synapse&ca=synapse'
            cell.conf['telepath:port'] = 30001
            self.eq('ssl://0.0.0.0:30001?hostname=00.cell.synapse&ca=synapse', cell._getDmonListen())

            # without telepath:port the listen URL is returned unchanged
            cell.conf.pop('telepath:port', None)
            self.eq('ssl://0.0.0.0:0?hostname=00.cell.synapse&ca=synapse', cell._getDmonListen())

            # telepath:port also applies to the aha:name/network derived fallback
            cell.conf.pop('dmon:listen', None)
            cell.conf['aha:name'] = '00.cell'
            cell.conf['aha:network'] = 'synapse'
            cell.conf['telepath:port'] = 40002
            self.eq('ssl://0.0.0.0:40002?hostname=00.cell.synapse&ca=synapse', cell._getDmonListen())

    async def test_cell_anon(self):

        conf = {'auth:anon': 'anon'}
        async with self.getTestCell(s_cell.Cell, conf=conf) as cell:
            anon = await cell.auth.addUser('anon')
            await cell.auth.rootuser.setPasswd('secret')
            host, port = await cell.dmon.listen('tcp://127.0.0.1:0')
            async with await s_telepath.openurl('tcp://127.0.0.1/', port=port) as prox:
                info = await prox.getCellUser()
                self.eq(anon.iden, info.get('iden'))

            await anon.setLocked(True)
            with self.raises(s_exc.AuthDeny):
                await s_telepath.openurl('tcp://127.0.0.1/', port=port)

            await cell.auth.delUser(anon.iden)
            with self.raises(s_exc.AuthDeny):
                await s_telepath.openurl('tcp://127.0.0.1/', port=port)

    async def test_cell_nexuschanges(self):

        with self.getTestDir() as dirn:

            dir0 = s_common.genpath(dirn, 'cell00')
            dir1 = s_common.genpath(dirn, 'cell01')

            async def coro(prox, offs):
                retn = []
                yielded = False
                async for offset, data in prox.getNexusChanges(offs):
                    yielded = True
                    nexsiden, act, args, kwargs, meta, _ = data
                    if nexsiden == 'auth:auth' and act == 'user:add':
                        retn.append(args)
                        break
                return yielded, retn

            conf = {
                'nexslog:en': True,
                'dmon:listen': 'tcp://127.0.0.1:0/',
                'https:port': 0,
            }
            async with self.getTestCell(s_cell.Cell, dirn=dir0, conf=conf) as cell00, \
                cell00.getLocalProxy() as prox00:

                self.true(cell00.nexsroot.donexslog)

                await prox00.addUser('test')
                self.true(await prox00.getNexsIndx() > 0)

                # We should have a set of auth:auth changes to find
                task = cell00.schedCoro(coro(prox00, 0))
                yielded, data = await asyncio.wait_for(task, 6)
                self.true(yielded)
                usernames = [args[1] for args in data]
                self.eq(usernames, ['test'])

            # Disable change logging for this cell.
            conf = {'nexslog:en': False}
            async with self.getTestCell(s_cell.Cell, dirn=dir1, conf=conf) as cell01, \
                    cell01.getLocalProxy() as prox01:
                self.false(cell01.nexsroot.donexslog)

                await prox01.addUser('test')

                task = cell01.schedCoro(coro(prox01, 0))
                yielded, data = await asyncio.wait_for(task, 6)
                self.false(yielded)
                self.eq(data, [])

    async def test_cell_nexusenable(self):

        with self.getTestDir() as dirn:

            conf = {'nexslog:en': False}
            async with self.getTestCell(s_cell.Cell, dirn=dirn, conf=conf) as cell:
                self.eq(0, await cell.getNexsIndx())
                await cell.addUser('test00')
                self.eq(2, await cell.getNexsIndx())

            # create a first entry that will be greater than the slab starting index
            conf = {'nexslog:en': True}
            async with self.getTestCell(s_cell.Cell, dirn=dirn, conf=conf) as cell:
                self.eq(2, await cell.getNexsIndx())
                await cell.addUser('test01')
                self.eq(4, await cell.getNexsIndx())

            # restart checks seqn consistency
            conf = {'nexslog:en': True}
            async with self.getTestCell(s_cell.Cell, dirn=dirn, conf=conf) as cell:
                self.eq(4, await cell.getNexsIndx())
                await cell.addUser('test02')
                self.eq(6, await cell.getNexsIndx())

    async def test_cell_nexuscull(self):

        with self.getTestDir() as dirn, self.withNexusReplay():

            dirn00 = s_common.genpath(dirn, 'cell00')
            dirn01 = s_common.genpath(dirn, 'cell01')

            conf = {
                'nexslog:en': True,
            }
            async with self.getTestCell(s_cell.Cell, dirn=dirn00, conf=conf) as cell:

                async with cell.getLocalProxy() as prox:

                    # nexus log cull/rotate/trim are blocked while slab files are held
                    ind = await prox.getNexsIndx()
                    async with cell.holdSlabFiles():
                        with self.raises(s_exc.SlabInUse):
                            await prox.rotateNexsLog()

                        with self.raises(s_exc.SlabInUse):
                            await prox.cullNexsLog(0)

                        with self.raises(s_exc.SlabInUse):
                            await prox.trimNexsLog()

                    self.eq(ind, await prox.getNexsIndx())

                    # trim can run on empty log since it generates two events
                    self.eq(0, await prox.trimNexsLog())

                    for i in range(5):
                        await cell.sync()

                    ind = await prox.getNexsIndx()
                    offs = await prox.rotateNexsLog()
                    self.eq(ind + 1, offs)
                    self.eq(ind + 1, await prox.getNexsIndx())

                    # last entry that goes into log is rotate
                    ent = await cell.nexsroot.nexslog.last()
                    self.eq('nexslog:rotate', ent[1][1])

                    # tail is empty
                    self.len(0, [x for x in cell.nexsroot.nexslog.tailseqn.iter(0)])

                    # can't cull because need >= 1 entry
                    self.false(await prox.cullNexsLog(offs))

                    # but now we've generated another nexus event from no-op cull
                    # so we can cull
                    ind = await prox.getNexsIndx()
                    self.true(await prox.cullNexsLog(offs))

                    # last entry in nexus log is cull
                    retn = await s_t_utils.alist(cell.nexsroot.nexslog.iter(0))
                    self.len(1, retn)
                    self.eq(ind, retn[0][0])
                    self.eq('nexslog:cull', retn[0][1][1])

                    for i in range(6, 10):
                        await cell.sync()

                    # trim
                    ind = await prox.getNexsIndx()
                    self.eq(ind, await prox.trimNexsLog())
                    self.eq(ind + 2, await prox.getNexsIndx())  # two entries for rotate, cull

                    retn = await cell.nexsroot.nexslog.last()
                    self.eq('nexslog:cull', retn[1][1])

                    self.eq(ind + 2, await prox.trimNexsLog())

                    for i in range(10, 15):
                        await cell.sync()

            # nexus log exists but logging is disabled
            conf['nexslog:en'] = False
            async with self.getTestCell(s_cell.Cell, dirn=dirn00, conf=conf) as cell:

                async with cell.getLocalProxy() as prox:

                    # trim raises because we cannot cull at the rotated offset
                    with self.raises(s_exc.BadConfValu):
                        await prox.trimNexsLog()

                    # we can still manually cull
                    offs = await prox.rotateNexsLog()
                    rngs = cell.nexsroot.nexslog._ranges
                    self.len(2, rngs)
                    self.true(await prox.cullNexsLog(offs - 2))

                    # rotated log still exists on disk
                    self.nn(await cell.nexsroot.nexslog.get(rngs[-1] - 1))

            # nexus fully disabled
            async with self.getTestCell(s_cell.Cell, dirn=dirn01) as cell:

                async with cell.getLocalProxy() as prox:

                    self.eq(0, await prox.getNexsIndx())

                    self.eq(0, await prox.rotateNexsLog())
                    self.false(await prox.cullNexsLog(3))
                    with self.raises(s_exc.BadConfValu):
                        await prox.trimNexsLog()

    async def test_cell_nexusrotate(self):

        with self.getTestDir() as dirn, self.withNexusReplay():

            conf = {
                'nexslog:en': True,
            }
            async with await s_cell.Cell.anit(dirn, conf=conf) as cell:

                await cell.sync()
                await cell.sync()

                await cell.rotateNexsLog()

                self.len(2, cell.nexsroot.nexslog._ranges)
                self.eq(0, cell.nexsroot.nexslog.tailseqn.size)

            async with await s_cell.Cell.anit(dirn, conf=conf) as cell:

                self.len(2, cell.nexsroot.nexslog._ranges)
                self.eq(0, cell.nexsroot.nexslog.tailseqn.size)

                await cell.sync()

                # new item is added to the right log
                self.len(2, cell.nexsroot.nexslog._ranges)
                self.eq(1, cell.nexsroot.nexslog.tailseqn.size)

    async def test_cell_authv2(self):

        async with self.getTestCore() as core:

            visi = await core.addUser('visi')
            ninjas = await core.addRole('ninjas')

            async with core.getLocalProxy() as proxy:

                self.len(2, await proxy.getUserDefs())
                self.len(2, await proxy.getRoleDefs())

                self.nn(await proxy.getUserDef(visi['iden']))
                self.nn(await proxy.getRoleDef(ninjas['iden']))

                await proxy.setUserRules(visi['iden'], ((True, ('foo', 'bar')),))
                await proxy.setRoleRules(ninjas['iden'], ((True, ('hehe', 'haha')),))

                await proxy.addUserRole(visi['iden'], ninjas['iden'])
                await proxy.setUserEmail(visi['iden'], 'visi@vertex.link')

                def1 = await core.getUserDef(visi['iden'])
                def2 = await core.getUserDef(visi['iden'])
                self.false(def1['authgates'] is def2['authgates'])
                self.eq(def1, def2)

                visi = await proxy.getUserDefByName('visi')
                self.eq(visi['email'], 'visi@vertex.link')

                def1 = await core.getRoleDef(ninjas['iden'])
                def2 = await core.getRoleDef(ninjas['iden'])
                self.false(def1['authgates'] is def2['authgates'])
                self.eq(def1, def2)

                self.true(await proxy.isUserAllowed(visi['iden'], ('foo', 'bar')))
                self.true(await proxy.isUserAllowed(visi['iden'], ('hehe', 'haha')))

                with self.raises(s_exc.BadArg):
                    await proxy.delUserRole(visi['iden'], core.auth.allrole.iden)

                with self.raises(s_exc.BadArg):
                    await proxy.delRole(core.auth.allrole.iden)

                with self.raises(s_exc.BadArg):
                    await proxy.delUser(core.auth.rootuser.iden)

                await proxy.delUser(visi['iden'])
                await proxy.delRole(ninjas['iden'])

    async def test_cell_diag_info(self):
        async with self.getTestCore() as core:
            async with core.getLocalProxy() as proxy:
                diag = await proxy.getDiagInfo()
                slab = diag['slabs'][0]
                self.nn(slab['path'])
                self.nn(slab['xactops'])
                self.nn(slab['mapsize'])
                self.nn(slab['readonly'])
                self.nn(slab['readahead'])
                self.nn(slab['recovering'])
                self.nn(slab['commitpulse'])
                self.nn(slab['commitstats'])

            path = s_common.genpath(core.dirn, 'slabs', 'diagtest.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as testslab:
                db = testslab.initdb('test')
                testslab.forcecommit()

                for i in range(5):
                    await testslab.put(s_common.int64en(i), b'asdf', db=db)

                testslab.forcecommit()

                async with core.getLocalProxy() as proxy:
                    diag = await proxy.getDiagInfo()

                stats = [s for s in diag['slabs'] if s['path'] == str(testslab.path)][0]['commitstats']
                starttime, xactopslen, delta = stats[-1]
                self.eq(5, xactopslen)
                self.lt(0, starttime)
                self.le(0, delta)

    async def test_cell_system_info(self):
        with self.getTestDir() as dirn:
            coredirn = os.path.join(dirn, 'cortex')

            async with self.getTestCore(dirn=coredirn) as core:
                async with core.getLocalProxy() as proxy:
                    info = await proxy.getSystemInfo()
                    for prop in ('osversion', 'pyversion', 'sysctls', 'tmpdir'):
                        self.nn(info.get(prop))

                    for prop in ('volsize', 'volfree', 'celluptime', 'cellrealdisk',
                                 'cellapprdisk', 'totalmem', 'availmem'):
                        self.lt(0, info.get(prop))

                    # the backup directory volume keys were removed
                    self.notin('backupvolsize', info)
                    self.notin('backupvolfree', info)

    async def test_cell_confprint(self):

        async with self.withSetLoggingMock():

            with self.getTestDir() as dirn:

                conf = {
                    'dmon:listen': 'tcp://127.0.0.1:0',
                    'https:port': 0,
                }
                s_common.yamlsave(conf, dirn, 'cell.yaml')

                with self.getLoggerStream('synapse.lib.cell') as stream:
                    async with await s_cell.Cell.initFromArgv([dirn]):
                        pass
                await stream.expect('...cell API (telepath): tcp://127.0.0.1:0')
                await stream.expect('...cell API (https): 0')

                conf = {
                    'dmon:listen': 'tcp://0.0.0.0:0',
                    'https:port': None,
                }
                s_common.yamlsave(conf, dirn, 'cell.yaml')

                with self.getLoggerStream('synapse.lib.cell') as stream:
                    async with await s_cell.Cell.initFromArgv([dirn]):
                        pass
                await stream.expect('...cell API (telepath): tcp://0.0.0.0:0')
                await stream.expect('...cell API (https): disabled')

    async def test_cell_initargv_conf(self):
        async with self.withSetLoggingMock():
            with self.setTstEnvars(SYN_CELL_NEXSLOG_EN='true',
                                   SYN_CELL_DMON_LISTEN='tcp://0.0.0.0:0',
                                   SYN_CELL_HTTPS_PORT='null',
                                   SYN_CELL_AUTH_PASSWD='notsecret',
                                   ):
                with self.getTestDir() as dirn:
                    s_common.yamlsave({'dmon:listen': 'tcp://0.0.0.0:12345/',
                                       'aha:name': 'some:cell'},
                                      dirn, 'cell.yaml')
                    s_common.yamlsave({}, dirn, 'cell.mods.yaml')
                    async with await s_cell.Cell.initFromArgv([dirn, '--auth-passwd', 'secret']) as cell:
                        # config order for booting from initArgV
                        # 0) cell.mods.yaml
                        # 1) cmdline
                        # 2) envars
                        # 3) cell.yaml
                        self.true(cell.conf.req('nexslog:en'))
                        self.eq(cell.conf.req('dmon:listen'), 'tcp://0.0.0.0:0')
                        self.none(cell.conf.req('https:port'))
                        self.eq(cell.conf.req('aha:name'), 'some:cell')
                        root = cell.auth.rootuser
                        self.true(await root.tryPasswd('secret'))

                # Overrides file wins out over everything else in conflicts
                with self.getTestDir() as dirn:
                    s_common.yamlsave({'nexslog:en': False}, dirn, 'cell.mods.yaml')
                    async with await s_cell.Cell.initFromArgv([dirn]) as cell:
                        self.false(cell.conf.req('nexslog:en'))
                        # We can remove the valu from the overrides file with the pop API
                        # This is NOT reactive API which causes the whole behavior
                        # of the cell to suddenly change. This is intended to be used with
                        # code that is aware of changing configuration values.
                        cell.popCellConf('nexslog:en')
                        overrides = s_common.yamlload(dirn, 'cell.mods.yaml')
                        self.eq({}, overrides)

    async def test_cell_execmain(self):

        # Cell.main() installs signal handlers and blocks until the cell is
        # fini'd, so stub it out and confirm execmain() hands it the cell it
        # built from argv.
        cells = []

        async def _main(self):
            cells.append(self)

        async with self.withSetLoggingMock():

            with self.getTestDir() as dirn:

                conf = {
                    'dmon:listen': 'tcp://127.0.0.1:0',
                    'https:port': None,
                }
                s_common.yamlsave(conf, dirn, 'cell.yaml')

                with mock.patch.object(s_cell.Cell, 'main', _main):
                    await s_cell.Cell.execmain([dirn])

                self.len(1, cells)
                self.eq(cells[0].dirn, dirn)

                await cells[0].fini()

    async def test_initargv_failure(self):
        if not os.path.exists('/dev/null'):
            self.skip('Test requires /dev/null to exist.')

        async with self.withSetLoggingMock():
            with self.getLoggerStream('synapse.lib.cell') as stream:
                with self.raises(FileExistsError):
                    async with await s_cell.Cell.initFromArgv(['/dev/null']):
                        pass
                await stream.expect('Error starting cell at /dev/null', timeout=6)

            # Bad configs can also cause a failure.
            with self.getTestDir() as dirn:
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    with self.raises(s_exc.BadConfValu) as cm:
                        with self.setTstEnvars(SYN_CELL_AUTH_PASSWD="true"):  # interpreted as a yaml bool true
                            async with await s_cell.Cell.initFromArgv([dirn, ]):
                                pass
                    self.eq(cm.exception.get('name'), 'auth:passwd')
                    await stream.expect('Error while bootstrapping cell config', timeout=6)

    async def test_cell_backup(self):

        async with self.getTestCore() as core:

            # create rando slabs inside the cell dir to confirm they are captured
            slabpath = s_common.genpath(core.dirn, 'randoslab')
            async with await s_lmdbslab.Slab.anit(slabpath):
                pass

            slabpath = s_common.genpath(core.dirn, 'randodirn', 'randoslab2')
            async with await s_lmdbslab.Slab.anit(slabpath):
                pass

            self.len(1, await core.nodes('[inet:ip=1.2.3.4]'))

            async with core.getLocalProxy() as proxy:

                nexsoffs = await core.getNexsIndx()

                mesgs = [mesg async for mesg in proxy.initBackupStream()]

                # the first message is init and carries the captured nexus offset
                self.eq('init', mesgs[0][0])
                self.eq(nexsoffs, mesgs[0][1]['nexsoffs'])
                self.eq(core.getCellIden(), mesgs[0][1]['iden'])
                self.eq(core.getCellType(), mesgs[0][1]['type'])

                # the last message is fini with the size, sha256 and rawsize of the archive
                self.eq('fini', mesgs[-1][0])
                self.gt(mesgs[-1][1]['size'], 0)
                self.len(64, mesgs[-1][1]['sha256'])
                self.gt(mesgs[-1][1]['rawsize'], 0)

                # the data messages reassemble into the archive described by fini
                databyts = b''.join([m[1] for m in mesgs if m[0] == 'data'])
                self.eq(len(databyts), mesgs[-1][1]['size'])
                self.eq(hashlib.sha256(databyts).hexdigest(), mesgs[-1][1]['sha256'])

                # the archive is a valid zip containing the captured slabs
                with self.getTestDir() as extdir:
                    zippath = s_common.genpath(extdir, 'backup.zip')
                    with s_common.genfile(zippath) as fd:
                        fd.write(databyts)

                    with zipfile.ZipFile(zippath) as zf:
                        names = zf.namelist()
                        # rawsize is the uncompressed size of the archive members
                        self.eq(mesgs[-1][1]['rawsize'], sum(zinfo.file_size for zinfo in zf.infolist()))

                self.true(any(n.endswith('randoslab/data.mdb') for n in names))
                self.true(any(n.endswith('randodirn/randoslab2/data.mdb') for n in names))
                self.true(any(n.endswith('cell.guid') for n in names))

                # the streaming backup does not require additional disk space
                tmpdirn = s_common.genpath(core.dirn, 'tmp')
                if os.path.isdir(tmpdirn):
                    self.eq([], [n for n in os.listdir(tmpdirn) if n.startswith('backup_')])

                # a handoff subprocess start timeout surfaces as a SynErr (before capture)
                with mock.patch.object(s_cell.Cell, 'BACKUP_SPAWN_TIMEOUT', 0.1):
                    with mock.patch.object(s_cell.Cell, '_backupProcHandoff', staticmethod(_sleeperProcHandoff)):
                        with self.raises(s_exc.SynErr):
                            async for mesg in proxy.initBackupStream():
                                pass

                # a handoff subprocess that exits without capturing surfaces as a SynErr
                with mock.patch.object(s_cell.Cell, '_backupProcHandoff', staticmethod(_deadProcHandoff)):
                    with self.raises(s_exc.SynErr):
                        async for mesg in proxy.initBackupStream():
                            pass

                # a handoff subprocess that exits abnormally mid-stream surfaces as a SynErr
                with mock.patch.object(s_cell.Cell, '_backupProcHandoff', staticmethod(_exiterProcHandoff)):
                    with self.raises(s_exc.SynErr):
                        async for mesg in proxy.initBackupStream():
                            pass

                # a failure inside the handoff subprocess is delivered as a terminal in-band err
                with mock.patch.object(s_cell.Cell, '_backupProcHandoff', staticmethod(_boomProcHandoff)):
                    mesgs = [mesg async for mesg in proxy.initBackupStream()]
                    self.eq('init', mesgs[0][0])
                    self.eq('err', mesgs[-1][0])
                    self.eq('RuntimeError', mesgs[-1][1]['err'])

                    # iterBackupData surfaces the terminal err as a SynErr
                    with self.raises(s_exc.SynErr):
                        async for chunk in s_t_utils.iterBackupData(proxy):
                            pass

            # holdSlabFiles blocks nexus log cull/rotate while held, is reentrant,
            # and releases only when the last holder exits.
            self.true(await _waitHoldsZero(core))

            # the in-process fallback (no telepath link in scope) relays the stream
            # through this event loop via Cell.initBackupStream.
            link, sock = await s_link.linksock()
            sess = await s_daemon.Sess.anit()
            link.onfini(sess.fini)
            link.set('sess', sess)
            api = await core.getCellApi(link, core.auth.rootuser, ())
            try:
                mesgs = [mesg async for mesg in api.initBackupStream()]
                self.eq('init', mesgs[0][0])
                self.eq(core.getCellIden(), mesgs[0][1]['iden'])
                self.eq('fini', mesgs[-1][0])
                self.gt(mesgs[-1][1]['rawsize'], 0)
            finally:
                await api.fini()
                await link.fini()
                sock.close()

            # fallback error paths: Cell.initBackupStream relays subprocess failures.
            with mock.patch.object(s_cell.Cell, 'BACKUP_SPAWN_TIMEOUT', 0.1):
                with mock.patch.object(s_cell.Cell, '_backupProc', staticmethod(_sleeperProc)):
                    with self.raises(s_exc.SynErr):
                        async for mesg in core.initBackupStream():
                            pass

            with mock.patch.object(s_cell.Cell, '_backupProc', staticmethod(_deadProc)):
                with self.raises(s_exc.SynErr):
                    async for mesg in core.initBackupStream():
                        pass

            with mock.patch.object(s_cell.Cell, '_backupProc', staticmethod(_exiterProc)):
                mesgs = [mesg async for mesg in core.initBackupStream()]
                self.eq('init', mesgs[0][0])
                self.eq('err', mesgs[-1][0])
                self.isin('exited without completing', mesgs[-1][1]['errmsg'])

            with mock.patch.object(s_cell.Cell, '_backupProc', staticmethod(_boomProc)):
                mesgs = [mesg async for mesg in core.initBackupStream()]
                self.eq('init', mesgs[0][0])
                self.eq('err', mesgs[-1][0])
                self.eq('RuntimeError', mesgs[-1][1]['err'])

            self.eq(0, core.slabfileholds)

            async with core.holdSlabFiles():
                async with core.holdSlabFiles():
                    self.eq(2, core.slabfileholds)
                    with self.raises(s_exc.SlabInUse):
                        await core.rotateNexsLog()

                # still held by the outer context
                self.eq(1, core.slabfileholds)
                with self.raises(s_exc.SlabInUse):
                    await core.cullNexsLog(0)

            self.eq(0, core.slabfileholds)

    async def test_cell_tls_client(self):

        with self.getTestDir() as dirn:

            async with self.getTestCell(dirn=dirn) as cell:

                cell.certdir.genCaCert('localca')
                cell.certdir.genHostCert('localhost', signas='localca')
                cell.certdir.genUserCert('root@localhost', signas='localca')
                cell.certdir.genUserCert('newp@localhost', signas='localca')

                root = await cell.auth.addUser('root@localhost')
                await root.setAdmin(True)

            async with self.getTestCell(dirn=dirn) as cell:

                addr, port = await cell.dmon.listen('ssl://0.0.0.0:0?hostname=localhost&ca=localca')

                async with await s_telepath.openurl(f'ssl://root@127.0.0.1:{port}?hostname=localhost') as proxy:
                    self.eq(cell.iden, await proxy.getCellIden())

                with self.raises(s_exc.BadCertHost):
                    url = f'ssl://root@127.0.0.1:{port}?hostname=borked.localhost'
                    async with await s_telepath.openurl(url) as proxy:
                        pass

                with self.raises(s_exc.NoSuchUser) as cm:
                    url = f'ssl://newp@127.0.0.1:{port}?hostname=localhost'
                    async with await s_telepath.openurl(url) as proxy:
                        pass
                self.eq(cm.exception.get('username'), 'newp@localhost')

                # add newp
                unfo = await cell.addUser('newp@localhost')
                async with await s_telepath.openurl(f'ssl://newp@127.0.0.1:{port}?hostname=localhost') as proxy:
                    self.eq(cell.iden, await proxy.getCellIden())

                # Lock newp
                await cell.setUserLocked(unfo.get('iden'), True)
                with self.raises(s_exc.AuthDeny) as cm:
                    url = f'ssl://newp@127.0.0.1:{port}?hostname=localhost'
                    async with await s_telepath.openurl(url) as proxy:
                        pass

    async def test_cell_auth_userlimit(self):
        maxusers = 3
        conf = {
            'max:users': maxusers
        }

        async with self.getTestCell(s_cell.Cell, conf=conf) as cell:
            await cell.auth.addUser('visi1')
            await cell.auth.addUser('visi2')
            await cell.auth.addUser('visi3')
            with self.raises(s_exc.HitLimit) as exc:
                await cell.auth.addUser('visi4')
            self.eq(f'Cell at maximum number of users ({maxusers}).', exc.exception.get('mesg'))

            # Archive user and add new user
            visi1 = await cell.auth.getUserByName('visi1')
            await visi1.setArchived(True)

            await cell.auth.addUser('visi4')

            with self.raises(s_exc.HitLimit):
                await cell.auth.addUser('visi5')

            # Try to unarchive user while we're at the limit
            with self.raises(s_exc.HitLimit):
                await visi1.setArchived(False)

            # Lock user and add new user
            visi2 = await cell.auth.getUserByName('visi2')
            await visi2.setLocked(True)

            await cell.auth.addUser('visi5')

            with self.raises(s_exc.HitLimit):
                await cell.auth.addUser('visi6')

            # Delete user and add new user
            visi3 = await cell.auth.getUserByName('visi3')
            await cell.auth.delUser(visi3.iden)

            await cell.auth.addUser('visi6')

            with self.raises(s_exc.HitLimit):
                await cell.auth.addUser('visi7')

        with self.setTstEnvars(SYN_CELL_MAX_USERS=str(maxusers)):
            with self.getTestDir() as dirn:
                async with self.withSetLoggingMock():
                    argv = [dirn, '--https', '0', '--telepath', 'tcp://0.0.0.0:0']
                    async with await s_cell.Cell.initFromArgv(argv) as cell:
                        await cell.auth.addUser('visi1')
                        await cell.auth.addUser('visi2')
                        await cell.auth.addUser('visi3')
                        with self.raises(s_exc.HitLimit) as exc:
                            await cell.auth.addUser('visi4')
                        self.eq(f'Cell at maximum number of users ({maxusers}).', exc.exception.get('mesg'))

        with self.raises(s_exc.BadConfValu) as exc:
            async with self.getTestCell(s_cell.Cell, conf={'max:users': -1}) as cell:
                pass
        self.eq('Invalid config for max:users, data must be bigger than or equal to 0', exc.exception.get('mesg'))

    async def test_cell_onepass(self):

        async with self.getTestCell(s_cell.Cell) as cell:

            await cell.auth.rootuser.setPasswd('root')

            visi = await cell.auth.addUser('visi')

            thost, tport = await cell.dmon.listen('tcp://127.0.0.1:0')
            hhost, hport = await cell.addHttpsPort(0, host='127.0.0.1')

            async with self.getHttpSess(port=hport) as sess:
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue')
                answ = await resp.json()
                self.eq('err', answ['status'])
                self.eq('AuthDeny', answ['code'])

            async with self.getHttpSess(auth=('root', 'root'), port=hport) as sess:

                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue')
                answ = await resp.json()
                self.eq('err', answ['status'])
                self.eq('SchemaViolation', answ['code'])

                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', json={'user': 'newp'})
                answ = await resp.json()
                self.eq('err', answ['status'])

                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', json={'user': visi.iden})
                answ = await resp.json()
                self.eq('ok', answ['status'])

                onepass = answ['result']

            async with await s_telepath.openurl(f'tcp://visi:{onepass}@127.0.0.1:{tport}') as proxy:
                await proxy.getCellIden()

            with self.raises(s_exc.AuthDeny):
                async with await s_telepath.openurl(f'tcp://visi:{onepass}@127.0.0.1:{tport}') as proxy:
                    pass

            # purposely give a negative expire for test...
            async with self.getHttpSess(auth=('root', 'root'), port=hport) as sess:
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', json={'user': visi.iden, 'duration': -1000})
                answ = await resp.json()
                self.eq('ok', answ['status'])
                onepass = answ['result']

            with self.raises(s_exc.AuthDeny):
                async with await s_telepath.openurl(f'tcp://visi:{onepass}@127.0.0.1:{tport}') as proxy:
                    pass

    async def test_cell_activecoro(self):

        evt0 = asyncio.Event()
        evt1 = asyncio.Event()
        evt2 = asyncio.Event()
        evt3 = asyncio.Event()
        evt4 = asyncio.Event()

        async def coro():
            try:
                evt0.set()
                await evt1.wait()
                evt2.set()
                await evt3.wait()

            except asyncio.CancelledError:
                evt4.set()
                raise

        async with self.getTestCell(s_cell.Cell) as cell:

            # Note: cell starts active, so coro should immediate run
            cell.addActiveCoro(coro)

            async def step():
                await asyncio.wait_for(evt0.wait(), timeout=2)

                # step him through...
                evt1.set()
                await asyncio.wait_for(evt2.wait(), timeout=2)

                evt0.clear()
                evt1.clear()
                evt3.set()

                await asyncio.wait_for(evt0.wait(), timeout=2)

            await step()

            self.none(await cell.delActiveCoro('notacoro'))

            # Make sure a fini'd base takes its activecoros with it
            async with await s_base.Base.anit() as base:
                cell.addActiveCoro(coro, base=base)
                self.len(2, cell.activecoros)

            self.len(1, cell.activecoros)

            self.raises(s_exc.IsFini, cell.addActiveCoro, coro, base=base)

            # now deactivate and it gets cancelled
            await cell.setCellActive(False)
            await asyncio.wait_for(evt4.wait(), timeout=2)

            evt0.clear()
            evt1.clear()
            evt2.clear()
            evt3.clear()
            evt4.clear()

            # make him active post-init and confirm
            await cell.setCellActive(True)
            await step()

            self.none(await cell.delActiveCoro(s_common.guid()))

            # passive coros run only while the cell is passive
            order = []
            exits = []
            pevt0 = asyncio.Event()
            pevt1 = asyncio.Event()

            async def pcoro():
                order.append('passive')
                try:
                    # exit once to confirm a passive coro is re-fired
                    if not exits:
                        exits.append(True)
                        return

                    pevt0.set()
                    await pevt1.wait()

                except asyncio.CancelledError:
                    order.append('passive:cancel')
                    raise

            aevt = asyncio.Event()

            async def acoro():
                order.append('active')
                aevt.set()
                await asyncio.Event().wait()

            piden = cell.addPassiveCoro(pcoro)
            self.true(cell.isPassiveCoro(piden))
            self.none(cell.passivecoros[piden].get('task'))
            self.eq([], order)

            self.none(await cell.delPassiveCoro('notacoro'))

            # Make sure a fini'd base takes its passivecoros with it
            async with await s_base.Base.anit() as base:
                cell.addPassiveCoro(pcoro, base=base)
                self.len(2, cell.passivecoros)

            self.len(1, cell.passivecoros)

            self.raises(s_exc.IsFini, cell.addPassiveCoro, pcoro, base=base)

            # demotion fires the passive coro, which is re-fired after it exits
            await cell.setCellActive(False)
            await asyncio.wait_for(pevt0.wait(), timeout=2)
            self.eq(['passive', 'passive'], order)

            # promotion cancels passive coros before the active coros start
            aiden = cell.addActiveCoro(acoro)
            order.clear()
            pevt0.clear()

            await cell.setCellActive(True)
            self.none(cell.passivecoros[piden].get('task'))

            await asyncio.wait_for(aevt.wait(), timeout=2)
            self.eq(['passive:cancel', 'active'], order)

            # demotion re-fires the passive coro once the active coros are cancelled
            order.clear()
            await cell.setCellActive(False)
            self.none(cell.activecoros[aiden].get('task'))

            await asyncio.wait_for(pevt0.wait(), timeout=2)
            self.eq(['passive'], order)

            # a passive coro added while passive starts immediately
            pevt2 = asyncio.Event()

            async def pcoro2():
                pevt2.set()
                await asyncio.Event().wait()

            piden2 = cell.addPassiveCoro(pcoro2)
            await asyncio.wait_for(pevt2.wait(), timeout=2)

            # removing a running passive coro cancels it
            task = cell.passivecoros[piden2].get('task')
            await cell.delPassiveCoro(piden2)
            self.false(cell.isPassiveCoro(piden2))
            self.true(task.done())

            await cell.delPassiveCoro(piden)
            self.eq(['passive', 'passive:cancel'], order)

            await cell.delActiveCoro(aiden)
            await cell.setCellActive(True)

            # fini of a passive cell cancels its running passive coros
            await cell.setCellActive(False)

            pevt3 = asyncio.Event()
            pcanc = asyncio.Event()

            async def pcoro3():
                pevt3.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    pcanc.set()
                    raise

            piden3 = cell.addPassiveCoro(pcoro3)
            await asyncio.wait_for(pevt3.wait(), timeout=2)

            task = cell.passivecoros[piden3].get('task')
            self.false(task.done())

            await cell.fini()
            self.true(pcanc.is_set())
            self.true(task.done())

        # a passive coro added before the boot role is set waits for it
        bootruns = []
        bootadds = []
        phases = []
        bootevt = asyncio.Event()

        class BootCell(s_cell.Cell):

            async def initServiceStorage(self):

                async def bootcoro():
                    bootruns.append(self.readonly)
                    bootevt.set()
                    await asyncio.Event().wait()

                phases.append(self.bootphase)
                self.piden = self.addPassiveCoro(bootcoro)
                bootadds.append(self.passivecoros[self.piden].get('task'))

            async def initNexusSubsystem(self):
                phases.append(self.bootphase)
                await super().initNexusSubsystem()
                phases.append(self.bootphase)

            async def initServiceRuntime(self):
                phases.append(self.bootphase)
                await super().initServiceRuntime()

            async def initServiceNetwork(self):
                phases.append(self.bootphase)
                await super().initServiceNetwork()

        bootphases = [
            s_const.BOOT_PHASE_STORAGE,
            s_const.BOOT_PHASE_STORAGE,
            s_const.BOOT_PHASE_NEXUS,
            s_const.BOOT_PHASE_RUNTIME,
            s_const.BOOT_PHASE_NETWORK,
        ]

        with self.getTestDir() as dirn:

            # booting active never starts it
            async with await BootCell.anit(dirn) as cell:
                self.eq(s_const.BOOT_PHASE_NETWORK, cell.bootphase)
                self.true(cell.isactive)
                self.none(cell.passivecoros[cell.piden].get('task'))

            self.eq(bootphases, phases)
            self.eq([None], bootadds)
            self.eq([], bootruns)

            # booting passive starts it once the boot role is set
            phases.clear()
            async with await BootCell.anit(dirn, readonly=True) as cell:
                self.eq(s_const.BOOT_PHASE_NETWORK, cell.bootphase)
                self.false(cell.isactive)
                self.nn(cell.passivecoros[cell.piden].get('task'))

                await asyncio.wait_for(bootevt.wait(), timeout=2)
                self.eq(bootphases, phases)
                self.eq([None, None], bootadds)
                self.eq([True], bootruns)

    async def test_advisory_locking(self):
        # fcntl not supported on windows
        self.thisHostMustNot(platform='windows')

        with self.getTestDir() as dirn:

            ctx = multiprocessing.get_context('spawn')

            evt1 = ctx.Event()

            proc = ctx.Process(target=lock_target, args=(dirn, evt1,))
            proc.start()

            self.true(evt1.wait(timeout=30))

            with self.raises(s_exc.FatalErr) as cm:
                async with await s_cell.Cell.anit(dirn) as cell:
                    pass

            self.eq(cm.exception.get('mesg'),
                    'Cannot start the cell, another process is already running it.')

            os.kill(proc.pid, signal.SIGTERM)
            proc.join(timeout=10)
            self.eq(proc.exitcode, 137)

    async def test_cell_backup_default(self):

        async with self.getTestCore() as core:

            foopath = s_common.genpath(core.dirn, 'backups', 'foo')
            barpath = s_common.genpath(core.dirn, 'backups', 'bar')

            await s_t_utils.pullBackup(core, foopath)
            await s_t_utils.pullBackup(core, barpath)

            self.true(os.path.isdir(foopath))
            self.true(os.path.isdir(barpath))

            # the backups directory is excluded from the captured snapshot
            foonest = s_common.genpath(core.dirn, 'backups', 'bar', 'backups')
            self.false(os.path.isdir(foonest))

    async def test_mirror_badiden(self):
        with self.getTestDir() as dirn:

            path00 = s_common.gendir(dirn, 'cell00')
            path01 = s_common.gendir(dirn, 'coll01')

            conf00 = {'dmon:listen': 'tcp://127.0.0.1:0/',
                      'https:port': 0,
                      'nexslog:en': True,
                      }
            async with self.getTestCell(s_cell.Cell, dirn=path00, conf=conf00) as cell00:

                conf01 = {'dmon:listen': 'tcp://127.0.0.1:0/',
                          'https:port': 0,
                          'parent': cell00.getLocalUrl(),
                          'nexslog:en': True,
                          }

                # Create the bad cell with its own guid
                async with self.getTestCell(s_cell.Cell, dirn=path01, conf={'nexslog:en': True}) as cell01:
                    pass

                with self.getLoggerStream('synapse.lib.nexus') as stream:
                    async with self.getTestCell(s_cell.Cell, dirn=path01, conf=conf01) as cell01:
                        await stream.expect('has different iden', timeout=2)
                        self.true(await cell01.nexsroot.waitfini(6))

    async def test_backup_restore_base(self):

        async with self.getTestAxon(conf={'auth:passwd': 'root'}) as axon:
            await axon.enter_context(self.withSetLoggingMock())
            addr, port = await axon.addHttpsPort(0)
            url = f'https+insecure://root:root@localhost:{port}/api/v3/axon/files/by/sha256/'

            # Make our first backup
            async with self.getTestCore() as core:
                self.len(1, await core.nodes('[inet:ip=1.2.3.4]'))

                # Punch in a value to the cell.yaml to ensure it persists
                core.conf['storm:log'] = True
                core.conf.reqConfValid()
                s_common.yamlmod({'storm:log': True}, core.dirn, 'cell.yaml')

                async with await axon.upload() as upfd:

                    async with core.getLocalProxy() as prox:

                        async for chunk in s_t_utils.iterBackupData(prox):
                            await upfd.write(chunk)

                        size, sha256 = await upfd.save()
                        await asyncio.sleep(0)

            furl = f'{url}{s_common.ehex(sha256)}'

            # Happy test for URL based restore.
            with self.setTstEnvars(SYN_RESTORE_HTTPS_URL=furl):
                with self.getTestDir() as cdir:
                    # Restore works, and the download used the Cortex's own default User-Agent
                    # -- computed via the classmethod, since _initBootRestore() runs before any
                    # Cortex instance (and so before self._useragent) exists
                    with self.getLoggerStream('synapse.lib.cell') as stream, \
                            self.getLoggerStream('tornado.access') as accesslog:
                        argv = [cdir, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                        async with await s_cortex.Cortex.initFromArgv(argv) as core:
                            await stream.expect('Restoring cortex from SYN_RESTORE_HTTPS_URL', timeout=6)
                            self.len(1, await core.nodes('inet:ip=1.2.3.4'))
                            self.true(core.conf.get('storm:log'))

                    accesslog.seek(0)
                    restoremesg = [mesg for mesg in accesslog.jsonlines()
                                  if 'files/by/sha256' in mesg.get('params', {}).get('uri', '')][0]
                    self.eq(restoremesg['params']['headers'].get('user-agent'),
                            s_cortex.Cortex.getDefaultUserAgent())

                    # Turning the service back on with the restore URL is fine too.
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        argv = [cdir, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                        async with await s_cortex.Cortex.initFromArgv(argv) as core:
                            self.len(1, await core.nodes('inet:ip=1.2.3.4'))

                            # Take a backup of the cell with the restore.done file in place
                            async with await axon.upload() as upfd:
                                async with core.getLocalProxy() as prox:
                                    async for chunk in s_t_utils.iterBackupData(prox):
                                        await upfd.write(chunk)

                                    size, sha256r = await upfd.save()
                                    await asyncio.sleep(0)

                    stream.seek(0)
                    logs = stream.read()
                    self.notin('Restoring from url', logs)

                    # grab the restore iden for later use
                    rpath = s_common.genpath(cdir, 'restore.done')
                    with s_common.genfile(rpath) as fd:
                        doneiden = fd.read().decode().strip()
                    self.true(s_common.isguid(doneiden))

                    # Restoring into a directory that has been used previously should wipe out
                    # all of the existing content of that directory. Remove the restore.done file
                    # to force the restore from happening again.
                    os.unlink(rpath)
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        argv = [cdir, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                        async with await s_cortex.Cortex.initFromArgv(argv) as core:
                            await stream.expect('Removing existing', timeout=6)
                            self.len(1, await core.nodes('inet:ip=1.2.3.4'))

            # Restore a backup which has an existing restore.done file in it - that marker file will get overwritten
            furl2 = f'{url}{s_common.ehex(sha256r)}'
            with self.setTstEnvars(SYN_RESTORE_HTTPS_URL=furl2):
                with self.getTestDir() as cdir:
                    # Restore works
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        argv = [cdir, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                        async with await s_cortex.Cortex.initFromArgv(argv) as core:
                            await stream.expect('Restoring cortex from SYN_RESTORE_HTTPS_URL', timeout=6)
                            self.len(1, await core.nodes('inet:ip=1.2.3.4'))

                    rpath = s_common.genpath(cdir, 'restore.done')
                    with s_common.genfile(rpath) as fd:
                        second_doneiden = fd.read().decode().strip()
                        self.true(s_common.isguid(second_doneiden))
                    self.ne(doneiden, second_doneiden)

    async def test_cell_mirrorboot_failure(self):
        async with self.getTestAha() as aha:  # type: s_aha.AhaCell

            with self.getTestDir() as dirn:
                cdr0 = s_common.genpath(dirn, 'cell00')
                cdr1 = s_common.genpath(dirn, 'cell01')

                async with self.addSvcToAha(aha, '00.cell', s_t_utils.TestCell00, dirn=cdr0) as cell00:

                    conf = {'parent': 'aha://cell...'}
                    with self.raises(s_exc.FatalErr) as cm:
                        async with self.getTestCell(conf=conf, dirn=cdr1) as cell01:
                            self.fail('Cell01 should never boot')
                    self.isin('No aha:provision configuration has been provided to allow the service to bootstrap',
                              cm.exception.get('mesg'))

                    provurl = await aha.addAhaSvcProv('01.cell')
                    conf = self.getCellConf({'aha:provision': provurl})
                    async with self.getTestCell(conf=conf, dirn=cdr1) as cell01:
                        await cell01.sync()
                    os.unlink(s_common.genpath(cdr1, 'cell.guid'))

                    conf = self.getCellConf({'aha:provision': provurl})
                    with self.raises(s_exc.FatalErr) as cm:
                        async with self.getTestCell(conf=conf, dirn=cdr1) as cell01:
                            self.fail('Cell01 should never boot')
                    self.isin('The aha:provision URL guid matches the service prov.done guid',
                              cm.exception.get('mesg'))

    async def test_cell_mirror_bootstrap_err(self):
        # a terminal err from the leader stream during mirror clone bootstrap
        # surfaces as a SynErr and prevents the mirror from booting.
        async with self.getTestAha() as aha:
            with self.getTestDir() as dirn:
                dirn00 = s_common.genpath(dirn, 'cell00')
                dirn01 = s_common.genpath(dirn, 'cell01')

                async with self.addSvcToAha(aha, '00.cell', s_t_utils.TestCell00, dirn=dirn00):

                    with mock.patch.object(s_cell.Cell, '_backupProcHandoff', staticmethod(_boomProcHandoff)):
                        with self.raises(s_exc.SynErr) as cm:
                            async with self.addSvcToAha(aha, '01.cell', s_t_utils.TestCell00, dirn=dirn01,
                                                        provinfo={'mirror': '00.cell'}):
                                self.fail('mirror should never boot')

                    self.isin('Error bootstrapping mirror backup', cm.exception.get('mesg'))

    async def test_backup_restore_aha(self):
        # do a mirror provisioning of a Cell
        # promote the mirror to being a leader
        # ensure the mirror has a
        # backup the mirror
        # restore the backup
        async with self.getTestAha() as aha:  # type: s_aha.AhaCell
            await aha.enter_context(self.withSetLoggingMock())
            with self.getTestDir() as dirn:
                cdr0 = s_common.genpath(dirn, 'core00')
                cdr1 = s_common.genpath(dirn, 'core01')
                adr0 = s_common.genpath(dirn, 'axon00')
                bdr0 = s_common.genpath(dirn, 'back00')
                bdr1 = s_common.genpath(dirn, 'back01')

                async with self.addSvcToAha(aha, '00.axon', s_axon.Axon, conf={'auth:passwd': 'root'},
                                            dirn=adr0) as axon00:
                    addr, port = await axon00.addHttpsPort(0)
                    url = f'https+insecure://root:root@localhost:{port}/api/v3/axon/files/by/sha256/'

                    async with self.addSvcToAha(aha, '00.core', s_cortex.Cortex, dirn=cdr0) as core00:
                        async with self.addSvcToAha(aha, '01.core', s_cortex.Cortex, dirn=cdr1) as core01:
                            self.len(1, await core00.nodes('[inet:asn=0]'))
                            await core01.sync()
                            self.len(1, await core01.nodes('inet:asn=0'))

                            self.true(core00.isactive)
                            self.false(core01.isactive)

                            await core01.promote()

                            self.true(core01.isactive)
                            self.false(core00.isactive)

                            modinfo = s_common.yamlload(core00.dirn, 'cell.mods.yaml')
                            self.none(modinfo)
                            modinfo = s_common.yamlload(core01.dirn, 'cell.mods.yaml')
                            self.none(modinfo)

                            async with await axon00.upload() as upfd:
                                async with core00.getLocalProxy() as prox:
                                    async for chunk in s_t_utils.iterBackupData(prox):
                                        await upfd.write(chunk)

                                    size, sha256 = await upfd.save()
                                    await asyncio.sleep(0)

                    # the original cortex cluster is gone; remove its ( now offline )
                    # services so the leadership term for the type is popped and the
                    # restored service can take leadership of a fresh cluster.
                    await aha.delAhaSvc('00.core...')
                    await aha.delAhaSvc('01.core...')

                    furl = f'{url}{s_common.ehex(sha256)}'
                    purl = await aha.addAhaSvcProv('00.mynewcortex')

                    with self.setTstEnvars(SYN_RESTORE_HTTPS_URL=furl,
                                           SYN_CORTEX_AHA_PROVISION=purl):
                        # Restore works
                        with self.getLoggerStream('synapse.lib.cell') as stream:
                            argv = [bdr0, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                            async with await s_cortex.Cortex.initFromArgv(argv) as bcree00:
                                await stream.expect('Restoring cortex from SYN_RESTORE_HTTPS_URL', timeout=6)
                                self.len(1, await bcree00.nodes('inet:asn=0'))
                                self.len(1, await bcree00.nodes('[inet:asn=1234]'))

                                rpath = s_common.genpath(bdr0, 'restore.done')
                                with s_common.genfile(rpath) as fd:
                                    doneiden = fd.read().decode().strip()
                                    self.true(s_common.isguid(doneiden))

                                # Restore the backup as a mirror of the mynewcortex
                                purl = await aha.addAhaSvcProv('01.mynewcortex')
                                stream.clear()
                                with self.setTstEnvars(SYN_RESTORE_HTTPS_URL=furl,
                                                       SYN_CORTEX_AHA_PROVISION=purl):
                                    argv = [bdr1, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                                    async with await s_cortex.Cortex.initFromArgv(argv) as bcree01:
                                        await stream.expect('Restoring cortex from SYN_RESTORE_HTTPS_URL', timeout=6)
                                        self.true(bcree00.isactive)
                                        self.false(bcree01.isactive)

                                        await bcree01.sync()
                                        self.len(1, await bcree01.nodes('[inet:asn=8675]'))
                                        self.len(1, await bcree00.nodes('inet:asn=8675'))

    async def test_backup_restore_double_promote_aha(self):
        # do a mirror provisioning of a Cell
        # promote the mirror to being a leader
        # ensure the mirror has a
        # backup the mirror
        # restore the backup
        async with self.getTestAha() as aha:  # type: s_aha.AhaCell
            await aha.enter_context(self.withSetLoggingMock())
            with self.getTestDir() as dirn:
                cdr0 = s_common.genpath(dirn, 'core00')
                cdr1 = s_common.genpath(dirn, 'core01')
                adr0 = s_common.genpath(dirn, 'axon00')
                bdr0 = s_common.genpath(dirn, 'back00')
                bdr1 = s_common.genpath(dirn, 'back01')

                async with self.addSvcToAha(aha, '00.axon', s_axon.Axon, conf={'auth:passwd': 'root'},
                                            dirn=adr0) as axon00:
                    addr, port = await axon00.addHttpsPort(0)
                    url = f'https+insecure://root:root@localhost:{port}/api/v3/axon/files/by/sha256/'

                    async with self.addSvcToAha(aha, '00.core', s_cortex.Cortex, dirn=cdr0) as core00:
                        async with self.addSvcToAha(aha, '01.core', s_cortex.Cortex, dirn=cdr1) as core01:
                            self.len(1, await core00.nodes('[inet:asn=0]'))
                            await core01.sync()
                            self.len(1, await core01.nodes('inet:asn=0'))

                            self.true(core00.isactive)
                            self.false(core01.isactive)

                            await core01.promote()

                            self.true(core01.isactive)
                            self.false(core00.isactive)

                            modinfo = s_common.yamlload(core00.dirn, 'cell.mods.yaml')
                            self.none(modinfo)
                            modinfo = s_common.yamlload(core01.dirn, 'cell.mods.yaml')
                            self.none(modinfo)

                            # Promote core00 back to being the leader
                            await core00.promote()
                            self.true(core00.isactive)
                            self.false(core01.isactive)

                            modinfo = s_common.yamlload(core00.dirn, 'cell.mods.yaml')
                            self.none(modinfo)
                            modinfo = s_common.yamlload(core01.dirn, 'cell.mods.yaml')
                            self.none(modinfo)

                            # Backup the mirror (core01) which points to the core00
                            async with await axon00.upload() as upfd:
                                async with core01.getLocalProxy() as prox:
                                    tot_chunks = 0
                                    async for chunk in s_t_utils.iterBackupData(prox):
                                        await upfd.write(chunk)
                                        tot_chunks += len(chunk)

                                    size, sha256 = await upfd.save()
                                    self.eq(size, tot_chunks)

                    # the original cortex cluster is gone; remove its ( now offline )
                    # services so the leadership term for the type is popped and the
                    # restored service can take leadership of a fresh cluster.
                    await aha.delAhaSvc('00.core...')
                    await aha.delAhaSvc('01.core...')

                    furl = f'{url}{s_common.ehex(sha256)}'
                    purl = await aha.addAhaSvcProv('00.mynewcortex')

                    with self.setTstEnvars(SYN_RESTORE_HTTPS_URL=furl,
                                           SYN_CORTEX_AHA_PROVISION=purl):
                        # Restore works
                        with self.getLoggerStream('synapse.lib.cell') as stream:
                            argv = [bdr0, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                            async with await s_cortex.Cortex.initFromArgv(argv) as bcree00:
                                await stream.expect('Restoring cortex from SYN_RESTORE_HTTPS_URL', timeout=6)
                                self.len(1, await bcree00.nodes('inet:asn=0'))
                                self.len(1, await bcree00.nodes('[inet:asn=1234]'))

                                rpath = s_common.genpath(bdr0, 'restore.done')
                                with s_common.genfile(rpath) as fd:
                                    doneiden = fd.read().decode().strip()
                                    self.true(s_common.isguid(doneiden))

                                # Restore the backup as a mirror of the mynewcortex
                                purl = await aha.addAhaSvcProv('01.mynewcortex')
                                stream.clear()
                                with self.setTstEnvars(SYN_RESTORE_HTTPS_URL=furl,
                                                       SYN_CORTEX_AHA_PROVISION=purl):
                                    argv = [bdr1, '--https', '0', '--telepath', 'tcp://127.0.0.1:0']
                                    async with await s_cortex.Cortex.initFromArgv(argv) as bcree01:
                                        await stream.expect('Restoring cortex from SYN_RESTORE_HTTPS_URL', timeout=6)
                                        self.true(bcree00.isactive)
                                        self.false(bcree01.isactive)

                                        await bcree01.sync()
                                        self.len(1, await bcree01.nodes('[inet:asn=8675]'))
                                        self.len(1, await bcree00.nodes('inet:asn=8675'))

    async def test_cell_minspace(self):

        with self.raises(s_exc.LowSpace):
            conf = {'limit:disk:free': 100}
            async with self.getTestCore(conf=conf) as core:
                pass

        _ntuple_diskusage = collections.namedtuple('usage', 'total used free')

        def full_disk(dirn):
            return _ntuple_diskusage(100, 96, 4)

        revt = asyncio.Event()
        addWriteHold = s_nexus.NexsRoot.addWriteHold
        delWriteHold = s_nexus.NexsRoot.delWriteHold
        async def wrapAddWriteHold(root, reason):
            retn = await addWriteHold(root, reason)
            revt.set()
            return retn

        async def wrapDelWriteHold(root, reason):
            retn = await delWriteHold(root, reason)
            revt.set()
            return retn

        errmsg = 'Insufficient free space on disk.'

        with mock.patch.object(s_cell.Cell, 'FREE_SPACE_CHECK_FREQ', 0.1), \
             mock.patch.object(s_nexus.NexsRoot, 'addWriteHold', wrapAddWriteHold), \
             mock.patch.object(s_nexus.NexsRoot, 'delWriteHold', wrapDelWriteHold):

            async with self.getTestCore() as core:

                # This tmp_reason assertion seems counter-intuitive at first; but it's really
                # asserting that the message which was incorrectly being logged is no longer logged.
                log_enable_writes = f'Free space on {core.dirn} above minimum threshold'
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    await core.nexsroot.addWriteHold(tmp_reason := 'something else')
                self.eq(stream.getvalue(), '')

                await core.nexsroot.delWriteHold(tmp_reason)
                revt.clear()

                self.len(1, await core.nodes('[inet:fqdn=vertex.link]'))

                with mock.patch('shutil.disk_usage', full_disk):
                    self.true(await asyncio.wait_for(revt.wait(), 1))

                    msgs = await core.stormlist('[inet:fqdn=newp.fail]')
                    self.stormIsInErr(errmsg, msgs)

                revt.clear()
                self.true(await asyncio.wait_for(revt.wait(), 1))

                self.len(1, await core.nodes('[inet:fqdn=foo.com]'))

            with self.getTestDir() as dirn:

                path00 = s_common.gendir(dirn, 'core00')
                path01 = s_common.gendir(dirn, 'core01')

                conf = {'limit:disk:free': 0}
                async with self.getTestCore(dirn=path00, conf=conf) as core00:
                    await core00.nodes('[ inet:ip=1.2.3.4 ]')

                s_tools_backup.backup(path00, path01)

                async with self.getTestCore(dirn=path00, conf=conf) as core00:

                    core01conf = {'parent': core00.getLocalUrl()}

                    async with self.getTestCore(dirn=path01, conf=core01conf) as core01:

                        await core01.sync()

                        revt.clear()
                        with mock.patch('shutil.disk_usage', full_disk):
                            self.true(await asyncio.wait_for(revt.wait(), 1))

                            msgs = await core01.stormlist('[inet:fqdn=newp.fail]')
                            self.stormIsInErr(errmsg, msgs)
                            msgs = await core01.stormlist('[inet:fqdn=newp.fail]')
                            self.stormIsInErr(errmsg, msgs)
                            self.len(1, await core00.nodes('[ inet:ip=2.3.4.5 ]'))

                            offs = await core00.getNexsIndx()
                            self.false(await core01.waitNexsOffs(offs, 1))

                            self.len(1, await core01.nodes('inet:ip=1.2.3.4'))
                            self.len(0, await core01.nodes('inet:ip=2.3.4.5'))
                            revt.clear()

                        revt.clear()
                        self.true(await asyncio.wait_for(revt.wait(), 1))
                        await core01.sync()

                        self.len(1, await core01.nodes('inet:ip=1.2.3.4'))
                        self.len(1, await core01.nodes('inet:ip=2.3.4.5'))

        with mock.patch.object(s_cell.Cell, 'FREE_SPACE_CHECK_FREQ', 600):

            async with self.getTestCore() as core:

                with mock.patch.object(s_lmdbslab.Slab, 'DEFAULT_MAPSIZE', 100000):
                    layr = await core.addLayer()
                    layriden = layr.get('iden')
                    view = await core.addView({'layers': (layriden,)})
                    viewiden = view.get('iden')

                    with mock.patch('shutil.disk_usage', full_disk):
                        opts = {'view': viewiden}
                        msgs = await core.stormlist('for $x in $lib.range(20000) {[inet:ip=([4, $x])]}', opts=opts)
                        self.stormIsInErr(errmsg, msgs)
                        nodes = await core.nodes('inet:ip', opts=opts)
                        self.gt(len(nodes), 0)
                        self.lt(len(nodes), 20000)

            async with self.getTestCore() as core:

                def spaceexc(self):
                    raise Exception('foo')

                with mock.patch.object(s_lmdbslab.Slab, 'DEFAULT_MAPSIZE', 100000), \
                     mock.patch.object(s_cell.Cell, 'checkFreeSpace', spaceexc):
                    layr = await core.addLayer()
                    layriden = layr.get('iden')
                    view = await core.addView({'layers': (layriden,)})
                    viewiden = view.get('iden')

                    opts = {'view': viewiden}
                    with self.getLoggerStream('synapse.lib.lmdbslab') as stream:
                        msgs = await core.stormlist('for $x in $lib.range(200) {[test:int=$x]}', opts=opts)
                        await stream.expect('Error during slab resize callback - foo', timeout=30)

        async with self.getTestCore() as core:

            await core.nexsroot.addWriteHold('LOLWRITE TESTING')

            msgs = await core.stormlist('[inet:fqdn=newp.fail]')

            self.stormIsInErr('LOLWRITE TESTING', msgs)

            await core.nexsroot.delWriteHold('LOLWRITE TESTING')

            core.nexsroot.readonly = True
            with self.raises(s_exc.IsReadOnly):
                core.nexsroot.reqNotReadOnly()

    async def test_cell_onboot_optimize(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                layriden = await core.callStorm('return($lib.layer.get().iden)')

                # to test run the tmp cleanup on boot logic
                with s_common.genfile(dirn, 'tmp', 'junk.text') as fd:
                    fd.write(b'asdf\n')

                tmpd = s_common.gendir(dirn, 'tmp', 'hehe')
                with s_common.genfile(tmpd, 'haha.text') as fd:
                    fd.write(b'lolz\n')

            lmdbfile = s_common.genpath(dirn, 'layers', layriden, 'layer_v2.lmdb', 'data.mdb')
            stat00 = os.stat(lmdbfile)

            with self.getLoggerStream('synapse.lib.cell') as stream:

                conf = {'onboot:optimize': True}
                async with self.getTestCore(dirn=dirn, conf=conf) as core:
                    info = await core.getCellInfo()
                    optimized = info.get('optimized')
                    self.nn(optimized)
                    self.nn(optimized['init']['time'])
                    self.nn(optimized['init']['size'])
                    self.nn(optimized['fini']['time'])
                    self.nn(optimized['fini']['size'])
                    self.le(optimized['init']['time'], optimized['fini']['time'])

            await stream.expect('onboot optimization complete!')

            stat01 = os.stat(lmdbfile)
            self.ne(stat00.st_ino, stat01.st_ino)

            # Verify optimization record persists across restarts without optimization
            async with self.getTestCore(dirn=dirn) as core:
                info = await core.getCellInfo()
                self.eq(info.get('optimized'), optimized)

            _ntuple_stat = collections.namedtuple('stat', 'st_dev st_mode st_blocks st_size')
            realstat = os.stat
            def diffdev(path):
                real = realstat(path)
                if path.endswith('mdb'):
                    return _ntuple_stat(1, real.st_mode, real.st_blocks, real.st_size)
                elif path.endswith('tmp'):
                    return _ntuple_stat(2, real.st_mode, real.st_blocks, real.st_size)
                return real

            with mock.patch('os.stat', diffdev):
                with self.getLoggerStream('synapse.lib.cell') as stream:

                    conf = {'onboot:optimize': True}
                    async with self.getTestCore(dirn=dirn, conf=conf) as core:
                        pass

                stream.seek(0)
                buf = stream.read()
                self.notin('onboot optimization complete!', buf)
                await stream.expect('not on the same volume')

            # Local backup files are skipped
            async with self.getTestCore(dirn=dirn) as core:
                await s_t_utils.pullBackup(core, s_common.genpath(core.dirn, 'backups', 'bkup'))

            with self.getLoggerStream('synapse.lib.cell') as stream:

                conf = {'onboot:optimize': True}
                async with self.getTestCore(dirn=dirn, conf=conf) as core:
                    pass

            await stream.expect('Skipping backup file')
            await stream.expect('onboot optimization complete!')

            # Verify the per-slab progress heartbeat logs while a slab copy is
            # still in-flight, so long-running optimizations are not silent.
            realsaveto = s_lmdbslab.LmdbBackup.saveto

            async def slowsaveto(self, dstdir):
                await asyncio.sleep(0.2)
                await realsaveto(self, dstdir)

            with mock.patch.object(s_lmdbslab.LmdbBackup, 'saveto', slowsaveto), \
                    mock.patch.object(s_cell, 'ONBOOT_OPTIMIZE_PROGRESS_SECS', 0.01):

                with self.getLoggerStream('synapse.lib.cell') as stream:

                    conf = {'onboot:optimize': True}
                    async with self.getTestCore(dirn=dirn, conf=conf) as core:
                        pass

            await stream.expect('still optimizing')
            await stream.expect('finished optimizing')
            await stream.expect('onboot optimization complete!')

    async def test_cell_gc(self):
        async with self.getTestCore() as core:
            async with core.getLocalProxy() as proxy:
                self.nn(await proxy.runGcCollect())
                info = await proxy.getGcInfo()
                self.nn(info['stats'])
                self.nn(info['threshold'])

    async def test_cell_reload_api(self):
        async with self.getTestCell(s_t_utils.ReloadCell) as cell:  # type: s_t_utils.ReloadCell
            async with cell.getLocalProxy() as prox:

                # No registered reload functions yet
                names = await prox.getReloadableSystems()
                self.len(0, names)
                # No functions to run yet
                self.eq({}, await prox.reload())

                # Add reload func and get its name
                await cell.addTestReload()
                names = await prox.getReloadableSystems()
                self.len(1, names)
                name = names[0]

                # Reload by name
                self.false(cell._reloaded)
                self.eq({name: (True, True)}, await cell.reload(name))
                self.true(cell._reloaded)

                # Add a second function
                await cell.addTestBadReload()

                # Reload all registered functions
                cell._reloaded = False
                ret = await cell.reload()
                self.eq(ret.get('testreload'), (True, True))
                fail = ret.get('badreload')
                self.false(fail[0])
                self.eq('ZeroDivisionError', fail[1][0])
                self.eq('division by zero', fail[1][1].get('mesg'))
                self.true(cell._reloaded)

                # Attempting to call a value by name that doesn't exist fails
                with self.raises(s_exc.NoSuchName) as cm:
                    await cell.reload(subsystem='newp')
                self.eq('newp', cm.exception.get('name'))
                self.isin('newp', cm.exception.get('mesg'))

    async def test_cell_reload_sighup(self):

        with self.getTestDir() as dirn:

            ctx = multiprocessing.get_context('spawn')

            evt1 = ctx.Event()
            evt2 = ctx.Event()

            proc = ctx.Process(target=reload_target, args=(dirn, evt1, evt2))
            proc.start()

            self.true(evt1.wait(timeout=30))

            async with await s_telepath.openurl(f'cell://{dirn}') as prox:
                cnfo = await prox.getCellInfo()
                self.false(cnfo.get('cell', {}).get('reloaded'))

                os.kill(proc.pid, signal.SIGHUP)
                evt2.wait(timeout=10)

                cnfo = await prox.getCellInfo()
                self.true(cnfo.get('cell', {}).get('reloaded'))

            os.kill(proc.pid, signal.SIGTERM)
            proc.join(timeout=10)
            self.eq(proc.exitcode, 137)

    async def test_cell_reload_https(self):
        async with self.getTestCell(s_t_utils.ReloadCell) as cell:  # type: s_t_utils.ReloadCell
            async with cell.getLocalProxy() as prox:

                await cell.auth.rootuser.setPasswd('root')
                hhost, hport = await cell.addHttpsPort(0, host='127.0.0.1')

                # Tornado >=6.5.0 caps websocket_ping_timeout at websocket_ping_interval,
                # so both must be set explicitly to keep a generous grace period for
                # slow/loaded pong responses (e.g. the beholder websocket below).
                httpopts = await cell._getCellHttpOpts()
                self.eq(httpopts['websocket_ping_interval'], 30)
                self.eq(httpopts['websocket_ping_timeout'], 30)

                names = await prox.getReloadableSystems()
                self.ge(len(names), 1)

                bitems = []
                bdone = asyncio.Event()

                def get_pem_cert():
                    # Only run this in a executor thread
                    ctx = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    conn = socket.create_connection((hhost, hport))
                    sock = ctx.wrap_socket(conn)
                    sock.settimeout(60)
                    der_cert = sock.getpeercert(binary_form=True)
                    # Close the TLS session down cleanly with a close_notify. The server
                    # then reads EOF rather than hitting EPIPE while writing its alert, and
                    # OpenSSL reports an errno set that way against the next TLS read of any
                    # connection in this process, which kills the beholder websocket below.
                    try:
                        sock.unwrap()
                    except OSError:  # pragma: no cover
                        pass
                    sock.close()
                    conn.close()
                    return ssl.DER_cert_to_PEM_cert(der_cert)

                original_cert = await s_coro.executor(get_pem_cert)
                ocert = c_x509.load_pem_x509_certificate(original_cert.encode())
                cname = ocert.subject.get_attributes_for_oid(c_x509.NameOID.COMMON_NAME)[0].value
                self.eq(cname, 'reloadcell')

                # Start a beholder session that runs over TLS

                async with self.getHttpSess(auth=('root', 'root'), port=hport) as bsess:

                    async with bsess.ws_connect(f'wss://localhost:{hport}/api/v3/behold') as sock:

                        async def beholdConsumer():
                            while not cell.isfini:
                                mesg = await sock.receive_json()
                                data = mesg.get('data')
                                if data.get('event') == 'user:add':
                                    bitems.append(data)
                                if len(bitems) == 2:
                                    bdone.set()
                                    break

                        await sock.send_json({'type': 'call:init'})
                        initmesg = await asyncio.wait_for(sock.receive_json(), timeout=12)
                        self.eq(initmesg['type'], 'init')

                        fut = cell.schedCoro(beholdConsumer())

                        async with self.getHttpSess(auth=('root', 'root'), port=hport) as sess:
                            resp = await sess.get(f'https://localhost:{hport}/api/v3/healthcheck')
                            answ = await resp.json()
                            self.eq('ok', answ['status'])

                        await cell.addUser('alice')

                        # Generate and save new SSL material....
                        pkeypath = os.path.join(cell.dirn, 'sslkey.pem')
                        certpath = os.path.join(cell.dirn, 'sslcert.pem')

                        tdir = s_common.gendir(cell.dirn, 'tmp')
                        with s_common.getTempDir(dirn=tdir) as dirn:
                            cdir = s_certdir.CertDir(path=(dirn,))
                            pkey, cert = cdir.genHostCert('SomeTestCertificate')
                            cdir.savePkeyPem(pkey, pkeypath)
                            cdir.saveCertPem(cert, certpath)

                        # reload listeners
                        await cell.reload()

                        reloaded_cert = await s_coro.executor(get_pem_cert)
                        rcert = c_x509.load_pem_x509_certificate(reloaded_cert.encode())
                        rname = rcert.subject.get_attributes_for_oid(c_x509.NameOID.COMMON_NAME)[0].value
                        self.eq(rname, 'SomeTestCertificate')

                        async with self.getHttpSess(auth=('root', 'root'), port=hport) as sess:
                            resp = await sess.get(f'https://localhost:{hport}/api/v3/healthcheck')
                            answ = await resp.json()
                            self.eq('ok', answ['status'])

                        await cell.addUser('bob')

                        # The consumer task returns once both events arrive. Awaiting the task
                        # itself reports whatever killed it, rather than a bare timeout.
                        await asyncio.wait_for(fut, timeout=12)
                        self.true(bdone.is_set())

                        users = {m.get('info', {}).get('name') for m in bitems}
                        self.eq(users, {'alice', 'bob'})

    async def test_cell_https_tls_sess_abandon(self):
        '''
        A TLS session which a client abandons leaves other TLS connections alone.

        Notes:
            An abandoned session makes OpenSSL write an alert to a dead socket, and
            without ``ssl.OP_IGNORE_UNEXPECTED_EOF`` on the listener SSL context, the
            EPIPE from that write stays on OpenSSL's per thread error queue and
            surfaces as a spurious ``BrokenPipeError`` on the next TLS read of any
            connection in this process. The beholder websocket here is a connection
            which reads server pushed data, so it is the one which gets torn down.
        '''
        async with self.getTestCell() as cell:

            await cell.auth.rootuser.setPasswd('root')
            hhost, hport = await cell.addHttpsPort(0, host='127.0.0.1')

            def abandonTlsSess():
                # Only run this in a executor thread. Complete the TLS handshake and
                # abandon the session without a close_notify.
                ctx = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                conn = socket.create_connection((hhost, hport))
                sock = ctx.wrap_socket(conn)
                sock.settimeout(60)
                sock.getpeercert(binary_form=True)
                sock.close()
                conn.close()

            async with self.getHttpSess(auth=('root', 'root'), port=hport) as bsess:

                async with bsess.ws_connect(f'wss://localhost:{hport}/api/v3/behold') as sock:

                    async def waitUserAdd(name):
                        while True:
                            data = (await sock.receive_json()).get('data')
                            if data.get('event') != 'user:add':
                                continue

                            self.eq(data['info']['name'], name)
                            return

                    await sock.send_json({'type': 'call:init'})
                    initmesg = await asyncio.wait_for(sock.receive_json(), timeout=12)
                    self.eq(initmesg['type'], 'init')

                    for indx in range(4):

                        await s_coro.executor(abandonTlsSess)

                        name = f'user{indx:02d}'
                        await cell.addUser(name)
                        await asyncio.wait_for(waitUserAdd(name), timeout=12)

    async def test_cell_user_api_key(self):
        async with self.getTestCell(s_cell.Cell) as cell:

            await cell.auth.rootuser.setPasswd('root')
            root = cell.auth.rootuser.iden

            lowuser = await cell.addUser('lowuser')
            lowuser = lowuser.get('iden')

            hhost, hport = await cell.addHttpsPort(0, host='127.0.0.1')

            rtk0, rtdf0 = await cell.addUserApiKey(root, name='Test Token')
            bkk0, bkdf0 = await cell.addUserApiKey(root, name='Backup Token')

            self.notin('exipres', rtdf0)

            async with cell.getLocalProxy() as prox:
                isok, valu = await prox.checkUserApiKey(rtk0)
            self.true(isok)
            self.eq(valu.get('kdef'), rtdf0)
            udef = valu.get('udef')
            self.eq(udef.get('iden'), root)
            self.eq(udef.get('name'), 'root')

            isok, valu = await cell.checkUserApiKey(rtk0 + 'newp')
            self.false(isok)
            self.eq(valu, {'mesg': 'API key is malformed.'})

            badkey = base64.b64encode(s_common.uhex(rtdf0.get('iden')) + b'X' * 16, altchars=b'-_').decode('utf-8')
            isok, valu = await cell.checkUserApiKey(badkey)
            self.false(isok)
            self.eq(valu, {'mesg': f'API key shadow mismatch: {rtdf0.get("iden")}',
                           'user': root, 'name': 'root'})

            allkeys = []
            async for kdef in cell.getApiKeys():
                allkeys.append(kdef)
            self.len(2, allkeys)
            _kdefs = [rtdf0, bkdf0]
            for kdef in allkeys:
                self.eq(kdef.get('user'), root)
                self.isin(kdef, _kdefs)
                _kdefs.remove(kdef)
            self.len(0, _kdefs)

            rootkeys = await cell.listUserApiKeys(root)
            self.eq(allkeys, rootkeys)

            lowkeys = await cell.listUserApiKeys(lowuser)
            self.len(0, lowkeys)

            async with self.getHttpSess(port=hport) as sess:

                headers0 = {'X-API-KEY': rtk0}

                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', headers=headers0,
                                       json={'user': lowuser})
                answ = await resp.json()
                self.eq('ok', answ['status'])

                resp = await sess.get(f'https://localhost:{hport}/api/v3/auth/roles', headers=headers0)
                answ = await resp.json()
                self.eq('ok', answ['status'])

            # Change the token name
            rtdf0_new = await cell.modUserApiKey(rtdf0.get('iden'), 'name', 'Haha Key')
            self.eq(rtdf0_new.get('name'), 'Haha Key')

            # Verify duration arg for expiration is applied
            with self.raises(s_exc.BadArg):
                await cell.addUserApiKey(root, 'newp', duration=0)
            rtk1, rtdf1 = await cell.addUserApiKey(root, 'Expiring Token', duration=200000)
            self.eq(rtdf1.get('expires'), rtdf1.get('updated') + 200000)

            isok, info = await cell.checkUserApiKey(rtk1)
            self.true(isok)

            await asyncio.sleep(0.4)

            isok, info = await cell.checkUserApiKey(rtk1)
            self.false(isok)
            self.isin('API key is expired', info.get('mesg'))

            # Expired tokens fail...
            async with self.getHttpSess(port=hport) as sess:

                # Expired token fails
                headers2 = {'X-API-KEY': rtk1}
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', headers=headers2,
                                       json={'user': lowuser})
                self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)
                answ = await resp.json()
                self.eq('err', answ['status'])

            await cell.delUserApiKey(rtdf1.get('iden'))

            rtk3, rtdf3 = await cell.addUserApiKey(root, name='Test Token 3')

            async with self.getHttpSess(port=hport) as sess:

                # New token works
                headers2 = {'X-API-KEY': rtk3}
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', headers=headers2,
                                       json={'user': lowuser})
                answ = await resp.json()
                self.eq('ok', answ['status'])

                # Delete the token - it no longer works
                await cell.delUserApiKey(rtdf3.get('iden'))

                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', headers=headers2,
                                       json={'user': lowuser})
                self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)
                answ = await resp.json()
                self.eq('err', answ['status'])

                # Backup token works
                headers2 = {'X-API-KEY': bkk0}
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/onepass/issue', headers=headers2,
                                       json={'user': lowuser})
                answ = await resp.json()
                self.eq('ok', answ['status'])

            # Generate an API key for lowuser and delete the user. The token should be deleted as well.
            ltk0, ltdf0 = await cell.addUserApiKey(lowuser, name='Visi Token')
            self.eq(lowuser, ltdf0.get('user'))

            # A non-admin user can list their own API key metadata via the
            # CellApi without any permission -- even when the manage perm is
            # explicitly denied. Listing another user's keys still requires
            # ('auth', 'user', 'set', 'apikey').
            await cell.addUserRule(lowuser, (False, ('auth', 'self', 'set', 'apikey')))
            async with cell.getLocalProxy(user='lowuser') as lowprox:
                self.eq((ltdf0,), await lowprox.listUserApiKeys())

                with self.raises(s_exc.AuthDeny):
                    await lowprox.listUserApiKeys(useriden=root)

            await cell.delUserRule(lowuser, (False, ('auth', 'self', 'set', 'apikey')))

            async with self.getHttpSess(port=hport) as sess:

                # New token works
                headers2 = {'X-API-KEY': ltk0}
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/password/{lowuser}', headers=headers2,
                                       json={'passwd': 'secret'})
                answ = await resp.json()
                self.eq('ok', answ['status'])

                # Make some additional keys that will be deleted
                ktup0 = await cell.addUserApiKey(lowuser, name='1', duration=1)
                ktup1 = await cell.addUserApiKey(lowuser, name='2', duration=1)
                ktup2 = await cell.addUserApiKey(lowuser, name='3', duration=1)
                ktup3 = await cell.addUserApiKey(lowuser, name='4', duration=1)

                # We have bunch of API keys we can list
                allkeys = []
                async for kdef in cell.getApiKeys():
                    allkeys.append(kdef)
                self.len(5 + 2, allkeys)  # Root has two, lowuser has 5

                # Lock users cannot use their API keys
                await cell.setUserLocked(lowuser, True)
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/password/{lowuser}', headers=headers2,
                                       json={'passwd': 'secret'})
                self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)
                answ = await resp.json()
                self.eq('err', answ['status'])

                await cell.delUser(lowuser)
                resp = await sess.post(f'https://localhost:{hport}/api/v3/auth/password/{lowuser}', headers=headers2,
                                       json={'passwd': 'secret'})
                self.eq(resp.status, http.HTTPStatus.UNAUTHORIZED)
                answ = await resp.json()
                self.eq('err', answ['status'])

            with self.raises(s_exc.NoSuchUser):  # user was deleted...
                await cell.listUserApiKeys(lowuser)
            rootkeys = await cell.listUserApiKeys(root)
            self.len(2, rootkeys)  # Root has two

            # Ensure User meta was cleaned up from the user deletion, as well as
            # the api key db. Only two root keys should be left
            vals = set()
            # for key, vals in cell.slab.scanByPref(lowuse)
            i = 0
            for lkey, val in cell.slab.scanByFull(cell.usermetadb):
                i = i + 1
                suffix = lkey[16:]
                if suffix.startswith(b'apikey'):
                    kdef = s_msgpack.un(val)
                    vals.add(kdef.get('iden'))
            self.eq(i, 2)
            self.eq(vals, {bkdf0.get('iden'), rtdf0.get('iden')})

            i = 0
            users = set()
            for lkey, val in cell.slab.scanByFull(cell.apikeydb):
                i = i + 1
                users.add(s_common.ehex(val))
            self.eq(i, 2)
            self.eq(users, {root, })

            # Sad path coverage
            with self.raises(s_exc.BadArg):
                await cell.modUserApiKey(bkdf0.get('iden'), 'shadow', {'hehe': 'haha'})

            newp = s_common.guid()

            with self.raises(s_exc.NoSuchUser):
                await cell.addUserApiKey(newp, 'newp')

            with self.raises(s_exc.NoSuchIden):
                await cell.modUserApiKey(newp, 'name', 'newp')

            with self.raises(s_exc.NoSuchIden):
                await cell.delUserApiKey(newp)

    async def test_cell_iter_slab_data(self):
        async with self.getTestCell(s_cell.Cell) as cell:
            data = await s_t_utils.alist(cell.iterSlabData('cell:info'))
            self.eq(data, (
                ('cell:version', s_version.version),
                ('nexus:version', s_cell.NEXUS_VERSION),
                ('synapse:version', s_version.version)
            ))
            with self.raises(s_exc.BadArg):
                await s_t_utils.alist(cell.iterSlabData('newp'))

            sfkv = cell.slab.getSafeKeyVal('hehe', prefix='yup')
            sfkv.set('wow', 'yes')
            data = await s_t_utils.alist(cell.iterSlabData('hehe'))
            self.eq(data, [('yupwow', 'yes')])
            data = await s_t_utils.alist(cell.iterSlabData('hehe', prefix='yup'))
            self.eq(data, [('wow', 'yes')])

    async def test_cell_check_sysctl(self):
        sysctls = s_linux.getSysctls()

        sysvals = s_cell.Cell.SYSCTL_VALS.copy()
        sysvals['vm.dirty_expire_centisecs'] += 1
        sysvals['vm.dirty_writeback_centisecs'] += 1

        # Detect and report incorrect values
        with self.getLoggerStream('synapse.lib.cell') as stream:
            with mock.patch.object(s_cell.Cell, 'SYSCTL_VALS', sysvals):
                async with self.getTestCore(conf={'health:sysctl:checks': True}):
                    pass

        msgs = stream.jsonlines()

        self.len(1, msgs)

        mesg = f'Sysctl values different than expected: {", ".join(sysvals)}. '
        mesg += 'See https://hub.vertex.link/docs/synapse/latest/devopsguide.md#performance-tuning '
        mesg += 'for information about these sysctl parameters.'
        self.eq(msgs[0]['message'], mesg)
        self.eq(msgs[0]['params']['sysctls'], [
            {'name': 'vm.dirty_expire_centisecs', 'expected': 21, 'actual': sysctls['vm.dirty_expire_centisecs']},
            {'name': 'vm.dirty_writeback_centisecs', 'expected': 21, 'actual': sysctls['vm.dirty_writeback_centisecs']},
        ])

        # Copy the current sysctl valus to the cell so the check passes
        sysvals = {
            'vm.dirty_expire_centisecs': sysctls['vm.dirty_expire_centisecs'],
            'vm.dirty_writeback_centisecs': sysctls['vm.dirty_writeback_centisecs'],
        }

        # Detect correct values and stop the task
        with self.getLoggerStream('synapse.lib.cell') as stream:
            with mock.patch.object(s_cell.Cell, 'SYSCTL_VALS', sysvals):
                async with self.getTestCore():
                    pass

        stream.seek(0)
        data = stream.read()
        self.len(0, data)

        # Disable the sysctl check and don't check at all
        with self.getLoggerStream('synapse.lib.cell') as stream:
            conf = {'health:sysctl:checks': False}
            async with self.getTestCore(conf=conf):
                pass

        stream.seek(0)
        data = stream.read()
        self.len(0, data, msg=data)

    async def test_cell_meta(self):

        with self.getTestDir() as dirn:

            async with self.getTestCell(dirn=dirn) as cell:

                # missing keys return the default
                self.none(cell.getMeta('newp'))
                self.eq('defv', cell.getMeta('newp', 'defv'))

                # setMeta returns the stored value and is nexus replicated
                self.eq('bar', await cell.setMeta('foo', 'bar'))
                self.eq('bar', cell.getMeta('foo'))

                # arbitrary msgpack-able values round-trip and overwrite
                await cell.setMeta('foo', {'a': (1, 2)})
                self.eq({'a': (1, 2)}, cell.getMeta('foo'))

                # a metahook fires inside the meta:set handler, before the new value
                # is stored: at hook time the store still returns the old value passed
                # in (the invariant holds on every call, including nexus replay)
                calls = []
                async def onset(newv, oldv):
                    self.eq(oldv, cell.getMeta('hooked'))
                    calls.append(newv)

                cell.metahooks['hooked'] = onset

                await cell.setMeta('hooked', 'one')
                await cell.setMeta('hooked', 'two')
                self.isin('one', calls)
                self.isin('two', calls)
                self.eq('two', cell.getMeta('hooked'))

                # setting the same value again is a no-op: no nexus event is pushed
                offs = await cell.getNexsIndx()
                self.eq('two', await cell.setMeta('hooked', 'two'))
                self.eq(offs, await cell.getNexsIndx())

                # keys without a registered hook are unaffected
                await cell.setMeta('unhooked', 'ok')
                self.eq('ok', cell.getMeta('unhooked'))

                # a hook that raises is logged and swallowed so the set still applies
                async def boom(newv, oldv):
                    raise Exception('kaboom')

                cell.metahooks['boom'] = boom
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    await cell.setMeta('boom', 'ok')
                    await stream.expect('error running meta:set hook for boom', timeout=6)

                self.eq('ok', cell.getMeta('boom'))

            # the value persists across a restart
            async with self.getTestCell(dirn=dirn) as cell:
                self.eq({'a': (1, 2)}, cell.getMeta('foo'))

    async def test_cell_revoked_certs(self):

        hash00 = 'a' * 64
        hash01 = 'b' * 64
        info00 = {'certhash': hash00, 'offs': 10, 'time': 1, 'user': 'u' * 32, 'reason': 'compromised'}
        info01 = {'certhash': hash01, 'offs': 20, 'time': 2, 'user': 'u' * 32, 'reason': None}

        with self.getTestDir() as dirn:

            async with self.getTestCell(dirn=dirn) as cell:

                self.false(cell.isCertRevoked(hash00))
                self.none(cell.getRevokedCert(hash00))
                self.none(cell._getAhaDuraHash())
                self.none(await cell._popAhaDurable())
                self.eq([], await s_t_utils.alist(cell.getRevokedCerts()))

                self.true(await cell._addRevokedCert(info01))
                self.true(await cell._addRevokedCert(info00))

                self.true(cell.isCertRevoked(hash00))
                self.true(cell.isCertRevoked(hash01))
                self.false(cell.isCertRevoked('c' * 64))

                # the cell validates the certs on the links it makes and accepts
                self.eq(cell.reqValidCert, cell.dmon.reqvalidcert)
                self.none(await cell.reqValidCert('c' * 64))
                self.none(await cell.reqValidCert('c' * 64, certinfo={}))

                with self.raises(s_exc.LinkBadCert) as cm:
                    await cell.reqValidCert(hash00)

                self.eq(hash00, cm.exception.get('certhash'))
                self.eq(f'Certificate has been revoked certhash={hash00}.', cm.exception.get('mesg'))

                # accepted links are tracked by peer cert until they are fini'd or the cert is revoked
                hash02 = 'c' * 64
                link00 = await s_base.Base.anit()
                link01 = await s_base.Base.anit()
                link02 = await s_base.Base.anit()

                await cell.reqValidCert(hash02, link=link00)
                await cell.reqValidCert(hash02, link=link01)
                self.eq({link00, link01}, cell.certlinks.get(hash02))

                await link00.fini()
                self.eq({link01}, cell.certlinks.get(hash02))

                await link01.fini()
                self.notin(hash02, cell.certlinks)

                with self.raises(s_exc.LinkBadCert):
                    await cell.reqValidCert(hash00, link=link02)

                self.notin(hash00, cell.certlinks)

                await cell.reqValidCert(hash02, link=link02)
                await cell._finiRevokedLinks(hash02)
                self.true(link02.isfini)
                self.notin(hash02, cell.certlinks)

                self.eq(info00, cell.getRevokedCert(hash00))
                self.eq([info00, info01], await s_t_utils.alist(cell.getRevokedCerts()))

                mesg00 = ('cert:revoke', {'prevhash': None, 'info': info00, 'durahash': 'd0' * 32})
                mesg01 = ('cert:revoke', {'prevhash': 'd0' * 32, 'info': info01, 'durahash': 'd1' * 32})
                await cell._onAhaTopoDurable(mesg00)
                await cell._onAhaTopoDurable(mesg01)
                self.eq('d1' * 32, cell._getAhaDuraHash())

                # adding a known certhash is a no-op
                self.false(await cell._addRevokedCert(dict(info00, offs=30, reason='newp')))
                self.eq(info00, cell.getRevokedCert(hash00))

                await cell.addUser('lowuser')

                async with cell.getLocalProxy() as proxy:
                    self.eq(info01, await proxy.getRevokedCert(hash01))
                    self.none(await proxy.getRevokedCert('c' * 64))
                    self.eq([info00, info01], await s_t_utils.alist(proxy.getRevokedCerts()))

                async with cell.getLocalProxy(user='lowuser') as proxy:
                    with self.raises(s_exc.AuthDeny):
                        await proxy.getRevokedCert(hash01)

                    with self.raises(s_exc.AuthDeny):
                        await s_t_utils.alist(proxy.getRevokedCerts())

            # the revocations are checked from storage after a restart
            async with self.getTestCell(dirn=dirn) as cell:
                self.true(cell.isCertRevoked(hash00))
                self.true(cell.isCertRevoked(hash01))

                with self.raises(s_exc.LinkBadCert):
                    await cell.reqValidCert(hash01)
                self.eq(info01, cell.getRevokedCert(hash01))
                self.eq('d1' * 32, cell._getAhaDuraHash())

                # popping a durable message steps back to the one before it
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    self.eq('d0' * 32, await cell._popAhaDurable())
                    await stream.expect(f'Dropped durable AHA topology message cert:revoke [{"d1" * 32}]')

                self.none(await cell._popAhaDurable())
                self.none(cell._getAhaDuraHash())

                # the revocations stay applied
                self.true(cell.isCertRevoked(hash00))
                self.true(cell.isCertRevoked(hash01))
                self.eq([info00, info01], await s_t_utils.alist(cell.getRevokedCerts()))

    async def test_cell_version_regression(self):
        oldverstr = '0.1.0'
        newverstr = '0.2.0'

        class TestCell(s_cell.Cell):
            VERSION = newverstr

        with self.getTestDir() as dirn:
            async with self.getTestCell(TestCell, dirn=dirn):
                pass

            with self.raises(s_exc.BadVersion) as exc:
                with mock.patch.object(TestCell, 'VERSION', oldverstr):
                    with self.getLoggerStream('synapse.lib.cell') as stream:
                        async with self.getTestCell(TestCell, dirn=dirn):
                            pass

            mesg = f'Cell version regression (testcell) is not allowed! Stored version: {newverstr}, current version: {oldverstr}.'
            self.eq(exc.exception.get('mesg'), mesg)
            self.eq(exc.exception.get('currver'), oldverstr)
            self.eq(exc.exception.get('lastver'), newverstr)

            await stream.expect(mesg)

            async with self.getTestCell(TestCell, dirn=dirn):
                pass

        # Legacy tuple stored in cellinfo passes through parse() on upgrade
        with self.getTestDir() as dirn:
            async with self.getTestCell(TestCell, dirn=dirn) as cell:
                # Simulate a legacy deployment that stored cell:version as a tuple
                cell.cellinfo.set('cell:version', (0, 2, 0))

            # Reopening should not raise: parse((0, 2, 0)) == parse('0.2.0')
            async with self.getTestCell(TestCell, dirn=dirn):
                pass

        with self.getTestDir() as dirn:
            # Store a "future" synapse version, then try to start with a lower one
            async with self.getTestCell(s_cell.Cell, dirn=dirn) as cell:
                cell.cellinfo.set('synapse:version', '99.0.0')

            lowerversion = s_version.version

            with self.raises(s_exc.BadVersion) as exc:
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    with mock.patch('synapse.lib.cell.Cell.reject2xStorage', False):
                        async with self.getTestCell(s_cell.Cell, dirn=dirn):
                            pass  # pragma: no cover

            mesg = f'Synapse version regression (cell) is not allowed! Stored version: 99.0.0, current version: {lowerversion}.'
            self.eq(exc.exception.get('mesg'), mesg)
            self.eq(exc.exception.get('currver'), lowerversion)
            self.eq(exc.exception.get('lastver'), '99.0.0')

            await stream.expect(mesg)

        # Legacy tuple stored in synapse:version passes through parse() on upgrade
        with self.getTestDir() as dirn:
            async with self.getTestCell(s_cell.Cell, dirn=dirn) as cell:
                cell.cellinfo.set('synapse:version', s_version.version)

            # Reopening should not raise: parse(tuple) == parse(version) same release
            async with self.getTestCell(s_cell.Cell, dirn=dirn):
                pass

    async def test_cell_initslab_fini(self):
        class SlabCell(s_cell.Cell):
            async def initServiceStorage(self):
                self.long_lived_slab = await self._initSlabFile(os.path.join(self.dirn, 'slabs', 'long.lmdb'))
                short_slab = await self._initSlabFile(os.path.join(self.dirn, 'slabs', 'short.lmdb'), ephemeral=True)
                self.short_slab_path = short_slab.lenv.path()
                await short_slab.fini()

        async with self.getTestCell(SlabCell) as cell:
            self.true(os.path.isdir(cell.short_slab_path))
            self.isin(cell.long_lived_slab.fini, cell._fini_funcs)
            slabs = [s for s in cell.tofini if isinstance(s, s_lmdbslab.Slab) and s.lenv.path() == cell.short_slab_path]
            self.len(0, slabs)

    async def test_lib_cell_promote_schism_prevent(self):

        async with self.getTestAha() as aha:
            async with await s_base.Base.anit() as base:
                with self.getTestDir() as dirn:
                    dirn00 = s_common.genpath(dirn, '00.cell')
                    dirn01 = s_common.genpath(dirn, '01.cell')
                    dirn02 = s_common.genpath(dirn, '02.cell')
                    dirn0002 = s_common.genpath(dirn, '00.02.cell')

                    cell00 = await base.enter_context(self.addSvcToAha(aha, '00.cell', s_t_utils.TestCell00, dirn=dirn00))
                    cell01 = await base.enter_context(self.addSvcToAha(aha, '01.cell', s_t_utils.TestCell00, dirn=dirn01))
                    cell02 = await base.enter_context(self.addSvcToAha(aha, '02.cell', s_t_utils.TestCell00, dirn=dirn02))

                    self.true(cell00.isactive)
                    self.false(cell01.isactive)
                    self.false(cell02.isactive)
                    await cell02.sync()

                    with self.raises(s_exc.BadState) as cm:
                        await cell01.handoff('some://url')
                    self.isin('01.cell is not the current leader', cm.exception.get('mesg'))

                    # Promote 02.cell -> Promote 01.cell -> Promote 00.cell, without breaking the configured topology
                    await cell02.promote()
                    self.false(cell00.isactive)
                    self.false(cell01.isactive)
                    self.true(cell02.isactive)
                    await cell02.sync()

                    await cell01.promote()
                    self.false(cell00.isactive)
                    self.true(cell01.isactive)
                    self.false(cell02.isactive)
                    await cell02.sync()

                    await cell00.promote()
                    self.true(cell00.isactive)
                    self.false(cell01.isactive)
                    self.false(cell02.isactive)
                    await cell02.sync()

                    # A newly added mirror dynamically tracks the current leader
                    # ( 00.cell, resolved by cell type ) rather than a statically
                    # configured parent, so it joins as a follower and a graceful
                    # promotion hands off from the active leader.
                    cell0002 = await base.enter_context(self.addSvcToAha(aha, '00.02.cell', s_t_utils.TestCell00, dirn=dirn0002))
                    self.false(cell0002.isactive)
                    self.eq(cell0002.getParentUrl(), 'aha://testcell00...')
                    await cell0002.sync()

                    await cell0002.promote()
                    self.true(cell0002.isactive)
                    self.false(cell00.isactive)
                    await cell00.sync()

    async def test_cell_get_aha_proxy(self):

        async with self.getTestCell() as cell:

            self.none(await cell.getAhaProxy())

            class MockAhaClient:
                def __init__(self, proxy=None):
                    self._proxy = proxy

                async def proxy(self, timeout=None):
                    return self._proxy

            with self.getLoggerStream('synapse.lib.cell') as stream:
                cell.ahaclient = MockAhaClient()
                self.none(await cell.getAhaProxy())
                await stream.expect('AHA client connection failed.', timeout=1)

            # an unreachable AHA at boot lists the sanitized aha:servers URLs
            cell.ahasvcname = '00.cell.synapse'
            sanitized = ['ssl://root:****@aha00.synapse:27492']

            cell.conf['aha:servers'] = ('ssl://root:secret@aha00.synapse:27492',)
            with self.raises(s_exc.NotReady) as cm:
                await cell._getBootActive()

            self.isin(f'Configured AHA URLs: {sanitized}', cm.exception.get('mesg'))
            self.notin('secret', cm.exception.get('mesg'))
            self.eq(sanitized, cm.exception.get('aha'))

            class MockProxyHasNot:
                def _hasTeleFeat(self, name, vers):
                    return False

            cell.ahaclient = MockAhaClient(proxy=MockProxyHasNot())
            self.none(await cell.getAhaProxy(feats=(('test', 1),)))

            class MockProxyHas:
                def _hasTeleFeat(self, name, vers):
                    return True

            mock_proxy = MockProxyHas()
            cell.ahaclient = MockAhaClient(proxy=mock_proxy)
            self.eq(await cell.getAhaProxy(), mock_proxy)
            self.eq(await cell.getAhaProxy(feats=(('test', 1),)), mock_proxy)

    async def test_lib_cell_sadaha(self):

        async with self.getTestCell() as cell:

            self.none(await cell.getAhaProxy())

            class MockClient:
                async def proxy(self, timeout=None):
                    raise s_exc.LinkShutDown(mesg='client connection failed')

            cell.ahaclient = MockClient()

            with self.raises(s_exc.LinkShutDown):
                self.none(await cell.getAhaProxy())

    async def test_cell_bump_aha_proxy(self):

        async with self.getTestCell() as cell:

            # no ahaclient configured: returns without error
            await cell._bumpAhaProxy()

            class MockClient:
                async def proxy(self, timeout=None):
                    raise s_exc.LinkShutDown(mesg='forced reconnect failed')

            cell.ahaclient = MockClient()

            # the except block must swallow the error and log it
            # (before the fix, awaiting the getLogExtra dict raised TypeError)
            with self.getLoggerStream('synapse.lib.cell') as stream:
                await cell._bumpAhaProxy()
                await stream.expect('Error forcing AHA reconnect.', timeout=1)

    async def test_cell_peer_noaha(self):

        todo = s_common.todo('newp')
        async with self.getTestCell() as cell:
            async for item in cell.callPeerApi(todo):
                pass
            async for item in cell.callPeerGenr(todo):
                pass

    async def test_cell_task_apis(self):
        async with self.getTestAha() as aha:

            # test some of the gather API implementations...
            purl00 = await aha.addAhaSvcProv('00.cell')
            purl01 = await aha.addAhaSvcProv('01.cell')

            cell00 = await aha.enter_context(self.getTestCell(s_t_utils.TestCell00, conf={'aha:provision': purl00}))
            cell01 = await aha.enter_context(self.getTestCell(s_t_utils.TestCell00, conf={'aha:provision': purl01}))

            await cell01.sync()

            async def sleep99(cell):
                await cell.boss.promote('sleep99', cell.auth.rootuser)
                await cell00.fire('sleep99')
                await asyncio.sleep(99)

            async with cell00.waiter(2, 'sleep99', timeout=6):
                task00 = cell00.schedCoro(sleep99(cell00))
                task01 = cell01.schedCoro(sleep99(cell01))

            tasks = [task async for task in cell00.getTasks(timeout=6)]

            self.len(2, tasks)
            self.eq(tasks[0]['service'], '00.cell.synapse')
            self.eq(tasks[1]['service'], '01.cell.synapse')
            self.eq(('sleep99', 'sleep99'), [task.get('name') for task in tasks])
            self.eq(('root', 'root'), [task.get('username') for task in tasks])

            self.eq(tasks[0], await cell00.getTask(tasks[0].get('iden')))
            self.eq(tasks[1], await cell00.getTask(tasks[1].get('iden')))
            self.none(await cell00.getTask(tasks[1].get('iden'), peers=False))

            self.true(await cell00.killTask(tasks[0].get('iden')))

            task01 = tasks[1].get('iden')
            self.false(await cell00.killTask(task01, peers=False))

            self.true(await cell00.killTask(task01))

            self.none(await cell00.getTask(task01))
            self.false(await cell00.killTask(task01))

    async def test_cell_task_dedup(self):

        async with self.getTestCell() as cell:

            iden00 = s_common.guid()
            task00 = {'iden': iden00, 'service': 'peer.cell.synapse'}

            iden01 = s_common.guid()
            task01 = {'iden': iden01, 'service': 'peer.cell.synapse'}

            async def peerGenr(todo, timeout=None):
                yield ('peer.cell.synapse', (True, task00))
                yield ('peer.cell.synapse', (True, task00))
                yield ('peer.cell.synapse', (True, task01))

            with mock.patch.object(cell, 'callPeerGenr', peerGenr):
                tasks = [task async for task in cell.getTasks()]

            self.len(2, tasks)
            self.eq([iden00, iden01], [t['iden'] for t in tasks])

    async def test_cell_fini_order(self):

        with self.getTestDir() as dirn:

            data = []
            conf = {'nexslog:en': True}

            async with self.getTestCell(dirn=dirn, conf=conf) as cell:

                event00 = asyncio.Event()

                async def coro():
                    try:
                        event00.set()
                        await asyncio.sleep(100000)
                    except asyncio.CancelledError:
                        # nexus txn can run in a activeTask handler
                        await cell.sync()
                        data.append('activetask_cancelled')

                async def bg_coro():
                    self.true(await cell.waitfini(timeout=12))
                    data.append('cell_fini')
                    return True

                bg_task = s_coro.create_task(bg_coro())
                cell.runActiveTask(coro())
                self.true(await asyncio.wait_for(event00.wait(), timeout=6))

                # Perform a non-sync nexus txn then teardown the cell via __aexit__
                self.nn(await cell.addUser('someuser'))

            self.true(await asyncio.wait_for(bg_task, timeout=6))

            self.eq(data, ['activetask_cancelled', 'cell_fini'])

            async with self.getTestCell(dirn=dirn, conf=conf) as cell:
                offs = await cell.getNexsIndx()
                items = []
                async for offs, item in cell.getNexusChanges(offs - 1, wait=False):
                    items.append(item)
                self.len(1, items)
                self.eq('sync', items[0][1])

    async def test_cell_logging(self):

        s_logging.setup()

        async with self.getTestAha() as aha:

            # test some of the gather API implementations...
            purl00 = await aha.addAhaSvcProv('00.cell')
            cell00 = await aha.enter_context(self.getTestCell(s_t_utils.TestCell00, conf={'aha:provision': purl00}))

            with self.getLoggerStream('synapse.tests.test_lib_cell') as stream:
                # confirm last-one-wins "service" key is always initialized
                logger.warning('oh hai there!')
                mesg = stream.jsonlines()[0]
                self.eq(mesg['service'], '00.cell.synapse')

            async with cell00.getLocalProxy() as proxy:

                logs = await proxy.logs()

                self.isin('oh hai there!', [m['message'] for m in logs])
                self.isin('00.cell.synapse', [m.get('service') for m in logs])

                event = asyncio.Event()
                async def sendlogs():
                    await event.wait()
                    for i in range(4):
                        extra = cell00.getLogExtra(indx=i)
                        logger.warning('stream of logs', extra=extra)
                        await asyncio.sleep(0.01)

                task = cell00.schedCoro(sendlogs())

                logs = []
                async for log in proxy.watch():

                    event.set()
                    if log['message'] == 'stream of logs':
                        logs.append(log)

                    if len(logs) == 4:
                        break

                await task

    async def test_cell_shutdown_demote_peers_timeout(self):

        async with self.getTestCell() as cell:

            async def boom(*args, **kwargs):
                raise TimeoutError()

            cell.isactive = True
            cell.ahaclient = mock.Mock()

            with mock.patch.object(cell, '_getDemotePeers', boom):
                with self.getLoggerStream('synapse.lib.cell') as stream:
                    self.false(await cell.shutdown(timeout=5))
                await stream.expect('timeout reached while finding demote peers')

    async def test_cell_shutdown_budget_exhausted(self):

        async with self.getTestCell() as cell:

            with self.getLoggerStream('synapse.lib.cell') as stream:
                self.false(await cell.shutdown(timeout=0))
            await stream.expect('timeout reached before tasks phase')

    async def test_cell_shutdown_drain_plumbed(self):

        async with self.getTestCell() as cell:

            seen = {}
            orig = cell.boss.shutdown

            async def spy(timeout=None, drain=False):
                seen['timeout'] = timeout
                seen['drain'] = drain
                return await orig(timeout=timeout, drain=drain)

            with mock.patch.object(cell.boss, 'shutdown', spy):
                self.true(await cell.shutdown(timeout=5, drain=False))

            self.false(seen['drain'])
            self.lt(seen['timeout'], 5.0)
            self.gt(seen['timeout'], 0.0)
