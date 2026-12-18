import gc
import os
import ssl
import copy
import stat
import time
import fcntl
import regex
import shutil
import signal
import socket
import asyncio
import hashlib
import logging
import zipfile
import argparse
import platform
import tempfile
import functools
import itertools
import contextlib
import collections
import multiprocessing

import aiohttp
import tornado.web as t_web
import tornado.log as t_log

import synapse.exc as s_exc

import synapse.data as s_data
import synapse.common as s_common
import synapse.daemon as s_daemon
import synapse.telepath as s_telepath

import synapse.lib.auth as s_auth
import synapse.lib.base as s_base
import synapse.lib.boss as s_boss
import synapse.lib.coro as s_coro
import synapse.lib.link as s_link
import synapse.lib.task as s_task
import synapse.lib.cache as s_cache
import synapse.lib.const as s_const
import synapse.lib.drive as s_drive
import synapse.lib.nexus as s_nexus
import synapse.lib.queue as s_queue
import synapse.lib.scope as s_scope
import synapse.lib.config as s_config
import synapse.lib.health as s_health
import synapse.lib.certdir as s_certdir
import synapse.lib.httpapi as s_httpapi
import synapse.lib.logging as s_logging
import synapse.lib.msgpack as s_msgpack
import synapse.lib.schemas as s_schemas
import synapse.lib.spooled as s_spooled
import synapse.lib.urlhelp as s_urlhelp
import synapse.lib.version as s_version
import synapse.lib.lmdbslab as s_lmdbslab
import synapse.lib.stormsvc as s_stormsvc
import synapse.lib.thisplat as s_thisplat
import synapse.lib.provision as s_provision
import synapse.lib.httpclient as s_httpclient
import synapse.lib.processpool as s_processpool

import synapse.lib.crypto.passwd as s_passwd

import synapse.tools.service.backup as s_t_backup

logger = logging.getLogger(__name__)

NEXUS_VERSION = (3, 0)


SLAB_MAP_SIZE = 128 * s_const.mebibyte
SSLCTX_CACHE_SIZE = 64

ONBOOT_OPTIMIZE_PROGRESS_SECS = 30

# When SYN_PROVISION_FOLLOWER is set, a follower waits indefinitely for a leader of
# its service type to appear. PROV_FOLLOWER_WAIT_INTERVAL is the poll/retry interval
# and PROV_FOLLOWER_WARN_TIMEOUT is how often ( seconds ) to log a warning while the
# leader remains unresolved.
PROV_FOLLOWER_WAIT_INTERVAL = 1.0
PROV_FOLLOWER_WARN_TIMEOUT = 60.0

'''
Base classes for the synapse "cell" microservice architecture.
'''

PERM_DENY = 0
PERM_READ = 1
PERM_EDIT = 2
PERM_ADMIN = 3

permnames = {
    PERM_DENY: 'deny',
    PERM_READ: 'read',
    PERM_EDIT: 'edit',
    PERM_ADMIN: 'admin',
}

diskspace = "Insufficient free space on disk."

def adminapi(log=False):
    '''
    Decorator for CellApi (and subclasses) for requiring a method to be called only by an admin user.

    Args:
        log (bool): If set to True, log the user, function and arguments.
    '''

    def decrfunc(func):

        @functools.wraps(func)
        def wrapped(self, *args, **kwargs):

            if self.user is not None and not self.user.isAdmin():
                raise s_exc.AuthDeny(mesg=f'User is not an admin [{self.user.name}]',
                                     user=self.user.iden, username=self.user.name)
            if log:
                extra = s_logging.getLogExtra(func=func.__qualname__, args=args, kwargs=kwargs)
                logger.info('Admin API invoked api=%s', func.__qualname__, extra=extra)

            return func(self, *args, **kwargs)

        wrapped.__syn_wrapped__ = 'adminapi'

        return wrapped

    return decrfunc

def from_leader(func):
    '''
    Decorator used to indicate that the decorated method must call up to the
    leader to perform it's work.

    This only works on Cell classes and subclasses. The decorated method name
    MUST be the same as the telepath API name.
    '''
    @functools.wraps(func)
    async def wrapper(self, *args, **kwargs):
        if not self.isactive:
            proxy = await self.nexsroot.client.proxy()
            api = getattr(proxy, func.__name__)
            return await api(*args, **kwargs)

        return await func(self, *args, **kwargs)

    wrapper._from_leader = True
    return wrapper

def nopoolapi(func):
    '''
    Decorator for CellApi methods which a cell must always serve itself.

    A cell which provides a read pool hands its other CellApi methods off to a
    read worker process. A method marked with this is never handed off: one which
    returns a Share, reports on the cell process itself, or writes enough that
    forwarding the writes from a worker would be slow.
    '''
    func._nopoolapi = True
    return func

# target size of each backup `('data', <bytes>)` message.
BACKUP_CHUNKSIZE = 1024 * 1024

class _BackupWriter:
    '''
    A write-only file object used inside the backup subprocess: it batches the zip
    archive bytes into `('data', <chunk>)` messages passed to the `emit` callable,
    while computing the running size and sha256 of the archive. The `emit` callable
    is responsible for framing/transporting the message (see `_backupProc` and
    `_backupProcHandoff`).
    '''
    def __init__(self, emit, chunksize=BACKUP_CHUNKSIZE):
        self.emit = emit
        self.chunksize = chunksize
        self.buf = bytearray()
        self.size = 0
        self.sha256 = hashlib.sha256()

    def _emit(self, chunk):
        self.size += len(chunk)
        self.sha256.update(chunk)
        self.emit(('data', chunk))

    def write(self, byts):
        self.buf += byts
        while len(self.buf) >= self.chunksize:
            self._emit(bytes(self.buf[:self.chunksize]))
            del self.buf[:self.chunksize]

        return len(byts)

    def flush(self):
        if self.buf:
            self._emit(bytes(self.buf))
            self.buf.clear()

def _emitBackupData(lmdbinfo, srcdir, emit):
    '''
    Stream the zip archive as `('data', <chunk>)` messages via `emit` and return
    the terminal `fini` info (compressed `size`, `sha256` and uncompressed
    `rawsize` of the archive).
    '''
    writer = _BackupWriter(emit)
    rawsize = s_t_backup.iterslabzip(lmdbinfo, srcdir, writer)
    writer.flush()
    return {'size': writer.size, 'sha256': writer.sha256.hexdigest(), 'rawsize': rawsize}

class CellApi(s_base.Base):

    async def __anit__(self, cell, link, user):
        await s_base.Base.__anit__(self)
        self.cell = cell
        self.link = link
        assert user
        self.user = user
        self.sess = self.link.get('sess')  # type: s_daemon.Sess
        self.sess.user = user
        await self.initCellApi()

    async def initCellApi(self):
        pass

    @adminapi(log=True)
    async def shutdown(self, *, timeout=None, drain=False):
        return await self.cell.shutdown(timeout=timeout, drain=drain)

    @adminapi(log=True)
    async def freeze(self, *, timeout=30):
        return await self.cell.freeze(timeout=timeout)

    @adminapi(log=True)
    async def resume(self):
        return await self.cell.resume()

    @adminapi()
    async def logs(self, *, last=100):
        return await self.cell.logs(last=last)

    @adminapi()
    async def watch(self, *, last=100):
        async for item in self.cell.watch(last=last):
            yield item

    async def allowed(self, perm, *, default=None):
        '''
        Check if the user has the requested permission.

        Args:
            perm: permission path components to check
            default: Value returned if no value stored

        Examples:

            Form a path and check the permission from a remote proxy::

                perm = ('node', 'add', 'inet:ipv4')
                allowed = await prox.allowed(perm)
                if allowed:
                    dostuff()

        Returns:
            Optional[bool]: True if the user has permission, False if explicitly denied, None if no entry
        '''
        return self.user.allowed(perm, default=default)

    async def _reqUserAllowed(self, perm):
        '''
        Helper method that subclasses can use for user permission checking.

        Args:
            perm: permission path components to check

        Notes:
            This can be used to require a permission; and will throw an exception if the permission is not allowed.

        Examples:

            Implement an API that requires a user to have a specific permission in order to execute it::

                async def makeWidget(self, wvalu, wtype):
                    # This will throw if the user doesn't have the appropriate widget permission
                    await self._reqUserAllowed(('widget', wtype))
                    return await self.cell.makeWidget((wvalu, wtype))

        Returns:
            None: This API does not return anything. It only throws an exception on failure.

        Raises:
            s_exc.AuthDeny: If the permission is not allowed.

        '''
        if not self.user.allowed(perm):
            perm = '.'.join(perm)
            mesg = f'User must have permission {perm}'
            raise s_exc.AuthDeny(mesg=mesg, perm=perm, username=self.user.name, user=self.user.iden)

    def getCellType(self):
        return self.cell.getCellType()

    def getCellIden(self):
        return self.cell.getCellIden()

    @nopoolapi
    async def getCellRunId(self):
        return await self.cell.getCellRunId()

    @nopoolapi
    async def isCellActive(self):
        '''
        Returns True if the cell is an active/leader cell.
        '''
        return await self.cell.isCellActive()

    def getPermDef(self, perm):
        '''
        Return a specific permission definition.
        '''
        return self.cell.getPermDef(perm)

    def getPermDefs(self):
        '''
        Return a non-comprehensive list of perm definitions.
        '''
        return self.cell.getPermDefs()

    @adminapi()
    def getNexsIndx(self):
        self.cell.boss.reqNotShut()
        return self.cell.getNexsIndx()

    @adminapi()
    async def readyToMirror(self):
        return await self.cell.readyToMirror()

    @adminapi()
    async def getMirrorUrls(self):
        return await self.cell.getMirrorUrls()

    @adminapi(log=True)
    async def cullNexsLog(self, offs):
        '''
        Remove Nexus log entries up to (and including) the given offset.

        Note:
            If there are consumers of this cell's nexus log they must
            be caught up to at least the offs argument before culling.

            Only rotated logs where the last index is less than the
            provided offset will be removed from disk.

        Args:
            offs (int): The offset to remove entries up to.

        Returns:
            bool: Whether the cull was executed
        '''
        return await self.cell.cullNexsLog(offs)

    @adminapi(log=True)
    async def rotateNexsLog(self):
        '''
        Rotate the Nexus log at the current offset.

        Returns:
            int: The starting index of the active Nexus log
        '''
        return await self.cell.rotateNexsLog()

    @adminapi(log=True)
    async def trimNexsLog(self, *, consumers=None, timeout=60):
        '''
        Rotate and cull the Nexus log (and those of any consumers) at the current offset.

        Note:
            If the consumers argument is provided they will first be checked
            if online before rotating and raise otherwise.
            After rotation, all consumers must catch-up to the offset to cull
            at before executing the cull, and will raise otherwise.

        Args:
            consumers (list or None): Optional list of telepath URLs for downstream Nexus log consumers.
            timeout (int): Time in seconds to wait for downstream consumers to be caught up.

        Returns:
            int: The offset that the Nexus log was culled up to and including.
        '''
        return await self.cell.trimNexsLog(consumers=consumers, timeout=timeout)

    @adminapi()
    async def waitNexsOffs(self, offs, *, timeout=None):
        '''
        Wait for the Nexus log to write an offset.

        Args:
            offs (int): The offset to wait for.
            timeout (int or None): An optional timeout in seconds.

        Returns:
            bool: True if the offset was written, False if it timed out.
        '''
        return await self.cell.waitNexsOffs(offs, timeout=timeout)

    @adminapi(log=True)
    async def promote(self, *, force=False):
        return await self.cell.promote(force=force)

    @adminapi(log=True)
    async def handoff(self, turl, *, timeout=30):
        return await self.cell.handoff(turl, timeout=timeout)

    @adminapi(log=True)
    async def demote(self, timeout=None):
        return await self.cell.demote(timeout=timeout)

    def getCellUser(self):
        return self.user.pack()

    @nopoolapi
    async def getCellInfo(self):
        return await self.cell.getCellInfo()

    @adminapi()
    async def getRevokedCert(self, certhash):
        '''
        Return the revoked certificate record for a certificate SHA256 hash or None.
        '''
        return self.cell.getRevokedCert(certhash)

    @adminapi()
    async def getRevokedCerts(self):
        '''
        Yield the revoked certificate records known to the service.
        '''
        async for info in self.cell.getRevokedCerts():
            yield info

    @adminapi()
    async def getSystemInfo(self):
        '''
        Get info about the system in which the cell is running

        Returns:
            A dictionary with the following keys.  All size values are in bytes:
                - volsize - Volume where cell is running total space
                - volfree - Volume where cell is running free space
                - celluptime - Cell uptime in microseconds
                - cellrealdisk - Cell's use of disk, equivalent to du
                - cellapprdisk - Cell's apparent use of disk, equivalent to ls -l
                - osversion - OS version/architecture
                - pyversion - Python version
                - totalmem - Total memory in the system
                - availmem - Available memory in the system
        '''
        return await self.cell.getSystemInfo()

    def setCellUser(self, iden):
        '''
        Switch to another user (admin only).

        This API allows remote admin/service accounts
        to impersonate a user.  Used mostly by services
        that manage their own authentication/sessions.
        '''
        if not self.user.isAdmin():
            mesg = 'setCellUser() caller must be admin.'
            raise s_exc.AuthDeny(mesg=mesg, user=self.user.iden, username=self.user.name)

        user = self.cell.auth.user(iden)
        if user is None:
            raise s_exc.NoSuchUser(mesg=f'Unable to set cell user iden to {iden}', user=iden)

        if user.isLocked():
            raise s_exc.AuthDeny(mesg=f'User ({user.name}) is locked.', user=user.iden, username=user.name)

        self.user = user
        self.link.get('sess').user = user
        return True

    @nopoolapi
    async def ps(self):
        return await self.cell.ps(self.user)

    @nopoolapi
    async def kill(self, iden):
        return await self.cell.kill(self.user, iden)

    @nopoolapi
    @adminapi()
    async def getTasks(self, *, peers=True, timeout=None):
        async for task in self.cell.getTasks(peers=peers, timeout=timeout):
            yield task

    @nopoolapi
    @adminapi()
    async def getTask(self, iden, *, peers=True, timeout=None):
        return await self.cell.getTask(iden, peers=peers, timeout=timeout)

    @nopoolapi
    @adminapi()
    async def killTask(self, iden, *, peers=True, timeout=None):
        return await self.cell.killTask(iden, peers=peers, timeout=timeout)

    @adminapi(log=True)
    async def behold(self):
        '''
        Yield Cell system messages
        '''
        async for mesg in self.cell.behold():
            yield mesg

    @adminapi(log=True)
    async def addUser(self, name, *, passwd=None, email=None, iden=None):
        return await self.cell.addUser(name, passwd=passwd, email=email, iden=iden)

    @adminapi(log=True)
    async def delUser(self, iden):
        return await self.cell.delUser(iden)

    @adminapi(log=True)
    async def addRole(self, name, *, iden=None):
        return await self.cell.addRole(name, iden=iden)

    @adminapi(log=True)
    async def delRole(self, iden):
        return await self.cell.delRole(iden)

    async def addUserApiKey(self, name, *, duration=None, useriden=None):
        if useriden is None:
            useriden = self.user.iden

        if self.user.iden == useriden:
            self.user.confirm(('auth', 'self', 'set', 'apikey'), default=True)
        else:
            self.user.confirm(('auth', 'user', 'set', 'apikey'))

        return await self.cell.addUserApiKey(useriden, name, duration=duration)

    async def listUserApiKeys(self, *, useriden=None):
        if useriden is None:
            useriden = self.user.iden

        # Listing your own API key metadata does not require a permission.
        if self.user.iden != useriden:
            self.user.confirm(('auth', 'user', 'set', 'apikey'))

        return await self.cell.listUserApiKeys(useriden)

    async def delUserApiKey(self, iden):
        apikey = await self.cell.getUserApiKey(iden)
        if apikey is None:
            mesg = f'User API key with {iden=} does not exist.'
            raise s_exc.NoSuchIden(mesg=mesg, iden=iden)

        useriden = apikey.get('user')

        if self.user.iden == useriden:
            self.user.confirm(('auth', 'self', 'set', 'apikey'), default=True)
        else:
            self.user.confirm(('auth', 'user', 'set', 'apikey'))

        return await self.cell.delUserApiKey(iden)

    @adminapi()
    async def dyncall(self, iden, todo, *, gatekeys=()):
        return await self.cell.dyncall(iden, todo, gatekeys=gatekeys)

    @adminapi()
    async def dyniter(self, iden, todo, *, gatekeys=()):
        async for item in self.cell.dyniter(iden, todo, gatekeys=gatekeys):
            yield item

    @adminapi()
    async def issue(self, nexsiden: str, event: str, args, kwargs, *, meta=None, wait=True):
        return await self.cell.nexsroot.issue(nexsiden, event, args, kwargs, meta, wait=wait)

    @adminapi(log=True)
    async def delAuthUser(self, name):
        await self.cell.auth.delUser(name)

    @adminapi(log=True)
    async def addAuthRole(self, name):
        role = await self.cell.auth.addRole(name)
        return role.pack()

    @adminapi(log=True)
    async def delAuthRole(self, name):
        await self.cell.auth.delRole(name)

    @adminapi()
    async def getAuthUsers(self, *, archived=False):
        '''
        Args:
            archived (bool):  If true, list all users, else list non-archived users
        '''
        return await self.cell.getAuthUsers(archived=archived)

    @adminapi()
    async def getAuthRoles(self):
        return await self.cell.getAuthRoles()

    @adminapi(log=True)
    async def addUserRule(self, iden, rule, *, indx=None, gateiden=None):
        return await self.cell.addUserRule(iden, rule, indx=indx, gateiden=gateiden)

    @adminapi(log=True)
    async def setUserRules(self, iden, rules, *, gateiden=None):
        return await self.cell.setUserRules(iden, rules, gateiden=gateiden)

    @adminapi(log=True)
    async def setRoleRules(self, iden, rules, *, gateiden=None):
        return await self.cell.setRoleRules(iden, rules, gateiden=gateiden)

    @adminapi(log=True)
    async def addRoleRule(self, iden, rule, *, indx=None, gateiden=None):
        return await self.cell.addRoleRule(iden, rule, indx=indx, gateiden=gateiden)

    @adminapi(log=True)
    async def delUserRule(self, iden, rule, *, gateiden=None):
        return await self.cell.delUserRule(iden, rule, gateiden=gateiden)

    @adminapi(log=True)
    async def delRoleRule(self, iden, rule, *, gateiden=None):
        return await self.cell.delRoleRule(iden, rule, gateiden=gateiden)

    @adminapi(log=True)
    async def setUserAdmin(self, iden, admin, *, gateiden=None):
        return await self.cell.setUserAdmin(iden, admin, gateiden=gateiden)

    async def setUserPasswd(self, iden, passwd):

        await self.cell.auth.reqUser(iden)

        if self.user.iden == iden:
            self.user.confirm(('auth', 'self', 'set', 'passwd'), default=True)
            return await self.cell.setUserPasswd(iden, passwd)

        self.user.confirm(('auth', 'user', 'set', 'passwd'))
        return await self.cell.setUserPasswd(iden, passwd)

    @adminapi()
    async def genUserOnepass(self, iden, *, duration=60000):
        return await self.cell.genUserOnepass(iden, duration)

    @adminapi(log=True)
    async def setUserLocked(self, useriden, locked):
        return await self.cell.setUserLocked(useriden, locked)

    @adminapi(log=True)
    async def setUserArchived(self, useriden, archived):
        return await self.cell.setUserArchived(useriden, archived)

    @adminapi(log=True)
    async def setUserEmail(self, useriden, email):
        return await self.cell.setUserEmail(useriden, email)

    @adminapi(log=True)
    async def addUserRole(self, useriden, roleiden, *, indx=None):
        return await self.cell.addUserRole(useriden, roleiden, indx=indx)

    @adminapi(log=True)
    async def setUserRoles(self, useriden, roleidens):
        return await self.cell.setUserRoles(useriden, roleidens)

    @adminapi(log=True)
    async def delUserRole(self, useriden, roleiden):
        return await self.cell.delUserRole(useriden, roleiden)

    async def getUserInfo(self, name):
        user = await self.cell.auth.reqUserByName(name)
        if self.user.isAdmin() or self.user.iden == user.iden:
            info = user.pack()
            info['roles'] = [self.cell.auth.role(r).name for r in info['roles']]
            return info

        mesg = 'getUserInfo denied for non-admin and non-self'
        raise s_exc.AuthDeny(mesg=mesg, user=self.user.iden, username=self.user.name)

    async def getRoleInfo(self, name):
        role = await self.cell.auth.reqRoleByName(name)
        if self.user.isAdmin() or role.iden in self.user.info.get('roles', ()):
            return role.pack()

        mesg = 'getRoleInfo denied for non-admin and non-member'
        raise s_exc.AuthDeny(mesg=mesg, user=self.user.iden, username=self.user.name)

    @adminapi()
    async def getUserDef(self, iden, *, packroles=True):
        return await self.cell.getUserDef(iden, packroles=packroles)

    @adminapi()
    async def getAuthGate(self, iden):
        return await self.cell.getAuthGate(iden)

    @adminapi()
    async def getAuthGates(self):
        return await self.cell.getAuthGates()

    @adminapi()
    async def getRoleDef(self, iden):
        return await self.cell.getRoleDef(iden)

    @adminapi()
    async def getUserDefByName(self, name):
        return await self.cell.getUserDefByName(name)

    @adminapi()
    async def getRoleDefByName(self, name):
        return await self.cell.getRoleDefByName(name)

    @adminapi()
    async def getUserDefs(self):
        return await self.cell.getUserDefs()

    @adminapi()
    async def getRoleDefs(self):
        return await self.cell.getRoleDefs()

    @adminapi()
    async def isUserAllowed(self, iden, perm, *, gateiden=None, default=False):
        return await self.cell.isUserAllowed(iden, perm, gateiden=gateiden, default=default)

    @adminapi()
    async def isRoleAllowed(self, iden, perm, *, gateiden=None):
        return await self.cell.isRoleAllowed(iden, perm, gateiden=gateiden)

    @adminapi()
    async def tryUserPasswd(self, name, passwd):
        return await self.cell.tryUserPasswd(name, passwd)

    @adminapi()
    async def getUserProfile(self, iden):
        return await self.cell.getUserProfile(iden)

    @adminapi()
    async def getUserProfInfo(self, iden, name):
        return await self.cell.getUserProfInfo(iden, name)

    @adminapi()
    async def setUserProfInfo(self, iden, name, valu):
        return await self.cell.setUserProfInfo(iden, name, valu)

    @adminapi()
    async def popUserProfInfo(self, iden, name, *, default=None):
        return await self.cell.popUserProfInfo(iden, name, default=default)

    @adminapi()
    async def checkUserApiKey(self, key):
        return await self.cell.checkUserApiKey(key)

    @nopoolapi
    async def getHealthCheck(self):
        await self._reqUserAllowed(('health',))
        return await self.cell.getHealthCheck()

    @adminapi()
    async def getDmonSessions(self):
        return await self.cell.getDmonSessions()

    @adminapi()
    async def getNexusChanges(self, offs, *, tellready=False, wait=True):
        async for item in self.cell.getNexusChanges(offs, tellready=tellready, wait=wait):
            yield item

    @adminapi()
    async def initBackupStream(self):
        '''
        Take a live backup of the service and stream it as a series of typed messages.

        Yields:
            (str, object): `(mesgtype, info)` tuples. The first message is
            `('init', {...})` and carries metadata known before streaming (including the
            captured `nexsoffs`). It is followed by `('data', <bytes>)` chunks of the
            compressed archive, terminated by `('fini', {'size', 'sha256'})` on success or
            `('err', {...excinfo})` (inlined `s_common.excinfo` fields) on failure.
        '''
        # when invoked over telepath, hand the caller's socket to the backup
        # subprocess so it streams the archive directly to the caller instead of
        # relaying every chunk through this event loop.
        link = s_scope.get('link')
        if link is not None:
            await self.cell._streamBackupHandoff(link)
            raise s_exc.DmonSpawn(mesg='backup stream handed off to subprocess')

        # in-process fallback (no telepath link): relay via this event loop.
        async for mesg in self.cell.initBackupStream():
            yield mesg

    @adminapi()
    async def getDiagInfo(self):
        '''
        Get diagnostic information about the Cell.

        Returns:
            dict: A dictionary with a ``slabs`` list containing a dict for each open LMDB slab. Each slab
            dict includes the ``path``, map size settings, and a ``commitstats`` list of up to 1000
            ``(starttime, xactopslen, delta)`` tuples for recent commits, oldest first. Times are in
            microseconds.
        '''
        return {
            'slabs': await s_lmdbslab.Slab.getSlabStats(),
        }

    @adminapi()
    async def runGcCollect(self, *, generation=2):
        '''
        For diagnostic purposes only!

        NOTE: This API is *not* supported and can be removed at any time!
        '''
        return gc.collect(generation=generation)

    @adminapi()
    async def getGcInfo(self):
        '''
        For diagnostic purposes only!

        NOTE: This API is *not* supported and can be removed at any time!
        '''
        return {
            'stats': gc.get_stats(),
            'threshold': gc.get_threshold(),
        }

    async def editDriveItem(self, iden, versinfo, edits, udef=None, nexs=None):
        '''
        Apply several edits to the data of a drive item as one operation.

        See Cell.editDriveItem() for the edit format and the meaning of nexs.

        Notes:
            Only a global admin may name the user the edits are checked as, or record them
            as having been made by someone else. Every other caller gets both set to
            themselves, whatever they pass.
        '''
        if not self.user.isAdmin():
            udef = await self.cell.getUserDef(self.user.iden)
            versinfo = {**versinfo, 'updater': self.user.iden}

        elif udef is None:
            udef = await self.cell.getUserDef(self.user.iden)

        return await self.cell.editDriveItem(iden, versinfo, edits, udef=udef, nexs=nexs)

    @adminapi()
    async def getReloadableSystems(self):
        return self.cell.getReloadableSystems()

    @adminapi(log=True)
    async def reload(self, *, subsystem=None):
        return await self.cell.reload(subsystem=subsystem)

