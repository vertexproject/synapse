'''
An RMI framework for synapse.
'''

import os
import ssl
import copy
import time
import asyncio
import logging
import contextlib
import collections

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.lib.base as s_base
import synapse.lib.coro as s_coro
import synapse.lib.link as s_link
import synapse.lib.queue as s_queue
import synapse.lib.certdir as s_certdir
import synapse.lib.threads as s_threads
import synapse.lib.urlhelp as s_urlhelp
import synapse.lib.hashitem as s_hashitem
import synapse.lib.version as s_version

logger = logging.getLogger(__name__)

televers = (3, 0)

aha_clients = {}

LINK_CULL_INTERVAL = 10

async def addAhaUrl(url):
    '''
    Add (incref) an aha registry URL.

    NOTE: You may also add a list of redundant URLs.
    '''
    hkey = s_hashitem.normitem(url)

    info = aha_clients.get(hkey)
    if info is None:
        info = aha_clients[hkey] = {'refs': 0, 'client': None, 'url': url}

    info['refs'] += 1
    return info

async def delAhaUrl(url):
    '''
    Remove (decref) an aha registry URL.

    NOTE: You may also remove a list of redundant URLs.
    '''
    hkey = s_hashitem.normitem(url)

    info = aha_clients.get(hkey)
    if info is None:
        return 0

    info['refs'] -= 1

    refs = info['refs']

    if refs == 0:
        client = info.get('client')
        if client is not None:
            await client.fini()

        aha_clients.pop(hkey, None)

    return refs

def modurl(url, **info):
    if isinstance(url, str):
        urlinfo = chopurl(url)
        for k, v in info.items():
            urlinfo[k] = v
        return s_urlhelp.zipurl(urlinfo)
    return [modurl(u, **info) for u in url]

def mergeAhaInfo(info0, info1):

    # info0 - local urlinfo
    # info1 - urlinfo provided by aha

    # the reqvalidcert callback is passed through as-is rather than deep copied
    info0 = dict(info0)
    reqvalidcert = info0.pop('reqvalidcert', None)

    # copy both to prevent mutation
    info0 = copy.deepcopy(info0)
    info1 = copy.deepcopy(info1)

    # local path wins
    info1.pop('path', None)

    # local user wins if specified
    if info0.get('user') is not None:
        info1.pop('user', None)

    # upstream wins everything else
    info0.update(info1)

    if reqvalidcert is not None:
        info0['reqvalidcert'] = reqvalidcert

    return info0

async def open(url, *, onlink=None):
    '''
    Open a new telepath ClientV2 object based on the given URL.

    Args:
        url (str): The URL to connect to.
        onlink: An optional async callback function to run when connections are made.

    Notes:
        The onlink callback function has the call signature `(proxy, urlinfo)`.
        The proxy is the Telepath Proxy object.
        The urlinfo is the parsed URL information used to create the proxy object.
        The urlinfo structure may change between versions of Synapse.

    Returns:
        ClientV2: A ClientV2 object.
    '''
    return await ClientV2.anit(url, onlink=onlink)

async def _getAhaSvc(urlinfo, timeout=None):

    host = urlinfo.get('host')
    if host is None:
        mesg = f'AHA urlinfo has no host: {urlinfo}'
        raise s_exc.NoSuchName(mesg=mesg)

    if not aha_clients:
        mesg = f'No aha servers registered to lookup {host}'
        raise s_exc.NotReady(mesg=mesg)

    errs = []
    for ahaurl, cnfo in list(aha_clients.items()):
        client = cnfo.get('client')
        if client is None:
            client = await ClientV2.anit(ahaurl)
            client._fini_atexit = True
            cnfo['client'] = client

        try:
            proxy = await client.proxy(timeout=timeout)

            # the lookup client is shared, so check the AHA server cert on each lookup
            reqvalidcert = urlinfo.get('reqvalidcert')
            if reqvalidcert is not None and proxy.link.peerhash is not None:
                await reqvalidcert(proxy.link.peerhash, proxy.link.peercert)

            cellinfo = await asyncio.wait_for(proxy.getCellInfo(), timeout=5)

            kwargs = {}
            synvers = cellinfo['synapse']['version']

            if s_version.release(synvers) >= (2, 95, 0):
                kwargs['filters'] = {
                    'mirror': bool(s_common.yamlloads(urlinfo.get('mirror', 'false'))),
                }

            svcentry = await asyncio.wait_for(proxy.getAhaSvc(host, **kwargs), timeout=5)
            if svcentry is None:
                continue

            if not svcentry.get('online'):
                continue

            return client, svcentry

        except Exception as e:
            if isinstance(ahaurl, str):
                surl = s_urlhelp.sanitizeUrl(ahaurl)
            else:
                surl = tuple([s_urlhelp.sanitizeUrl(u) for u in ahaurl])
            logger.exception(f'Unable to get aha client ({surl})')
            errs.append(e)

    if errs:
        raise errs[-1]

    mesg = f'aha lookup failed: {host}'
    raise s_exc.NoSuchName(mesg=mesg)

