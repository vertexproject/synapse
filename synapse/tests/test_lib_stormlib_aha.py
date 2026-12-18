import synapse.exc as s_exc
import synapse.common as s_common
import synapse.cortex as s_cortex


import synapse.tests.utils as s_test

import unittest.mock as mock

class AhaLibTest(s_test.SynTest):

    async def test_stormlib_aha_basics(self):

        async with self.getTestAha() as aha:

            with self.getTestDir() as dirn:

                dirn00 = s_common.genpath(dirn, 'cell00')
                dirn01 = s_common.genpath(dirn, 'cell01')
                dirn02 = s_common.genpath(dirn, 'cell02')
                dirn03 = s_common.genpath(dirn, 'cell03')

                # one aha:svc:add per service; registration is idempotent so a
                # nexus replay does not double the events.
                nevents = 4

                waiter = aha.waiter(nevents, 'aha:svc:add')

                cell00 = await aha.enter_context(self.addSvcToAha(aha, '00.cell', s_test.TestCell00, dirn=dirn00))
                cell01 = await aha.enter_context(self.addSvcToAha(aha, '01.cell', s_test.TestCell00, dirn=dirn01))
                cell02 = await aha.enter_context(self.addSvcToAha(aha, 'mysvc', s_test.TestCell01, dirn=dirn02))
                core00 = await aha.enter_context(self.addSvcToAha(aha, 'core', s_cortex.Cortex, dirn=dirn03))

                self.len(nevents, await waiter.wait(timeout=12))

                # the list now includes the AHA's own self-registered entry.
                svcs = await core00.callStorm('$l=() for $i in $lib.aha.list() { $l.append($i) } fini { return ($l) }')
                self.len(5, svcs)
                self.isin('000.aha.synapse', [s.get('name') for s in svcs])

                svc = await core00.callStorm('return( $lib.aha.get(core...) )')
                self.eq('core.synapse', svc.get('name'))
                svc = await core00.callStorm('return( $lib.aha.get(core.synapse))')
                self.eq('core.synapse', svc.get('name'))
                svc = await core00.callStorm('return( $lib.aha.get(00.cell...))')
                self.eq('00.cell.synapse', svc.get('name'))
                # the type resolves to the current ( term-elected ) leader
                svc = await core00.callStorm('return( $lib.aha.get(testcell00...))')
                self.eq('00.cell.synapse', svc.get('name'))
                svc = await core00.callStorm('$f=({"mirror": (true)}) return( $lib.aha.get(testcell00..., filters=$f))')
                self.eq('01.cell.synapse', svc.get('name'))

                # List the aha services available
                msgs = await core00.stormlist('aha.svc.list --nexus')
                self.stormIsInPrint('Nexus', msgs)
                self.stormIsInPrint('00.cell.synapse                      true   true   true', msgs, whitespace=False)
                self.stormIsInPrint('01.cell.synapse                      false  true   true', msgs, whitespace=False)
                self.stormIsInPrint('core.synapse                         true   true   true', msgs, whitespace=False)
                self.stormIsInPrint('mysvc.synapse                        true   true   true', msgs, whitespace=False)

                msgs = await core00.stormlist('aha.svc.list')
                self.stormNotInPrint('Nexus', msgs)
                msgs = await core00.stormlist('aha.svc.stat testcell00...')

                # The connections information includes runtime information such as port/host info.
                # Omit checking part of that.
                emsg = '''Resolved testcell00... to an AHA Service.

Name:       00.cell.synapse
Online:     true
Ready:      true
Run iden:   ********************************
Cell iden:  ********************************
Leader:     00.cell.synapse
Connection information:
    ca:         synapse
'''
                self.stormIsInPrint(emsg, msgs, deguid=True)
                self.stormIsInPrint('    certhost:   synapse', msgs)
                self.stormIsInPrint('    hostname:   00.cell.synapse', msgs)
                self.stormIsInPrint('    scheme:     ssl', msgs)
                self.stormIsInPrint('    user:       root', msgs)

                msgs = await core00.stormlist('aha.svc.stat --nexus testcell00...')
                emsg = '''Resolved testcell00... to an AHA Service.

Name:       00.cell.synapse
Online:     true
Ready:      true
Run iden:   ********************************
Cell iden:  ********************************
Leader:     00.cell.synapse
Nexus:      1
Connection information:
    ca:         synapse
'''
                self.stormIsInPrint(emsg, msgs, deguid=True)

                msgs = await core00.stormlist('aha.svc.stat --nexus 01.cell...')
                emsg = '''Resolved 01.cell... to an AHA Service.

Name:       01.cell.synapse
Online:     true
Ready:      true
Run iden:   ********************************
Cell iden:  ********************************
Leader:     00.cell.synapse
Nexus:      1
Connection information:
    ca:         synapse
'''
                self.stormIsInPrint(emsg, msgs, deguid=True)

                # Full name works
                msgs = await core00.stormlist('aha.svc.stat 01.cell.synapse')
                emsg = '''Resolved 01.cell.synapse to an AHA Service.

Name:       01.cell.synapse
'''
                self.stormIsInPrint(emsg, msgs, deguid=True)

                # Shut down a service. the down handler only announces a state
                # change, so it is idempotent and a nexus replay does not double
                # the events.
                waiter = aha.waiter(1, 'aha:svc:down')
                await cell01.fini()
                self.len(1, await waiter.wait(timeout=12))

                msgs = await core00.stormlist('aha.svc.list')
                self.stormIsInPrint('01.cell.synapse false  false  false', msgs, whitespace=False)

                # Fake a record
                await aha.addAhaSvc('00.newp...', info={'urlinfo': {'scheme': 'tcp', 'host': '0.0.0.0', 'port': '3030'}})

                msgs = await core00.stormlist('aha.svc.list --nexus')
                emsg = '00.newp.synapse                      null   false  null  0.0.0.0         3030  <offline>'
                self.stormIsInPrint(emsg, msgs, whitespace=False)

                self.none(await core00.callStorm('return($lib.aha.del(00.newp...))'))
                msgs = await core00.stormlist('aha.svc.list')
                self.stormNotInPrint('00.newp', msgs)

                # Fake a online record
                guid = s_common.guid()
                await aha.addAhaSvc('00.newp...', info={'urlinfo': {'scheme': 'tcp',
                                                                 'host': '0.0.0.0',
                                                                 'port': '3030'},
                                                     'session': guid,
                                                     })

                msgs = await core00.stormlist('aha.svc.list --nexus')
                emsg = '00.newp.synapse null   true   null  0.0.0.0         3030  ' \
                       'Unable to connect to tcp://root@0.0.0.0:3030/?certhost=synapse:'
                self.stormIsInPrint(emsg, msgs, whitespace=False)

                msgs = await core00.stormlist('aha.svc.stat --nexus 00.newp...')
                emsg = '''Resolved 00.newp... to an AHA Service.

Name:       00.newp.synapse
Online:     true
Ready:      null
Run iden:   null
Cell iden:  null
Leader:     No leadership term for this service type.
Nexus:      Unable to connect to tcp://root@0.0.0.0:3030/?certhost=synapse: [Errno 111] Connect call failed ('0.0.0.0', 3030)
Connection information:
    certhost:   synapse
    host:       0.0.0.0
    port:       3030
    scheme:     tcp
    user:       root'''
                self.stormIsInPrint(emsg, msgs)

                # Delete the fake service with its full service name
                self.none(await core00.callStorm('return($lib.aha.del(00.newp.synapse))'))
                self.none(await core00.callStorm('return($lib.aha.get(00.newp...))'))

                # Coverage for sad paths
                with self.raises(s_exc.NoSuchName):
                    await core00.callStorm('$lib.aha.del(axon...)')

                # a service which took the term but failed to boot before registering
                # leaves a term with no service entry, which deleting its name clears
                tj0 = await aha.regLeadTerm('jsonstor', '00.jsonstor.synapse', 5)
                self.eq('00.jsonstor.synapse', tj0['name'])
                self.none(await aha.getAhaSvc('00.jsonstor...'))

                self.none(await core00.callStorm('return($lib.aha.del(00.jsonstor...))'))
                self.none(await aha.getLeadTerm('jsonstor'))

                # with nothing left to delete the name is unknown
                with self.raises(s_exc.NoSuchName) as cm:
                    await core00.callStorm('$lib.aha.del(00.jsonstor...)')

                self.eq("No AHA service for svcname='00.jsonstor...'", cm.exception.get('mesg'))

                # so the next service of that type takes leadership
                tj1 = await aha.regLeadTerm('jsonstor', '01.jsonstor.synapse', 7)
                self.eq('01.jsonstor.synapse', tj1['name'])
                self.eq(7, tj1['nexsoffs'])

    async def test_stormlib_aha_mirror(self):

        async with self.getTestAha() as aha:

            with self.getTestDir() as dirn:

                dirn00 = s_common.genpath(dirn, 'cell00')
                dirn01 = s_common.genpath(dirn, 'cell01')
                dirn02 = s_common.genpath(dirn, 'cell02')

                async with aha.waiter(3, 'aha:svc:add', timeout=10):

                    cell00 = await aha.enter_context(self.addSvcToAha(aha, '00.cell', s_test.TestCell00, dirn=dirn00))
                    cell01 = await aha.enter_context(self.addSvcToAha(aha, '01.cell', s_test.TestCell00, dirn=dirn01))
                    core00 = await aha.enter_context(self.addSvcToAha(aha, 'core', s_cortex.Cortex, dirn=dirn02))
                    await cell01.sync()

                # PeerGenr
                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo('getTasks')
                    for ($name, $info) in $lib.aha.callPeerGenr(testcell00..., $todo) {
                        $resps.append(($name, $info))
                    }
                    return($resps)
                ''')
                self.len(0, resp)

                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo('getNexusChanges', (0), wait=(false))
                    for ($name, $info) in $lib.aha.callPeerGenr(testcell00..., $todo) {
                        $resps.append(($name, $info))
                    }
                    return($resps)
                ''')
                self.len(4, resp)

                cell00_rid = (await cell00.getCellInfo())['cell']['run']
                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo('getNexusChanges', (0), wait=(false))
                    for $info in $lib.aha.callPeerGenr(testcell00..., $todo, skiprun=$skiprun) {
                        $resps.append($info)
                    }
                    return($resps)
                ''', opts={'vars': {'skiprun': cell00_rid}})
                self.len(2, resp)

                with self.raises(s_exc.NoSuchName):
                    await core00.callStorm('''
                    $todo = $lib.utils.todo('getTasks')
                    for $info in $lib.aha.callPeerGenr(null, $todo) {}
                ''')

                # PeerApi
                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo('getCellInfo')
                    for ($name, $info) in $lib.aha.callPeerApi(testcell00..., $todo) {
                        $resps.append(($name, $info))
                    }
                    return($resps)
                ''')
                self.len(2, resp)
                self.eq(resp[0][0], '00.cell.synapse')
                self.eq(resp[0][1][0], True)
                self.isinstance(resp[0][1][1], dict)

                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo(getCellInfo)
                    for ($name, $info) in $lib.aha.callPeerApi(testcell00..., $todo) {
                        $resps.append(($name, $info))
                    }
                    return($resps)
                ''')
                self.len(2, resp)

                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo(getCellInfo)
                    for ($name, $info) in $lib.aha.callPeerApi(testcell00..., $todo, skiprun=$skiprun) {
                        $resps.append(($name, $info))
                    }
                    return($resps)
                ''', opts={'vars': {'skiprun': cell00_rid}})
                self.len(1, resp)

                resp = await core00.callStorm('''
                    $resps = ()
                    $todo = $lib.utils.todo('getCellInfo')
                    for ($name, $info) in $lib.aha.callPeerApi(testcell00..., $todo, timeout=(10)) {
                        $resps.append(($name, $info))
                    }
                    return($resps)
                ''')
                self.len(2, resp)

                with self.raises(s_exc.NoSuchName):
                    await core00.callStorm('''
                    $todo = $lib.utils.todo('getCellInfo')
                    for $info in $lib.aha.callPeerApi(newp..., $todo) {}
                ''')

                with self.raises(s_exc.NoSuchName):
                    await core00.callStorm('''
                    $todo = $lib.utils.todo('getCellInfo')
                    for $info in $lib.aha.callPeerApi(null, $todo) {}
                ''')

                with self.raises(s_exc.NoSuchMeth):
                    await core00.callStorm('''
                    $todo = $lib.utils.todo('bogusMethod')
                    for $info in $lib.aha.callPeerApi(testcell00..., $todo) {
                        ($ok, $info) = $info.1
                        if (not $ok) {
                            $lib.raise($info.err, $info.errmsg)
                        }
                    }
                ''')

                await aha.addAhaSvc('noiden.cell...', info={'urlinfo': {'scheme': 'tcp',
                                                                     'host': '0.0.0.0',
                                                                     'port': '3030'}})

                with self.raises(s_exc.NoSuchName):
                    await core00.callStorm('''
                    $todo = $lib.utils.todo('getTasks')
                    for $info in $lib.aha.callPeerGenr(noiden.cell..., $todo) {}
                ''')

                with self.raises(s_exc.NoSuchName):
                    await core00.callStorm('''
                    $todo = $lib.utils.todo('getCellInfo')
                    for $info in $lib.aha.callPeerApi(noiden.cell..., $todo) {}
                ''')

                lowuser = await core00.auth.addUser('lowuser')
                await lowuser.addRule((True, ('storm',)))
                lowopts = {'user': lowuser.iden}
                with self.raises(s_exc.AuthDeny):
                    await core00.callStorm('''
                        $todo = $lib.utils.todo('getCellInfo')
                        for ($name, $info) in $lib.aha.callPeerApi(testcell00..., $todo) {}
                    ''', opts=lowopts)

                with self.raises(s_exc.AuthDeny):
                    await core00.callStorm('''
                        $todo = $lib.utils.todo('getNexusChanges', (0), wait=(false))
                        for ($name, $info) in $lib.aha.callPeerGenr(testcell00..., $todo) {}
                    ''', opts=lowopts)

                msgs = await core00.stormlist('aha.svc.mirror')
                self.stormIsInPrint('Service Mirror Groups:', msgs)
                self.stormIsInPrint('00.cell.synapse', msgs)
                self.stormIsInPrint('01.cell.synapse', msgs)
                self.stormIsInPrint('Group Status: In Sync', msgs)

                msgs = await core00.stormlist('aha.svc.mirror --timeout 30')
                self.stormIsInPrint('Service Mirror Groups:', msgs)
                self.stormIsInPrint('Group Status: In Sync', msgs)

                async def mockCellInfo():
                    return {
                        'cell': {'ready': True, 'nexus': {'indx': 10}, 'active': True},
                        'synapse': {'version': '2.190.0'},
                    }

                async def mockOutOfSyncCellInfo():
                    return {
                        'cell': {'ready': True, 'nexus': {'indx': 5}, 'active': False},
                        'synapse': {'version': '2.190.0'},
                    }

                with mock.patch.object(cell00, 'getCellInfo', mockCellInfo):
                    with mock.patch.object(cell01, 'getCellInfo', mockOutOfSyncCellInfo):
                        async def mock_call_aha(*args, **kwargs):
                            todo = args[1]
                            if todo[0] == 'waitNexsOffs':
                                yield ('00.cell.synapse', (True, True))
                                yield ('01.cell.synapse', (True, True))
                            elif todo[0] == 'getCellInfo':
                                if not hasattr(mock_call_aha, 'called'):
                                    mock_call_aha.called = True
                                    yield ('00.cell.synapse', (True, await mockCellInfo()))
                                    yield ('01.cell.synapse', (True, await mockOutOfSyncCellInfo()))
                                else:
                                    yield ('00.cell.synapse', (True, await mockCellInfo()))
                                    yield ('01.cell.synapse', (True, await mockCellInfo()))

                        with mock.patch.object(aha, 'callAhaPeerApi', mock_call_aha):
                            msgs = await core00.stormlist('aha.svc.mirror --wait')
                            self.stormIsInPrint('Group Status: Out of Sync', msgs)
                            self.stormIsInPrint('Updated status:', msgs)
                            self.stormIsInPrint('Group Status: In Sync', msgs)

                with mock.patch.object(cell00, 'getCellInfo', mockCellInfo):
                    with mock.patch.object(cell01, 'getCellInfo', mockOutOfSyncCellInfo):
                        msgs = await core00.stormlist('aha.svc.mirror --timeout 1')
                        self.stormIsInPrint('Group Status: Out of Sync', msgs)

                await cell01.nexsroot.client.fini()
                msgs = await core00.stormlist('aha.svc.mirror')
                self.stormIsInPrint('follower', msgs)

                await aha.delAhaSvc('00.cell...')
                msgs = await core00.stormlist('aha.svc.mirror')
                self.stormNotInPrint('Service Mirror Groups:', msgs)

    async def test_stormlib_aha_mirror_leader_status(self):
        '''
        AHA derives the leader flag from the leadership term name alone, so it stays
        set on a service which is down. Check that the reported leader distinguishes
        the term holder from the service actually running as leader.
        '''
        def svcentry(name, iden, leader=False, online=True):
            return {
                'name': name,
                'leader': leader,
                'online': online,
                'info': {
                    'iden': iden,
                    'run': f'run_{name}',
                    'type': 'testcell00',
                    'ready': True,
                    'urlinfo': {'scheme': 'tcp', 'host': '127.0.0.1', 'port': 0, 'hostname': name},
                },
            }

        def cellinfo(active, indx=10, parent=None):
            return {'cell': {'active': active, 'nexus': {'indx': indx}, 'version': '3.0.0',
                             'parent': parent},
                    'synapse': {'version': '3.0.0'}}

        async with self.getTestCluster() as clus:

            aha = clus.aha
            core00 = clus.cortex

            async def run(svcs, infos, text='aha.svc.mirror --timeout 1'):
                async def mock_svcs(*a, **k):
                    for svc in svcs:
                        yield svc

                # $lib.aha.callPeerApi() resolves the name to a cell iden first
                async def mock_svc(name, *a, **k):
                    return next((svc for svc in svcs if svc['name'] == name), None)

                async def mock_peers(*a, **k):
                    for name, info in infos.items():
                        yield (name, (True, info))

                with mock.patch.object(aha, 'getAhaSvcs', mock_svcs):
                    with mock.patch.object(aha, 'getAhaSvc', mock_svc):
                        with mock.patch.object(aha, 'callAhaPeerApi', mock_peers):
                            return await core00.stormlist(text)

            lead = svcentry('00.cell.synapse', 'iden00', leader=True)
            mirr = svcentry('01.cell.synapse', 'iden00')

            both = {'00.cell.synapse': cellinfo(True),
                    '01.cell.synapse': cellinfo(False, parent='aha://testcell00...')}

            msgs = await run([lead, mirr], both)
            self.stormIsInPrint('Group Leader: 00.cell.synapse', msgs)
            self.stormIsInPrint('Group Status: In Sync', msgs)

            # each member reports the service it mirrors from ( SYN-11299 ) and its
            # nexus offset, which is read from cell.nexus.indx ( SYN-11129 )
            self.stormIsInPrint('follows', msgs)
            self.stormIsInPrint('<none - write root>', msgs)
            self.stormIsInPrint('aha://testcell00...', msgs)
            self.stormIsInPrint('00.cell.synapse leader True True', msgs, whitespace=False)
            self.stormNotInPrint('<unknown>', msgs)

            # the term holder is live but another service is running as leader
            msgs = await run([lead, mirr],
                             {'00.cell.synapse': cellinfo(False), '01.cell.synapse': cellinfo(True)})
            self.stormIsInPrint('Group Leader: 00.cell.synapse (inactive; 01.cell.synapse reports active)', msgs)

            # nobody is running as leader
            msgs = await run([lead, mirr],
                             {'00.cell.synapse': cellinfo(False), '01.cell.synapse': cellinfo(False)})
            self.stormIsInPrint('Group Leader: 00.cell.synapse (inactive)', msgs)

            # two services both claiming to be active is a split brain
            msgs = await run([lead, mirr],
                             {'00.cell.synapse': cellinfo(True), '01.cell.synapse': cellinfo(True)})
            self.stormIsInPrint('Group Leader: 00.cell.synapse (also active: 01.cell.synapse)', msgs)

            # the term holder is registered but down
            downlead = svcentry('00.cell.synapse', 'iden00', leader=True, online=False)
            msgs = await run([downlead, mirr], {'01.cell.synapse': cellinfo(False)})
            self.stormIsInPrint('Group Leader: 00.cell.synapse (offline)', msgs)

            # no service of this type holds a leadership term
            msgs = await run([svcentry('00.cell.synapse', 'iden00'), mirr],
                             {'00.cell.synapse': cellinfo(False), '01.cell.synapse': cellinfo(False)})
            self.stormIsInPrint('Group Leader: <no term>', msgs)

            # no member responded, so nothing can be said about replication
            msgs = await run([lead, mirr], {})
            self.stormIsInPrint('Group Status: Unknown', msgs)
            self.stormIsInWarn('Skipping --wait: the group has no active leader.',
                               await run([lead, mirr], {}, text='aha.svc.mirror --timeout 1 --wait'))

            # a member which never responded can never satisfy the wait loop
            msgs = await run([lead, mirr], {'00.cell.synapse': cellinfo(True)},
                             text='aha.svc.mirror --timeout 1 --wait')
            self.stormIsInWarn('Skipping --wait: one or more group members did not respond.', msgs)

            # AHA never reaps entries, so an entirely offline group is not reported
            msgs = await run([svcentry('00.cell.synapse', 'iden00', leader=True, online=False),
                              svcentry('01.cell.synapse', 'iden00', online=False)], {})
            self.stormIsInPrint('No mirror groups found.', msgs)
