import gc
import string
import pathlib

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.lib.auth as s_auth
import synapse.lib.cell as s_cell
import synapse.telepath as s_telepath

import synapse.tests.utils as s_test


class AuthTest(s_test.SynTest):

    async def test_auth(self):

        async with self.getTestCore() as core:

            auth = core.auth

            user = await auth.addUser('visi@vertex.link')
            role = await auth.addRole('ninjas')

            self.eq(user, auth.user(user.iden))
            self.eq(user, await auth.getUserByName('visi@vertex.link'))

            self.eq(role, auth.role(role.iden))
            self.eq(role, await auth.getRoleByName('ninjas'))

            # There is only ever one live User instance per iden. Reconciling that
            # instance with the slab happens only on a readonly cell, where auth
            # changes arrive out-of-band; a writable cell keeps it in sync via the
            # setters, so read-through does not reconcile. None and idens with no
            # live instance are always no-ops.
            refr = await auth.addUser('refreshme')
            auth.refreshUser(None)
            auth.refreshUser(s_common.guid())

            info = dict(auth.userdefs.get(refr.iden))
            info['name'] = 'renamed'
            info['authgates'] = {'gate00': {'admin': True, 'rules': ()}}
            auth.userdefs.set(refr.iden, info)

            # writable cell: the out-of-band slab edit is NOT reconciled, and
            # evicting + re-resolving returns the SAME (still stale) instance.
            # (the readonly reconcile path is covered by test_auth_readonly_reconcile)
            self.eq('refreshme', refr.name)
            self.false(refr.isAdmin(gateiden='gate00'))
            auth.refreshUser(refr.iden)
            self.eq('refreshme', refr.name)

            auth.userbyidencache.pop(refr.iden)
            self.true(refr is auth.user(refr.iden))
            self.eq('refreshme', refr.name)

            # Live User instances are tracked by weak reference: once the last
            # reference is dropped and collected, the _liveusers entry goes away
            # and a fresh lookup builds a brand new instance.
            gcme = await auth.addUser('gcme')
            gciden = gcme.iden
            auth.userbyidencache.pop(gciden)
            gcme = None
            gc.collect()

            self.notin(gciden, auth._liveusers)

            gcme = auth.user(gciden)
            self.isin(gciden, auth._liveusers)
            self.true(gcme is auth.user(gciden))

            with self.raises(s_exc.DupUserName):
                await auth.addUser('visi@vertex.link')

            with self.raises(s_exc.DupRoleName):
                await auth.addRole('ninjas')

            viewiden = core.getView().iden
            with self.raises(s_exc.DupIden):
                await auth.addUser('view', iden=viewiden)

            with self.raises(s_exc.NoSuchUser):
                await auth.delUser(viewiden)
            self.nn(core.auth.getAuthGate(viewiden))

            with self.raises(s_exc.DupIden):
                await auth.addRole('view', iden=viewiden)

            with self.raises(s_exc.NoSuchRole):
                await auth.delRole(viewiden)
            self.nn(core.auth.getAuthGate(viewiden))

            self.none(await auth._addUser(user.iden, 'visi@vertex.link'))
            self.none(await auth._addRole(user.iden, 'ninjas'))

            self.nn(user)

            with self.raises(s_exc.AuthDeny):
                user.reqAdmin()

            with self.raises(s_exc.AuthDeny):
                user.reqAdmin(gateiden='newp')

            self.false(user.info.get('admin'))
            self.len(0, user.info.get('rules'))
            self.len(1, user.info.get('roles'))

            await user.setAdmin(True)
            self.true(user.info.get('admin'))
            self.true(user.allowed(('foo', 'bar')))
            user.reqAdmin()

            await user.addRule((True, ('foo',)))
            self.true(user.allowed(('foo', 'bar')))
            self.len(1, user.permcache)

            await user.delRule((True, ('foo',)))
            self.len(0, user.permcache)

            await user.addRule((True, ('foo',)))
            await user.grant(role.iden)
            self.len(0, user.permcache)
            self.true(user.allowed(('baz', 'faz')))
            self.len(1, user.permcache)

            await role.addRule((True, ('baz', 'faz')))
            self.len(0, user.permcache)
            self.true(user.allowed(('baz', 'faz')))
            self.len(1, user.permcache)

            await user.setLocked(True)
            self.false(user.allowed(('baz', 'faz')))

            await user.setAdmin(False)
            await user.setLocked(False)

            self.true(user.allowed(('baz', 'faz')))
            self.true(user.allowed(('foo', 'bar')))

            # Add a DENY to the beginning of the rule list
            await role.addRule((False, ('baz', 'faz')), indx=0)
            self.false(user.allowed(('baz', 'faz')))

            # Delete the DENY
            await role.delRule((False, ('baz', 'faz')))

            # After deleting, former ALLOW rule applies
            self.true(user.allowed(('baz', 'faz')))

            # non-existent rule returns default
            self.none(user.allowed(('boo', 'foo')))
            self.eq('yolo', user.allowed(('boo', 'foo'), default='yolo'))

            with self.raises(s_exc.NoSuchRole):
                await user.revoke('newp')

            await user.revoke(role.iden)
            self.none(user.allowed(('baz', 'faz')))
            # second revoke does nothing
            await user.revoke(role.iden)

            await user.grant(role.iden)
            self.true(user.allowed(('baz', 'faz')))
            # second grant does nothing
            await user.grant(role.iden)

            with self.raises(s_exc.NoSuchRole):
                await auth.delRole('accountants')

            await auth.delRole(role.iden)
            self.false(user.allowed(('baz', 'faz')))

            with self.raises(s_exc.NoSuchUser):
                await auth.delUser('fred@accountancy.com')

            await auth.delUser(user.iden)
            self.false(user.allowed(('baz', 'faz')))

            self.none(await auth._delUser(user.iden))

            role = await auth.addRole('lolusers')
            role2 = await auth.addRole('lolusers2')

            self.none(await role.setName('lolusers'))

            with self.raises(s_exc.DupRoleName):
                await role2.setName('lolusers')

            await role.setName('roflusers')

            self.nn(await auth.getRoleByName('roflusers'))
            self.none(await auth.getRoleByName('lolusers'))

            user = await auth.addUser('user1')
            user2 = await auth.addUser('user')

            # No problem if the user sets her own name to herself
            self.none(await user.setName('user1'))

            with self.raises(s_exc.DupUserName):
                await user2.setName('user1')

            await user.setName('user2')

            self.nn(await auth.getUserByName('user2'))
            self.none(await auth.getUserByName('user1'))

            with self.raises(s_exc.NoSuchRole):
                await auth.reqRoleByName('newp')

            with self.raises(s_exc.NoSuchAuthGate):
                await auth.delAuthGate('newp')

            with self.raises(s_exc.InconsistentStorage):
                await auth.addAuthGate(core.view.iden, 'newp')

    async def test_auth_readonly_reconcile(self):

        # On a readonly cell, auth changes may be committed by a writer out-of-band
        # (the setters never run locally), so read-through must reconcile a retained
        # live User instance with the slab in place. Prove it by corrupting the
        # in-memory state and confirming a cache-miss re-resolve restores it.
        with self.getTestDir() as dirn:

            async with await s_cell.Cell.anit(dirn) as cell:
                await cell.auth.addUser('neo')

            async with await s_cell.Cell.anit(dirn, readonly=True) as cell:

                auth = cell.auth
                self.true(auth.slab.readonly)

                neo = await auth.getUserByName('neo')
                self.nn(neo)

                neo.name = 'corrupted'
                auth.userbyidencache.pop(neo.iden)

                # re-resolve: still the one canonical instance, reconciled in place
                self.true(neo is auth.user(neo.iden))
                self.eq('neo', neo.name)

                # refreshLiveUsers reconciles a held instance without a lookup
                neo.info = dict(neo.info, admin=True)
                self.true(neo.isAdmin())

                auth.refreshLiveUsers()
                self.false(neo.isAdmin())
                self.true(neo is auth.user(neo.iden))

    async def test_auth_deluser_held_object(self):

        # A User held outside auth (a telepath link, a running query, a dmon)
        # must fail closed once the user is deleted, at least as it would when locked.
        async with self.getTestCore() as core:

            auth = core.auth
            gateiden = core.view.iden

            visi = await auth.addUser('visi')
            await visi.setAdmin(True)
            await visi.setAdmin(True, gateiden=gateiden)
            await visi.addRule((True, ('foo', 'bar')))

            self.true(visi.isAdmin())
            self.true(visi.isAdmin(gateiden=gateiden))
            self.true(visi.allowed(('foo', 'bar')))
            self.false(visi.isLocked())

            # the gate info dict is shared with the AuthGate; the orphan must not edit it in place
            gateinfo = auth.reqAuthGate(gateiden).gateusers[visi.iden]
            self.true(gateinfo is visi.authgates[gateiden])

            udefs = []
            async def onUserDel(evnt):
                udefs.append(evnt[1].get('udef'))

            auth.on('user:del', onUserDel)

            await auth.delUser(visi.iden)

            self.none(auth.user(visi.iden))

            self.true(visi.isLocked())
            self.false(visi.isAdmin())
            self.false(visi.isAdmin(gateiden=gateiden))
            self.false(visi.allowed(('foo', 'bar')))
            self.false(visi.allowed(('foo', 'bar'), gateiden=gateiden))

            self.true(gateinfo['admin'])
            self.false(visi.authgates[gateiden] is gateinfo)
            self.true(visi.info['authgates'] is visi.authgates)
            self.none(auth.reqAuthGate(gateiden).gateusers.get(visi.iden))

            # the user:del event still carries the definition from before the delete
            self.len(1, udefs)
            self.true(udefs[0]['admin'])
            self.false(udefs[0]['locked'])

            # a new user is a new object, untouched by the orphan
            newp = await auth.addUser('visi')
            self.false(newp is visi)
            self.false(newp.isLocked())

            # out-of-band delete (a readonly cell's view of a leader delete):
            # refreshLiveUsers marks the held orphan
            bobo = await auth.addUser('bobo')
            await bobo.setAdmin(True)
            auth.userdefs.delete(bobo.iden)

            auth.refreshLiveUsers()
            self.true(bobo.isLocked())
            self.false(bobo.isAdmin())

    async def test_auth_email_unique(self):

        async with self.getTestCore() as core:

            auth = core.auth

            alice = await auth.addUser('alice', email='alice@example.com')
            bob = await auth.addUser('bob')

            self.eq('alice@example.com', alice.info.get('email'))
            self.eq(alice, await auth.getUserByEmail('alice@example.com'))
            self.eq(alice.iden, await auth.getUserIdenByEmail('alice@example.com'))

            self.eq(alice, await auth.getUserByEmail('ALICE@EXAMPLE.COM'))
            self.eq(alice, await auth.getUserByEmail('  alice@example.com  '))

            self.none(await auth.getUserByEmail(None))
            self.none(await auth.getUserByEmail(''))
            self.none(await auth.getUserByEmail('nobody@example.com'))

            self.none(await auth.getUserIdenByEmail(None))
            self.none(await auth.getUserIdenByEmail(''))

            with self.raises(s_exc.DupUserEmail):
                await auth.addUser('alice2', email='alice@example.com')

            with self.raises(s_exc.DupUserEmail):
                await auth.addUser('alice3', email='ALICE@example.com')

            with self.raises(s_exc.DupUserEmail):
                await auth.setUserInfo(bob.iden, 'email', 'alice@example.com')

            indx = await core.getNexsIndx()
            await auth.setUserInfo(alice.iden, 'email', 'alice@example.com')
            self.eq(indx, await core.getNexsIndx())

            indx = await core.getNexsIndx()
            await auth.setUserInfo(alice.iden, 'email', 'ALICE@EXAMPLE.COM')
            self.eq(indx, await core.getNexsIndx())
            self.eq('alice@example.com', alice.info.get('email'))

            await auth.setUserInfo(alice.iden, 'email', 'Alice@Example.org')
            self.eq('alice@example.org', alice.info.get('email'))
            self.none(await auth.getUserByEmail('alice@example.com'))
            self.eq(alice, await auth.getUserByEmail('alice@example.org'))

            charlie = await auth.addUser('charlie', email='alice@example.com')
            self.eq(charlie, await auth.getUserByEmail('alice@example.com'))

            await auth.setUserInfo(charlie.iden, 'email', None)
            self.none(await auth.getUserByEmail('alice@example.com'))
            self.none(charlie.info.get('email'))

            await auth.setUserInfo(bob.iden, 'email', 'bob@example.com')
            self.eq(bob, await auth.getUserByEmail('bob@example.com'))

            await auth.setUserInfo(bob.iden, 'email', '')
            self.none(await auth.getUserByEmail('bob@example.com'))
            self.none(bob.info.get('email'))

            with self.raises(s_exc.BadArg):
                await auth.setUserInfo(bob.iden, 'email', 'notanemail')

            with self.raises(s_exc.BadArg):
                await auth.addUser('dave', email='notanemail')

            with self.raises(s_exc.BadArg):
                await auth.setUserInfo(bob.iden, 'email', 1234)

            await auth.setUserInfo(alice.iden, 'email', 'alice@example.org')
            await auth.delUser(alice.iden)
            self.none(await auth.getUserByEmail('alice@example.org'))

            eve = await auth.addUser('eve', email='alice@example.org')
            self.eq(eve, await auth.getUserByEmail('alice@example.org'))

            # Exercise the nexus handler email branches directly. The public
            # setUserInfo pre-check normally catches no-ops and duplicates
            # before _push, but the handler also guards both for replay safety.
            frank = await auth.addUser('frank', email='frank@example.com')
            await auth._push('user:info', frank.iden, 'email', 'frank@example.com')
            self.eq('frank@example.com', frank.info.get('email'))

            grace = await auth.addUser('grace')
            with self.raises(s_exc.DupUserEmail):
                await auth._push('user:info', grace.iden, 'email', 'frank@example.com')

            # clearAuthCache also drops the email-index cache; subsequent
            # lookups re-populate it through the slab.
            auth.clearAuthCache()
            self.eq(frank.iden, await auth.getUserIdenByEmail('frank@example.com'))

    async def test_auth_normemail(self):

        self.none(await s_auth.normEmail(None))
        self.none(await s_auth.normEmail(''))
        self.none(await s_auth.normEmail('  '))
        self.none(await s_auth.normEmailFqdn(None))
        self.none(await s_auth.normEmailFqdn(''))

        self.eq('alice@example.com', await s_auth.normEmail('Alice@Example.com'))
        self.eq('example.com', await s_auth.normEmailFqdn('Alice@Example.com'))

        # a plus-addressed, mixed-case local part: the fqdn sub is unaffected
        # by plus-addressing and the case-preserving username sub does not leak
        self.eq('alice+news@example.com', await s_auth.normEmail('Alice+News@Example.com'))
        self.eq('example.com', await s_auth.normEmailFqdn('Alice+News@Example.com'))

        with self.raises(s_exc.BadArg):
            await s_auth.normEmail(1234)

        with self.raises(s_exc.BadArg):
            await s_auth.normEmailFqdn(1234)

        with self.raises(s_exc.BadArg):
            await s_auth.normEmail('notanemail')

        with self.raises(s_exc.BadArg):
            await s_auth.normEmailFqdn('notanemail')

    async def test_tele_auth(self):

        # confirm that the primitives used by higher level APIs
        # work using telepath remotes and property synchronize.

        async with self.getTestCore() as core:

            addr, port = await core.dmon.listen('tcp://127.0.0.1:0')

            auth = core.auth

            user = await auth.addUser('lowuser')
            await user.setPasswd('secret')

            # tryPasswd
            self.true(await user.tryPasswd('secret'))
            self.false(await user.tryPasswd('beep'))
            self.false(await user.tryPasswd(None))

            # passwords must be non-zero length strings
            with self.raises(s_exc.BadArg):
                await user.setPasswd('')
            with self.raises(s_exc.BadArg):
                await user.setPasswd({'key': 'vau'})

            # passwords can be set to none, preventing tryPasswd from working
            await user.setPasswd(None)
            self.false(await user.tryPasswd(None))
            self.false(await user.tryPasswd('beep'))
            self.false(await user.tryPasswd('secret'))

            # Reset the password
            await user.setPasswd('secret')

            turl = f'tcp://127.0.0.1:{port}'

            # User can't access after being locked
            await user.setLocked(True)

            with self.raises(s_exc.AuthDeny):
                await s_telepath.openurl(turl, user='lowuser', passwd='secret')

            await user.setLocked(False)

            # User can't access after being unlocked with wrong password
            with self.raises(s_exc.AuthDeny):
                await s_telepath.openurl(turl, user='lowuser', passwd='newpnewp')

            # User can access with correct password after being unlocked with
            async with await s_telepath.openurl(turl, user='lowuser', passwd='secret') as proxy:
                await proxy.getCellInfo()

    async def test_authgate_perms(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            # We can retrieve the authgate information
            gate = await prox.getAuthGate(core.view.iden)
            self.eq(gate['users'][0], {
                'iden': core.auth.rootuser.iden,
                'admin': True,
                'rules': (),
            })

            gates = await prox.getAuthGates()
            self.isin(core.view.iden, [g['iden'] for g in gates])

            fred = await prox.addUser('fred')
            bobo = await prox.addUser('bobo')
            await prox.setUserPasswd(fred['iden'], 'secret')
            await prox.setUserPasswd(bobo['iden'], 'secret')

            vdef2 = await core.view.fork()
            view2_iden = vdef2.get('iden')

            view2 = core.getView(view2_iden)

            await core.nodes('[test:int=10]')
            await view2.nodes('[test:int=11]')

            async with core.getLocalProxy(user='fred') as fredcore:
                viewopts = {'view': view2.iden}

                # Rando can access main view but not a fork
                self.eq(1, await fredcore.count('test:int'))

                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('test:int', opts=viewopts)

                viewiden = view2.iden
                layriden = view2.layers[0].iden

                # Add to a non-existent authgate
                rule = (True, ('view', 'read'))
                badiden = 'XXX'
                with self.raises(s_exc.NoSuchAuthGate):
                    await prox.addUserRule(fred['iden'], rule, gateiden=badiden)

                # Rando can access forked view with explicit perms
                await prox.addUserRule(fred['iden'], rule, gateiden=viewiden)
                self.eq(2, await fredcore.count('test:int', opts=viewopts))

                friends = await prox.addRole('friends')

                # But still can't write to layer
                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('[test:int=12]', opts=viewopts)

                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('test:int=11 [:loc=us]', opts=viewopts)

                # fred can write to forked view's write layer with explicit perm through role

                rule = (True, ('node', 'prop', 'set',))
                await prox.addRoleRule(friends['iden'], rule, gateiden=layriden)

                # Before granting, still fails
                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('[test:int=12]', opts=viewopts)

                # After granting, succeeds
                await prox.addUserRole(fred['iden'], friends['iden'])
                self.eq(1, await fredcore.count('test:int=11 [:loc=ru]', opts=viewopts))

                # But adding a node still fails
                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('[test:int=12]', opts=viewopts)

                # After removing rule from friends, fails again
                await prox.delRoleRule(friends['iden'], rule, gateiden=layriden)
                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('test:int=11 [:loc=us]', opts=viewopts)

                rule = (True, ('node', 'add',))
                await prox.addUserRule(fred['iden'], rule, gateiden=layriden)
                self.eq(1, await fredcore.count('[test:int=12]', opts=viewopts))

                # Add an explicit DENY for adding test:int nodes
                rule = (False, ('node', 'add', 'test:int'))
                await prox.addUserRule(fred['iden'], rule, indx=0, gateiden=layriden)
                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('[test:int=13]', opts=viewopts)

                # Adding test:str is allowed though
                self.eq(1, await fredcore.count('[test:str=foo]', opts=viewopts))

                # An non-default world readable view works without explicit permission
                view2.worldreadable = True
                self.eq(3, await fredcore.count('test:int', opts=viewopts))

                # Deleting a user that has a role with an Authgate-specific rule
                rule = (True, ('node', 'prop', 'set',))
                await prox.addRoleRule(friends['iden'], rule, gateiden=layriden)
                self.eq(1, await fredcore.count('test:int=11 [:loc=sp]', opts=viewopts))
                await prox.addUserRole(bobo['iden'], friends['iden'])
                await prox.delAuthUser(bobo['iden'])
                self.eq(1, await fredcore.count('test:int=11 [:loc=us]', opts=viewopts))

                # Deleting a role removes all the authgate-specific role rules
                await prox.delRole(friends['iden'])
                with self.raises(s_exc.AuthDeny):
                    await fredcore.count('test:int=11 [:loc=ru]', opts=viewopts)

                friends = await prox.addRole('friends')
                await prox.addRoleRule(friends['iden'], rule, gateiden=layriden)

                friends = await prox.getRoleInfo('friends')
                self.isin(layriden, friends['authgates'])

                wlyr = view2.layers[0]

                await core.delView(view2.iden)
                await core.delLayer(wlyr.iden)

                # Verify that trashing the layer and view deletes the authgate
                self.none(core.auth.getAuthGate(wlyr.iden))
                self.none(core.auth.getAuthGate(view2.iden))

                friends = await prox.getRoleInfo('friends')
                self.notin(layriden, friends['authgates'])

                # Verify that trashing the write layer deletes the remaining rules and backing store
                self.false(pathlib.Path(wlyr.dirn).exists())
                fred = await core.auth.getUserByName('fred')

                self.len(0, fred.getRules(gateiden=wlyr.iden))
                self.len(0, fred.getRules(gateiden=view2.iden))

    async def test_auth_persistence(self):

        with self.getTestDir() as fdir:

            async with self.getTestCoreAndProxy(dirn=fdir) as (core, prox):

                # Set a bunch of permissions
                fred = await prox.addUser('fred')
                await prox.setUserPasswd(fred['iden'], 'secret')

                vdef2 = await core.view.fork()
                view2_iden = vdef2.get('iden')
                view2 = core.getView(view2_iden)

                await core.nodes('[test:int=10] [test:int=11]')
                viewiden = view2.iden
                layriden = view2.layers[0].iden
                rule = (True, ('view', 'read',))
                await prox.addUserRule(fred['iden'], rule, gateiden=viewiden)
                friends = await prox.addAuthRole('friends')
                rule = (True, ('node', 'prop', 'set',))
                await prox.addRoleRule(friends['iden'], rule, gateiden=layriden)
                await prox.addUserRole(fred['iden'], friends['iden'])

            # Restart the core/auth and make sure perms work

            async with self.getTestCoreAndProxy(dirn=fdir) as (core, prox):
                async with core.getLocalProxy(user='fred') as fredcore:
                    viewopts = {'view': view2.iden}
                    self.eq(2, await fredcore.count('test:int', opts=viewopts))
                    self.eq(1, await fredcore.count('test:int=11 [:loc=ru]', opts=viewopts))

                await core.auth.delUser(fred['iden'])
                await core.auth.delRole(friends['iden'])

                self.none(await core.auth.getUserByName('fred'))
                self.none(await core.auth.getRoleByName('friends'))

            # restart after user/role removal and test they stayed gone
            async with self.getTestCoreAndProxy(dirn=fdir) as (core, prox):
                self.none(await core.auth.getUserByName('fred'))
                self.none(await core.auth.getRoleByName('friends'))

    async def test_authgate_pack_after_restart(self):
        # Regression: after a restart, gate.gateusers / gate.gateroles (read by
        # AuthGate.pack(), i.e. $lib.auth.gates.get() and the beholder feed) are
        # loaded from a separate slab than user.authgates / role.authgates. A
        # subsequent gated rule/admin edit must keep the in-memory gate cache in
        # sync, or pack() returns stale rules while user.allowed() (which reads
        # the user/role copy) reports the change. That divergence only resets on
        # a backend restart, not a client reload.
        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                user = await core.auth.addUser('bob')
                role = await core.auth.addRole('staff')
                gateiden = core.getLayer().iden
                await user.addRule((True, ('layer', 'read')), gateiden=gateiden)
                await role.addRule((True, ('layer', 'read')), gateiden=gateiden)
                useriden = user.iden
                roleiden = role.iden

            # restart: gateusers/gateroles now load as objects distinct from the
            # user/role authgate copies.
            async with self.getTestCore(dirn=dirn) as core:
                user = core.auth.user(useriden)
                role = core.auth.role(roleiden)
                gate = core.auth.getAuthGate(gateiden)

                await user.addRule((True, ('node',)), gateiden=gateiden)
                await role.addRule((True, ('node',)), gateiden=gateiden)

                packed = gate.pack()
                packuser = [u for u in packed['users'] if u['iden'] == useriden][0]
                packrole = [r for r in packed['roles'] if r['iden'] == roleiden][0]

                # pack() (gates.get / beholder) must reflect the just-added rule.
                self.isin((True, ('node',)), packuser['rules'])
                self.isin((True, ('node',)), packrole['rules'])

                # admin toggling must likewise reflect in pack().
                await user.setAdmin(True, gateiden=gateiden)
                self.true([u for u in gate.pack()['users'] if u['iden'] == useriden][0]['admin'])

                # removing the rule must also reflect (no stale leftover).
                await user.delRule((True, ('node',)), gateiden=gateiden)
                packuser = [u for u in gate.pack()['users'] if u['iden'] == useriden][0]
                self.notin((True, ('node',)), packuser['rules'])

    async def test_auth_invalid(self):

        async with self.getTestCore() as core:
            with self.raises(s_exc.BadArg):
                await core.auth.setRoleName(core.auth.allrole.iden, 'ninjas')
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setName(1)
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setName('secretroot')
            with self.raises(s_exc.BadArg):
                await core.auth.allrole.setName(1)
            with self.raises(s_exc.BadArg):
                await core.auth.allrole.setName('nobody')
            with self.raises(s_exc.SchemaViolation):
                await core.auth.rootuser.addRule('vi.si')
            with self.raises(s_exc.SchemaViolation):
                await core.auth.rootuser.setRules(None)
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.setRules(None)
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setAdmin('lol')
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setAdmin(False)
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setLocked('lol')
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setLocked(True)
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setArchived('lol')
            with self.raises(s_exc.BadArg):
                await core.auth.rootuser.setArchived(True)
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.addRule((1, ('hehe', 'haha')))
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.setRules([(True, ('hehe', 'haha'), 'newp')])
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.setRules([(True, )])
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.setRules([(True, '')])
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.addRule((True, ('hehe', 'haha', '.newp')))
            with self.raises(s_exc.SchemaViolation):
                await core.auth.allrole.setRules([(True, ('hehe', 'haha', '.newp'))])

    async def test_auth_archived_locked_interaction(self):

        # Check that we can't unlock an archived user
        async with self.getTestCore() as core:
            lowuser = await core.addUser('lowuser')
            useriden = lowuser.get('iden')

            await core.setUserArchived(useriden, True)

            udef = await core.getUserDef(useriden)
            self.true(udef.get('archived'))
            self.true(udef.get('locked'))

            # Unlocking an archived user is invalid
            with self.raises(s_exc.BadArg) as exc:
                await core.setUserLocked(useriden, False)
            self.eq(exc.exception.get('mesg'), 'Cannot unlock archived user.')
            self.eq(exc.exception.get('user'), useriden)
            self.eq(exc.exception.get('username'), 'lowuser')

            # The bottom-half nexus handler also silently ignores an unlock event for an archived
            # user (e.g. during nexus replay of a log written before this rule was enforced)
            await core.auth._push('user:info', useriden, 'locked', False)
            udef = await core.getUserDef(useriden)
            self.true(udef.get('locked'))
            self.true(udef.get('archived'))

    async def test_auth_password_policy(self):
        policy = {
            'complexity': {
                'length': 12,
                'sequences': 3,
                'upper:count': 2,
                'lower:count': 2,
                'lower:valid': string.ascii_lowercase + 'αβγ',
                'special:count': 2,
                'number:count': 2,
            },
            'attempts': 3,
            'previous': 2,
        }

        pass1 = 'jhf9_gaf-xaw-QBX4dqp'
        pass2 = 'rek@hjv6VBV2rwe2qwd!'
        pass3 = 'ZXN-pyv7ber-kzq2kgh'

        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:

            user = await core.auth.addUser('blackout@vertex.link')

            self.none(user.info.get('policy:previous'))
            await user.setPasswd(pass1, nexs=False)
            await user.setPasswd(pass2, nexs=False)
            await user.setPasswd(pass3, nexs=False)
            self.len(2, user.info.get('policy:previous'))

            await user.tryPasswd('newp')
            self.eq(1, user.info.get('policy:attempts'))
            await user.setLocked(False, logged=False)
            self.eq(0, user.info.get('policy:attempts'))

        async with self.getTestCore(conf=conf) as core:
            auth = core.auth
            self.nn(auth.policy)

            user = await auth.addUser('blackout@vertex.link')

            # Compliant passwords
            await core.setUserPasswd(user.iden, pass1)
            await core.setUserPasswd(user.iden, pass2)
            await core.setUserPasswd(user.iden, pass3)

            # Test password attempt reset
            await core.tryUserPasswd(user.name, 'foo')
            self.eq(user.info.get('policy:attempts'), 1)

            await core.tryUserPasswd(user.name, pass3)
            self.eq(user.info.get('policy:attempts'), 0)

            # Test lockout from too many invalid attempts
            self.false(await core.tryUserPasswd(user.name, 'foo'))
            self.false(await core.tryUserPasswd(user.name, 'foo'))
            self.false(await core.tryUserPasswd(user.name, 'foo'))
            self.eq(user.info.get('policy:attempts'), 3)
            self.true(user.info.get('locked'))

            await user.setLocked(False)
            self.eq(user.info.get('policy:attempts'), 0)

            # Test reusing previous password
            with self.raises(s_exc.BadArg) as exc:
                await core.setUserPasswd(user.iden, pass2)
            self.eq(exc.exception.get('failures'), [
                'Password cannot be the same as previous 2 password(s).'
            ])

            await core.setUserPasswd(user.iden, pass1)

            # Test password that doesn't meet complexity requirements
            with self.raises(s_exc.BadArg) as exc:
                await core.setUserPasswd(user.iden, 'Ff1!')
            self.eq(exc.exception.get('failures'), [
                'Password must be at least 12 characters.',
                'Password must contain at least 2 uppercase characters, 1 found.',
                'Password must contain at least 2 lowercase characters, 1 found.',
                'Password must contain at least 2 special characters, 1 found.',
                'Password must contain at least 2 digit characters, 1 found.'
            ])

            # Check sequences
            seqmsg = 'Password must not contain forward/reverse sequences longer than 3 characters.'
            passwords = [
                # letters
                'abcA', 'dcbA', 'Abcd', 'Acba',

                # numbers
                '123A', '432A', 'A234', 'A321',

                # greek alphabet (unicode test)
                'αβγA', 'Aαβγ', 'γβαA', 'Aγβα',

            ]

            for password in passwords:
                with self.raises(s_exc.BadArg) as exc:
                    await core.setUserPasswd(user.iden, password)
                self.isin(seqmsg, exc.exception.get('failures'))

            with self.raises(s_exc.BadArg) as exc:
                await core.setUserPasswd(user.iden, 'AAAA')
            self.eq(exc.exception.get('failures'), [
                'Password must be at least 12 characters.',
                'Password must contain at least 2 lowercase characters, 0 found.',
                'Password must contain at least 2 special characters, 0 found.',
                'Password must contain at least 2 digit characters, 0 found.'
            ])

            with self.raises(s_exc.BadArg) as exc:
                await core.setUserPasswd(user.iden, 'aaaa')
            self.eq(exc.exception.get('failures'), [
                'Password must be at least 12 characters.',
                'Password must contain at least 2 uppercase characters, 0 found.',
                'Password must contain at least 2 special characters, 0 found.',
                'Password must contain at least 2 digit characters, 0 found.'
            ])

            # Setting password to None should work also
            await core.setUserPasswd(user.iden, None)

            # Attempting to add a user with a bad passwd will add the user and fail to set the password
            with self.raises(s_exc.BadArg):
                await core.addUser('bob.grey', email='bob.grey@vertex.link', passwd='noncompliant')
            user = await core.auth.getUserByName('bob.grey')
            self.eq('bob.grey@vertex.link', user.info.get('email'))
            self.len(1, user.info.get('roles'))  # User has the default all role
            # Password was not set
            self.false(await user.tryPasswd('noncompliant'))

        policy = {
            'complexity': {
                'length': None,
            },
        }

        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth

            user = await auth.addUser('blackout@vertex.link')

            await core.setUserPasswd(user.iden, None)

            with self.raises(s_exc.BadArg) as exc:
                await core.setUserPasswd(user.iden, 'αβγA')
            self.isin(
                "Password contains invalid characters: ['α', 'β', 'γ']",
                exc.exception.get('failures')
            )

        policy = {
            'complexity': None,
            'previous': 3,
        }

        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth

            user = await auth.addUser('blackout@vertex.link')
            await core.setUserPasswd(user.iden, pass1)
            await core.setUserPasswd(user.iden, pass2)
            await core.setUserPasswd(user.iden, pass3)

            # Setting password to None should work also
            await core.setUserPasswd(user.iden, None)

            with self.raises(s_exc.BadArg) as exc:
                await core.setUserPasswd(user.iden, pass1)
            self.eq(exc.exception.get('failures'), [
                'Password cannot be the same as previous 3 password(s).'
            ])

        # Single complexity rule, uses default character lists
        policy = {'complexity': {'length': 3}}
        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth
            user = await auth.addUser('blackout@vertex.link')
            with self.raises(s_exc.BadArg):
                await core.setUserPasswd(user.iden, 'no')
            await core.setUserPasswd(user.iden, 'hehe')
            await core.setUserPasswd(user.iden, 'heh')
            with self.raises(s_exc.BadArg) as cm:
                await core.setUserPasswd(user.iden, 'hehαβγ')
            self.isin('Password contains invalid characters', cm.exception.get('mesg'))

        # Complexity disables the *:valid groups so they will not be checked
        policy = {'complexity': {'length': 3,
                                 'upper:valid': None,
                                 'upper:count': 20,
                                 'lower:valid': None,
                                 'lower:count': 20,
                                 'special:valid': None,
                                 'special:count': 20,
                                 'number:valid': None,
                                 'number:count': 20,
                                 }}
        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth
            user = await auth.addUser('blackout@vertex.link')
            with self.raises(s_exc.BadArg):
                await core.setUserPasswd(user.iden, 'no')
            await core.setUserPasswd(user.iden, 'heh')
            await core.setUserPasswd(user.iden, 'hehαβγ1234!!@!@!')

        # Policy only allows lowercase and specials...
        policy = {'complexity': {'length': 2,
                                 'upper:valid': None,
                                 'number:valid': None,
                                 'lower:count': 1,
                                 'special:count': 1,
                                 }}
        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth
            user = await auth.addUser('blackout@vertex.link')
            with self.raises(s_exc.BadArg):
                await core.setUserPasswd(user.iden, 'No')
            with self.raises(s_exc.BadArg):
                await core.setUserPasswd(user.iden, '1o')
            await core.setUserPasswd(user.iden, 'y#s')

        # Policy enforces character sets but doesn't care about minimum entries
        policy = {'complexity': {'length': 3,
                                 'upper:count': None,
                                 'lower:count': None,
                                 'special:count': None,
                                 'number:count': None,
                                 }}
        conf = {'auth:passwd:policy': policy}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth
            user = await auth.addUser('blackout@vertex.link')
            await core.setUserPasswd(user.iden, 'yup')
            await core.setUserPasswd(user.iden, 'Y!0')
            with self.raises(s_exc.BadArg) as cm:
                await core.setUserPasswd(user.iden, 'sadαβγ')
            self.isin('Password contains invalid characters', cm.exception.get('mesg'))

        # No complexity rules
        policy = {'attempts': 1}
        conf = {'auth:passwd:policy': policy, 'auth:passwd': 'secret'}
        async with self.getTestCore(conf=conf) as core:
            auth = core.auth
            user = await auth.addUser('blackout@vertex.link')
            await core.setUserPasswd(user.iden, 'hehe')
            self.true(await user.tryPasswd('hehe'))
            self.false(await user.tryPasswd('newp'))
            self.true(user.isLocked())
            # Root user may track policy lockouts but will not be locked out by failures.
            root = auth.rootuser
            self.false(await root.tryPasswd('newp'))
            self.false(await root.tryPasswd('newpx'))
            self.eq(root.info.get('policy:attempts'), 2)
            self.false(root.isLocked())
            # valid passwod auth resets root atttempt counter.
            self.true(await root.tryPasswd('secret'))
            self.eq(root.info.get('policy:attempts'), 0)

        # auth:passwd does not interact with auth:passwd:policy
        with self.getTestDir() as dirn:
            policy = {'complexity': {'length': 5}}
            conf = {'auth:passwd': 'newp', 'auth:passwd:policy': policy}
            async with self.getTestCore(conf=conf, dirn=dirn) as core:
                user = core.auth.rootuser
                self.false(await user.tryPasswd('hehe'))
                self.true(await user.tryPasswd('newp'))

            conf = {'auth:passwd': 'yupp!!', 'auth:passwd:policy': policy}
            async with self.getTestCore(conf=conf, dirn=dirn) as core:
                user = core.auth.rootuser
                self.false(await user.tryPasswd('newp'))
                self.true(await user.tryPasswd('yupp!!'))

    async def test_auth_deepdeny(self):
        async with self.getTestCore() as core:

            # Create an authgate we can later test against
            fork = await core.callStorm('return( $lib.view.get().fork().iden )')
            await core.callStorm('auth.user.add lowuser')
            await core.callStorm('auth.user.addrule lowuser "!hehe.haha.specific"')
            await core.callStorm('auth.user.addrule lowuser "hehe.something.else"')
            await core.callStorm('auth.user.addrule lowuser "hehe.haha"')
            await core.callStorm('auth.user.addrule lowuser "some.perm"')
            await core.callStorm('auth.role.add ninjas')
            await core.callStorm('auth.role.add clowns')
            await core.callStorm('auth.user.grant --index 0 lowuser ninjas')
            await core.callStorm('auth.user.grant --index 1 lowuser clowns')
            await core.callStorm('auth.role.addrule ninjas some.rule')
            await core.callStorm('auth.role.addrule ninjas --gate $gate another.rule',
                                 opts={'vars': {'gate': fork}})

            user = await core.auth.getUserByName('lowuser')  # type: s_auth.User
            self.false(user.allowed(('hehe',)))
            self.false(user.allowed(('hehe',), deepdeny=True))
            self.true(user.allowed(('hehe', 'haha')))
            self.false(user.allowed(('hehe', 'haha'), deepdeny=True))

            # the deepdeny reason names the more specific user rule which denied it
            reason = user.getAllowedReason(('hehe', 'haha'), deepdeny=True)
            self.false(reason.value)
            self.true(reason.deepdeny)
            self.eq(('hehe', 'haha', 'specific'), reason.rule)
            self.eq('Matched user rule (!hehe.haha.specific).', reason.mesg)

            # without deepdeny, the same perm matches the less specific allow rule
            self.eq('Matched user rule (hehe.haha).', user.getAllowedReason(('hehe', 'haha')).mesg)

            self.true(user.allowed(('hehe', 'haha', 'wow')))
            self.true(user.allowed(('hehe', 'haha', 'wow'), deepdeny=True))
            self.true(user.allowed(('some', 'perm')))
            self.true(user.allowed(('some', 'perm'), deepdeny=True))
            self.true(user.allowed(('some', 'perm', 'here')))
            self.true(user.allowed(('some', 'perm', 'here'), deepdeny=True))

            await core.callStorm('auth.user.delrule lowuser hehe.haha')
            await core.callStorm('auth.user.addrule lowuser hehe')
            self.true(user.allowed(('hehe',)))
            self.false(user.allowed(('hehe',), deepdeny=True))
            self.true(user.allowed(('hehe', 'haha')))
            self.false(user.allowed(('hehe', 'haha'), deepdeny=True))
            self.true(user.allowed(('hehe', 'haha', 'wow')))
            self.true(user.allowed(('hehe', 'haha', 'wow'), deepdeny=True))
            self.false(user.allowed(('weee',)))
            self.false(user.allowed(('weee',), deepdeny=True))
            await core.callStorm('auth.user.delrule lowuser hehe')

            await core.callStorm('auth.role.addrule all "!hehe.something.else.very.specific"')
            self.false(user.allowed(('hehe',)))
            self.false(user.allowed(('hehe',), deepdeny=True))

            self.false(user.allowed(('hehe', 'something')))
            self.true(user.allowed(('hehe', 'something', 'else')))
            self.true(user.allowed(('hehe', 'something', 'else', 'very')))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific')))

            self.false(user.allowed(('hehe', 'something')))
            self.false(user.allowed(('hehe', 'something', 'else'), deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else', 'very'), deepdeny=True))

            # a deepdeny match on a role rule names the role
            reason = user.getAllowedReason(('hehe', 'something', 'else'), deepdeny=True)
            self.true(reason.deepdeny)
            self.eq('all', reason.rolename)
            self.eq('Matched role rule (!hehe.something.else.very.specific) for role all.', reason.mesg)

            # There is NOT a deeper permission here, even though there is a deny rule on the role.
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific', 'more')))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific', 'more'), deepdeny=True))
            await core.callStorm('auth.role.delrule all "!hehe.something.else.very.specific"')

            await core.callStorm('auth.role.addrule --gate $gate all "beep.boop"',
                                 opts={'vars': {'gate': fork}})
            await core.callStorm('auth.role.addrule --gate $gate all "!hehe.something.else.very.specific"',
                                 opts={'vars': {'gate': fork}})
            self.false(user.allowed(('hehe',), gateiden=fork))
            self.false(user.allowed(('hehe', 'something'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else', 'very'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), gateiden=fork))
            self.false(user.allowed(('hehe',), gateiden=fork, deepdeny=True))
            self.false(user.allowed(('hehe', 'something'), gateiden=fork, deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else'), gateiden=fork, deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else', 'very'), gateiden=fork, deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), gateiden=fork, deepdeny=True))

            # a deepdeny match on an authgate role rule names both the role and the gate
            reason = user.getAllowedReason(('hehe', 'something', 'else'), gateiden=fork, deepdeny=True)
            self.true(reason.deepdeny)
            self.eq(fork, reason.gateiden)
            self.eq(f'Matched role rule (!hehe.something.else.very.specific) for role all on gate {fork}.',
                    reason.mesg)

            await core.callStorm('auth.role.delrule --gate $gate all "!hehe.something.else.very.specific"',
                                 opts={'vars': {'gate': fork}})
            await core.callStorm('auth.role.delrule --gate $gate all "beep.boop"',
                                 opts={'vars': {'gate': fork}})

            await core.callStorm('auth.user.addrule --gate $gate lowuser "beep.boop"',
                                 opts={'vars': {'gate': fork}})
            await core.callStorm('auth.user.addrule --gate $gate lowuser "!hehe.something.else.very.specific"',
                                 opts={'vars': {'gate': fork}})
            self.false(user.allowed(('hehe',), gateiden=fork))
            self.false(user.allowed(('hehe', 'something'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else', 'very'), gateiden=fork))
            self.false(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), gateiden=fork))
            self.false(user.allowed(('hehe',), gateiden=fork, deepdeny=True))
            self.false(user.allowed(('hehe', 'something'), gateiden=fork, deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else'), gateiden=fork, deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else', 'very'), gateiden=fork, deepdeny=True))
            # This differs from earlier check as the dd is false; but the user authgate deny is earlier in precedence
            # than the user specific allow
            self.false(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), gateiden=fork, deepdeny=True))

            # a deepdeny match on an authgate user rule names the gate but no role
            reason = user.getAllowedReason(('hehe', 'something', 'else'), gateiden=fork, deepdeny=True)
            self.true(reason.deepdeny)
            self.none(reason.roleiden)
            self.eq(f'Matched user rule (!hehe.something.else.very.specific) on gate {fork}.',
                    reason.mesg)

            await core.callStorm('auth.user.delrule --gate $gate lowuser "!hehe.something.else.very.specific"',
                                 opts={'vars': {'gate': fork}})
            await core.callStorm('auth.user.delrule --gate $gate lowuser "beep.boop"',
                                 opts={'vars': {'gate': fork}})

            await core.callStorm('auth.user.mod --admin (true) lowuser --gate $gate', opts={'vars': {'gate': fork}})
            self.true(user.allowed(('hehe',), gateiden=fork))
            self.true(user.allowed(('hehe', 'something'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else', 'very'), gateiden=fork))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), gateiden=fork))

            self.true(user.allowed(('hehe',), gateiden=fork, deepdeny=True))
            self.true(user.allowed(('hehe', 'something'), gateiden=fork, deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else'), gateiden=fork, deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else', 'very'), gateiden=fork, deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), gateiden=fork, deepdeny=True))

            # gate admin short circuits the deepdeny check entirely
            reason = user.getAllowedReason(('hehe',), gateiden=fork, deepdeny=True)
            self.false(reason.deepdeny)
            self.true(reason.isadmin)
            self.eq(f'The user is an admin of auth gate {fork}.', reason.mesg)

            await core.callStorm('auth.user.mod --admin (false) lowuser --gate $gate', opts={'vars': {'gate': fork}})

            await core.callStorm('auth.user.mod --admin (true) lowuser')
            self.true(user.allowed(('hehe',)))
            self.true(user.allowed(('hehe', 'something')))
            self.true(user.allowed(('hehe', 'something', 'else')))
            self.true(user.allowed(('hehe', 'something', 'else', 'very')))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific')))
            self.true(user.allowed(('hehe',), deepdeny=True))
            self.true(user.allowed(('hehe', 'something')))
            self.true(user.allowed(('hehe', 'something', 'else'), deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else', 'very'), deepdeny=True))
            self.true(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), deepdeny=True))
            await core.callStorm('auth.user.mod --admin (false) lowuser')

            await core.callStorm('auth.user.mod --locked (true) lowuser')
            self.false(user.allowed(('hehe',), deepdeny=True))
            self.false(user.allowed(('hehe', 'something'), deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else'), deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else', 'very'), deepdeny=True))
            self.false(user.allowed(('hehe', 'something', 'else', 'very', 'specific'), deepdeny=True))

    async def test_auth_allowed_reason(self):

        async with self.getTestCore() as core:

            fork = await core.callStorm('return( $lib.view.get().fork().iden )')

            user = await core.auth.addUser('lowuser')
            role = await core.auth.addRole('ninjas')

            # allowed() and getAllowedReason() share a single cache entry
            self.len(0, user.permcache)
            self.none(user.allowed(('foo', 'bar')))
            self.len(1, user.permcache)

            reason = user.getAllowedReason(('foo', 'bar'))
            self.len(1, user.permcache)
            self.none(reason.value)
            self.true(reason.default)
            self.eq('No matching rule found. (default: none)', reason.mesg)

            # the caller default is reported in the reason
            self.eq('No matching rule found. (default: true)',
                    user.getAllowedReason(('foo', 'bar'), default=True).mesg)

            user.clearAuthCache()
            self.len(0, user.permcache)

            # a matching user rule
            await user.addRule((True, ('foo',)))
            reason = user.getAllowedReason(('foo', 'bar'))
            self.true(reason.value)
            self.false(reason.default)
            self.eq(('foo',), reason.rule)
            self.eq('Matched user rule (foo).', reason.mesg)

            # a matching deny rule takes precedence over the caller default
            await user.addRule((False, ('foo', 'bar')), indx=0)
            reason = user.getAllowedReason(('foo', 'bar'), default=True)
            self.false(reason.value)
            self.false(reason.default)
            self.eq('Matched user rule (!foo.bar).', reason.mesg)
            self.false(user.allowed(('foo', 'bar'), default=True))

            # a matching role rule
            await user.grant(role.iden)
            await role.addRule((True, ('baz',)))
            reason = user.getAllowedReason(('baz', 'faz'))
            self.true(reason.value)
            self.eq(role.iden, reason.roleiden)
            self.eq('Matched role rule (baz) for role ninjas.', reason.mesg)

            # a matching authgate user rule
            await user.addRule((True, ('hehe',)), gateiden=fork)
            reason = user.getAllowedReason(('hehe', 'haha'), gateiden=fork)
            self.true(reason.value)
            self.eq(fork, reason.gateiden)
            self.eq(f'Matched user rule (hehe) on gate {fork}.', reason.mesg)

            # a matching authgate role rule
            await role.addRule((True, ('wow',)), gateiden=fork)
            reason = user.getAllowedReason(('wow', 'such'), gateiden=fork)
            self.true(reason.value)
            self.eq(role.iden, reason.roleiden)
            self.eq(f'Matched role rule (wow) for role ninjas on gate {fork}.', reason.mesg)

            # authgate admin
            await user.setAdmin(True, gateiden=fork)
            reason = user.getAllowedReason(('newp', 'newp'), gateiden=fork)
            self.true(reason.value)
            self.true(reason.isadmin)
            self.eq(f'The user is an admin of auth gate {fork}.', reason.mesg)
            await user.setAdmin(False, gateiden=fork)

            # global admin
            await user.setAdmin(True)
            reason = user.getAllowedReason(('newp', 'newp'))
            self.true(reason.value)
            self.true(reason.isadmin)
            self.eq('The user is a global admin.', reason.mesg)
            await user.setAdmin(False)

            # locked takes precedence over everything
            await user.setLocked(True)
            reason = user.getAllowedReason(('foo', 'bar'), default=True)
            self.false(reason.value)
            self.true(reason.islocked)
            self.eq('The user is locked.', reason.mesg)

    async def test_lib_auth_gate_mod_rules(self):
        async with self.getTestCore() as core:

            nodeadd = (True, ('node', 'add'))
            tagadd = (True, ('node', 'tag', 'add'))
            viewread = (True, ('view', 'read'))

            allrole = await core.auth.getRoleByName('all')
            rootuser = await core.auth.getUserByName('root')

            user00 = await core.auth.addUser('user00')
            user01 = await core.auth.addUser('user01')
            user02 = await core.auth.addUser('user02')
            role00 = await core.auth.addRole('role00')

            await user00.addRule(nodeadd, gateiden=core.view.iden)
            await user01.addRule(nodeadd, gateiden=core.view.iden)
            await role00.addRule(tagadd, gateiden=core.view.iden)

            # Make user01/02 admins so they don't get removed when we remove all the rules
            await user01.setAdmin(True, gateiden=core.view.iden)
            await user02.setAdmin(True, gateiden=core.view.iden)

            viewgate = core.auth.getAuthGate(core.view.iden)
            gate = viewgate.pack()

            # The auth gate should show the new user/role rules
            self.eq(gate.get('iden'), core.view.iden)
            self.eq(gate.get('type'), 'view')
            self.sorteq(gate.get('roles'), [
                {
                    'admin': False,
                    'iden': allrole.iden,
                    'rules': (viewread,),
                },
                {
                    'admin': False,
                    'iden': role00.iden,
                    'rules': (tagadd,),
                },
            ], key=lambda x: x.get('iden'))
            self.sorteq(gate.get('users'), [
                {
                    'admin': True,
                    'iden': rootuser.iden,
                    'rules': (),
                },
                {
                    'admin': False,
                    'iden': user00.iden,
                    'rules': (nodeadd,),
                },
                {
                    'admin': True,
                    'iden': user01.iden,
                    'rules': (nodeadd,),
                },
                {
                    'admin': True,
                    'iden': user02.iden,
                    'rules': (),
                },
            ], key=lambda x: x.get('iden'))

            await user00.delRule(nodeadd, gateiden=core.view.iden)
            await user01.delRule(nodeadd, gateiden=core.view.iden)
            await role00.delRule(tagadd, gateiden=core.view.iden)

            viewgate = core.auth.getAuthGate(core.view.iden)
            gate = viewgate.pack()

            # The auth gate should not list the user00/role00 at all since
            # there are no rules
            self.eq(gate.get('iden'), core.view.iden)
            self.eq(gate.get('type'), 'view')
            self.sorteq(gate.get('roles'), [
                {
                    'admin': False,
                    'iden': allrole.iden,
                    'rules': (viewread,),
                },
            ], key=lambda x: x.get('iden'))
            self.sorteq(gate.get('users'), [
                {
                    'admin': True,
                    'iden': rootuser.iden,
                    'rules': (),
                },
                {
                    'admin': True,
                    'iden': user01.iden,
                    'rules': (),
                },
                {
                    'admin': True,
                    'iden': user02.iden,
                    'rules': (),
                },
            ], key=lambda x: x.get('iden'))

            await user00.addRule(nodeadd, gateiden=core.view.iden)
            await role00.addRule(tagadd, gateiden=core.view.iden)

            viewgate = core.auth.getAuthGate(core.view.iden)
            gate = viewgate.pack()

            # The auth gate should show the new user/role rules
            self.eq(gate.get('iden'), core.view.iden)
            self.eq(gate.get('type'), 'view')
            self.sorteq(gate.get('roles'), [
                {
                    'admin': False,
                    'iden': allrole.iden,
                    'rules': (viewread,),
                },
                {
                    'admin': False,
                    'iden': role00.iden,
                    'rules': (tagadd,),
                },
            ], key=lambda x: x.get('iden'))
            self.sorteq(gate.get('users'), [
                {
                    'admin': True,
                    'iden': rootuser.iden,
                    'rules': (),
                },
                {
                    'admin': False,
                    'iden': user00.iden,
                    'rules': (nodeadd,),
                },
                {
                    'admin': True,
                    'iden': user01.iden,
                    'rules': (),
                },
                {
                    'admin': True,
                    'iden': user02.iden,
                    'rules': (),
                },
            ], key=lambda x: x.get('iden'))

            # Removing admin status and having no rules should remove the entry
            await user02.setAdmin(False, gateiden=core.view.iden)

            viewgate = core.auth.getAuthGate(core.view.iden)
            gate = viewgate.pack()

            # The auth gate should show the new user/role rules
            self.eq(gate.get('iden'), core.view.iden)
            self.eq(gate.get('type'), 'view')
            self.sorteq(gate.get('roles'), [
                {
                    'admin': False,
                    'iden': allrole.iden,
                    'rules': (viewread,),
                },
                {
                    'admin': False,
                    'iden': role00.iden,
                    'rules': (tagadd,),
                },
            ], key=lambda x: x.get('iden'))
            self.sorteq(gate.get('users'), [
                {
                    'admin': True,
                    'iden': rootuser.iden,
                    'rules': (),
                },
                {
                    'admin': False,
                    'iden': user00.iden,
                    'rules': (nodeadd,),
                },
                {
                    'admin': True,
                    'iden': user01.iden,
                    'rules': (),
                },
            ], key=lambda x: x.get('iden'))

    async def test_auth_profile_perms(self):

        async with self.getTestCore() as core:

            auth = core.auth
            user = await auth.addUser('visi')

            self.false(user.allowed(('auth', 'user', 'profile', 'get', 'fullname')))
            self.false(user.allowed(('auth', 'user', 'profile', 'set', 'fullname')))
            self.false(user.allowed(('auth', 'user', 'profile', 'del', 'fullname')))

            await core.addUserRule(user.iden, (True, ('auth', 'user', 'profile', 'get', 'fullname')))
            await core.addUserRule(user.iden, (True, ('auth', 'user', 'profile', 'set', 'fullname')))
            await core.addUserRule(user.iden, (True, ('auth', 'user', 'profile', 'del', 'fullname')))

            self.true(user.allowed(('auth', 'user', 'profile', 'get', 'fullname')))
            self.true(user.allowed(('auth', 'user', 'profile', 'set', 'fullname')))
            self.true(user.allowed(('auth', 'user', 'profile', 'del', 'fullname')))

            self.false(user.allowed(('auth', 'user', 'profile', 'get', 'nickname')))
            self.false(user.allowed(('auth', 'user', 'profile', 'set', 'nickname')))
            self.false(user.allowed(('auth', 'user', 'profile', 'del', 'nickname')))