async def getAhaProxy(urlinfo):
    '''
    Return a telepath proxy by looking up a host from an AHA registry.
    '''
    ahaclient, svcentry = await _getAhaSvc(urlinfo, timeout=5)

    if (svcinfo := svcentry.get('info')) is None: # pragma: no cover
        svcinfo = {}

    svcurlinfo = mergeAhaInfo(urlinfo, svcinfo.get('urlinfo', {}))

    return await openinfo(svcurlinfo)

@contextlib.asynccontextmanager
async def withTeleEnv():

    async with loadTeleCell('/vertex/storage'):

        yamlpath = s_common.getSynPath('telepath.yaml')
        telefini = await loadTeleEnv(yamlpath)

        certpath = s_common.getSynPath('certs')
        s_certdir.addCertPath(certpath)

        try:

            yield

        finally:

            s_certdir.delCertPath(certpath)

            if telefini is not None:
                await telefini()

async def loadTeleEnv(path):

    path = s_common.genpath(path)

    if not os.path.isfile(path):
        return

    conf = s_common.yamlload(path)

    vers = conf.get('version')
    if vers != 1:
        logger.warning(f'telepath.yaml unknown version: {vers}')
        return

    ahas = conf.get('aha:servers', ())
    cdirs = conf.get('certdirs', ())

    for a in ahas:
        await addAhaUrl(a)

    for p in cdirs:
        s_certdir.addCertPath(p)

    async def fini():
        for a in ahas:
            await delAhaUrl(a)
        for p in cdirs:
            s_certdir.delCertPath(p)

    return fini

@contextlib.asynccontextmanager
async def loadTeleCell(dirn):

    certpath = s_common.genpath(dirn, 'certs')
    confpath = s_common.genpath(dirn, 'cell.yaml')

    usecerts = os.path.isdir(certpath)

    ahaurl = None
    if os.path.isfile(confpath):
        conf = s_common.yamlload(confpath)
        if conf is not None:
            ahaurl = conf.get('aha:servers')

    if usecerts:
        s_certdir.addCertPath(certpath)

    if ahaurl:
        await addAhaUrl(ahaurl)

    try:

        yield

    finally:

        if usecerts:
            s_certdir.delCertPath(certpath)

        if ahaurl:
            await delAhaUrl(ahaurl)

class Aware:
    '''
    The telepath.Aware mixin allows shared objects to
    handle individual links managed by the Daemon.
    '''
    async def getTeleApi(self, link, mesg, path):
        '''
        Return a shared object for this link.
        Args:
            link (synapse.lib.link.Link): A network link.
            mesg ((str,dict)): The tele:syn handshake message.

        '''
        return self

    async def getTeleFeats(self):
        return {}

    def onTeleShare(self, dmon, name):
        pass

class Share(s_base.Base):
    '''
    The telepath client side of a dynamically shared object.
    '''
    async def __anit__(self, proxy, iden, sharinfo=None):
        await s_base.Base.__anit__(self)
        self.iden = iden
        self.proxy = proxy

        if sharinfo is None:
            sharinfo = {}
        self.sharinfo = sharinfo
        self.methinfo = sharinfo.get('meths', {})
        self.proxy.shares[iden] = self

        self.txfini = True
        self.onfini(self._txShareFini)

    async def _txShareFini(self):

        self.proxy.shares.pop(self.iden, None)

        if not self.txfini:
            return

        mesg = ('share:fini', {'share': self.iden})
        if not self.proxy.link.isfini:
            await self.proxy.link.tx(mesg)

    def __getattr__(self, name):
        info = self.methinfo.get(name)
        if info is not None and info.get('genr'):
            meth = GenrMethod(self.proxy, name, share=self.iden)
            setattr(self, name, meth)
            return meth

        meth = Method(self.proxy, name, share=self.iden)
        setattr(self, name, meth)
        return meth