class Cell(s_nexus.Pusher, s_telepath.Aware):
    '''
    A Cell() implements a synapse micro-service.

    A Cell has 5 phases of startup:
        1. Universal cell data structures
        2. Service specific storage/data (pre-nexs)
        3. Nexus subsystem initialization
        4. Service specific startup (with nexus)
        5. Networking and mirror services

    '''
    cellapi = CellApi

    # Cells refuse to boot storage from a Synapse 2.x release by default (see
    # _reqStorageVersion). Cells that migrate 2.x storage in place set this False.
    reject2xStorage = True

    # Required storage version in order to boot the cell; this is specified as a PEP440 vesrion identifier.
    _reqSynStorVers = '>=3.0.0,<4.0.0'

    # Subclasses may set this to an s_mcp.CellMcp subclass to mount an MCP endpoint.
    _mcp_ctor = None

    nexsrootctor = s_nexus.NexsRoot

    confdefs = {}  # type: ignore  # This should be a JSONSchema properties list for an object.

    confbase = {
        'safemode': {
            'default': False,
            'description': 'Boot the service in safe-mode.',
            'type': 'boolean',
            'hidecmdl': True,
        },
        'cell:guid': {
            'description': 'An optional hard-coded GUID to store as the permanent GUID for the service.',
            'type': 'string',
            'hideconf': True,
        },
        'parent': {
            'description': 'A telepath URL of our upstream/parent. This overrides AHA selection.',
            'type': ['string', 'null'],
            'hidedocs': True,
            'hidecmdl': True,
        },
        'auth:passwd': {
            'description': 'Set to <passwd> (local only) to bootstrap the root user password.',
            'type': 'string',
        },
        'auth:anon': {
            'description': 'Allow anonymous telepath access by mapping to the given user name.',
            'type': 'string',
        },
        'auth:passwd:policy': {
            'description': 'Specify password policy/complexity requirements.',
            'type': 'object',
        },
        'max:users': {
            'default': 0,
            'description': 'Maximum number of users allowed on system, not including root or locked/archived users (0 is no limit).',
            'type': 'integer',
            'minimum': 0
        },
        'nexslog:en': {
            'default': False,
            'description': 'Record all changes to a stream file on disk.  Required for mirroring (on both sides).',
            'type': 'boolean',
        },
        'dmon:listen': {
            'description': 'A config-driven way to specify the telepath bind URL.',
            'type': ['string', 'null'],
        },
        'telepath:port': {
            'description': 'A config-driven way to specify the telepath listening port while inheriting the provisioned hostname and CA. Takes precedence over the port in dmon:listen.',
            'type': ['integer', 'null'],
        },
        'https:port': {
            'description': 'A config-driven way to specify the HTTPS port.',
            'type': ['integer', 'null'],
        },
        'https:headers': {
            'description': 'Headers to add to all HTTPS server responses.',
            'type': 'object',
            'hidecmdl': True,
        },
        'https:parse:proxy:remoteip': {
            'description': 'Enable the HTTPS server to parse X-Forwarded-For and X-Real-IP headers to determine requester IP addresses.',
            'type': 'boolean',
            'default': False,
        },
        'onboot:optimize': {
            'default': False,
            'description': 'Delay startup to optimize LMDB databases during boot to recover free space and increase performance. This may take a while.',
            'type': 'boolean',
        },
        'limit:disk:free': {
            'default': 5,
            'description': 'Minimum disk free space percentage before setting the cell read-only.',
            'type': ['integer', 'null'],
            'minimum': 0,
            'maximum': 100,
        },
        'health:sysctl:checks': {
            'default': True,
            'description': 'Enable sysctl parameter checks and warn if values are not optimal.',
            'type': 'boolean',
        },
        'aha:name': {
            'description': 'The name of the cell service in the aha service registry.',
            'type': 'string',
        },
        'aha:promotable': {
            'description': 'Set to false to exclude this service from automatic leader selection when the leader demotes, including during a graceful shutdown. It does not prevent an explicit promotion.',
            'type': 'boolean',
            'default': True,
        },
        'aha:network': {
            'description': 'The AHA service network.',
            'type': 'string',
        },
        'aha:servers': {
            'description': 'A list of telepath URLs for the aha service registry.',
            'type': 'array',
            'items': {
                'type': 'string',
                'pattern': '^ssl://.+$'
            },
        },
        'aha:provision': {
            'description': 'The telepath URL of the aha provisioning service.',
            'type': ['string', 'array'],
            'items': {'type': 'string'},
        },
        'aha:admin': {
            'description': 'An AHA client certificate CN to register as a local admin user.',
            'type': 'string',
        },
    }

    BACKUP_SPAWN_TIMEOUT = 60.0
    FREE_SPACE_CHECK_FREQ = 60.0

    COMMIT = s_version.commit
    VERSION = s_version.version

    celltype = None

    USER_AGENT_PROD = None
    USER_AGENT_PREFIX = 'Synapse'

    SYSCTL_VALS = {
        'vm.dirty_expire_centisecs': 20,
        'vm.dirty_writeback_centisecs': 20,
    }
    SYSCTL_CHECK_FREQ = 60.0

    LOGGED_HTTPAPI_HEADERS = ('User-Agent',)

    async def __anit__(self, dirn, conf=None, readonly=False, parent=None):

        # phase 1
        self.bootphase = s_const.BOOT_PHASE_EARLY

        if conf is None:
            conf = {}

        self.starttime = time.monotonic_ns() // 1000  # Used for uptime calc
        self.startmicros = s_common.now()              # Used to report start time
        s_telepath.Aware.__init__(self)

        self.dirn = s_common.gendir(dirn)
        self.sockdirn = s_common.gendir(dirn, 'sockets')

        self.runid = s_common.guid()

        self.auth = None
        self.readonly = readonly
        self.cellparent = parent
        self.sessions = {}
        self._mcp_sessions = {}  # MCP server session state, keyed by Mcp-Session-Id
        self._mcp_sess_reaper = None  # background task that evicts idle MCP sessions/cursors
        self.paused = False
        self.isactive = False
        # our boot-time leader/follower role. this is tracked separately from
        # isactive because getParentUrl() ( called from nexsroot.startup() )
        # needs it before setCellActive() runs, and it must survive runtime
        # promote/handoff transitions.
        self.isfollower = False
        self.activebase = None
        self.inaugural = False
        self.activecoros = {}
        self.passivecoros = {}
        self.sockaddr = None  # Default value...
        self._localsockbound = False
        self.https_listeners = []
        self.ahaclient = None
        self.certlinks = collections.defaultdict(set)  # peer certhash -> links validated by reqValidCert()
        self.aharegbump = asyncio.Event()  # wake the AHA reg loop to re-register in place
        self.leadfollow = None  # name of the leader a dynamic follower is tracking
        self._checkspace = s_coro.Event()
        self._reloadfuncs = {}  # name -> func
        self._save_optimized = False
        self._last_optimized = None

        self.nexslock = asyncio.Lock()
        self.netready = asyncio.Event()

        self.conf = self._initCellConf(conf)
        self.features = {}

        # advertise that we expose a Storm service API so a Cortex can
        # discover us via AHA and add us automatically.
        if issubclass(self.cellapi, s_stormsvc.StormSvc):
            self.features['stormservice'] = '1.0.0'

        self.safemode = self.conf.req('safemode')
        if self.safemode:
            mesg = f'Booting {self.getCellType()} in safe-mode. Some functionality may be disabled.'
            logger.warning(mesg)

        self.minfree = self.conf.get('limit:disk:free')
        if self.minfree is not None:
            self.minfree = self.minfree / 100

            disk = shutil.disk_usage(self.dirn)
            if (disk.free / disk.total) <= self.minfree:
                free = disk.free / disk.total * 100
                mesg = f'Free space on {self.dirn} below minimum threshold (currently {free:.2f}%)'
                raise s_exc.LowSpace(mesg=mesg, dirn=self.dirn)

        # a readonly cell shares another process's dirn; it must not mutate it
        if not self.readonly:
            self._delTmpFiles()

        if not self.readonly and self.conf.get('onboot:optimize'):
            await self._onBootOptimize()

        await self._initCellBoot()

        # we need to know this pretty early...
        self.ahasvcname = self._getAhaSvcName()

        svcname = self.getSvcName()
        if svcname is not None:
            s_logging.setLogInfo('service', svcname)

            # Update the processpool configuration as early as possible; before
            # we go through additional boot steps which may trigger pool workers
            # to be created.
            #
            # Note: This behavior is currently a one-time configuration that we
            # perform. Once pool workers are created, we cannot communicate
            # additional updates to them without adding a sidechannel. In unit tests,
            # it is highly likely that when reviewing the log output from processpool
            # workers, the current service information will _not_ be present.
            s_processpool._setPoolLogging(s_logging.getLogConf())

        # each cell has a guid
        path = s_common.genpath(self.dirn, 'cell.guid')

        # generate a guid file if needed
        if not os.path.isfile(path):

            self.inaugural = True

            guid = conf.get('cell:guid')
            if guid is None:
                guid = s_common.guid()

            with open(path, 'w') as fd:
                fd.write(guid)

        # read & lock our guid file
        self._cellguidfd = s_common.genfile(path)
        self.iden = self._cellguidfd.read().decode().strip()
        # a readonly cell must not take the exclusive lock the writer holds
        if not self.readonly:
            self._getCellLock()

        self.slabfileholds = 0  # count of active holds preventing nexus log cull/rotate (see holdSlabFiles)

        if self.conf.get('parent') and not self.conf.get('nexslog:en'):
            self.modCellConf({'nexslog:en': True})

        await s_nexus.Pusher.__anit__(self, self.iden, readonly=self.readonly)

        self._initCertDir()

        await self.enter_context(s_telepath.loadTeleCell(self.dirn))

        # registered before the slab so fini() ( which runs _fini_funcs in
        # registration order ) closes client links and drains in-flight
        # generator tasks ( eg AhaCell.getAhaTopo() ) before the slab closes
        # out from under them -- otherwise a still-streaming generator raises
        # IsFini mid-scan, which Daemon._onLinkMesg logs as an unhandled
        # exception.
        async def finidmon():
            dmon = getattr(self, 'dmon', None)
            if dmon is not None:
                await dmon.fini()

        self.onfini(finidmon)

        await self._initCellSlab(readonly=readonly)

        # initialize network daemons (but do not listen yet)
        # to allow registration of callbacks and shared objects
        await self._initCellHttp()
        await self._initCellDmon()

        await self.initServiceEarly()

        nexsroot = await self._ctorNexsRoot()

        self.setNexsRoot(nexsroot)

        async def fini():
            await self.nexsroot.fini()

        self.onfini(fini)

        self.apikeydb = self.slab.initdb('user:apikeys')  # apikey -> useriden
        self.usermetadb = self.slab.initdb('user:meta')  # useriden + <valu> -> dict valu
        self.rolemetadb = self.slab.initdb('role:meta')  # roleiden + <valu> -> dict valu

        self.optimizeddb = self.slab.initdb('cell:optimized')  # time -> optimization record

        if self._save_optimized:
            lkey = s_common.int64en(self._last_optimized['init']['time'])
            await self.slab.put(lkey, s_msgpack.en(self._last_optimized), db=self.optimizeddb)
            self._save_optimized = False

        else:
            last = self.slab.last(db=self.optimizeddb)
            if last is not None:
                self._last_optimized = s_msgpack.un(last[1])

        # for runtime cell configuration values
        self.slab.initdb('cell:conf')

        # revoked TLS certificates: certhash -> record
        self.slab.initdb('cell:certs:revoked')

        # durable AHA topology messages handled, in order: indx -> (name, info)
        self.slab.initdb('cell:aha:durable')

        self._sslctx_cache = s_cache.FixedCache(self._makeCachedSslCtx, size=SSLCTX_CACHE_SIZE)
        self._useragent = self.getDefaultUserAgent()

        self.cellinfo = self.slab.getSafeKeyVal('cell:info')
        self.cellvers = self.slab.getSafeKeyVal('cell:vers')
        self.cellmeta = self.slab.getSafeKeyVal('cell:meta')

        # name -> async onset(newv, oldv) hooks run inside the meta:set nexus handler
        # (before the new value is stored) so they run identically on every mirror.
        self.metahooks = {}

        if self.inaugural:
            self.cellinfo.set('nexus:version', NEXUS_VERSION)

        # initCellVers() commits the whole cell slab, so on an inaugural boot it
        # makes the cellinfo write above durable along with its own.
        await self.initCellVers('cell:storage')

        # Check the cell version didn't regress
        if (lastver := self.cellinfo.get('cell:version')) is not None:
            if s_version.parse(self.VERSION) < s_version.parse(lastver):
                mesg = f'Cell version regression ({self.getCellType()}) is not allowed! Stored version: {lastver}, current version: {self.VERSION}.'
                logger.error(mesg)
                raise s_exc.BadVersion(mesg=mesg, currver=self.VERSION, lastver=lastver)

        # Check the synapse version didn't regress
        if (lastver := self.cellinfo.get('synapse:version')) is not None:
            if s_version.parse(s_version.version) < s_version.parse(lastver):
                mesg = f'Synapse version regression ({self.getCellType()}) is not allowed! Stored version: {lastver}, current version: {s_version.version}.'
                logger.error(mesg)
                raise s_exc.BadVersion(mesg=mesg, currver=s_version.version, lastver=lastver)

        # a readonly cell must not stamp versions into the shared slab
        if not self.readonly:
            self.cellinfo.set('cell:version', self.VERSION)
            self.cellinfo.set('synapse:version', s_version.version)

        self.nexsvers = self.cellinfo.get('nexus:version', (0, 0))
        self.nexspatches = ()

        self.auth = await self._initCellAuth()

        auth_passwd = self.conf.get('auth:passwd')
        if auth_passwd is not None:
            user = await self.auth.getUserByName('root')

            if not await user.tryPasswd(auth_passwd, nexs=False, enforce_policy=False):
                await user.setPasswd(auth_passwd, nexs=False, enforce_policy=False)

        self.boss = await s_boss.Boss.anit()
        self.onfini(self.boss)

        self.dynitems = {
            'auth': self.auth,
            'cell': self
        }

        self.permdefs = None
        self.permlook = None

        # initialize web app and callback data structures
        self._health_funcs = []
        self.addHealthFunc(self._cellHealth)

        if not self.readonly and self.conf.get('health:sysctl:checks'):
            self.schedCoro(self._runSysctlLoop())

        # initialize network backend infrastructure
        await self._initAhaRegistry()

        # phase 2 - service storage
        self.bootphase = s_const.BOOT_PHASE_STORAGE
        await self.initCellStorage()
        await self.initServiceStorage()

        if not self.readonly:
            # the boot writes above (inaugural cell:info/cell:vers, and any storage
            # migration run with nexs=False) are outside a nexus transaction, so nothing
            # else would commit them.
            await s_lmdbslab.Slab.commitDirtyNow()

        # phase 3 - nexus subsystem
        await self.initNexusSubsystem()

        await self.configNexsVers()

        # phase 4 - service logic ( nexus-safe operations may run from here on )
        self.bootphase = s_const.BOOT_PHASE_RUNTIME
        await self.initServiceRuntime()

        # phase 5 - service networking
        self.bootphase = s_const.BOOT_PHASE_NETWORK
        await self.initServiceNetwork()

    def getPermDef(self, perm):
        perm = tuple(perm)
        if self.permlook is None:
            self.permlook = {pdef['perm']: pdef for pdef in self.getPermDefs()}
        return self.permlook.get(perm)

    def getPermDefault(self, perm):
        '''
        Return the registered default value for a permission, or False if it has no permdef.
        '''
        permdef = self.getPermDef(perm)
        if permdef is None:
            return False

        return permdef.get('default', False)

    def getPermDefs(self):
        if self.permdefs is None:
            self.permdefs = self._getPermDefs()
        return self.permdefs

    def _getPermDefs(self):
        return ()

    def _clearPermDefs(self):
        self.permdefs = None
        self.permlook = None

    def getDmonUser(self):
        '''
        Return the user IDEN of a telepath caller who invoked the current task.
        ( defaults to returning current root user )
        '''
        sess = s_scope.get('sess', None)
        if sess is None:
            return self.auth.rootuser.iden

        if sess.user is None: # pragma: no cover
            return self.auth.rootuser.iden

        return sess.user.iden

    async def fini(self):
        '''Fini override that ensures locking teardown order.'''

        # First we teardown our activebase if it is set. This allows those tasks to be
        # cancelled and do any cleanup that they may need to perform.
        if self._wouldfini() and self.activebase:
            await self.activebase.fini()

        # we inherit from Pusher to make the Cell a Base subclass, so we tear it down through that.
        retn = await s_nexus.Pusher.fini(self)
        if retn == 0:
            self._onFiniCellGuid()
        return retn

    async def shutdown(self, timeout=None, drain=False):
        '''
        Execute a graceful shutdown.

        When `drain` is False (the default), promoted boss tasks are
        cancelled and then awaited. When `drain` is True, promoted boss
        tasks are awaited until they complete.

        The `timeout` argument bounds the entire operation. Demote and task
        reaping share the single timeout value; no sub-phase may exceed the
        time remaining when it starts.

        Returns:
            bool: True if the shutdown was initiated, False if the timeout was
            exhausted before completion.
        '''
        extra = self.getLogExtra()
        logger.warning('Graceful shutdown initiated...', extra=extra)

        remaining = s_coro.deadline(timeout)

        # if we're the leader, lets see if we can handoff...
        if self.isactive and self.ahaclient is not None:

            try:
                peers = await self._getDemotePeers(timeout=remaining())
            except TimeoutError:
                logger.warning('...timeout reached while finding demote peers. Aborting shutdown.', extra=extra)
                return False

            if peers:
                if not await self.demote(peers=peers, timeout=remaining()): # pragma: no cover
                    logger.warning('...we are the leader and failed to demote. Aborting shutdown.', extra=extra)
                    return False

        if timeout is not None and remaining() == 0.0:
            logger.warning('...timeout reached before tasks phase. Aborting shutdown.', extra=extra)
            return False

        if not await self.boss.shutdown(timeout=remaining(), drain=drain):
            logger.warning('...tasks did not complete within timeout. Aborting shutdown.', extra=extra)
            return False

        def syncfini(futu):
            logger.warning('...all tasks exited. Shutting down.')
            s_coro.create_task(self.fini())

        asyncio.current_task().add_done_callback(syncfini)
        return True

    def _onFiniCellGuid(self):
        fcntl.lockf(self._cellguidfd, fcntl.LOCK_UN)
        self._cellguidfd.close()

    def _getCellLock(self):
        cmd = fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.lockf(self._cellguidfd, cmd)
        except BlockingIOError:
            # Raised when the a lock is unable to be obtained on cell.guid file.
            ctyp = self.getCellType()
            mesg = f'Cannot start the {ctyp}, another process is already running it.'
            raise s_exc.FatalErr(mesg=mesg) from None

    async def _onBootOptimize(self):

        bdir = s_common.genpath(self.dirn, 'backups')
        tdir = s_common.gendir(self.dirn, 'tmp')
        tdev = os.stat(tdir).st_dev

        logger.warning('Collecting LMDB files for onboot optimization.')

        lmdbs = []
        for (root, dirs, files) in os.walk(self.dirn):
            for dirname in dirs:
                filepath = os.path.join(root, dirname, 'data.mdb')
                if os.path.isfile(filepath):
                    if filepath.startswith(bdir):
                        logger.debug(f'Skipping backup file {filepath}')
                        continue
                    if os.stat(filepath).st_dev != tdev:
                        logger.warning(f'Unable to run onboot:optimize, {filepath} is not on the same volume as {tdir}')
                        return

                    lmdbs.append(os.path.join(root, dirname))

        if not lmdbs: # pragma: no cover
            return

        inittime = s_common.now()
        initsize = s_common.getDirSize(self.dirn)

        logger.warning('Beginning onboot optimization (this could take a while)...')

        size = len(lmdbs)

        try:

            for i, lmdbpath in enumerate(lmdbs):

                srcpath = os.path.join(lmdbpath, 'data.mdb')

                logger.warning(f'... {i + 1}/{size} {lmdbpath}')

                with self.getTempDir() as backpath:

                    dstpath = os.path.join(backpath, 'data.mdb')

                    async with await s_lmdbslab.LmdbBackup.anit(lmdbpath) as backup:

                        copytask = s_coro.create_task(backup.saveto(backpath))

                        while not copytask.done():

                            await asyncio.wait((copytask,), timeout=ONBOOT_OPTIMIZE_PROGRESS_SECS)

                            if copytask.done():
                                break

                            copied = os.path.getsize(dstpath) if os.path.isfile(dstpath) else 0
                            logger.warning(f'... still optimizing {lmdbpath} ({copied} bytes copied so far)')

                        await copytask

                    logger.warning(f'... finished optimizing {lmdbpath}')

                    os.rename(dstpath, srcpath)

            logger.warning('... onboot optimization complete!')

            finitime = s_common.now()
            finisize = s_common.getDirSize(self.dirn)

            optinfo = {
                'init': {
                    'time': inittime,
                    'size': initsize,
                },
                'fini': {
                    'time': finitime,
                    'size': finisize,
                },
            }

            self._last_optimized = optinfo
            self._save_optimized = True

        except Exception as e: # pragma: no cover
            logger.exception('...aborting onboot optimization and resuming boot (everything is fine).')

    def _delTmpFiles(self):

        tdir = s_common.gendir(self.dirn, 'tmp')

        names = os.listdir(tdir)
        if names:
            logger.warning(f'Removing {len(names)} temporary files/folders in: {tdir}')

            for name in names:

                path = os.path.join(tdir, name)

                if os.path.isfile(path):
                    os.unlink(path)
                    continue

                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                    continue

        names = os.listdir(self.sockdirn)
        if names:
            logger.info(f'Removing {len(names)} old sockets in: {self.sockdirn}')
            for name in names:
                path = os.path.join(self.sockdirn, name)
                try:
                    if stat.S_ISSOCK(os.stat(path).st_mode):
                        os.unlink(path)
                except OSError: # pragma: no cover
                    pass

        shutil.rmtree(self.sockdirn, ignore_errors=True)
        self.sockdirn = s_common.gendir(self.dirn, 'sockets')

    async def _execCellUpdates(self):
        # implement to apply updates to a fully initialized active cell
        # ( and do so using initCellVers )
        pass

    async def setNexsVers(self, vers):
        if self.nexsvers < vers:
            await self._push('nexs:vers:set', vers)

    @s_nexus.Pusher.onPush('nexs:vers:set')
    async def _setNexsVers(self, vers):
        if vers > self.nexsvers:
            await self._migrNexsVers(vers)
            if not self.readonly:
                self.cellinfo.set('nexus:version', vers)
            self.nexsvers = vers
            await self.configNexsVers()

    async def _migrNexsVers(self, newvers):
        pass

    async def configNexsVers(self):
        for meth, orig in self.nexspatches:
            setattr(self, meth, orig)

        if self.nexsvers == NEXUS_VERSION:
            return

        patches = []

        # Future 3.x migrations add (meth, replacement) tuples to patches here
        self.nexspatches = []
        for meth, repl in patches:  # pragma: no cover
            self.nexspatches.append((meth, getattr(self, meth)))
            setattr(self, meth, repl)

    async def setCellInfoNow(self, name, valu, locked=False):
        '''
        Set a cellinfo value outside of a nexus transaction and commit it.

        The write and the commit which makes it durable are done together here rather
        than left to each caller. A value which *is* set by a nexus handler must use
        cellinfo.set() instead, since _eat commits it and syncCellSlab() must not run
        inside a handler.

        Args:
            name (str): The cellinfo name to set.
            valu: The value to set.
            locked (bool): Set by a caller which already holds nexslock.
        '''
        self.cellinfo.set(name, valu)
        await self.syncCellSlab(locked=locked)

    async def initCellVers(self, name, updates=()):
        '''
        Initialize a named storage version for this cell, running any updates needed
        to bring an existing cell up to it.

        This is the only supported way to stamp a storage version. Do not call
        cellvers.set() directly: a cell's slabs are committed by NexsRoot._eat, so a
        bare set() outside a nexus transaction is not durable until some later,
        unrelated event happens to commit the slab. This pairs the writes with the
        commit.

        The version *is* the number of updates, so it needs no constant and no
        argument: a cell with no updates yet is version 0, and appending the first
        update makes it version 1. A version and its updates can therefore never
        disagree.

        An inaugural cell is stamped with the current version directly, since a store
        which was just created has nothing to update. Otherwise the updates it has not
        run yet are run in order.

        The cell is then required to be at the current version, so a caller may treat
        a return as proof of it. Only a cell from a newer release can fail that, since
        the updates it is missing are by definition the ones which were appended after
        it was written -- so it raises BadStorageVersion rather than running on against
        a store it does not understand.

        Args:
            name (str): The version name (e.g. 'cortex:storage').
            updates: An ordered sequence of update callbacks. The first brings a
                     version 0 cell to version 1, the second 1 to 2, and so on.
                     Append to it, never insert or reorder.

        Raises:
            BadStorageVersion: The cell is at a version newer than this release has
                               updates for.

        Notes:
            Storage init runs before the nexus is serving, so this is never a nexus
            event -- every cell runs it locally, mirrors included. The cell:vers:set
            handler remains registered so that a log written before this was the case
            still replays.

            The slab is committed once, after the last update, so a callback must be
            safe to re-run if the cell dies part way through a multi-step update.
        '''
        vers = len(updates)

        if self.inaugural:
            await self._setCellVers(name, vers)
            await self.syncCellSlab()
            return

        curv = self.cellvers.get(name, 0)

        bumped = False
        for updvers, callback in enumerate(updates[curv:], start=curv + 1):

            await callback()

            await self._setCellVers(name, updvers)

            curv = updvers
            bumped = True

        if bumped:
            await self.syncCellSlab()

        if curv != vers:
            mesg = f'Got {name} version {curv}.  Expected {vers}.  Accidental downgrade?'
            raise s_exc.BadStorageVersion(mesg=mesg, name=name, vers=curv)

    @s_nexus.Pusher.onPush('cell:vers:set', reader=False)
    async def _setCellVers(self, name, vers):
        self.cellvers.set(name, vers)

    async def _addRevokedCert(self, info):
        '''
        Store a revoked certificate record. Returns False if the certhash is already revoked.
        '''
        certhash = info['certhash']
        if self.isCertRevoked(certhash):
            return False

        await self.slab.put(certhash.encode(), s_msgpack.en(info), db='cell:certs:revoked')
        return True

    def isCertRevoked(self, certhash):
        '''
        Return True if the certificate SHA256 hash has been revoked.
        '''
        return self.slab.has(certhash.encode(), db='cell:certs:revoked')

    async def reqValidCert(self, certhash, certinfo=None, link=None):
        '''
        Validate a TLS peer certificate presented on a link made to or from the service.

        Args:
            certhash (str): The lowercase hex SHA256 of the certificate DER bytes.
            certinfo (dict): The peer certificate info from ssl getpeercert(), if available.
            link (s_link.Link): The link presenting the certificate. An accepted link is closed if the
                                certificate is revoked later.

        Raises:
            s_exc.LinkBadCert: If the certificate must be refused.
        '''
        if self.isCertRevoked(certhash):
            mesg = f'Certificate has been revoked certhash={certhash}.'
            raise s_exc.LinkBadCert(mesg=mesg, certhash=certhash)

        if link is not None:
            self._addCertLink(certhash, link)

    def _addCertLink(self, certhash, link):

        self.certlinks[certhash].add(link)

        def fini():
            links = self.certlinks.get(certhash)
            if links is None:
                return

            links.discard(link)
            if not links:
                self.certlinks.pop(certhash, None)

        link.onfini(fini)

    def getRevokedCert(self, certhash):
        '''
        Return the revoked certificate record for a certificate SHA256 hash or None.
        '''
        byts = self.slab.get(certhash.encode(), db='cell:certs:revoked')
        if byts is None:
            return None

        return s_msgpack.un(byts)

    async def getRevokedCerts(self):
        '''
        Yield the revoked certificate records.
        '''
        for _, byts in self.slab.scanByFull(db='cell:certs:revoked'):
            yield s_msgpack.un(byts)
            await asyncio.sleep(0)

    def _getAhaDuraHash(self):
        '''
        Return the durahash of the last durable AHA topology message handled or None.
        '''
        last = self.slab.last(db='cell:aha:durable')
        if last is None:
            return None

        return s_msgpack.un(last[1])[1]['durahash']

    async def _addAhaDurable(self, mesg):
        indx = 0

        lkey = self.slab.lastkey(db='cell:aha:durable')
        if lkey is not None:
            indx = s_common.int64un(lkey) + 1

        await self.slab.put(s_common.int64en(indx), s_msgpack.en(mesg), db='cell:aha:durable')

    async def _popAhaDurable(self):
        # drop the last durable AHA topology message handled because AHA does
        # not have it. its effects ( e.g. a revocation ) remain applied.
        last = self.slab.last(db='cell:aha:durable')
        if last is None:
            return None

        self.slab.pop(last[0], db='cell:aha:durable')

        name, info = s_msgpack.un(last[1])
        durahash = info['durahash']
        logger.warning(f'Dropped durable AHA topology message {name} [{durahash}] which AHA does not have.',
                       extra=self.getLogExtra(durahash=durahash))

        return self._getAhaDuraHash()

    def getMeta(self, name, defv=None):
        '''
        Get a value from the cell metadata store.
        '''
        return self.cellmeta.get(name, defv)

    async def setMeta(self, name, valu):
        '''
        Set a value in the cell metadata store (nexus replicated). If the stored
        value already equals valu this is a no-op: no nexus event and no hook.
        '''
        if self.cellmeta.get(name) == valu:
            return valu

        return await self._push('meta:set', name, valu)

    @s_nexus.Pusher.onPush('meta:set', reader=False)
    async def _setMeta(self, name, valu):
        hook = self.metahooks.get(name)
        if hook is not None:
            try:
                await hook(valu, self.cellmeta.get(name))
            except Exception:
                logger.exception(f'error running meta:set hook for {name}')

        self.cellmeta.set(name, valu)
        return valu

    def checkFreeSpace(self):
        self._checkspace.set()

    async def _runFreeSpaceLoop(self):

        while not self.isfini:

            nexsroot = self.getCellNexsRoot()

            self._checkspace.clear()

            disk = shutil.disk_usage(self.dirn)

            if (disk.free / disk.total) <= self.minfree:

                await nexsroot.addWriteHold(diskspace)

                mesg = f'Free space on {self.dirn} below minimum threshold (currently ' \
                       f'{disk.free / disk.total * 100:.2f}%), setting Cell to read-only.'
                logger.error(mesg)

            elif nexsroot.readonly and await nexsroot.delWriteHold(diskspace):

                mesg = f'Free space on {self.dirn} above minimum threshold (currently ' \
                       f'{disk.free / disk.total * 100:.2f}%), removing free space write hold.'
                logger.error(mesg)

            await self._checkspace.timewait(timeout=self.FREE_SPACE_CHECK_FREQ)

    async def _runSysctlLoop(self):
        while not self.isfini:
            fixvals = []
            sysctls = s_thisplat.getSysctls()

            for name, valu in self.SYSCTL_VALS.items():
                if (sysval := sysctls.get(name)) != valu:
                    fixvals.append({'name': name, 'expected': valu, 'actual': sysval})

            if not fixvals:
                # All sysctl parameters have been set to recommended values, no
                # need to keep checking.
                break

            fixnames = [k['name'] for k in fixvals]
            mesg = f'Sysctl values different than expected: {", ".join(fixnames)}. '
            mesg += f'See {s_const.VERTEX_HUB_URL}/docs/synapse/latest/devopsguide.md#performance-tuning '
            mesg += 'for information about these sysctl parameters.'

            extra = self.getLogExtra(sysctls=fixvals)
            logger.warning(mesg, extra=extra)

            await self.waitfini(self.SYSCTL_CHECK_FREQ)

    async def _initAhaRegistry(self):

        ahaurls = self.conf.get('aha:servers')
        if ahaurls is not None:

            await s_telepath.addAhaUrl(ahaurls)
            if self.ahaclient is not None:
                await self.ahaclient.fini()

            async def onlink(proxy):
                newurls = await proxy.getAhaUrls()
                oldurls = self.conf.get('aha:servers')
                if newurls and tuple(newurls) != tuple(oldurls):  # pragma: no cover
                    self.modCellConf({'aha:servers': newurls})
                    self.ahaclient.setBootUrls(newurls)

            durahash = self._getAhaDuraHash()
            self.ahaclient = await s_telepath.AhaClient.anit(ahaurls, onlink=onlink, durahash=durahash,
                                                             reqvalidcert=self.reqValidCert,
                                                             ondurable=self._onAhaTopoDurable,
                                                             popdurable=self._popAhaDurable)
            self.onfini(self.ahaclient)

            # follow leadership changes so a dynamic follower re-syncs from the
            # new leader of our service type.
            self.ahaclient.on('svc:lead', self._onAhaLeadTerm)
            self.ahaclient.on('aha:servers', self._onAhaServers)

            async def fini():
                await s_telepath.delAhaUrl(ahaurls)

            self.ahaclient.onfini(fini)

        ahaadmin = self.conf.get('aha:admin')
        if ahaadmin is not None:
            await self._addAdminUser(ahaadmin)

    def _getDmonListen(self):

        lisn = self.conf.get('dmon:listen', s_common.novalu)
        if lisn is s_common.novalu:
            lisn = None
            ahaname = self.conf.get('aha:name')
            ahanetw = self.conf.get('aha:network')
            if ahaname is not None and ahanetw is not None:
                hostname = f'{ahaname}.{ahanetw}'
                lisn = f'ssl://0.0.0.0:0?hostname={hostname}&ca={ahanetw}'

        # telepath:port overrides the port on the listen URL, retaining the rest.
        port = self.conf.get('telepath:port')
        if port is not None and lisn is not None:
            lisn = s_telepath.modurl(lisn, port=port)

        return lisn

    async def _addAdminUser(self, username):
        # add the user in a pre-nexus compatible way
        user = await self.auth.getUserByName(username)

        if user is None:
            iden = s_common.guid(username)
            await self.auth._addUser(iden, username)
            user = await self.auth.getUserByName(username)

        if not user.isAdmin():
            await user.setAdmin(True, logged=False)

        if user.isLocked():
            await user.setLocked(False, logged=False)

    async def initServiceEarly(self):
        self._reqStorageVersion()

    def _reqStorageVersion(self):
        if not self.reject2xStorage:
            return

        # The base Cell overwrites synapse:version with the running version before
        # initServiceStorage runs, so the stored (previous boot) value must be inspected
        # here, in initServiceEarly, before it is updated.
        lastvers = self.slab.getSafeKeyVal('cell:info').get('synapse:version')
        if lastvers is not None and s_version.matches(lastvers, self._reqSynStorVers) is False:
            mesg = f'The {self.getCellType()} storage directory is from a Synapse {s_version.parse(lastvers)} release and is not compatible with the allowed versions: {self._reqSynStorVers}'
            raise s_exc.BadStorageVersion(mesg=mesg, valu=lastvers, reqver=self._reqSynStorVers)

    async def initCellStorage(self):
        path = s_common.gendir(self.dirn, 'slabs', 'drive.lmdb')

        self.drive_slab = await self._initSlabFile(path, readonly=self.readonly)
        self.drive = await s_drive.Drive.anit(self.drive_slab, s_drive.CELLDRIVE)

        self.onfini(self.drive.fini)

    async def addDriveItem(self, info, path=None, reldir=s_drive.rootdir):

        iden = info.get('iden')
        if iden is None:
            info['iden'] = s_common.guid()

        info.setdefault('created', s_common.now())
        info.setdefault('creator', self.auth.rootuser.iden)

        return await self._push('drive:add', info, path=path, reldir=reldir)

    @s_nexus.Pusher.onPush('drive:add', reader=False)
    async def _addDriveItem(self, info, path=None, reldir=s_drive.rootdir):

        # replay safety...
        iden = info.get('iden')
        if await self.drive.hasItemInfo(iden): # pragma: no cover
            return await self.drive.getItemPath(iden)

        return await self.drive.addItemInfo(info, path=path, reldir=reldir)

    async def getDriveInfo(self, iden, typename=None):
        return await self.drive.getItemInfo(iden, typename=typename)

    async def reqDriveInfo(self, iden, typename=None):
        return await self.drive.reqItemInfo(iden, typename=typename)

    async def getDrivePath(self, path, reldir=s_drive.rootdir):
        '''
        Return a list of drive info elements for each step in path.

        This may be used as a sort of "open" which returns all the
        path info entries. You may then operate directly on drive iden
        entries and/or check easyperm entries on them before you do...
        '''
        return await self.drive.getPathInfo(path, reldir=reldir)

    async def addDrivePath(self, path, perm=None, reldir=s_drive.rootdir):
        '''
        Create the given path using the specified permissions.

        The specified permissions are only used when creating new directories.

        NOTE: We must do this outside the Drive class to allow us to generate
              iden and tick but remain nexus compatible.
        '''
        tick = s_common.now()
        user = self.auth.rootuser.iden
        path = await self.drive.getPathNorm(path)

        if perm is None:
            perm = {'users': {}, 'roles': {}}

        for name in path:

            info = await self.drive.getStepInfo(reldir, name)

            if info is not None:
                reldir = info.get('iden')
                continue

            info = {
                'name': name,
                'permissions': perm,
                'iden': s_common.guid(),
                'created': tick,
                'creator': user,
            }
            pathinfo = await self.addDriveItem(info, reldir=reldir)
            reldir = pathinfo[-1].get('iden')

        return await self.drive.getItemPath(reldir)

    async def getDriveData(self, iden, vers=None):
        '''
        Return the data associated with the drive item by iden.
        If vers is specified, return that specific version.
        '''
        return await self.drive.getItemData(iden, vers=vers)

    async def getDriveDataVersions(self, iden):
        async for item in self.drive.getItemDataVersions(iden):
            yield item

    @s_nexus.Pusher.onPushAuto('drive:del', reader=False)
    async def delDriveInfo(self, iden):
        if await self.drive.getItemInfo(iden) is not None:
            await self.drive.delItemInfo(iden)

    @s_nexus.Pusher.onPushAuto('drive:set:perm', reader=False)
    async def setDriveInfoPerm(self, iden, perm):
        return await self.drive.setItemPerm(iden, perm)

    async def _reqDriveItemData(self, iden):
        data = await self.getDriveData(iden)
        if data is None:
            mesg = f'No drive item with ID {iden}.'
            raise s_exc.NoSuchIden(mesg=mesg)

        # msgpack decodes an array as a tuple, so the item is copied with lists
        # to make every array within it mutable in place
        return s_msgpack.deepcopy(data[1], use_list=True)

    async def editDriveItem(self, iden, versinfo, edits, udef=None, nexs=None):
        '''
        Apply several edits to the data of a drive item as one operation.

        Every edit is applied before the item is stored, so the data and its version info
        are written by one putmulti and either all of the edits land or none of them do.

        Args:
            iden (str): The drive item iden.
            versinfo (dict): The version info to store the result under.
            edits (list): A list of (type, path, info) tuples.
            udef (dict): A user definition to check edit permission with.
            nexs (int): The nexus offset the edits were computed against.

        Notes:
            The edit types are:

            * `DRIVE_EDIT_SET` -- set the value at path to `info.valu`
            * `DRIVE_EDIT_DEL` -- remove the value at path, which is not an error when
              the value itself is absent, but is one when a step along the way to it is
            * `DRIVE_EDIT_INS` -- insert `info.valu` into the list at path, where the
              last element of path is the index and `-1` appends
            * `DRIVE_EDIT_MOV` -- move the value at path to `info.path`

            When nexs is given it is compared to the nexs of the stored data, so edits
            computed against a version of the item which has since been written by someone
            else are refused rather than applied over the top of theirs.

            The version info and the data which are returned are always the ones which are
            current, whether or not the edits were applied, so a caller whose nexs did not
            match can rebase its edits onto them and try again without a second read which
            could race another writer. The version info carries the nexs to pass as the
            nexs of the next edit.

        Returns:
            (bool, dict, dict): Whether the edits were applied, the current version info,
            and the current data.
        '''
        info = await self.drive.reqItemInfo(iden)

        if udef is not None and not self._hasEasyPermUdef(info, udef, PERM_EDIT):
            mesg = f'User ({udef.get("iden")}) requires edit permission on drive item {iden}.'
            raise s_exc.AuthDeny(mesg=mesg, iden=iden)

        # the edits are applied to a copy first, so that a malformed edit is refused before
        # any of it reaches the nexus log
        self.drive._editData(await self._reqDriveItemData(iden), edits)

        return await self._push('drive:data:edits', iden, versinfo, edits, nexs)

    @s_nexus.Pusher.onPush('drive:data:edits', passitem=True, reader=False)
    async def _editDriveItem(self, iden, versinfo, edits, nexs, nexsitem):

        # the offset this event is applied at is what the drive compares against the
        # stored one to tell an edit apart from a replay of it
        versinfo['nexs'] = nexsitem[0]

        return await self.drive.editItemData(iden, versinfo, edits, nexs=nexs)

    def _hasEasyPermUdef(self, item, udef, level):
        '''
        The easyperm check against a user definition rather than a heavy User.

        _hasEasyPerm() takes a User, which a caller working from a remote cell's auth does
        not have.
        '''
        useriden = udef.get('iden')
        if useriden is None:
            return False

        if level > PERM_ADMIN or level < PERM_DENY:
            raise s_exc.BadArg(mesg=f'Invalid permission level: {level} (must be <= 3 and >= 0)')

        if udef.get('admin'):
            return True

        # a grant which is present but insufficient falls through to the roles and then the
        # default, the same way _hasEasyPerm() does, so that only an explicit deny stops the
        # check early
        userlevel = item['permissions']['users'].get(useriden)
        if userlevel is not None:
            if userlevel == PERM_DENY:
                return False

            if userlevel >= level:
                return True

        roleperms = item['permissions']['roles']
        for role in udef.get('roles', ()):

            rolelevel = roleperms.get(role['iden'])
            if rolelevel is None:
                continue

            if rolelevel == PERM_DENY:
                return False

            if rolelevel >= level:
                return True

        return level <= item['permissions'].get('default', PERM_READ)

    @s_nexus.Pusher.onPushAuto('drive:set:path', reader=False)
    async def setDriveInfoPath(self, iden, path):

        path = await self.drive.getPathNorm(path)
        pathinfo = await self.drive.getItemPath(iden)
        if [str(p) for p in path] == [p.get('name', '') for p in pathinfo]:
            return pathinfo

        return await self.drive.setItemPath(iden, path)

    @s_nexus.Pusher.onPushAuto('drive:data:set', passitem=True, reader=False)
    async def setDriveData(self, iden, versinfo, data, nexsitem):
        versinfo['nexs'] = nexsitem[0]
        return await self.drive.setItemData(iden, versinfo, data)

    async def delDriveData(self, iden, vers=None):
        if vers is None:
            info = await self.drive.reqItemInfo(iden)
            vers = info.get('version')
        return await self._push('drive:data:del', iden, vers)

    @s_nexus.Pusher.onPush('drive:data:del', reader=False)
    async def _delDriveData(self, iden, vers):
        return await self.drive.delItemData(iden, vers)

    async def getDriveKids(self, iden):
        async for info in self.drive.getItemKids(iden):
            yield info

    async def initServiceStorage(self):
        pass

    async def initNexusSubsystem(self):
        if self.cellparent is None:
            # a readonly cell shares the writer's storage: it must not replay the
            # nexus log (the writer already applied it), must not become active,
            # and must not run write-side background loops.
            if not self.readonly:
                await self.nexsroot.recover()

            # a readonly cell never boots active; otherwise consult the boot-time
            # leadership determination (explicit parent / AHA leadership term).
            active = not self.readonly and await self._getBootActive()

            await self.nexsroot.startup()
            await self.setCellActive(active)

            # the nexus phase begins once the boot role is applied. setCellActive()
            # is a no-op when booting passive, so start any earlier passive coros.
            self.bootphase = s_const.BOOT_PHASE_NEXUS
            if not active:
                self._fireCellCoros(self.passivecoros)

            if not self.readonly and self.minfree is not None:
                self.schedCoro(self._runFreeSpaceLoop())

    async def _getBootActive(self):
        '''
        Determine if we should boot as the active leader or as a follower.

        An explicit parent always makes us a follower. When running under AHA
        we register with the leadership term for our service type to decide.
        '''
        # an explicit parent means we are always a follower.
        if self.conf.get('parent') is not None:
            self.isfollower = True
            return False

        # if we are not running under AHA, we are a standalone leader.
        if self.ahaclient is None or self.ahasvcname is None:
            return True

        # consult the AHA leadership term for our service type to determine
        # whether we should take leadership or follow the current leader.
        proxy = await self.getAhaProxy()
        if proxy is None:
            ahaurls = [s_urlhelp.sanitizeUrl(u) for u in self.conf.get('aha:servers', ())]
            mesg = f'Unable to reach AHA to register the leadership term during boot. Configured AHA URLs: {ahaurls}'
            raise s_exc.NotReady(mesg=mesg, aha=ahaurls)

        # our last acknowledged term is persisted whole so we can hand it back as
        # the anchor for the schism check.
        lastterm = self.cellinfo.get('aha:lead:term')

        nexsoffs = await self.getNexsIndx()

        try:
            term = await proxy.regLeadTerm(self.getCellType(), self.ahasvcname, nexsoffs, term=lastterm)
        except s_exc.LeaderSchism:  # pragma: no cover
            logger.error('LEADERSHIP SCHISM: this service has diverged from the current leader '
                         'and must be restored from a backup before it can start.')
            raise

        await self.setCellInfoNow('aha:lead:term', term)

        active = term.get('name') == self.ahasvcname
        self.isfollower = not active
        return active

    def getParentUrl(self):
        '''
        Return the telepath URL of the upstream leader to follow, or None if
        we are the leader.
        '''
        # only a follower has an upstream to sync from. this is gated on the
        # role ( not the parent config ) so that a promoted leader stops
        # following without mutating the user-set parent at runtime.
        if not self.isfollower:
            return None

        # an explicit parent overrides the leader determined by AHA.
        parent = self.conf.get('parent')
        if parent is not None:
            return parent

        # otherwise sync from the current leader for our service type
        # ( resolved dynamically via the leadership term ).
        if self.ahasvcname is not None:
            return f'aha://{self.getCellType()}...'

        return None

    async def _onAhaLeadTerm(self, mesg):
        # AHA recorded a new leader for some service type. if it is our type and
        # we are a dynamic follower ( following via AHA rather than a pinned
        # parent ), re-follow the new leader by restarting the nexus so it
        # resolves and consumes nexus edits from the new leader.
        if mesg[1].get('type') != self.getCellType():
            return

        if not self.isfollower:
            return

        if self.conf.get('parent') is not None:
            return

        # term is always present on the message; guard defensively in case the
        # message shape changes in the future.
        if (term := mesg[1].get('term')) is None:  # pragma: no cover
            term = {}

        leadname = term.get('name', '<unknown>')

        # only re-follow when the leader actually changed. a same-leader event
        # ( e.g. the current leader restarting ) is handled by the mirror's
        # normal reconnect; a redundant restart here would race that reconnect.
        if leadname == self.leadfollow:
            return

        self.leadfollow = leadname

        logger.info(f'Leadership changed. Following the new leader: {leadname}.', extra=self.getLogExtra())

        async def follow():
            # hold the nexus lock across the restart so a concurrent proposal
            # ( which also takes the lock ) cannot observe the nexus mid-teardown
            # and fail with IsFini.
            async with self.nexslock:
                await self.nexsroot.startup()

        self.schedCoro(follow())

    async def _onAhaTopoDurable(self, mesg):
        # raising here makes the AHA client re-deliver the message after the
        # last stored durahash, which only advances once the message is handled.
        name, info = mesg
        if name == 'cert:revoke':
            # store the record as-is so it is identical to the one on AHA
            await self._addRevokedCert(info['info'])
            await self._finiRevokedLinks(info['info']['certhash'])

        await self._addAhaDurable(mesg)

    async def _finiRevokedLinks(self, certhash):
        # incoming and outgoing links whose peer cert was accepted by reqValidCert()
        for link in list(self.certlinks.pop(certhash, ())):
            logger.warning(f'Closing a Telepath link using revoked certificate [{certhash}].',
                           extra=self.getLogExtra(certhash=certhash))
            await link.fini()

    async def _onAhaServers(self, mesg):
        # AHA pushed a refreshed set of servers ( e.g. a new clone joined ).
        # persist it to the aha:servers conf so a later restart boots against
        # the current set of AHA servers. the AhaClient updates its live boot
        # urls itself via setBootUrls().
        newurls = mesg[1].get('urls')
        if not newurls:
            return

        oldurls = self.conf.get('aha:servers')
        if oldurls is not None and tuple(newurls) == tuple(oldurls):
            return

        self.modCellConf({'aha:servers': tuple(newurls)})

    async def _bindLocalSock(self):

        # a readonly cell shares the writer's dirn and must NOT listen on the
        # shared {dirn}/sock - that belongs to the writer.
        if self.readonly:
            return

        # split out from _bindDmonListen so downstream code can bind the local
        # socket BEFORE binding the external listeners, without a flurry of client
        # connect-retry warnings.
        if self._localsockbound:
            return

        # start a unix local socket daemon listener
        sockpath = os.path.join(self.dirn, 'sock')
        sockurl = f'unix://{sockpath}'

        try:
            await self.dmon.listen(sockurl)
            self._localsockbound = True
        except OSError as e:
            logger.error(f'Failed to listen on unix socket at: [{sockpath}][{e}]')
            logger.error('LOCAL UNIX SOCKET WILL BE UNAVAILABLE')
        except Exception:  # pragma: no cover
            logging.exception('Unknown dmon listen error.')

    async def _bindDmonListen(self):

        if self.readonly:
            return

        # functionalized so downstream code can bind early.
        if self.sockaddr is not None:
            return

        await self._bindLocalSock()

        turl = self._getDmonListen()
        if turl is not None:
            logger.info(f'dmon listening: {turl}')
            self.sockaddr = await self.dmon.listen(turl)

    async def initServiceNetwork(self):

        await self._bindDmonListen()

        await self._initAhaService()

        self.netready.set()

        port = self.conf.get('https:port')
        if port is not None:
            await self.addHttpsPort(port)
            logger.info(f'https listening: {port}')

    async def getAhaInfo(self):

        # If we have not setup our dmon listener yet, do not generate ahainfo
        if self.sockaddr is None:
            return None

        turl = self._getDmonListen()

        # Dynamically generate the aha info based on config and runtime data.
        urlinfo = s_telepath.chopurl(turl)

        urlinfo.pop('host', None)
        if isinstance(self.sockaddr, tuple):
            urlinfo['port'] = self.sockaddr[1]

        celliden = self.getCellIden()
        runiden = await self.getCellRunId()

        # If we are active, then we are ready by definition.
        # If we are not active, then we have to check the nexsroot
        # and see if the nexsroot is marked as ready or not. This
        # status is set on mirrors when they have entered into the
        # real-time change window.
        if self.isactive:
            ready = True
        else:
            ready = await self.nexsroot.isNexsReady()

        ahainfo = {
            'run': runiden,
            'iden': celliden,
            'urlinfo': urlinfo,
            'ready': ready,
            'type': self.getCellType(),
            'features': self.features,
            'promotable': self.conf.get('aha:promotable'),
        }

        return ahainfo

    def _getAhaSvcName(self):
        '''
        Return the AHA service identifier used for the `ahasvcname`
        attribute. Returns None when the cell is not configured as
        an AHA service.
        '''
        ahaname = self.conf.get('aha:name')
        ahanetw = self.conf.get('aha:network')
        if ahaname is not None and ahanetw is not None:
            return f'{ahaname}.{ahanetw}'

        return None

    def getSvcName(self):
        '''
        Return the name used as the `service` key for log entries.
        Defaults to the AHA service identifier. Returns None when
        no name is available.
        '''
        return self._getAhaSvcName()

    async def _initAhaService(self):

        if self.ahaclient is None:
            return

        ahaname = self.conf.get('aha:name')
        if ahaname is None:
            return

        ahanetw = self.conf.get('aha:network')
        if ahanetw is None:
            return

        ahainfo = await self.getAhaInfo()
        if ahainfo is None:
            return

        self.ahasvcname = f'{ahaname}.{ahanetw}'

        async def _runAhaRegLoop():

            lastproxy = None
            lastinfo = None

            while not self.isfini:

                # clear before registering so a bump that races the
                # registration is retained and wakes the next wait.
                self.aharegbump.clear()

                try:
                    proxy = await self.ahaclient.proxy()

                    info = await self.getAhaInfo()

                    # re-register on a new connection or when our service info
                    # changed; skip a redundant re-register ( e.g. a bump with
                    # no state change ) so we do not emit a duplicate svc:add.
                    if proxy is not lastproxy or info != lastinfo:
                        await proxy.addAhaSvc(f'{ahaname}...', info)
                        lastinfo = info

                    # followers track the current leadership term so a later
                    # reboot does not falsely detect a schism after leadership
                    # has legitimately changed while we were following.
                    if not self.isactive:
                        term = await proxy.getLeadTerm(self.getCellType())
                        if term is not None:
                            await self.setCellInfoNow('aha:lead:term', term)
                            self.leadfollow = term.get('name')

                except Exception as e:
                    if self.isfini:  # pragma: no cover
                        return

                    logger.exception(f'Error registering service {self.ahasvcname} with AHA: {e}')
                    await self.waitfini(1)
                    continue  # pragma: no cover

                # a new proxy drops us back here on disconnect: its fini handler
                # sets the same bump event so we only ever wait on one thing.
                if proxy is not lastproxy:
                    proxy.onfini(self.aharegbump.set)
                    lastproxy = proxy

                # wake to re-register when explicitly bumped ( e.g. after an
                # active/passive transition, over the existing connection ) or
                # when the proxy drops and we must reconnect.
                await self.aharegbump.wait()

        self.schedCoro(_runAhaRegLoop())

    async def initServiceRuntime(self):
        pass

    async def _ctorNexsRoot(self):
        '''
        Initialize a NexsRoot to use for the cell.
        '''
        if self.cellparent:
            return self.cellparent.nexsroot

        return await self.nexsrootctor.anit(self)

    async def getNexsIndx(self):
        return await self.nexsroot.index()

    @contextlib.asynccontextmanager
    async def holdSlabFiles(self):
        '''
        Hold the cell's slab files stable while they are being read (e.g. during a
        live backup), preventing nexus log cull/rotate for the duration.

        Reentrant: holds are counted, so nested or concurrent holds are all honored
        and the hold is released only when the last holder exits.
        '''
        self.slabfileholds += 1
        try:
            yield
        finally:
            self.slabfileholds -= 1

    async def getNexsOffs(self):
        '''
        Returns the last committed offset.
        '''
        return await self.getNexsIndx() - 1

    async def cullNexsLog(self, offs):
        if self.slabfileholds:
            raise s_exc.SlabInUse(mesg='Cannot cull Nexus log while slab files are held (backup in progress)')
        return await self._push('nexslog:cull', offs)

    @s_nexus.Pusher.onPush('nexslog:cull', reader=False)
    async def _cullNexsLog(self, offs):
        return await self.nexsroot.cull(offs)

    async def rotateNexsLog(self):
        if self.slabfileholds:
            raise s_exc.SlabInUse(mesg='Cannot rotate Nexus log while slab files are held (backup in progress)')
        return await self._push('nexslog:rotate')

    @s_nexus.Pusher.onPush('nexslog:rotate', passitem=True)
    async def _rotateNexsLog(self, nexsitem=None):
        if self.readonly:
            # a readonly cell follows the leader's rotation without rotating itself
            # (the leader owns the files): adopt the new tail slab the leader created,
            # which starts at the offset after this rotate event.
            await self.nexsroot.nexslog.setTailSlab(nexsitem[0] + 1)
            return

        return await self.nexsroot.rotate()

    async def waitNexsOffs(self, offs, timeout=None):
        return await self.nexsroot.waitOffs(offs, timeout=timeout)

    async def trimNexsLog(self, consumers=None, timeout=30):

        if not self.conf.get('nexslog:en'):
            mesg = 'trimNexsLog requires nexslog:en=True'
            raise s_exc.BadConfValu(mesg=mesg)

        async with await s_base.Base.anit() as base:

            if consumers is not None:
                cons_opened = []
                for turl in consumers:
                    prox = await s_telepath.openurl(turl, reqvalidcert=self.reqValidCert)
                    base.onfini(prox.fini)
                    cons_opened.append((s_urlhelp.sanitizeUrl(turl), prox))

            offs = await self.rotateNexsLog()
            cullat = offs - 1

            # wait for all consumers to catch up and raise otherwise
            if consumers is not None:

                async def waitFor(turl_sani, prox_):
                    logger.debug('trimNexsLog waiting for consumer %s to write offset %d', turl_sani, cullat)
                    if not await prox_.waitNexsOffs(cullat, timeout=timeout):
                        mesg_ = 'trimNexsLog timed out waiting for consumer to write rotation offset'
                        raise s_exc.SynErr(mesg=mesg_, offs=cullat, timeout=timeout, url=turl_sani)
                    logger.info('trimNexsLog consumer %s successfully wrote offset', turl_sani)

                await asyncio.gather(*[waitFor(*cons) for cons in cons_opened])

            await self._waitNexsTrimReady(cullat, timeout)

            if not await self.cullNexsLog(cullat):
                mesg = 'trimNexsLog did not execute cull at the rotated offset'
                raise s_exc.SynErr(mesg=mesg, offs=cullat)

            return cullat

    async def _waitNexsTrimReady(self, cullat, timeout):
        pass

    def getMyUrl(self, user='root'):
        host = self.conf.req('aha:name')
        network = self.conf.req('aha:network')
        return f'aha://{host}.{network}'

    async def _takeLeadTerm(self):
        # record a new leadership term for our service type via AHA so the
        # previous leader is retired ( enforces forced promotion retirement ).
        if self.ahaclient is None or self.ahasvcname is None:
            return

        proxy = await self.getAhaProxy()
        if proxy is None:  # pragma: no cover
            return

        nexsoffs = await self.getNexsIndx()
        term = await proxy.setLeadTerm(self.getCellType(), self.ahasvcname, nexsoffs)
        await self.setCellInfoNow('aha:lead:term', term)

    async def _saveLeadTerm(self):
        # a follower records the current leadership term so that a later reboot
        # does not falsely detect a schism after leadership has legitimately
        # changed while we were following. Called from handoff() with nexslock held.
        if self.ahaclient is None or self.ahasvcname is None:
            return

        proxy = await self.getAhaProxy()
        if proxy is None:  # pragma: no cover
            return

        term = await proxy.getLeadTerm(self.getCellType())
        if term is not None:
            await self.setCellInfoNow('aha:lead:term', term, locked=True)

    async def promote(self, force=False):
        '''
        Transform this cell from a passive follower to
        an active cell that writes changes locally.

        Args:
            force (bool): If False (the default), coordinate a graceful
                leadership handoff with the current leader. If True,
                promote unilaterally without contacting the current leader.
                A forced promotion does NOT stop the old leader from also
                believing it is still the leader ( split-brain ): if the old
                leader is still alive and reachable, it will very likely
                detect a leadership schism and require a restore from
                backup to rejoin. Only use force=True when the old leader
                is confirmed unreachable/offline.
        '''
        # an explicit parent pins us as a follower of that upstream, so we
        # refuse promotion rather than override the operator's configuration.
        if self.conf.get('parent') is not None:
            mesg = 'promote() is not supported for a service with an explicit parent configured'
            raise s_exc.BadState(mesg=mesg)

        # isfollower is the authoritative role flag; only a follower may promote.
        if not self.isfollower:
            mesg = 'promote() called on a service which is not a follower'
            raise s_exc.BadState(mesg=mesg)

        _dispname = f' ahaname={self.conf.get("aha:name")}' if self.conf.get('aha:name') else ''
        logger.warning(f'PROMOTION: Performing leadership promotion force={force}{_dispname}.')

        if not force:

            myurl = self.getMyUrl()

            upstream = self.getParentUrl()

            logger.debug(f'PROMOTION: Connecting to {upstream} to request leadership handoff{_dispname}.')
            async with await s_telepath.openurl(upstream, reqvalidcert=self.reqValidCert) as lead:
                await lead.handoff(myurl)
                logger.warning(f'PROMOTION: Completed leadership handoff to {myurl}{_dispname}')
                return

        # clear our follower role ( parent is a user-set config and is not
        # modified at runtime; getParentUrl() returns None once we lead ).
        self.isfollower = False

        logger.debug(f'PROMOTION: Promoting the nexus root{_dispname}.')
        await self.nexsroot.promote()

        logger.debug(f'PROMOTION: Setting the cell as active{_dispname}.')
        await self.setCellActive(True)

        logger.debug(f'PROMOTION: Recording the new leadership term{_dispname}.')
        await self._takeLeadTerm()

        logger.debug(f'PROMOTION: Waiting for AHA to come online{_dispname}.')
        await self._waitAhaRegOnline()

        logger.warning(f'PROMOTION: Finished leadership promotion{_dispname}.')

    async def handoff(self, turl, timeout=30):
        '''
        Hand off leadership to a mirror in a transactional fashion.
        '''
        _dispname = f' ahaname={self.conf.get("aha:name")}' if self.conf.get('aha:name') else ''

        if not self.isactive:
            mesg = f'HANDOFF: {_dispname} is not the current leader and cannot handoff leadership to' \
                   f' {s_urlhelp.sanitizeUrl(turl)}.'
            logger.error(mesg)
            raise s_exc.BadState(mesg=mesg, turl=turl, cursvc=_dispname)

        logger.warning(f'HANDOFF: Performing leadership handoff to {s_urlhelp.sanitizeUrl(turl)}{_dispname}.')
        async with await s_telepath.openurl(turl, reqvalidcert=self.reqValidCert) as cell:

            logger.debug(f'HANDOFF: Connected to {s_urlhelp.sanitizeUrl(turl)}{_dispname}.')

            cellinfo = await cell.getCellInfo()
            cnfo = cellinfo.get('cell')
            if self.iden != cnfo.get('iden'):  # pragma: no cover
                mesg = 'Mirror handoff remote cell iden does not match!'
                raise s_exc.BadArg(mesg=mesg)

            if self.runid == cnfo.get('run'): # pragma: no cover
                mesg = 'Cannot handoff mirror leadership to myself!'
                raise s_exc.BadArg(mesg=mesg)

            logger.debug(f'HANDOFF: Obtaining nexus lock{_dispname}.')

            async with self.nexslock:

                logger.debug(f'HANDOFF: Obtained nexus lock{_dispname}.')
                indx = await self.getNexsIndx()

                logger.debug(f'HANDOFF: Waiting {timeout} seconds for mirror to reach {indx=}{_dispname}.')
                if not await cell.waitNexsOffs(indx - 1, timeout=timeout): # pragma: no cover
                    mndx = await cell.getNexsIndx()
                    mesg = f'Remote mirror did not catch up in time: {mndx}/{indx}.'
                    raise s_exc.NotReady(mesg=mesg)

                logger.debug(f'HANDOFF: Mirror has caught up to the current leader, performing promotion{_dispname}.')
                await cell.promote(force=True)

                logger.debug(f'HANDOFF: Setting the service as inactive{_dispname}.')
                await self.setCellActive(False)

                # follow the new leader dynamically ( no explicit parent ).
                self.isfollower = True

                # adopt the new leader's term so a later reboot does not falsely
                # detect a schism now that we have handed off leadership.
                await self._saveLeadTerm()

                logger.debug(f'HANDOFF: Restarting the nexus to sync from the new leader{_dispname}.')
                await self.nexsroot.startup()

            logger.debug(f'HANDOFF: Released nexus lock{_dispname}.')

        logger.warning(f'HANDOFF: Done performing the leadership handoff with {s_urlhelp.sanitizeUrl(turl)}{_dispname}.')

    async def _getDemotePeers(self, timeout=None):

        # promotion peer discovery must be authoritative, so query the AHA
        # server directly rather than the eventually-consistent topo cache.
        ahaproxy = await self.reqAhaProxy(timeout=timeout)

        retn = []
        async for svcentry in ahaproxy.getAhaSvcsByIden(self.iden, skiprun=self.runid):

            if not svcentry['info'].get('promotable'):
                continue

            retn.append(svcentry)

        return retn

    async def demote(self, peers=None, timeout=None):

        logger.warning('Service demotion requested. Locating a suitable service for promotion...')

        extra = self.getLogExtra()

        if not self.isactive:
            logger.warning('...service is not the leader. Aborting demotion.', extra=extra)
            return False

        if peers is None:
            peers = await self._getDemotePeers(timeout=timeout)

        if not peers:
            logger.warning('...no suitable services discovered. Aborting demotion.', extra=extra)
            return False

        try:

            async with await s_base.Base.anit() as base:

                cands = []

                for svcentry in peers:

                    name = svcentry.get('name')

                    try:
                        svcproxy = await s_telepath.openurl(f'aha://{name}', reqvalidcert=self.reqValidCert)
                        svcproxy = await base.enter_context(svcproxy)

                        svcindx = await svcproxy.getNexsIndx()
                        cands.append((svcindx, svcproxy))

                    except Exception as e:
                        logger.warning(f'...error retrieving nexus index for {name}: {s_exc.reprexc(e)}. Skipping.', extra=extra)

                if not cands:
                    logger.warning('...no suitable services discovered. Aborting demotion.', extra=extra)
                    return False

                for svcindx, svcproxy in sorted(cands, key=lambda c: c[0], reverse=True):

                    try:
                        await svcproxy.promote()

                        logger.warning(f'... successfully promoted: {svcproxy._ahainfo["name"]}', extra=extra)
                        return True

                    except Exception as e:
                        logger.warning(f'...error promoting {svcproxy._ahainfo["name"]}. Skipping.', extra=extra)

        except Exception as e:
            logger.exception(f'...error demoting service: {s_exc.reprexc(e)}', extra=extra)
            return False

    async def reqAhaProxy(self, timeout=None):

        if self.ahaclient is None:
            mesg = 'AHA is not configured on this service.'
            raise s_exc.NeedConfValu(mesg=mesg)

        proxy = await self.ahaclient.proxy(timeout=timeout)

        return proxy

    async def _waitAhaRegOnline(self, timeout=10):

        # After a promotion we bump the registration loop to re-register with
        # our updated service info. That is asynchronous, so wait for the AHA
        # topology to reflect our service as online with our runid before
        # returning. This closes the window where a peer cannot yet resolve the
        # newly promoted leader. The topo cache is fed by getAhaTopo() events
        # which AHA emits under its nexus lock, so this is event driven rather
        # than polling the server.
        if self.ahaclient is None:
            return

        def isonline():
            for svcentry in self.ahaclient.svcs.values():
                svcinfo = svcentry.get('info') or {}
                if svcentry.get('online') and svcinfo.get('run') == self.runid:
                    return True

            return False  # pragma: no cover

        evnt = asyncio.Event()

        async def onmesg(mesg):
            if isonline():  # pragma: no cover
                evnt.set()

        # subscribe before the check so an update that lands between the check
        # and the subscribe is not missed.
        self.ahaclient.on('svc:add', onmesg)
        self.ahaclient.on('svc:mod', onmesg)

        try:
            if isonline():
                return

            await asyncio.wait_for(evnt.wait(), timeout=timeout)  # pragma: no cover

        except asyncio.TimeoutError:  # pragma: no cover
            logger.warning(f'Timeout waiting for AHA to come online for {self.ahasvcname}.')

        finally:
            self.ahaclient.off('svc:add', onmesg)
            self.ahaclient.off('svc:mod', onmesg)

    async def _bumpAhaProxy(self):

        if self.ahaclient is None:
            return

        # force a reconnect to AHA to update service info
        try:

            proxy = await self.ahaclient.proxy(timeout=5)
            if proxy is not None:
                await proxy.fini()

        except Exception as e:
            extra = self.getLogExtra(name=self.conf.get('aha:name'))
            logger.exception('Error forcing AHA reconnect.', extra=extra)

    def isActiveCoro(self, iden):
        return self.activecoros.get(iden) is not None

    def addActiveCoro(self, func, iden=None, base=None):
        '''
        Add a function callback to be run as a coroutine when the Cell is active.

        Args:
            func (coroutine function): The function run as a coroutine.
            iden (str): The iden to use for the coroutine.
            base (Optional[Base]):  if present, this active coro will be fini'd
                                    when the base is fini'd


        Returns:
            str: A GUID string that identifies the coroutine for delActiveCoro()

        NOTE:
            This will re-fire the coroutine if it exits and the Cell is still active.
        '''
        iden = self._addCellCoro(self.activecoros, self.delActiveCoro, func, iden, base)

        if self.isactive:
            self._fireCellCoro(self.activecoros, iden)

        return iden

    async def delActiveCoro(self, iden):
        '''
        Remove an Active coroutine previously added with addActiveCoro().

        Args:
            iden (str): The iden returned by addActiveCoro()
        '''
        cdef = self.activecoros.pop(iden, None)
        if cdef is None:
            return

        await self._killCellCoro(cdef)

    def isPassiveCoro(self, iden):
        return self.passivecoros.get(iden) is not None

    def addPassiveCoro(self, func, iden=None, base=None):
        '''
        Add a function callback to be run as a coroutine when the Cell is passive.

        Args:
            func (coroutine function): The function run as a coroutine.
            iden (str): The iden to use for the coroutine.
            base (Optional[Base]):  if present, this passive coro will be fini'd
                                    when the base is fini'd

        Returns:
            str: A GUID string that identifies the coroutine for delPassiveCoro()

        NOTE:
            This will re-fire the coroutine if it exits and the Cell is still passive.
            Passive coroutines are cancelled before any active coroutines start.
            A coroutine added before the boot role is applied starts once it is.
        '''
        iden = self._addCellCoro(self.passivecoros, self.delPassiveCoro, func, iden, base)

        if self.bootphase >= s_const.BOOT_PHASE_NEXUS and not self.isactive:
            self._fireCellCoro(self.passivecoros, iden)

        return iden

    async def delPassiveCoro(self, iden):
        '''
        Remove a Passive coroutine previously added with addPassiveCoro().

        Args:
            iden (str): The iden returned by addPassiveCoro()
        '''
        cdef = self.passivecoros.pop(iden, None)
        if cdef is None:
            return

        await self._killCellCoro(cdef)

    def _addCellCoro(self, coros, delfunc, func, iden, base):

        if base and base.isfini:
            raise s_exc.IsFini()

        if iden is None:
            iden = s_common.guid()

        coros[iden] = {'func': func, 'base': base}

        if base:
            async def fini():
                await delfunc(iden)
            base.onfini(fini)

        return iden

    def _fireCellCoros(self, coros):
        for iden in coros.keys():
            self._fireCellCoro(coros, iden)

    def _fireCellCoro(self, coros, iden):

        cdef = coros.get(iden)
        func = cdef.get('func')

        async def wrap():
            while not self.isfini and coros.get(iden) is not None:
                try:
                    await func()
                except Exception:  # pragma no cover
                    logger.exception(f'activeCoro Error: {func}')
                    await self.waitfini(1)

        cdef['task'] = self.schedCoro(wrap())

    async def _killCellCoros(self, coros):
        await asyncio.gather(*[self._killCellCoro(cdef) for cdef in coros.values()], return_exceptions=True)

    async def _killCellCoro(self, cdef):
        task = cdef.pop('task', None)
        if task is not None:
            task.cancel()
            try:
                retn = await asyncio.gather(task, return_exceptions=True)
                if isinstance(retn[0], Exception):
                    raise retn[0]
            except asyncio.CancelledError:
                pass
            except Exception:  # pragma: no cover
                logger.exception(f'Error tearing down cell coro for {task}')

    async def isCellActive(self):
        return self.isactive

    async def setCellActive(self, active):

        if active == self.isactive:
            return

        self.isactive = active

        if self.isactive:
            # passive coros are torn down before anything active starts.
            await self._killCellCoros(self.passivecoros)

            self.activebase = await s_base.Base.anit()
            self.onfini(self.activebase)
            self._fireCellCoros(self.activecoros)
            await self._execCellUpdates()
            await self.setNexsVers(NEXUS_VERSION)
            await self.initServiceActive()
        else:
            await self._killCellCoros(self.activecoros)
            await self.activebase.fini()
            self.activebase = None
            await self.initServicePassive()

            self._fireCellCoros(self.passivecoros)

        # wake the AHA registration loop to re-register with our updated
        # ( active/passive ) service info over the existing connection.
        self.aharegbump.set()

    def runActiveTask(self, coro):
        # an API for active coroutines to use when running an
        # ephemeral task which should be automatically torn down
        # if the cell becomes inactive
        return self.activebase.schedCoro(coro)

    async def initServiceActive(self):  # pragma: no cover
        pass

    async def initServicePassive(self):  # pragma: no cover
        pass

    async def getNexusChanges(self, offs, tellready=False, wait=True):
        async for item in self.nexsroot.iter(offs, tellready=tellready, wait=wait):
            yield item

    async def _preCaptureBackup(self):
        '''
        An overridable hook invoked at the start of a backup capture, before the
        consistent snapshot is pinned. Present for subclass/test instrumentation.
        '''
        pass

    @staticmethod
    def _backupProc(datasock, srcdir, logconf, info):
        '''
        (In a separate process) Pin a consistent set of lmdb read transactions and
        stream a zip archive of the service directory to `datasock`.

        All communication is a sequence of msgpack `(<type>, <info>)` tuples on the
        socket: `('init', <info>)` (the metadata dict passed in by the parent) once
        the read transactions are pinned (so the parent can release the nexus lock),
        then any number of `('data', <bytes>)` messages, terminated by
        `('fini', {'size', 'sha256', 'rawsize'})` or `('err', <excinfo>)`.
        '''
        # This is a new process: configure logging
        s_logging.setup(**logconf)
        fileobj = datasock.makefile('wb')

        def emit(mesg):
            fileobj.write(s_msgpack.en(mesg))

        try:

            with s_t_backup.capturelmdbs(srcdir) as lmdbinfo:

                emit(('init', info))
                fileobj.flush()
                logger.debug('Acquired LMDB transactions')

                emit(('fini', _emitBackupData(lmdbinfo, srcdir, emit)))

            fileobj.flush()
            logger.debug('Backup process completed')

        except Exception as e:
            logger.exception(f'Error running backup of {srcdir}')
            emit(('err', s_common.excinfo(e)))
            fileobj.flush()

        finally:
            fileobj.close()
            datasock.close()

    @staticmethod
    def _backupProcHandoff(ctrlsock, callersock, srcdir, logconf, info):
        '''
        (In a separate process) Like `_backupProc`, but stream the backup messages
        directly to the telepath caller by writing telepath `t2:yield` frames to
        `callersock`, while signaling capture completion to the leader on
        `ctrlsock` so it can release the nexus lock.

        The caller receives `('t2:yield', {'retn': (True, <item>)})` for each backup
        `(<type>, <info>)` tuple (init/data/fini or an in-band err), terminated by
        `('t2:yield', {'retn': None})`.
        '''
        # This is a new process: configure logging
        s_logging.setup(**logconf)

        callerfile = callersock.makefile('wb')
        ctrlfile = ctrlsock.makefile('wb')

        def emit(mesg):
            callerfile.write(s_msgpack.en(('t2:yield', {'retn': (True, mesg)})))

        captured = False
        try:

            with s_t_backup.capturelmdbs(srcdir) as lmdbinfo:

                # signal the leader that the snapshot is captured so it can release
                # the nexus lock; from here we own the caller stream.
                ctrlfile.write(s_msgpack.en(('captured', None)))
                ctrlfile.flush()
                captured = True
                logger.debug('Acquired LMDB transactions')

                emit(('init', info))
                emit(('fini', _emitBackupData(lmdbinfo, srcdir, emit)))

            callerfile.write(s_msgpack.en(('t2:yield', {'retn': None})))
            callerfile.flush()
            logger.debug('Backup process completed')

        except Exception as e:
            logger.exception(f'Error running backup of {srcdir}')
            # once captured we own the caller stream: surface the error as an in-band
            # ('err', ...) item plus the terminal frame so the caller's generator ends
            # cleanly. before capture, closing ctrlsock signals the leader (which then
            # frames the error to the caller itself).
            if captured:
                emit(('err', s_common.excinfo(e)))
                callerfile.write(s_msgpack.en(('t2:yield', {'retn': None})))
                callerfile.flush()

        finally:
            callerfile.close()
            ctrlfile.close()
            callersock.close()
            ctrlsock.close()

    async def _streamBackupHandoff(self, link):
        '''
        Hand the telepath caller's socket to a backup subprocess so it streams the
        archive (as telepath `t2:yield` frames) directly to the caller, taking this
        event loop out of the per-chunk relay path.

        Returns once the subprocess has streamed the whole archive (the caller then
        raises `DmonSpawn`). Raises `s_exc.SynErr` - which the daemon frames back
        to the caller - if the subprocess fails to capture its snapshot or exits
        abnormally mid-stream.
        '''
        await self._preCaptureBackup()

        await self.boss.promote('backup', self.auth.rootuser)

        slabs = s_lmdbslab.Slab.getSlabsInDir(self.dirn)

        ctx = multiprocessing.get_context('spawn')

        # hand off the caller's socket (see Link.getSpawnInfo): for unix/tcp this is
        # the live client socket the child writes to directly; for tls it is one end
        # of a socketpair bridged to the real link by an in-process relay.
        spawninfo = await link.getSpawnInfo()
        callersock = spawninfo['sock']

        # a small control channel used only for the child's 'captured' handshake so we
        # can release the nexus lock; the archive stream goes to the caller socket.
        ctrl, child_ctrl = await s_link.linksock()

        proc = None
        logconf = self.getLogConf()

        try:
            # hold the slab files stable (blocking nexus log cull/rotate) for the
            # duration of the capture and stream.
            async with self.holdSlabFiles():

                async with self.nexslock:

                    logger.debug('Syncing LMDB Slabs')
                    await self.drive.sync()

                    # commitDirtyNow (not syncLoopOnce) so commitpulse=False slabs
                    # are flushed too.
                    while True:
                        await s_lmdbslab.Slab.commitDirtyNow()
                        if not any(slab.dirty for slab in slabs):
                            break

                    # sample the nexus offset while quiesced under the lock so it
                    # matches the captured snapshot exactly.
                    nexsindx = await self.getNexsIndx()

                    info = {
                        'nexsoffs': nexsindx,
                        'iden': self.getCellIden(),
                        'type': self.getCellType(),
                        'name': self._getAhaSvcName(),
                    }

                    logger.debug('Starting backup process')

                    def startproc():
                        nonlocal proc
                        proc = ctx.Process(target=self._backupProcHandoff,
                                           args=(child_ctrl, callersock, self.dirn, logconf, info))
                        proc.start()
                        # drop our handles to the child's ends. the caller sock is only
                        # ours to close when getSpawnInfo handed back a throwaway (tls);
                        # a live client sock belongs to the daemon.
                        child_ctrl.close()
                        if spawninfo['closesock']:
                            callersock.close()

                    await s_coro.executor(startproc)

                    # wait for the child to capture (pin its read txns) before we
                    # release the nexus lock so the snapshot matches nexsindx.
                    try:
                        mesg = await asyncio.wait_for(ctrl.rx(), timeout=self.BACKUP_SPAWN_TIMEOUT)
                    except asyncio.TimeoutError:
                        raise s_exc.SynErr(mesg='backup subprocess start timed out') from None

                    if mesg is None or mesg[0] != 'captured':
                        raise s_exc.SynErr(mesg='backup subprocess did not capture its read transactions')

                # nexus lock released; the child streams directly to the caller. hold
                # the slab files until it finishes.
                await s_coro.executor(proc.join)

                if proc.exitcode != 0:
                    raise s_exc.SynErr(mesg='backup subprocess exited abnormally during streaming')

                proc = None

        finally:
            await ctrl.fini()

            if proc is not None:
                def killproc():
                    proc.terminate()
                    proc.join()

                await s_coro.executor(killproc)

            child_ctrl.close()
            if spawninfo['closesock']:
                callersock.close()

    async def initBackupStream(self):
        '''
        Take a live backup and stream it as a sequence of typed messages.

        Yields:
            (str, object): `(mesgtype, info)` tuples. The sequence is a single `init`
            message, followed by any number of `data` messages, terminated by either a
            `fini` or an `err` message:

                - `('init', {'nexsoffs', 'iden', 'type', 'name'})` - metadata known before
                  streaming, including the nexus offset the snapshot corresponds to.
                - `('data', <bytes>)` - a chunk of the compressed (zip) archive.
                - `('fini', {'size', 'sha256', 'rawsize'})` - total compressed size and sha256 of
                  the streamed archive, plus `rawsize` (the uncompressed size of the archive
                  contents); only known once generation completes.
                - `('err', {...excinfo})` - streaming failed after the init message; the
                  info is the inlined `s_common.excinfo` dict.
        '''
        await self._preCaptureBackup()

        await self.boss.promote('backup', self.auth.rootuser)

        slabs = s_lmdbslab.Slab.getSlabsInDir(self.dirn)

        ctx = multiprocessing.get_context('spawn')

        # the child streams msgpack (type, info) messages on the socket; a Link
        # wraps our end and decodes them (rx() reads and unpacks incrementally,
        # and the OS socket buffer provides backpressure to the child).
        link, child_sock = await s_link.linksock()

        proc = None
        logconf = self.getLogConf()

        try:
            # hold the slab files stable (blocking nexus log cull/rotate) for the
            # duration of the capture and stream.
            async with self.holdSlabFiles():

                async with self.nexslock:

                    logger.debug('Syncing LMDB Slabs')
                    await self.drive.sync()

                    # commitDirtyNow (not syncLoopOnce) so commitpulse=False slabs
                    # are flushed too.
                    while True:
                        await s_lmdbslab.Slab.commitDirtyNow()
                        if not any(slab.dirty for slab in slabs):
                            break

                    # sample the nexus offset while quiesced under the lock so it
                    # matches the captured snapshot exactly.
                    nexsindx = await self.getNexsIndx()

                    # the metadata known before streaming; passed to the child so it
                    # can emit it directly in its 'init' message.
                    info = {
                        'nexsoffs': nexsindx,
                        'iden': self.getCellIden(),
                        'type': self.getCellType(),
                        'name': self._getAhaSvcName(),
                    }

                    logger.debug('Starting backup process')

                    def startproc():
                        nonlocal proc
                        proc = ctx.Process(target=self._backupProc, args=(child_sock, self.dirn, logconf, info))
                        proc.start()
                        # close our handle to the child's socket end so a child exit
                        # is observable as EOF.
                        child_sock.close()

                    await s_coro.executor(startproc)

                    # the child pins its read transactions before sending 'init';
                    # we hold the nexus lock until we receive it so the snapshot
                    # matches nexsindx exactly.
                    try:
                        mesg = await asyncio.wait_for(link.rx(), timeout=self.BACKUP_SPAWN_TIMEOUT)
                    except asyncio.TimeoutError:
                        raise s_exc.SynErr(mesg='backup subprocess start timed out') from None

                    if mesg is None or mesg[0] != 'init':
                        raise s_exc.SynErr(mesg='backup subprocess did not pin its read transactions')

                # yield the child's init message directly now that the nexus lock is
                # released.
                yield mesg

                # yield the child's ('data', ...) / ('fini', ...) / ('err', ...)
                # messages directly, terminating on fini or err.
                try:
                    while True:
                        mesg = await link.rx()
                        if mesg is None:
                            mesg = 'backup subprocess exited without completing the archive'
                            raise s_exc.SynErr(mesg=mesg)

                        yield mesg

                        if mesg[0] == 'err':
                            return

                        if mesg[0] == 'fini':
                            await s_coro.executor(proc.join)
                            proc = None
                            return

                except (asyncio.CancelledError, Exception) as e:
                    logger.exception('Error during backup streaming.')
                    yield ('err', s_common.excinfo(e))
                    return

        finally:
            await link.fini()

            if proc is not None:
                def killproc():
                    proc.terminate()
                    proc.join()

                await s_coro.executor(killproc)

            child_sock.close()

    async def isUserAllowed(self, iden, perm, gateiden=None, default=False):
        user = self.auth.user(iden)  # type: s_auth.User
        if user is None:
            return False

        return user.allowed(perm, default=default, gateiden=gateiden)

    async def isRoleAllowed(self, iden, perm, gateiden=None):
        role = self.auth.role(iden)
        if role is None:
            return False

        return role.allowed(perm, gateiden=gateiden)

    async def tryUserPasswd(self, name, passwd):
        user = await self.auth.getUserByName(name)
        if user is None:
            return None

        if not await user.tryPasswd(passwd):
            return None

        return user.pack()

    async def getUserProfile(self, iden):
        user = await self.auth.reqUser(iden)
        return dict(user.profile.items())

    async def getUserProfInfo(self, iden, name, default=None):
        user = await self.auth.reqUser(iden)
        return user.profile.get(name, defv=default)

    async def setUserProfInfo(self, iden, name, valu):
        user = await self.auth.reqUser(iden)
        return await user.setProfileValu(name, valu)

    async def popUserProfInfo(self, iden, name, default=None):
        user = await self.auth.reqUser(iden)
        return await user.popProfileValu(name, default=default)

    async def iterUserVars(self, iden):
        user = await self.auth.reqUser(iden)
        for item in user.vars.items():
            yield item
            await asyncio.sleep(0)

    async def iterUserProfInfo(self, iden):
        user = await self.auth.reqUser(iden)
        for item in user.profile.items():
            yield item
            await asyncio.sleep(0)

    async def getUserVarValu(self, iden, name, default=None):
        user = await self.auth.reqUser(iden)
        return user.vars.get(name, defv=default)

    async def setUserVarValu(self, iden, name, valu):
        user = await self.auth.reqUser(iden)
        return await user.setVarValu(name, valu)

    async def popUserVarValu(self, iden, name, default=None):
        user = await self.auth.reqUser(iden)
        return await user.popVarValu(name, default=default)

    async def addUserRule(self, iden, rule, indx=None, gateiden=None):
        user = await self.auth.reqUser(iden)
        retn = await user.addRule(rule, indx=indx, gateiden=gateiden)
        logger.info(f'Added rule={rule} on user {user.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 rule=rule, gateiden=gateiden, status='MODIFY'))
        return retn

    async def addRoleRule(self, iden, rule, indx=None, gateiden=None):
        role = await self.auth.reqRole(iden)
        retn = await role.addRule(rule, indx=indx, gateiden=gateiden)
        logger.info(f'Added rule={rule} on role {role.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_role=role.iden, target_rolename=role.name,
                                                 rule=rule, gateiden=gateiden, status='MODIFY'))
        return retn

    async def delUserRule(self, iden, rule, gateiden=None):
        user = await self.auth.reqUser(iden)
        logger.info(f'Removing rule={rule} on user {user.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 rule=rule, gateiden=gateiden, status='MODIFY'))
        return await user.delRule(rule, gateiden=gateiden)

    async def delRoleRule(self, iden, rule, gateiden=None):
        role = await self.auth.reqRole(iden)
        logger.info(f'Removing rule={rule} on role {role.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_role=role.iden, target_rolename=role.name,
                                                 rule=rule, gateiden=gateiden, status='MODIFY'))
        return await role.delRule(rule, gateiden=gateiden)

    async def setUserRules(self, iden, rules, gateiden=None):
        user = await self.auth.reqUser(iden)
        await user.setRules(rules, gateiden=gateiden)
        logger.info(f'Set user rules = {rules} on user {user.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 rules=rules, gateiden=gateiden, status='MODIFY'))

    async def setRoleRules(self, iden, rules, gateiden=None):
        role = await self.auth.reqRole(iden)
        await role.setRules(rules, gateiden=gateiden)
        logger.info(f'Set role rules = {rules} on role {role.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_role=role.iden, target_rolename=role.name,
                                                 rules=rules, gateiden=gateiden, status='MODIFY'))

    async def setRoleName(self, iden, name):
        role = await self.auth.reqRole(iden)
        oname = role.name
        await role.setName(name)
        logger.info(f'Set name={name} from {oname} on role iden={role.iden}',
                    extra=self.getLogExtra(target_role=role.iden, target_rolename=role.name,
                                                 status='MODIFY'))

    async def setUserAdmin(self, iden, admin, gateiden=None):
        user = await self.auth.reqUser(iden)
        await user.setAdmin(admin, gateiden=gateiden)
        logger.info(f'Set admin={admin} for {user.name} for gateiden={gateiden}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 gateiden=gateiden, status='MODIFY'))

    async def addUserRole(self, useriden, roleiden, indx=None):
        user = await self.auth.reqUser(useriden)
        role = await self.auth.reqRole(roleiden)
        await user.grant(roleiden, indx=indx)
        logger.info(f'Granted role {role.name} to user {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 target_role=role.iden, target_rolename=role.name,
                                                 status='MODIFY'))

    async def setUserRoles(self, useriden, roleidens):
        user = await self.auth.reqUser(useriden)
        await user.setRoles(roleidens)
        logger.info(f'Set roleidens={roleidens} on user {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 roleidens=roleidens, status='MODIFY'))

    async def delUserRole(self, useriden, roleiden):
        user = await self.auth.reqUser(useriden)
        role = await self.auth.reqRole(roleiden)
        await user.revoke(roleiden)
        logger.info(f'Revoked role {role.name} from user {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 target_role=role.iden, target_rolename=role.name,
                                                 status='MODIFY'))

    async def addUser(self, name, passwd=None, email=None, iden=None):
        user = await self.auth.addUser(name, passwd=passwd, email=email, iden=iden)
        logger.info(f'Added user={name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name,
                                                 status='CREATE'))
        return user.pack(packroles=True)

    async def delUser(self, iden):
        user = await self.auth.reqUser(iden)
        name = user.name
        await self.auth.delUser(iden)
        logger.info(f'Deleted user={name}',
                   extra=self.getLogExtra(target_user=iden, target_username=name, status='DELETE'))

    async def addRole(self, name, iden=None):
        role = await self.auth.addRole(name, iden=iden)
        logger.info(f'Added role={name}',
                    extra=self.getLogExtra(target_role=role.iden, target_rolename=role.name, status='CREATE'))
        return role.pack()

    async def delRole(self, iden):
        role = await self.auth.reqRole(iden)
        name = role.name
        await self.auth.delRole(iden)
        logger.info(f'Deleted role={name}',
                     extra=self.getLogExtra(target_role=iden, target_rolename=name, status='DELETE'))

    async def setUserEmail(self, useriden, email):
        await self.auth.setUserInfo(useriden, 'email', email)
        user = await self.auth.reqUser(useriden)
        logger.info(f'Set email={email} for {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, status='MODIFY'))

    async def setUserName(self, useriden, name):
        user = await self.auth.reqUser(useriden)
        oname = user.name
        await user.setName(name)
        logger.info(f'Set name={name} from {oname} on user iden={user.iden}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, status='MODIFY'))

    async def setUserPasswd(self, iden, passwd):
        user = await self.auth.reqUser(iden)
        await user.setPasswd(passwd)
        logger.info(f'Set password for {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, status='MODIFY'))

    async def genUserOnepass(self, iden, duration=600000):
        user = await self.auth.reqUser(iden)
        passwd = s_common.guid()
        shadow = await s_passwd.getShadowV2(passwd=passwd)
        now = s_common.now()
        onepass = {'create': now, 'expires': s_common.now() + duration,
                   'shadow': shadow}
        await self.auth.setUserInfo(iden, 'onepass', onepass)

        logger.info(f'Issued one time password for {user.name}',
                     extra=self.getLogExtra(target_user=user.iden, target_username=user.name, status='MODIFY'))

        return passwd

    async def setUserLocked(self, iden, locked):
        user = await self.auth.reqUser(iden)
        await user.setLocked(locked)
        logger.info(f'Set lock={locked} for user {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, status='MODIFY'))

    async def setUserArchived(self, iden, archived):
        user = await self.auth.reqUser(iden)
        await user.setArchived(archived)
        logger.info(f'Set archive={archived} for user {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, status='MODIFY'))

    async def getUserDef(self, iden, packroles=True):
        user = self.auth.user(iden)
        if user is not None:
            return user.pack(packroles=packroles)

    async def getAuthGate(self, iden):
        gate = self.auth.getAuthGate(iden)
        if gate is None:
            return None
        return gate.pack()

    async def getAuthGates(self):
        return [g.pack() for g in self.auth.getAuthGates()]

    async def getRoleDef(self, iden):
        role = self.auth.role(iden)
        if role is not None:
            return role.pack()

    async def getUserDefByName(self, name):
        user = await self.auth.getUserByName(name)
        if user is not None:
            return user.pack(packroles=True)

    async def getUserIdenByName(self, name):
        user = await self.auth.getUserByName(name)
        if user is not None:
            return user.iden

    async def getUserIdenByEmail(self, email):
        user = await self.auth.getUserByEmail(email)
        if user is not None:
            return user.iden

    async def getUserRoles(self, iden):
        user = self.auth.user(iden)
        if user is None:
            return

        for role in user.getRoles():
            yield role

    async def getRoleDefByName(self, name):
        role = await self.auth.getRoleByName(name)
        if role is not None:
            return role.pack()

    async def getRoleIdenByName(self, name):
        role = await self.auth.getRoleByName(name)
        if role is not None:
            return role.iden

    async def getUserDefs(self):
        return [u.pack(packroles=True) for u in self.auth.users()]

    def hasUserIden(self, iden):
        return self.auth.user(iden) is not None

    async def getUserIdens(self):
        for useriden in self.auth.useridens():
            yield useriden

    async def getRoleDefs(self):
        return [r.pack() for r in self.auth.roles()]

    def hasRoleIden(self, iden):
        return self.auth.role(iden) is not None

    async def getRoleIdens(self):
        for roleiden in self.auth.roleidens():
            yield roleiden

    async def getAuthUsers(self, archived=False):
        return [u.pack() for u in self.auth.users() if archived or not u.info.get('archived')]

    async def getAuthRoles(self):
        return [r.pack() for r in self.auth.roles()]

    async def reqGateKeys(self, gatekeys):
        for useriden, perm, gateiden in gatekeys:
            (await self.auth.reqUser(useriden)).confirm(perm, gateiden=gateiden)

    async def feedBeholder(self, name, info, gates=None, perms=None):
        '''
        Feed a named event onto the `cell:beholder` message bus that will sent to any listeners.

        Args:
            info (dict): An information dictionary to be sent to any consumers.
            gates (list): List of gate idens, whose details will be added to the outbound message(s).
            perms (list): List of permission names, whose details will be added to the outbound message(s).

        Returns:
            None
        '''
        kwargs = {
            'event': name,
            'offset': await self.nexsroot.index(),
            'info': copy.deepcopy(info),
        }

        if gates:
            g = []
            for gate in gates:
                authgate = await self.getAuthGate(gate)
                if authgate is not None:
                    g.append(authgate)
            kwargs['gates'] = g

        if perms:
            p = []
            for perm in perms:
                permdef = self.getPermDef(perm)
                if permdef is not None:
                    p.append(permdef)
            kwargs['perms'] = p

        await self.fire('cell:beholder', **kwargs)

    @contextlib.asynccontextmanager
    async def beholder(self):
        async with await s_queue.Window.anit(maxsize=10000) as wind:
            async def onEvent(mesg):
                await wind.put(mesg[1])

            with self.onWith('cell:beholder', onEvent):
                yield wind

    async def behold(self):
        async with self.beholder() as wind:
            async for mesg in wind:
                yield mesg

    async def dyniter(self, iden, todo, gatekeys=()):

        s_common.deprdate('Cell.dyniter()', '2027-01-01')

        await self.reqGateKeys(gatekeys)

        item = self.dynitems.get(iden)
        if item is None:
            raise s_exc.NoSuchIden(mesg=f'No dynitem for iden={iden}', iden=iden)

        name, args, kwargs = todo

        meth = getattr(item, name)
        async for item in meth(*args, **kwargs):
            yield item

    async def dyncall(self, iden, todo, gatekeys=()):

        s_common.deprdate('Cell.dyncall()', '2027-01-01')

        await self.reqGateKeys(gatekeys)

        item = self.dynitems.get(iden)
        if item is None:
            raise s_exc.NoSuchIden(mesg=f'No dynitem for iden={iden}', iden=iden)

        name, args, kwargs = todo
        meth = getattr(item, name)

        return await s_coro.ornot(meth, *args, **kwargs)

    async def getConfOpt(self, name):
        return self.conf.get(name)

    def getUserName(self, iden, defv='<unknown>'):
        '''
        Translate the user iden to a user name.
        '''
        # since this pattern is so common, utilitizing...
        user = self.auth.user(iden)
        if user is None:
            return defv
        return user.name

    async def hasHttpSess(self, iden):
        return self.sessstor.has(iden)

    async def genHttpSess(self, iden):

        sess = self.sessions.get(iden)
        if sess is not None:
            return sess

        info = await self.getHttpSessDict(iden)
        if info is None:
            info = await self.addHttpSess(iden, {'created': s_common.now()})

        sess = await s_httpapi.Sess.anit(self, iden, info)

        self.sessions[iden] = sess
        return sess

    async def getHttpSessDict(self, iden):
        info = await self.sessstor.dict(iden)
        if info:
            return info

    @s_nexus.Pusher.onPushAuto('http:sess:add', reader=False)
    async def addHttpSess(self, iden, info):
        for name, valu in info.items():
            self.sessstor.set(iden, name, valu)
        return info

    async def delHttpSess(self, iden):
        await self._push('http:sess:del', iden)

    @s_nexus.Pusher.onPush('http:sess:del', reader=False)
    async def _delHttpSess(self, iden):
        await self.sessstor.del_(iden)
        sess = self.sessions.pop(iden, None)
        if sess:
            sess.info.clear()
            self.schedCoro(sess.fini())

    @s_nexus.Pusher.onPushAuto('http:sess:set', reader=False)
    async def setHttpSessInfo(self, iden, name, valu):
        self.sessstor.set(iden, name, valu)
        sess = self.sessions.get(iden)
        if sess is not None:
            sess.info[name] = valu

    @s_nexus.Pusher.onPushAuto('http:sess:update', reader=False)
    async def updateHttpSessInfo(self, iden, vals: dict):
        for name, valu in vals.items():
            s_msgpack.isok(valu)
        for name, valu in vals.items():
            self.sessstor.set(iden, name, valu)
        sess = self.sessions.get(iden)
        if sess is not None:
            sess.info.update(vals)

    @contextlib.contextmanager
    def getTempDir(self):
        tdir = s_common.gendir(self.dirn, 'tmp')
        with s_common.getTempDir(dirn=tdir) as dirn:
            yield dirn

    async def addHttpsPort(self, port, host='0.0.0.0', sslctx=None):
        '''
        Add a HTTPS listener to the Cell.

        Args:
            port (int): The listening port to bind.
            host (str): The listening host.
            sslctx (ssl.SSLContext): An externally managed SSL Context.

        Note:
            If the SSL context is not provided, the Cell will assume it
            manages the SSL context it creates for a given listener and will
            add a reload handler named https:certs to enabled reloading the
            SSL certificates from disk.
        '''

        addr = socket.gethostbyname(host)

        managed_ctx = False
        if sslctx is None:

            managed_ctx = True
            pkeypath = os.path.join(self.dirn, 'sslkey.pem')
            certpath = os.path.join(self.dirn, 'sslcert.pem')

            if not os.path.isfile(certpath):
                logger.warning('NO CERTIFICATE FOUND! generating self-signed certificate.')

                tdir = s_common.gendir(self.dirn, 'tmp')
                with s_common.getTempDir(dirn=tdir) as dirn:
                    cdir = s_certdir.CertDir(path=(dirn,))
                    pkey, cert = cdir.genHostCert(self.getCellType())
                    cdir.savePkeyPem(pkey, pkeypath)
                    cdir.saveCertPem(cert, certpath)

            sslctx = self.initSslCtx(certpath, pkeypath)

        kwargs = {
            'xheaders': self.conf.req('https:parse:proxy:remoteip')
        }
        serv = self.wapp.listen(port, address=addr, ssl_options=sslctx, **kwargs)
        self.httpds.append(serv)

        lhost, lport = list(serv._sockets.values())[0].getsockname()

        if managed_ctx:
            # If the Cell is managing the SSLCtx, then we register a reload handler
            # for it which reloads the pkey / cert.
            def reload():
                sslctx.load_cert_chain(certpath, pkeypath)
                return True

            self.addReloadableSystem('https:certs', reload)

        self.https_listeners.append({'host': lhost, 'port': lport})

        return (lhost, lport)

    def initSslCtx(self, certpath, keypath):

        sslctx = s_certdir.getServerSSLContext()

        if not os.path.isfile(keypath):
            raise s_exc.NoSuchFile(mesg=f'Missing TLS keypath {keypath}', path=keypath)

        if not os.path.isfile(certpath):
            raise s_exc.NoSuchFile(mesg=f'Missing TLS certpath {certpath}', path=certpath)

        sslctx.load_cert_chain(certpath, keypath)
        return sslctx

    def _log_web_request(self, handler: s_httpapi.Handler) -> None:
        # Derived from https://github.com/tornadoweb/tornado/blob/v6.2.0/tornado/web.py#L2253
        status = handler.get_status()
        if status < 400:
            log_method = t_log.access_log.info
        elif status < 500:
            log_method = t_log.access_log.warning
        else:
            log_method = t_log.access_log.error

        request_time = 1000.0 * handler.request.request_time()

        user = None
        username = None

        uri = handler.request.uri
        remote_ip = handler.request.remote_ip
        enfo = {'http_status': status,
                'uri': uri,
                'remoteip': remote_ip,
                }

        headers = {}

        for header in self.LOGGED_HTTPAPI_HEADERS:
            if (valu := handler.request.headers.get(header)) is not None:
                headers[header.lower()] = valu

        if headers:
            enfo['headers'] = headers

        extra = s_logging.getLogExtra(**enfo)

        # It is possible that a Cell implementor may register handlers which
        # do not derive from our Handler class, so we have to handle that.
        if hasattr(handler, 'web_useriden') and handler.web_useriden:
            user = handler.web_useriden
            extra['loginfo'].setdefault('user', user)
        if hasattr(handler, 'web_username') and handler.web_username:
            username = handler.web_username
            extra['loginfo'].setdefault('username', username)

        if user:
            mesg = f'{status} {handler.request.method} {uri} ({remote_ip}) user={user} ({username}) {request_time:.2f}ms'
        else:
            mesg = f'{status} {handler.request.method} {uri} ({remote_ip}) {request_time:.2f}ms'

        log_method(mesg, extra=extra)

    async def _getCellHttpOpts(self):
        # Generate/Load a Cookie Secret
        secpath = os.path.join(self.dirn, 'cookie.secret')
        if not os.path.isfile(secpath):
            with s_common.genfile(secpath) as fd:
                fd.write(s_common.guid().encode('utf8'))

        with s_common.getfile(secpath) as fd:
            secret = fd.read().decode('utf8')

        return {
            'cookie_secret': secret,
            'log_function': self._log_web_request,
            # Tornado >=6.5.0 caps websocket_ping_timeout at websocket_ping_interval
            # (previously it defaulted to max(3 * interval, 30)), so both must be set
            # explicitly to keep a 30s grace period for slow/loaded pong responses.
            'websocket_ping_interval': 30,
            'websocket_ping_timeout': 30,
        }

    async def _initCellHttp(self):

        self.httpds = []
        self.sessstor = s_lmdbslab.GuidStor(self.slab, 'http:sess')

        async def fini():
            [await s.fini() for s in self.sessions.values()]
            for http in self.httpds:
                http.stop()

        self.onfini(fini)

        opts = await self._getCellHttpOpts()

        self.wapp = t_web.Application(**opts)
        self._initCellHttpApis()

    def _initCellHttpApis(self):

        self.addHttpApi('/robots.txt', s_httpapi.RobotHandler, {'cell': self})
        self.addHttpApi('/api/v3/login', s_httpapi.LoginV3, {'cell': self})
        self.addHttpApi('/api/v3/logout', s_httpapi.LogoutV3, {'cell': self})

        self.addHttpApi('/api/v3/active', s_httpapi.ActiveV3, {'cell': self})
        self.addHttpApi('/api/v3/healthcheck', s_httpapi.HealthCheckV3, {'cell': self})

        self.addHttpApi('/api/v3/auth/users', s_httpapi.AuthUsersV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/roles', s_httpapi.AuthRolesV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/adduser', s_httpapi.AuthAddUserV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/addrole', s_httpapi.AuthAddRoleV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/delrole', s_httpapi.AuthDelRoleV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/user/(.*)', s_httpapi.AuthUserV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/role/(.*)', s_httpapi.AuthRoleV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/password/(.*)', s_httpapi.AuthUserPasswdV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/grant', s_httpapi.AuthGrantV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/revoke', s_httpapi.AuthRevokeV3, {'cell': self})
        self.addHttpApi('/api/v3/auth/onepass/issue', s_httpapi.OnePassIssueV3, {'cell': self})

        self.addHttpApi('/api/v3/behold', s_httpapi.BeholdSockV3, {'cell': self})

        if self._mcp_ctor is not None:
            self.addHttpApi('/api/v3/mcp', self._mcp_ctor, {'cell': self})

    def addHttpApi(self, path, ctor, info):
        self.wapp.add_handlers('.*', (
            (path, ctor, info),
        ))

    def _initCertDir(self):

        self.certpath = s_common.gendir(self.dirn, 'certs')

        # add our cert path to the global resolver
        s_certdir.addCertPath(self.certpath)

        syncerts = s_data.path('certs')
        self.certdir = s_certdir.CertDir(path=(self.certpath, syncerts))

        def fini():
            s_certdir.delCertPath(self.certpath)

        self.onfini(fini)

    async def _initCellDmon(self):

        ahainfo = {'name': self.ahasvcname}

        self.dmon = await s_daemon.Daemon.anit(ahainfo=ahainfo, reqvalidcert=self.reqValidCert)
        self.dmon.share('*', self)

    async def _initSlabFile(self, path, readonly=False, ephemeral=False, commitpulse=False, **opts):
        # a cell's slabs hold the state its nexus handlers write, so they are committed
        # after every nexus transaction (NexsRoot._eat -> Slab.commitDirtyNow) rather than
        # on the periodic sync loop: the log entry and the state it describes become
        # durable together and NexsRoot.recover() only ever has one entry to replay. A
        # write made outside a nexus transaction must call syncCellSlab(), since nothing
        # else will commit it. Any remaining opts are passed to the slab.
        opts.setdefault('map_size', SLAB_MAP_SIZE)

        slab = await s_lmdbslab.Slab.anit(path, readonly=readonly, commitpulse=commitpulse, **opts)
        slab.addResizeCallback(self.checkFreeSpace)
        fini = slab.fini
        if ephemeral:
            fini = slab
        self.onfini(fini)
        return slab

    async def _initCellSlab(self, readonly=False):

        s_common.gendir(self.dirn, 'slabs')

        path = os.path.join(self.dirn, 'slabs', 'cell.lmdb')
        if not os.path.exists(path) and readonly:
            logger.warning('Creating a slab for a readonly cell.')
            _slab = await s_lmdbslab.Slab.anit(path, map_size=SLAB_MAP_SIZE)
            await _slab.fini()

        self.slab = await self._initSlabFile(path, readonly=readonly)

    async def syncCellSlab(self, locked=False):
        '''
        Commit the cell slab after a write made outside of a nexus transaction.

        A cell's slabs are committed only by NexsRoot._eat, so a write which is
        deliberately not a nexus event is durable only once this has run.

        Args:
            locked (bool): Set by a caller which already holds nexslock.

        Notes:
            The commit is made under nexslock because callers run concurrently with
            _eat (the AHA registration loop is a scheduled coro). _eat applies a
            handler before it commits the log entry describing it, so a commit landing
            in that window would make state durable ahead of its log entry - which
            recover() cannot repair and no mirror will receive. Taking the lock the way
            _eat does means the two can never interleave. It is not reentrant, so this
            must not be called from a nexus handler, and a caller already holding it
            must pass locked=True.
        '''
        if self.readonly:
            return

        if locked:
            await self.slab.sync()
            return

        async with self.nexslock:
            await self.slab.sync()

    async def _initCellAuth(self):

        # Add callbacks
        self.on('user:del', self._onUserDelEvnt)
        self.on('user:lock', self._onUserLockEvnt)

        maxusers = self.conf.get('max:users')
        policy = self.conf.get('auth:passwd:policy')

        seed = s_common.guid((self.iden, 'auth'))

        auth = await s_auth.Auth.anit(
            self.slab,
            'auth',
            seed=seed,
            nexsroot=self.getCellNexsRoot(),
            maxusers=maxusers,
            policy=policy
        )

        auth.link(self.dist)

        def finilink():
            auth.unlink(self.dist)

        self.onfini(finilink)

        self.onfini(auth.fini)
        return auth

    def getCellNexsRoot(self):
        # the "cell scope" nexusroot only exists if we are *not* embedded
        # (aka we dont have a self.cellparent)
        if self.cellparent is None:
            return self.nexsroot

    @contextlib.asynccontextmanager
    async def getLocalProxy(self, share=None, user='root'):
        url = self.getLocalUrl(share=share, user=user)
        prox = await s_telepath.openurl(url)
        yield prox

    def getLocalUrl(self, share=None, user='root'):
        url = f'cell://{user}@{self.dirn}'
        if share is not None:
            url = f'{url}:{share}'
        return url

    def _initCellConf(self, conf):
        '''
        Initialize a cell config during __anit__.

        Args:
            conf (s_config.Config, dict): A config object or dictionary.

        Notes:
            This does not pull environment variables or opts.
            This only pulls cell.yaml / cell.mods.yaml data in the event
            we got a dictionary

        Returns:
            s_config.Config: A config object.
        '''
        # if they hand in a dict, assume we are not the main/only one
        if isinstance(conf, dict):
            conf = s_config.Config.getConfFromCell(self, conf=conf)
            path = s_common.genpath(self.dirn, 'cell.yaml')
            conf.setConfFromFile(path)
            mods_path = s_common.genpath(self.dirn, 'cell.mods.yaml')
            conf.setConfFromFile(mods_path, force=True)

        conf.reqConfValid()  # Populate defaults
        return conf

    def _loadCellYaml(self, *path):

        path = os.path.join(self.dirn, *path)

        if os.path.isfile(path):
            logger.debug('Loading file from [%s]', path)
            return s_common.yamlload(path)

        return {}

    def _hasEasyPerm(self, item, user, level):

        if level > PERM_ADMIN or level < PERM_DENY:
            raise s_exc.BadArg(mesg=f'Invalid permission level: {level} (must be <= 3 and >= 0)')

        if user.isAdmin():
            return True

        userlevel = item['permissions']['users'].get(user.iden)
        if userlevel is not None:
            if userlevel == 0:
                return False
            elif userlevel >= level:
                return True

        roleperms = item['permissions']['roles']
        for role in user.getRoles():
            rolelevel = roleperms.get(role.iden)
            if rolelevel is not None:
                if rolelevel == 0:
                    return False
                elif rolelevel >= level:
                    return True

        default = item['permissions'].get('default', PERM_READ)
        if level <= default:
            return True

        return False

    def _reqEasyPerm(self, item, user, level, mesg=None):
        '''
        Require the user (or an assigned role) to have the given permission
        level on the specified item. The item must implement the "easy perm"
        convention by having a key named "permissions" which adheres to the
        easyPermSchema definition.

        NOTE: By default a user will only be denied read access if they
              (or an assigned role) has PERM_DENY assigned.
        '''
        if self._hasEasyPerm(item, user, level):
            return

        if mesg is None:
            permname = permnames.get(level)
            mesg = f'User ({user.name}) has insufficient permissions (requires: {permname}).'

        raise s_exc.AuthDeny(mesg=mesg, user=user.iden, username=user.name)

    async def _setEasyPerm(self, item, scope, iden, level):
        '''
        Set a user or role permission level within an object that uses the "easy perm"
        convention. If level is None, permissions are removed.
        '''
        if scope not in ('users', 'roles'):
            raise s_exc.BadArg(mesg=f'Invalid permissions scope: {scope} (must be "users" or "roles")')

        if level is not None and (level > PERM_ADMIN or level < PERM_DENY):
            raise s_exc.BadArg(mesg=f'Invalid permission level: {level} (must be <= 3 and >= 0, or None)')

        if scope == 'users':
            await self.auth.reqUser(iden)

        elif scope == 'roles':
            await self.auth.reqRole(iden)

        perms = item['permissions'].get(scope)
        if level is None:
            perms.pop(iden, None)
        else:
            perms[iden] = level

    def _initEasyPerm(self, item, default=PERM_READ):
        '''
        Ensure that the given object has populated the "easy perm" convention.
        '''
        if default > PERM_ADMIN or default < PERM_DENY:
            mesg = f'Invalid permission level: {default} (must be <= {PERM_ADMIN} and >= {PERM_DENY})'
            raise s_exc.BadArg(mesg=mesg)

        item.setdefault('permissions', {})
        item['permissions'].setdefault('users', {})
        item['permissions'].setdefault('roles', {})
        item['permissions'].setdefault('default', default)

    async def getTeleApi(self, link, mesg, path):

        # if auth is disabled or it's a unix socket, they're root.
        if link.get('unix'):
            name = 'root'
            auth = mesg[1].get('auth')
            if auth is not None:
                name, info = auth

            # By design, unix sockets can auth as any user.
            user = await self.auth.getUserByName(name)
            if user is None:
                raise s_exc.NoSuchUser(username=name, mesg=f'No such user: {name}.')

        else:
            user = await self._getCellUser(link, mesg)

        return await self.getCellApi(link, user, path)

    async def getCellApi(self, link, user, path):
        '''
        Get an instance of the telepath Client object for a given user, link and path.

        Args:
            link (s_link.Link): The link object.
            user (s_auth.User): The heavy user object.
            path (str): The path requested.

        Notes:
           This defaults to the self.cellapi class. Implementors may override the
           default class attribute for cellapi to share a different interface.

        Returns:
            object: The shared object for this cell.
        '''
        return await self.cellapi.anit(self, link, user)

    def getLogExtra(self, **kwargs):
        '''
        Get an extra dictionary for structured logging which can be used as a extra argument for loggers.

        Args:
            **kwargs: Additional key/value items to add to the log.

        Returns:
            Dict: A dictionary
        '''
        extra = s_logging.getLogExtra(**kwargs)
        if self.ahasvcname:
            extra['loginfo']['service'] = self.ahasvcname
        return extra

    def getLogConf(self):
        logconf = s_logging.getLogConf()
        if self.ahasvcname is not None:
            logconf['loginfo']['service'] = self.ahasvcname
        return logconf

    def modCellConf(self, conf):
        '''
        Modify the Cell's ondisk configuration overrides file and runtime configuration.

        Args:
            conf (dict): A dictionary of items to set.

        Notes:
            This does require the data being set to be schema valid.

        Returns:
            None.
        '''
        for key, valu in conf.items():
            self.conf.reqKeyValid(key, valu)
            logger.info(f'Setting cell config override for [{key}]')

        self.conf.update(conf)
        s_common.yamlmod(conf, self.dirn, 'cell.mods.yaml')

    def popCellConf(self, name):
        '''
        Remove a key from the Cell's ondisk configuration overrides file and
        runtime configuration.

        Args:
            name (str): Name of the value to remove.

        Notes:

            This does **not** modify the cell.yaml file.
            This does re-validate the configuration after removing the value,
            so if the value removed had a default populated by schema, that
            default would be reset.

        Returns:
            None
        '''
        self.conf.pop(name, None)
        self.conf.reqConfValid()
        s_common.yamlpop(name, self.dirn, 'cell.mods.yaml')
        logger.info(f'Removed cell config override for [{name}]')

    @classmethod
    def getCellType(cls):
        '''
        The type reported in cell info and used for host cert names and AHA service type identification.

        Notes:
            This defaults to using the class local celltype value; if None, it defaults to the
            lower-cased class name. This value should be directly set by implementors to have
            a stable value for production services.

        Returns:
            str: The cell name.
        '''
        if cls.celltype is not None:
            return cls.celltype

        return cls.__name__.lower()

    @classmethod
    def getEnvPrefix(cls):
        '''Get a list of envar prefixes for config resolution.'''
        return (f'SYN_{cls.__name__.upper()}', )

    @classmethod
    def _getUserAgentProd(cls):
        '''
        Return the product token used in this cell type's default outbound HTTP User-Agent.

        Notes:
            If USER_AGENT_PROD is set, it is returned verbatim. Otherwise the
            token is USER_AGENT_PREFIX joined with the capitalized,
            non-alphanumeric-stripped segments of getCellType() -- so a
            celltype like "foo:bar" becomes "Foo-Bar",
            since ":" is not a valid HTTP header token character. A
            getCellType() override that returns None (some boot-time gates,
            e.g. _bootCellProvMcast(), treat that as "opt out of type-based
            behavior") falls back to the class name, same as getCellType()
            itself does for an unset celltype.

        Returns:
            str: The product token, e.g. "Synapse-Cortex".
        '''
        if cls.USER_AGENT_PROD is not None:
            return cls.USER_AGENT_PROD

        celltype = cls.getCellType()
        if celltype is None:
            celltype = cls.__name__.lower()

        parts = [part.capitalize() for part in regex.split(r'[^a-zA-Z0-9]+', celltype) if part]
        return '-'.join([cls.USER_AGENT_PREFIX] + parts)

    @classmethod
    def getDefaultUserAgent(cls):
        '''
        Return this cell type's default outbound HTTP User-Agent string.

        Notes:
            This is a classmethod (rather than reading self._useragent)
            because _initBootRestore() runs before any Cell instance exists.
            Use the instance method getUserAgent() at all normal call sites.

        Returns:
            str: The default User-Agent, e.g. "Synapse-Cortex/3.1.0 (Synapse/3.1.0; https://vertex.link)".
        '''
        return s_httpclient.getUserAgent(cls._getUserAgentProd(), cls.VERSION)

    def getUserAgent(self):
        '''
        Return this cell's default outbound HTTP User-Agent string.

        Returns:
            str: The default User-Agent to set on outbound HTTP(S) requests this cell makes.
        '''
        return self._useragent

    def getCellIden(self):
        return self.iden

    async def getCellRunId(self):
        return self.runid

    @classmethod
    def initCellConf(cls, conf=None):
        '''
        Create a Config object for the Cell.

        Args:
            conf (s_config.Config): An optional config structure. This has _opts_data taken from it.

        Notes:
            The Config object has a `envar_prefix` set according to the results of `cls.getEnvPrefix()`.

        Returns:
            s_config.Config: A Config helper object.
        '''
        prefixes = cls.getEnvPrefix()
        schema = s_config.getJsSchema(cls.confbase, cls.confdefs)
        config = s_config.Config(schema, envar_prefixes=prefixes)
        if conf:
            config._opts_data = conf._opts_data
        return config

    @classmethod
    def getArgParser(cls, conf=None):
        '''
        Get an `argparse.ArgumentParser` for the Cell.

        Args:
            conf (s_config.Config): Optional, a Config object which

        Notes:
            Boot time configuration data is placed in the argument group called `config`.
            This adds default `dirn`, `--telepath`, `--https` and `--name` arguements to the argparser instance.
            Configuration values which have the `hideconf` or `hidecmdl` value set to True are not added to the
            argparser instance.

        Returns:
            argparse.ArgumentParser: A ArgumentParser for the Cell.
        '''

        name = cls.getCellType()
        prefix = cls.getEnvPrefix()[0]

        pars = argparse.ArgumentParser(prog=name)
        pars.add_argument('dirn', help=f'The storage directory for the {name} service.')

        pars.add_argument('--log-level', default='INFO', choices=list(s_const.LOG_LEVEL_CHOICES.keys()),
                          help='Specify the Python logging log level.', type=str.upper)
        pars.add_argument('--structured-logging', default=False, action='store_true',
                          help='Use structured logging.')

        telendef = None
        telepdef = 'tcp://0.0.0.0:27492'
        httpsdef = 4443
        telenvar = '_'.join((prefix, 'NAME'))
        telepvar = '_'.join((prefix, 'TELEPATH'))
        httpsvar = '_'.join((prefix, 'HTTPS'))
        telen = os.getenv(telenvar, telendef)
        telep = os.getenv(telepvar, telepdef)
        https = os.getenv(httpsvar, httpsdef)

        pars.add_argument('--telepath', default=telep, type=str,
                          help=f'The telepath URL to listen on. This defaults to {telepdef}, and may be '
                               f'also be overridden by the {telepvar} environment variable.')
        pars.add_argument('--https', default=https, type=int,
                          help=f'The port to bind for the HTTPS/REST API. This defaults to {httpsdef}, '
                               f'and may be also be overridden by the {httpsvar} environment variable.')
        pars.add_argument('--name', type=str, default=telen,
                          help=f'The (optional) additional name to share the {name} as. This defaults to '
                               f'{telendef}, and may be also be overridden by the {telenvar} environment'
                               f' variable.')

        if conf is not None:
            args = conf.getArgParseArgs()
            if args:
                pgrp = pars.add_argument_group('config', 'Configuration arguments.')
                for (argname, arginfo) in args:
                    pgrp.add_argument(argname, **arginfo)

        return pars

    async def _initCellBoot(self):
        # NOTE: best hook point for custom provisioning

        await self._bootCellProvMcast()

        isok, pnfo = await self._bootCellProv()

        # if we have already booted once we do not bootstrap from an upstream.
        if os.path.isfile(s_common.genpath(self.dirn, 'cell.guid')):
            return

        async with s_telepath.loadTeleCell(self.dirn):

            # resolve the upstream to bootstrap from: an explicit parent, or the
            # current leader for our service type if a leadership term exists.
            murl = await self._getBootParentUrl()

            # provisioning was configured ( aha:provision set ) but could not
            # proceed - e.g. the provision URL has already been consumed. with no
            # local cell.guid this is an invalid state, not a fresh first-leader
            # boot, even when there is no upstream to bootstrap from.
            if not isok and self.conf.get('aha:provision') is not None:
                mesg = 'Service has been configured to bootstrap via AHA provisioning, but has entered into an ' \
                       'invalid state. This may have been caused by manipulation of the service storage or an ' \
                       f'error during a backup / restore operation. {pnfo.get("mesg")}'
                raise s_exc.FatalErr(mesg=mesg)

            if murl is None:
                # no upstream to bootstrap from: we are the first leader.
                return

            if not isok:
                # The way that we get to this requires the following states to be true:
                # 1. self.dirn/cell.guid file is NOT present in the service directory.
                # 2. an upstream to bootstrap from is present.
                # 3. aha:provision config is not set OR the aha:provision guid matches the self.dirn/prov.done file.
                mesg = 'Service has been configured to boot from an upstream leader, but has entered into an invalid ' \
                       'state. This may have been caused by manipulation of the service storage or an error during a ' \
                       f'backup / restore operation. {pnfo.get("mesg")}'
                raise s_exc.FatalErr(mesg=mesg)

            await self._bootCellMirror(murl, pnfo)

    async def _bootCellProvMcast(self):
        # On an inaugural boot with SYN_PROVISION_SECRET set and no explicit
        # aha:provision URL, discover AHA via encrypted multicast and adopt the
        # provisioning URL it mints. All cert/conf handling then proceeds via
        # the normal _bootCellProv() path. Setting the secret is itself a
        # declaration that AHA must provision us, so we retry discovery
        # indefinitely ( logging a warning roughly every PROV_FOLLOWER_WARN_TIMEOUT
        # seconds ) rather than ever booting un-provisioned. SYN_PROVISION_FOLLOWER
        # only governs the later parent-resolution step, not this one.

        celltype = self.getCellType()
        if celltype is None:
            return

        if self.conf.get('aha:provision') is not None:
            return

        secret = os.environ.get('SYN_PROVISION_SECRET')
        if secret is None:
            return

        if os.path.isfile(s_common.genpath(self.dirn, 'cell.guid')):
            return

        logger.info(f'Attempting AHA provisioning discovery for service type {celltype}.')

        mesg = {'type': 'service', 'data': {'type': celltype}}

        warnmesg = f'AHA provisioning discovery received no response for service type ' \
                   f'{celltype}; waiting for the AHA service to appear.'

        lastwarn = s_common.now()

        # NOTE: this runs during _initCellBoot, before Base.__anit__ sets
        # self.isfini, so this loop cannot use 'while not self.isfini'.
        while True:

            data = await self._runProvMcastDiscover(mesg)
            if data is not None:
                break

            lastwarn = self._logFollowerWait(lastwarn, warnmesg)

        self.conf['aha:provision'] = data.get('url')
        logger.info('AHA provisioning discovery succeeded.')

    async def _runProvMcastDiscover(self, mesg):
        # Send an encrypted multicast provisioning discovery request and return the
        # response data dict ( containing the minted provisioning url ), or None if
        # no response was received. SYN_PROVISION_SECRET must be set. When
        # SYN_PROVISION_HOST is set the request is unicast to that AHA host instead
        # of multicast ( for services which do not share AHA's broadcast domain ).
        secret = os.environ.get('SYN_PROVISION_SECRET')

        key = s_provision.deriveKey(secret)

        s_schemas.reqValidProvRequest(mesg)

        host = os.environ.get('SYN_PROVISION_HOST')

        addr = None
        if host is not None:
            addr = (host, s_provision.DEFAULT_MCAST_PORT)

        async with await s_provision.ProvCast.anit(key, s_provision.DEFAULT_MCAST_PORT,
                                                   group=s_provision.DEFAULT_MCAST_GROUP) as cast:

            for _ in range(s_provision.MCAST_ATTEMPTS):

                cast.send(mesg, addr)

                resp = await self._waitProvMcastResp(cast)
                if resp is None:
                    continue

                # the response data is an ( ok, data ) retn tuple; result() raises
                # the reconstructed exception on an error response
                data = s_common.result(resp.get('data'))

                if data.get('url') is None: # pragma: no cover
                    continue

                return data

        return None

    async def _waitProvMcastResp(self, cast):

        async def wait():

            # NOTE: reachable during _initCellBoot, before self.isfini exists.
            while True:

                item = await cast.recv()
                if item is None: # pragma: no cover
                    continue

                mesg, addr = item

                try:
                    s_schemas.reqValidProvResponse(mesg)
                except s_exc.SchemaViolation: # pragma: no cover
                    continue

                return mesg

        try:
            return await asyncio.wait_for(wait(), timeout=s_provision.MCAST_TIMEOUT)
        except asyncio.TimeoutError:
            return None

    @classmethod
    async def _initBootRestore(cls, dirn):

        env = 'SYN_RESTORE_HTTPS_URL'
        rurl = os.getenv(env, None)

        if rurl is None:
            return

        dirn = s_common.gendir(dirn)

        # restore.done - Allow an existing URL to be left in the configuration
        # for a service without issues.
        doneiden = None

        donepath = s_common.genpath(dirn, 'restore.done')
        if os.path.isfile(donepath):
            with s_common.genfile(donepath) as fd:
                doneiden = fd.read().decode().strip()

        rurliden = s_common.guid(rurl)

        if doneiden == rurliden:
            logger.warning(f'restore.done matched value from {env}. It is recommended to remove the {env} value.')
            return

        clean_url = s_urlhelp.sanitizeUrl(rurl).rsplit('?', 1)[0]
        logger.warning(f'Restoring {cls.getCellType()} from {env}={clean_url}')

        # First we clear any files out of the directory though. This avoids the possibility
        # of a restore that is potentially mixed.
        efiles = os.listdir(dirn)
        for fn in efiles:
            fp = os.path.join(dirn, fn)

            if os.path.isfile(fp):
                logger.warning(f'Removing existing file: {fp}')
                os.unlink(fp)
                continue

            if os.path.isdir(fp):
                logger.warning(f'Removing existing directory: {fp}')
                shutil.rmtree(fp)
                continue

            logger.warning(f'Unhandled existing file: {fp}')  # pragma: no cover

        # Setup get args
        insecure_marker = 'https+insecure://'
        kwargs = {}
        if rurl.startswith(insecure_marker):
            logger.warning('Disabling SSL verification for restore request.')
            kwargs['ssl'] = False
            rurl = 'https://' + rurl[len(insecure_marker):]

        tmppath = s_common.gendir(dirn, 'tmp')
        zippath = s_common.genpath(tmppath, f'restore_{rurliden}.zip')

        try:

            with s_common.genfile(zippath) as fd:
                # Leave a 60 second timeout check for the connection and reads.
                # Disable total timeout
                timeout = aiohttp.client.ClientTimeout(
                    total=None,
                    connect=60,
                    sock_read=60,
                    sock_connect=60,
                )
                sesshdrs = {'User-Agent': cls.getDefaultUserAgent()}
                async with aiohttp.client.ClientSession(timeout=timeout, headers=sesshdrs) as sess:
                    async with sess.get(rurl, **kwargs) as resp:
                        resp.raise_for_status()

                        content_length = int(resp.headers.get('content-length', 0))
                        if content_length > 100:
                            logger.warning(f'Downloading {content_length / s_const.megabyte:.3f} MB of data.')
                            pvals = [int((content_length * 0.01) * i) for i in range(1, 100)]
                        else:  # pragma: no cover
                            logger.warning(f'Odd content-length encountered: {content_length}')
                            pvals = []

                        csize = s_const.kibibyte * 64  # default read chunksize for ClientSession
                        tsize = 0

                        async for chunk in resp.content.iter_chunked(csize):
                            fd.write(chunk)

                            tsize = tsize + len(chunk)
                            if pvals and tsize > pvals[0]:
                                pvals.pop(0)
                                percentage = (tsize / content_length) * 100
                                logger.warning(f'Downloaded {tsize / s_const.megabyte:.3f} MB, {percentage:.3f}%')

            logger.warning(f'Extracting {zippath} to {dirn}')

            with zipfile.ZipFile(zippath) as zf:
                for zinfo in zf.infolist():
                    # strip the leading 'backup/' archive-root component
                    zinfo.filename = zinfo.filename.split('/', 1)[1]
                    logger.warning(f'Extracting {zinfo.filename}')
                    zf.extract(zinfo, dirn)

            # and record the rurliden
            with s_common.genfile(donepath) as fd:
                fd.truncate(0)
                fd.seek(0)
                fd.write(rurliden.encode())

        except asyncio.CancelledError:  # pragma: no cover
            raise

        except Exception:  # pragma: no cover
            logger.exception('Failed to restore cell from URL.')
            raise

        else:
            logger.warning('Restored service from URL')
            return

        finally:
            if os.path.isfile(zippath):
                os.unlink(zippath)

    async def _bootCellProv(self):

        provurl = self.conf.get('aha:provision')
        if provurl is None:
            return False, {'mesg': 'No aha:provision configuration has been provided to allow the service to '
                                   'bootstrap via AHA.'}

        doneiden = None

        donepath = s_common.genpath(self.dirn, 'prov.done')
        if os.path.isfile(donepath):
            with s_common.genfile(donepath) as fd:
                doneiden = fd.read().decode().strip()

        urlinfo = s_telepath.chopurl(provurl)
        providen = urlinfo.get('path').strip('/')

        if doneiden == providen:
            return False, {'mesg': f'The aha:provision URL guid matches the service prov.done guid, '
                                   f'aha:provision={provurl}'}

        logger.info(f'Provisioning {self.getCellType()} from AHA service.')

        certdir = s_certdir.CertDir(path=(s_common.gendir(self.dirn, 'certs'),))

        async with await s_telepath.openurl(provurl) as prov:

            provinfo = await prov.getProvInfo()
            provconf = provinfo.get('conf', {})

            ahaname = provconf.get('aha:name')
            ahanetw = provconf.get('aha:network')

            _crt = certdir.getCaCertPath(ahanetw)
            if _crt:
                logger.debug(f'Removing existing CA crt: {_crt}')
                os.unlink(_crt)
            certdir.saveCaCertByts(await prov.getCaCert())

            await self._bootProvConf(provconf)

            hostname = f'{ahaname}.{ahanetw}'
            _crt = certdir.getHostCertPath(hostname)
            if _crt:
                logger.debug(f'Removing existing host crt {_crt}')
                os.unlink(_crt)
            _kp = certdir.getHostKeyPath(hostname)
            if _kp:
                logger.debug(f'Removing existing host key {_kp}')
                os.unlink(_kp)
            _csr = certdir.getHostCsrPath(hostname)
            if _csr:
                logger.debug(f'Removing existing host csr {_csr}')
                os.unlink(_csr)
            hostcsr = certdir.genHostCsr(hostname)
            certdir.saveHostCertByts(await prov.signHostCsr(hostcsr))
            certdir.delHostCsr(hostname)

            userfull = f'root@{ahanetw}'
            _crt = certdir.getUserCertPath(userfull)
            if _crt:
                logger.debug(f'Removing existing user crt {_crt}')
                os.unlink(_crt)
            _kp = certdir.getUserKeyPath(userfull)
            if _kp:
                logger.debug(f'Removing existing user key {_kp}')
                os.unlink(_kp)
            _csr = certdir.getUserCsrPath(userfull)
            if _csr:
                logger.debug(f'Removing existing user csr {_csr}')
                os.unlink(_csr)
            usercsr = certdir.genUserCsr(userfull)
            certdir.saveUserCertByts(await prov.signUserCsr(usercsr))
            certdir.delUserCsr(userfull)

        with s_common.genfile(self.dirn, 'prov.done') as fd:
            fd.write(providen.encode())

        logger.info(f'Done provisioning {self.getCellType()} AHA service.')

        return True, {'conf': provconf, 'iden': providen}

    async def _bootProvConf(self, provconf):
        '''
        Get a configuration object for booting the cell from a AHA configuration.

        Args:
            provconf (dict): A dictionary containing provisioning config data from AHA.

        Notes:
            The cell.yaml will have the "parent" key removed from it.
            The cell.yaml will be modified with data from provconf.
            The cell.mods.yaml will have the "parent" key removed from it.
            The cell.mods.yaml will have any keys in the prov conf removed from it.
            This sets the runtime configuration as well.

        Returns:
            s_config.Config: The new config object to be used.
        '''
        # replace our runtime config with the updated config with provconf data
        new_conf = self.initCellConf(self.conf)

        # Load any opts we have and environment variables.
        new_conf.setConfFromOpts()

        new_conf.setConfFromEnvs()

        # Validate provconf, and insert it into cell.yaml
        for name, valu in provconf.items():
            new_conf.reqKeyValid(name, valu)

        cell_path = s_common.genpath(self.dirn, 'cell.yaml')

        # Slice the parent option out of the cell.yaml file. This avoids
        # a situation where restoring a backup from a cell which was provisioned
        # with an explicit parent is then provisioned as a leader and then has an
        # extra cell config value which conflicts with the new provconf.
        s_common.yamlpop('parent', cell_path)

        # Inject the provconf value into the cell configuration
        s_common.yamlmod(provconf, cell_path)

        # load cell.yaml, still preferring actual config data from opts/envs.
        new_conf.setConfFromFile(cell_path)

        # Remove any keys from overrides that were set from provconf
        # then load the file
        mods_path = s_common.genpath(self.dirn, 'cell.mods.yaml')
        for key in provconf:
            s_common.yamlpop(key, mods_path)

        # Slice the parent option out of the cell.mods.yaml file. This avoids
        # a situation where restoring a backup from a cell which was demoted
        # from a leader to a follower has a config value which conflicts with
        # the new provconf.
        s_common.yamlpop('parent', mods_path)

        new_conf.setConfFromFile(mods_path, force=True)

        # Ensure defaults are set
        new_conf.reqConfValid()
        self.conf = new_conf
        return new_conf

    async def _getBootParentUrl(self):
        '''
        Return the upstream telepath URL to bootstrap ( clone ) from on first
        boot, or None if we should boot fresh as the first leader.

        NOTE: this must be called within a loadTeleCell() context so that
              aha:// URLs may be resolved.
        '''
        # an explicit parent means we bootstrap from it.
        parent = self.conf.get('parent')
        if parent is not None:
            return parent

        # SYN_PROVISION_FOLLOWER declares that a leader of our service type already
        # exists and that we must clone from it rather than ever booting fresh.
        follower = s_common.envbool('SYN_PROVISION_FOLLOWER')

        # a fresh service under AHA bootstraps from the current leader if there
        # is an online leader registered for its service type.
        ahaurls = self.conf.get('aha:servers')
        if not ahaurls:
            if follower:
                mesg = 'SYN_PROVISION_FOLLOWER is set but no aha:servers are configured to locate a leader.'
                raise s_exc.FatalErr(mesg=mesg)

            return None

        # a follower assumes a leader exists: wait ( indefinitely ) for one to
        # register and clone from it rather than ever booting fresh.
        if follower:
            return await self._waitFollowerParentUrl(ahaurls)

        svcdef = await self._getBootAhaSvcByType(ahaurls)

        # no online leader ( we are the first of our type ): boot fresh.
        if svcdef is None:
            return None

        return f'aha://{self.getCellType()}...'

    async def _getBootAhaSvcByType(self, ahaurls):
        # any AHA server can answer, so try each in turn and raise the last
        # error only when none of them are reachable.
        celltype = self.getCellType()

        err = None
        for ahaurl in ahaurls:

            try:
                async with await s_telepath.openurl(ahaurl) as ahaproxy:
                    return await ahaproxy.getAhaSvcByType(celltype)

            except Exception as e:
                surl = s_urlhelp.sanitizeUrl(ahaurl)
                logger.warning(f'Unable to query AHA server {surl} for service type {celltype}: {e}')
                err = e

        raise err

    async def _waitFollowerParentUrl(self, ahaurls):
        # SYN_PROVISION_FOLLOWER: assume a leader of our service type exists. Poll
        # AHA indefinitely until one registers, cycling through the aha:servers on
        # error and logging a warning roughly every PROV_FOLLOWER_WARN_TIMEOUT
        # seconds while it remains unresolved.
        celltype = self.getCellType()

        warnmesg = f'SYN_PROVISION_FOLLOWER is set but no leader has registered for service ' \
                   f'type {celltype}; waiting for a leader to appear.'

        lastwarn = s_common.now()

        # NOTE: this runs during _initCellBoot, before Base.__anit__ sets
        # self.isfini, so these loops cannot use 'while not self.isfini' /
        # self.waitfini().
        for ahaurl in itertools.cycle(ahaurls):

            try:
                async with await s_telepath.openurl(ahaurl) as ahaproxy:

                    while True:

                        svcdef = await ahaproxy.getAhaSvcByType(celltype)
                        if svcdef is not None:
                            return f'aha://{celltype}...'

                        lastwarn = self._logFollowerWait(lastwarn, warnmesg)
                        await asyncio.sleep(PROV_FOLLOWER_WAIT_INTERVAL)

            except Exception as e:
                surl = s_urlhelp.sanitizeUrl(ahaurl)
                logger.debug(f'SYN_PROVISION_FOLLOWER wait error for service type {celltype} on {surl}: {e}')
                lastwarn = self._logFollowerWait(lastwarn, warnmesg)
                await asyncio.sleep(PROV_FOLLOWER_WAIT_INTERVAL)

    def _logFollowerWait(self, lastwarn, warnmesg):
        # log warnmesg at warning level if at least PROV_FOLLOWER_WARN_TIMEOUT
        # seconds have elapsed since lastwarn, returning the new anchor time.
        now = s_common.now()
        if now - lastwarn >= PROV_FOLLOWER_WARN_TIMEOUT * s_const.second:
            logger.warning(warnmesg)
            return now

        return lastwarn

    async def readyToMirror(self):
        if not self.conf.get('nexslog:en'):
            self.modCellConf({'nexslog:en': True})
            await self.nexsroot.enNexsLog()
            await self.sync()

    async def _initCloneCell(self, proxy):

        zippath = s_common.genpath(self.dirn, 'tmp', 'bootstrap.zip')
        try:

                await proxy.readyToMirror()
                with s_common.genfile(zippath) as fd:
                    async for mtyp, minfo in proxy.initBackupStream():
                        if mtyp == 'data':
                            fd.write(minfo)
                            continue

                        if mtyp == 'err':
                            mesg = minfo.get('errmsg', 'backup stream error')
                            raise s_exc.SynErr(mesg=f'Error bootstrapping mirror backup: {mesg}')

                with zipfile.ZipFile(zippath) as zf:
                    for zinfo in zf.infolist():
                        # strip the leading 'backup/' archive-root component
                        zinfo.filename = zinfo.filename.split('/', 1)[1]
                        zf.extract(zinfo, self.dirn)

        finally:

            if os.path.isfile(zippath):
                os.unlink(zippath)

    async def _bootCellMirror(self, murl, pnfo):
        # this function must assume almost nothing is initialized
        # but that's ok since it will only run rarely.
        # It assumes it has a tuple of (provisioning configuration, provisioning iden) available
        provconf, providen = pnfo.get('conf'), pnfo.get('iden')

        logger.warning(f'Bootstrap mirror from: {murl} (this could take a while!)')

        async with await s_telepath.openurl(murl) as proxy:
            await self._initCloneCell(proxy)

        # Remove aha:provision from cell.yaml if it exists and the iden differs.
        mnfo = s_common.yamlload(self.dirn, 'cell.yaml')
        if mnfo:
            provurl = mnfo.get('aha:provision', None)
            if provurl:
                murlinfo = s_telepath.chopurl(provurl)
                miden = murlinfo.get('path').strip('/')
                if miden != providen:
                    s_common.yamlpop('aha:provision', self.dirn, 'cell.yaml')
                    logger.debug('Removed aha:provision from cell.yaml')

        await self._bootProvConf(provconf)

        # Overwrite the prov.done file that may have come from
        # the upstream backup.
        with s_common.genfile(self.dirn, 'prov.done') as fd:
            fd.truncate(0)
            fd.write(providen.encode())

        logger.warning(f'Bootstrap mirror from: {murl} DONE!')

    async def getMirrorUrls(self):

        if self.ahaclient is None:
            raise s_exc.BadConfValu(mesg='Enumerating mirror URLs is only supported when AHA is configured')

        await self.ahaclient.waitready()

        # mirror enumeration must be authoritative, so query the AHA server
        # directly rather than the eventually-consistent topo cache.
        proxy = await self.ahaclient.proxy(timeout=5)
        mirrors = await proxy.getAhaSvcMirrors(self.ahasvcname)
        if mirrors is None:
            mesg = 'Service must be configured with AHA to enumerate mirror URLs'
            raise s_exc.NoSuchName(mesg=mesg, name=self.ahasvcname)

        return [f'aha://{svcentry["name"]}' for svcentry in mirrors]

    @classmethod
    async def initFromArgv(cls, argv):
        '''
        Cell launcher which does automatic argument parsing, environment variable resolution and Cell creation.

        Args:
            argv (list): A list of command line arguments to launch the Cell with.

        Notes:
            This does the following items:
                - Create a Config object from the Cell class.
                - Creates an Argument Parser from the Cell class and Config object.
                - Parses the provided arguments.
                - Loads configuration data from the parsed options and environment variables.
                - Sets logging for the process.
                - Creates the Cell from the Cell Ctor.
                - Adds a Telepath listener, HTTPs port listeners and Telepath share names.
                - Returns the Cell.

        Returns:
            Cell: This returns an instance of the Cell.
        '''

        conf = cls.initCellConf()
        pars = cls.getArgParser(conf=conf)

        opts = pars.parse_args(argv)
        path = s_common.genpath(opts.dirn, 'cell.yaml')
        mods_path = s_common.genpath(opts.dirn, 'cell.mods.yaml')

        logconf = s_logging.setup()

        levelrepr = s_const.LOG_LEVEL_INVERSE_CHOICES.get(logconf.get('level'))
        logger.info(f'log level set to {levelrepr}')

        svcvers = cls.VERSION
        svctype = cls.getCellType()
        synvers = s_version.version

        extra = s_logging.getLogExtra(svctype=svctype, svcvers=svcvers, synvers=synvers)
        logger.info(f'Starting {svctype} version {svcvers}, Synapse version: {synvers}', extra=extra)

        await cls._initBootRestore(opts.dirn)

        try:
            conf.setConfFromOpts(opts)
            conf.setConfFromEnvs()
            conf.setConfFromFile(path)
            conf.setConfFromFile(mods_path, force=True)
        except:
            logger.exception('Error while bootstrapping cell config.')
            raise

        s_processpool._setPoolLogging(logconf)

        try:
            cell = await cls.anit(opts.dirn, conf=conf)
        except:
            logger.exception(f'Error starting cell at {opts.dirn}')
            raise

        try:

            turl = cell._getDmonListen()
            if turl is None:
                turl = opts.telepath
                await cell.dmon.listen(turl)

            logger.info(f'...{cell.getCellType()} API (telepath): {turl}')

            if 'https:port' not in cell.conf:
                await cell.addHttpsPort(opts.https)
                logger.info(f'...{cell.getCellType()} API (https): {opts.https}')
            else:
                port = cell.conf.get('https:port')
                if port is None:
                    logger.info(f'...{cell.getCellType()} API (https): disabled')
                else:
                    logger.info(f'...{cell.getCellType()} API (https): {port}')

            if opts.name is not None:
                cell.dmon.share(opts.name, cell)
                logger.info(f'...{cell.getCellType()} API (telepath name): {opts.name}')

        except (asyncio.CancelledError, Exception):
            await cell.fini()
            raise

        return cell

    @classmethod
    async def execmain(cls, argv):
        '''
        The main entry point for running the Cell as an application.

        Args:
            argv (list): A list of command line arguments to launch the Cell with.

        Notes:
            This coroutine waits until the Cell is fini'd or a SIGINT/SIGTERM signal is sent to the process.

        Returns:
            None.
        '''
        cell = await cls.initFromArgv(argv)

        await cell.main()

    async def _getCellUser(self, link, mesg):

        # check for a TLS client cert
        username = link.getTlsPeerCn()
        if username is not None:

            if username.find('@') != -1:
                userpart, hostpart = username.split('@', 1)
                if hostpart == self.conf.get('aha:network'):
                    user = await self.auth.getUserByName(userpart)
                    if user is not None:
                        if user.isLocked():
                            raise s_exc.AuthDeny(mesg=f'User ({userpart}) is locked.', user=user.iden, username=userpart)
                        return user

            user = await self.auth.getUserByName(username)
            if user is not None:
                if user.isLocked():
                    raise s_exc.AuthDeny(mesg=f'User ({username}) is locked.', user=user.iden, username=username)
                return user

            raise s_exc.NoSuchUser(mesg=f'TLS client cert User not found: {username}', username=username)

        auth = mesg[1].get('auth')
        if auth is None:

            anonuser = self.conf.get('auth:anon')
            if anonuser is None:
                raise s_exc.AuthDeny(mesg=f'Unable to find cell user ({anonuser})')

            user = await self.auth.getUserByName(anonuser)
            if user is None:
                raise s_exc.AuthDeny(mesg=f'Anon user ({anonuser}) is not found.', username=anonuser)

            if user.isLocked():
                raise s_exc.AuthDeny(mesg=f'Anon user ({anonuser}) is locked.', username=anonuser,
                                     user=user.iden)

            return user

        name, info = auth

        user = await self.auth.getUserByName(name)
        if user is None:
            raise s_exc.NoSuchUser(username=name, mesg=f'No such user: {name}.')

        # passwd None always fails...
        passwd = info.get('passwd')

        with s_scope.enter({'user': user}):
            if not await user.tryPasswd(passwd):
                raise s_exc.AuthDeny(mesg='Invalid password', username=user.name, user=user.iden)

        return user

    async def getHealthCheck(self):
        health = s_health.HealthCheck(self.getCellIden())
        for func in self._health_funcs:
            await func(health)
        return health.pack()

    def addHealthFunc(self, func):
        '''Register a callback function to get a HealthCheck object.'''
        self._health_funcs.append(func)

    async def _cellHealth(self, health):
        pass

    async def getDmonSessions(self):
        return await self.dmon.getSessInfo()

    async def iterSlabData(self, name, prefix=''):
        slabkv = self.slab.getSafeKeyVal(name, prefix=prefix, create=False)
        for key, valu in slabkv.items():
            yield key, valu
            await asyncio.sleep(0)

    @s_nexus.Pusher.onPushAuto('sync')
    async def sync(self):
        '''
        no-op mutable for testing purposes.  If I am follower, when this returns, I have received and applied all
        the writes that occurred on the leader before this call.
        '''
        return

    async def ps(self, user):
        isallowed = await self.isUserAllowed(user.iden, ('task', 'get'))

        retn = []
        for task in self.boss.ps():
            if (task.user.iden == user.iden) or isallowed:
                retn.append(task.pack())

        return retn

    def _reqAhaServers(self):
        '''
        Require that AHA servers are configured so this service can locate its
        peer services by service type. Raises s_exc.NeedConfValu if none are set.
        '''
        if self.conf.get('aha:servers') is None:
            mesg = f'{self.getCellType()} requires configured AHA servers to locate peer services by service type.'
            raise s_exc.NeedConfValu(mesg=mesg)

    async def getAhaProxy(self, timeout=None, feats=None):

        if self.ahaclient is None:
            return

        proxy = await self.ahaclient.proxy(timeout=timeout)
        if proxy is None:
            logger.warning('AHA client connection failed.')
            return

        if feats is not None:
            for name, vers in feats:
                if not proxy._hasTeleFeat(name, vers):
                    logger.warning(f'AHA server does not support feature: {name} >= {vers}')
                    return None

        return proxy

    async def callPeerApi(self, todo, timeout=None):
        '''
        Yield responses from our peers via the AHA gather call API.
        '''
        proxy = await self.getAhaProxy(timeout=timeout)
        if proxy is None:
            return

        async for item in proxy.callAhaPeerApi(self.iden, todo, timeout=timeout, skiprun=self.runid):
            yield item

    async def callPeerGenr(self, todo, timeout=None):
        '''
        Yield responses from invoking a generator via the AHA gather API.
        '''
        proxy = await self.getAhaProxy(timeout=timeout)
        if proxy is None:
            return

        async for item in proxy.callAhaPeerGenr(self.iden, todo, timeout=timeout, skiprun=self.runid):
            yield item

    async def getTasks(self, peers=True, timeout=None):

        seen = set()

        for task in self.boss.ps():

            item = task.packv2()
            item['service'] = self.ahasvcname

            seen.add(item['iden'])

            yield item

        if not peers:
            return

        todo = s_common.todo('getTasks', peers=False)
        # we can ignore the yielded aha names because we embed it in the task
        async for (ahasvc, (ok, retn)) in self.callPeerGenr(todo, timeout=timeout):

            if not ok:
                logger.warning(f'getTasks() on {ahasvc} failed: {retn}')
                continue

            if retn['iden'] in seen:
                continue

            seen.add(retn['iden'])

            yield retn

    async def getTask(self, iden, peers=True, timeout=None):

        task = self.boss.get(iden)
        if task is not None:
            item = task.packv2()
            item['service'] = self.ahasvcname
            return item

        if not peers:
            return

        todo = s_common.todo('getTask', iden, peers=False, timeout=timeout)
        async for ahasvc, (ok, retn) in self.callPeerApi(todo, timeout=timeout):

            if not ok: # pragma: no cover
                logger.warning(f'getTask() on {ahasvc} failed: {retn}')
                continue

            if retn is not None:
                return retn

    async def killTask(self, iden, peers=True, timeout=None):

        task = self.boss.get(iden)
        if task is not None:
            await task.kill()
            return True

        if not peers:
            return False

        todo = s_common.todo('killTask', iden, peers=False, timeout=timeout)
        async for ahasvc, (ok, retn) in self.callPeerApi(todo, timeout=timeout):

            if not ok: # pragma: no cover
                logger.warning(f'killTask() on {ahasvc} failed: {retn}')
                continue

            if retn:
                return True

        return False

    async def kill(self, user, iden):
        perm = ('task', 'del')
        isallowed = await self.isUserAllowed(user.iden, perm)

        logger.info(f'User [{user.name}] Requesting task kill: {iden}')
        task = self.boss.get(iden)
        if task is None:
            logger.info(f'Task does not exist: {iden}')
            return False

        if (task.user.iden == user.iden) or isallowed:
            logger.info(f'Killing task: {iden}')
            await task.kill()
            logger.info(f'Task killed: {iden}')
            return True

        perm = '.'.join(perm)
        raise s_exc.AuthDeny(mesg=f'User ({user.name}) must have permission {perm} or own the task',
                             task=iden, user=user.iden, username=user.name, perm=perm)

    async def getCellInfo(self):
        '''
        Return metadata specific for the Cell.

        Notes:
            By default, this function returns information about the base Cell
            implementation, which reflects the base information in the Synapse
            Cell.

            It is expected that implementers override the following Class
            attributes in order to provide meaningful version information:

            `COMMIT`  - A Git Commit
            `VERSION` - A Version string (PEP 440).

        Returns:
            Dict: A Dictionary of metadata.
        '''

        parent = self.getParentUrl()
        if parent is not None:
            parent = s_urlhelp.sanitizeUrl(parent)

        nxfo = await self.nexsroot.getNexsInfo()

        ret = {
            'synapse': {
                'commit': s_version.commit,
                'version': s_version.version,
            },
            'cell': {
                'run': await self.getCellRunId(),
                'type': self.getCellType(),
                'iden': self.getCellIden(),
                'paused': self.paused,
                'active': self.isactive,
                'started': self.startmicros,
                'safemode': self.safemode,
                'commit': self.COMMIT,
                'version': self.VERSION,
                'cellvers': dict(self.cellvers.items()),
                'parent': parent,
                'aha': {
                    'name': self.conf.get('aha:name'),
                    'network': self.conf.get('aha:network'),
                },
                'network': {
                    'https': self.https_listeners,
                },
                'nexus': nxfo,
            },
            'features': self.features,
            'optimized': self._last_optimized,
        }
        return ret

    async def getTeleFeats(self):
        return dict(self.features)

    async def getSystemInfo(self):
        '''
        Get info about the system in which the cell is running

        Returns:
            A dictionary with the following keys.  All size values are in bytes:
                - volsize - Volume where cell is running total space
                - volfree - Volume where cell is running free space
                - cellstarttime - Cell start time in epoch microseconds
                - celluptime - Cell uptime in microseconds
                - cellrealdisk - Cell's use of disk, equivalent to du
                - cellapprdisk - Cell's apparent use of disk, equivalent to ls -l
                - osversion - OS version/architecture
                - pyversion - Python version
                - totalmem - Total memory in the system
                - availmem - Available memory in the system
                - cpucount - Number of CPUs on system
                - tmpdir - The temporary directory interpreted by the Python runtime.
        '''
        uptime = time.monotonic_ns() // 1000 - self.starttime
        disk = shutil.disk_usage(self.dirn)

        myusage, myappusage = s_common.getDirSize(self.dirn)
        totalmem = s_thisplat.getTotalMemory()
        availmem = s_thisplat.getAvailableMemory()
        pyversion = platform.python_version()
        cpucount = multiprocessing.cpu_count()
        sysctls = s_thisplat.getSysctls()
        tmpdir = s_thisplat.getTempDir()

        retn = {
            'volsize': disk.total,             # Volume where cell is running total bytes
            'volfree': disk.free,              # Volume where cell is running free bytes
            'cellstarttime': self.startmicros, # Cell's start time in epoch micros
            'celluptime': uptime,              # Cell's uptime in micros
            'cellrealdisk': myusage,           # Cell's use of disk, equivalent to du
            'cellapprdisk': myappusage,        # Cell's apparent use of disk, equivalent to ls -l
            'osversion': platform.platform(),  # OS version/architecture
            'pyversion': pyversion,            # Python version
            'totalmem': totalmem,              # Total memory in the system
            'availmem': availmem,              # Available memory in the system
            'cpucount': cpucount,              # Number of CPUs on system
            'sysctls': sysctls,                # Performance related sysctls
            'tmpdir': tmpdir,                  # Temporary File / Folder Directory
        }

        return retn

    @contextlib.asynccontextmanager
    async def getSpooledSet(self):
        async with await s_spooled.Set.anit(dirn=self.dirn, cell=self) as sset:
            yield sset

    @contextlib.asynccontextmanager
    async def getSpooledDict(self):
        async with await s_spooled.Dict.anit(dirn=self.dirn, cell=self) as sdict:
            yield sdict

    async def addSignalHandlers(self):
        await s_base.Base.addSignalHandlers(self)

        def sighup():
            logger.info('Caught SIGHUP, running reloadable subsystems.')
            task = asyncio.create_task(self.reload())
            self._syn_signal_tasks.add(task)
            task.add_done_callback(self._syn_signal_tasks.discard)

        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGHUP, sighup)

    def addReloadableSystem(self, name: str, func: callable):
        '''
        Add a reloadable system. This may be dynamically called at at time.

        Args:
            name (str): Name of the system.
            func: The callable for reloading a given system.

        Note:
            Reload functions take no arguments when they are executed.
            Values returned by the reload function must be msgpack friendly.

        Returns:
            None
        '''
        self._reloadfuncs[name] = func

    def getReloadableSystems(self):
        return tuple(self._reloadfuncs.keys())

    async def reload(self, subsystem=None):
        ret = {}
        if subsystem:
            func = self._reloadfuncs.get(subsystem)
            if func is None:
                raise s_exc.NoSuchName(mesg=f'No reload system named {subsystem}',
                                       name=subsystem)
            ret[subsystem] = await self._runReloadFunc(subsystem, func)
        else:
            # Run all funcs
            for (rname, func) in self._reloadfuncs.items():
                ret[rname] = await self._runReloadFunc(rname, func)
        return ret

    async def _runReloadFunc(self, name, func):
        try:
            logger.debug(f'Running cell reload system {name}')
            ret = await s_coro.ornot(func)
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f'Error running reload system {name}')
            return s_common.retnexc(e)
        logger.debug(f'Completed cell reload system {name}')
        return (True, ret)

    async def addUserApiKey(self, useriden, name, duration=None):
        '''
        Add an API key for a user.

        Notes:
            The secret API key is only available once.

        Args:
            useriden (str): User iden value.
            name (str): Name of the API key.
            duration (int or None): Duration of time for the API key to be valid ( in microseconds ).

        Returns:
            tuple: A tuple of the secret API key value and the API key metadata information.
        '''
        user = await self.auth.reqUser(useriden)
        iden, token, shadow = await s_passwd.generateApiKey()
        now = s_common.now()
        kdef = {
            'iden': iden,
            'name': name,
            'user': user.iden,
            'created': now,
            'updated': now,
            'shadow': shadow,
        }

        if duration is not None:
            if duration < 1:
                raise s_exc.BadArg(mesg='Duration must be equal or greater than 1', name='duration')
            kdef['expires'] = now + duration

        kdef = s_schemas.reqValidUserApiKeyDef(kdef)

        await self._push('user:apikey:add', kdef)

        logger.info(f'Created HTTP API key {iden} for {user.name}, {name=}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, iden=iden,
                                                 status='MODIFY'))

        kdef.pop('shadow')
        return token, kdef

    @s_nexus.Pusher.onPush('user:apikey:add', reader=False)
    async def _genUserApiKey(self, kdef):
        iden = s_common.uhex(kdef.get('iden'))
        user = s_common.uhex(kdef.get('user'))
        await self.slab.put(iden, user, db=self.apikeydb)
        lkey = user + b'apikey' + iden
        await self.slab.put(lkey, s_msgpack.en(kdef), db=self.usermetadb)

    async def getUserApiKey(self, iden):
        '''
        Get a user API key via iden.

        Notes:
            This contains the raw value. Callers are responsible for removing the `shadow` key.

        Args:
            iden (str): The key iden.

        Returns:
            dict: The key dictionary; or none.
        '''
        lkey = s_common.uhex(iden)
        user = self.slab.get(lkey, db=self.apikeydb)
        if user is None:
            return None
        buf = self.slab.get(user + b'apikey' + lkey, db=self.usermetadb)
        if buf is None:  # pragma: no cover
            logger.warning(f'Missing API key {iden} from user metadata for {s_common.ehex(user)}')
            return None
        kdef = s_msgpack.un(buf)  # This includes the shadow key
        return kdef

    async def listUserApiKeys(self, useriden):
        '''
        Get all the API keys for a user.

        Args:
            useriden (str): The user iden.

        Returns:
            list: A list of kdef values.
        '''
        user = await self.auth.reqUser(useriden)
        vals = []
        prefix = s_common.uhex(user.iden) + b'apikey'
        for lkey, valu in self.slab.scanByPref(prefix, db=self.usermetadb):
            kdef = s_msgpack.un(valu)
            kdef.pop('shadow')
            vals.append(kdef)
            await asyncio.sleep(0)
        return vals

    async def getApiKeys(self):
        '''
        Get all API keys in the cell.

        Yields:
            tuple: kdef values
        '''
        # yield all users API keys
        for keyiden, useriden in self.slab.scanByFull(db=self.apikeydb):
            lkey = useriden + b'apikey' + keyiden
            valu = self.slab.get(lkey, db=self.usermetadb)
            kdef = s_msgpack.un(valu)
            kdef.pop('shadow')
            yield kdef
            await asyncio.sleep(0)

    async def checkUserApiKey(self, key):
        '''
        Check if a user API key is valid.

        Notes:
            If the key is not valid, the dictionary will contain a `mesg` key.
            If the key is valid, the dictionary will contain the user def in a `udef` key,
            and the key metadata in a `kdef` key.

        Args:
            key (str): The API key to check.

        Returns:
            tuple: Tuple of two items, a boolean if the key is valid and a dictionary.
        '''
        isok, valu = s_passwd.parseApiKey(key)
        if isok is False:
            return False, {'mesg': 'API key is malformed.'}

        iden, secv = valu

        kdef = await self.getUserApiKey(iden)
        if kdef is None:
            return False, {'mesg': f'API key does not exist: {iden}'}

        user = kdef.get('user')
        udef = await self.getUserDef(user)
        if udef is None: # pragma: no cover
            return False, {'mesg': f'User does not exist for API key: {iden}', 'user': user}

        if udef.get('locked'):
            return False, {'mesg': f'User associated with API key is locked: {iden}',
                           'user': user, 'name': udef.get('name')}

        if ((expires := kdef.get('expires')) is not None):
            if s_common.now() > expires:
                return False, {'mesg': f'API key is expired: {iden}',
                               'user': user, 'name': udef.get('name')}

        shadow = kdef.pop('shadow')
        valid = await s_passwd.checkShadowV2(secv, shadow)
        if valid is False:
            return False, {'mesg': f'API key shadow mismatch: {iden}',
                           'user': user, 'name': udef.get('name')}

        return True, {'kdef': kdef, 'udef': udef}

    async def modUserApiKey(self, iden, key, valu):
        '''
        Update a value in the user API key metadata.

        Args:
            iden (str): Iden of the key to update.
            key (str): Name of the valu to update.
            valu: The new value.

        Returns:
            dict: An updated key metadata dictionary.
        '''
        if key not in ('name',):
            raise s_exc.BadArg(mesg=f'Cannot set {key} on user API keys.', name=key)

        kdef = await self.getUserApiKey(iden)
        if kdef is None:
            raise s_exc.NoSuchIden(mesg=f'User API key does not exist, cannot modify it: {iden}', iden=iden)
        useriden = kdef.get('user')
        user = await self.auth.reqUser(useriden)

        vals = {
            'updated': s_common.now()
        }
        if key == 'name':
            vals['name'] = valu

        kdef.update(vals)
        kdef = s_schemas.reqValidUserApiKeyDef(kdef)

        await self._push('user:apikey:edit', kdef.get('user'), iden, vals)

        logger.info(f'Updated HTTP API key {iden} for {user.name}, set {key}={valu}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, iden=iden,
                                                 status='MODIFY'))

        kdef.pop('shadow')
        return kdef

    @s_nexus.Pusher.onPush('user:apikey:edit', reader=False)
    async def _setUserApiKey(self, user, iden, vals):
        lkey = s_common.uhex(user) + b'apikey' + s_common.uhex(iden)
        buf = self.slab.get(lkey, db=self.usermetadb)
        if buf is None:  # pragma: no cover
            raise s_exc.NoSuchIden(mesg=f'User API key does not exist: {iden}')
        kdef = s_msgpack.un(buf)
        kdef.update(vals)
        await self.slab.put(lkey, s_msgpack.en(kdef), db=self.usermetadb)
        return kdef

    async def delUserApiKey(self, iden):
        '''
        Delete an existing API key.

        Args:
            iden (str): The iden of the API key to delete.

        Returns:
            bool: True indicating the key was deleted.
        '''
        kdef = await self.getUserApiKey(iden)
        if kdef is None:
            raise s_exc.NoSuchIden(mesg=f'User API key does not exist: {iden}')
        useriden = kdef.get('user')
        user = await self.auth.reqUser(useriden)
        ret = await self._push('user:apikey:del', useriden, iden)
        logger.info(f'Deleted HTTP API key {iden} for {user.name}',
                    extra=self.getLogExtra(target_user=user.iden, target_username=user.name, iden=iden,
                                                 status='MODIFY'))
        return ret

    @s_nexus.Pusher.onPush('user:apikey:del', reader=False)
    async def _delUserApiKey(self, user, iden):
        user = s_common.uhex(user)
        iden = s_common.uhex(iden)

        self.slab.delete(iden, db=self.apikeydb)
        self.slab.delete(user + b'apikey' + iden, db=self.usermetadb)
        return True

    async def _onUserDelEvnt(self, evnt):
        # Call callback for handling user:del events
        udef = evnt[1].get('udef')
        user = udef.get('iden')
        ukey = s_common.uhex(user)
        for lkey, buf in self.slab.scanByPref(ukey, db=self.usermetadb):
            suffix = lkey[16:]
            # Special handling for certain meta which has secondary indexes
            if suffix.startswith(b'apikey'):
                key_iden = suffix[6:]
                self.slab.delete(key_iden, db=self.apikeydb)
            self.slab.delete(lkey, db=self.usermetadb)
            await asyncio.sleep(0)

    async def _onUserLockEvnt(self, evnt):
        # Call callback for handling user:lock events
        useriden = evnt[1].get('user')
        locked = evnt[1].get('locked')

        if not locked:
            return

        # Find and delete all HTTP sessions for useriden
        for iden, sess in list(self.sessions.items()):
            if sess.info.get('user') == useriden:
                username = sess.info.get('username', '<unknown>')
                await self._delHttpSess(iden)
                logger.info(f'Invalidated HTTP session for locked user {username}',
                            extra=self.getLogExtra(target_user=useriden))

    def _makeCachedSslCtx(self, opts):

        opts = dict(opts)

        cadir = self.conf.get('tls:ca:dir')

        if cadir is not None:
            sslctx = s_common.getSslCtx(cadir, purpose=ssl.Purpose.SERVER_AUTH)
        else:
            sslctx = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)

        sslctx.verify_flags &= ~ssl.VERIFY_X509_STRICT

        if not opts['verify']:
            sslctx.check_hostname = False
            sslctx.verify_mode = ssl.CERT_NONE

        # crypto functions require reading certs/keys from disk so make a temp dir
        # to save any certs/keys to disk so they can be read.
        with self.getTempDir() as tmpdir:
            if opts.get('ca_cert'):
                ca_cert = opts.get('ca_cert').encode()
                with tempfile.NamedTemporaryFile(dir=tmpdir, mode='wb', delete=False) as fh:
                    fh.write(ca_cert)
                try:
                    sslctx.load_verify_locations(cafile=fh.name)
                except Exception as e:  # pragma: no cover
                    raise s_exc.BadArg(mesg=f'Error loading CA cert: {str(e)}') from None

            if not opts['client_cert']:
                return sslctx

            client_cert = opts['client_cert'].encode()

            if opts['client_key']:
                client_key = opts['client_key'].encode()
            else:
                client_key = None
                client_key_path = None

            with tempfile.NamedTemporaryFile(dir=tmpdir, mode='wb', delete=False) as fh:
                fh.write(client_cert)
                client_cert_path = fh.name

            if client_key:
                with tempfile.NamedTemporaryFile(dir=tmpdir, mode='wb', delete=False) as fh:
                    fh.write(client_key)
                    client_key_path = fh.name

            try:
                sslctx.load_cert_chain(client_cert_path, keyfile=client_key_path)
            except ssl.SSLError as e:
                raise s_exc.BadArg(mesg=f'Error loading client cert: {str(e)}') from None

        return sslctx

    def getCachedSslCtx(self, opts=None):

        # Default to verifying SSL/TLS certificates
        if opts is None:
            opts = {}

        opts = s_schemas.reqValidSslCtxOpts(opts)

        key = tuple(sorted(opts.items()))
        return self._sslctx_cache.get(key)

    async def freeze(self, timeout=30):

        if self.paused:
            mesg = 'The service is already frozen.'
            raise s_exc.BadState(mesg=mesg)

        logger.warning('Freezing service for volume snapshot.')

        logger.warning('...acquiring nexus lock to prevent edits.')

        try:
            await asyncio.wait_for(self.nexslock.acquire(), timeout=timeout)

        except asyncio.TimeoutError:
            logger.warning('...nexus lock acquire timed out!')
            logger.warning('Aborting freeze and resuming normal operation.')

            mesg = 'Nexus lock acquire timed out.'
            raise s_exc.TimeOut(mesg=mesg)

        self.paused = True

        try:

            logger.warning('...committing pending transactions.')

            await self.drive.sync()
            # commitDirtyNow (not syncLoopOnce) so commitpulse=False slabs are
            # flushed too.
            await s_lmdbslab.Slab.commitDirtyNow()

            logger.warning('...flushing dirty buffers to disk.')
            await s_task.executor(os.sync)

            logger.warning('...done!')

        except Exception:
            self.paused = False
            self.nexslock.release()
            logger.exception('Failed to freeze. Resuming normal operation.')
            raise

    async def resume(self):

        if not self.paused:
            mesg = 'The service is not frozen.'
            raise s_exc.BadState(mesg=mesg)

        logger.warning('Resuming normal operations from a freeze.')

        self.paused = False
        self.nexslock.release()

    async def logs(self, last=100):
        return s_logging.logs(last=last)

    async def watch(self, last=100):
        async for item in s_logging.watch(last=last):
            yield item