class Genr(Share):

    async def __anit__(self, proxy, iden):
        await Share.__anit__(self, proxy, iden, sharinfo={})
        self.queue = await s_queue.AQueue.anit()
        self.onfini(self.queue.fini)

    async def _onShareData(self, data):
        self.queue.put(data)

    async def __aiter__(self):

        try:
            while not self.isfini:

                for retn in await self.queue.slice():
                    if retn is None:
                        return

                    yield s_common.result(retn)

            raise s_exc.LinkShutDown(mesg='Remote peer disconnected')

        finally:
            await self.fini()

sharetypes = {
    'share': Share,
    'genr': Genr,
}

class Method:
    '''
    The telepath Method is used to provide proxy method calls.
    '''
    def __init__(self, proxy, name, share=None):
        self.name = name
        self.share = share
        self.proxy = proxy

        # act as much like a bound method as possible...
        self.__name__ = name
        self.__self__ = proxy

    async def __call__(self, *args, **kwargs):
        todo = (self.name, args, kwargs)
        return await self.proxy.task(todo, name=self.share)

class GenrIter:
    '''
    An object to help delay a telepath call until iteration.
    '''
    def __init__(self, proxy, todo, share):
        self.todo = todo
        self.proxy = proxy
        self.share = share

    async def list(self):
        return [x async for x in self]

    async def __aiter__(self):

        genr = await self.proxy.task(self.todo, name=self.share)
        if genr is None:
            return

        async for item in genr:
            yield item
            await asyncio.sleep(0)

class GenrMethod(Method):

    def __call__(self, *args, **kwargs):
        todo = (self.name, args, kwargs)
        return GenrIter(self.proxy, todo, self.share)

class Proxy(s_base.Base):
    '''
    A telepath Proxy is used to call remote APIs on a shared object.

    Example:

        import synapse.telepath as s_telepath

        # open the "foo" object shared in a dmon on localhost:3344

        async def doFooThing():

            proxy = await s_telepath.openurl('tcp://127.0.0.1:3344/foo')

            valu = await proxy.getFooValu(x, y)

    The proxy (and openurl function) may also be used from sync code:

        proxy = s_telepath.openurl('tcp://127.0.0.1:3344/foo')

        valu = proxy.getFooValu(x, y)

    '''
    _link_task = None
    _link_event = None
    _all_proxies = set()

    async def __anit__(self, link, name):

        await s_base.Base.__anit__(self)
        self.tid = s_threads.iden()

        self.link = link
        self.name = name

        self.shares = {}

        self._ahainfo = {}
        self._features = {}

        self.sharinfo = {}
        self.methinfo = {}

        self.sess = None

        self.links = collections.deque()
        self.alllinks = collections.deque()

        self._link_add = 0      # counter for pending links being connected
        self._links_min = 4     # low water mark for the link pool
        self._links_max = 12    # high water mark for the link pool

        self.synack = None

        self.handlers = {
            'share:data': self._onShareData,
            'share:fini': self._onShareFini,
        }

        async def fini():

            for item in list(self.shares.values()):
                await item.fini()

            # fini all the links from a different task to prevent
            # delaying the proxy shutdown...
            s_coro.create_task(self._finiAllLinks())

            if self in self._all_proxies:
                self._all_proxies.remove(self)

            if not Proxy._all_proxies and Proxy._link_task is not None:
                Proxy._link_task.cancel()
                Proxy._link_task = None
                Proxy._link_event = None

        Proxy._all_proxies.add(self)

        self.onfini(fini)
        self.link.onfini(self.fini)

        if Proxy._link_task is None:
            Proxy._link_event = asyncio.Event()
            Proxy._link_task = s_coro.create_task(Proxy._linkLoopTask())

    @classmethod
    async def _linkLoopTask(clas):
        while True:
            try:
                await s_coro.event_wait(Proxy._link_event, timeout=LINK_CULL_INTERVAL)

                for proxy in list(Proxy._all_proxies):

                    if proxy.isfini:
                        continue

                    # close one link per proxy per period if the number of
                    # available links is greater than _links_max...
                    if len(proxy.links) > proxy._links_max:
                        link = proxy.links.popleft()
                        await link.fini()
                        await proxy.fire('pool:link:fini', link=link)

                Proxy._link_event.clear()

            except Exception:  # pragma: no cover
                logger.exception('synapse.telepath.Proxy.linkLoopTask()')

    def _getExcInfo(self, mesg):
        endp = self.link.endpoint()
        return {'mesg': f'{mesg} ({endp})', 'url': endp}

    def _hasTeleFeat(self, name, vers='1.0.0'):
        valu = self._features.get(name)
        if valu is None:
            return False
        return s_version.matches(valu, f'>={vers}')

    def _hasTeleMeth(self, name):
        return self.methinfo.get(name) is not None

    def _getSynVers(self):
        '''
        Helper method to retrieve the remote Synapse version from Proxy.

        Notes:
            This will return None if the synapse version was not supplied
            during the Telepath handshake.

        Returns:
            tuple: A tuple of major, minor, patch information as integers.
        '''
        version = self.sharinfo.get('syn:version')
        return version

    def _getSynCommit(self):
        '''
        Helper method to retrieve the remote Synapse commit hash from Proxy.

        Notes:
            This will return None if the synapse commit hash was not supplied
            during the Telepath handshake.

        Returns:
            str: A string containing the commit hash. This may be a empty string.
        '''
        return self.sharinfo.get('syn:commit')

    def _getClasses(self):
        '''
        Helper method to retrieve the classes that comprise the remote object.

        Notes:
            This will return None if the class version was not supplied
            during the Telepath handshake.

        Returns:
            tuple: A tuple of strings containing the class paths for the remote object.
        '''
        classes = self.sharinfo.get('classes')
        return classes

    async def getPoolLink(self):

        while self.links and not self.isfini:

            link = self.links.popleft()

            # fire a task to replace the link if we are
            # below the low-water mark for link count.
            if len(self.links) + self._link_add < self._links_min:
                self._link_add += 1
                self.schedCoro(self._addPoolLink())

            if link.isfini:
                continue

            return link

        # we need a new one...
        return await self._initPoolLink()

    async def _addPoolLink(self):
        link = await self._initPoolLink()
        self.links.append(link)
        self._link_add -= 1

    async def _initPoolLink(self):

        if self.link.get('unix'):

            path = self.link.get('path')
            link = await s_link.unixconnect(path)

        else:

            ssl = self.link.get('ssl')
            host = self.link.get('host')
            port = self.link.get('port')
            info = {
                'certhash': self.link.get('certhash'),
                'hostname': self.link.get('hostname'),
                'reqvalidcert': self.link.get('reqvalidcert'),
            }

            try:
                link = await s_link.connect(host, port, ssl=ssl, linkinfo=info)
            except OSError as e:
                endp = self.link.endpoint()
                raise s_exc.LinkErr(mesg=f'Unable to connect to {endp}: {e}', url=endp) from e

        self.alllinks.append(link)
        async def fini():
            self.alllinks.remove(link)
            if link in self.links:
                self.links.remove(link)

        link.onfini(fini)

        return link

    async def _finiAllLinks(self):
        for link in list(self.alllinks):
            await link.fini()
        await self.link.fini()

    async def _putPoolLink(self, link):

        if link.isfini:
            return

        self.links.append(link)

    async def _onShareFini(self, mesg):

        iden = mesg[1].get('share')
        share = self.shares.get(iden)
        if share is None:
            return

        share.txfini = False
        await share.fini()

    async def _onShareData(self, mesg):

        data = mesg[1].get('data')
        iden = mesg[1].get('share')

        share = self.shares.get(iden)
        if share is None:
            return

        await share._onShareData(data)

    async def call(self, methname, *args, **kwargs):
        '''
        Call a remote method by name.

        Args:
            methname (str): The name of the remote method.
            *args: Arguments to the method call.
            **kwargs: Keyword arguments to the method call.

        Most use cases will likely use the proxy methods directly:

        The following two are effectively the same:

            valu = proxy.getFooBar(x, y)
            valu = proxy.call('getFooBar', x, y)
        '''
        todo = (methname, args, kwargs)
        return await self.task(todo)

    async def task(self, todo, name=None):

        if self.isfini:
            raise s_exc.IsFini(**self._getExcInfo('Telepath Proxy isfini'))

        mesg = ('t2:init', {
                'todo': todo,
                'name': name,
                'sess': self.sess})

        link = await self.getPoolLink()

        await link.tx(mesg)

        mesg = await link.rx()
        if mesg is None:
            raise s_exc.LinkShutDown(**self._getExcInfo('Remote peer disconnected'))

        if mesg[0] == 't2:fini':
            await self._putPoolLink(link)
            retn = mesg[1].get('retn')
            return s_common.result(retn)

        if mesg[0] == 't2:genr':

            async def genrloop():

                try:

                    while True:

                        mesg = await link.rx()
                        if mesg is None:
                            raise s_exc.LinkShutDown(**self._getExcInfo('Remote peer disconnected'))

                        if mesg[0] != 't2:yield':  # pragma: no cover
                            info = 'Telepath protocol violation:  unexpected message received'
                            raise s_exc.BadMesgFormat(mesg=info)

                        retn = mesg[1].get('retn')
                        if retn is None:
                            await self._putPoolLink(link)
                            return

                        # if this is an exception, it's the end...
                        if not retn[0]:
                            await self._putPoolLink(link)

                        yield s_common.result(retn)

                except GeneratorExit:
                    # if they bail early on the genr, abort the link. the remote
                    # side is likely still sending, so a graceful shutdown would
                    # race with the data which is still in flight.
                    await link.abort()

            return genrloop()

        if mesg[0] == 't2:share':
            iden = mesg[1].get('iden')
            sharinfo = mesg[1].get('sharinfo')
            await self._putPoolLink(link)
            return await Share.anit(self, iden, sharinfo)

        await link.fini()
        raise s_exc.BadMesgFormat(mesg=f'Telepath protocol violation: unexpected message type: {mesg[0]}')

    async def handshake(self, auth=None):

        mesg = ('tele:syn', {
            'auth': auth,
            'vers': televers,
            'name': self.name,
        })

        await self.link.tx(mesg)

        self.synack = await self.link.rx()
        if self.synack is None:
            raise s_exc.LinkShutDown(**self._getExcInfo('socket closed by server before handshake'))

        self.sess = self.synack[1].get('sess')
        self._ahainfo = self.synack[1].get('ahainfo', {})
        self._features = self.synack[1].get('features', {})
        self.sharinfo = self.synack[1].get('sharinfo', {})
        self.methinfo = self.sharinfo.get('meths', {})

        vers = self.synack[1].get('vers')
        if vers[0] != televers[0]:
            raise s_exc.BadMesgVers(myver=televers, hisver=vers)

        async def rxloop():

            while not self.link.isfini:

                mesg = await self.link.rx()
                if mesg is None:
                    return

                try:

                    func = self.handlers.get(mesg[0])
                    if func is None:
                        logger.warning('Proxy.rxloop: Invalid Message: %r' % (mesg,))
                        return

                    await func(mesg)

                except Exception:
                    logger.exception('Proxy.rxloop for %r' % (mesg,))

        retn = self.synack[1].get('retn')
        valu = s_common.result(retn)

        self.schedCoro(rxloop())

        return valu

    async def _txShareExc(self, iden):
        # send a share:fini for an unhandled share.
        await self.link.tx(
            ('share:fini', {'share': iden, 'isexc': True})
        )

    def __getattr__(self, name):

        info = self.methinfo.get(name)
        if info is not None and info.get('genr'):
            meth = GenrMethod(self, name)
            setattr(self, name, meth)
            return meth

        meth = Method(self, name)
        setattr(self, name, meth)
        return meth

class ClientV2(s_base.Base):
    '''
    A telepath client which connects to a single service and reconnects
    on link failure. It also receives topology updates from AHA via the
    AhaClient subclass.

    NOTE: This must co-exist with Client until we eliminate uses that
          attempt to call telepath APIs directly from the Client rather
          than awaiting a proxy()
    '''
    async def __anit__(self, urlinfo, onlink=None, reqvalidcert=None):

        await s_base.Base.__anit__(self)

        self.proxies = set()

        self.onlink = onlink

        # optional async reqvalidcert(certhash, certinfo, link=None) callback which raises to refuse a server cert
        self.reqvalidcert = reqvalidcert

        self.bootdeque = collections.deque()

        self.setBootUrls(urlinfo)

        self.ready = asyncio.Event()
        self.deque = collections.deque()

        async def fini():
            for proxy in list(self.proxies):
                await proxy.fini()
            self.deque.clear()
            self.proxies.clear()
            # wake the sleepers
            self.ready.set()

        self.onfini(fini)

        self.schedCoro(self._initBootProxy())

    def setBootUrls(self, urlinfo):

        if not isinstance(urlinfo, (list, tuple)):
            urlinfo = (urlinfo,)

        self.booturls = [chopurl(u) for u in urlinfo]

        self.bootdeque.clear()
        self.bootdeque.extend(self.booturls)

    def getNextBootUrl(self):
        if not self.bootdeque:
            self.bootdeque.extend(self.booturls)
        return self.bootdeque.popleft()

    async def _initBootProxy(self):

        lastlog = 0.0
        while not self.isfini:

            urlinfo = self.getNextBootUrl()

            try:

                info = urlinfo
                if self.reqvalidcert is not None:
                    info = dict(urlinfo, reqvalidcert=self.reqvalidcert)

                proxy = await openinfo(info)

                async def reconnect():
                    if not self.isfini:
                        self.schedCoro(self._initBootProxy())

                proxy.onfini(reconnect)

                await self._onProxyLink(proxy, urlinfo)
                return

            except Exception as e:

                now = time.monotonic()
                if now > lastlog + 60.0:  # don't logspam the disconnect message more than 1/min
                    url = s_urlhelp.sanitizeUrl(s_urlhelp.zipurl(urlinfo))
                    logger.exception(f'telepath clientv2 ({url}) encountered an error: {e}')
                    lastlog = now

                retrysleep = float(urlinfo.get('retrysleep', 0.2))
                await self.waitfini(timeout=retrysleep)

    async def waitready(self, timeout=None):
        await asyncio.wait_for(self.ready.wait(), timeout=timeout)

    def size(self):
        return len(self.proxies)

    async def _onProxyLink(self, proxy, urlinfo):

        async def onfini():
            if proxy in self.proxies:
                self.proxies.remove(proxy)
            if proxy in self.deque:
                self.deque.remove(proxy)
            if not len(self.proxies):
                self.ready.clear()

        proxy.onfini(onfini)
        self.proxies.add(proxy)
        self.ready.set()

        if self.onlink is not None:
            try:
                await self.onlink(proxy, urlinfo)
            except Exception as e:
                logger.exception(f'onlink: {self.onlink}')

    async def proxy(self, timeout=None):

        async def getNextProxy():

            while not self.isfini:

                await self.ready.wait()

                if self.isfini:  # pragma: no cover
                    raise s_exc.IsFini()

                if not self.deque:
                    self.deque.extend(self.proxies)

                if not self.deque:
                    self.ready.clear()
                    continue

                return self.deque.popleft()

        # use an inner function so we can wait overall...
        return await asyncio.wait_for(getNextProxy(), timeout)

def getDuraHash(name, info):
    '''
    Return the durahash of a durable AHA topology message.

    Args:
        name (str): The message name.
        info (dict): The message info, which includes the prevhash and not the durahash.

    Returns:
        str: The stable lowercase hex SHA256 of the ( name, info ) tuple, which does not
        depend on the key order of info.
    '''
    return s_common.getItemHash((name, info))

class AhaClient(ClientV2):
    '''
    A ClientV2 which connects to an AHA service and maintains a local
    cache of the AHA service topology which is kept in near-real-time
    sync using the getAhaTopo() API.

    NOTE: This is the unified client used by a Cell to connect to AHA so
          that every service has a live view of topology updates.
    '''
    async def __anit__(self, urlinfo, onlink=None, durahash=None, reqvalidcert=None, ondurable=None,
                       popdurable=None):

        # ClientV2 fires onlink as onlink(proxy, urlinfo). preserve the
        # single-arg onlink(proxy) contract that callers ( e.g. Cell ) use.
        wrapped = None
        if onlink is not None:
            async def wrapped(proxy, urlinfo):
                await onlink(proxy)

        await ClientV2.__anit__(self, urlinfo, onlink=wrapped, reqvalidcert=reqvalidcert)

        self.svcs = {}
        self.topoready = asyncio.Event()

        # the durahash of the last durable topology message handled
        self.durahash = durahash

        # optional async ondurable(mesg) callback which must succeed before a
        # durable topology message advances the durahash.
        self.ondurable = ondurable

        # optional async popdurable() callback which drops the last durable
        # message handled and returns the durahash before it or None.
        self.popdurable = popdurable

        self.topohands = {
            'svc:add': self._onTopoSvcSet,
            'svc:mod': self._onTopoSvcSet,
            'svc:del': self._onTopoSvcDel,
            'svc:sync': self._onTopoSync,
            'svc:lead': self._onTopoLeadTerm,
            'aha:servers': self._onTopoAhaServers,
            'cert:revoke': self._onTopoCertRevoke,
        }

        async def fini():
            self.topoready.set()

        self.onfini(fini)

        self.schedCoro(self._runAhaTopoSync())

    async def _onTopoSvcSet(self, mesg):
        # svc:add ( newly added ) and svc:mod ( existing service checking in
        # with updated info ) both upsert the local service entry.
        svcentry = mesg[1].get('entry')
        self.svcs[svcentry.get('name')] = svcentry

    async def _onTopoSvcDel(self, mesg):
        self.svcs.pop(mesg[1].get('name'), None)

    async def _onTopoSync(self, mesg):
        self.topoready.set()

    async def _onTopoAhaServers(self, mesg):
        # the AHA server list changed: refresh the boot urls so reconnects and
        # failover use the current set of AHA servers.
        urls = mesg[1].get('urls')
        if urls:
            self.setBootUrls(urls)

    async def _onTopoCertRevoke(self, mesg):
        # the ondurable callback ( e.g. Cell ) stores revocations
        pass

    async def _onTopoLeadTerm(self, mesg):
        # a leadership term changed: re-flag the cached services of the type so
        # the local topology tracks the new leader ( the term names it ).
        svctype = mesg[1].get('type')
        leadname = mesg[1].get('term', {}).get('name')

        for svcentry in list(self.svcs.values()):
            if svcentry.get('info', {}).get('type') == svctype:
                svcentry['leader'] = svcentry.get('name') == leadname

    async def _runAhaTopoSync(self):

        while not self.isfini:

            try:
                proxy = await self.proxy()

                self.svcs.clear()
                self.topoready.clear()

                # only send the durahash when we have one, so a client with no
                # durable messages yet works with an AHA which predates it.
                if self.durahash is None:
                    genr = proxy.getAhaTopo()
                else:
                    genr = proxy.getAhaTopo(durahash=self.durahash)

                try:
                    async for mesg in genr:
                        await self._onTopoMesg(mesg)

                except s_exc.BadDuraHash:
                    await self._popDuraHash()

            except Exception as e:
                logger.warning(f'AHA topology sync task restarting: {e}')
                await self.waitfini(timeout=1)

    async def _onTopoMesg(self, mesg):

        # durable messages are chained by durahash, so they are handled
        # even when the message type is not recognized.
        durahash = mesg[1].get('durahash')
        if durahash is not None:
            self._reqDuraChain(mesg)

        # safely ignore any message type we do not recognize
        # ( forward compatibility with newer AHA servers ).
        hand = self.topohands.get(mesg[0])
        if hand is not None:
            await hand(mesg)

        # an ondurable failure restarts the sync from the old durahash.
        if durahash is not None:
            if self.ondurable is not None:
                await self.ondurable(mesg)

            self.durahash = durahash

        # re-fire the message so callers can subscribe to the
        # topology updates via the client event bus.
        if hand is not None:
            await self.fire(mesg[0], **mesg[1])

    def _reqDuraChain(self, mesg):

        name, info = mesg

        info = dict(info)
        durahash = info.pop('durahash')

        prevhash = info.get('prevhash')
        if prevhash != self.durahash:
            errm = f'Durable AHA topology message {durahash} does not follow {self.durahash}.'
            raise s_exc.BadState(mesg=errm, durahash=durahash, prevhash=prevhash, lasthash=self.durahash)

        if getDuraHash(name, info) != durahash:
            errm = f'Durable AHA topology message {durahash} does not match its hash.'
            raise s_exc.BadState(mesg=errm, durahash=durahash)

    async def _popDuraHash(self):
        # AHA does not have our last durable message ( e.g. it was restored
        # from an older backup ), so step back one message and try again.
        logger.warning(f'AHA has no durable topology message {self.durahash}, walking back one message.')

        if self.popdurable is None:
            self.durahash = None
            return

        self.durahash = await self.popdurable()

    async def waitTopoReady(self, timeout=None):
        await asyncio.wait_for(self.topoready.wait(), timeout=timeout)
        if self.isfini:  # pragma: no cover
            raise s_exc.IsFini()

def alias(name):
    '''
    Resolve a telepath alias via ~/.syn/aliases.yaml

    Args:
        name (str): Name of the alias to resolve.

    Notes:
        An exact match against the aliases will always be returned first.
        If no exact match is found and the name contains a '/' in it, the
        value before the slash is looked up and the remainder of the path
        is joined to any result. This is done to support dynamic Telepath
        share names.

    Returns:
        str: The url string, if present in the alias.  None will be returned
        if there are no matches.
    '''
    path = s_common.getSynPath('aliases.yaml')
    if not os.path.isfile(path):
        return None

    conf = s_common.yamlload(path)

    # Is there an exact match - if so, return it.
    url = conf.get(name)
    if url:
        return url

    # Since telepath supports dynamic shared object access,
    # slice a name at the first '/', look up using that value
    # and then append the second value to it.
    dynname = None
    if '/' in name:
        name, dynname = name.split('/', 1)
    url = conf.get(name)
    if url and dynname:
        url = '/'.join([url, dynname])

    return url

async def openurl(url, **opts):
    '''
    Open a URL to a remote telepath object.

    Args:
        url (str): A telepath URL.
        **opts (dict): Telepath connect options.

    Returns:
        (synapse.telepath.Proxy): A telepath proxy object.

    The telepath proxy may then be used for sync or async calls:

        proxy = openurl(url)
        value = proxy.getFooThing()

    ... or ...

        proxy = await openurl(url)
        valu = await proxy.getFooThing()

    ... or ...

        async with await openurl(url) as proxy:
            valu = await proxy.getFooThing()
    '''
    info = chopurl(url, **opts)
    return await openinfo(info)

def chopurl(url, **opts):

    if isinstance(url, str):
        if url.find('://') == -1:
            newurl = alias(url)
            if newurl is None:
                raise s_exc.BadUrl(mesg=f':// not found in [{url}] and no alias found!',
                                   url=url)
            url = newurl

        info = s_urlhelp.chopurl(url)

        # flatten query params into info
        query = info.pop('query', None)
        if query is not None:
            info.update(query)

    elif isinstance(url, dict):
        info = dict(url)

    else:
        mesg = 'telepath.chopurl() requires a str or dict.'
        raise s_exc.BadArg(mesg)

    info.update(opts)

    return info

async def openinfo(info):

    scheme = info.get('scheme')

    if scheme == 'aha':
        return await getAhaProxy(info)

    if '+' in scheme:
        scheme, disc = scheme.split('+', 1)
        if disc == 'consul':  # pragma: no cover
            raise s_exc.FeatureNotSupported(mesg='Consul is no longer supported.')
        else:
            raise s_exc.BadUrl(mesg=f'Unknown discovery protocol [{disc}].',
                               disc=disc)

    # kept out of info so it is not rendered into error URLs
    info = dict(info)
    reqvalidcert = info.pop('reqvalidcert', None)

    host = info.get('host')
    port = info.get('port')

    auth = None

    user = info.get('user')
    if user is not None:
        passwd = info.get('passwd')
        auth = (user, {'passwd': passwd})

    if scheme == 'cell':
        # cell:///path/to/celldir:share
        # cell://rel/path/to/celldir:share
        path = info.get('path')

        # support cell://<relpath>/<to>/<cell>
        # by detecting host...
        host = info.get('host')
        if host:
            path = path.strip('/')
            path = os.path.join(host, path)

        name = '*'
        if ':' in path:
            path, name = path.split(':')

        name = info.get('name', name)

        full = os.path.join(path, 'sock')
        link = await s_link.unixconnect(full)

    elif scheme == 'unix':
        # unix:///path/to/sock:share
        name = '*'
        path = info.get('path')
        if ':' in path:
            path, name = path.split(':')
        name = info.get('name', name)
        link = await s_link.unixconnect(path)

    elif scheme in ('tcp', 'ssl'):

        path = info.get('path')
        name = info.get('name', path[1:])

        if port is None:
            port = 27492

        hostname = None

        sslctx = None

        linkinfo = {}

        if scheme == 'ssl':

            certdir = info.get('certdir')
            certhash = info.get('certhash')
            certname = info.get('certname')
            hostname = info.get('hostname', host)

            linkinfo['certhash'] = certhash
            linkinfo['hostname'] = hostname
            linkinfo['reqvalidcert'] = reqvalidcert

            if certdir is None:
                certdir = s_certdir.getCertDir()

            # if a TLS connection specifies a user with no password
            # attempt to auto-resolve a user certificate for the given
            # host/network.
            if certname is None and user is not None and passwd is None:

                certname = f'{user}@{hostname}'

                # fall back to the network AHA advertised for its user certs
                certhost = info.get('certhost')
                if certhost is not None and certdir.getUserForHost(user, hostname) is None:
                    certname = f'{user}@{certhost}'

            if certhash is None:
                sslctx = certdir.getClientSSLContext(certname=certname)
            else:
                sslctx = ssl.create_default_context()
                sslctx.check_hostname = False
                sslctx.verify_mode = ssl.CERT_NONE

            # do hostname checking manually to avoid DNS lookups
            # ( to support dynamic IP addresses on services )
            sslctx.check_hostname = False

            linkinfo['ssl'] = sslctx

        try:
            link = await s_link.connect(host, port, linkinfo=linkinfo)
        except OSError as e:
            endp = s_urlhelp.sanitizeUrl(s_urlhelp.zipurl(info))
            raise s_exc.LinkErr(mesg=f'Unable to connect to {endp}: {e}', url=endp) from e

    else:
        raise s_exc.BadUrl(mesg=f'Invalid URL scheme: {scheme}')

    prox = await Proxy.anit(link, name)
    prox.onfini(link)

    try:
        await prox.handshake(auth=auth)

    except (asyncio.CancelledError, Exception):
        await prox.fini()
        raise

    return prox
