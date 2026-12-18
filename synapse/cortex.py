import os
import copy
import regex
import asyncio
import logging
import textwrap
import functools
import contextlib
import collections
import contextvars

from collections.abc import Mapping

import synapse
import synapse.exc as s_exc
import synapse.axon as s_axon
import synapse.common as s_common
import synapse.models as s_models
import synapse.telepath as s_telepath
import synapse.datamodel as s_datamodel

import synapse.lib.mcp as s_mcp
import synapse.lib.base as s_base
import synapse.lib.cell as s_cell
import synapse.lib.chop as s_chop
import synapse.lib.coro as s_coro
import synapse.lib.time as s_time
import synapse.lib.view as s_view
import synapse.lib.cache as s_cache
import synapse.lib.const as s_const
import synapse.lib.layer as s_layer
import synapse.lib.nexus as s_nexus
import synapse.lib.oauth as s_oauth
import synapse.lib.queue as s_queue
import synapse.lib.scope as s_scope
import synapse.lib.storm as s_storm
import synapse.lib.types as s_types
import synapse.lib.agenda as s_agenda
import synapse.lib.config as s_config
import synapse.lib.parser as s_parser
import synapse.lib.dyndeps as s_dyndeps
import synapse.lib.grammar as s_grammar
import synapse.lib.httpapi as s_httpapi
import synapse.lib.logging as s_logging
import synapse.lib.msgpack as s_msgpack
import synapse.lib.schemas as s_schemas
import synapse.lib.spooled as s_spooled
import synapse.lib.version as s_version
import synapse.lib.hashitem as s_hashitem
import synapse.lib.jsonstor as s_jsonstor
import synapse.lib.modelrev as s_modelrev
import synapse.lib.nodefuse as s_nodefuse
import synapse.lib.stormsvc as s_stormsvc
import synapse.lib.lmdbslab as s_lmdbslab

import synapse.lib.crypto.rsa as s_rsa
import synapse.lib.crypto.tinfoil as s_tinfoil

# Importing these registers their commands
import synapse.lib.stormhttp as s_stormhttp  # noqa: F401

import synapse.lib.stormtypes as s_stormtypes

import synapse.lib.stormlib.aha as s_stormlib_aha  # noqa: F401
import synapse.lib.stormlib.ecc as s_stormlib_ecc  # noqa: F401
import synapse.lib.stormlib.gen as s_stormlib_gen  # noqa: F401
import synapse.lib.stormlib.gis as s_stormlib_gis  # noqa: F401
import synapse.lib.stormlib.hex as s_stormlib_hex  # noqa: F401
import synapse.lib.stormlib.jwt as s_stormlib_jwt  # noqa: F401
import synapse.lib.stormlib.log as s_stormlib_log  # noqa: F401
import synapse.lib.stormlib.pkg as s_stormlib_pkg  # noqa: F401
import synapse.lib.stormlib.rsa as s_stormlib_rsa  # noqa: F401
import synapse.lib.stormlib.xml as s_stormlib_xml  # noqa: F401
import synapse.lib.stormlib.auth as s_stormlib_auth  # noqa: F401
import synapse.lib.stormlib.cell as s_stormlib_cell  # noqa: F401
import synapse.lib.stormlib.file as s_stormlib_file  # noqa: F401
import synapse.lib.stormlib.imap as s_stormlib_imap  # noqa: F401
import synapse.lib.stormlib.ipv6 as s_stormlib_ipv6  # noqa: F401
import synapse.lib.stormlib.json as s_stormlib_json  # noqa: F401
import synapse.lib.stormlib.math as s_stormlib_math  # noqa: F401
import synapse.lib.stormlib.mime as s_stormlib_mime  # noqa: F401
import synapse.lib.stormlib.pack as s_stormlib_pack  # noqa: F401
import synapse.lib.stormlib.smtp as s_stormlib_smtp  # noqa: F401
import synapse.lib.stormlib.stix as s_stormlib_stix  # noqa: F401
import synapse.lib.stormlib.task as s_stormlib_task  # noqa: F401
import synapse.lib.stormlib.yaml as s_stormlib_yaml  # noqa: F401
import synapse.lib.stormlib.basex as s_stormlib_basex  # noqa: F401
import synapse.lib.stormlib.bytes as s_stormlib_bytes  # noqa: F401
import synapse.lib.stormlib.cache as s_stormlib_cache  # noqa: F401
import synapse.lib.stormlib.graph as s_stormlib_graph  # noqa: F401
import synapse.lib.stormlib.index as s_stormlib_index  # noqa: F401
import synapse.lib.stormlib.input as s_stormlib_input  # noqa: F401
import synapse.lib.stormlib.iters as s_stormlib_iters  # noqa: F401
import synapse.lib.stormlib.macro as s_stormlib_macro
import synapse.lib.stormlib.model as s_stormlib_model
import synapse.lib.stormlib.oauth as s_stormlib_oauth  # noqa: F401
import synapse.lib.stormlib.stats as s_stormlib_stats  # noqa: F401
import synapse.lib.stormlib.storm as s_stormlib_storm  # noqa: F401
import synapse.lib.stormlib.utils as s_stormlib_utils  # noqa: F401
import synapse.lib.stormlib.vault as s_stormlib_vault  # noqa: F401
import synapse.lib.stormlib.cortex as s_stormlib_cortex  # noqa: F401
import synapse.lib.stormlib.hashes as s_stormlib_hashes  # noqa: F401
import synapse.lib.stormlib.quorum as s_stormlib_quorum  # noqa: F401
import synapse.lib.stormlib.random as s_stormlib_random  # noqa: F401
import synapse.lib.stormlib.scrape as s_stormlib_scrape   # noqa: F401
import synapse.lib.stormlib.vertex as s_stormlib_vertex
import synapse.lib.stormlib.counter as s_stormlib_counter  # noqa: F401
import synapse.lib.stormlib.infosec as s_stormlib_infosec  # noqa: F401
import synapse.lib.stormlib.spooled as s_stormlib_spooled  # noqa: F401
import synapse.lib.stormlib.tabular as s_stormlib_tabular  # noqa: F401
import synapse.lib.stormlib.version as s_stormlib_version  # noqa: F401
import synapse.lib.stormlib.easyperm as s_stormlib_easyperm  # noqa: F401
import synapse.lib.stormlib.ethereum as s_stormlib_ethereum  # noqa: F401
import synapse.lib.stormlib.markdown as s_stormlib_markdown  # noqa: F401
import synapse.lib.stormlib.modelext as s_stormlib_modelext  # noqa: F401
import synapse.lib.stormlib.viewhook as s_stormlib_viewhook  # noqa: F401
import synapse.lib.stormlib.compression as s_stormlib_compression  # noqa: F401

logger = logging.getLogger(__name__)

# the nesting depth of running view hooks, which is inherited by tasks they start
ViewHookDepth = contextvars.ContextVar('ViewHookDepth', default=0)

stormlogger = logging.getLogger('synapse.storm')

'''
A Cortex implements the synapse hypergraph object.
'''

# the smallest out-edge count at which a node export probes for edges rather
# than walking them.
EXPORT_EDGE_LIMIT = 1_000

reqValidTagModel = s_config.getJsValidator({
    'type': 'object',
    'properties': {
        'prune': {'type': 'number', 'minimum': 1},
        'regex': {'type': 'array', 'items': {'type': ['string', 'null']}},
    },
    'additionalProperties': False,
    'required': [],
})

reqValidStormMacro = s_config.getJsValidator({
    'type': 'object',
    'properties': {
        'name': {'type': 'string', 'pattern': '^.{1,491}$'},
        'iden': {'type': 'string', 'pattern': s_config.re_iden},
        'creator': {'type': 'string', 'pattern': s_config.re_iden},
        'desc': {'type': 'string', 'default': ''},
        'storm': {'type': 'string'},
        'created': {'type': 'number'},
        'updated': {'type': 'number'},
        'permissions': s_msgpack.deepcopy(s_schemas.easyPermSchema),
    },
    'additionalProperties': False,
    'required': [
        'name',
        'iden',
        'storm',
        'creator',
        'created',
        'updated',
        'permissions',
    ],
})

reqValidCounterDef = s_config.getJsValidator({
    'type': 'object',
    'properties': {
        'iden': {'type': 'string', 'pattern': s_config.re_iden},
        'name': {'type': 'string', 'minLength': 1, 'maxLength': 491},
        'creator': {'type': 'string', 'pattern': s_config.re_iden},
        'created': {'type': 'integer'},
        'updated': {'type': 'integer'},
        'next': {'type': 'integer', 'minimum': s_const.COUNTER_MIN, 'maximum': s_const.COUNTER_MAX},
        'nexsoffs': {'type': 'integer'},
        'permissions': s_msgpack.deepcopy(s_schemas.easyPermSchema),
    },
    'additionalProperties': False,
    'required': [
        'iden',
        'name',
        'next',
        'creator',
        'created',
        'updated',
        'nexsoffs',
        'permissions',
    ],
})

class CortexAxonMixin(s_axon.HasAxonHandlerMixin):
    '''Kept as the Cortex Axon handler base; HasAxonHandlerMixin provides the behavior.'''

class CortexAxonHttpHasV3(s_httpapi.ApiKeyOnlyMixin, CortexAxonMixin, s_axon.AxonHttpHasV3):
    pass

class CortexAxonHttpDelV3(s_httpapi.ApiKeyOnlyMixin, CortexAxonMixin, s_axon.AxonHttpDelV3):
    pass

class CortexAxonHttpUploadV3(s_httpapi.ApiKeyOnlyMixin, CortexAxonMixin, s_axon.AxonHttpUploadV3):
    pass

class CortexAxonHttpBySha256V3(s_httpapi.ApiKeyOnlyMixin, CortexAxonMixin, s_axon.AxonHttpBySha256V3):
    pass

class CortexAxonHttpBySha256InvalidV3(s_httpapi.ApiKeyOnlyMixin, CortexAxonMixin, s_axon.AxonHttpBySha256InvalidV3):
    pass

class CoreApi(s_cell.CellApi):
    '''
    The CoreApi is exposed when connecting to a Cortex over Telepath.

    Many CoreApi methods operate on packed nodes consisting of primitive data structures
    which can be serialized with msgpack/json.

    An example of a packaged Node::

        ( (<form>, <valu>), {

            "props": {
                <name>: <valu>,
                ...
            },
            "tags": {
                "foo": <time>,
                "foo.bar": <time>,
            },
        })

    '''
    async def getModelDict(self):
        '''
        Return a dictionary which describes the data model.

        Returns:
            (dict): A model description dictionary.
        '''
        return await self.cell.getModelDict()

    async def getFormsByPrefix(self, prefix):
        '''
        Return a list of form names which start with the given prefix.

        Returns:
            (list): A sorted list of matching form names.
        '''
        return await self.cell.getFormsByPrefix(prefix)

    async def getModelDef(self):
        return await self.cell.getModelDef()

    def getCoreInfo(self):
        '''
        Return static generic information about the cortex including model definition
        '''
        return self.cell.getCoreInfo()

    async def getCoreInfoV2(self):
        '''
        Return static generic information about the cortex including model definition
        '''
        return await self.cell.getCoreInfoV2()

    @s_cell.adminapi()
    async def saveLayerNodeEdits(self, layriden, edits, meta, *, waitiden=None, retnoffs=False):
        return await self.cell.saveLayerNodeEdits(layriden, edits, meta, waitiden=waitiden, retnoffs=retnoffs)

    def _reqValidStormOpts(self, opts):

        if opts is None:
            opts = {}

        opts.setdefault('user', self.user.iden)
        if opts.get('user') != self.user.iden:
            self.user.reqAdmin()

        return opts

    async def callStorm(self, text, *, opts=None):
        '''
        Return the value expressed in a return() statement within storm.
        '''
        opts = self._reqValidStormOpts(opts)

        return await self.cell.callStorm(text, opts=opts)

    async def exportStorm(self, text, *, opts=None):
        '''
        Execute a storm query and package nodes for export/import.

        NOTE: This API yields nodes after an initial complete lift
              in order to limit exported edges.
        '''
        opts = self._reqValidStormOpts(opts)
        async for pode in self.cell.exportStorm(text, opts=opts):
            yield pode

    async def feedFromAxon(self, sha256, *, opts=None):
        '''
        Import a msgpack .nodes file from the axon.
        '''
        opts = self._reqValidStormOpts(opts)
        return await self.cell.feedFromAxon(sha256, opts=opts)

    async def _reqDefLayerAllowed(self, perms):
        view = self.cell.getView()
        self.user.confirm(perms, gateiden=view.wlyr.iden)

    async def addFeedData(self, items, *, viewiden=None, reqmeta=True):

        if viewiden and self.cell.getView(viewiden, user=self.user) is None:
            raise s_exc.NoSuchView(mesg=f'No such view iden={viewiden}.', iden=viewiden)

        if reqmeta:
            meta, *items = items
            self.cell.reqValidExportStormMeta(meta)

        await self.cell.reqFeedDataAllowed(items, self.user, viewiden=viewiden)

        await self.cell.boss.promote('feeddata',
                                     user=self.user,
                                     info={'view': viewiden,
                                           'nitems': len(items),
                                           })

        await self.cell.addFeedData(items, user=self.user, viewiden=viewiden)

    async def count(self, text, *, opts=None):
        '''
        Count the number of nodes which result from a storm query.

        Args:
            text (str): Storm query text.
            opts (dict): Storm query options.

        Returns:
            (int): The number of nodes resulting from the query.
        '''
        opts = self._reqValidStormOpts(opts)

        return await self.cell.count(text, opts=opts)

    async def storm(self, text, *, opts=None):
        '''
        Evaluate a storm query and yield result messages.

        Yields:
            ((str,dict)): Storm messages.
        '''
        opts = self._reqValidStormOpts(opts)

        async for mesg in self.cell.storm(text, opts=opts):
            yield mesg

    async def reqValidStorm(self, text, *, opts=None):
        '''
        Parse a Storm query to validate it.

        Args:
            text (str): The text of the Storm query to parse.
            opts (dict): A Storm options dictionary.

        Returns:
            True: If the query is valid.

        Raises:
            BadSyntaxError: If the query is invalid.
        '''
        return await self.cell.reqValidStorm(text, opts)

    async def isValidStorm(self, text, *, opts=None):
        '''
        Check if a Storm query is valid without raising an exception.

        Args:
            text (str): The text of the Storm query to check.
            opts (dict): A Storm options dictionary.

        Returns:
            (bool, info): A tuple of (True, {}) if valid, or (False, err) if not.
        '''
        return await self.cell.isValidStorm(text, opts=opts)

    async def getPropNorm(self, prop, valu, *, typeopts=None):
        '''
        Get the normalized property value based on the Cortex data model.

        Args:
            prop (str): The property to normalize.
            valu: The value to normalize.
            typeopts: A Synapse type opts dictionary used to further normalize the value.

        Returns:
            (tuple): A two item tuple, containing the normed value and the info dictionary.

        Raises:
            s_exc.NoSuchProp: If the prop does not exist.
            s_exc.BadTypeValu: If the value fails to normalize.
        '''
        return await self.cell.getPropNorm(prop, valu, typeopts=typeopts)

    async def getTypeNorm(self, name, valu, *, typeopts=None):
        '''
        Get the normalized type value based on the Cortex data model.

        Args:
            name (str): The type to normalize.
            valu: The value to normalize.
            typeopts: A Synapse type opts dictionary used to further normalize the value.

        Returns:
            (tuple): A two item tuple, containing the normed value and the info dictionary.

        Raises:
            s_exc.NoSuchType: If the type does not exist.
            s_exc.BadTypeValu: If the value fails to normalize.
        '''
        return await self.cell.getTypeNorm(name, valu, typeopts=typeopts)

    async def addType(self, typename, basetype, typeopts, typeinfo):
        '''
        Add an extended type to the data model.

        Extended types must begin with _
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.addType(typename, basetype, typeopts, typeinfo)

    async def addForm(self, formname, basetype, typeopts, typeinfo):
        '''
        Add an extended form to the data model.

        Extended forms *must* begin with _
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.addForm(formname, basetype, typeopts, typeinfo)

    async def delForm(self, formname):
        '''
        Remove an extended form from the data model.
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.delForm(formname)

    async def addFormProp(self, form, prop, tdef, info):
        '''
        Add an extended property to the given form.

        Extended properties *must* begin with _
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.addFormProp(form, prop, tdef, info)

    async def delFormProp(self, form, name):
        '''
        Remove an extended property from the given form.
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.delFormProp(form, name)

    async def addTagProp(self, name, tdef, info):
        '''
        Add a tag property to record data about tags on nodes.
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.addTagProp(name, tdef, info)

    async def delTagProp(self, name):
        '''
        Remove a previously added tag property.
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.delTagProp(name)

    async def addEdge(self, edge, edgeinfo):
        '''
        Add an extended edge definition to the data model.

        Extended edge definitions must use a verb which begins with _
        '''
        self.user.confirm(('model', 'admin'))
        return await self.cell.addEdge(edge, edgeinfo)

    async def addStormPkg(self, pkgdef, *, verify=False):
        self.user.confirm(('pkg', 'add'))
        return await self.cell.addStormPkg(pkgdef, verify=verify)

    async def delStormPkg(self, iden, *, uninstall=False, keep=()):
        self.user.confirm(('pkg', 'del'))
        return await self.cell.delStormPkg(iden, uninstall=uninstall, keep=keep)

    @s_cell.adminapi()
    async def getStormPkgStatus(self, name):
        return self.cell.getStormPkgStatus(name)

    @s_cell.adminapi()
    async def getStormPkgs(self):
        return await self.cell.getStormPkgs()

    @s_cell.adminapi()
    async def getStormPkg(self, name):
        return await self.cell.getStormPkg(name)

    @s_cell.adminapi()
    async def getPkgCourses(self):
        async for item in self.cell.getPkgCourses():
            yield item

    @s_cell.adminapi()
    async def addStormDmon(self, ddef):
        return await self.cell.addStormDmon(ddef)

    @s_cell.adminapi()
    async def getStormDmons(self):
        return await self.cell.getStormDmons()

    @s_cell.adminapi()
    async def getStormDmonLog(self, iden):
        return await self.cell.getStormDmonLog(iden)

    @s_cell.adminapi()
    async def getStormDmon(self, iden):
        return await self.cell.getStormDmon(iden)

    @s_cell.adminapi()
    async def addStormInput(self, iden, user, type, timeout=s_const.STORM_INPUT_TIMEOUT):
        return await self.cell.addStormInput(iden, user, type, timeout=timeout)

    @s_cell.adminapi()
    async def waitStormInput(self, iden):
        return await self.cell.waitStormInput(iden)

    @s_cell.adminapi()
    async def sendStormInput(self, iden, user, info):
        return await self.cell.sendStormInput(iden, user, info)

    @s_cell.adminapi()
    async def delStormInput(self, iden):
        return await self.cell.delStormInput(iden)

    @s_cell.adminapi()
    async def getCounter(self, iden):
        '''
        Get a counter definition by iden.

        Args:
            iden (str): The iden of the counter.

        Returns:
            dict: The counter definition, or None if it does not exist.
        '''
        return self.cell.getCounter(iden)

    @s_cell.adminapi()
    async def getCounters(self):
        '''
        Yield every counter definition.

        Yields:
            dict: A counter definition.
        '''
        async for cdef in self.cell.getCounters():
            yield cdef

    @s_cell.adminapi()
    async def getCounterNext(self, iden):
        '''
        Return the next value of a counter and advance it.

        Args:
            iden (str): The iden of the counter.

        Returns:
            int: The value of the counter before it was advanced.
        '''
        return await self.cell.getCounterNext(iden)

    @s_cell.adminapi()
    async def getCounterValue(self, iden):
        '''
        Return the value the next call to getCounterNext() returns for a counter.

        Args:
            iden (str): The iden of the counter.

        Returns:
            int: The current value of the counter.
        '''
        return await self.cell.getCounterValue(iden)

    @s_cell.adminapi()
    async def bumpStormDmon(self, iden):
        return await self.cell.bumpStormDmon(iden)

    @s_cell.adminapi()
    async def disableStormDmon(self, iden):
        return await self.cell.disableStormDmon(iden)

    @s_cell.adminapi()
    async def enableStormDmon(self, iden):
        return await self.cell.enableStormDmon(iden)

    @s_cell.adminapi()
    async def delStormDmon(self, iden):
        return await self.cell.delStormDmon(iden)

    @s_cell.adminapi()
    async def cloneLayer(self, iden, *, ldef=None):

        ldef = ldef or {}
        ldef['creator'] = self.user.iden

        return await self.cell.cloneLayer(iden, ldef)

    async def getStormVar(self, name, *, default=None):
        self.user.confirm(('globals', 'get', name))
        return await self.cell.getStormVar(name, default=default)

    async def popStormVar(self, name, *, default=None):
        self.user.confirm(('globals', 'del', name))
        return await self.cell.popStormVar(name, default=default)

    async def setStormVar(self, name, valu):
        self.user.confirm(('globals', 'set', name))
        return await self.cell.setStormVar(name, valu)

    async def iterFormRows(self, layriden, form, *, stortype=None, startvalu=None):
        '''
        Yields nid, valu tuples of nodes of a single form, optionally (re)starting at startvalue

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            form(str):  A form name
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        self.cell.reqUserCanReadLayer(self.user, layriden)
        async for item in self.cell.iterFormRows(layriden, form, stortype=stortype, startvalu=startvalu):
            yield item

    async def iterPropRows(self, layriden, form, prop, *, stortype=None, startvalu=None):
        '''
        Yields nid, valu tuples of nodes with a particular secondary property, optionally (re)starting at startvalue

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            form(str):  A form name.
            prop (str):  A secondary property name.
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        self.cell.reqUserCanReadLayer(self.user, layriden)
        async for item in self.cell.iterPropRows(layriden, form, prop, stortype=stortype, startvalu=startvalu):
            yield item

    async def iterTagRows(self, layriden, tag, *, form=None, starttupl=None):
        '''
        Yields (nid, ival) values that match a tag and optional form, optionally (re)starting at starttupl.

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            tag (str): the tag to match
            form (Optional[str]): if present, only yields nids of nodes that match the form.
            starttupl (Optional[Tuple[nid, Tuple[int, int] | Tuple[None, None]]]): if present, (re)starts the stream of values there.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        self.cell.reqUserCanReadLayer(self.user, layriden)
        async for item in self.cell.iterTagRows(layriden, tag, form=form, starttupl=starttupl):
            yield item

    async def iterTagPropRows(self, layriden, tag, prop, *, form=None, stortype=None, startvalu=None):
        '''
        Yields (nid, valu) that match a tag:prop, optionally (re)starting at startvalu.

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            tag (str):  tag name
            prop (str):  prop name
            form (Optional[str]):  optional form name
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        self.cell.reqUserCanReadLayer(self.user, layriden)
        async for item in self.cell.iterTagPropRows(layriden, tag, prop, form=form, stortype=stortype,
                                                    startvalu=startvalu):
            yield item

    @s_cell.nopoolapi
    async def getAxonUpload(self):
        self.user.confirm(('axon', 'upload'))
        axon = await self.cell.getAxon()
        upload = await axon.upload()
        return await s_axon.UpLoadProxy.anit(self.link, upload)

    async def getAxonBytes(self, sha256):
        self.user.confirm(('axon', 'get'))
        axon = await self.cell.getAxon()
        async for byts in axon.get(s_common.uhex(sha256)):
            yield byts

    @s_cell.adminapi()
    async def getUserNotif(self, indx):
        return await self.cell.getUserNotif(indx)

    @s_cell.adminapi()
    async def delUserNotif(self, indx):
        return await self.cell.delUserNotif(indx)

    @s_cell.adminapi()
    async def addUserNotif(self, useriden, mesgtype, *, mesgdata=None):
        return await self.cell.addUserNotif(useriden, mesgtype, mesgdata=mesgdata)

    @s_cell.adminapi()
    async def iterUserNotifs(self, useriden, *, size=None):
        async for item in self.cell.iterUserNotifs(useriden, size=size):
            yield item

    @s_cell.adminapi()
    async def watchAllUserNotifs(self, *, offs=None):
        async for item in self.cell.watchAllUserNotifs(offs=offs):
            yield item

    @s_cell.adminapi()
    async def getHttpExtApiByPath(self, path):
        return await self.cell.getHttpExtApiByPath(path)

    async def getViewDef(self, iden):
        '''
        Get a view definition by iden.
        '''
        return await self.cell.getViewDef(iden, user=self.user)

    async def _reqVaultUser(self, user):
        if user is None or user == self.user.iden:
            return self.user

        self.user.reqAdmin()
        return await self.cell.auth.reqUser(user)

    async def getVaults(self, *, user=None):
        '''
        Get the vaults a user can read.

        Args:
            user (str|None): The iden of the user to check permissions for. Defaults to the caller.
                Specifying another user requires admin.

        Notes:
            Vault secrets are removed unless the user has edit permission on the vault.

        Raises:
            synapse.exc.AuthDeny: A non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.

        Returns:
            list: A list of vault definitions.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.getVaults(user=user)

    async def getVault(self, iden, *, user=None):
        '''
        Get a vault by iden.

        Args:
            iden (str): The iden of the vault.
            user (str|None): The iden of the user to check permissions for. Defaults to the caller.
                Specifying another user requires admin.

        Notes:
            Vault secrets are removed unless the user has edit permission on the vault.

        Raises:
            synapse.exc.AuthDeny: The user does not have read permission on the vault, or a
                non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.

        Returns:
            dict|None: The vault definition, or None if the vault does not exist.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.getVault(iden, user=user)

    async def getVaultByName(self, name, *, user=None):
        '''
        Get a vault by name.

        Args:
            name (str): The name of the vault.
            user (str|None): The iden of the user to check permissions for. Defaults to the caller.
                Specifying another user requires admin.

        Notes:
            Vault secrets are removed unless the user has edit permission on the vault.

        Raises:
            synapse.exc.AuthDeny: The user does not have read permission on the vault, or a
                non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.

        Returns:
            dict|None: The vault definition, or None if the vault does not exist.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.getVaultByName(name, user=user)

    async def getVaultByType(self, vtype, *, scope=None, user=None):
        '''
        Get the vault of a given type for a user.

        If `scope` is not specified, the user, role, and global scopes are searched in that order.

        Args:
            vtype (str): The vault type.
            scope (str|None): The vault scope to get (user, role, or global).
            user (str|None): The iden of the user to get the vault for. Defaults to the caller.
                Specifying another user requires admin.

        Notes:
            Vault secrets are removed unless the user has edit permission on the vault.

        Raises:
            synapse.exc.BadArg: An invalid scope was specified.
            synapse.exc.AuthDeny: The user does not have read permission on the vault, or a
                non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.

        Returns:
            dict|None: The vault definition, or None if no matching vault exists.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.getVaultByType(vtype, user.iden, scope=scope, user=user)

    async def addVault(self, vdef, *, user=None):
        '''
        Add a vault.

        Non-admin users may only add unscoped vaults and user vaults they own.

        Args:
            vdef (dict): The vault definition, containing name, type, scope, owner, secrets, and configs.
            user (str|None): The iden of the user to add the vault as. Defaults to the caller.
                Specifying another user requires admin.

        Raises:
            synapse.exc.AuthDeny: The user may not add the vault, or a non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.
            synapse.exc.DupName: A vault with the same name, or type, scope, and owner already exists.
            synapse.exc.SchemaViolation: The vault definition is invalid.

        Returns:
            str: The iden of the new vault.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.addVault(vdef, user=user)

    async def modVault(self, vdef, *, user=None):
        '''
        Replace a vault with a full vault definition.

        Changing the vault configs, secrets, or name requires edit permission on the vault.
        Changing the vault permissions requires admin permission on the vault. The vault
        type, scope, and owner cannot be changed.

        Args:
            vdef (dict): The full vault definition, including the vault iden.
            user (str|None): The iden of the user to modify the vault as. Defaults to the caller.
                Specifying another user requires admin.

        Raises:
            synapse.exc.AuthDeny: The user does not have the required permission on the vault,
                or a non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.
            synapse.exc.NoSuchIden: The vault does not exist.
            synapse.exc.BadArg: The vault definition changes an immutable field or is invalid.
            synapse.exc.SchemaViolation: The vault definition is invalid.

        Returns:
            dict: The updated vault definition.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.modVault(vdef, user=user)

    async def setVaultPerm(self, viden, iden, level, *, user=None):
        '''
        Set the permission level of a user or role on a vault.

        Requires admin permission on the vault.

        Args:
            viden (str): The iden of the vault.
            iden (str): The iden of the user or role to set the permission for.
            level (int|None): The permission level, or None to remove the permission.
            user (str|None): The iden of the user to set the permission as. Defaults to the caller.
                Specifying another user requires admin.

        Raises:
            synapse.exc.AuthDeny: The user does not have admin permission on the vault, or a
                non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.
            synapse.exc.NoSuchIden: The vault, or user or role, does not exist.

        Returns:
            dict: The updated vault definition.
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.setVaultPerm(viden, iden, level, user=user)

    async def delVault(self, iden, *, user=None):
        '''
        Delete a vault.

        Requires admin permission on the vault.

        Args:
            iden (str): The iden of the vault.
            user (str|None): The iden of the user to delete the vault as. Defaults to the caller.
                Specifying another user requires admin.

        Raises:
            synapse.exc.AuthDeny: The user does not have admin permission on the vault, or a
                non-admin specified another user.
            synapse.exc.NoSuchUser: The specified user does not exist.

        Returns:
            None
        '''
        user = await self._reqVaultUser(user)
        return await self.cell.delVault(iden, user=user)

def _rsaLoadDecrypt(privbyts, byts):
    # load the RSA private key + decrypt; pure crypto (no slab access) so it is safe
    # to run in an executor thread
    return s_rsa.PriKey.load(privbyts).decrypt(byts)

class Cortex(s_oauth.OAuthMixin, s_axon.HasAxon, s_jsonstor.HasJsonStor, s_cell.Cell):  # type: ignore
    '''
    A Cortex implements the Synapse hypergraph.
    '''

    PKG_PROVIDES = ('synapse',)

    celltype = 'cortex'

    # The Vertex Hub location for $lib.vertex is fixed (not a config option); tests
    # override these on the instance to point at a local mock hub.
    _vertex_hub_url = s_const.VERTEX_HUB_URL
    _vertex_hub_ssl_verify = True

    # For the cortex, nexslog:en defaults to True
    confbase = copy.deepcopy(s_cell.Cell.confbase)
    confbase['nexslog:en']['default'] = True  # type: ignore
    confbase['parent']['hidedocs'] = False  # type: ignore
    confbase['parent']['hidecmdl'] = False  # type: ignore

    confbase['safemode']['hidecmdl'] = False
    confbase['safemode']['description'] = (
        'Enable safe-mode which disables crons, triggers, dmons, Storm '
        'package onload handlers, and view merge tasks.'
    )

    confdefs = {
        'layers:cache:size': {
            'default': None,
            'description': 'Default nid cache size for new layers.',
            'type': ['integer', 'null'],
        },
        'max:nodes': {
            'description': 'Maximum number of nodes which are allowed to be stored in a Cortex.',
            'type': 'integer',
            'minimum': 1,
            'hidecmdl': True,
        },
        'storm:log': {
            'default': False,
            'description': 'Log Storm queries via system logger.',
            'type': 'boolean'
        },
        'storm:log:level': {
            'default': 'INFO',
            'description': 'Logging log level to emit Storm logs at.',
            'type': [
                'integer',
                'string',
            ],
        },
        'storm:interface:scrape': {
            'default': True,
            'description': 'Enable Storm scrape interfaces when using $lib.scrape APIs.',
            'type': 'boolean',
        },
        'http:proxy': {
            'description': 'An aiohttp-socks compatible proxy URL to use Storm HTTP API.',
            'type': 'string',
        },
        'tls:ca:dir': {
            'description': 'An optional directory of CAs which are added to the TLS CA chain for Storm HTTP API calls.',
            'type': 'string',
        },
    }

    cellapi = CoreApi
    viewapi = s_view.ViewApi
    layerapi = s_layer.LayerApi

    _mcp_ctor = s_mcp.CortexMcp

    viewctor = s_view.View.anit
    layrctor = s_layer.Layer.anit

    # phase 2 - service storage
    async def initServiceStorage(self):

        # NOTE: we may not make *any* nexus actions in this method
        self.macrodb = self.slab.initdb('storm:macros')
        self.counterdb = self.slab.initdb('counters')
        self.httpextapidb = self.slab.initdb('http:ext:apis')
        self.viewhookdb = self.slab.initdb('view:hooks')

        await self.initCellVers('cortex:storage', (self._migrateVertexDeployment,))
        await self.initCellVers('cortex:defaults')

        self.viewmeta = self.slab.initdb('view:meta')

        self.views = {}
        self.layers = {}
        self.layeroffs = await self.slab.getHotCount('layeroffs')
        self.viewsbylayer = collections.defaultdict(list)

        self.stormcmds = {}
        self._stormdocs = None

        # iden: pending Storm input request; only populated on the leader.
        self.storminputs = {}

        self.maxnodes = self.conf.get('max:nodes')
        self.nodecount = 0

        self.migration = False
        self._migration_lock = asyncio.Lock()
        if __debug__:
            self._migration_evnt = asyncio.Event()

        self.stormmods = {}     # name: mdef
        self.stormpkgs = {}     # name: pkgdef
        self.stormvars = None   # type: s_lmdbslab.SafeKeyVal
        self.stormpkgvars = {}   # type: Dict[str, s_lmdbslab.SafeKeyVal]
        self.stormpkgstate = {}  # type: Dict[str, s_lmdbslab.SafeKeyVal]

        # name: running onload / uninstall task for a package. Only populated while
        # the cortex is active.
        self.stormpkgonload = {}
        self.stormpkguninsttask = {}

        # storm services, keyed by the cell type name of the service. a service
        # is unique by cell type for a deployment, so no separate iden is needed.
        self.svcs = {}

        # maps a storm package name to the cell type name of the service which
        # delivered it. built from the service defs, so it survives a restart
        # with the service offline.
        self.pkgsvcs = {}

        # runtime-only ( not persisted ) set of cell type names for storm
        # services we have auto-added from AHA discovery. The AHA topo stream
        # replays svc:add for its whole snapshot on every reconnect, so this
        # guards against re-adding a discovered service -- including one that has
        # since been removed with delStormSvc.
        self.ahastormsvcs = set()

        self._runtLiftFuncs = {}
        self._runtPropSetFuncs = {}
        self._runtPropDelFuncs = {}

        self.tagvalid = s_cache.FixedCache(self._isTagValid, size=1000)
        self.tagprune = s_cache.FixedCache(self._getTagPrune, size=1000)
        self.tagnorms = s_cache.FixedCache(self._getTagNorm, size=1000)

        self.querycache = s_cache.FixedCache(self._getStormQuery, size=10000)
        self.stormcryptcache = s_cache.FixedCache(self._decStormText, size=10000)

        # $lib.crypto.jwt JWKS caches: jwks_uri -> (expiry_epoch_seconds, jwkset) and
        # jwks_uri -> asyncio.Lock for per-uri single-flight fetching.
        self.jwkscache = {}
        self.jwkslocks = {}

        # per-deployment package seeds are stored RSA-encrypted to our deployment
        # key; cache their decryption (keyed by the encrypted seed)
        self.deployseedcache = s_cache.FixedCache(self._decDeploySeed, size=10000)

        # re-key per-deployment Storm packages when the deployment key rotates
        self.metahooks['vertex:deployment'] = self._onSetMetaVertexDeployment

        # undocumented dev-only overrides for the otherwise-fixed Vertex Hub location
        # (e.g. to point $lib.vertex at a local hub with a self-signed cert)
        if (huburl := os.environ.get('SYNDEV_VERTEX_HUB_URL')) is not None:
            self._vertex_hub_url = huburl

        if (sslverify := s_common.envbool('SYNDEV_VERTEX_HUB_SSL_VERIFY', defval=None)) is not None:
            self._vertex_hub_ssl_verify = sslverify

        self.libroot = (None, {}, {})
        self.stormlibs = []

        self.view = None  # The default/main view

        self._cortex_permdefs = []
        self._initCorePerms()

        # Reset the storm:log:level from the config value to an int for internal use.
        self.conf['storm:log:level'] = s_logging.normLogLevel(self.conf.get('storm:log:level'))
        self.stormlog = self.conf.get('storm:log')
        self.stormloglvl = self.conf.get('storm:log:level')

        # generic fini handler for the Cortex
        self.onfini(self._onCoreFini)

        self.cortexdata = self.slab.getSafeKeyVal('cortex')

        # this must come before any package load: a pkgdef "vaults" field is
        # checked against the registered vault types as the package loads.
        self._initVaults()

        await self._initCoreInfo()
        self._initStormLibs()

        self.modsbyiface = {}
        self.stormiface_scrape = self.conf.get('storm:interface:scrape')

        self._initCortexHttpApi()
        self._exthttpapis = {}  # iden -> adef; relies on cpython ordered dictionary behavior.
        self._exthttpapiorder = b'exthttpapiorder'
        self._exthttpapicache = s_cache.FixedCache(self._getHttpExtApiByPath, size=1000)
        self._initCortexExtHttpApi()

        self.viewhooks = {}  # iden -> hdef
        self._initViewHooks()

        self.model = s_datamodel.Model(core=self)
        self._localmodeldefs = []
        self._mainlinehash = None
        self._loadedhash = None

        await self._loadModels()
        await self.initCellVers('cortex:extmodel', (self._migrateExtPropDepr,))
        await self._loadExtModel()
        await self._initStormCmds()

        # Initialize our storage and views. The HasAxon and HasJsonStor mixins
        # set up our axon and jsonstor ( embedded or aha-resolved ) via the
        # initServiceStorage() chain.
        await super().initServiceStorage()

        await self._initLayerV3Stor()
        await self._initCoreLayers()
        await self._initCoreViews()
        self.onfini(self._finiStor)
        await self._initCoreQueues()

        self.addHealthFunc(self._cortexHealth)

        await self._initOAuthManager()

        self.stormdmondefs = self.cortexdata.getSubKeyVal('storm:dmons:')
        self.stormdmons = await s_storm.DmonManager.anit(self)
        self.onfini(self.stormdmons)
        await self._initStormDmons()

        self.agenda = await s_agenda.Agenda.anit(self)
        self.onfini(self.agenda)

        await self._initStormGraphs()

        self.tagmeta = self.cortexdata.getSubKeyVal('tagmeta:')
        self.cmddefs = self.cortexdata.getSubKeyVal('storm:cmds:')
        self.pkgdefs = self.cortexdata.getSubKeyVal('storm:packages:')
        self.pkguninst = self.cortexdata.getSubKeyVal('storm:pkg:uninstall:')
        self.svcdefs = self.cortexdata.getSubKeyVal('storm:services:')
        self.quedefs = self.cortexdata.getSubKeyVal('storm:queues:')

        await self._initDeprLocks()
        await self._warnDeprLocks()

        # map each service delivered package back to the service which delivered
        # it before any packages load, so they regain their provenance on startup
        # even while the services are offline.
        for svcname, sdef in self.svcdefs.items():
            pkgname = sdef.get('pkgname')
            if pkgname is not None:
                self.pkgsvcs[pkgname] = svcname

        await self._initPureStormCmds()

        self.dynitems.update({
            'cron': self.agenda,
            'cortex': self,
        })

    def getStormMacro(self, name, user=None):

        if not name:
            raise s_exc.BadArg(mesg='Macro names must be at least 1 character long')

        if len(name) > 491:
            raise s_exc.BadArg(mesg='Macro names may only be up to 491 chars.')

        byts = self.slab.get(name.encode(), db=self.macrodb)
        if byts is None:
            return None

        mdef = s_msgpack.un(byts)

        if user is not None:
            mesg = f'User requires read permission on macro: {name}.'
            self._reqEasyPerm(mdef, user, s_cell.PERM_READ, mesg=mesg)

        return mdef

    def reqStormMacro(self, name, user=None):

        mdef = self.getStormMacro(name)
        if mdef is None:
            raise s_exc.NoSuchName(mesg=f'Macro name not found: {name}')

        if user is not None:
            mesg = f'User requires read permission on macro: {name}.'
            self._reqEasyPerm(mdef, user, s_cell.PERM_READ, mesg=mesg)

        return mdef

    def _reqStormMacroPerm(self, user, name, level):
        mdef = self.reqStormMacro(name)
        mesg = f'User requires {s_cell.permnames.get(level)} permission on macro: {name}'

        if level == s_cell.PERM_EDIT and (
            user.allowed(('macro', 'edit')) or
            user.allowed(('macro', 'admin'))):
            return mdef

        if level == s_cell.PERM_ADMIN and user.allowed(('macro', 'admin')):
            return mdef

        self._reqEasyPerm(mdef, user, level, mesg=mesg)
        return mdef

    async def addStormMacro(self, mdef, user=None):

        if user is None:
            user = self.auth.rootuser

        user.confirm(('macro', 'add'), default=True)

        mdef = self._initStormMacro(mdef, user=user)

        reqValidStormMacro(mdef)

        return await self._push('storm:macro:add', mdef)

    def _initStormMacro(self, mdef, user=None):

        if user is None:
            user = self.auth.rootuser

        mdef['iden'] = s_common.guid()

        now = s_common.now()

        mdef.setdefault('updated', now)
        mdef.setdefault('created', now)

        mdef['creator'] = user.iden

        mdef.setdefault('storm', '')
        self._initEasyPerm(mdef)

        mdef['permissions']['users'][user.iden] = s_cell.PERM_ADMIN

        return mdef

    @s_nexus.Pusher.onPush('storm:macro:add', reader=False)
    async def _addStormMacro(self, mdef):
        name = mdef.get('name')
        reqValidStormMacro(mdef)

        # idempotency protection...
        oldv = self.getStormMacro(name)
        if oldv is not None and oldv.get('iden') != mdef.get('iden'):
            raise s_exc.BadArg(mesg=f'Duplicate macro name: {name}')

        await self.slab.put(name.encode(), s_msgpack.en(mdef), db=self.macrodb)
        await self.feedBeholder('storm:macro:add', {'macro': mdef})
        return mdef

    async def delStormMacro(self, name, user=None):

        if user is not None:
            self._reqStormMacroPerm(user, name, s_cell.PERM_ADMIN)

        return await self._push('storm:macro:del', name)

    @s_nexus.Pusher.onPush('storm:macro:del', reader=False)
    async def _delStormMacro(self, name):
        if not name:
            raise s_exc.BadArg(mesg='Macro names must be at least 1 character long')

        byts = self.slab.pop(name.encode(), db=self.macrodb)

        if byts is not None:
            macro = s_msgpack.un(byts)
            await self.feedBeholder('storm:macro:del', {'name': name, 'iden': macro.get('iden')})
            return macro

    async def modStormMacro(self, name, info, user=None):
        if user is not None:
            self._reqStormMacroPerm(user, name, s_cell.PERM_EDIT)
        return await self._push('storm:macro:mod', name, info)

    @s_nexus.Pusher.onPush('storm:macro:mod', reader=False)
    async def _modStormMacro(self, name, info):

        mdef = self.getStormMacro(name)
        if mdef is None:
            return

        mdef.update(info)

        reqValidStormMacro(mdef)

        newname = info.get('name')
        if newname is not None and newname != name:

            byts = self.slab.get(newname.encode(), db=self.macrodb)
            if byts is not None:
                raise s_exc.DupName(mesg=f'A macro named {newname} already exists!', name=newname)

            await self.slab.put(newname.encode(), s_msgpack.en(mdef), db=self.macrodb)
            self.slab.pop(name.encode(), db=self.macrodb)
        else:
            await self.slab.put(name.encode(), s_msgpack.en(mdef), db=self.macrodb)

        await self.feedBeholder('storm:macro:mod', {'macro': mdef, 'info': info})
        return mdef

    async def setStormMacroPerm(self, name, scope, iden, level, user=None):

        if user is not None:
            self._reqStormMacroPerm(user, name, s_cell.PERM_ADMIN)

        return await self._push('storm:macro:set:perm', name, scope, iden, level)

    @s_nexus.Pusher.onPush('storm:macro:set:perm', reader=False)
    async def _setStormMacroPerm(self, name, scope, iden, level):

        mdef = self.reqStormMacro(name)
        await self._setEasyPerm(mdef, scope, iden, level)

        reqValidStormMacro(mdef)

        await self.slab.put(name.encode(), s_msgpack.en(mdef), db=self.macrodb)

        info = {
            'scope': scope,
            'iden': iden,
            'level': level
        }

        await self.feedBeholder('storm:macro:set:perm', {'macro': mdef, 'info': info})
        return mdef

    async def getStormMacros(self, user=None):

        retn = []

        for lkey, byts in self.slab.scanByFull(db=self.macrodb):

            await asyncio.sleep(0)

            mdef = s_msgpack.un(byts)

            if user is not None and not self._hasEasyPerm(mdef, user, s_cell.PERM_READ):
                continue

            retn.append(mdef)

        return retn

    def getCounter(self, iden):
        '''
        Get a counter definition by iden, or None if it does not exist.
        '''
        if not isinstance(iden, str) or not s_common.isguid(iden):
            raise s_exc.BadArg(mesg=f'Invalid counter iden: {iden}')

        byts = self.slab.get(s_common.uhex(iden), db=self.counterdb)
        if byts is None:
            return None

        return s_msgpack.un(byts)

    def reqCounter(self, iden):
        '''
        Get a counter definition by iden, or raise NoSuchIden if it does not exist.
        '''
        cdef = self.getCounter(iden)
        if cdef is None:
            raise s_exc.NoSuchIden(mesg=f'Counter not found: {iden}', iden=iden)

        return cdef

    async def getCounters(self):
        '''
        Yield every counter definition.
        '''
        for lkey, byts in self.slab.scanByFull(db=self.counterdb):
            await asyncio.sleep(0)
            yield s_msgpack.un(byts)

    async def addCounter(self, cdef):
        '''
        Add a counter which starts at 0.

        Args:
            cdef (dict): The counter definition. It requires a name, and may give a creator and iden.

        Returns:
            dict: The new counter definition.
        '''
        cdef = dict(cdef)

        iden = cdef.setdefault('iden', s_common.guid())
        if self.getCounter(iden) is not None:
            raise s_exc.DupIden(mesg=f'A counter with iden {iden} already exists.', iden=iden)

        now = s_common.now()
        cdef['created'] = now
        cdef['updated'] = now
        cdef['next'] = 0
        cdef['nexsoffs'] = -1

        creator = cdef.setdefault('creator', self.auth.rootuser.iden)

        self._initEasyPerm(cdef)
        cdef['permissions']['users'][creator] = s_cell.PERM_ADMIN

        reqValidCounterDef(cdef)

        return await self._push('counter:add', cdef)

    @s_nexus.Pusher.onPush('counter:add', reader=False)
    async def _addCounter(self, cdef):

        reqValidCounterDef(cdef)

        oldv = self.getCounter(cdef['iden'])
        if oldv is not None:
            return oldv

        await self.slab.put(s_common.uhex(cdef['iden']), s_msgpack.en(cdef), db=self.counterdb)
        return cdef

    async def setCounterName(self, iden, name):
        '''
        Set the name of a counter.
        '''
        cdef = self.reqCounter(iden)
        cdef['name'] = name
        reqValidCounterDef(cdef)

        return await self._push('counter:set:name', iden, name, s_common.now())

    @s_nexus.Pusher.onPush('counter:set:name', reader=False)
    async def _setCounterName(self, iden, name, updated):

        cdef = self.getCounter(iden)
        if cdef is None:
            return None

        cdef['name'] = name
        cdef['updated'] = updated
        reqValidCounterDef(cdef)

        await self.slab.put(s_common.uhex(iden), s_msgpack.en(cdef), db=self.counterdb)
        return cdef

    def _reqCounterValu(self, valu):

        if not isinstance(valu, int) or isinstance(valu, bool):
            raise s_exc.BadArg(mesg=f'Counter values must be integers: {valu!r}')

        if valu < s_const.COUNTER_MIN or valu > s_const.COUNTER_MAX:
            mesg = f'Counter values must be between {s_const.COUNTER_MIN} and {s_const.COUNTER_MAX}: {valu}'
            raise s_exc.BadArg(mesg=mesg)

        return valu

    async def setCounterNext(self, iden, valu):
        '''
        Set the value the next call to getCounterNext() returns for a counter.
        '''
        self._reqCounterValu(valu)
        self.reqCounter(iden)

        return await self._push('counter:set:next', iden, valu, s_common.now())

    @s_nexus.Pusher.onPush('counter:set:next', passitem=True, reader=False)
    async def _setCounterNext(self, iden, valu, updated, nexsitem):

        cdef = self.getCounter(iden)
        if cdef is None:
            return None

        self._reqCounterValu(valu)

        cdef['next'] = valu
        cdef['updated'] = updated
        cdef['nexsoffs'] = nexsitem[0]

        await self.slab.put(s_common.uhex(iden), s_msgpack.en(cdef), db=self.counterdb)
        return cdef

    async def setCounterPerm(self, iden, useriden, level):
        '''
        Set the permission level of a user or role on a counter.

        Args:
            iden (str): The iden of the counter.
            useriden (str): The iden of the user or role.
            level (int|None): The easyperm level, or None to remove the permission.

        Returns:
            dict: The updated counter definition.
        '''
        cdef = self.reqCounter(iden)

        scope = 'users'
        ident = self.auth.user(useriden)
        if ident is None:
            scope = 'roles'
            ident = self.auth.role(useriden)
            if ident is None:
                raise s_exc.NoSuchIden(mesg=f'Iden {useriden} is not a valid user or role.', iden=useriden)

        # validate against the fetched copy; only the change is pushed
        await self._setEasyPerm(cdef, scope, ident.iden, level)
        reqValidCounterDef(cdef)

        cdef = await self._push('counter:set:perm', iden, scope, ident.iden, level)
        if cdef is None:
            raise s_exc.NoSuchIden(mesg=f'Counter not found: {iden}', iden=iden)

        return cdef

    @s_nexus.Pusher.onPush('counter:set:perm', reader=False)
    async def _setCounterPerm(self, iden, scope, useriden, level):

        cdef = self.getCounter(iden)
        if cdef is None:
            return None

        perms = cdef['permissions'][scope]
        if level is None:
            perms.pop(useriden, None)
        else:
            perms[useriden] = level

        reqValidCounterDef(cdef)

        await self.slab.put(s_common.uhex(iden), s_msgpack.en(cdef), db=self.counterdb)
        return cdef

    async def delCounter(self, iden):
        '''
        Delete a counter.
        '''
        self.reqCounter(iden)
        return await self._push('counter:del', iden)

    @s_nexus.Pusher.onPush('counter:del', reader=False)
    async def _delCounter(self, iden):

        byts = self.slab.pop(s_common.uhex(iden), db=self.counterdb)
        if byts is None:
            return None

        return s_msgpack.un(byts)

    @s_cell.from_leader
    async def getCounterNext(self, iden):
        '''
        Return the next value of a counter and advance it.

        Notes:
            A mirror asks the leader, so every caller gets a distinct value.
        '''
        cdef = self.reqCounter(iden)
        if cdef['next'] >= s_const.COUNTER_MAX:
            raise s_exc.BadState(mesg=f'Counter {iden} has reached its maximum value.', iden=iden)

        valu = await self._push('counter:next', iden)
        if valu is None:
            # the counter was deleted or reached its maximum after the check
            self.reqCounter(iden)
            raise s_exc.BadState(mesg=f'Counter {iden} has reached its maximum value.', iden=iden)

        return valu

    @s_nexus.Pusher.onPush('counter:next', passitem=True, reader=False)
    async def _getCounterNext(self, iden, nexsitem):

        cdef = self.getCounter(iden)
        if cdef is None:
            return None

        # a replay of an applied entry returns the value it already issued
        offs = nexsitem[0]
        if cdef['nexsoffs'] == offs:
            return cdef['next'] - 1

        valu = cdef['next']
        if valu >= s_const.COUNTER_MAX:
            return None

        cdef['next'] = valu + 1
        cdef['nexsoffs'] = offs

        await self.slab.put(s_common.uhex(iden), s_msgpack.en(cdef), db=self.counterdb)
        return valu

    @s_cell.from_leader
    async def getCounterValue(self, iden):
        '''
        Return the value the next call to getCounterNext() returns for a counter.

        Notes:
            A mirror asks the leader, so the value is never behind it.
        '''
        return self.reqCounter(iden)['next']

    async def getStormIfaces(self, name):

        mods = self.modsbyiface.get(name)
        if mods is not None:
            return mods

        mods = []
        for moddef in self.stormmods.values():

            ifaces = moddef.get('interfaces')
            if ifaces is None:
                continue

            if name not in ifaces:
                continue

            mods.append(moddef)

        self.modsbyiface[name] = tuple(mods)
        return mods

    def _initCorePerms(self):
        self._cortex_permdefs.extend((
            {'perm': ('axon',), 'gate': 'cortex',
             'desc': 'Controls all Axon permissions.'},
            {'perm': ('axon', 'upload'), 'gate': 'cortex',
             'desc': 'Controls the ability to upload a file to the Axon.'},
            {'perm': ('axon', 'get'), 'gate': 'cortex',
             'desc': 'Controls the ability to retrieve a file from the Axon.'},
            {'perm': ('axon', 'has'), 'gate': 'cortex',
             'desc': 'Controls the ability to check if the Axon contains a file.'},
            {'perm': ('axon', 'del'), 'gate': 'cortex',
             'desc': 'Controls the ability to remove a file from the Axon.'},
            {'perm': ('axon', 'wput'), 'gate': 'cortex',
             'desc': 'Controls the ability to push a file from the Axon to a URL.'},

            {'perm': ('layer',), 'gate': 'cortex',
             'desc': 'Controls all layer permissions.'},
            {'perm': ('layer', 'add'), 'gate': 'cortex',
             'desc': 'Controls the ability to add Layers to the cortex.'},
            {'perm': ('layer', 'del'), 'gate': 'layer',
             'desc': 'Controls the ability to delete a Layer.'},

            {'perm': ('layer', 'set'), 'gate': 'layer',
             'desc': 'Controls setting any layer property.'},
            {'perm': ('layer', 'set', 'name'), 'gate': 'layer',
             'desc': 'Controls the ability set a layer name.'},
            {'perm': ('layer', 'set', 'desc'), 'gate': 'layer',
             'desc': 'Controls the ability set a layer description.'},
            {'perm': ('layer', 'set', 'readonly'), 'gate': 'layer',
             'desc': 'Controls the ability set a layer readonly.'},

            {'perm': ('layer', 'write'), 'gate': 'layer',
             'desc': 'Controls the ability to write to a Layer.'},

            {'perm': ('model', 'admin'), 'gate': 'cortex',
             'desc': 'Controls the ability to modify the extended data model.'},

            {'perm': ('node',), 'gate': 'layer',
             'desc': 'Controls all node edits in a layer.'},
            {'perm': ('node', 'add'), 'gate': 'layer',
             'desc': 'Controls adding any form of node in a layer.'},
            {'perm': ('node', 'del'), 'gate': 'layer',
             'desc': 'Controls removing any form of node in a layer.'},

            {'perm': ('node', 'add', '<form>'), 'gate': 'layer',
             'ex': 'node.add.inet:ipv4',
             'desc': 'Controls adding a specific form of node in a layer.'},
            {'perm': ('node', 'del', '<form>'), 'gate': 'layer',
             'desc': 'Controls removing a specific form of node in a layer.'},

            {'perm': ('node', 'edge'), 'gate': 'layer',
             'desc': 'Controls all node edge permissions in a layer.'},
            {'perm': ('node', 'edge', 'add'), 'gate': 'layer',
             'desc': 'Controls adding light edges to a node.'},
            {'perm': ('node', 'edge', 'del'), 'gate': 'layer',
             'desc': 'Controls adding light edges to a node.'},

            {'perm': ('node', 'edge', 'add', '<verb>'), 'gate': 'layer',
             'desc': 'Controls adding a specific light edge to a node.'},
            {'perm': ('node', 'edge', 'del', '<verb>'), 'gate': 'layer',
             'desc': 'Controls adding a specific light edge to a node.'},

            {'perm': ('node', 'tag'), 'gate': 'layer',
             'desc': 'Controls editing any tag on any node in a layer.'},
            {'perm': ('node', 'tag', 'add'), 'gate': 'layer',
             'desc': 'Controls adding any tag on any node in a layer.'},
            {'perm': ('node', 'tag', 'del'), 'gate': 'layer',
             'desc': 'Controls removing any tag on any node in a layer.'},

            {'perm': ('node', 'tag', 'add', '<tag>'), 'gate': 'layer',
             'ex': 'node.tag.add.cno.mal.redtree',
             'desc': 'Controls adding a specific tag on any node in a layer.'},
            {'perm': ('node', 'tag', 'del', '<tag>'), 'gate': 'layer',
             'ex': 'node.tag.del.cno.mal.redtree',
             'desc': 'Controls removing a specific tag on any node in a layer.'},

            {'perm': ('node', 'prop'), 'gate': 'layer',
             'desc': 'Controls editing any prop on any node in the layer.'},

            {'perm': ('node', 'prop', 'set'), 'gate': 'layer',
             'desc': 'Controls setting any prop on any node in a layer.'},
            {'perm': ('node', 'prop', 'set', '<form>'), 'gate': 'layer',
             'ex': 'node.prop.set.inet:ipv4',
             'desc': 'Controls setting any property on a form of node in a layer.'},
            {'perm': ('node', 'prop', 'set', '<form>', '<prop>'), 'gate': 'layer',
             'ex': 'node.prop.set.inet:ipv4.asn',
             'desc': 'Controls setting a specific property on a form of node in a layer.'},

            {'perm': ('node', 'prop', 'del'), 'gate': 'layer',
             'desc': 'Controls removing any prop on any node in a layer.'},
            {'perm': ('node', 'prop', 'del', '<form>'), 'gate': 'layer',
             'ex': 'node.prop.del.inet:ipv4',
             'desc': 'Controls removing any property from a form of node in a layer.'},
            {'perm': ('node', 'prop', 'del', '<form>', '<prop>'), 'gate': 'layer',
             'ex': 'node.prop.del.inet:ipv4.asn',
             'desc': 'Controls removing a specific property from a form of node in a layer.'},

            {'perm': ('node', 'data'), 'gate': 'layer',
             'desc': 'Controls all node data permissions in a layer.'},
            {'perm': ('node', 'data', 'set'), 'gate': 'layer',
             'desc': 'Permits a user to set node data in a given layer.'},
            {'perm': ('node', 'data', 'set', '<varname>'), 'gate': 'layer',
              'ex': 'node.data.set.hehe',
             'desc': 'Permits a user to set node data in a given layer for a specific key.'},
            {'perm': ('node', 'data', 'del'), 'gate': 'layer',
             'desc': 'Permits a user to remove node data in a given layer.'},
            {'perm': ('node', 'data', 'del', '<varname>'), 'gate': 'layer',
             'ex': 'node.data.del.hehe',
             'desc': 'Permits a user to remove node data in a given layer for a specific key.'},

            {'perm': ('pkg',), 'gate': 'cortex',
             'desc': 'Controls all package permissions.'},
            {'perm': ('pkg', 'add'), 'gate': 'cortex',
             'desc': 'Controls access to adding storm packages.'},
            {'perm': ('pkg', 'del'), 'gate': 'cortex',
             'desc': 'Controls access to deleting storm packages, including uninstalling them and removing their vaults.'},

            {'perm': ('storm',), 'gate': 'cortex',
             'desc': 'Controls all Storm permissions.'},

            {'perm': ('storm', 'sudo'), 'gate': 'cortex',
            'desc': 'Allows the user to run Storm as a global admin. This allows the user to bypass all permission checks.'},

            {'perm': ('graph',), 'gate': 'cortex',
             'desc': 'Controls all graph projection permissions.'},
            {'perm': ('graph', 'add'), 'gate': 'cortex',
             'desc': 'Controls access to add a graph projection.',
             'default': True},
            {'perm': ('macro',), 'gate': 'cortex',
             'desc': 'Controls all Storm macro permissions.'},
            {'perm': ('macro', 'add'), 'gate': 'cortex',
             'desc': 'Controls access to add a storm macro.',
             'default': True},
            {'perm': ('macro', 'admin'), 'gate': 'cortex',
             'desc': 'Controls access to edit/set/delete a storm macro.'},
            {'perm': ('macro', 'edit'), 'gate': 'cortex',
             'desc': 'Controls access to edit a storm macro.'},

            {'perm': ('view',), 'gate': 'cortex',
             'desc': 'Controls all view permissions.'},
            {'perm': ('view', 'add'), 'gate': 'cortex',
             'desc': 'Controls access to add a new view including forks.'},
            {'perm': ('view', 'del'), 'gate': 'view',
             'desc': 'Controls access to delete a view.'},
            {'perm': ('view', 'fork'), 'gate': 'view',
             'desc': 'Controls access to fork a view.'},
            {'perm': ('view', 'read'), 'gate': 'view',
             'desc': 'Controls read access to view.'},

            {'perm': ('view', 'set'), 'gate': 'view',
             'desc': 'Controls setting any view property.'},
            {'perm': ('view', 'set', 'name'), 'gate': 'view',
             'desc': 'Controls access to set a view name.'},
            {'perm': ('view', 'set', 'desc'), 'gate': 'view',
             'desc': 'Controls access to set a view description.'},
            {'perm': ('view', 'set', 'quorum'), 'gate': 'view',
             'desc': 'Controls access to set a view quorum status.'},
            {'perm': ('view', 'set', 'parent'), 'gate': 'view',
             'desc': 'Controls access to set a view parent view.'},
            {'perm': ('view', 'set', 'protected'), 'gate': 'view',
             'desc': 'Controls access to set a view protected status.'},
        ))
        for pdef in self._cortex_permdefs:
            s_schemas.reqValidPermDef(pdef)

    def _getPermDefs(self):

        permdefs = list(s_cell.Cell._getPermDefs(self))
        permdefs.extend(self._cortex_permdefs)

        for spkg in self._getStormPkgs():
            permdefs.extend(spkg.get('perms', ()))

        for (path, ctor) in self.stormlibs:
            permdefs.extend(ctor._storm_lib_perms)

        permdefs.sort(key=lambda x: x['perm'])

        return tuple(permdefs)

    async def initServiceRuntime(self):

        # do any post-nexus initialization here...

        if not self.safemode:
            self.addActiveCoro(self.agenda.runloop)

        await self._initStormSvcs()

        # while active, discover storm services registered with AHA and add
        # any previously unknown ones to ourselves automatically.
        self.addActiveCoro(self._runAhaStormSvcSync)

        # share ourself via the cell dmon as "cortex"
        # for potential default remote use
        self.dmon.share('cortex', self)

        return await super().initServiceRuntime()

    async def initServiceActive(self):

        await self.stormdmons.start()

        async def _runMigrations():
            await self.boss.promote('cortex:migration:layers', self.auth.rootuser, background=True, protected=True)

            # Run migrations when this cortex becomes active. This is to prevent
            # migrations getting skipped in a zero-downtime upgrade path
            # (upgrade mirror, promote mirror).
            try:
                await self._checkLayerModels()
            finally:
                if __debug__:
                    self._migration_evnt.set()

        if self.safemode:
            if __debug__:
                self._migration_evnt.set()
            return

        # clear stale agenda running status synchronously as part of becoming
        # the leader so a promotion does not complete ( and peers do not sync )
        # until the running status has been cleared.
        await self.agenda.clearRunningStatus()

        for view in self.views.values():
            await view.initTrigTask()
            await view.initMergeTask()

        for pkgdef in list(self.stormpkgs.values()):
            pkgname = pkgdef.get('name')

            # a package which is being uninstalled resumes its uninstall, and one
            # whose uninstall failed stays quiet until it is retried or deleted.
            if (status := self.pkguninst.get(pkgname)) is None:
                self._runStormPkgOnload(pkgdef)
            elif status.get('status') == 'uninstalling':
                self._initStormPkgUninstall(pkgname)

        # a passive cortex does not register storm service packages, so reconcile
        # them now that we are the leader. the service may have changed the
        # package it delivers while we were passive.
        self.runActiveTask(self._syncStormSvcPkgs())

        self.runActiveTask(_runMigrations())

        for vtdef in self.listVaultTypes():
            self.runActiveTask(self._migrateVaultType(vtdef['name']))

    async def initServicePassive(self):

        if __debug__:
            self._migration_evnt.clear()

        await self.stormdmons.stop()

        for view in self.views.values():
            await view.finiTrigTask()
            await view.finiMergeTask()

        self._failStormInputs('The Cortex is no longer the leader.')

    async def _execCellUpdates(self):
        await super()._execCellUpdates()

        persisted = self.cellinfo.get('cortex:model')
        oldhash = s_common.guid(s_common.flatten(persisted)) if persisted is not None else None

        if self._mainlinehash != oldhash:
            await self._push('model:set', self._mainlinemdefs)

    @s_nexus.Pusher.onPushAuto('model:lock:prop')
    async def setPropLocked(self, name, locked):
        prop = self.model.reqProp(name)
        if not self.readonly:
            self.modellocks.set(f'prop/{name}', locked)
        prop.locked = locked

    @s_nexus.Pusher.onPushAuto('model:lock:tagprop')
    async def setTagPropLocked(self, name, locked):
        prop = self.model.reqTagProp(name)
        if not self.readonly:
            self.modellocks.set(f'tagprop/{name}', locked)
        prop.locked = locked

    @s_nexus.Pusher.onPushAuto('model:depr:lock')
    async def setDeprLock(self, name, locked):

        todo = []

        prop = self.model.prop(name)
        if prop is not None and prop.deprecated:
            todo.append(prop)

        _type = self.model.type(name)
        if _type is not None and _type.deprecated:
            todo.append(_type)

        if not todo:
            mesg = 'setDeprLock() called on non-existant or non-deprecated form, property, or type.'
            raise s_exc.NoSuchProp(name=name, mesg=mesg)

        if not self.readonly:
            self.deprlocks.set(name, locked)

        for elem in todo:
            elem.locked = locked

    async def getDeprLocks(self):
        '''
        Return a dictionary of deprecated properties and their lock status.
        '''
        retn = {}

        for prop in self.model.props.values():
            if not prop.deprecated:
                continue

            retn[prop.full] = prop.locked

        return retn

    async def _warnDeprLocks(self):
        # Check for deprecated properties which are unused and unlocked
        deprs = await self.getDeprLocks()

        count = 0

        for propname, locked in deprs.items():
            if locked:
                continue

            prop = self.model.props.get(propname)

            for layr in self.layers.values():
                if layr.getPropCount(propname):
                    break

                if layr.getPropCount(prop.form.name, prop.name):
                    break
            else:
                count += 1

        if count:
            mesg = f'Detected {count} deprecated properties unlocked and not in use, '
            mesg += 'recommend locking (https://v.vtx.lk/deprlock).'
            logger.warning(mesg)

    async def reqValidStormGraph(self, gdef):
        for filt in gdef.get('filters', ()):
            await self.getStormQuery(filt)

        for pivo in gdef.get('pivots', ()):
            await self.getStormQuery(pivo)

        for form, rule in gdef.get('forms', {}).items():
            if form != '*' and self.model.form(form) is None:
                raise s_exc.NoSuchForm.init(form)

            for filt in rule.get('filters', ()):
                await self.getStormQuery(filt)

            for pivo in rule.get('pivots', ()):
                await self.getStormQuery(pivo)

    async def addStormGraph(self, gdef, user=None):

        if user is None:
            user = self.auth.rootuser

        user.confirm(('graph', 'add'), default=True)

        self._initEasyPerm(gdef)

        now = s_common.now()

        gdef['iden'] = s_common.guid()
        gdef['scope'] = 'user'
        gdef['creator'] = user.iden
        gdef['created'] = now
        gdef['updated'] = now
        gdef['permissions']['users'][user.iden] = s_cell.PERM_ADMIN

        s_schemas.reqValidGdef(gdef)

        await self.reqValidStormGraph(gdef)

        return await self._push('storm:graph:add', gdef)

    @s_nexus.Pusher.onPush('storm:graph:add', reader=False)
    async def _addStormGraph(self, gdef):
        s_schemas.reqValidGdef(gdef)

        await self.reqValidStormGraph(gdef)

        if gdef['scope'] == 'power-up':
            mesg = 'Power-up graph projections may only be added by power-ups.'
            raise s_exc.SynErr(mesg=mesg)

        iden = gdef['iden']
        if self.graphs.get(iden) is not None:
            return

        self.graphs.set(iden, gdef)

        await self.feedBeholder('storm:graph:add', {'gdef': gdef})
        return copy.deepcopy(gdef)

    def _reqStormGraphPerm(self, user, iden, level):
        gdef = self.graphs.get(iden)
        if gdef is None:
            gdef = self.pkggraphs.get(iden)

        if gdef is None:
            mesg = f'No graph projection with iden {iden} exists!'
            raise s_exc.NoSuchIden(mesg=mesg)

        if gdef['scope'] == 'power-up' and level > s_cell.PERM_READ:
            mesg = 'Power-up graph projections may not be modified.'
            raise s_exc.AuthDeny(mesg=mesg, user=user.iden, username=user.name)

        if user is not None:
            mesg = f'User requires {s_cell.permnames.get(level)} permission on graph: {iden}.'
            self._reqEasyPerm(gdef, user, level, mesg=mesg)

        return gdef

    async def delStormGraph(self, iden, user=None):
        self._reqStormGraphPerm(user, iden, s_cell.PERM_ADMIN)
        return await self._push('storm:graph:del', iden)

    @s_nexus.Pusher.onPush('storm:graph:del', reader=False)
    async def _delStormGraph(self, iden):
        gdef = self.graphs.pop(iden, None)
        if gdef is not None:
            await self.feedBeholder('storm:graph:del', {'iden': iden})
            return gdef

    async def getStormGraph(self, iden, user=None):
        gdef = self._reqStormGraphPerm(user, iden, s_cell.PERM_READ)
        return copy.deepcopy(gdef)

    async def getStormGraphs(self, user=None):

        for _, gdef in self.graphs.items():

            await asyncio.sleep(0)

            if user is not None and self._hasEasyPerm(gdef, user, s_cell.PERM_READ):
                yield copy.deepcopy(gdef)

        for gdef in self.pkggraphs.values():

            await asyncio.sleep(0)

            if user is not None and self._hasEasyPerm(gdef, user, s_cell.PERM_READ):
                yield copy.deepcopy(gdef)

    async def modStormGraph(self, iden, info, user=None):
        self._reqStormGraphPerm(user, iden, s_cell.PERM_EDIT)
        info['updated'] = s_common.now()
        return await self._push('storm:graph:mod', iden, info)

    @s_nexus.Pusher.onPush('storm:graph:mod', reader=False)
    async def _modStormGraph(self, iden, info):

        gdef = self._reqStormGraphPerm(None, iden, s_cell.PERM_EDIT)
        gdef = copy.deepcopy(gdef)
        gdef.update(info)

        s_schemas.reqValidGdef(gdef)

        await self.reqValidStormGraph(gdef)

        self.graphs.set(iden, gdef)

        await self.feedBeholder('storm:graph:mod', {'gdef': gdef})
        return copy.deepcopy(gdef)

    async def setStormGraphPerm(self, gden, scope, iden, level, user=None):
        self._reqStormGraphPerm(user, gden, s_cell.PERM_ADMIN)
        return await self._push('storm:graph:set:perm', gden, scope, iden, level, s_common.now())

    @s_nexus.Pusher.onPush('storm:graph:set:perm', reader=False)
    async def _setStormGraphPerm(self, gden, scope, iden, level, utime):

        gdef = self._reqStormGraphPerm(None, gden, s_cell.PERM_ADMIN)
        gdef = copy.deepcopy(gdef)
        gdef['updated'] = utime

        await self._setEasyPerm(gdef, scope, iden, level)

        s_schemas.reqValidGdef(gdef)

        self.graphs.set(gden, gdef)

        await self.feedBeholder('storm:graph:set:perm', {'gdef': gdef})
        return copy.deepcopy(gdef)

    async def addCoreQueue(self, qdef):
        qdef['created'] = s_common.now()
        if self.quedefs.get(qdef.get('name')) is not None:
            mesg = f'Queue named {qdef.get("name")} already exists!'
            raise s_exc.DupName(mesg=mesg)

        if qdef.get('iden') is None:
            qdef['iden'] = s_common.guid((self.iden, qdef.get("name")))

        s_schemas.reqValidQueueDef(qdef)
        return await self._push('queue:add', qdef)

    @s_nexus.Pusher.onPush('queue:add', reader=False)
    async def _addCoreQueue(self, qdef):
        iden = qdef.get('iden')
        name = qdef.get('name')

        if (cur_iden := self.quedefs.get(name)) is not None:
            if cur_iden != iden:
                mesg = f'Queue named {name} already exists!'
                raise s_exc.DupName(mesg=mesg)

        if self.multiqueue.exists(iden):
            return self.multiqueue.status(iden)

        self.auth.reqNoAuthGate(iden)

        user = await self.auth.reqUser(qdef.get('creator'))

        await self.auth.addAuthGate(iden, 'queue')
        await user.setAdmin(True, gateiden=iden, logged=False)

        self.quedefs.set(name, iden)
        await self.multiqueue.add(iden, qdef)
        return qdef

    async def listCoreQueues(self):
        return self.multiqueue.list()

    async def getCoreQueue(self, iden):
        '''
        Get the status of a queue by iden.

        Args:
            iden (str): The iden of the queue.

        Returns:
            (dict or None): The meta data of the queue if exists.
        '''
        if self.multiqueue.exists(iden):
            return self.multiqueue.status(iden)
        return

    async def reqCoreQueue(self, iden):
        if (info := await self.getCoreQueue(iden)) is None:
            raise s_exc.NoSuchIden(mesg=f'No queue with iden {iden}', iden=iden)
        return info

    async def reqCoreQueueByName(self, name):
        if (info := await self.getCoreQueueByName(name)):
            return info
        raise s_exc.NoSuchName(mesg=f'No queue with name {name}', name=name)

    async def getCoreQueueByName(self, name):
        if (iden := self.quedefs.get(name)) is None:
            return None
        return await self.getCoreQueue(iden)

    async def delCoreQueue(self, iden):
        await self.reqCoreQueue(iden)
        await self._push('queue:del', iden)

    @s_nexus.Pusher.onPush('queue:del', reader=False)
    async def _delCoreQueue(self, iden):
        if (info := await self.getCoreQueue(iden)) is None:
            return

        try:
            await self.auth.delAuthGate(iden)
        except s_exc.NoSuchAuthGate:
            pass

        await self.multiqueue.rem(iden)
        name = info.get('name')
        self.quedefs.pop(name, None)

    async def coreQueueGet(self, name, offs=0, cull=True, wait=False):
        if offs and cull:
            await self.coreQueueCull(name, offs - 1)

        async for item in self.multiqueue.gets(name, offs, cull=False, wait=wait):
            return item

    async def coreQueueGets(self, name, offs=0, cull=True, wait=False, size=None):
        if offs and cull:
            await self.coreQueueCull(name, offs - 1)

        count = 0
        async for item in self.multiqueue.gets(name, offs, cull=False, wait=wait):

            yield item

            count += 1
            if size is not None and count >= size:
                return

    async def coreQueuePuts(self, name, items):
        return await self._push('queue:puts', name, items)

    @s_nexus.Pusher.onPush('queue:puts', passitem=True, reader=False)
    async def _coreQueuePuts(self, name, items, nexsitem):
        nexsoff, nexsmesg = nexsitem
        return await self.multiqueue.puts(name, items, reqid=nexsoff)

    @s_nexus.Pusher.onPushAuto('queue:cull', reader=False)
    async def coreQueueCull(self, name, offs):
        await self.multiqueue.cull(name, offs)

    @s_nexus.Pusher.onPushAuto('queue:pop', reader=False)
    async def coreQueuePop(self, name, offs):
        return await self.multiqueue.pop(name, offs)

    async def coreQueueSize(self, name):
        return self.multiqueue.size(name)

    @s_nexus.Pusher.onPushAuto('tag:model:set')
    async def setTagModel(self, tagname, name, valu):
        '''
        Set a model specification property for a tag.

        Arguments:
            tagname (str): The name of the tag.
            name (str): The name of the property.
            valu (object): The value of the property.

        Tag Model Properties:
            regex - A list of None or regular expression strings to match each tag level.
            prune - A number that determines how many levels of pruning are desired.

        Examples:
            await core.setTagModel("cno.cve", "regex", (None, None, "[0-9]{4}", "[0-9]{5}"))

        '''
        meta = self.tagmeta.get(tagname)
        if meta is None:
            meta = {}

        meta[name] = valu
        reqValidTagModel(meta)

        if not self.readonly:
            self.tagmeta.set(tagname, meta)

        # clear cached entries
        if name == 'regex':
            self.tagvalid.clear()
        elif name == 'prune':
            self.tagprune.clear()

    @s_nexus.Pusher.onPushAuto('tag:model:del')
    async def delTagModel(self, tagname):
        '''
        Delete all the model specification properties for a tag.

        Arguments:
            tagname (str): The name of the tag.
        '''
        if not self.readonly:
            self.tagmeta.pop(tagname)
        self.tagvalid.clear()
        self.tagprune.clear()

    @s_nexus.Pusher.onPushAuto('tag:model:pop')
    async def popTagModel(self, tagname, name):
        '''
        Pop a property from the model specification of a tag.

        Arguments:
            tagname (str): The name of the tag.
            name (str): The name of the specification property.

        Returns:
            (object): The current value of the property.
        '''

        meta = self.tagmeta.get(tagname)
        if meta is None:
            return None

        retn = meta.pop(name, None)
        if not self.readonly:
            self.tagmeta.set(tagname, meta)

        if name == 'regex':
            self.tagvalid.clear()
        elif name == 'prune':
            self.tagprune.clear()

        return retn

    def isTagValid(self, tagname):
        '''
        Check if a tag name is valid according to tag model regular expressions.

        Returns:
            (bool): True if the tag is valid.
        '''
        return self.tagvalid.get(tagname)

    def _isTagValid(self, tagname):

        parts = s_chop.tagpath(tagname)
        for tag in s_chop.tags(tagname):

            meta = self.tagmeta.get(tag)
            if meta is None:
                continue

            regx = meta.get('regex')
            if regx is None:
                continue

            for i in range(min(len(regx), len(parts))):

                if regx[i] is None:
                    continue

                if not regex.fullmatch(regx[i], parts[i]):
                    mesg = f'Tag part ({parts[i]}) of tag ({tagname}) does not match the tag model regex: [{regx[i]}]'
                    return (False, mesg)

        return (True, None)

    async def getTagPrune(self, tagname):
        return self.tagprune.get(tagname)

    def _getTagPrune(self, tagname):

        prune = []

        pruning = 0
        for tag in s_chop.tags(tagname):

            if pruning:
                pruning -= 1
                prune.append(tag)
                continue

            meta = self.tagmeta.get(tag)
            if meta is None:
                continue

            pruning = meta.get('prune', 0)
            if pruning:
                pruning -= 1
                prune.append(tag)

        # if we dont reach the final tag for pruning, skip it.
        if prune and not prune[-1] == tagname:
            return ()

        return tuple(prune)

    async def getTagNorm(self, tagname):
        return await self.tagnorms.aget(tagname)

    async def _getTagNorm(self, tagname):

        if not self.isTagValid(tagname):
            raise s_exc.BadTag(f'The tag ({tagname}) does not meet the regex for the tree.')

        return await self.model.type('syn:tag').norm(tagname)

    async def getTagModel(self, tagname):
        '''
        Retrieve the tag model specification for a tag.

        Returns:
            (dict): The tag model specification or None.
        '''
        retn = self.tagmeta.get(tagname)
        if retn is not None:
            return dict(retn)

    async def listTagModel(self):
        '''
        Retrieve a list of the tag model specifications.

        Returns:
            ([(str, dict), ...]): A list of tag model specification tuples.
        '''
        return list(self.tagmeta.items())

    async def _finiStor(self):
        await asyncio.gather(*[view.fini() for view in self.views.values()])
        await asyncio.gather(*[layr.fini() for layr in self.layers.values()])

    async def _initStormDmons(self):

        for iden, ddef in self.stormdmondefs.items():
            try:
                await self.runStormDmon(iden, ddef)

            except Exception as e:
                logger.warning(f'initStormDmon ({iden}) failed: {e}')

    async def _initStormSvcs(self):

        for name, sdef in self.svcdefs.items():

            try:
                await self._setStormSvc(sdef)

            except Exception as e:
                logger.warning(f'initStormService ({name}) failed: {e}')

    async def _initCoreQueues(self):
        path = os.path.join(self.dirn, 'slabs', 'queues.lmdb')

        slab = await self._initSlabFile(path, readonly=self.readonly)

        self.multiqueue = await slab.getMultiQueue('cortex:queue', nexsroot=self.nexsroot)
        self.stormpkgqueue = await slab.getMultiQueue('storm:pkg:queue', nexsroot=self.nexsroot)

    async def _initStormGraphs(self):
        path = os.path.join(self.dirn, 'slabs', 'graphs.lmdb')

        slab = await self._initSlabFile(path, readonly=self.readonly)

        self.pkggraphs = {}
        self.graphs = s_lmdbslab.SlabDict(slab, db=slab.initdb('graphs'))

    async def _initLayerV3Stor(self):

        path = os.path.join(self.dirn, 'slabs', 'layersv3.lmdb')
        self.v3stor = await self._initSlabFile(path, readonly=self.readonly)

        self.indxabrv = self.v3stor.getNameAbrv('indxabrv')

        self.nid2ndef = self.v3stor.initdb('nid2ndef')
        self.ndef2nid = self.v3stor.initdb('ndef2nid')

        self.nextnid = 0
        byts = self.v3stor.lastkey(db=self.nid2ndef)
        if byts is not None:
            self.nextnid = s_common.int64un(byts) + 1

    def getNidNdef(self, nid):
        byts = self.v3stor.get(nid, db=self.nid2ndef)
        if byts is not None:
            return s_msgpack.un(byts)

    def hasNidNdef(self, nid):
        return self.v3stor.has(nid, db=self.nid2ndef)

    def setNidNdef(self, nid, ndef):
        self.v3stor._put(s_common.buid(ndef), nid, db=self.ndef2nid)
        self.v3stor._put(nid, s_msgpack.en(ndef), db=self.nid2ndef)

        if (nid := s_common.int64un(nid)) >= self.nextnid:
            self.nextnid = nid + 1

    def getNidByNdef(self, ndef):
        return self.v3stor.get(s_common.buid(ndef), db=self.ndef2nid)

    async def genNdefNid(self, ndef):
        nid = self.v3stor.get(s_common.buid(ndef), db=self.ndef2nid)
        if nid is not None:
            return nid
        return await self._push('nid:gen', ndef)

    @s_nexus.Pusher.onPush('nid:gen', reader=False)
    async def _genNdefNid(self, ndef):
        ndefhash = s_common.buid(ndef)
        nid = self.v3stor.get(ndefhash, db=self.ndef2nid)
        if nid is not None:
            return nid

        nid = s_common.int64en(self.nextnid)
        self.nextnid += 1

        self.v3stor._put(nid, s_msgpack.en(ndef), db=self.nid2ndef)
        self.v3stor._put(ndefhash, nid, db=self.ndef2nid)

        return nid

    @s_cache.memoizemethod()
    def getIndxAbrv(self, indx, *args):
        return self.indxabrv.bytsToAbrv(indx + s_msgpack.en(args))

    @s_cache.memoizemethod()
    def setIndxAbrv(self, indx, *args):
        return self.indxabrv.setBytsToAbrv(indx + s_msgpack.en(args))

    @s_cache.memoizemethod()
    def getAbrvIndx(self, abrv):
        byts = self.indxabrv.abrvToByts(abrv)
        return s_msgpack.un(byts[2:])

    async def setStormCmd(self, cdef):
        await self._reqStormCmd(cdef)
        return await self._push('cmd:set', cdef)

    @s_nexus.Pusher.onPush('cmd:set')
    async def _onSetStormCmd(self, cdef):
        '''
        Set pure storm command definition.

        Args:
            cdef (dict): A Pure Stormcmd definition dictionary.

        Notes:

            The definition dictionary is formatted like the following::

                {

                    'name': <name>,

                    'cmdargs': [
                        (<name>, <opts>),
                    ]

                    'cmdconf': {
                        <str>: <valu>
                    },

                    'storm': <text>,

                }

        '''
        name = cdef.get('name')
        self._setStormCmd(cdef)
        if not self.readonly:
            self.cmddefs.set(name, cdef)

    async def _reqStormCmd(self, cdef):

        name = cdef.get('name')
        if not s_grammar.isCmdName(name):
            raise s_exc.BadCmdName(name=name)

        await self.getStormQuery(cdef.get('storm'))

    def _setStormCmd(self, cdef, pkgdef=None):
        '''
        Note:
            No change control or persistence

            The pkgdef is the package which provides the command, if any. It is
            passed rather than stamped into the cdef so the package definition is
            never mutated by loading it.
        '''
        def ctor(runt, runtsafe):
            return s_storm.PureCmd(cdef, runt, runtsafe, pkgdef=pkgdef)

        def getCmdBrief():
            return cdef.get('desc', 'No description').strip().split('\n')[0]

        ctor.getCmdBrief = getCmdBrief

        ctor.pkgname = None
        if pkgdef is not None:
            ctor.pkgname = pkgdef.get('name')

        ctor.deprecated = cdef.get('deprecated')
        ctor._cortex_edition = cdef.get('_edition')

        def getRuntPode(model):
            props = {
                'doc': ctor.getCmdBrief()
            }

            if ctor.pkgname:
                props['package'] = ctor.pkgname

            if ctor._cortex_edition is not None:
                props['edition'] = ctor._cortex_edition

            if ctor.deprecated:
                props['deprecated'] = True

                if (eolvers := ctor.deprecated.get('eolvers')) is not None:
                    if (info := s_version.parseSemver(eolvers.strip())) is None:
                        info = s_version.parseVersionParts(eolvers)

                    if info is not None:
                        eolvers = s_version.packVersion(info.get('major'), info.get('minor', 0), info.get('patch', 0))
                        props['deprecated:version'] = eolvers

                if (eoldate := ctor.deprecated.get('eoldate')) is not None:
                    props['deprecated:date'] = s_time.parse(eoldate)

                if (mesg := ctor.deprecated.get('mesg')) is not None:
                    props['deprecated:mesg'] = mesg

            props = model.form('syn:cmd').wrapRuntProps(props)

            return (('syn:cmd', cdef.get('name')), {'props': props})

        ctor.getRuntPode = getRuntPode

        name = cdef.get('name')
        self.stormcmds[name] = ctor
        self._stormdocs = None

    def _popStormCmd(self, name):
        self.stormcmds.pop(name, None)
        self._stormdocs = None

    async def delStormCmd(self, name):
        '''
        Remove a previously set pure storm command.
        '''
        ctor = self.stormcmds.get(name)
        if ctor is None:
            mesg = f'No storm command named {name}.'
            raise s_exc.NoSuchCmd(name=name, mesg=mesg)

        # validate "is dynamic" here (not in the onPush handler) so the handler
        # is replay-safe: a readonly cortex replays cmd:del after the cmddefs
        # delete is committed, when cmddefs.get would be None.
        if self.cmddefs.get(name) is None:
            mesg = f'The storm command ({name}) is not dynamic.'
            raise s_exc.CantDelCmd(mesg=mesg)

        return await self._push('cmd:del', name)

    @s_nexus.Pusher.onPush('cmd:del')
    async def _delStormCmd(self, name):
        if self.stormcmds.get(name) is None:
            return

        # operate on the in-memory registry; a readonly cortex skips the durable
        # cmddefs.pop (the delete is already committed).
        if not self.readonly:
            self.cmddefs.pop(name)
        self.stormcmds.pop(name, None)
        self._stormdocs = None

    def _reqStormPkgSigned(self, pkgdef):
        '''
        Verify the code signature of a Storm package definition.

        The signature covers the pkgdef with its entire metadata block removed.
        Raises s_exc.BadPkgDef if the package is unsigned, its certificate is
        malformed or invalid, or the signature does not match.
        '''
        pkgcopy = s_msgpack.deepcopy(pkgdef)
        metadata = pkgcopy.pop('metadata', None)
        codesign = metadata.get('codesign') if metadata is not None else None
        if codesign is None:
            mesg = 'Storm package is not signed!'
            raise s_exc.BadPkgDef(mesg=mesg)

        certbyts = codesign.get('cert')
        if certbyts is None:
            mesg = 'Storm package has no certificate!'
            raise s_exc.BadPkgDef(mesg=mesg)

        signbyts = codesign.get('sign')
        if signbyts is None:
            mesg = 'Storm package has no signature!'
            raise s_exc.BadPkgDef(mesg=mesg)

        try:
            cert = self.certdir.loadCertByts(certbyts.encode('utf-8'))
        except s_exc.BadCertBytes as e:
            raise s_exc.BadPkgDef(mesg='Storm package has malformed certificate!') from None

        try:
            self.certdir.valCodeCert(certbyts.encode())
        except s_exc.BadCertVerify as e:
            mesg = e.get('mesg')
            raise s_exc.BadPkgDef(mesg=f'Storm package has invalid certificate: {mesg}') from None

        pubk = s_rsa.PubKey(cert.public_key())
        if not pubk.verifyitem(pkgcopy, s_common.uhex(signbyts)):
            mesg = 'Storm package signature does not match!'
            raise s_exc.BadPkgDef(mesg=mesg)

    async def addStormPkg(self, pkgdef, verify=False):
        '''
        Add the given storm package to the cortex.

        This will store the package for future use.
        '''
        # do validation before nexs...
        if verify:
            self._reqStormPkgSigned(pkgdef)

        await self._normStormPkg(pkgdef)

        name = pkgdef.get('name')
        if self._isStormPkgUninstalling(name):
            mesg = f'Storm package {name} is currently being uninstalled.'
            raise s_exc.BadArg(mesg=mesg, name=name)

        return await self._push('pkg:add', pkgdef)

    @s_nexus.Pusher.onPush('pkg:add')
    async def _addStormPkg(self, pkgdef):
        name = pkgdef.get('name')

        # a readonly cortex reads the status through to the leader's current value, which
        # may be ahead of the event being replayed, so only a writer consults it.
        reinstall = False
        if not self.readonly:

            # an add which raced a leader side check must not disturb a running uninstall
            if self._isStormPkgUninstalling(name):
                return

            # adding a package whose uninstall failed abandons the uninstall and
            # reinstalls it, even if the definition is unchanged.
            if self.pkguninst.pop(name, None) is not None:
                reinstall = True

        if not self.readonly:
            # pkgdefs holds the last-loaded def, so bounce an identical re-add
            # and drop the old def on a changed re-add.
            olddef = self.pkgdefs.get(name, None)
            if olddef is not None:
                if reinstall or s_hashitem.hashitem(pkgdef) != s_hashitem.hashitem(olddef):
                    self._dropStormPkg(olddef)
                else:
                    return
        else:
            # a readonly cortex reads pkgdefs through to the leader's current
            # def, so it uses the in-memory stormpkgs to find any loaded copy to
            # drop before (re)loading to match the replayed event.
            loaded = self.stormpkgs.get(name)
            if loaded is not None:
                self._dropStormPkg(loaded)

        self.loadStormPkg(pkgdef)
        self._runStormPkgOnload(pkgdef)
        if not self.readonly:
            self.pkgdefs.set(name, pkgdef)

        self._clearPermDefs()

        for vtype, vinfo in pkgdef.get('vaults', {}).items():
            vtdef = self._reqValidVaultTypeDef({
                'name': vtype,
                'version': vinfo.get('version'),
                'schema': vinfo.get('schema'),
                'migration': vinfo.get('migration'),
            })
            if self._reqAddableVaultType(vtdef):
                await self._addVaultType(vtdef)

        gates, perms = self._getStormPkgBeholdPerms(pkgdef)
        await self.feedBeholder('pkg:add', pkgdef, gates=gates, perms=perms)

    def _getStormPkgBeholdPerms(self, pkgdef):
        gates = []
        perms = []
        pkgperms = pkgdef.get('perms')
        if pkgperms:
            gates = [p['gate'] for p in pkgperms if p.get('gate') is not None]
            perms = [p['perm'] for p in pkgperms if p.get('perm') is not None]
        return gates, perms

    def getStormPkgStatus(self, name):
        '''
        Get the uninstall status of a Storm package.

        Args:
            name (str): The name of the package.

        Returns:
            (dict|None): A dict with the `status` ( "uninstalling" or "failed" ), the `keep` items,
            the `time` the status last changed and, for a failed uninstall, the failure `mesg`. None
            if the package is not being uninstalled.
        '''
        return self.pkguninst.get(name)

    def _isStormPkgUninstalling(self, name):
        status = self.pkguninst.get(name)
        return status is not None and status.get('status') == 'uninstalling'

    def _reqStormPkgKeep(self, pkgdef, keep):
        '''
        Validate the items to keep when uninstalling a package.
        '''
        valid = {kdef['name'] for kdef in pkgdef.get('uninstall', {}).get('keep', ())}
        if pkgdef.get('vaults'):
            valid.add('vaults')

        if isinstance(keep, str) or not isinstance(keep, (list, tuple)):
            mesg = 'Uninstall keep items must be a list of strings.'
            raise s_exc.BadArg(mesg=mesg)

        for item in keep:
            if not isinstance(item, str) or item not in valid:
                mesg = f'Invalid uninstall keep item: {item}'
                raise s_exc.BadArg(mesg=mesg, valid=sorted(valid))

        return list(dict.fromkeys(keep))

    async def delStormPkg(self, name, *, uninstall=False, keep=()):
        '''
        Delete a Storm package.

        Args:
            name (str): The name of the package.
            uninstall (bool): Run the package uninstall routine, which removes the package
                configuration, state, queues and vaults as well as the package itself. The
                uninstall runs in the background and survives a restart.
            keep (list): Items to keep when uninstalling. These must be declared by the
                package, or be `vaults` for a package which declares vault types.
        '''
        pkgdef = self.pkgdefs.get(name)
        if pkgdef is None:
            mesg = f'No storm package: {name}.'
            raise s_exc.NoSuchPkg(mesg=mesg)

        if not uninstall:
            if keep:
                mesg = 'Uninstall keep items require an uninstall.'
                raise s_exc.BadArg(mesg=mesg)

            return await self._push('pkg:del', name)

        if self._isStormPkgUninstalling(name):
            mesg = f'Storm package {name} is already being uninstalled.'
            raise s_exc.BadArg(mesg=mesg, name=name)

        keep = self._reqStormPkgKeep(pkgdef, keep)

        return await self._push('pkg:uninstall', name, keep, s_common.now())

    @s_nexus.Pusher.onPush('pkg:del')
    async def _delStormPkg(self, name):
        '''
        Delete a storm package by name.
        '''
        # source the def from the in-memory registry rather than the persisted
        # store: a readonly cortex replays this after the pkgdefs delete is
        # committed, when a persisted lookup would return None.
        pkgdef = self.stormpkgs.get(name)
        if pkgdef is None:
            return

        # a deleted package must not leave work running, and deleting is how an
        # operator abandons an uninstall.
        self._cancelStormPkgOnload(name)
        if (task := self.stormpkguninsttask.pop(name, None)) is not None:
            task.cancel()

        if not self.readonly:
            self.pkguninst.pop(name, None)

        await self._dropStormPkgDef(name, pkgdef)

    async def _dropStormPkgDef(self, name, pkgdef):

        if not self.readonly:
            self.pkgdefs.pop(name, None)
        self._dropStormPkg(pkgdef)

        self._clearPermDefs()

        gates, perms = self._getStormPkgBeholdPerms(pkgdef)
        await self.feedBeholder('pkg:del', {'name': name}, gates=gates, perms=perms)

    @s_nexus.Pusher.onPush('pkg:uninstall')
    async def _uninstStormPkg(self, name, keep, time):

        pkgdef = self.stormpkgs.get(name)
        if pkgdef is None:
            return

        if not self.readonly:

            # a replay must not restart or re-announce the uninstall
            if self._isStormPkgUninstalling(name):
                return

            self.pkguninst.set(name, {'status': 'uninstalling', 'keep': keep, 'time': time})

        gates, perms = self._getStormPkgBeholdPerms(pkgdef)
        await self.feedBeholder('pkg:uninstall:init', {'name': name, 'keep': keep}, gates=gates, perms=perms)

        if self.isactive:
            self._initStormPkgUninstall(name)

    def _initStormPkgUninstall(self, name):
        '''
        Start the background uninstall task for a package.
        '''
        # a finished task may not have been reaped yet, so a retry must not be mistaken for a duplicate
        if (task := self.stormpkguninsttask.get(name)) is not None and not task.done():
            return

        async def _uninstall():

            async with await self.boss.promote(f'storm:pkg:uninstall:{name}', self.auth.rootuser,
                                               info={'name': name}, background=True, protected=True):

                if self.safemode:
                    await self.fire('core:pkg:uninstall:skipped', pkg=name, reason='safemode')
                    return

                if (task := self._cancelStormPkgOnload(name)) is not None:
                    await asyncio.gather(task, return_exceptions=True)

                pkgdef = self.stormpkgs.get(name)
                status = self.pkguninst.get(name)

                # the package was deleted or re-added while we were waiting
                if pkgdef is None or status is None or status.get('status') != 'uninstalling':
                    return

                keep = status.get('keep')
                logextra = self.getLogExtra(pkg=name, vers=pkgdef.get('version'))

                await self.fire('core:pkg:uninstall:start', pkg=name, keep=keep)

                failed = None

                if (udef := pkgdef.get('uninstall')) is not None:

                    try:
                        opts = copy.deepcopy(udef.get('queryopts', {}))
                        opts.setdefault('vars', {})['keep'] = list(keep)

                        async for mesg in self.storm(udef['query'], opts=opts):
                            match mesg[0]:
                                case 'print':
                                    logger.info(f'{name} uninstall output: {mesg[1].get("mesg")}', extra=logextra)
                                case 'warn':
                                    logger.warning(f'{name} uninstall output: {mesg[1].get("mesg")}', extra=logextra)
                                case 'err':
                                    logger.error(f'{name} uninstall output: {mesg[1]}', extra=logextra)
                                    failed = f'{mesg[1][0]}: {mesg[1][1].get("mesg")}'
                            await asyncio.sleep(0)

                    except Exception as exc:
                        logger.warning(f'Uninstall query failed for package: {name}', exc_info=exc, extra=logextra)
                        failed = f'{exc.__class__.__name__}: {exc}'

                if failed is not None:
                    await self._push('pkg:uninstall:fail', name, failed, s_common.now())
                    await self.fire('core:pkg:uninstall:failed', pkg=name, mesg=failed)
                    return

                await self._push('pkg:uninstall:fini', name, keep)
                await self.fire('core:pkg:uninstall:complete', pkg=name)

        task = self.runActiveTask(_uninstall())

        def _fini(task):
            if self.stormpkguninsttask.get(name) is task:
                self.stormpkguninsttask.pop(name, None)

        self.stormpkguninsttask[name] = task
        task.add_done_callback(_fini)

    @s_nexus.Pusher.onPush('pkg:uninstall:fail')
    async def _failStormPkgUninstall(self, name, mesg, time):

        pkgdef = self.stormpkgs.get(name)
        if pkgdef is None:
            return

        if not self.readonly:

            # a replay, or a failure which raced a delete or re-add, is not a failure of the current uninstall
            status = self.pkguninst.get(name)
            if status is None or status.get('status') != 'uninstalling':
                return

            status.update({'status': 'failed', 'mesg': mesg, 'time': time})
            self.pkguninst.set(name, status)

        gates, perms = self._getStormPkgBeholdPerms(pkgdef)
        await self.feedBeholder('pkg:uninstall:fail', {'name': name, 'mesg': mesg}, gates=gates, perms=perms)

    @s_nexus.Pusher.onPush('pkg:uninstall:fini')
    async def _finiStormPkgUninstall(self, name, keep):
        '''
        Remove everything the cortex owns for a package, then the package.
        '''
        # source the def from the in-memory registry for the same reason _delStormPkg does
        pkgdef = self.stormpkgs.get(name)
        if pkgdef is None:
            return

        if not self.readonly:

            status = self.pkguninst.get(name)
            if status is None or status.get('status') != 'uninstalling':
                return

            if 'vaults' not in keep:
                for vtype in pkgdef.get('vaults', {}):
                    for vault in [v for v in self._getVaults() if v.get('type') == vtype]:
                        await self._delVault(vault.get('iden'))
                    await self._delVaultType(vtype)

            for qinfo in [q for q in self.stormpkgqueue.list() if q.get('pkgname') == name]:
                await self._delStormPkgQueue(name, qinfo.get('name'))

            await self._getStormPkgVarKV(name).truncate()
            await self._getStormPkgStateKV(name).truncate()

            self.stormpkgvars.pop(name, None)
            self.stormpkgstate.pop(name, None)

            self.pkguninst.pop(name, None)

        await self._dropStormPkgDef(name, pkgdef)

        gates, perms = self._getStormPkgBeholdPerms(pkgdef)
        await self.feedBeholder('pkg:uninstall:fini', {'name': name, 'keep': keep}, gates=gates, perms=perms)

    def getStormPkgSvc(self, name):
        '''
        Return the cell type name of the storm service which delivered a package.
        '''
        return self.pkgsvcs.get(name)

    def _addStormPkgSvc(self, pkgdef):
        # the service which delivered a package is tracked by the cortex rather
        # than written into the package def, so it is derived onto the copies we
        # hand out. this keeps a signed package byte identical to what we stored.
        # set or clear it so what a caller reads is always what we track, even if
        # the package it pushed carried a value of its own.
        svcname = self.pkgsvcs.get(pkgdef.get('name'))
        if svcname is None:
            pkgdef.pop('svcname', None)
        else:
            pkgdef['svcname'] = svcname

        return pkgdef

    async def getStormPkg(self, name):
        pkgdef = copy.deepcopy(self.stormpkgs.get(name))
        if pkgdef is None:
            return None

        return self._addStormPkgSvc(pkgdef)

    async def hasStormPkg(self, name):
        return name in self.stormpkgs

    async def getStormPkgs(self):
        return self._getStormPkgs()

    def _getStormPkgs(self):
        return [self._addStormPkgSvc(p) for p in copy.deepcopy(list(self.pkgdefs.values()))]

    async def getPkgCourses(self):
        '''
        Yield (pkgname, course) tuples for each course declared by a loaded package.

        NOTE: This iterates the loaded packages rather than the persisted ones, so it
              includes the courses declared by a Storm service package.

        Yields:
            (str, dict): A package name and one of its course definitions.
        '''
        for name, pkgdef in list(self.stormpkgs.items()):

            courses = pkgdef.get('courses')
            if courses is None:
                continue

            for cdef in courses:
                yield name, copy.deepcopy(cdef)

    def _reqUniqueCourses(self, pkgname, cdefs, validstorm=True):
        # idens are unique in the pkg that provides them
        pkgseen = set()
        # ... and across the cortex (save for if we're upgrading from an older version)
        cortexseen = {}
        for name, pkgdef in list(self.stormpkgs.items()):
            if pkgname == name:
                continue

            courses = pkgdef.get('courses')
            if courses is None:
                continue

            for cdef in courses:
                cortexseen[cdef.get('iden')] = name

        for cdef in cdefs:
            iden = cdef.get('iden')

            if iden in cortexseen:
                name = cortexseen[iden]
                mesg = f'Course iden ({iden}) is already provided by package {name}'
                raise s_exc.DupIden(mesg=mesg, iden=iden)

            if iden in pkgseen:
                mesg = f'Course iden ({iden}) is attached to two different courses provided by the same package.'
                raise s_exc.DupIden(mesg=mesg, iden=iden)

            pkgseen.add(iden)

            s_schemas.reqValidCourse(cdef, validstorm=validstorm)

    async def getStormMods(self):
        return copy.deepcopy(self.stormmods)

    async def getStormMod(self, name, reqvers=None):

        mdef = copy.deepcopy(self.stormmods.get(name))
        if mdef is None or reqvers is None:
            return mdef

        pkgvers = mdef.get('pkgvers')
        if pkgvers is None:
            mesg = f'getStormMod: requested storm module {name}@{reqvers}' \
                    'has no version information to check.'
            logger.warning(mesg)
            return

        if s_version.matches(pkgvers, reqvers):
            return mdef

    def getDataModel(self):
        return self.model

    async def _tryLoadStormPkg(self, pkgdef):
        try:
            await self._normStormPkg(pkgdef, validstorm=False)
            self.loadStormPkg(pkgdef)

        except Exception as e:
            name = pkgdef.get('name', '')
            logger.exception(f'Error loading pkg: {name}, {str(e)}')

    def getPkgProvides(self):
        return {name: self.VERSION for name in self.PKG_PROVIDES}

    async def _getStormDepPkg(self, pkgname):
        '''
        Resolve a dependency/conflict name to a currently loaded package def.

        The reserved names in self.PKG_PROVIDES refer to self.VERSION rather than to a
        loaded Storm package.
        '''
        if pkgname in self.PKG_PROVIDES:
            return {
                'name': pkgname,
                'version': self.VERSION
            }

        return await self.getStormPkg(pkgname)

    async def verifyStormPkgDeps(self, pkgdef):

        result = {
            'requires': [],
            'conflicts': [],
        }

        dependencies = pkgdef.get('dependencies')
        if dependencies is not None:
            for pkgname, dependency in dependencies.items():

                cmprvers = dependency.get('version')

                item = dependency.copy()
                item['name'] = pkgname
                item.setdefault('desc', None)
                item.setdefault('optional', False)

                cpkg = await self._getStormDepPkg(pkgname)

                if cpkg is None:
                    item.update({'ok': False, 'actual': None})
                else:
                    cver = cpkg.get('version')
                    ok = s_version.matches(cver, cmprvers)
                    item.update({'ok': ok, 'actual': cver})

                result['requires'].append(item)

        conflicts = pkgdef.get('conflicts')
        if conflicts is not None:
            for pkgname, conflict in conflicts.items():

                cmprvers = conflict.get('version')

                item = conflict.copy()
                item['name'] = pkgname
                item.setdefault('version', None)
                item.setdefault('desc', None)

                cpkg = await self._getStormDepPkg(pkgname)

                if cpkg is None:
                    item.update({'ok': True, 'actual': None})
                else:
                    cver = cpkg.get('version')
                    ok = cmprvers is not None and not s_version.matches(cver, cmprvers)
                    item.update({'ok': ok, 'actual': cver})

                result['conflicts'].append(item)

        return result

    async def _reqStormPkgDeps(self, pkgdef):

        name = pkgdef.get('name')

        deps = await self.verifyStormPkgDeps(pkgdef)

        for require in deps['requires']:

            if require['ok']:
                continue

            mesg = f'Storm package {name} requirement {require.get("name")}{require.get("version")} is currently unmet.'

            if require.get('optional'):
                logger.debug(f'Storm package {name} optional requirement {require.get("name")}{require.get("version")} is currently unmet.')
                continue

            raise s_exc.StormPkgRequires(mesg=mesg)

        for conflict in deps['conflicts']:

            if conflict['ok']:
                continue

            mesg = f'Storm package {name} conflicts with {conflict.get("name")}{conflict.get("version") or ""}.'
            raise s_exc.StormPkgConflicts(mesg=mesg)

    def _reqStormPkgVarType(self, pkgname, vartype):
        if isinstance(vartype, (tuple, list)):
            for vtyp in vartype:
                self._reqStormPkgVarType(pkgname, vtyp)
        else:
            if vartype not in self.model.types:
                mesg = f'Storm package {pkgname} has unknown config var type {vartype}.'
                raise s_exc.NoSuchType(mesg=mesg, type=vartype)

    async def _normStormPkg(self, pkgdef, validstorm=True):
        '''
        Validate a storm package (optionally storm code).

        Note:
            This must not modify the package definition. Anything the Cortex needs
            to add is derived onto our own copy as the package loads, so the def we
            store stays identical to the (signed) def we were given.
        '''
        await self._reqStormPkgDeps(pkgdef)

        pkgname = pkgdef.get('name')

        # Validate storm contents from modules and commands
        mods = pkgdef.get('modules', ())
        cmds = pkgdef.get('commands', ())
        onload = pkgdef.get('onload')
        inits = pkgdef.get('inits')

        # module/command storm may be encrypted; the pkgdef is not yet loaded
        # into self.stormpkgs, so read the encryption seed/salt locally here.
        metadata = pkgdef.get('metadata')
        encryption = metadata.get('encryption') if metadata is not None else None

        # a per-deployment package keeps its seed RSA-encrypted to our deployment key
        # at rest; resolve a plaintext-seed view for the storm validation below without
        # mutating the persisted def (so it stays encrypted and can be re-keyed later).
        decryption = None
        if encryption is not None:
            decryption = await self._reqDecEncryption(encryption)

        if onload is not None and validstorm:
            await self.getStormQuery(onload)

        if inits is not None:
            lastver = None
            for initdef in inits.get('versions'):
                curver = initdef.get('version')
                if lastver is not None and not curver > lastver:
                    raise s_exc.BadPkgDef(mesg='Init versions must be monotonically increasing.', version=curver)
                lastver = curver

                if validstorm:
                    await self.getStormQuery(initdef.get('query'))

        if validstorm:
            for mdef in mods:
                modtext = mdef.get('storm')
                if decryption is not None:
                    modtext = await self.stormcryptcache.aget(self._stormDecCacheKey(decryption, modtext))

                await self.getStormQuery(modtext)

        for cdef in cmds:
            if validstorm:
                cmdtext = cdef.get('storm')
                if decryption is not None:
                    cmdtext = await self.stormcryptcache.aget(self._stormDecCacheKey(decryption, cmdtext))

                await self.getStormQuery(cmdtext)

        for gdef in pkgdef.get('graphs', ()):
            if validstorm:
                await self.reqValidStormGraph(gdef)

        for vtype, vinfo in pkgdef.get('vaults', {}).items():
            vtdef = self._reqValidVaultTypeDef({
                'name': vtype,
                'version': vinfo.get('version'),
                'schema': vinfo.get('schema'),
                'migration': vinfo.get('migration'),
            })
            # reject a conflicting re-registration before the push so a package
            # add is never partially applied
            self._reqAddableVaultType(vtdef)

            migration = vinfo.get('migration')
            if migration is not None and validstorm:
                await self.getStormQuery(migration)

        # Validate package def (post normalization)
        s_schemas.reqValidPkgdef(pkgdef)

        if (cdefs := pkgdef.get('courses')):
            name = pkgdef.get('name')
            self._reqUniqueCourses(name, cdefs, validstorm=validstorm)

        if (uninstall := pkgdef.get('uninstall')) is not None:

            if validstorm:
                await self.getStormQuery(uninstall.get('query'))

            keepnames = set()
            for kdef in uninstall.get('keep', ()):
                kname = kdef.get('name')

                # vaults are kept by the cortex, not the package uninstall query
                if kname == 'vaults' or kname in keepnames:
                    mesg = f'Uninstall keep name is reserved or duplicated: {kname}'
                    raise s_exc.BadPkgDef(mesg=mesg, name=kname)

                keepnames.add(kname)

        for configvar in pkgdef.get('configvars', ()):
            self._reqStormPkgVarType(pkgname, configvar.get('type'))

    # N.B. This function is intentionally not async in order to prevent possible user race conditions for code
    # executing outside of the nexus lock.
    def loadStormPkg(self, pkgdef):
        '''
        Load a storm package into the storm library for this cortex.

        NOTE: This will *not* persist the package (allowing service dynamism).
        '''
        self.modsbyiface.clear()
        name = pkgdef.get('name')

        mods = pkgdef.get('modules', ())
        cmds = pkgdef.get('commands', ())

        # now actually load...
        self.stormpkgs[name] = pkgdef

        pkgvers = pkgdef.get('version')

        # copy the mods dict and smash the ref so
        # updates are atomic and dont effect running
        # storm queries.
        stormmods = self.stormmods.copy()
        for mdef in mods:
            mdef = mdef.copy()
            modname = mdef.get('name')
            mdef['pkgvers'] = pkgvers

            # A module is handed its modconf at runtime with the package metadata
            # added. Build that onto our copy so the package is never modified.
            modconf = {}
            if (authconf := mdef.get('modconf')) is not None:
                modconf.update(authconf)

            if modconf.get('pkgmeta') is None:
                modconf['pkgmeta'] = {'modname': modname, 'pkgname': name}

            mdef['modconf'] = modconf

            stormmods[modname] = mdef

        self.stormmods = stormmods

        for cdef in cmds:
            self._setStormCmd(cdef, pkgdef=pkgdef)

        # a package declares what the graph is; identity, provenance, and any
        # unspecified display options are derived here onto our own copy so the
        # package def stays untouched. pkg.gen fills the display options in at
        # build time, but a package may also be authored at runtime.
        for gdef in pkgdef.get('graphs', ()):
            gdef = copy.deepcopy(gdef)
            gdef['iden'] = s_common.guid((name, gdef.get('name')))
            gdef['scope'] = 'power-up'
            gdef['power-up'] = name

            for propname, propvalu in s_schemas.pkggraph_defaults.items():
                gdef.setdefault(propname, propvalu)

            self._initEasyPerm(gdef)
            self.pkggraphs[gdef['iden']] = gdef

        extra = self.getLogExtra(pkg=name, vers=pkgvers)
        logger.info(f'Loaded Storm package: {name}@{pkgvers}.', extra=extra)

    def _runStormPkgOnload(self, pkgdef):
        name = pkgdef.get('name')
        inits = pkgdef.get('inits')
        onload = pkgdef.get('onload')
        pkgvers = pkgdef.get('version')

        if self.isactive:
            async def _onload():
                if self.safemode:
                    await self.fire('core:pkg:onload:skipped', pkg=name, reason='safemode')
                    return

                await self.fire('core:pkg:onload:start', pkg=name)

                logextra = self.getLogExtra(pkg=name, vers=pkgvers)

                verskey = 'storage:version'

                curvers = -1

                if inits is None:
                    await self.setStormPkgState(name, verskey, -1)

                else:
                    inaugural = False
                    curvers = await self.getStormPkgState(name, verskey)
                    if curvers is None:
                        inaugural = True
                        curvers = -1

                    for initdef in inits['versions']:

                        vers = initdef['version']
                        vname = initdef['name']

                        if vers <= curvers:
                            continue

                        if inaugural and not initdef.get('inaugural'):
                            await self.setStormPkgState(name, verskey, vers)
                            continue

                        logextra['params']['initvers'] = vers

                        logger.info(f'{name} starting init vers={vers}: {vname}', extra=logextra)

                        ok = True

                        try:
                            if (opts := initdef.get('queryopts')) is None:
                                opts = {}

                            async for mesg in self.storm(initdef['query'], opts=opts):
                                match mesg[0]:
                                    case 'print':
                                        msg = f'{name} init vers={vers} output: {mesg[1].get("mesg")}'
                                        logger.info(msg, extra=logextra)
                                    case 'warn':
                                        msg = f'{name} init vers={vers} output: {mesg[1].get("mesg")}'
                                        logger.warning(msg, extra=logextra)
                                    case 'err':
                                        msg = f'{name} init vers={vers} output: {mesg[1]}'
                                        logger.error(msg, extra=logextra)
                                        ok = False
                                await asyncio.sleep(0)
                        except asyncio.CancelledError:  # pragma: no cover
                            raise
                        except Exception as exc:  # pragma: no cover
                            msg = f'{name} init failed for vers={vers}: {vname}'
                            logger.warning(msg, exc_info=exc, extra=logextra)
                            ok = False

                        if not ok:
                            break

                        curvers = max(vers, await self.getStormPkgState(name, verskey, default=-1))
                        await self.setStormPkgState(name, verskey, curvers)
                        logger.info(f'{name} finished init vers={vers}: {vname}', extra=logextra)

                if onload is not None:
                    try:
                        async for mesg in self.storm(onload):
                            if mesg[0] == 'print':
                                logger.info(f'{name} onload output: {mesg[1].get("mesg")}', extra=logextra)
                            if mesg[0] == 'warn':
                                logger.warning(f'{name} onload output: {mesg[1].get("mesg")}', extra=logextra)
                            if mesg[0] == 'err':
                                logger.error(f'{name} onload output: {mesg[1]}', extra=logextra)
                            await asyncio.sleep(0)
                    except asyncio.CancelledError:  # pragma: no cover
                        raise
                    except Exception as exc:  # pragma: no cover
                        logger.warning(f'onload failed for package: {name}', exc_info=exc, extra=logextra)

                    logger.info(f'{name} finished onload', extra=logextra)

                await self.fire('core:pkg:onload:complete', pkg=name, storvers=curvers)

            # a re-add must not leave the previous onload running alongside the new one
            self._cancelStormPkgOnload(name)

            task = self.runActiveTask(_onload())

            def _fini(task):
                if self.stormpkgonload.get(name) is task:
                    self.stormpkgonload.pop(name, None)

            self.stormpkgonload[name] = task
            task.add_done_callback(_fini)

    def _cancelStormPkgOnload(self, name):
        '''
        Cancel the running onload/inits task for a package, if there is one.

        Returns:
            (asyncio.Task|None): The cancelled task, which the caller may await.
        '''
        if (task := self.stormpkgonload.pop(name, None)) is not None:
            task.cancel()
        return task

    # N.B. This function is intentionally not async in order to prevent possible user race conditions for code
    # executing outside of the nexus lock.
    def _dropStormPkg(self, pkgdef):
        '''
        Reverse the process of loadStormPkg()
        '''
        self.modsbyiface.clear()
        for mdef in pkgdef.get('modules', ()):
            modname = mdef.get('name')
            self.stormmods.pop(modname, None)

        for cdef in pkgdef.get('commands', ()):
            name = cdef.get('name')
            self._popStormCmd(name)

        pkgname = pkgdef.get('name')
        pkgvers = pkgdef.get('version')

        # match on the provenance we derived at load time rather than re-deriving
        # the idens, so this stays correct regardless of the package def contents.
        for iden in [i for (i, g) in self.pkggraphs.items() if g.get('power-up') == pkgname]:
            self.pkggraphs.pop(iden, None)

        self.stormpkgs.pop(pkgname, None)

        extra = self.getLogExtra(pkg=pkgname, vers=pkgvers)
        logger.info(f'Unloaded Storm package: {pkgname}@{pkgvers}.', extra=extra)

    def getStormSvc(self, name):
        return self.svcs.get(name)

    async def waitStormSvc(self, name, timeout=None):
        '''
        Wait ( up to timeout ) for a storm service ( by cell type name ) to be
        known to this cortex instance and become ready to use. Covers a service
        not yet known -- eg one still propagating via AHA auto-discovery -- as
        well as one already known but not yet ready.
        '''
        remaining = s_coro.deadline(timeout)

        # Readiness of this cortex instance's own service client.
        ssvc = self.getStormSvc(name)

        while ssvc is None:
            if timeout == 0:
                return False

            waiter = self.waiter(1, 'core:stormsvc:add')
            if await waiter.wait(timeout=remaining()) is None:
                return False

            ssvc = self.getStormSvc(name)

        # Short circuit asyncio.wait_for logic by checking the ready event value.
        # If we call wait_for with a timeout=0 we'll almost always raise a
        # TimeoutError unless the future previously had the option to complete.
        if timeout == 0:
            return ssvc.svcready.is_set()

        return await s_coro.event_wait(ssvc.svcready, timeout=remaining())

    async def addStormSvc(self, sdef):
        '''
        Add a registered storm service to the cortex.

        Notes:
            The service name must be the cell type name of the remote service.
            The cortex verifies that when it connects.
        '''
        name = sdef.get('name')
        if name is None:
            mesg = 'Storm service definitions require a name.'
            raise s_exc.BadArg(mesg=mesg)

        if self.svcs.get(name) is not None:
            mesg = f'Storm service already exists: {name}'
            raise s_exc.DupStormSvc(mesg=mesg, name=name)

        return await self._push('svc:add', sdef)

    @s_nexus.Pusher.onPush('svc:add')
    async def _addStormSvc(self, sdef):

        name = sdef.get('name')
        ssvc = self.svcs.get(name)
        if ssvc is not None:
            return ssvc.sdef

        ssvc = await self._setStormSvc(sdef)
        if not self.readonly:
            self.svcdefs.set(name, sdef)

        await self.feedBeholder('svc:add', {'name': name})
        return ssvc.sdef

    async def delStormSvc(self, name):

        if not isinstance(name, str):
            mesg = f'Storm service names must be strings, got: {name!r}'
            raise s_exc.BadArg(mesg=mesg)

        sdef = self.svcdefs.get(name)
        if sdef is None:
            mesg = f'No storm service with name: {name}'
            raise s_exc.NoSuchStormSvc(mesg=mesg, name=name)

        return await self._push('svc:del', name)

    @s_nexus.Pusher.onPush('svc:del')
    async def _delStormSvc(self, name):
        '''
        Delete a registered storm service from the cortex.
        '''
        ssvc = self.svcs.get(name)
        if ssvc is None:  # pragma: no cover
            return

        # drop the package before the sdef, since the sdef is what remembers it.
        await self._delStormSvcPkg(name)

        # a readonly cortex skips the durable pop (the delete is already committed).
        if not self.readonly:
            self.svcdefs.pop(name)

        self.svcs.pop(name, None)
        await ssvc.fini()

        await self.feedBeholder('svc:del', {'name': name})

    async def _delStormSvcPkg(self, name):
        '''
        Delete the storm package delivered by a service.
        '''
        ssvc = self.svcs.get(name)
        if ssvc is None:  # pragma: no cover
            return

        pkgname = ssvc.sdef.get('pkgname')
        if pkgname is None:
            return

        self.pkgsvcs.pop(pkgname, None)
        await self._delStormPkg(pkgname)

    def getStormSvcPkg(self, name):
        '''
        Return the storm package delivered by a service ( or None ).
        '''
        ssvc = self.svcs.get(name)
        if ssvc is None:  # pragma: no cover
            return None

        pkgname = ssvc.sdef.get('pkgname')
        if pkgname is None:
            return None

        return self.stormpkgs.get(pkgname)

    async def setStormSvcPkgName(self, name, pkgname):
        '''
        Record which storm package a service delivered.

        Notes:
            The cell type name of a service and the name of the package it
            delivers are unrelated, so the cortex must remember the package in
            order to remove it when the service is removed -- including while the
            service is offline. This is pushed through the nexus so a follower
            may honor a svc:del without ever having connected to the service.
        '''
        return await self._push('svc:pkg', name, pkgname)

    @s_nexus.Pusher.onPush('svc:pkg')
    async def _setStormSvcPkgName(self, name, pkgname):

        ssvc = self.svcs.get(name)
        if ssvc is None:  # pragma: no cover
            return

        oldname = ssvc.sdef.get('pkgname')
        if oldname is not None:
            self.pkgsvcs.pop(oldname, None)

        ssvc.sdef['pkgname'] = pkgname
        self.pkgsvcs[pkgname] = name

        if not self.readonly:
            self.svcdefs.set(name, ssvc.sdef)

    async def _setStormSvc(self, sdef):

        name = sdef.get('name')

        # the service client is a telepath ClientV2 which carries the cortex
        # side service state as attributes. the storm package registration is
        # driven by _onStormSvcLink when a link is made.
        ssvc = await s_telepath.ClientV2.anit(sdef.get('url'),
                                              onlink=functools.partial(self._onStormSvcLink, name),
                                              reqvalidcert=self.reqValidCert)
        ssvc.sdef = sdef
        ssvc.name = name  # the cell type name of the service
        ssvc.svcvers = ''  # cell version reported by the service

        # set once the storm package registration completes. distinct from the
        # ClientV2 link-ready event ( ssvc.ready ).
        ssvc.svcready = asyncio.Event()

        # max time to wait for a live proxy when a storm service method is
        # dereferenced ( preserves the legacy telepath Client ready timeout ).
        ssvc.readytimeout = 10

        self.onfini(ssvc)

        self.svcs[name] = ssvc

        await self.fire('core:stormsvc:add', name=name)

        return ssvc

    async def _onStormSvcLink(self, name, proxy, urlinfo):

        ssvc = self.svcs.get(name)
        if ssvc is None:  # pragma: no cover
            return

        names = [c.rsplit('.', 1)[-1] for c in proxy._getClasses()]

        # a telepath object may be registered as a service purely so that storm
        # may call it; only a StormSvc delivers a storm package.
        if 'StormSvc' in names:

            cellinfo = await proxy.getCellInfo()

            cellvers = cellinfo['synapse']['version']
            if not s_version.matches(cellvers, '>=3.0.0,<4.0.0'):
                mesg = f'Service {name} is running Synapse {cellvers} and must be updated to >= 3.0.0'
                logger.error(mesg)
                raise s_exc.BadVersion(mesg=mesg)

            # a storm service is identified by its cell type, so refuse to treat
            # some other service as the one this service def names.
            celltype = cellinfo['cell'].get('type')
            if celltype != name:
                mesg = f'Storm service {name} is actually a {celltype} service.'
                logger.error(mesg)
                raise s_exc.BadArg(mesg=mesg, name=name, celltype=celltype)

            ssvc.svcvers = cellinfo['cell'].get('version')

            await self._runStormSvcInit(ssvc, proxy)

        async def unready():
            ssvc.svcready.clear()
            await self.fire('stormsvc:client:unready', name=name)

        proxy.onfini(unready)

        ssvc.svcready.set()

    async def _runStormSvcInit(self, ssvc, proxy):

        await self.feedBeholder('svc:set', {'name': ssvc.name, 'version': ssvc.svcvers})

        # only the leader retrieves and registers the package. it is pushed
        # through the nexus so followers load and persist it without needing to
        # reach the service themselves.
        if not self.isactive:
            return

        pkgdef = await proxy.getStormSvcPkg()
        if pkgdef is None:
            logger.warning(f'Storm service {ssvc.name} delivered no storm package.')
            return

        try:
            await self._normStormPkg(pkgdef)
        except Exception:
            logger.exception(f'normStormPkg failed for storm service {ssvc.name}')
            return

        pkgname = pkgdef.get('name')

        # the files must be in the axon before an onload query may read them
        try:
            await self._setStormSvcPkgFiles(ssvc, proxy, pkgdef)
        except Exception:
            logger.exception(f'storm package file retrieval failed for storm service {ssvc.name}')
            return

        oldpkg = self.getStormSvcPkg(ssvc.name)
        if oldpkg is not None:

            if s_hashitem.hashitem(oldpkg) == s_hashitem.hashitem(pkgdef):
                return  # pkg unchanged. skip.

            # the service delivers a different package than it used to, so the
            # one it no longer provides must be dropped.
            oldname = oldpkg.get('name')
            if oldname != pkgname:
                await self._push('pkg:del', oldname)

        await self.setStormSvcPkgName(ssvc.name, pkgname)

        try:
            await self._push('pkg:add', pkgdef)
        except Exception:  # pragma: no cover
            logger.exception(f'addStormPkg ({pkgname}) failed for storm service {ssvc.name}')

    async def _setStormSvcPkgFiles(self, ssvc, proxy, pkgdef):
        '''
        Retrieve the files declared by a service delivered package into our axon.

        Notes:
            A built package carries only the sha256 of each of its files, and a
            publisher uploads the bytes when it pushes the package. A storm
            service has no publisher, so we retrieve them from the service.
        '''
        files = pkgdef.get('files')
        if not files:
            return

        if s_common.isTestRun():
            # a package's built docs/ (SYN-11304) can run into the hundreds
            # of files (e.g. Optic's userguide images) -- no test exercises
            # their content through this path (synapse.lib.mddocs.validate
            # and docs/test_doctests.py already cover doc correctness), and
            # fetching them one at a time into a cold per-test axon adds
            # real overhead (or, for a package with many of them, races a
            # test's own teardown against the still-in-flight retrieval).
            files = {p: f for (p, f) in files.items() if not p.startswith('docs/')}
            if not files:
                return

        axon = await self.getAxon()

        for (path, filedef) in files.items():

            sha256 = filedef.get('sha256')

            # the files are content addressed, so one we already have needs no fetch
            if await axon.has(s_common.uhex(sha256)):
                continue

            # a file is retrieved by its package relative path, which is stable, and
            # verified against the sha256 the ( possibly signed ) package declares
            async with await axon.upload() as upfd:

                async for byts in proxy.getStormSvcPkgFile(path):
                    await upfd.write(byts)

                size, gotbyts = await upfd.save()

            # the file changed on the service between being hashed into the
            # package and being read, so it is not the file the package declares
            if (gotsha256 := s_common.ehex(gotbyts)) != sha256:
                mesg = f'Storm service {ssvc.name} package file {path} was retrieved as {gotsha256}, expected {sha256}.'
                raise s_exc.BadPkgDef(mesg=mesg, path=path, sha256=sha256, gotsha256=gotsha256)

            logger.info(f'Retrieved storm package file {path} ({size} bytes) '
                        f'from storm service {ssvc.name}')

    async def _syncStormSvcPkgs(self):
        '''
        Re-register the storm package of every connected service.
        '''
        for ssvc in list(self.svcs.values()):

            if not ssvc.svcready.is_set():
                continue

            try:
                proxy = await ssvc.proxy(timeout=ssvc.readytimeout)
                await self._runStormSvcInit(ssvc, proxy)

            except Exception:
                logger.exception(f'storm package sync failed for storm service {ssvc.name}')

    def getStormSvcs(self):
        return list(self.svcs.values())

    async def _runAhaStormSvcSync(self):
        '''
        While active, discover storm services registered with AHA and add
        previously unknown ones to the cortex automatically. Uses the initial
        AHA service listing and tracks `svc:add` topology updates.
        '''
        async with await s_base.Base.anit() as base:

            if self.ahaclient is not None:

                # subscribe before scanning the snapshot so a service which
                # registers between the scan and the subscription is not missed.
                self.ahaclient.on('svc:add', self._onAhaStormSvc, base=base)

                await self.ahaclient.waitTopoReady()

                for svcentry in list(self.ahaclient.svcs.values()):
                    await self._addAhaStormSvc(svcentry)

            # block until we are no longer active ( this coro is cancelled )
            # or the cortex is torn down, unsubscribing on the way out.
            await self.waitfini()

    async def _onAhaStormSvc(self, mesg):
        svcentry = mesg[1].get('entry')
        if svcentry is not None:
            await self._addAhaStormSvc(svcentry)

    async def _addAhaStormSvc(self, svcentry):

        svcinfo = svcentry.get('info') or {}

        features = svcinfo.get('features') or {}
        if not features.get('stormservice'):
            return

        svctype = svcinfo.get('type')
        if svctype is None:  # pragma: no cover
            return

        # the service type is the service name, so re-discovery ( reconnect,
        # reboot ) is idempotent and never re-adds the service. The runtime
        # ahastormsvcs set remembers types we have already auto-added so a
        # topology re-sync ( which replays svc:add for the whole AHA snapshot )
        # does not re-add one, including a service since removed via delStormSvc.
        if svctype in self.ahastormsvcs:
            return

        # do not clobber a manually added service with the same name.
        if self.svcs.get(svctype) is not None:
            return

        sdef = {
            'name': svctype,
            'url': f'aha://{svctype}...',
        }

        self.ahastormsvcs.add(svctype)
        logger.info(f'Automatically adding AHA storm service: {svctype}')
        await self.addStormSvc(sdef)

    # Global stormvars APIs

    async def getStormVar(self, name, default=None):
        return self.stormvars.get(name, defv=default)

    async def popStormVar(self, name, default=None):
        ok, valu = await self._push('stormvar:pop', name)
        if not ok:
            return default
        return valu

    @s_nexus.Pusher.onPush('stormvar:pop', reader=False)
    async def _popStormVar(self, name, default=None):
        valu = self.stormvars.pop(name, defv=s_common.novalu)
        if valu is s_common.novalu:
            return False, None
        return True, valu

    @s_nexus.Pusher.onPushAuto('stormvar:set', reader=False)
    async def setStormVar(self, name, valu):
        return self.stormvars.set(name, valu)

    async def itemsStormVar(self):
        for item in self.stormvars.items():
            yield item

    # Storm package vars APIs

    def _getStormPkgVarKV(self, name):
        if (pkgvars := self.stormpkgvars.get(name)) is None:
            self.stormpkgvars[name] = pkgvars = self.cortexdata.getSubKeyVal(f'stormpkg:vars:{name}:')
        return pkgvars

    async def getStormPkgVar(self, name, key, default=None):
        pkgvars = self._getStormPkgVarKV(name)
        return pkgvars.get(key, defv=default)

    async def popStormPkgVar(self, name, key, default=None):
        pkgvars = self._getStormPkgVarKV(name)
        if pkgvars.get(key, defv=s_common.novalu) is s_common.novalu:
            return default

        return await self._push('storm:pkg:var:pop', name, key, default=default)

    @s_nexus.Pusher.onPush('storm:pkg:var:pop', reader=False)
    async def _popStormPkgVar(self, name, key, default=None):
        pkgvars = self._getStormPkgVarKV(name)
        return pkgvars.pop(key, defv=default)

    async def setStormPkgVar(self, name, key, valu):
        pkgvars = self._getStormPkgVarKV(name)
        if pkgvars.get(key, defv=s_common.novalu) == valu:
            return

        return await self._push('storm:pkg:var:set', name, key, valu)

    @s_nexus.Pusher.onPush('storm:pkg:var:set', reader=False)
    async def _setStormPkgVar(self, name, key, valu):
        pkgvars = self._getStormPkgVarKV(name)
        return pkgvars.set(key, valu)

    async def iterStormPkgVars(self, name):
        pkgvars = self._getStormPkgVarKV(name)
        for item in pkgvars.items():
            yield item

    # Storm package state APIs

    def _getStormPkgStateKV(self, name):
        if (pkgstate := self.stormpkgstate.get(name)) is None:
            self.stormpkgstate[name] = pkgstate = self.cortexdata.getSubKeyVal(f'stormpkg:state:{name}:')
        return pkgstate

    async def getStormPkgState(self, name, key, default=None):
        pkgstate = self._getStormPkgStateKV(name)
        return pkgstate.get(key, defv=default)

    async def popStormPkgState(self, name, key, default=None):
        pkgstate = self._getStormPkgStateKV(name)
        if pkgstate.get(key, defv=s_common.novalu) is s_common.novalu:
            return default

        return await self._push('storm:pkg:state:pop', name, key, default=default)

    @s_nexus.Pusher.onPush('storm:pkg:state:pop', reader=False)
    async def _popStormPkgState(self, name, key, default=None):
        pkgstate = self._getStormPkgStateKV(name)
        return pkgstate.pop(key, defv=default)

    async def setStormPkgState(self, name, key, valu):
        pkgstate = self._getStormPkgStateKV(name)
        if pkgstate.get(key, defv=s_common.novalu) == valu:
            return

        return await self._push('storm:pkg:state:set', name, key, valu)

    @s_nexus.Pusher.onPush('storm:pkg:state:set', reader=False)
    async def _setStormPkgState(self, name, key, valu):
        pkgstate = self._getStormPkgStateKV(name)
        return pkgstate.set(key, valu)

    async def iterStormPkgState(self, name):
        pkgstate = self._getStormPkgStateKV(name)
        for item in pkgstate.items():
            yield item

    async def addStormPkgQueue(self, pkgname, name):
        guid = s_common.guid((pkgname, name))
        if self.stormpkgqueue.exists(guid):
            mesg = f'Queue named {name} already exists for package {pkgname}!'
            raise s_exc.DupName(mesg=mesg)

        info = {
            'iden': guid,
            'name': name,
            'pkgname': pkgname,
            'created': s_common.now()
        }

        await self._push('storm:pkg:queue:add', pkgname, name, info)

    @s_nexus.Pusher.onPush('storm:pkg:queue:add', reader=False)
    async def _addStormPkgQueue(self, pkgname, name, info):
        guid = s_common.guid((pkgname, name))
        if self.stormpkgqueue.exists(guid):
            return
        await self.stormpkgqueue.add(guid, info)

    async def listStormPkgQueues(self, pkgname=None):
        for pkginfo in self.stormpkgqueue.list():
            if pkgname is None or pkginfo.get('pkgname') == pkgname:
                yield pkginfo

    async def getStormPkgQueue(self, pkgname, name):
        guid = s_common.guid((pkgname, name))
        return self.stormpkgqueue.status(guid)

    async def delStormPkgQueue(self, pkgname, name):
        guid = s_common.guid((pkgname, name))
        if not self.stormpkgqueue.exists(guid):
            mesg = f'No queue named {name} exists for package {pkgname}!'
            raise s_exc.NoSuchName(mesg=mesg)

        await self._push('storm:pkg:queue:del', pkgname, name)

    @s_nexus.Pusher.onPush('storm:pkg:queue:del', reader=False)
    async def _delStormPkgQueue(self, pkgname, name):
        guid = s_common.guid((pkgname, name))
        if not self.stormpkgqueue.exists(guid):
            return
        await self.stormpkgqueue.rem(guid)

    async def stormPkgQueueGet(self, pkgname, name, offs=0, wait=False):
        guid = s_common.guid((pkgname, name))
        async for item in self.stormpkgqueue.gets(guid, offs, cull=False, wait=wait):
            return item

    async def stormPkgQueueGets(self, pkgname, name, offs=0, wait=False, size=None):
        count = 0
        guid = s_common.guid((pkgname, name))
        async for item in self.stormpkgqueue.gets(guid, offs, cull=False, wait=wait):

            yield item

            count += 1
            if size is not None and count >= size:
                return

    async def stormPkgQueuePuts(self, pkgname, name, items):
        return await self._push('storm:pkg:queue:puts', pkgname, name, items)

    @s_nexus.Pusher.onPush('storm:pkg:queue:puts', passitem=True, reader=False)
    async def _stormPkgQueuePuts(self, pkgname, name, items, nexsitem):
        nexsoff, nexsmesg = nexsitem
        guid = s_common.guid((pkgname, name))
        return await self.stormpkgqueue.puts(guid, items, reqid=nexsoff)

    @s_nexus.Pusher.onPushAuto('storm:pkg:queue:cull', reader=False)
    async def stormPkgQueueCull(self, pkgname, name, offs):
        guid = s_common.guid((pkgname, name))
        await self.stormpkgqueue.cull(guid, offs)

    @s_nexus.Pusher.onPushAuto('storm:pkg:queue:pop', reader=False)
    async def stormPkgQueuePop(self, pkgname, name, offs):
        guid = s_common.guid((pkgname, name))
        return await self.stormpkgqueue.pop(guid, offs)

    async def stormPkgQueueSize(self, pkgname, name):
        guid = s_common.guid((pkgname, name))
        return self.stormpkgqueue.size(guid)

    async def _cortexHealth(self, health):
        health.update('cortex', 'nominal')

    async def _loadModels(self):
        mdefs = []

        for path in s_models.modeldefs:
            if (defs := s_dyndeps.getDynLocal(path)) is not None:
                mdefs.extend(defs)

        self._mainlinemdefs = mdefs
        self._mainlinehash = s_common.guid(s_common.flatten(mdefs))

        # If a persisted model exists and its hash differs from the code-derived one,
        # load from persisted. Mirrors hold the cluster's current model until the leader
        # issues model:set after a code change.
        if (persisted := self.cellinfo.get('cortex:model')) is not None:
            oldhash = s_common.guid(s_common.flatten(persisted))
            if self._mainlinehash != oldhash:
                self.model.addModelDefs(persisted)
                self._loadedhash = oldhash
                return

        self.model.addModelDefs(mdefs)
        self._loadedhash = self._mainlinehash

    async def _addModelDefs(self, mods):
        self.model.addModelDefs(mods)
        self._localmodeldefs.append(mods)
        await self._initDeprLocks()
        await self._warnDeprLocks()

    @s_nexus.Pusher.onPush('model:set')
    async def _setModel(self, mdefs):
        modelhash = s_common.guid(s_common.flatten(mdefs))

        if modelhash != self._loadedhash:
            model = s_datamodel.Model(core=self)
            model.addModelDefs(mdefs)
            for localmods in self._localmodeldefs:
                model.addModelDefs(localmods)
            self._applyExtModel(model)
            self.model = model
            await self._initDeprLocks()
            self._loadedhash = modelhash

        if not self.readonly:
            self.cellinfo.set('cortex:model', mdefs)
        await self.feedBeholder('model:set', {'hash': modelhash})

    def _normExtPropDepr(self, form, prop, info):
        depr = info.get('deprecated', s_common.novalu)
        if depr is s_common.novalu:
            return info

        try:
            s_datamodel.reqValidPropDepr(f'{form}:{prop}', depr)
            return info
        except s_exc.BadArg as e:
            mesg = e.get('mesg')
            logger.warning(f'Extended property {form}:{prop} has invalid deprecation info {depr!r}, changing it to {bool(depr)}: {mesg}')
            return {**info, 'deprecated': bool(depr)}

    async def _migrateExtPropDepr(self):
        extprops = self.cortexdata.getSubKeyVal('model:props:')
        for full, (form, prop, tdef, info) in list(extprops.items()):
            norm = self._normExtPropDepr(form, prop, info)
            if norm is not info:
                extprops.set(full, (form, prop, tdef, norm))

    async def _loadExtModel(self):

        self.exttypes = self.cortexdata.getSubKeyVal('model:types:')
        self.extforms = self.cortexdata.getSubKeyVal('model:forms:')
        self.extprops = self.cortexdata.getSubKeyVal('model:props:')
        self.extedges = self.cortexdata.getSubKeyVal('model:edges:')
        self.exttagprops = self.cortexdata.getSubKeyVal('model:tagprops:')

        self._applyExtModel(self.model)

    def _applyExtModel(self, model):
        '''Apply persisted extended model elements to the given DataModel instance.'''

        (forms, errs) = model.addExtTypesForms(self.exttypes.values(), self.extforms.values())

        for (kind, name, e) in errs:
            logger.warning(f'Extended {kind} ({name}) error: {e}')

        for form in forms:
            if form.type.deprecated:
                mesg = f'The extended property {form.name} is using a deprecated type {form.type.name} which will' \
                       f' be removed in 4.0.0'
                logger.warning(mesg)

        for form, prop, tdef, info in self.extprops.values():
            try:
                prop = model.addFormProp(form, prop, tdef, info)
            except Exception as e:
                logger.warning(f'ext prop ({form}:{prop}) error: {e}')
            else:
                if prop.type.deprecated:
                    mesg = f'The extended property {prop.full} is using a deprecated type {prop.type.name} which will' \
                           f' be removed in 4.0.0'
                    logger.warning(mesg)

        for prop, tdef, info in self.exttagprops.values():
            try:
                model.addTagProp(prop, tdef, info)
            except Exception as e:
                logger.warning(f'ext tag prop ({prop}) error: {e}')

        for edge, info in self.extedges.values():
            try:
                model.addEdge(edge, info)
            except Exception as e:
                logger.warning(f'ext edge ({edge}) error: {e}')

    async def getExtModel(self):
        '''
        Get all extended model properties in the Cortex.

        Returns:
            dict: A dictionary containing forms, form properties, and tag properties.
        '''
        ret = collections.defaultdict(list)
        for typename, basetype, typeopts, typeinfo in self.exttypes.values():
            ret['types'].append((typename, basetype, typeopts, typeinfo))

        for formname, basetype, typeopts, typeinfo in self.extforms.values():
            ret['forms'].append((formname, basetype, typeopts, typeinfo))

        for form, prop, tdef, info in self.extprops.values():
            ret['props'].append((form, prop, tdef, info))

        for prop, tdef, info in self.exttagprops.values():
            ret['tagprops'].append((prop, tdef, info))

        for edge, info in self.extedges.values():
            ret['edges'].append((edge, info))

        ret['version'] = (1, 0)
        return copy.deepcopy(dict(ret))

    async def addExtModel(self, model):
        '''
        Add an extended model definition to a Cortex from the output of getExtModel().

        Args:
            model (dict): An extended model dictionary.

        Returns:
            Bool: True when the model was added.

        Raises:
            s_exc.BadFormDef: If a form exists with a different definition than the provided definition.
            s_exc.BadPropDef: If a property or tagprop exists with a different definition
                              than the provided definition.
            s_exc.BadEdgeDef: If an edge exists with a different definition than the provided definition.
        '''

        # Get our current model definition
        emodl = await self.getExtModel()
        amodl = collections.defaultdict(list)

        types = {info[0]: info for info in model.get('types', ())}
        forms = {info[0]: info for info in model.get('forms', ())}
        props = {(info[0], info[1]): info for info in model.get('props', ())}
        tagprops = {info[0]: info for info in model.get('tagprops', ())}
        edges = {info[0]: info for info in model.get('edges', ())}

        etyps = {info[0]: info for info in emodl.get('types', ())}
        efrms = {info[0]: info for info in emodl.get('forms', ())}
        eprops = {(info[0], info[1]): info for info in emodl.get('props', ())}
        etagprops = {info[0]: info for info in emodl.get('tagprops', ())}
        eedges = {info[0]: info for info in emodl.get('edges', ())}

        for (name, info) in types.items():
            enfo = etyps.get(name)
            if enfo is None:
                amodl['types'].append(info)
                continue
            if enfo == info:
                continue
            mesg = f'Extended type definition differs from existing definition for {name}.'
            raise s_exc.BadTypeDef(mesg=mesg, name=name)

        for (name, info) in forms.items():
            enfo = efrms.get(name)
            if enfo is None:
                amodl['forms'].append(info)
                continue
            if enfo == info:
                continue
            mesg = f'Extended form definition differs from existing definition for {name}.'
            raise s_exc.BadFormDef(mesg=mesg, name=name)

        for (name, info) in props.items():
            enfo = eprops.get(name)
            if enfo is None:
                amodl['props'].append(info)
                continue
            if enfo == info:
                continue
            mesg = f'Extended prop definition differs from existing definition for {name}'
            raise s_exc.BadPropDef(mesg=mesg, name=name)

        for (name, info) in tagprops.items():
            enfo = etagprops.get(name)
            if enfo is None:
                amodl['tagprops'].append(info)
                continue
            if enfo == info:
                continue
            mesg = f'Extended tagprop definition differs from existing definition for {name}'
            raise s_exc.BadPropDef(mesg=mesg, name=name)

        for (name, info) in edges.items():
            enfo = eedges.get(name)
            if enfo is None:
                amodl['edges'].append(info)
                continue
            if enfo == info:
                continue

            (n1form, verb, n2form) = info[0]
            mesg = f'Extended edge definition differs from existing definition for {info[0]}'
            raise s_exc.BadEdgeDef(mesg=mesg, n1form=n1form, verb=verb, n2form=n2form)

        for typename, basetype, typeopts, typeinfo in amodl['types']:
            await self.addType(typename, basetype, typeopts, typeinfo)

        formchildren = collections.defaultdict(list)

        async def addForms(infos):
            for formname, basetype, typeopts, typeinfo in infos:
                if self.model.type(basetype) is None:
                    formchildren[basetype].append((formname, basetype, typeopts, typeinfo))
                    continue

                form = await self.addForm(formname, basetype, typeopts, typeinfo)

                if (cinfos := formchildren.pop(formname, None)) is not None:
                    await addForms(cinfos)

        await addForms(amodl['forms'])

        for form, prop, tdef, info in amodl['props']:
            await self.addFormProp(form, prop, tdef, info)

        for prop, tdef, info in amodl['tagprops']:
            await self.addTagProp(prop, tdef, info)

        for edge, info in amodl['edges']:
            await self.addEdge(edge, info)

        return True

    @s_cell.from_leader
    async def addForm(self, formname, basetype, typeopts, typeinfo):
        if not isinstance(typeopts, dict):
            mesg = 'Form type options should be a dict.'
            raise s_exc.BadArg(form=formname, mesg=mesg)

        if not isinstance(typeinfo, dict):
            mesg = 'Form type info should be a dict.'
            raise s_exc.BadArg(form=formname, mesg=mesg)

        if not formname.startswith('_'):
            mesg = 'Extended form must begin with "_"'
            raise s_exc.BadFormDef(form=formname, mesg=mesg)

        if self.model.form(formname) is not None:
            mesg = f'Form name already exists: {formname}'
            raise s_exc.DupFormName(mesg=mesg)

        if self.model.type(formname) is not None:
            mesg = f'Type already exists: {formname}'
            raise s_exc.DupTypeName.init(formname)

        formtype = self.model.getTypeClone((basetype, typeopts))

        if formtype.isarray:
            mesg = 'Forms may not be array types.'
            raise s_exc.BadFormDef(mesg=mesg, form=formname)

        # strategies may not name extended props, since they are added after extended forms on boot
        propnames = ()
        if (pform := self.model.form(basetype)) is not None:
            propnames = [name for name, prop in pform.props.items() if not prop.isext]

        ifaces = s_types.mergeIfaces(formtype.info.get('interfaces', ()), typeinfo.get('interfaces', ()))
        self.model.reqFormDeconflict(formname, formtype, ifaces, propnames)

        return await self._push('model:form:add', formname, basetype, typeopts, typeinfo)

    @s_nexus.Pusher.onPush('model:form:add')
    async def _addForm(self, formname, basetype, typeopts, typeinfo):
        if self.model.form(formname) is not None:
            return

        self.model.addType(formname, basetype, typeopts, typeinfo)

        try:
            self.model.addForm(formname, typeinfo, ())
        except Exception:
            self.model.delType(formname)
            raise

        if not self.readonly:
            self.extforms.set(formname, (formname, basetype, typeopts, typeinfo))
        await self.fire('core:extmodel:change', form=formname, act='add', type='form')
        form = self.model.form(formname)
        ftyp = self.model.type(formname)
        if form and ftyp:
            await self.feedBeholder('model:form:add', {'form': form.pack(), 'type': ftyp.pack()})

    async def delForm(self, formname):
        if not formname.startswith('_'):
            mesg = 'Extended form must begin with "_"'
            raise s_exc.BadFormDef(form=formname, mesg=mesg)

        if self.model.form(formname) is None:
            raise s_exc.NoSuchForm.init(formname)

        return await self._push('model:form:del', formname)

    @s_nexus.Pusher.onPush('model:form:del')
    async def _delForm(self, formname):
        if self.model.form(formname) is None:
            return

        for layr in self.layers.values():
            async for item in layr.iterFormRows(formname):
                mesg = f'Nodes still exist with form: {formname} in layer {layr.iden}'
                raise s_exc.CantDelForm(mesg=mesg)

        self.model.reqTypeNotInUse(formname)

        self.model.delForm(formname)
        self.model.delType(formname)

        if not self.readonly:
            self.extforms.pop(formname, None)
        await self.fire('core:extmodel:change', form=formname, act='del', type='form')
        await self.feedBeholder('model:form:del', {'form': formname})

    @s_cell.from_leader
    async def addType(self, typename, basetype, typeopts, typeinfo):
        if not isinstance(typeopts, dict):
            mesg = 'Type options should be a dict.'
            raise s_exc.BadArg(type=typename, mesg=mesg)

        if not isinstance(typeinfo, dict):
            mesg = 'Type info should be a dict.'
            raise s_exc.BadArg(type=typename, mesg=mesg)

        if not typename.startswith('_'):
            mesg = 'Extended type must begin with "_".'
            raise s_exc.BadTypeDef(type=typename, mesg=mesg)

        if self.model.type(typename) is not None:
            raise s_exc.DupTypeName.init(typename)

        if (base := self.model.type(basetype)) is None:
            mesg = f'Specified base type {basetype} does not exist.'
            raise s_exc.NoSuchType(mesg=mesg, name=basetype)

        if base.isarray:
            mesg = f'The array type may only be used inline on a property, not as the base ' \
                   f'for a named type ({typename}).'
            raise s_exc.BadTypeDef(mesg=mesg, name=typename)

        base.clone(typeopts)

        return await self._push('model:type:add', typename, basetype, typeopts, typeinfo)

    @s_nexus.Pusher.onPush('model:type:add')
    async def _addType(self, typename, basetype, typeopts, typeinfo):
        if self.model.type(typename) is not None:
            return

        self.model.addType(typename, basetype, typeopts, typeinfo)

        if not self.readonly:
            self.exttypes.set(typename, (typename, basetype, typeopts, typeinfo))
        await self.fire('core:extmodel:change', name=typename, act='add', type='type')

        if (_type := self.model.type(typename)) is not None:
            await self.feedBeholder('model:type:add', {'type': _type.pack(), 'name': typename})

    async def delType(self, typename):
        if not typename.startswith('_'):
            mesg = 'Extended type must begin with "_".'
            raise s_exc.BadTypeDef(type=typename, mesg=mesg)

        if self.model.type(typename) is None:
            raise s_exc.NoSuchType.init(typename)

        return await self._push('model:type:del', typename)

    @s_nexus.Pusher.onPush('model:type:del')
    async def _delType(self, typename):
        if self.model.type(typename) is None:
            return

        self.model.delType(typename)

        if not self.readonly:
            self.exttypes.pop(typename, None)
        await self.fire('core:extmodel:change', name=typename, act='del', type='type')
        await self.feedBeholder('model:type:del', {'type': typename})

    @s_cell.from_leader
    async def addFormProp(self, form, prop, tdef, info):
        if not isinstance(tdef, tuple):
            mesg = 'Form property type definitions should be a tuple.'
            raise s_exc.BadArg(form=form, mesg=mesg)

        if not isinstance(info, dict):
            mesg = 'Form property definitions should be a dict.'
            raise s_exc.BadArg(form=form, mesg=mesg)

        if not prop.startswith('_'):
            mesg = 'Extended prop must begin with "_".'
            raise s_exc.BadPropDef(prop=prop, mesg=mesg)

        if not s_grammar.isBasePropNoPivprop(prop):
            mesg = f'Invalid prop name {prop}'
            raise s_exc.BadPropDef(prop=prop, mesg=mesg)

        for cform in self.model.getChildForms(form):
            _form = self.model.form(cform)
            if _form is None:
                raise s_exc.NoSuchForm.init(cform)
            if _form.prop(prop):
                raise s_exc.DupPropName(mesg=f'Cannot add duplicate form prop {form} {prop}',
                                         form=cform, prop=prop)

        # Validate the typedef and deprecation info on the leader so a bad ext prop is rejected
        # before the nexus push. Inline type opts are only permitted on an array container; other
        # types must reference a named type. The original tdef is pushed so _applyExtModel
        # re-derives it.
        self.model._reqValidPropTypedef(prop, tdef, info, formname=form)
        s_datamodel.reqValidPropDepr(f'{form}:{prop}', info.get('deprecated', False))
        if 'array' in info:
            self.model.getPropTypeClone(tdef, info)
        else:
            self.model.getTypeClone(self.model.convertTypedef(tdef))

        await self._push('model:prop:add', form, prop, tdef, info)

    @s_nexus.Pusher.onPush('model:prop:add')
    async def _addFormProp(self, form, prop, tdef, info):
        if (_form := self.model.form(form)) is not None and _form.prop(prop) is not None:
            return

        info = self._normExtPropDepr(form, prop, info)

        _prop = self.model.addFormProp(form, prop, tdef, info)
        if _prop.type.deprecated:
            mesg = f'The extended property {_prop.full} is using a deprecated type {_prop.type.name} which will' \
                   f' be removed in 4.0.0'
            logger.warning(mesg)

        full = f'{form}:{prop}'
        if not self.readonly:
            self.extprops.set(full, (form, prop, tdef, info))
        await self.fire('core:extmodel:change', form=form, prop=prop, act='add', type='formprop')
        prop = self.model.prop(full)
        if prop:
            await self.feedBeholder('model:prop:add', {'form': form, 'prop': prop.pack()})

    async def delFormProp(self, form, prop):
        self.reqExtProp(form, prop)
        return await self._push('model:prop:del', form, prop)

    async def _delAllFormProp(self, formname, propname, meta):
        '''
        Delete all instances of a property from all layers.

        NOTE: This does not fire triggers.
        '''
        self.reqExtProp(formname, propname)

        for cform in self.model.getChildForms(formname):
            fullname = f'{cform}:{propname}'
            prop = self.model.prop(fullname)

            await self.setPropLocked(fullname, True)

            for layr in list(self.layers.values()):

                genr = layr.iterPropRows(cform, propname)

                async for rows in s_coro.chunks(genr):
                    nodeedits = []
                    for nid, valu in rows:
                        nodeedits.append((s_common.int64un(nid), prop.form.name, (
                            (s_layer.EDIT_PROP_DEL, (prop.name, None, prop.type.stortype), ()),
                        )))

                    await layr.saveNodeEdits(nodeedits, meta)
                    await asyncio.sleep(0)

    async def _delAllTagProp(self, propname, meta):
        '''
        Delete all instances of a tag property from all layers.

        NOTE: This does not fire triggers.
        '''
        self.reqExtTagProp(propname)
        prop = self.model.getTagProp(propname)

        await self.setTagPropLocked(propname, True)

        for layr in list(self.layers.values()):

            for form, tag, tagprop in layr.getTagPropIndexes():

                if form is None or tag is None:
                    continue

                if tagprop != propname: # pragma: no cover
                    await asyncio.sleep(0)
                    continue

                genr = layr.iterTagPropRows(tag, tagprop, form)

                async for rows in s_coro.chunks(genr):
                    nodeedits = []
                    for nid, valu in rows:
                        nodeedits.append((s_common.int64un(nid), form, (
                            (s_layer.EDIT_TAGPROP_DEL, (tag, prop.name), ()),
                        )))

                    await layr.saveNodeEdits(nodeedits, meta)
                    await asyncio.sleep(0)

    def reqExtProp(self, form, prop):
        full = f'{form}:{prop}'
        pdef = self.extprops.get(full)
        if pdef is None:
            mesg = f'No ext prop named {full}'
            raise s_exc.NoSuchProp(form=form, prop=prop, mesg=mesg)
        return pdef

    def reqExtTagProp(self, name):
        pdef = self.exttagprops.get(name)
        if pdef is None:
            mesg = f'No tag prop named {name}'
            raise s_exc.NoSuchTagProp(mesg=mesg, name=name)
        return pdef

    @s_nexus.Pusher.onPush('model:prop:del')
    async def _delFormProp(self, form, prop):
        '''
        Remove an extended property from the cortex.
        '''
        full = f'{form}:{prop}'

        # guard on the in-memory model (see _addTagProp) so a readonly cortex
        # that replays this handler removes the prop from its model.
        _form = self.model.form(form)
        if _form is None or _form.prop(prop) is None:
            return

        for formname in self.model.getChildForms(form):
            for layr in self.layers.values():
                async for item in layr.iterPropRows(formname, prop):
                    mesg = f'Nodes still exist with prop: {formname}:{prop} in layer {layr.iden}'
                    raise s_exc.CantDelProp(mesg=mesg)

        self.model.delFormProp(form, prop)
        if not self.readonly:
            self.extprops.pop(full, None)
            self.modellocks.pop(f'prop/{full}', None)
        await self.fire('core:extmodel:change',
                        form=form, prop=prop, act='del', type='formprop')

        await self.feedBeholder('model:prop:del', {'form': form, 'prop': prop})

    @s_cell.from_leader
    async def addTagProp(self, name, tdef, info):
        if not isinstance(tdef, tuple):
            mesg = 'Tag property type definitions should be a tuple.'
            raise s_exc.BadArg(name=name, mesg=mesg)

        if not isinstance(info, dict):
            mesg = 'Tag property definitions should be a dict.'
            raise s_exc.BadArg(name=name, mesg=mesg)

        if not name.startswith('_'):
            mesg = 'Extended tag property names must begin with "_".'
            raise s_exc.BadPropDef(name=name, mesg=mesg)

        if not s_grammar.isBasePropNoPivprop(name):
            mesg = f'Invalid prop name {name}'
            raise s_exc.BadPropDef(name=name, mesg=mesg)

        if self.exttagprops.get(name) is not None:
            raise s_exc.DupPropName(name=name)

        self.model.getTypeClone(tdef)

        return await self._push('model:tagprop:add', name, tdef, info)

    @s_nexus.Pusher.onPush('model:tagprop:add')
    async def _addTagProp(self, name, tdef, info):
        # guard on the in-memory model (what this handler mutates) rather than
        # the persisted ext store: a readonly cortex replays this handler to
        # refresh its model, and its ext store is shared read-through, so a
        # persisted-state guard would wrongly short-circuit the in-memory add.
        # Equivalent on the leader (both are set together).
        if self.model.tagprop(name) is not None:
            return

        self.model.addTagProp(name, tdef, info)

        if not self.readonly:
            self.exttagprops.set(name, (name, tdef, info))
        await self.fire('core:tagprop:change', name=name, act='add')
        tagp = self.model.tagprop(name)
        if tagp:
            await self.feedBeholder('model:tagprop:add', tagp.pack())

    async def delTagProp(self, name):
        if not name.startswith('_'):
            mesg = f'Tag property {name!r} is a built-in and may not be deleted.'
            raise s_exc.BadPropDef(name=name, mesg=mesg)
        self.reqExtTagProp(name)
        return await self._push('model:tagprop:del', name)

    @s_nexus.Pusher.onPush('model:tagprop:del')
    async def _delTagProp(self, name):
        # guard on the in-memory model (see _addTagProp) so a readonly cortex
        # that replays this handler removes the tagprop from its model.
        if self.model.tagprop(name) is None:
            return

        for layr in self.layers.values():
            if await layr.hasTagProp(name):
                mesg = f'Nodes still exist with tagprop: {name} in layer {layr.iden}'
                raise s_exc.CantDelProp(mesg=mesg)

        self.model.delTagProp(name)

        if not self.readonly:
            self.exttagprops.pop(name, None)
            self.modellocks.pop(f'tagprop/{name}', None)
        await self.fire('core:tagprop:change', name=name, act='del')
        await self.feedBeholder('model:tagprop:del', {'tagprop': name})

    @s_cell.from_leader
    async def addEdge(self, edge, edgeinfo):
        if not isinstance(edgeinfo, dict):
            mesg = 'Edge info should be a dict.'
            raise s_exc.BadArg(mesg=mesg, edgeinfo=edgeinfo)

        (n1form, verb, n2form) = edge
        if not verb.startswith('_'):
            mesg = f'Extended edge verb must begin with "_"; got {verb}'
            raise s_exc.BadEdgeDef(mesg=mesg, n1form=n1form, verb=verb, n2form=n2form)

        if n1form is not None:
            self.model._reqFormName(n1form)

        if n2form is not None:
            self.model._reqFormName(n2form)

        if self.model.edge(edge) is not None:
            raise s_exc.DupEdgeType.init(edge)

        return await self._push('model:edge:add', edge, edgeinfo)

    @s_nexus.Pusher.onPush('model:edge:add')
    async def _addEdge(self, edge, edgeinfo):
        if self.model.edge(edge) is not None:
            return

        self.model.addEdge(edge, edgeinfo)

        if not self.readonly:
            self.extedges.set(s_common.guid(edge), (edge, edgeinfo))
        await self.fire('core:extmodel:change', edge=edge, act='add', type='edge')
        await self.feedBeholder('model:edge:add', {'edge': edge, 'info': edgeinfo})

    async def delEdge(self, edge):
        if self.extedges.get(s_common.guid(edge)) is None:
            raise s_exc.NoSuchEdge.init(edge)

        return await self._push('model:edge:del', edge)

    @s_nexus.Pusher.onPush('model:edge:del')
    async def _delEdge(self, edge):
        edgeguid = s_common.guid(edge)
        # guard on the in-memory model (see _addTagProp) so a readonly cortex
        # that replays this handler removes the edge from its model.
        if self.model.edge(edge) is None:
            return

        (n1form, verb, n2form) = edge

        for layr in self.layers.values():
            if layr.getEdgeVerbCount(verb, n1form=n1form, n2form=n2form) > 0:
                mesg = f'Nodes still exist with edge: {edge} in layer {layr.iden}'
                raise s_exc.CantDelEdge(mesg=mesg)

        self.model.delEdge(edge)

        if not self.readonly:
            self.extedges.pop(edgeguid, None)
        await self.fire('core:extmodel:change', edge=edge, act='del', type='edge')
        await self.feedBeholder('model:edge:del', {'edge': edge})

    async def _onCoreFini(self):
        '''
        Generic fini handler for cortex components which may change or vary at runtime.
        '''
        # the axon and jsonstor are owned by the HasAxon / HasJsonStor mixins,
        # so they do not need teardown here.
        self._failStormInputs('The Cortex is shutting down.')

    async def _initCoreInfo(self):
        self.stormvars = self.cortexdata.getSubKeyVal('storm:vars:')

    async def _initDeprLocks(self):

        self.deprlocks = self.cortexdata.getSubKeyVal('model:deprlocks:')
        self.modellocks = self.cortexdata.getSubKeyVal('model:locks:')

        for name, locked in self.deprlocks.items():

            form = self.model.form(name)
            if form is not None:
                form.locked = locked

            prop = self.model.prop(name)
            if prop is not None:
                prop.locked = locked

            _type = self.model.type(name)
            if _type is not None:
                _type.locked = locked

        for name, locked in self.modellocks.items():

            prop = None
            elemtype, elemname = name.split('/', 1)

            if elemtype == 'prop':
                prop = self.model.prop(elemname)
            elif elemtype == 'tagprop':
                prop = self.model.getTagProp(elemname)

            if prop is not None:
                prop.locked = locked

    async def getJsonObj(self, path):
        jsonstor = await self.getJsonStor()
        return await jsonstor.getPathObj(path)

    async def hasJsonObj(self, path):
        jsonstor = await self.getJsonStor()
        return await jsonstor.hasPathObj(path)

    async def getJsonObjs(self, path):
        jsonstor = await self.getJsonStor()
        async for item in jsonstor.getPathObjs(path):
            yield item

    async def getJsonObjProp(self, path, prop):
        jsonstor = await self.getJsonStor()
        return await jsonstor.getPathObjProp(path, prop)

    async def delJsonObj(self, path):
        jsonstor = await self.getJsonStor()
        return await jsonstor.delPathObj(path)

    async def delJsonObjProp(self, path, prop):
        jsonstor = await self.getJsonStor()
        return await jsonstor.delPathObjProp(path, prop)

    async def setJsonObj(self, path, item):
        jsonstor = await self.getJsonStor()
        return await jsonstor.setPathObj(path, item)

    async def setJsonObjProp(self, path, prop, item):
        jsonstor = await self.getJsonStor()
        return await jsonstor.setPathObjProp(path, prop, item)

    async def getUserNotif(self, indx):
        jsonstor = await self.getJsonStor()
        return await jsonstor.getUserNotif(indx)

    async def delUserNotif(self, indx):
        jsonstor = await self.getJsonStor()
        return await jsonstor.delUserNotif(indx)

    async def addUserNotif(self, useriden, mesgtype, mesgdata=None):
        jsonstor = await self.getJsonStor()
        return await jsonstor.addUserNotif(useriden, mesgtype, mesgdata=mesgdata)

    async def iterUserNotifs(self, useriden, size=None):
        jsonstor = await self.getJsonStor()
        async for item in jsonstor.iterUserNotifs(useriden, size=size):
            yield item

    async def watchAllUserNotifs(self, offs=None):
        jsonstor = await self.getJsonStor()
        async for item in jsonstor.watchAllUserNotifs(offs=offs):
            yield item

    async def _initStormCmds(self):
        '''
        Registration for built-in Storm commands.
        '''
        self.addStormCmd(s_storm.MaxCmd)
        self.addStormCmd(s_storm.MinCmd)
        self.addStormCmd(s_storm.SortCmd)
        self.addStormCmd(s_storm.TeeCmd)
        self.addStormCmd(s_storm.DiffCmd)
        self.addStormCmd(s_storm.OnceCmd)
        self.addStormCmd(s_storm.TreeCmd)
        self.addStormCmd(s_storm.HelpCmd)
        self.addStormCmd(s_storm.SpinCmd)
        self.addStormCmd(s_storm.UniqCmd)
        self.addStormCmd(s_storm.BatchCmd)
        self.addStormCmd(s_storm.CountCmd)
        self.addStormCmd(s_storm.GraphCmd)
        self.addStormCmd(s_storm.LimitCmd)
        self.addStormCmd(s_storm.MergeCmd)
        self.addStormCmd(s_storm.RunAsCmd)
        self.addStormCmd(s_storm.SleepCmd)
        self.addStormCmd(s_storm.CopyToCmd)
        self.addStormCmd(s_storm.DivertCmd)
        self.addStormCmd(s_storm.ScrapeCmd)
        self.addStormCmd(s_storm.DelNodeCmd)
        self.addStormCmd(s_storm.LiftByVerb)
        self.addStormCmd(s_storm.MoveTagCmd)
        self.addStormCmd(s_storm.ColorizeCmd)
        self.addStormCmd(s_storm.EdgesDelCmd)
        self.addStormCmd(s_storm.ParallelCmd)
        self.addStormCmd(s_storm.TagPruneCmd)
        self.addStormCmd(s_storm.ViewExecCmd)
        self.addStormCmd(s_storm.IntersectCmd)
        self.addStormCmd(s_storm.MoveNodesCmd)
        self.addStormCmd(s_storm.BackgroundCmd)
        self.addStormCmd(s_stormlib_macro.MacroExecCmd)
        self.addStormCmd(s_stormlib_storm.StormExecCmd)
        self.addStormCmd(s_stormlib_storm.StormLintCmd)
        self.addStormCmd(s_stormlib_stats.StatsCountByCmd)

        cmdmods = [
            s_storm,
            s_stormsvc,
            s_stormlib_aha,
            s_stormlib_auth,
            s_stormlib_cortex,
            s_stormlib_gen,
            s_stormlib_index,
            s_stormlib_macro,
            s_stormlib_model,
            s_stormlib_pkg,
            s_stormlib_task,
            s_stormlib_vault,
            s_stormlib_quorum,
            s_stormlib_vertex,
        ]

        for cmod in cmdmods:
            for cdef in cmod.stormcmds:
                await self._trySetStormCmd(cdef.get('name'), cdef)

    async def _initPureStormCmds(self):
        oldcmds = []
        for name, cdef in self.cmddefs.items():
            # a storm service used to be able to add a standalone command, which
            # it tracked with an svciden under cmdconf. a service now delivers a
            # storm package instead, so any command left carrying one is an orphan.
            cmdconf = cdef.get('cmdconf')
            if cmdconf is not None and cmdconf.get('svciden') is not None:
                oldcmds.append(name)
            else:
                await self._trySetStormCmd(name, cdef)

        for name in oldcmds:
            logger.warning(f'Removing old command: [{name}]')
            self.cmddefs.pop(name)

        for pkgdef in self.pkgdefs.values():
            await self._tryLoadStormPkg(pkgdef)

    async def _trySetStormCmd(self, name, cdef):
        try:
            self._setStormCmd(cdef)
        except Exception:
            logger.exception(f'Storm command load failed: {name}')

    def _initStormLibs(self):
        '''
        Registration for built-in Storm Libraries
        '''

        for path, ctor in s_stormtypes.registry.iterLibs():
            # Ensure each ctor's permdefs are valid
            for pdef in ctor._storm_lib_perms:
                s_schemas.reqValidPermDef(pdef)

            self.addStormLib(path, ctor)

    def _initCortexHttpApi(self):
        '''
        Registration for built-in Cortex httpapi endpoints
        '''
        self.addHttpApi('/api/v3/feed', s_httpapi.FeedV3, {'cell': self})
        self.addHttpApi('/api/v3/storm', s_httpapi.StormV3, {'cell': self})
        self.addHttpApi('/api/v3/storm/call', s_httpapi.StormCallV3, {'cell': self})
        self.addHttpApi('/api/v3/storm/export', s_httpapi.StormExportV3, {'cell': self})
        self.addHttpApi('/api/v3/reqvalidstorm', s_httpapi.ReqValidStormV3, {'cell': self})
        self.addHttpApi('/api/v3/isvalidstorm', s_httpapi.IsValidStormV3, {'cell': self})

        self.addHttpApi('/api/v3/storm/vars/set', s_httpapi.StormVarsSetV3, {'cell': self})
        self.addHttpApi('/api/v3/storm/vars/get', s_httpapi.StormVarsGetV3, {'cell': self})
        self.addHttpApi('/api/v3/storm/vars/pop', s_httpapi.StormVarsPopV3, {'cell': self})

        self.addHttpApi('/api/v3/vault/list', s_httpapi.VaultListV3, {'cell': self})
        self.addHttpApi('/api/v3/vault/get', s_httpapi.VaultGetV3, {'cell': self})
        self.addHttpApi('/api/v3/vault/add', s_httpapi.VaultAddV3, {'cell': self})
        self.addHttpApi('/api/v3/vault/mod', s_httpapi.VaultModV3, {'cell': self})
        self.addHttpApi('/api/v3/vault/del', s_httpapi.VaultDelV3, {'cell': self})

        self.addHttpApi('/api/v3/model', s_httpapi.ModelV3, {'cell': self})
        self.addHttpApi('/api/v3/model/norm', s_httpapi.ModelNormV3, {'cell': self})

        self.addHttpApi('/api/v3/core/info', s_httpapi.CoreInfoV3, {'cell': self})

        self.addHttpApi('/api/v3/axon/files/del', CortexAxonHttpDelV3, {'cell': self})
        self.addHttpApi('/api/v3/axon/files/put', CortexAxonHttpUploadV3, {'cell': self})
        self.addHttpApi('/api/v3/axon/files/has/sha256/([0-9a-fA-F]{64}$)', CortexAxonHttpHasV3, {'cell': self})
        self.addHttpApi('/api/v3/axon/files/by/sha256/([0-9a-fA-F]{64}$)', CortexAxonHttpBySha256V3, {'cell': self})
        self.addHttpApi('/api/v3/axon/files/by/sha256/(.*)', CortexAxonHttpBySha256InvalidV3, {'cell': self})

        self.addHttpApi('/api/ext/(.*)', s_httpapi.ExtApiHandler, {'cell': self})

    def _initCortexExtHttpApi(self):
        self._exthttpapis.clear()
        self._exthttpapicache.clear()

        byts = self.slab.get(self._exthttpapiorder, self.httpextapidb)
        if byts is None:
            return

        order = s_msgpack.un(byts)

        for iden in order:
            byts = self.slab.get(s_common.uhex(iden), self.httpextapidb)
            if byts is None:  # pragma: no cover
                logger.error(f'Missing HTTP API definition for iden={iden}')
                continue
            adef = s_msgpack.un(byts)
            self._exthttpapis[adef.get('iden')] = adef

    async def addHttpExtApi(self, adef):
        path = adef.get('path')
        try:
            _ = regex.compile(path)
        except Exception as e:
            mesg = f'Invalid path for Extended HTTP API - cannot compile regular expression for [{path}] : {e}'
            raise s_exc.BadArg(mesg=mesg) from None

        if adef.get('iden') is None:
            adef['iden'] = s_common.guid()

        iden = adef['iden']
        if self._exthttpapis.get(iden) is not None:
            raise s_exc.DupIden(mesg=f'Duplicate iden specified for Extended HTTP API: {iden}', iden=iden)

        adef['created'] = s_common.now()
        adef['updated'] = adef['created']
        adef = s_schemas.reqValidHttpExtAPIConf(adef)
        return await self._push('http:api:add', adef)

    @s_nexus.Pusher.onPush('http:api:add')
    async def _addHttpExtApi(self, adef):
        iden = adef.get('iden')

        # Update the in-memory cache from the event args (new handlers go to the
        # end of the ordered dict) rather than re-reading the slab: a readonly
        # cortex replays this handler to refresh its cache, and reading the slab
        # here would race the leader's cortex slab commit. Durable writes are
        # skipped on a readonly cortex (the leader already committed them).
        self._exthttpapis[iden] = adef
        self._exthttpapicache.clear()

        if not self.readonly:
            await self.slab.put(s_common.uhex(iden), s_msgpack.en(adef), db=self.httpextapidb)
            await self.slab.put(self._exthttpapiorder, s_msgpack.en(list(self._exthttpapis)), db=self.httpextapidb)

        return adef

    @s_nexus.Pusher.onPushAuto('http:api:del')
    async def delHttpExtApi(self, iden):
        if s_common.isguid(iden) is False:
            raise s_exc.BadArg(mesg=f'Must provide an iden. Got {iden}')

        # Drop from the in-memory cache (and persist the resulting order) without
        # re-reading the slab - see _addHttpExtApi.
        self._exthttpapis.pop(iden, None)
        self._exthttpapicache.clear()

        if not self.readonly:
            self.slab.pop(s_common.uhex(iden), db=self.httpextapidb)
            await self.slab.put(self._exthttpapiorder, s_msgpack.en(list(self._exthttpapis)), db=self.httpextapidb)

        return

    async def modHttpExtApi(self, iden, name, valu):
        # Created, Creator, Updated are not mutable
        if name in ('name', 'desc', 'runas', 'methods', 'authenticated', 'perms', 'readonly', 'vars'):
            # Schema takes care of these values
            pass
        elif name == 'owner':
            _obj = await self.getUserDef(valu, packroles=False)
            if _obj is None:
                raise s_exc.NoSuchUser(mesg=f'Cannot set owner={valu} on extended httpapi, it does not exist.')
        elif name == 'view':
            _obj = self.getView(valu)
            if _obj is None:
                raise s_exc.NoSuchView(mesg=f'Cannot set view={valu} on extended httpapi, it does not exist.')
        elif name == 'path':
            try:
                _ = regex.compile(valu)
            except Exception as e:
                mesg = f'Invalid path for Extended HTTP API - cannot compile regular expression for [{valu}] : {e}'
                raise s_exc.BadArg(mesg=mesg) from None
        else:
            raise s_exc.BadArg(mesg=f'Cannot set {name=} on extended httpapi')

        if self._exthttpapis.get(iden) is None:
            raise s_exc.NoSuchIden(mesg=f'No http api for {iden=}', iden=iden)

        return await self._push('http:api:mod', iden, name, valu, s_common.now())

    @s_nexus.Pusher.onPush('http:api:mod')
    async def _modHttpExtApi(self, iden, name, valu, updated):
        # Read the current def from the in-memory cache (authoritative on the
        # leader and kept current by replay on a readonly cortex) rather than the
        # slab, which a readonly cortex may not yet see committed - see
        # _addHttpExtApi.
        adef = self._exthttpapis.get(iden)
        if adef is None:
            raise s_exc.NoSuchIden(mesg=f'No http api for {iden=}', iden=iden)

        adef = copy.deepcopy(adef)
        adef[name] = valu
        adef['updated'] = updated
        adef = s_schemas.reqValidHttpExtAPIConf(adef)

        self._exthttpapis[iden] = adef
        self._exthttpapicache.clear()

        if not self.readonly:
            await self.slab.put(s_common.uhex(iden), s_msgpack.en(adef), db=self.httpextapidb)

        return adef

    @s_nexus.Pusher.onPushAuto('http:api:indx')
    async def setHttpApiIndx(self, iden, indx):
        if indx < 0:
            raise s_exc.BadArg(mesg=f'indx must be greater than or equal to 0; got {indx}')

        # Reorder using the in-memory key order rather than the slab order, which
        # a readonly cortex may not yet see committed - see _addHttpExtApi.
        order = list(self._exthttpapis)
        if not order:
            raise s_exc.SynErr(mesg='No Extended HTTP handlers registered. Cannot set order.')

        if iden not in self._exthttpapis:
            raise s_exc.NoSuchIden(mesg=f'Extended HTTP API is not set: {iden}')

        if order.index(iden) == indx:
            return indx
        order.remove(iden)
        # indx values > length of the list end up at the end of the list.
        order.insert(indx, iden)

        self._exthttpapis = {iapi: self._exthttpapis[iapi] for iapi in order}
        self._exthttpapicache.clear()

        if not self.readonly:
            await self.slab.put(self._exthttpapiorder, s_msgpack.en(order), db=self.httpextapidb)
        return order.index(iden)

    async def getHttpExtApis(self):
        return copy.deepcopy(list(self._exthttpapis.values()))

    async def getHttpExtApi(self, iden):
        adef = self._exthttpapis.get(iden)
        if adef is None:
            raise s_exc.NoSuchIden(mesg=f'No extended http api for {iden=}', iden=iden)
        return copy.deepcopy(adef)

    async def getHttpExtApiByPath(self, path):
        iden, args = self._exthttpapicache.get(path)
        adef = copy.deepcopy(self._exthttpapis.get(iden))
        return adef, args

    def _getHttpExtApiByPath(self, key):
        # Cache callback.
        # Returns (iden, args) or (None, ()) for caching.
        for iden, adef in self._exthttpapis.items():
            match = regex.fullmatch(adef.get('path'), key)
            if match is None:
                continue
            return iden, match.groups()
        return None, ()

    def _initViewHooks(self):
        self.viewhooks.clear()

        hdefs = [s_msgpack.un(byts) for _, byts in self.slab.scanByFull(db=self.viewhookdb)]
        hdefs.sort(key=lambda hdef: hdef.get('created'))

        for hdef in hdefs:
            self.viewhooks[hdef.get('iden')] = hdef

    async def addViewHook(self, hdef):
        '''
        Add a view hook which runs a Storm query as root on a view lifecycle event.

        Args:
            hdef (dict): The hook definition containing name, type, storm, creator, and optionally iden and enabled.

        Returns:
            dict: The new hook definition.
        '''
        hdef = dict(hdef)
        hdef.setdefault('iden', s_common.guid())
        hdef.setdefault('enabled', True)

        hdef['created'] = s_common.now()
        hdef['updated'] = hdef['created']

        hdef = s_schemas.reqValidViewHook(hdef)

        iden = hdef['iden']
        if self.viewhooks.get(iden) is not None:
            raise s_exc.DupIden(mesg=f'Duplicate iden specified for view hook: {iden}', iden=iden)

        creator = hdef['creator']
        if self.auth.user(creator) is None:
            raise s_exc.NoSuchUser(mesg=f'No user found with iden: {creator}', user=creator)

        await self.getStormQuery(hdef['storm'])

        return await self._push('view:hook:add', hdef)

    @s_nexus.Pusher.onPush('view:hook:add')
    async def _addViewHook(self, hdef):
        # update the in-memory cache from the event args - see _addHttpExtApi
        iden = hdef.get('iden')
        self.viewhooks[iden] = hdef

        if not self.readonly:
            await self.slab.put(s_common.uhex(iden), s_msgpack.en(hdef), db=self.viewhookdb)

        return copy.deepcopy(hdef)

    async def delViewHook(self, iden):
        '''
        Delete a view hook.

        Args:
            iden (str): The iden of the hook.
        '''
        if self.viewhooks.get(iden) is None:
            raise s_exc.NoSuchIden(mesg=f'No view hook for {iden=}', iden=iden)

        return await self._push('view:hook:del', iden)

    @s_nexus.Pusher.onPush('view:hook:del')
    async def _delViewHook(self, iden):
        self.viewhooks.pop(iden, None)

        if not self.readonly:
            self.slab.pop(s_common.uhex(iden), db=self.viewhookdb)

    async def modViewHook(self, iden, opts):
        '''
        Modify the name, type, storm, or enabled fields of a view hook.

        Args:
            iden (str): The iden of the hook.
            opts (dict): The fields to set and their new values.

        Returns:
            dict: The updated hook definition.
        '''
        if not opts:
            raise s_exc.BadArg(mesg='No view hook fields specified.')

        for name in opts.keys():
            if name not in ('name', 'type', 'storm', 'enabled'):
                raise s_exc.BadArg(mesg=f'Cannot set {name=} on view hook', name=name)

        hdef = self.viewhooks.get(iden)
        if hdef is None:
            raise s_exc.NoSuchIden(mesg=f'No view hook for {iden=}', iden=iden)

        hdef = copy.deepcopy(hdef)
        hdef.update(opts)
        s_schemas.reqValidViewHook(hdef)

        storm = opts.get('storm')
        if storm is not None:
            await self.getStormQuery(storm)

        opts = dict(opts)
        opts['updated'] = s_common.now()

        return await self._push('view:hook:mod', iden, opts)

    @s_nexus.Pusher.onPush('view:hook:mod')
    async def _modViewHook(self, iden, opts):
        # read the current def from the in-memory cache - see _modHttpExtApi
        hdef = self.viewhooks.get(iden)
        if hdef is None:
            return None

        hdef = copy.deepcopy(hdef)
        hdef.update(opts)
        hdef = s_schemas.reqValidViewHook(hdef)

        self.viewhooks[iden] = hdef

        if not self.readonly:
            await self.slab.put(s_common.uhex(iden), s_msgpack.en(hdef), db=self.viewhookdb)

        return copy.deepcopy(hdef)

    async def getViewHook(self, iden):
        hdef = self.viewhooks.get(iden)
        if hdef is None:
            raise s_exc.NoSuchIden(mesg=f'No view hook for {iden=}', iden=iden)

        return copy.deepcopy(hdef)

    async def getViewHooks(self, type=None):
        hdefs = self.viewhooks.values()
        if type is not None:
            hdefs = [hdef for hdef in hdefs if hdef.get('type') == type]

        return copy.deepcopy(list(hdefs))

    def _getRunViewHooks(self, htype):
        if self.safemode:
            return []

        return [hdef for hdef in self.viewhooks.values() if hdef.get('type') == htype and hdef.get('enabled')]

    def _reqViewHookDepth(self, htype, **info):
        depth = ViewHookDepth.get()
        if depth >= s_const.VIEW_HOOK_MAX_DEPTH:
            mesg = f'View hooks exceeded the maximum nesting depth of {s_const.VIEW_HOOK_MAX_DEPTH}.'
            raise s_exc.RecursionLimitHit(mesg=mesg, limit=s_const.VIEW_HOOK_MAX_DEPTH, type=htype, **info)

        return depth

    def _reqCreatedHookDepth(self):
        '''
        Raise RecursionLimitHit if a new view's created hooks would exceed VIEW_HOOK_MAX_DEPTH.

        Called before a view is created so a view over the limit is never made.
        '''
        if self._getRunViewHooks('created'):
            self._reqViewHookDepth('created')

    async def _runViewHooks(self, htype, view, errok=False):
        '''
        Run the enabled view hooks of the given type in the view, ordered by creation time.

        Hooks run as the root user, in a new task, and do not run in safemode. Hooks run for
        lifecycle events caused by hook storm, and the tasks it starts, up to a nesting depth
        of VIEW_HOOK_MAX_DEPTH. Exceptions propagate to the caller unless errok is set, in which
        case they are logged and the remaining hooks run. If the hook task is cancelled while the
        caller is not, a SynErr is raised, or logged if errok is set, and the remaining hooks do not run.

        Args:
            htype (str): The hook type (created, merging, or deleted).
            view (View): The view the hook storm runs in.
            errok (bool): Log hook exceptions rather than raising them.

        Returns:
            bool: True if any hooks ran.

        Raises:
            s_exc.RecursionLimitHit: If running the hooks would exceed VIEW_HOOK_MAX_DEPTH.
            s_exc.SynErr: If the hook task is cancelled while the caller is not, and errok is not set.
        '''
        hdefs = self._getRunViewHooks(htype)
        if not hdefs:
            return False

        depth = self._reqViewHookDepth(htype, view=view.iden)

        hdefs.sort(key=lambda hdef: hdef.get('created'))

        # a new task keeps the python stack from growing with each nesting level
        task = s_coro.create_task(self._execViewHooks(htype, view, hdefs, depth + 1, errok))
        s_scope.clone(task)

        try:
            await task

        except asyncio.CancelledError:
            # a hook task killed on its own is a hook failure, not a cancel of the caller
            if asyncio.current_task().cancelling():
                raise

            mesg = f'A {htype} view hook in view {view.iden} was cancelled.'
            if not errok:
                raise s_exc.SynErr(mesg=mesg, type=htype, view=view.iden) from None

            logger.error(mesg, extra=self.getLogExtra(type=htype, view=view.iden))

        return True

    async def _execViewHooks(self, htype, view, hdefs, depth, errok):

        ViewHookDepth.set(depth)

        root = self.auth.rootuser.iden
        for hdef in hdefs:

            iden = hdef.get('iden')
            opts = {
                'user': root,
                'view': view.iden,
                'vars': {'auto': {'iden': iden, 'type': 'view:hook', 'opts': {'type': htype}}},
            }

            try:
                await self.callStorm(hdef.get('storm'), opts=opts)

            except Exception:
                if not errok:
                    raise

                logger.exception(f'Error running {htype} view hook {iden} in view {view.iden}',
                                 extra=self.getLogExtra(iden=iden, view=view.iden, creator=hdef.get('creator')))

    async def _runCreatedHooks(self, iden, pack):
        '''
        Run the created view hooks for a new view and return its view definition.

        Args:
            iden (str): The iden of the new view.
            pack (dict): The view definition of the new view.

        Returns:
            dict: The view definition repacked after the hooks, or the given one if no hooks ran or a hook
            deleted the view.
        '''
        if not await self._runViewHooks('created', self.reqView(iden), errok=True):
            return pack

        view = self.getView(iden)
        if view is None:
            return pack

        return await view.pack()

    async def getCellApi(self, link, user, path):

        if not path:
            return await self.cellapi.anit(self, link, user)

        if path[0] == 'layer':

            if len(path) == 1:
                # get the top layer for the default view
                layr = self.getLayer()
                return await self.layerapi.anit(self, link, user, layr)

            if len(path) == 2:
                layr = self.getLayer(path[1])
                if layr is None:
                    raise s_exc.NoSuchLayer(mesg=f'No such layer {path[1]}', iden=path[1])

                return await self.layerapi.anit(self, link, user, layr)

        if path[0] == 'view':

            view = None
            if len(path) == 1:
                view = self.getView(user=user)

            elif len(path) == 2:
                view = self.getView(path[1], user=user)

            if view is not None:
                return await self.viewapi.anit(self, link, user, view)

        raise s_exc.NoSuchPath(mesg=f'Invalid telepath path={path}', path=path)

    async def getModelDict(self):
        return self.model.getModelDict()

    async def getFormsByPrefix(self, prefix):
        return self.model.getFormsByPrefix(prefix)

    async def getModelDef(self):
        return self.model.getModelDef()

    async def getFormCounts(self):
        '''
        Return total form counts for all existing layers
        '''
        counts = collections.defaultdict(int)
        for layr in self.layers.values():
            layrcounts = await layr.getFormCounts()
            for name, valu in layrcounts.items():
                counts[name] += valu
        return dict(counts)

    def addRuntLift(self, formname, func):
        '''
        Register a runt lift helper for a given form.

        Args:
            formname (str): The form name to register the callback for.
            func: (function): A callback func(view) which yields packed nodes.

        Returns:
            None: None.
        '''
        self._runtLiftFuncs[formname] = func

    def getRuntLift(self, formname):
        return self._runtLiftFuncs.get(formname)

    def addRuntPropSet(self, full, func):
        '''
        Register a prop set helper for a runt form
        '''
        self._runtPropSetFuncs[full] = func

    async def runRuntPropSet(self, node, prop, valu):
        func = self._runtPropSetFuncs.get(prop.full)
        if func is None:
            mesg = f'Property {prop.full} may not be set on a runtime node.'
            raise s_exc.IsRuntForm(mesg=mesg)
        return await s_coro.ornot(func, node, prop, valu)

    def addRuntPropDel(self, full, func):
        '''
        Register a prop set helper for a runt form
        '''
        self._runtPropDelFuncs[full] = func

    async def runRuntPropDel(self, node, prop):
        func = self._runtPropDelFuncs.get(prop.full)
        if func is None:
            mesg = f'Property {prop.full} may not be deleted from a runtime node.'
            raise s_exc.IsRuntForm(mesg=mesg)
        return await s_coro.ornot(func, node, prop)

    async def _checkLayerModels(self):
        async with self.enterMigrationMode():
            mrev = s_modelrev.ModelRev(self)
            await mrev.revCoreLayers()

    async def _loadView(self, vdef):

        view = await self.viewctor(self, vdef)

        self.views[view.iden] = view
        self.dynitems[view.iden] = view

        async def fini():
            self.views.pop(view.iden, None)
            self.dynitems.pop(view.iden, None)

        view.onfini(fini)

        return view

    def _calcViewsByLayer(self):
        # keep track of views by layer
        self.viewsbylayer.clear()
        for view in self.views.values():
            for layr in view.layers:
                self.viewsbylayer[layr.iden].append(view)

    async def _initCoreViews(self):

        defiden = self.cellinfo.get('defaultview')

        self.viewdefs = self.cortexdata.getSubKeyVal('view:info:')

        for iden, vdef in self.viewdefs.items():
            view = await self._loadView(vdef)
            if iden == defiden:
                self.view = view

        for view in self.views.values():
            view.init2()

        # if we have no views, we are initializing.  Add a default main view and layer.
        if not self.views:
            assert self.inaugural, 'Cortex initialization failed: there are no views.'
            ldef = {'name': 'default'}
            ldef = await self.addLayer(ldef=ldef, nexs=False)
            layriden = ldef.get('iden')

            vdef = {
                'name': 'default',
                'layers': (layriden,),
            }
            vdef = await self.addView(vdef, nexs=False)
            iden = vdef.get('iden')

            # the default view is readable by everyone
            role = await self.auth.getRoleByName('all')
            await role.addRule((True, ('view', 'read')), gateiden=iden, nexs=False)

            self.cellinfo.set('defaultview', iden)
            self.view = self.getView(iden)

        self._calcViewsByLayer()

    async def addView(self, vdef, nexs=True):

        vdef['iden'] = s_common.guid()
        vdef['created'] = s_common.now()

        vdef.setdefault('parent', None)
        vdef.setdefault('creator', self.auth.rootuser.iden)

        s_schemas.reqValidView(vdef)

        if not nexs:
            return await self._addView(vdef)

        self._reqCreatedHookDepth()

        pack = await self._push('view:add', vdef)
        return await self._runCreatedHooks(vdef['iden'], pack)

    @s_nexus.Pusher.onPush('view:add')
    async def _addView(self, vdef):

        s_schemas.reqValidView(vdef)

        iden = vdef['iden']
        if iden in self.views:
            return

        for lyriden in vdef['layers']:
            if lyriden not in self.layers:
                raise s_exc.NoSuchLayer(mesg=f'No such layer {lyriden}', iden=lyriden)

        creator = vdef.get('creator', self.auth.rootuser.iden)
        user = await self.auth.reqUser(creator)

        # On a readonly cortex the auth gate + rules and the persisted view def
        # are shared read-through (the leader already committed them), so skip the
        # durable/auth writes here and just build the in-memory View below.
        if not self.readonly:
            await self.auth.addAuthGate(iden, 'view')
            await user.setAdmin(True, gateiden=iden, logged=False)
            self.viewdefs.set(iden, vdef)

        view = await self._loadView(vdef)
        view.init2()

        self._calcViewsByLayer()
        pack = await view.pack()
        await self.feedBeholder('view:add', pack, gates=[iden])
        return pack

    async def delView(self, iden, hooks=True):
        view = self.views.get(iden)
        if view is None:
            raise s_exc.NoSuchView(mesg=f'No such view {iden=}', iden=iden)

        if iden == self.view.iden:
            raise s_exc.SynErr(mesg='Cannot delete the main view')

        if view.info.get('protected'):
            mesg = f'Cannot delete view ({iden}) that has protected set.'
            raise s_exc.CantDelView(mesg=mesg)

        if hooks:
            await self._runViewHooks('deleted', view)

        return await self._push('view:del', iden)

    @s_nexus.Pusher.onPush('view:del')
    async def _delView(self, iden):
        '''
        Delete a cortex view by iden.

        Any child views are re-parented to the deleted view's parent (or
        detached if the deleted view had no parent) and the deleted view's
        top layer is removed from their layer stacks so the layer can be
        deleted independently afterwards.

        Note:
            This does not delete any of the view's layers
        '''
        view = self.views.get(iden, None)
        if view is None:
            return

        if iden == self.view.iden:
            raise s_exc.SynErr(mesg='Cannot delete the main view')

        newparent = view.parent
        wlyriden = view.wlyr.iden
        for cview in list(view._children):

            cview.layers = [lyr for lyr in cview.layers if lyr.iden != wlyriden]
            layridens = [lyr.iden for lyr in cview.layers]
            cview.info['layers'] = layridens
            await self.feedBeholder('view:setlayers',
                                    {'iden': cview.iden, 'layers': layridens},
                                    gates=[cview.iden, layridens[0]])

            cview.parent = newparent
            if newparent is None:
                cview.info['parent'] = None
            else:
                cview.info['parent'] = newparent.iden
                newparent._children.append(cview)
            if not self.readonly:
                self.viewdefs.set(cview.iden, cview.info)

            valu = newparent.iden if newparent is not None else None
            mesg = {'iden': cview.iden, 'name': 'parent', 'valu': valu}
            await self.feedBeholder('view:set', mesg, gates=[cview.iden, layridens[0]])

        view._children.clear()
        if view.parent is not None:
            view.parent._children.remove(view)

        if not self.readonly:
            self.viewdefs.pop(iden)
        await view.delete()

        self._calcViewsByLayer()
        await self.feedBeholder('view:del', {'iden': iden}, gates=[iden])
        # auth gate teardown is a durable auth write; a readonly cortex shares the
        # gate read-through and the leader already removed it.
        if not self.readonly:
            await self.auth.delAuthGate(iden)

    async def delLayer(self, iden):
        layr = self.layers.get(iden, None)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {iden}', iden=iden)

        return await self._push('layer:del', iden)

    @s_nexus.Pusher.onPush('layer:del', passitem=True)
    async def _delLayer(self, iden, nexsitem):
        layr = self.layers.get(iden, None)
        if layr is None:
            return

        for view in self.views.values():
            if layr in view.layers:
                raise s_exc.LayerInUse(iden=iden)

        del self.layers[iden]

        for pdef in layr.layrinfo.get('pushs', {}).values():
            await self.delActiveCoro(pdef.get('iden'))

        for pdef in layr.layrinfo.get('pulls', {}).values():
            await self.delActiveCoro(pdef.get('iden'))

        await self.fire('core:layr:del', iden=layr.iden, offs=nexsitem[0])
        await self.feedBeholder('layer:del', {'iden': iden}, gates=[iden])
        # auth gate teardown and layerdefs removal are durable writes; a readonly
        # cortex shares the gate/def read-through and the leader already removed
        # them.
        if not self.readonly:
            await self.auth.delAuthGate(iden)
        self.dynitems.pop(iden)

        if not self.readonly:
            self.layerdefs.pop(iden)

        await layr.delete()

        layr.deloffs = nexsitem[0]

    async def setViewLayers(self, layers, iden=None):
        '''
        Args:
            layers ([str]): A top-down list of of layer guids
            iden (str): The view iden (defaults to default view).
        '''
        view = self.getView(iden)
        if view is None:
            raise s_exc.NoSuchView(mesg=f'No such view {iden=}', iden=iden)

        await view.setLayers(layers)
        self._calcViewsByLayer()

    def userCanReadLayer(self, user, layriden):
        '''
        Return True if the user may read the layer.

        A layer is readable if the user can read any View it is a member of.
        There is no standalone layer read permission: a user who can read a
        View can switch to it and lift from all of its layers anyway.
        '''
        # admins (global, or admin of the layer's own auth gate -- e.g. its
        # creator) may always read it, including layers not yet in any view.
        if user.isAdmin(gateiden=layriden):
            return True

        for view in self.viewsbylayer.get(layriden, ()):
            if user.allowed(('view', 'read'), gateiden=view.iden):
                return True

        return False

    def reqUserCanReadLayer(self, user, layriden):
        if self.userCanReadLayer(user, layriden):
            return

        mesg = f'User ({user.name}) can not read layer.'
        raise s_exc.AuthDeny(mesg=mesg, user=user.iden, username=user.name)

    def getLayer(self, iden=None):
        '''
        Get a Layer object.

        Args:
            iden (str): The layer iden to retrieve.

        Returns:
            Layer: A Layer object.
        '''
        if iden is None:
            return self.view.wlyr

        return self.layers.get(iden)

    def reqLayer(self, iden=None):
        layr = self.getLayer(iden=iden)
        if layr is None:
            mesg = f'No layer found with iden: {iden}'
            raise s_exc.NoSuchLayer(mesg=mesg, iden=iden)
        return layr

    def listLayers(self):
        return self.layers.values()

    async def getLayerDef(self, iden=None):
        layr = self.getLayer(iden)
        if layr is not None:
            return await layr.pack()

    async def getLayerDefs(self):
        return [await lyr.pack() for lyr in list(self.layers.values())]

    def getView(self, iden=None, user=None):
        '''
        Get a View object.

        Args:
            iden (str): The View iden to retrieve.

        Returns:
            View: A View object.
        '''
        if iden is None:
            if user is not None:
                iden = user.profile.get('cortex:view')

            if iden is None:
                iden = self.view.iden

        view = self.views.get(iden)
        if view is None:
            return None

        if user is not None:
            user.confirm(('view', 'read'), gateiden=iden)

        return view

    def reqView(self, iden, mesg=None):
        view = self.getView(iden)
        if view is None: # pragma: no cover
            if mesg is None:
                mesg = f'No view with iden: {iden}'
            raise s_exc.NoSuchView(mesg=mesg, iden=iden)
        return view

    def listViews(self):
        return list(self.views.values())

    async def getViewDef(self, iden, user=None):
        view = self.getView(iden=iden, user=user)
        if view is not None:
            return await view.pack()

    async def getViewDefs(self, deporder=False):

        views = list(self.views.values())
        if not deporder:
            return [await v.pack() for v in views]

        def depth(view):
            x = 0
            llen = len(view.layers)
            while view:
                x += 1
                view = view.parent
            return (x, llen)
        views.sort(key=lambda x: depth(x))

        return [await v.pack() for v in views]

    async def addLayer(self, ldef=None, nexs=True):
        '''
        Add a Layer to the cortex.

        Args:
            ldef (Optional[Dict]):  layer configuration
            nexs (bool):            whether to record a nexus transaction (internal use only)
        '''
        ldef = ldef or {}

        ldef['iden'] = s_common.guid()
        ldef['created'] = s_common.now()

        ldef.setdefault('creator', self.auth.rootuser.iden)
        ldef.setdefault('readonly', False)

        s_layer.reqValidLdef(ldef)

        if nexs:
            return await self._push('layer:add', ldef)
        else:
            return await self._addLayer(ldef, (None, None))

    async def _twinLayer(self, oldlayr):

        newldef = s_msgpack.deepcopy(oldlayr.layrinfo)

        newldef.pop('iden', None)

        newldef = await self.addLayer(newldef)
        newlayr = self.reqLayer(newldef.get('iden'))

        oldinfo = self.auth.reqAuthGate(oldlayr.iden).pack()

        for userinfo in oldinfo.get('users', ()):

            user = self.auth.user(userinfo.get('iden'))
            if user is None: # pragma: no cover
                continue

            if userinfo.get('admin'):
                await user.setAdmin(True, gateiden=newlayr.iden)

            for rule in userinfo.get('rules', ()):
                await user.addRule(rule, gateiden=newlayr.iden)

        for roleinfo in oldinfo.get('roles', ()):

            role = self.auth.role(roleinfo.get('iden'))
            if role is None: # pragma: no cover
                continue

            for rule in roleinfo.get('rules', ()):
                await role.addRule(rule, gateiden=newlayr.iden)

        return newlayr

    @s_nexus.Pusher.onPushAuto('layer:swap')
    async def swapLayer(self, oldiden, newiden):
        '''
        Atomically swap out a layer from all views that contain it.
        '''
        self.reqLayer(oldiden)
        self.reqLayer(newiden)

        for view in list(self.views.values()):
            await asyncio.sleep(0)

            oldlayers = view.info.get('layers')
            if oldiden not in oldlayers:
                continue

            newlayers = list(oldlayers)
            newlayers[oldlayers.index(oldiden)] = newiden

            await view._setLayerIdens(newlayers)
            view.clearCache()

    @s_nexus.Pusher.onPush('layer:add', passitem=True)
    async def _addLayer(self, ldef, nexsitem):

        s_layer.reqValidLdef(ldef)

        iden = ldef.get('iden')
        if iden in self.layers:
            return

        layr = self.layers.get(iden)
        if layr is not None:
            return await layr.pack()
        creator = ldef.get('creator')

        user = await self.auth.reqUser(creator)

        # on a readonly cortex the layer def + auth gate/admin are shared read-
        # through (the leader already committed them); _initLayr still builds the
        # in-memory Layer and skips the gate write.
        if not self.readonly:
            self.layerdefs.set(iden, ldef)

        layr = await self._initLayr(ldef, nexsoffs=nexsitem[0])
        if not self.readonly:
            await user.setAdmin(True, gateiden=iden, logged=False)

        # forward wind the new layer to the current model version
        await layr._setModelVers(s_modelrev.maxvers)

        pack = await layr.pack()
        await self.feedBeholder('layer:add', pack, gates=[iden])
        return pack

    def _checkMaxNodes(self, delta=1):

        if self.maxnodes is None:
            return

        remain = self.maxnodes - self.nodecount
        if remain < delta:
            mesg = f'Cortex is at node:count limit: {self.maxnodes}'
            raise s_exc.HitLimit(mesg=mesg)

    async def _initLayr(self, layrinfo, nexsoffs=None):
        '''
        Instantiate a Layer() instance via the provided layer info dict.
        '''
        layr = await self._ctorLayr(layrinfo)
        layr.addoffs = nexsoffs

        self.layers[layr.iden] = layr
        self.dynitems[layr.iden] = layr

        if self.maxnodes:
            counts = await layr.getFormCounts()
            self.nodecount += sum(counts.values())

            def onadd():
                self.nodecount += 1

            def ondel():
                self.nodecount -= 1
            layr.nodeAddHook = onadd
            layr.nodeDelHook = ondel

        # creating the gate is a durable auth write which belongs to the leader; a
        # readonly cortex shares the committed gate read-through, which is what
        # every other gate call site here guards for (see _addView / _delLayer).
        if not self.readonly:
            await self.auth.addAuthGate(layr.iden, 'layer')

        for pdef in layrinfo.get('pushs', {}).values():
            if pdef.get('enabled', True):
                await self.runLayrPush(layr, pdef)

        for pdef in layrinfo.get('pulls', {}).values():
            if pdef.get('enabled', True):
                await self.runLayrPull(layr, pdef)

        await self.fire('core:layr:add', iden=layr.iden, offs=layr.addoffs)

        return layr

    async def _ctorLayr(self, layrinfo):
        '''
        Actually construct the Layer instance for the given layrinfo.
        '''
        return await s_layer.Layer.anit(self, layrinfo)

    async def _initCoreLayers(self):
        self.layerdefs = self.cortexdata.getSubKeyVal('layer:info:')
        for ldef in self.layerdefs.values():
            await self._initLayr(ldef)

    async def setLayrSyncOffs(self, iden, offs):
        await self._push('layer:sync:offs:set', iden, offs)

    @s_nexus.Pusher.onPush('layer:sync:offs:set', reader=False)
    async def _setLayrSyncOffs(self, iden, offs):
        if offs is not None:
            # the slab flushes this into the txn for the commit which ends this nexus
            # transaction, so the offset is durable with the edits it describes.
            self.layeroffs.set(iden, offs)
        else:
            self.layeroffs.delete(iden)

    @s_nexus.Pusher.onPushAuto('layer:push:add', reader=False)
    async def addLayrPush(self, layriden, pdef):

        s_schemas.reqValidPush(pdef)

        iden = pdef.get('iden')

        layr = self.layers.get(layriden)
        if layr is None:
            return

        pushs = layr.layrinfo.get('pushs')
        if pushs is None:
            pushs = {}

        # handle last-message replay
        if pushs.get(iden) is not None:
            return

        pushs[iden] = pdef

        layr.layrinfo['pushs'] = pushs
        self.layerdefs.set(layr.iden, layr.layrinfo)

        if pdef.get('enabled', True):
            await self.runLayrPush(layr, pdef)

    @s_nexus.Pusher.onPushAuto('layer:push:del', reader=False)
    async def delLayrPush(self, layriden, pushiden):

        layr = self.layers.get(layriden)
        if layr is None:
            return

        pushs = layr.layrinfo.get('pushs')
        if pushs is None:
            return

        pdef = pushs.pop(pushiden, None)
        await self._setLayrSyncOffs(pushiden, None)
        if pdef is None:
            return

        layr.layrinfo['pushs'] = pushs
        self.layerdefs.set(layr.iden, layr.layrinfo)

        await self.delActiveCoro(pushiden)

    @s_nexus.Pusher.onPushAuto('layer:pull:add', reader=False)
    async def addLayrPull(self, layriden, pdef):

        s_schemas.reqValidPull(pdef)

        iden = pdef.get('iden')

        layr = self.layers.get(layriden)
        if layr is None:
            return

        pulls = layr.layrinfo.get('pulls')
        if pulls is None:
            pulls = {}

        # handle last-message replay
        if pulls.get(iden) is not None:
            return

        pulls[iden] = pdef

        layr.layrinfo['pulls'] = pulls
        self.layerdefs.set(layr.iden, layr.layrinfo)

        if pdef.get('enabled', True):
            await self.runLayrPull(layr, pdef)

    @s_nexus.Pusher.onPushAuto('layer:pull:del', reader=False)
    async def delLayrPull(self, layriden, pulliden):

        layr = self.layers.get(layriden)
        if layr is None:
            return

        pulls = layr.layrinfo.get('pulls')
        if pulls is None:
            return

        pdef = pulls.pop(pulliden, None)
        await self._setLayrSyncOffs(pulliden, None)
        if pdef is None:
            return

        layr.layrinfo['pulls'] = pulls
        self.layerdefs.set(layr.iden, layr.layrinfo)

        await self.delActiveCoro(pulliden)

    async def modLayrPush(self, layriden, iden, info):
        '''
        Modify the enabled field of a layer push configuration.
        '''
        info = self._reqLayrPushPullInfo(layriden, 'pushs', iden, info)
        return await self._push('layer:push:mod', layriden, iden, info)

    @s_nexus.Pusher.onPush('layer:push:mod', reader=False)
    async def _modLayrPush(self, layriden, iden, info):
        await self._modLayrPushPull(layriden, 'pushs', iden, info, self.runLayrPush)

    async def modLayrPull(self, layriden, iden, info):
        '''
        Modify the enabled field of a layer pull configuration.
        '''
        info = self._reqLayrPushPullInfo(layriden, 'pulls', iden, info)
        return await self._push('layer:pull:mod', layriden, iden, info)

    @s_nexus.Pusher.onPush('layer:pull:mod', reader=False)
    async def _modLayrPull(self, layriden, iden, info):
        await self._modLayrPushPull(layriden, 'pulls', iden, info, self.runLayrPull)

    def _reqLayrPushPullInfo(self, layriden, name, iden, info):

        layr = self.layers.get(layriden)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {layriden}', iden=layriden)

        pdefs = layr.layrinfo.get(name)
        if pdefs is None or pdefs.get(iden) is None:
            raise s_exc.NoSuchIden(mesg=f'No layer {name} config for {iden=}', iden=iden)

        return s_schemas.reqValidPushPullMod(info)

    async def _modLayrPushPull(self, layriden, name, iden, info, runfunc):

        layr = self.layers.get(layriden)
        if layr is None:
            return

        pdefs = layr.layrinfo.get(name)
        if pdefs is None:
            return

        pdef = pdefs.get(iden)
        if pdef is None:
            return

        enabled = info['enabled']
        if pdef.get('enabled', True) == enabled:
            return

        pdef['enabled'] = enabled
        self.layerdefs.set(layr.iden, layr.layrinfo)

        if enabled:
            await runfunc(layr, pdef)
        else:
            await self.delActiveCoro(iden)

    async def syncLayerNodeEdits(self, layr, offs, wait=True, compat=False, withmeta=False):

        layriden = layr.iden

        async def getNexusEdits(strt):
            async for nexsoffs, item in self.getNexusChanges(strt, wait=False):
                if item[0] != layriden or item[1] != 'edits':
                    continue

                edits = item[2][0]
                if compat:
                    edits = await layr.localToRemoteEdits(edits)

                if withmeta:
                    yield (nexsoffs, edits, item[2][1])
                else:
                    yield (nexsoffs, edits, None)

        # track the highest offset actually delivered (offs - 1 if none yet) so the
        # window dedup below can skip exactly what we've already yielded.
        lastoffs = offs - 1
        async for item in getNexusEdits(offs):
            lastoffs = item[0]
            yield item

        if not wait:
            return

        async with layr.getNodeEditWindow() as wind:

            # After grabbing the realtime window, replay any nexus edits that
            # landed between the catch-up above and the window opening.
            sync = True

            async for item in getNexusEdits(lastoffs + 1):
                lastoffs = item[0]
                yield item

            async for editoffs, edits, meta in wind:
                if sync:
                    # Skip only offsets already delivered above. An edit at exactly
                    # lastoffs + 1 can reach this window before its nexus entry is
                    # visible to the catch-up's getNexusChanges; comparing against
                    # lastoffs + 1 here would drop it from this sync stream. Compare
                    # against lastoffs so it is kept.
                    if editoffs <= lastoffs:
                        continue
                    sync = False

                if compat:
                    edits = await layr.localToRemoteEdits(edits)

                if withmeta:
                    yield (editoffs, edits, meta)
                else:
                    yield (editoffs, edits, None)

    async def getLayerNodeEditGenr(self, layr):

        async def genr(offs, compat):
            async for item in self.syncLayerNodeEdits(layr, offs, compat=compat):
                yield item
                await asyncio.sleep(0)

        return genr

    async def runLayrPush(self, layr, pdef):
        url = pdef.get('url')
        iden = pdef.get('iden')
        # push() will refire as needed

        async def push():
            taskname = f'layer push: {layr.iden} {iden}'
            async with await self.boss.promote(taskname, self.auth.rootuser, background=True):
                async with await s_telepath.openurl(url, reqvalidcert=self.reqValidCert) as proxy:
                    celliden = await proxy.getCellIden()
                    src = await self.getLayerNodeEditGenr(layr)
                    await self._pushBulkEdits(src, proxy, pdef, compat=(celliden != self.iden))

        self.addActiveCoro(push, iden=iden)

    async def runLayrPull(self, layr, pdef):
        url = pdef.get('url')
        iden = pdef.get('iden')
        # pull() will refire as needed

        async def pull():
            taskname = f'layer pull: {layr.iden} {iden}'
            async with await self.boss.promote(taskname, self.auth.rootuser, background=True):
                async with await s_telepath.openurl(url, reqvalidcert=self.reqValidCert) as proxy:
                    celliden = await proxy.getCellIden()
                    src = proxy.syncNodeEdits
                    await self._pushBulkEdits(src, layr, pdef, compat=(celliden != self.iden))

        self.addActiveCoro(pull, iden=iden)

    async def _pushBulkEdits(self, src, dst, pdef, compat):

        iden = pdef.get('iden')
        user = pdef.get('user')

        csize = pdef.get('chunk:size')
        qsize = pdef.get('queue:size')
        soffs = max(pdef.get('offs', 0), 0)

        async with await s_base.Base.anit() as base:
            queue = s_queue.Queue(maxsize=qsize)

            async def fill():

                try:
                    if (filloffs := self.layeroffs.get(iden, defv=None)) is not None:
                        filloffs += 1
                    else:
                        filloffs = soffs

                    async for item in src(filloffs, compat=compat):
                        await queue.put(item)
                        await asyncio.sleep(0)

                    await queue.close()

                except asyncio.CancelledError:  # pragma: no cover
                    raise

                except Exception as e:
                    logger.exception(f'pushBulkEdits fill() error: {e}')
                    await queue.close()

            base.schedCoro(fill())

            async for chunk in queue.slices():

                meta = {'time': s_common.now(), 'user': user}

                alledits = []
                for offs, edits, _ in chunk:
                    # prevent push->push->push nodeedits growth
                    alledits.extend(edits)
                    if len(alledits) > csize:
                        await dst.saveNodeEdits(alledits, meta, compat=compat)
                        await self.setLayrSyncOffs(iden, offs)
                        alledits.clear()

                if alledits:
                    await dst.saveNodeEdits(alledits, meta, compat=compat)
                    await self.setLayrSyncOffs(iden, offs)

    async def saveLayerNodeEdits(self, layriden, edits, meta, waitiden=None, retnoffs=False):
        layr = self.reqLayer(layriden)
        return await layr.saveNodeEdits(edits, meta, waitiden=waitiden, retnoffs=retnoffs)

    async def cloneLayer(self, iden, ldef=None):
        '''
        Make a copy of a Layer in the cortex.

        Args:
            iden (str): Layer iden to clone
            ldef (Optional[Dict]): Layer configuration overrides

        Note:
            This should only be called with a reasonably static Cortex
            due to possible races.

            Push and pull configurations are not copied to the new layer.
        '''
        layr = self.layers.get(iden, None)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {iden}', iden=iden)

        ldef = ldef or {}
        ldef['iden'] = s_common.guid()
        ldef.setdefault('creator', self.auth.rootuser.iden)

        # feeds are keyed by config iden; set here so the nexus event carries it
        ldef['pushs'] = {}
        ldef['pulls'] = {}

        return await self._push('layer:clone', iden, ldef)

    @s_nexus.Pusher.onPush('layer:clone', passitem=True)
    async def _cloneLayer(self, iden, ldef, nexsitem):

        layr = self.layers.get(iden)
        if layr is None:
            return

        newiden = ldef.get('iden')
        if newiden in self.layers:
            return

        newpath = s_common.gendir(self.dirn, 'layers', newiden)
        # cloning the layer files, persisting the def, and the admin grant are
        # leader-only durable writes; a readonly cortex shares the leader's cloned
        # files and just builds the in-memory Layer via _initLayr below.
        if not self.readonly:
            await layr.clone(newpath)

        copyinfo = self.layerdefs.get(iden)

        for name, valu in copyinfo.items():
            ldef.setdefault(name, valu)

        if not self.readonly:
            self.layerdefs.set(newiden, ldef)

        copylayr = await self._initLayr(ldef, nexsoffs=nexsitem[0])

        creator = copyinfo.get('creator')
        user = await self.auth.reqUser(creator)
        if not self.readonly:
            await user.setAdmin(True, gateiden=newiden, logged=False)

        return ldef

    def addStormCmd(self, ctor):
        '''
        Add a synapse.lib.storm.Cmd class to the cortex.
        '''
        if not s_grammar.isCmdName(ctor.name):
            raise s_exc.BadCmdName(name=ctor.name)

        self.stormcmds[ctor.name] = ctor
        self._stormdocs = None

    async def addStormDmon(self, ddef):
        '''
        Add a storm dmon task.
        '''
        if ddef.get('iden') is None:
            ddef['iden'] = s_common.guid()

        if await self.getStormDmon(ddef['iden']) is not None:
            mesg = f'Duplicate iden specified for dmon: {ddef["iden"]}'
            raise s_exc.DupIden(mesg=mesg)

        s_schemas.reqValidDdef(ddef)

        return await self._push('storm:dmon:add', ddef)

    @s_nexus.Pusher.onPushAuto('storm:dmon:bump', reader=False)
    async def bumpStormDmon(self, iden):
        ddef = self.stormdmondefs.get(iden)
        if ddef is None or not ddef.get('enabled', True):
            return False

        if self.isactive:
            dmon = self.stormdmons.getDmon(iden)
            if dmon is not None:
                await dmon.bump()

        return True

    async def _bumpUserDmons(self, iden):
        '''
        Bump all the Dmons for a given user.
        Args:
            iden (str): User iden.
        '''
        for dmoniden, ddef in list(self.stormdmondefs.items()):
            if ddef.get('user') == iden:
                await self.bumpStormDmon(dmoniden)

    @s_nexus.Pusher.onPushAuto('storm:dmon:enable', reader=False)
    async def enableStormDmon(self, iden):
        dmon = self.stormdmons.getDmon(iden)
        if dmon is None:
            return False

        if dmon.enabled:
            return False

        dmon.enabled = True
        dmon.ddef['enabled'] = True

        self.stormdmondefs.set(iden, dmon.ddef)

        if self.isactive:
            await dmon.run()

        return True

    @s_nexus.Pusher.onPushAuto('storm:dmon:disable', reader=False)
    async def disableStormDmon(self, iden):

        dmon = self.stormdmons.getDmon(iden)
        if dmon is None:
            return False

        if not dmon.enabled:
            return False

        dmon.enabled = False
        dmon.ddef['enabled'] = False

        self.stormdmondefs.set(iden, dmon.ddef)

        if self.isactive:
            await dmon.stop()

        return True

    @s_nexus.Pusher.onPush('storm:dmon:add', reader=False)
    async def _onAddStormDmon(self, ddef):
        iden = ddef['iden']

        dmon = self.stormdmons.getDmon(iden)
        if dmon is not None:
            return dmon.pack()

        if ddef.get('user') is None:
            user = await self.auth.getUserByName('root')
            ddef['user'] = user.iden

        dmon = await self.runStormDmon(iden, ddef)

        self.stormdmondefs.set(iden, ddef)
        await self.fire('storm:dmon:add', iden=iden)
        return dmon.pack()

    async def delStormDmon(self, iden):
        '''
        Stop and remove a storm dmon.
        '''
        ddef = self.stormdmondefs.get(iden)
        if ddef is None:
            mesg = f'No storm daemon exists with iden {iden}.'
            raise s_exc.NoSuchIden(mesg=mesg)

        return await self._push('storm:dmon:del', iden)

    @s_nexus.Pusher.onPush('storm:dmon:del', reader=False)
    async def _delStormDmon(self, iden):
        ddef = self.stormdmondefs.pop(iden)
        if ddef is None:  # pragma: no cover
            return
        await self.stormdmons.popDmon(iden)
        await self.fire('storm:dmon:del', iden=iden)

    def getStormCmd(self, name):
        return self.stormcmds.get(name)

    async def runStormDmon(self, iden, ddef):

        # validate ddef before firing task
        s_schemas.reqValidDdef(ddef)

        dmon = self.stormdmons.getDmon(iden)
        if dmon is not None:
            return dmon

        await self.auth.reqUser(ddef['user'])

        # raises if parser failure
        await self.getStormQuery(ddef.get('storm'))

        dmon = await self.stormdmons.addDmon(iden, ddef)

        return dmon

    @s_cell.from_leader
    async def getStormDmon(self, iden):
        return self.stormdmons.getDmonDef(iden)

    @s_cell.from_leader
    async def getStormDmons(self):
        return self.stormdmons.getDmonDefs()

    @s_cell.from_leader
    async def getStormDmonLog(self, iden):
        return self.stormdmons.getDmonRunlog(iden)

    @s_cell.from_leader
    async def addStormInput(self, iden, user, type, timeout=s_const.STORM_INPUT_TIMEOUT):
        '''
        Register a pending Storm input request on the leader.

        The leader removes the request once its timeout elapses, waking any waiter with a TimeOut.

        Args:
            iden (str): The iden of the input request.
            user (str): The iden of the requesting user.
            type (str): The input type, which selects the reply schema.
            timeout (int): The number of seconds before the request expires, up to one day.
        '''
        if s_schemas.stormInputReplyValidators.get(type) is None:
            types = ', '.join(sorted(s_schemas.stormInputReplyValidators))
            mesg = f'Unsupported Storm input type: {type}. Supported types: {types}'
            raise s_exc.BadArg(mesg=mesg, type=type)

        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            mesg = f'Storm input request timeout must be a positive number of seconds, not {timeout!r}.'
            raise s_exc.BadArg(mesg=mesg, timeout=timeout)

        if timeout > s_const.STORM_INPUT_TIMEOUT_MAX:
            maxval = s_const.STORM_INPUT_TIMEOUT_MAX
            mesg = f'Storm input request timeout may not exceed {maxval} seconds, not {timeout!r}.'
            raise s_exc.BadArg(mesg=mesg, timeout=timeout)

        if self.storminputs.get(iden) is not None:
            mesg = f'A Storm input request with iden {iden} already exists.'
            raise s_exc.BadArg(mesg=mesg, iden=iden)

        expire = self.loop.call_later(timeout, self._expireStormInput, iden)
        self.storminputs[iden] = {'user': user, 'type': type, 'event': asyncio.Event(), 'reply': None,
                                  'fail': None, 'expire': expire}

    def _failStormInputs(self, mesg):
        for item in self.storminputs.values():
            item['expire'].cancel()
            item['fail'] = mesg
            item['event'].set()

        self.storminputs.clear()

    def _popStormInput(self, iden):
        item = self.storminputs.pop(iden, None)
        if item is not None:
            item['expire'].cancel()

        return item

    def _expireStormInput(self, iden):
        item = self._popStormInput(iden)
        if item is None:
            return False

        item['event'].set()
        return True

    @s_cell.from_leader
    async def delStormInput(self, iden):
        '''
        Remove a pending Storm input request from the leader.

        Any waiter raises a TimeOut. Returns True if the request was removed, or False if no
        request with the iden exists.
        '''
        return self._expireStormInput(iden)

    @s_cell.from_leader
    async def waitStormInput(self, iden):
        '''
        Wait for the reply to a registered Storm input request and return it.

        Raises a TimeOut if the request expires before a reply arrives, or a BadState if the
        Cortex stops being the leader before a reply arrives. The request is removed once the wait completes, times
        out, or is cancelled.
        '''
        info = self.storminputs.get(iden)
        if info is None:
            mesg = f'No Storm input request with iden {iden}.'
            raise s_exc.NoSuchIden(mesg=mesg, iden=iden)

        try:
            await info['event'].wait()

            # an accepted reply wins over any later failure or expiry
            if info['reply'] is not None:
                return info['reply']

            if info['fail'] is not None:
                mesg = f'Storm input request {iden} failed: {info["fail"]}'
                raise s_exc.BadState(mesg=mesg, iden=iden)

            mesg = f'Timed out waiting for Storm input request {iden}.'
            raise s_exc.TimeOut(mesg=mesg, iden=iden)

        finally:
            self._popStormInput(iden)

    @s_cell.from_leader
    async def sendStormInput(self, iden, user, info):
        '''
        Send a reply to a pending Storm input request.

        Only the requesting user or an admin may reply, and a request accepts only one reply.
        '''
        item = self.storminputs.get(iden)
        if item is None:
            mesg = f'No Storm input request with iden {iden}.'
            raise s_exc.NoSuchIden(mesg=mesg, iden=iden)

        if user != item['user']:
            useritem = await self.auth.reqUser(user)
            if not useritem.isAdmin():
                mesg = 'Only the requesting user or an admin may reply to a Storm input request.'
                raise s_exc.AuthDeny(mesg=mesg, user=user, username=useritem.name)

        # checked after the user lookup await, which may race a reply, expiry, or removal
        if item['event'].is_set() or self.storminputs.get(iden) is not item:
            mesg = f'Storm input request {iden} has already been replied to or removed.'
            raise s_exc.BadState(mesg=mesg, iden=iden)

        s_schemas.stormInputReplyValidators[item['type']](info)

        item['reply'] = info
        item['event'].set()

    def addStormLib(self, path, ctor):

        self.stormlibs.append((path, ctor))

        # Skip libbase which is registered as a default ctor in the storm Runtime
        if not path:
            return

        root = self.libroot
        # (name, {kids}, {funcs})

        for name in path:
            step = root[1].get(name)
            if step is None:
                step = (name, {}, {})
                root[1][name] = step
            root = step

        root[2]['ctor'] = ctor

    def getStormLib(self, path):
        root = self.libroot
        for name in path:
            step = root[1].get(name)
            if step is None:
                return None
            root = step
        return root

    def getStormCmds(self):
        return list(self.stormcmds.items())

    async def setUserLocked(self, iden, locked):
        retn = await s_cell.Cell.setUserLocked(self, iden, locked)
        await self._bumpUserDmons(iden)
        return retn

    def _initStormOpts(self, opts):
        if opts is None:
            opts = {}

        s_schemas.reqValidStormOpts(opts)

        if opts.get('show') is not None and opts.get('hide') is not None:
            mesg = 'The show and hide Storm opts are mutually exclusive.'
            raise s_exc.BadArg(mesg=mesg)

        varz = opts.get('vars')
        if varz is not None:
            for valu in varz.keys():
                if not isinstance(valu, str):
                    mesg = f"Storm var names must be strings (got {valu} of type {type(valu)})"
                    raise s_exc.BadArg(mesg=mesg)

                if valu in ('lib', 'node', 'path'):
                    raise s_exc.BadArg(mesg=f'Storm var name {valu} is reserved.')

        opts.setdefault('user', self.auth.rootuser.iden)
        return opts

    def _viewFromOpts(self, opts, user=None):

        if user is None:
            user = self._userFromOpts(opts)

        viewiden = opts.get('view')
        if viewiden is None:
            viewiden = user.profile.get('cortex:view')

        if viewiden is None:
            viewiden = self.view.iden

        view = self.views.get(viewiden)
        if view is None:
            raise s_exc.NoSuchView(mesg=f'No such view iden={viewiden}', iden=viewiden)

        user.confirm(('view', 'read'), gateiden=viewiden)

        return view

    def _userFromOpts(self, opts):

        if opts is None:
            return self.auth.rootuser

        useriden = opts.get('user')
        if useriden is None:
            return self.auth.rootuser

        user = self.auth.user(useriden)
        if user is None:
            mesg = f'No user found with iden: {useriden}'
            raise s_exc.NoSuchUser(mesg=mesg, user=useriden)

        return user

    async def _waitNexsOpt(self, opts):
        '''
        Honor the nexus opt, which holds the query until this Cortex has caught up
        to the offset the caller named.

        Args:
            opts (dict): A Storm options dictionary.

        Raises:
            s_exc.TimeOut: If the offset is not reached within the timeout.
        '''
        nexus = opts.get('nexus')
        if nexus is None:
            return

        offset = nexus.get('offset')
        if offset is None:
            return

        if not await self.waitNexsOffs(offset, timeout=nexus.get('timeout')):
            raise s_exc.TimeOut(mesg=f'Timeout waiting for nexus offset {offset}')

    async def count(self, text, opts=None):

        opts = self._initStormOpts(opts)

        await self._waitNexsOpt(opts)

        view = self._viewFromOpts(opts)

        i = 0
        async for _ in view.eval(text, opts=opts):
            i += 1

        return i

    async def storm(self, text, opts=None):

        opts = self._initStormOpts(opts)

        await self._waitNexsOpt(opts)

        view = self._viewFromOpts(opts)
        async for mesg in view.storm(text, opts=opts):
            yield mesg

    async def callStorm(self, text, opts=None):

        opts = self._initStormOpts(opts)

        await self._waitNexsOpt(opts)

        view = self._viewFromOpts(opts)
        return await view.callStorm(text, opts=opts)

    async def _iterExportEdges(self, view, nid, stoplayr, spooldict, edgelimit):
        '''
        Yield the (verb, nid2) candidate edges of an exported node.
        '''
        # getEdgeCount() is a free upper bound from the sode verb maps, and it
        # stops at the same layer as node.lastlayr() via its antivalu check.
        if view.getEdgeCount(nid) > edgelimit:

            # this node has too many edges to walk, so probe for the edges between
            # it and each of the exported nodes instead.
            verbs = await view.getNodeEdgeVerbsN1(nid, stop=stoplayr)

            for nid2 in spooldict.keys():
                await asyncio.sleep(0)

                for verb in verbs:
                    if await view.hasNodeEdge(nid, verb, nid2, stop=stoplayr):
                        yield verb, nid2

            return

        # walk the edges of the node and let our caller keep the ones which land
        # on another exported node.
        async for verb, nid2 in view.iterNodeEdgesN1(nid, stop=stoplayr):
            yield verb, nid2

    async def exportStorm(self, text, opts=None):

        opts = self._initStormOpts(opts)

        await self._waitNexsOpt(opts)

        user = self._userFromOpts(opts)
        view = self._viewFromOpts(opts)

        taskinfo = {'query': text, 'view': view.iden}
        taskiden = opts.get('task')
        await self.boss.promote('storm:export', user=user, info=taskinfo, taskiden=taskiden)

        with s_scope.enter({'user': user}):
            async with await s_spooled.Dict.anit(dirn=self.dirn, cell=self) as spooldict:

                query = await self.getStormQuery(text, mode=opts.get('mode', 'storm'))
                async with await s_storm.Runtime.anit(query, view, opts=opts, user=user) as runt:

                    info = {'mode': opts.get('mode', 'storm'), 'view': self.iden}
                    self._logStormQuery(text, user, info=info, meta=opts.get('meta'))

                    forms = collections.Counter()
                    nodec = 0

                    async for node, path in runt.execute():
                        # the virts ride along so that a value which was set with one is
                        # restored with it when the export is fed back in
                        await spooldict.set(node.nid, (node.lastlayr(), node.pack(virts=True)))
                        forms[node.form.name] += 1
                        nodec += 1

                    node_edges = collections.defaultdict(list)
                    edges_meta = collections.defaultdict(lambda: collections.defaultdict(set))

                    # A node with more out-edges than this costs more to walk than
                    # it costs to probe the edges between it and each of the
                    # exported nodes, so the limit scales with the size of the
                    # export.
                    #
                    # The multiplier is the measured cost of probing one exported
                    # node against the cost of walking one edge, for a node with a
                    # couple of verbs. Probing does one lookup per verb, so the
                    # limit is not exact for a node with many verbs, but guessing
                    # wrong only costs a constant factor.
                    edgelimit = max(EXPORT_EDGE_LIMIT, len(spooldict) * 2)

                    for nid1, (stoplayr, pode1) in spooldict.items():
                        await asyncio.sleep(0)
                        src_form = pode1[0][0]

                        async for verb, nid2 in self._iterExportEdges(view, nid1, stoplayr, spooldict, edgelimit):

                            item = spooldict.get(nid2)
                            if item is None:
                                continue

                            tgt_form = item[1][0][0]
                            node_edges[nid1].append((verb, nid2))
                            edges_meta[src_form][verb].add(tgt_form)

                    # sort so the metadata does not depend on the order that the forms
                    # and verbs happened to be encountered in.
                    edges_meta = {k: {vk: sorted(vv) for vk, vv in sorted(v.items())}
                                  for k, v in sorted(edges_meta.items())}

                    metadata = {
                        'type': 'meta',
                        'vers': 1,
                        'forms': dict(forms),
                        'edges': edges_meta,
                        'count': nodec,
                        'creatorname': user.name,
                        'creatoriden': user.iden,
                        'created': s_common.now(),
                        'synapse_ver': s_version.version,
                        'query': text,
                    }

                    s_schemas.reqValidExportStormMeta(metadata)
                    yield metadata

                    for nid1, (stoplayr, pode1) in spooldict.items():
                        await asyncio.sleep(0)
                        edges = node_edges.get(nid1)
                        if edges:
                            # sort so that the export does not depend on which edge
                            # collection strategy was used for the node.
                            pode1[1]['edges'] = [(verb, self.getNidNdef(nid2)) for (verb, nid2) in sorted(edges)]

                        yield pode1

    async def exportStormToAxon(self, text, opts=None):
        axon = await self.getAxon()
        async with await axon.upload() as fd:
            async for pode in self.exportStorm(text, opts=opts):
                await fd.write(s_msgpack.en(pode))
            size, sha256 = await fd.save()
            return (size, s_common.ehex(sha256))

    def reqValidExportStormMeta(self, meta, synver_range='>=3.0.0,<4.0.0'):
        '''
        Validate an export storm meta dict for schema, version, and synapse version compatibility.

        Raises:
            s_exc.BadDataValu: If the schema is invalid, vers is unsupported, or synapse_ver is malformed.
            s_exc.BadVersion: If the synapse_ver is not in the supported range.
        '''
        try:
            s_schemas.reqValidExportStormMeta(meta)
        except s_exc.SchemaViolation as e:
            raise s_exc.BadDataValu(mesg='Invalid syn.nodes data.')

        if meta['vers'] != 1:
            mesg = f"Unsupported export version: {meta['vers']}, expected 1"
            raise s_exc.BadVersion(mesg=mesg)

        meta_syn_vers = meta['synapse_ver']
        parts = s_version.parseSemver(meta_syn_vers)
        if parts is None:
            mesg = f"Malformed synapse version: {meta_syn_vers}, expected {synver_range}"
            raise s_exc.BadVersion(mesg=mesg)
        meta_syn_vers_tupl = (parts['major'], parts['minor'], parts['patch'])
        s_version.reqVersion(meta_syn_vers_tupl, synver_range)

    async def feedFromAxon(self, sha256, opts=None):

        opts = self._initStormOpts(opts)
        user = self._userFromOpts(opts)
        view = self._viewFromOpts(opts)

        taskiden = opts.get('task')
        taskinfo = {'name': 'syn.nodes', 'sha256': sha256, 'view': view.iden}

        await self.boss.promote('feeddata', user=user, info=taskinfo, taskiden=taskiden)

        q = s_queue.Queue(maxsize=10000)
        feedexc = None

        async with await s_base.Base.anit() as base:

            axon = await self.getAxon()

            async def fill():
                nonlocal feedexc
                try:

                    # We avoid using anext() because telepath client objects return GenrIter
                    # objects which don't implement __anext__, causing AttributeError
                    first = True
                    async for item in axon.iterMpkFile(sha256):
                        if first:
                            self.reqValidExportStormMeta(item)
                            first = False
                            continue
                        await q.put(item)

                except Exception as e:
                    logger.exception(f'feedFromAxon.fill(): {e}')
                    feedexc = e

                finally:
                    await q.close()

            base.schedCoro(fill())

            count = 0

            # feed the items directly to syn.nodes
            async for items in q.slices(size=100):
                await self.reqFeedDataAllowed(items, user, viewiden=view.iden)
                async for node in view.addNodes(items):
                    count += 1

            if feedexc is not None:
                raise feedexc

        return count

    async def nodes(self, text, opts=None):
        '''
        A simple non-streaming way to return a list of nodes.
        '''
        if self.isfini:  # pragma: no cover
            raise s_exc.IsFini()

        opts = self._initStormOpts(opts)

        view = self._viewFromOpts(opts)
        return await view.nodes(text, opts=opts)

    async def stormlist(self, text, opts=None):
        return [m async for m in self.storm(text, opts=opts)]

    async def _getStormEval(self, text):
        try:
            astvalu = copy.deepcopy(await s_parser.evalcache.aget(text))
        except s_exc.FatalErr: # pragma: no cover
            logger.exception(f'Fatal error while parsing [{text}]', extra=self.getLogExtra(text=text))
            await self.fini()
            raise
        astvalu.init(self)
        return astvalu

    async def _getStormQuery(self, args):
        try:
            query = copy.deepcopy(await s_parser.querycache.aget(args))
        except s_exc.FatalErr: # pragma: no cover
            logger.exception(f'Fatal error while parsing [{args}]', extra=self.getLogExtra(text=args[0]))
            await self.fini()
            raise
        query.init(self)
        await asyncio.sleep(0)
        return query

    async def getStormQuery(self, text, mode='storm'):
        return await self.querycache.aget((text, mode))

    async def _decStormText(self, key):
        seed, salt, hashname, iters, text = key
        return await s_coro.executor(s_tinfoil.decStorm, seed, salt, hashname, iters, text)

    def _stormDecCacheKey(self, encryption, text):
        pbkdf2 = encryption.get('pbkdf2')
        return (encryption.get('seed'), encryption.get('salt'), pbkdf2.get('hash'), pbkdf2.get('iters'), text)

    async def _decDeploySeed(self, seed):
        depl = self.getMeta('vertex:deployment')
        if depl is None:
            mesg = 'This Cortex is not registered with the Vertex Hub and cannot decrypt a ' \
                   'per-deployment Storm package.'
            raise s_exc.BadState(mesg=mesg)

        try:
            plain = await s_coro.executor(_rsaLoadDecrypt, depl.get('rsakey'), s_common.uhex(seed))
        except ValueError:
            mesg = 'Failed to decrypt per-deployment Storm package seed.'
            raise s_exc.CryptoErr(mesg=mesg) from None

        return plain.decode()

    async def _reqDecEncryption(self, encryption):
        '''
        Return an encryption dict whose `seed` is the plaintext pbkdf2 seed. A
        per-deployment package stores its seed RSA-encrypted to our deployment key,
        so decrypt it (cached) with the deployment private key.
        '''
        if not encryption.get('deploy'):
            return encryption

        seed = await self.deployseedcache.aget(encryption.get('seed'))

        decryption = dict(encryption)
        decryption['seed'] = seed
        decryption.pop('deploy', None)
        return decryption

    async def _migrateVertexDeployment(self):
        depl = self.cellmeta.get('vertex:deployment')
        if depl is None or 'offline' in depl:
            return

        depl['offline'] = False
        self.cellmeta.set('vertex:deployment', depl)

    async def _onSetMetaVertexDeployment(self, newdepl, olddepl):
        '''
        A vertex:deployment metahook: when the deployment key rotates (an old
        deployment existed), re-key every per-deployment Storm package by decrypting
        its seed with the old private key and re-encrypting it to the new public key,
        so the packages stay usable under the new deployment identity.

        RSA-OAEP is randomized, so each mirror re-encrypts to its own (equivalent)
        ciphertext; every node still recovers the same seed with the new key.

        A deployment with no offline flag is stored with it set to false.
        '''
        # an older leader, or a nexus log entry replayed after the storage migration, omits the flag
        newdepl.setdefault('offline', False)

        if olddepl is None:
            return

        # load each key once (in the executor) and reuse across packages; the RSA
        # loads are CPU bound and pure (no slab access), so they are executor-safe
        oldkey = await s_coro.executor(s_rsa.PriKey.load, olddepl.get('rsakey'))
        newkey = await s_coro.executor(s_rsa.PriKey.load, newdepl.get('rsakey'))
        newpub = newkey.public()

        for name, pkgdef in list(self.stormpkgs.items()):
            metadata = pkgdef.get('metadata')
            if metadata is None:
                continue

            encryption = metadata.get('encryption')
            if encryption is None or not encryption.get('deploy'):
                continue

            # re-key each package independently so one failure does not stop the rest
            try:
                # cellmeta commits after this hook returns, so a crash mid-loop can leave
                # some packages already re-keyed while getMeta() still names the old key.
                # Try the new key first so re-running converges instead of failing on the
                # packages a previous run already converted.
                blob = s_common.uhex(encryption.get('seed'))
                try:
                    seed = await s_coro.executor(newkey.decrypt, blob)
                except Exception:
                    seed = await s_coro.executor(oldkey.decrypt, blob)

                encryption['seed'] = s_common.ehex(await s_coro.executor(newpub.encrypt, seed))

                if not self.readonly:
                    self.pkgdefs.set(name, pkgdef)
            except Exception:
                logger.exception(f'Unable to re-key per-deployment Storm package {name} with the new deployment key.')

        # the encrypted seeds changed; drop cached decryptions keyed by the old ones
        self.deployseedcache.clear()

    async def getStormQueryForDef(self, tdef, mode='storm', pkgdef=None):
        '''
        Get a parsed Storm query for a module or command definition, decrypting
        the query text first if its package is encrypted.

        Args:
            tdef: The module or command definition.
            mode: The Storm parser mode.
            pkgdef: The package which provides the definition, if known. A module
                    definition otherwise carries its package name under
                    modconf.pkgmeta.
        '''
        text = tdef.get('storm')

        encryption = None
        if pkgdef is not None:
            encryption = self._getStormPkgdefEncryption(pkgdef)

        elif (modconf := tdef.get('modconf')) is not None:
            if (pkgmeta := modconf.get('pkgmeta')) is not None:
                encryption = self._getStormPkgEncryption(pkgmeta.get('pkgname'))

        if encryption is not None:
            encryption = await self._reqDecEncryption(encryption)
            text = await self.stormcryptcache.aget(self._stormDecCacheKey(encryption, text))

        return await self.getStormQuery(text, mode=mode)

    def _getStormPkgdefEncryption(self, pkgdef):
        if (metadata := pkgdef.get('metadata')) is None:
            return None

        return metadata.get('encryption')

    def _getStormPkgEncryption(self, pkgname):
        if pkgname is None:
            return None

        if (pkgdef := self.stormpkgs.get(pkgname)) is None:
            return None

        return self._getStormPkgdefEncryption(pkgdef)

    @contextlib.asynccontextmanager
    async def getStormRuntime(self, query, opts=None, view=None, user=None):

        opts = self._initStormOpts(opts)

        if view is None:
            view = self._viewFromOpts(opts)

        if user is None:
            user = self._userFromOpts(opts)

        if (sudo := opts.get('sudo')):
            user.confirm(('storm', 'sudo'))

        async with await s_storm.Runtime.anit(query, view, opts=opts, user=user) as runt:
            if sudo:
                runt.asroot = True
            yield runt

    async def reqValidStorm(self, text, opts=None):
        '''
        Parse a storm query to validate it.

        Args:
            text (str): The text of the Storm query to parse.
            opts (dict): A Storm options dictionary.

        Returns:
            True: If the query is valid.

        Raises:
            BadSyntaxError: If the query is invalid.
        '''
        if opts is None:
            opts = {}
        mode = opts.get('mode', 'storm')
        await self.getStormQuery(text, mode=mode)
        return True

    async def isValidStorm(self, text, opts=None):
        '''
        Check if a Storm query is valid without raising an exception.

        Args:
            text (str): The text of the Storm query to check.
            opts (dict): A Storm options dictionary.

        Returns:
            (bool, info): A tuple of (True, {}) if valid, or (False, err) if not.
        '''
        try:
            await self.reqValidStorm(text, opts)
            return (True, {})
        except Exception as e:
            return s_common.retnexc(e)

    def _logStormQuery(self, text, user, info=None, meta=None, via=None):
        '''
        Log a storm query.

        Args:
            text (str): The Storm query text.
            user: The User who ran the query.
            info (dict): Fields to record alongside the query.
            meta (dict): The caller supplied meta opt, if any.
            via (str): The name of the Storm command or library which dispatched the query.
        '''
        if self.stormlog:
            if info is None:
                info = {}

            info['text'] = text
            info['hash'] = s_storm.queryhash(text)

            # nested rather than merged, because meta is caller supplied: flattening
            # it would let a caller forge a field which reads as our own attribution.
            if meta is not None:
                info['meta'] = meta

            if via is None:
                stormlogger.log(self.stormloglvl, 'Executing storm query {%s} as [%s]', text, user.name,
                                extra=self.getLogExtra(**info))
            else:
                stormlogger.log(self.stormloglvl, 'Executing storm query via %s {%s} as [%s]', via, text, user.name,
                                extra=self.getLogExtra(**info))

    async def getCoreInfoV2(self):
        return {
            'version': synapse.version,
            'modeldict': await self.getModelDict(),
            'stormdocs': await self.getStormDocs(),
        }

    async def getStormDocs(self):
        '''
        Get a struct containing the Storm Types documentation.

        Notes:
            The return value is a cached structure shared across callers and
            must not be mutated.

        Returns:
            dict: A Dictionary of storm documentation information.
        '''

        stormdocs = self._stormdocs
        if stormdocs is not None:
            return stormdocs

        cmds = []

        for name, cmd in self.stormcmds.items():
            entry = {
                'name': name,
                'doc': cmd.getCmdBrief(),
            }

            if cmd.pkgname:
                entry['package'] = cmd.pkgname

            if (edition := cmd._cortex_edition) is not None:
                entry['edition'] = edition

            cmds.append(entry)

        ret = {
            'libraries': s_stormtypes.registry.getLibDocs(),
            'types': s_stormtypes.registry.getTypeDocs(),
            'commands': cmds,
        }
        self._stormdocs = ret
        return ret

    async def reqFeedDataAllowed(self, items, user, viewiden=None):
        if user.allowed(('node',), gateiden=viewiden):
            return

        nodeadd = user.allowed(('node', 'add'), gateiden=viewiden)
        propset = user.allowed(('node', 'prop', 'set'), gateiden=viewiden)
        tagadd = user.allowed(('node', 'tag', 'add'), gateiden=viewiden)
        dataset = user.allowed(('node', 'data', 'set'), gateiden=viewiden)
        edgeadd = user.allowed(('node', 'edge', 'add'), gateiden=viewiden)

        if nodeadd and propset and tagadd and dataset and edgeadd:
            return

        for ((form, _), forminfo) in items:
            await asyncio.sleep(0)

            if not nodeadd:
                user.confirm(('node', 'add', form), gateiden=viewiden)

            if not propset:
                for propname, _ in forminfo.get('props', {}).items():
                    user.confirm(('node', 'prop', 'set', form, propname), gateiden=viewiden)

            if not tagadd:
                for tagname, _ in forminfo.get('tags', {}).items():
                    user.confirm(('node', 'tag', 'add', tagname), gateiden=viewiden)

                for tagname, _ in forminfo.get('tagprops', {}).items():
                    user.confirm(('node', 'tag', 'add', tagname), gateiden=viewiden)

            if not dataset:
                for dataname, _ in forminfo.get('nodedata', {}).items():
                    user.confirm(('node', 'data', 'set', dataname), gateiden=viewiden)

            if not edgeadd:
                for verb, _ in forminfo.get('edges', []):
                    user.confirm(('node', 'edge', 'add', verb), gateiden=viewiden)

    async def addFeedData(self, items, *, user=None, viewiden=None):
        '''
        Add bulk data in nodes format.

        Args:
            items (list): A list of items to ingest.
            viewiden (str): The iden of a view to use.
                If a view is not specified, the default view is used.
        '''

        view = self.getView(viewiden)
        if view is None:
            raise s_exc.NoSuchView(mesg=f'No such view iden={viewiden}', iden=viewiden)

        if user is None:
            user = self.auth.rootuser

        logger.info(f'User ({user.name}) adding feed data: {len(items)}')

        async for node in view.addNodes(items, user=user):
            await asyncio.sleep(0)

    async def getPropNorm(self, prop, valu, typeopts=None):
        '''
        Get the normalized property value based on the Cortex data model.

        Args:
            prop (str): The property to normalize.
            valu: The value to normalize.
            typeopts: A Synapse type opts dictionary used to further normalize the value.

        Returns:
            (tuple): A two item tuple, containing the normed value and the info dictionary.

        Raises:
            s_exc.NoSuchProp: If the prop does not exist.
            s_exc.BadTypeValu: If the value fails to normalize.
        '''
        pobj = self.model.prop(prop)
        if pobj is None:
            raise s_exc.NoSuchProp(mesg=f'The property {prop} does not exist.',
                                   prop=prop)

        tobj = pobj.type
        if typeopts:
            tobj = tobj.clone(typeopts)

        norm, info = await tobj.norm(valu)
        return norm, info

    async def getTypeNorm(self, name, valu, typeopts=None):
        '''
        Get the normalized type value based on the Cortex data model.

        Args:
            name (str): The type to normalize.
            valu: The value to normalize.
            typeopts: A Synapse type opts dictionary used to further normalize the value.

        Returns:
            (tuple): A two item tuple, containing the normed value and the info dictionary.

        Raises:
            s_exc.NoSuchType: If the type does not exist.
            s_exc.BadTypeValu: If the value fails to normalize.
        '''
        tobj = self.model.type(name)
        if tobj is None:
            raise s_exc.NoSuchType(mesg=f'The type {name} does not exist.',
                                   name=name)
        if typeopts:
            tobj = tobj.clone(typeopts)

        norm, info = await tobj.norm(valu)
        return norm, info

    @staticmethod
    def _convert_reqdict(reqdict):
        return {s_agenda.TimeUnit.fromString(k): v for (k, v) in reqdict.items()}

    async def addCronJob(self, cdef):
        '''
        Add a cron job to the cortex.  Convenience wrapper around agenda.add

        A cron job is a persistently-stored item that causes storm queries to be run in the future.  The specification
        for the times that the queries run can be one-shot or recurring.

        Args:
            query (str):  The storm query to execute in the future
            reqs (Union[Dict[str, Union[int, List[int]]], List[Dict[...]]]):
                Either a dict of the fixed time fields or a list of such dicts.  The keys are in the set ('year',
                'month', 'dayofmonth', 'dayofweek', 'hour', 'minute'.  The values must be positive integers, except for
                the key of 'dayofmonth' in which it may also be a negative integer which represents the number of days
                from the end of the month with -1 representing the last day of the month.  All values may also be lists
                of valid values.
            incunit (Optional[str]):
                A member of the same set as above, with an additional member 'day'.  If is None (default), then the
                appointment is one-shot and will not recur.
            incvals (Union[int, List[int]):
                A integer or a list of integers of the number of units

        Returns (bytes):
            An iden that can be used to later modify, query, and delete the job.

        Notes:
            reqs must have fields present or incunit must not be None (or both)
            The incunit if not None it must be larger in unit size than all the keys in all reqs elements.
            Non-recurring jobs may also have a req of 'now' which will cause the job to also execute immediately.
        '''
        s_schemas.reqValidCronDef(cdef)

        iden = cdef.get('iden')
        appt = self.agenda.appts.get(iden)
        if appt is not None:
            raise s_exc.DupIden(mesg=f'Duplicate cron iden ({iden})')

        incunit = cdef.get('incunit')
        reqs = cdef.get('reqs')

        try:
            if incunit is not None:
                if isinstance(incunit, (list, tuple)):
                    incunit = [s_agenda.TimeUnit.fromString(i) for i in incunit]
                else:
                    incunit = s_agenda.TimeUnit.fromString(incunit)
                cdef['incunit'] = incunit

            if isinstance(reqs, Mapping):
                reqs = self._convert_reqdict(reqs)
            else:
                reqs = [self._convert_reqdict(req) for req in reqs]

            if incunit is not None and s_agenda.TimeUnit.NOW in reqs:
                mesg = "Recurring jobs may not be scheduled to run 'now'"
                raise s_exc.BadConfValu(mesg)

            cdef['reqs'] = reqs
        except KeyError:
            raise s_exc.BadConfValu(mesg='Unrecognized time unit')

        if not cdef.get('iden'):
            cdef['iden'] = s_common.guid()

        cdef['created'] = s_common.now()

        opts = {'user': cdef['user'], 'view': cdef.get('view')}

        view = self._viewFromOpts(opts)
        cdef['view'] = view.iden

        return await self._push('cron:add', cdef)

    @s_nexus.Pusher.onPush('cron:add', reader=False)
    async def _onAddCronJob(self, cdef):

        iden = cdef['iden']

        appt = self.agenda.appts.get(iden)
        if appt is not None:
            return appt.pack()

        self.auth.reqNoAuthGate(iden)

        user = await self.auth.reqUser(cdef['user'])

        cdef = await self.agenda.add(cdef)

        await self.auth.addAuthGate(iden, 'cronjob')
        await user.setAdmin(True, gateiden=iden, logged=False)

        await self.feedBeholder('cron:add', cdef, gates=[iden])
        return cdef

    @s_nexus.Pusher.onPushAuto('cron:del', reader=False)
    async def delCronJob(self, iden):
        '''
        Delete a cron job

        Args:
            iden (str):  The iden of the cron job to be deleted
        '''
        await self._killCronTask(iden)
        try:
            await self.agenda.delete(iden)
        except s_exc.NoSuchIden:
            return

        await self.feedBeholder('cron:del', {'iden': iden}, gates=[iden])
        await self.auth.delAuthGate(iden)

    async def editCronJob(self, iden, edits):

        appt = await self.agenda.get(iden)
        cdef = appt.pack()

        realedits = {}

        for name, valu in edits.items():
            if name == 'user':
                await self.auth.reqUser(valu)

            elif name == 'view':
                self.reqView(valu)

            elif name == 'storm':
                await self.getStormQuery(valu)

            elif name == 'reqs':
                if isinstance(valu, Mapping):
                    reqs = self._convert_reqdict(valu)
                    if 'incunit' in edits and s_agenda.TimeUnit.NOW in reqs:
                        mesg = "Recurring jobs may not be scheduled to run 'now'"
                        raise s_exc.BadConfValu(mesg)
                else:
                    nreqs = []
                    for req in valu:
                        nr = self._convert_reqdict(req)
                        if 'incunit' in edits and s_agenda.TimeUnit.NOW in nr:
                            mesg = "Recurring jobs may not be scheduled to run 'now'"
                            raise s_exc.BadConfValu(mesg)
                        nreqs.append(nr)
                    reqs = nreqs

            elif name not in ('name', 'enabled', 'affinity', 'doc', 'loglevel', 'incvals', 'incunit'):
                raise s_exc.BadOptValu(mesg='Cron Job does not support setting specified property.', prop=name)

            if cdef.get(name) == valu:
                continue

            cdef[name] = valu
            realedits[name] = valu

        s_schemas.reqValidCronDef(cdef)

        if realedits:
            cdef = await self._push('cron:edit', iden, realedits)

        return cdef

    @s_nexus.Pusher.onPush('cron:edit', reader=False)
    async def _editCronJob(self, iden, edits):
        '''
        Edit properties on an existing cron job.

        Args:
            iden (str):  The iden of the cron job to edit.
        '''
        cdef = await self.agenda.mod(iden, edits)

        await self.feedBeholder('cron:edit', cdef, gates=[iden])

        return cdef

    async def killCronTask(self, iden):
        if self.agenda.appts.get(iden) is None:
            return False
        return await self._push('cron:task:kill', iden)

    @s_nexus.Pusher.onPush('cron:task:kill', reader=False)
    async def _killCronTask(self, iden):

        appt = self.agenda.appts.get(iden)
        if appt is None:
            return False

        task = appt.task
        if task is None:
            return False

        self.schedCoro(task.kill())
        return True

    async def listCronJobs(self):
        '''
        Get information about all the cron jobs accessible to the current user
        '''
        crons = []

        for _, cron in self.agenda.list():

            info = cron.pack()

            user = self.auth.user(cron.user)
            if user is not None:
                info['username'] = user.name

            creator = self.auth.user(cron.creator)
            if creator is not None:
                info['creatorname'] = creator.name

            crons.append(info)

        return crons

    @s_nexus.Pusher.onPushAuto('cron:edits', reader=False)
    async def addCronEdits(self, iden, edits):
        '''
        Take a dictionary of edits and apply them to the appointment (cron job)
        '''
        appt = await self.agenda.get(iden)
        await appt.edits(edits)

    @contextlib.asynccontextmanager
    async def enterMigrationMode(self):
        async with self._migration_lock:
            self.migration = True
            yield
            self.migration = False

    async def fuseNodes(self, srcndef, dstndef, useriden):
        '''
        Fuse the src node into the dst node across every layer in the Cortex.

        Node fusion writes to arbitrary layers rather than a single view's write layer, and
        the edits it makes depend on the state it reads. The edits are computed here, before
        any of them are applied, and are then handed to each layer with
        Layer.saveNodeEdits(). That layer resolves them against its own current state and
        puts the resolved edits in the nexus log, so a mirror applies exactly the edits which
        were computed here rather than recomputing them from its own state.

        A fuse of a heavily referenced node can need a very large number of edits, so each
        layer's edits are applied in chunks of one nexus operation each rather than all at
        once. A fuse is therefore not transactional, and an interruption can leave part of it
        applied. See NodeFuser._iterNodeEdits() for the ordering which makes that recoverable.

        The reads are not serialized against other writes, so a write to src which lands after
        the edits are computed is not accounted for and is not detected. Running a fuse during
        a maintenance window, as recommended in the Storm API docs, avoids this. Executing the
        fuse as requested is this method's responsibility; a concurrent edit landing on src is
        outside that scope.

        Args:
            srcndef (tuple): The (form, valu) of the node to fuse from. It will be deleted.
            dstndef (tuple): The (form, valu) of the node to fuse into. It will be kept.
            useriden (str): The iden of the user running the fuse.

        Returns:
            dict: The warnings to emit and the layers which failed.
        '''
        # tick is sampled once and carried in the nodeedit meta, so that the leader and every
        # mirror record the same time in the layer node edit logs.
        meta = {'time': s_common.now(), 'user': useriden}

        # A fuse is a global admin operation which rewrites data across every layer in the
        # Cortex and is not transactional, so both ends are logged: an interruption leaves a
        # start line with no completion line, which is what says a re-run may be needed.
        logger.info(f'fuseNodes() starting fuse of {srcndef[0]}={srcndef[1]!r} into '
                    f'{dstndef[0]}={dstndef[1]!r}')

        # the fuser owns the spooled state the edits are accumulated in, so it stays open
        # until they have all been applied
        async with await s_nodefuse.NodeFuser.anit(self, useriden) as fuser:

            await fuser.getLayerEdits(srcndef, dstndef)

            await fuser.applyLayerEdits(meta)

            # returned even with nothing to apply, since discovery may have produced
            # warnings of its own which the caller still needs to emit
            result = fuser.getResult()

            logger.info(f'fuseNodes() completed fuse of {srcndef[0]}={srcndef[1]!r} into '
                        f'{dstndef[0]}={dstndef[1]!r} '
                        f'(renames: {len(fuser.ndefmap)}, failed layers: {len(result["failed"])})')

            return result

    async def iterFormRows(self, layriden, form, stortype=None, startvalu=None):
        '''
        Yields nid, valu tuples of nodes of a single form, optionally (re)starting at startvalu.

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            form (str):  A form name.
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        layr = self.getLayer(layriden)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {layriden}', iden=layriden)

        async for nid, valu in layr.iterFormRows(form, stortype=stortype, startvalu=startvalu):
            yield s_common.int64un(nid), valu

    async def iterPropRows(self, layriden, form, prop, stortype=None, startvalu=None):
        '''
        Yields nid, valu tuples of nodes with a particular secondary property, optionally (re)starting at startvalu.

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            form (str):  A form name.
            prop (str):  A property name.
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        layr = self.getLayer(layriden)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {layriden}', iden=layriden)

        async for nid, valu in layr.iterPropRows(form, prop, stortype=stortype, startvalu=startvalu):
            yield s_common.int64un(nid), valu

    async def iterTagRows(self, layriden, tag, form=None, starttupl=None):
        '''
        Yields (nid, valu) values that match a tag and optional form.

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            tag (str): the tag to match
            form (Optional[str]):  if present, only yields nids of nodes that match the form.
            starttupl (Optional[Tuple[nid, Tuple[int, int] | Tuple[None, None]]]): if present, (re)starts the stream of values there.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        layr = self.getLayer(layriden)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {layriden}', iden=layriden)

        if starttupl is not None:
            starttupl = (s_common.int64en(starttupl[0]), starttupl[1])

        async for nid, valu in layr.iterTagRows(tag, form=form, starttupl=starttupl):
            yield s_common.int64un(nid), valu

    async def iterTagPropRows(self, layriden, tag, prop, form=None, stortype=None, startvalu=None):
        '''
        Yields (nid, valu) that match a tag:prop, optionally (re)starting at startvalu.

        Args:
            layriden (str):  Iden of the layer to retrieve the nodes
            tag (str):  tag name
            prop (str):  prop name
            form (Optional[str]):  optional form name
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        layr = self.getLayer(layriden)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {layriden}', iden=layriden)

        async for nid, valu in layr.iterTagPropRows(tag, prop, form=form, stortype=stortype, startvalu=startvalu):
            yield s_common.int64un(nid), valu

    def _initVaults(self):
        self.vaultsdb = self.slab.initdb('vaults')
        # { idenb: s_msgpack.en(vault), ... }

        self.vaultsbynamedb = self.slab.initdb('vaults:byname')
        # { name.encode(): idenb, ... }

        # TSI = type, scope, iden. This is used to deconflict uniqueness of
        # scoped vaults without requiring a bunch of other indexes.
        self.vaultsbyTSIdb = self.slab.initdb('vaults:byTSI')
        # { TSI.encode(): idenb, ... }

        # Versioned vault type definitions (schemas + migration), persisted and
        # read on demand. self._vaultvalids caches the compiled schema validators.
        self.vaulttypesdb = self.slab.initdb('vaults:types')
        self._vaultvalids = {}

    def _getVaults(self):
        '''
        Slab helper function for getting all vaults.
        '''
        genr = self.slab.scanByFull(db=self.vaultsdb)
        for idenb, byts in genr:
            vault = s_msgpack.un(byts)
            yield vault

    def _getVaultByBidn(self, bidn):
        '''
        Slab helper function for getting a vault by iden (bytes).
        '''
        byts = self.slab.get(bidn, db=self.vaultsdb)
        if byts is None:
            return None

        vault = s_msgpack.un(byts)

        return vault

    def _getVaultByTSI(self, vtype, scope, iden):
        '''
        Slab helper function for getting a vault by type,scope,iden.
        '''
        if scope == 'global':
            tsi = f'{vtype}:global'
        elif scope in ('user', 'role'):
            tsi = f'{vtype}:{scope}:{iden}'
        else:
            raise s_exc.BadArg(mesg=f'Invalid scope: {scope}.')

        bidn = self.slab.get(tsi.encode(), db=self.vaultsbyTSIdb)
        if bidn is None:
            return None

        return self._getVaultByBidn(bidn)

    def _reqVaultPerm(self, user, vault, level, ref=None):
        if ref is None:
            ref = vault.get('iden')

        mesg = f'User requires {s_cell.permnames.get(level)} permission on vault: {ref}.'
        self._reqEasyPerm(vault, user, level, mesg=mesg)

    def _getVaultUser(self, user):
        if not isinstance(user, str):
            return user

        retn = self.auth.user(user)
        if retn is None:
            raise s_exc.NoSuchUser(mesg=f'No user with iden {user}.', user=user)

        return retn

    def _vaultForUser(self, user, vault):
        # secrets are only returned to users with edit permission
        if vault is None or user is None or self._hasEasyPerm(vault, user, s_cell.PERM_EDIT):
            return vault

        vault = dict(vault)
        vault.pop('secrets', None)
        return vault

    async def getVault(self, iden, user=None):
        '''
        Get a vault.

        Args:
            iden (str): Iden of the vault to get.
            user (User|str|None): If set, require read permission and hide secrets without edit permission.

        Raises:
            synapse.exc.AuthDeny: `user` does not have read permission on the vault.
            synapse.exc.NoSuchUser: `user` is an iden which does not exist.

        Returns: vault or None
        '''
        user = self._getVaultUser(user)

        if not s_common.isguid(iden):
            return None

        bidn = s_common.uhex(iden)
        vault = self._getVaultByBidn(bidn)
        if vault is None or user is None:
            return vault

        self._reqVaultPerm(user, vault, s_cell.PERM_READ)
        return self._vaultForUser(user, vault)

    async def getVaultByName(self, name, user=None):
        '''
        Get a vault by name.

        Args:
            name (str): Name of the vault to get.
            user (User|str|None): If set, require read permission and hide secrets without edit permission.

        Raises:
            synapse.exc.AuthDeny: `user` does not have read permission on the vault.
            synapse.exc.NoSuchUser: `user` is an iden which does not exist.

        Returns: vault or None
        '''
        user = self._getVaultUser(user)

        bidn = self.slab.get(name.encode(), db=self.vaultsbynamedb)
        if bidn is None:
            return None

        vault = self._getVaultByBidn(bidn)
        if vault is None or user is None:
            return vault

        self._reqVaultPerm(user, vault, s_cell.PERM_READ, ref=name)
        return self._vaultForUser(user, vault)

    async def getVaultByType(self, vtype, useriden=None, scope=None, user=None):
        '''
        Get a vault of type `vtype` and scope `scope` for user with `iden`.

        This function allows the caller to retrieve a vault of the specified
        `vtype` by searching for the first available vault that matches the
        `vtype` and `scope` criteria. The search order for opening vaults is as
        follows:

            - If `scope` is specified, return the vault with `vtype` and `scope`.
              Return None if such a vault doesn't exist.
            - Check 'user' scope for a vault of `vtype`. Continue if non-existent.
            - Check 'role' scope for a vault of `vtype`. Continue if non-existent.
            - Check 'global' scope for a vault of `vtype`. Continue if non-existent.
            - Return None

        Args:
            vtype (str): Type of the vault to open.
            useriden (str|None): Iden of user trying to open the vault. Defaults to the iden of `user`.
            scope (str|None): The vault scope to open.
            user (User|str|None): If set, require read permission and hide secrets without edit permission.

        Raises:
            synapse.exc.BadArg: Invalid scope specified, or neither `useriden` nor `user` specified.
            synapse.exc.AuthDeny: `user` does not have read permission on the vault.
            synapse.exc.NoSuchUser: `user` is an iden which does not exist.

        Returns: vault or None if matching vault could not be found.
        '''
        user = self._getVaultUser(user)

        if useriden is None:
            if user is None:
                raise s_exc.BadArg(mesg='A useriden or user is required to get a vault by type.')

            useriden = user.iden

        if scope not in (None, 'user', 'role', 'global'):
            raise s_exc.BadArg(mesg=f'Invalid scope: {scope}.')

        def _getVault(_scope):
            vault = None
            if _scope == 'user':
                vault = self._getVaultByTSI(vtype, _scope, useriden)

            elif _scope == 'role':
                user = self.auth.user(useriden)
                if user is None:
                    mesg = f'No user with iden {useriden}.'
                    raise s_exc.NoSuchUser(mesg=mesg, user=useriden)

                for role in user.getRoles():
                    vault = self._getVaultByTSI(vtype, _scope, role.iden)
                    if vault:
                        if not self._hasEasyPerm(vault, user, s_cell.PERM_READ):
                            vault = None
                            continue

                        break

            elif _scope == 'global':
                vault = self._getVaultByTSI(vtype, _scope, None)

            return vault

        vault = None

        # If caller specified a scope, return that vault if it exists
        if scope is not None:
            vault = _getVault(scope)

        else:
            # Finally, try the user, role, and global vaults in order
            for _scope in ('user', 'role', 'global'):
                vault = _getVault(_scope)
                if vault:
                    break

        if vault is None or user is None:
            return vault

        self._reqVaultPerm(user, vault, s_cell.PERM_READ)
        return self._vaultForUser(user, vault)

    async def reqVault(self, iden, user=None):
        '''
        Get a vault by iden.

        Args:
            iden (str): Iden of the vault to get.
            user (User|None): If set, require read permission and hide secrets without edit permission.

        Raises:
            synapse.exc.NoSuchIden: Vault with `iden` not found.
            synapse.exc.AuthDeny: `user` does not have read permission on the vault.

        Returns: vault
        '''
        if not s_common.isguid(iden):
            raise s_exc.BadArg(mesg=f'Iden is not a valid iden: {iden}.')

        vault = await self.getVault(iden, user=user)
        if vault is None:
            raise s_exc.NoSuchIden(mesg=f'Vault not found for iden: {iden}.', iden=iden)

        return vault

    async def reqVaultByName(self, name, user=None):
        '''
        Get a vault by name.

        Args:
            name (str): Name of the vault to get.
            user (User|None): If set, require read permission and hide secrets without edit permission.

        Raises:
            synapse.exc.NoSuchName: Vault with `name` not found.
            synapse.exc.AuthDeny: `user` does not have read permission on the vault.

        Returns: vault
        '''
        vault = await self.getVaultByName(name, user=user)
        if vault is None:
            raise s_exc.NoSuchName(mesg=f'Vault not found for name: {name}.')

        return vault

    async def reqVaultByType(self, vtype, iden, scope=None, user=None):
        '''
        Get a vault by type.

        Args:
            vtype (str): Type of the vault to get.
            iden (str): Iden of the user or role for the vault type.
            scope (str|None): Scope of the vault to get.
            user (User|None): If set, require read permission and hide secrets without edit permission.

        Raises:
            synapse.exc.NoSuchName: Vault with `vtype`/`iden`/`scope` not found.
            synapse.exc.AuthDeny: `user` does not have read permission on the vault.

        Returns: vault
        '''
        vault = await self.getVaultByType(vtype, iden, scope, user=user)
        if vault is None:
            raise s_exc.NoSuchName(mesg=f'Vault not found for type: {vtype}.')

        return vault

    def _vaultTypeKey(self, vtype, version):
        return f'{vtype}\x00{version:016x}'.encode()

    def getVaultType(self, vtype, version=None):
        '''
        Get a registered vault type definition. Returns the latest version when
        version is None, otherwise the definition for that specific version.
        '''
        if version is not None:
            byts = self.slab.get(self._vaultTypeKey(vtype, version), db=self.vaulttypesdb)
            return s_msgpack.un(byts) if byts is not None else None

        for lkey, byts in self.slab.scanByPrefBack(f'{vtype}\x00'.encode(), db=self.vaulttypesdb):
            return s_msgpack.un(byts)

        return None

    def getVaultTypeVersions(self, vtype):
        '''
        Return every registered definition for a vault type, oldest version
        first. listVaultTypes only exposes the latest version of each type.
        '''
        return [s_msgpack.un(byts) for lkey, byts in
                self.slab.scanByPref(f'{vtype}\x00'.encode(), db=self.vaulttypesdb)]

    def listVaultTypes(self):
        latest = {}
        for lkey, byts in self.slab.scanByFull(db=self.vaulttypesdb):
            vtdef = s_msgpack.un(byts)
            cur = latest.get(vtdef['name'])
            if cur is None or vtdef['version'] > cur['version']:
                latest[vtdef['name']] = vtdef
        return list(latest.values())

    def _reqValidVaultTypeDef(self, vtdef):
        # validate the vtdef shape, then validate the data schema is a well-formed
        # draft-07 JSON Schema. validateSchemaDef also rejects miscased/truncated
        # keywords (e.g. minLen, minlength) that fastjsonschema would otherwise
        # silently ignore, and is called explicitly so the check runs in
        # production builds too (getJsValidator only runs it under __debug__).
        vtdef = s_schemas.reqValidVaultType(vtdef)
        sch = vtdef.get('schema')
        if sch is not None:
            try:
                s_config.validateSchemaDef(sch)
            except Exception as e:
                raise s_exc.BadArg(mesg=f'Invalid schema for vault type {vtdef["name"]}: {e}') from None

            # a vault type describes its configs and secrets sections only. The rest
            # of a vault def is owned by the base vault schema which getVaultSchema()
            # merges this into, so anything else here would be silently ignored.
            extra = sorted(set(sch.get('properties') or ()) - set(s_schemas.vaultTypeSections))
            if extra:
                sections = ', '.join(s_schemas.vaultTypeSections)
                mesg = f'Vault type {vtdef["name"]} schema may only declare {sections}: got {", ".join(extra)}'
                raise s_exc.BadArg(mesg=mesg)

        return vtdef

    def _reqAddableVaultType(self, vtdef):
        # decide whether a (validated) vault type version should be applied.
        # Returns True to add it, False when it is an idempotent re-registration
        # (byte-identical to what is already stored). Raises when it conflicts:
        # re-registering an existing version with a different definition, or
        # registering a version below the latest. Shared by the generic add and
        # the package-add path so both agree.
        vtype = vtdef['name']
        newvers = vtdef['version']

        existing = self.getVaultType(vtype, version=newvers)
        if existing is not None:
            # tuplify the candidate before comparing: a stored def comes back
            # from msgpack with arrays as tuples, while a fresh one has lists, so
            # tuplify puts both in the same form. dict == then ignores key order,
            # so a def that only reordered keys (e.g. via a yaml round-trip)
            # still counts as the same registration
            if existing == s_common.tuplify(vtdef):
                return False
            mesg = f'Vault type {vtype} version {newvers} is already registered with a different definition.'
            raise s_exc.BadArg(mesg=mesg)

        cur = self.getVaultType(vtype)
        if cur is not None and newvers < cur['version']:
            mesg = f'Vault type {vtype} already exists at version {cur["version"]}; version must increment (got {newvers}).'
            raise s_exc.BadArg(mesg=mesg)

        return True

    async def addVaultType(self, vtdef):
        '''
        Register a new version of a vault type and its data JSON schema. Versions
        are append-only and must strictly increment; existing vaults are brought
        up to the new version by the migration runner. Persisted via nexus.

        Re-registering an existing version with a byte-identical definition is an
        idempotent no-op; re-registering it with a different definition, or
        registering a version below the latest, raises.
        '''
        vtdef = self._reqValidVaultTypeDef(vtdef)

        if not self._reqAddableVaultType(vtdef):
            return vtdef['name']

        return await self._push('vault:type:add', vtdef)

    @s_nexus.Pusher.onPush('vault:type:add', reader=False)
    async def _addVaultType(self, vtdef):
        # apply a (pre-validated) vault type version: persist it, drop the cached
        # validator, and (leader-only) kick the background migration. Called via
        # nexus for the generic API, and directly from _addStormPkg (already in
        # the pkg:add apply context) for package-declared types.
        vtype = vtdef['name']
        version = vtdef['version']

        await self.slab.put(self._vaultTypeKey(vtype, version), s_msgpack.en(vtdef), db=self.vaulttypesdb)
        self._vaultvalids.pop((vtype, version), None)

        if self.isactive:
            self.runActiveTask(self._migrateVaultType(vtype))

        return vtype

    async def delVaultType(self, vtype):
        # deletes every version of the type; deleting a single historical
        # version would orphan any vault still stamped at it
        if self.getVaultType(vtype) is None:
            raise s_exc.NoSuchName(mesg=f'No registered vault type named {vtype}.', name=vtype)

        # refuse while instances exist so a non-None type:version always resolves
        # to a registered type. The byTSI index cannot answer this (it omits
        # unscoped vaults and its keys collide when type names contain ':'), so
        # scan; delVaultType is a rare admin operation.
        for vault in self._getVaults():
            if vault.get('type') == vtype:
                mesg = f'Vault type {vtype} still has instances; delete them before removing the type.'
                raise s_exc.CantDelType(mesg=mesg)

        return await self._push('vault:type:del', vtype)

    @s_nexus.Pusher.onPush('vault:type:del', reader=False)
    async def _delVaultType(self, vtype):
        for lkey, byts in self.slab.scanByPref(f'{vtype}\x00'.encode(), db=self.vaulttypesdb):
            self.slab.delete(lkey, db=self.vaulttypesdb)

        for key in [k for k in self._vaultvalids if k[0] == vtype]:
            self._vaultvalids.pop(key, None)

    def _reqValidVault(self, vault):
        '''
        Validate (and default-fill) a whole vault definition against the base
        vault schema, then against the schema registered for its type at its
        type:version (if any). An untyped vault, or a type with no schema, only
        gets the base validation.

        A vault type schema describes the "configs" and "secrets" sections rather
        than a whole vault, so it is merged into the base vault schema before use.
        '''
        vault = s_schemas.reqValidVault(vault)

        version = vault.get('type:version')
        if version is None:
            return vault

        vtype = vault['type']
        valid = self._vaultvalids.get((vtype, version))
        if valid is None:
            vtdef = self.getVaultType(vtype, version=version)
            if vtdef is None:
                return vault

            sch = vtdef.get('schema')
            if sch is None:
                return vault

            valid = s_config.getJsValidator(s_schemas.getVaultSchema(sch))
            self._vaultvalids[(vtype, version)] = valid

        try:
            return valid(vault)
        except s_exc.SchemaViolation as e:
            mesg = f'Invalid data for vault type {vtype}: {e.get("mesg")}'
            raise s_exc.SchemaViolation(mesg=mesg, type=vtype) from None

    async def _migrateVaultType(self, vtype):
        '''
        Bring every vault of vtype that is behind up to the type's latest
        version. The type's migration callback (if any) must itself call
        $lib.vault.update; otherwise the Cortex commits a re-validated
        (default-filled) vault. The runner is not single-flight, so a callback
        may run more than once for the same vault (e.g. registration and
        activation racing) and must be convergent (idempotent); the monotonic
        guard in _modVault keeps concurrent applies forward-only. Idens are
        gathered up front (a bounded scan) so only one vault is held in memory
        during migration.
        '''
        latest = self.getVaultType(vtype)
        if latest is None:
            return

        tovers = latest['version']
        migration = latest.get('migration')

        # a vault with no type:version was created before the type was
        # versioned; it is brought into the versioned regime too
        idens = []
        for vault in self._getVaults():
            if vault.get('type') != vtype:
                continue
            version = vault.get('type:version')
            if version is None or version < tovers:
                idens.append(vault['iden'])

        for iden in idens:

            vault = await self.getVault(iden)
            # defensive: the vault was deleted between the up-front scan and
            # processing (a concurrent migration or a user delete)
            if vault is None:
                continue  # pragma: no cover

            version = vault.get('type:version')
            # defensive: the vault was advanced past tovers between the scan and
            # processing (a concurrent migration re-fire for the same type)
            if version is not None and version >= tovers:
                continue  # pragma: no cover

            vault['type:version'] = tovers

            try:
                if migration is None:
                    await self.modVault(vault)
                else:
                    await self.callStorm(migration, opts={'vars': {'vault': vault}})
            except Exception as exc:
                logger.warning(f'vault migration failed for {iden} (type {vtype})', exc_info=exc)

            await asyncio.sleep(0)

        await self.fire('core:vaults:migrated', type=vtype)

    async def addVault(self, vdef, user=None):
        '''
        Create a new vault.

        Args:
            vdef (dict): The vault to add.
            user (User|str|None): If set, a non-admin user may only add unscoped vaults or user vaults they own.

        Raises:
            synapse.exc.AuthDeny: `user` may not add a vault with the requested scope or owner.
            synapse.exc.NoSuchUser: `user` is an iden which does not exist.
            synapse.exc.SchemaViolation: `vdef` does not conform to the vault schema.
            synapse.exc.DupName:
                - Vault already exists for type/scope/owner.
                - Vault already exists with specified name.
            synapse.exc.BadArg:
                - Invalid vault definition provided.
                - Owner required for unscoped, user, and role vaults.
                - Vault definition is not msgpack safe.

        Returns: iden of new vault
        '''
        user = self._getVaultUser(user)

        if not isinstance(vdef, dict):
            raise s_exc.BadArg(mesg='Invalid vault definition provided.')

        if user is not None and not user.isAdmin():

            scope = vdef.get('scope')
            if scope in ('global', 'role'):
                mesg = f'User {user.name} cannot create {scope} vaults.'
                raise s_exc.AuthDeny(mesg=mesg, user=user.iden, username=user.name)

            owner = vdef.get('owner')
            if scope == 'user' and user.iden != owner:
                mesg = f'User {user.name} cannot create vaults for user {owner}.'
                raise s_exc.AuthDeny(mesg=mesg, user=user.iden, username=user.name)

        # Set some standard properties on the vdef before validating
        vdef['iden'] = s_common.guid()

        if 'permissions' in vdef:
            vdef.pop('permissions')

        self._initEasyPerm(vdef, default=s_cell.PERM_DENY)

        # stamp the vault at its type's latest version so the single validation
        # pass covers both the base schema and the type schema. An untyped vault
        # carries no type:version at all.
        vtype = vdef.get('type')
        latest = self.getVaultType(vtype) if isinstance(vtype, str) else None
        if latest is not None:
            vdef['type:version'] = latest['version']
        else:
            vdef.pop('type:version', None)

        vault = self._reqValidVault(vdef)

        scope = vault.get('scope')
        vtype = vault.get('type')
        owner = vault.get('owner')
        name = vault.get('name')

        if owner is None and scope != 'global':
            raise s_exc.BadArg(mesg='Owner required for unscoped, user, and role vaults.')

        # Make sure the type/scope/owner combination is unique. Not for unscoped vaults
        if scope is not None and self._getVaultByTSI(vtype, scope, owner) is not None:
            raise s_exc.DupName(mesg=f'Vault already exists for type {vtype}, scope {scope}, owner {owner}.')

        # Make sure the requested name is unique
        if await self.getVaultByName(name) is not None:
            if scope is None:
                mesg = f'A config already exists with the name {name}.'
            else:
                mesg = f'A {scope} config already exists with the name {name}.'
            raise s_exc.DupName(mesg=mesg, name=name)

        try:
            s_msgpack.en(vault)
        except s_exc.NotMsgpackSafe:
            raise s_exc.BadArg(mesg='Vault definition must be msgpack safe.') from None

        if scope == 'global':
            # everyone gets read access
            await self._setEasyPerm(vault, 'roles', self.auth.allrole.iden, s_cell.PERM_READ)

        elif scope == 'user':
            user = self.auth.user(owner)
            if user is None:
                raise s_exc.NoSuchUser(mesg=f'User with iden {owner} not found.')

            # The user is the admin, everyone else no access
            await self._setEasyPerm(vault, 'users', owner, s_cell.PERM_ADMIN)

        elif scope == 'role':
            role = self.auth.role(owner)
            if role is None:
                raise s_exc.NoSuchRole(mesg=f'Role with iden {owner} not found.')

            # role members gets read access
            await self._setEasyPerm(vault, 'roles', owner, s_cell.PERM_READ)

        else:
            # Unscoped vaults

            # The creator gets admin, everyone else no access
            await self._setEasyPerm(vault, 'users', owner, s_cell.PERM_ADMIN)

        return await self._push('vault:add', vault)

    @s_nexus.Pusher.onPush('vault:add', reader=False)
    async def _addVault(self, vault):
        iden = vault.get('iden')
        name = vault.get('name')
        scope = vault.get('scope')

        bidn = s_common.uhex(iden)

        if scope is not None:
            vtype = vault.get('type')
            owner = vault.get('owner')

            if scope == 'global':
                tsi = f'{vtype}:global'
            else:
                tsi = f'{vtype}:{scope}:{owner}'

            await self.slab.put(tsi.encode(), bidn, db=self.vaultsbyTSIdb)

        await self.slab.put(name.encode(), bidn, db=self.vaultsbynamedb)
        await self.slab.put(bidn, s_msgpack.en(vault), db=self.vaultsdb)
        return iden

    async def setVaultSecrets(self, iden, key, valu):
        '''
        Set vault secret item.

        This function sets the `key`:`valu` into the vault secrets.

        Args:
            iden (str): The iden of the vault to edit.
            key (str): Vault secret key.
            valu (str): Vault secret value. s_common.novalu to delete a key.

        Raises:
            synapse.exc.NoSuchIden: Vault with `iden` does not exist.
            synapse.exc.NotMsgpackSafe: One of `key` or `valu` is not msgpack safe.

        Returns: Updated vault.
        '''
        vault = await self.reqVault(iden)

        secrets = vault.get('secrets')

        delete = False

        if valu is s_common.novalu:
            if key not in secrets:
                raise s_exc.BadArg(mesg=f'Key {key} not found in vault secrets.')

            valu = None
            delete = True

        else:
            try:
                s_msgpack.en({key: valu})
            except s_exc.NotMsgpackSafe as exc:
                raise s_exc.NotMsgpackSafe(mesg='Vault secrets must be msgpack safe.') from None

        newdata = dict(secrets)
        if delete:
            newdata.pop(key, None)
        else:
            newdata[key] = valu

        probe = dict(vault)
        probe['secrets'] = newdata
        self._reqValidVault(probe)

        return await self._push('vault:data:set', iden, 'secrets', key, valu, delete)

    async def setVaultConfigs(self, iden, key, valu):
        '''
        Set vault config item.

        This function sets the `key`:`valu` into the vault configs.

        Args:
            iden (str): The iden of the vault to edit.
            key (str): Vault secret key.
            valu (str): Vault secret value. s_common.novalu to delete a key.

        Raises:
            synapse.exc.NoSuchIden: Vault with `iden` does not exist.
            synapse.exc.NotMsgpackSafe: One of `key` or `valu` is not msgpack safe.

        Returns: Updated vault.
        '''
        vault = await self.reqVault(iden)

        configs = vault.get('configs')

        delete = False

        if valu is s_common.novalu:
            if key not in configs:
                raise s_exc.BadArg(mesg=f'Key {key} not found in vault configs.')

            valu = None
            delete = True

        else:
            try:
                s_msgpack.en({key: valu})
            except s_exc.NotMsgpackSafe as exc:
                raise s_exc.NotMsgpackSafe(mesg='Vault configs must be msgpack safe.') from None

        newdata = dict(configs)
        if delete:
            newdata.pop(key, None)
        else:
            newdata[key] = valu

        probe = dict(vault)
        probe['configs'] = newdata
        self._reqValidVault(probe)

        return await self._push('vault:data:set', iden, 'configs', key, valu, delete)

    @s_nexus.Pusher.onPush('vault:data:set', reader=False)
    async def _setVaultData(self, iden, obj, key, valu, delete):
        vault = await self.reqVault(iden)
        data = vault.get(obj)

        bidn = s_common.uhex(iden)

        if delete:
            if key in data:
                data.pop(key)
        else:
            data[key] = valu

        await self.slab.put(bidn, s_msgpack.en(vault), db=self.vaultsdb)
        return data

    async def replaceVaultConfigs(self, iden, valu):
        '''
        Replace the entire vault config.

        Args:
            iden (str): The iden of the vault to edit.
            valu (str): New configs object to store on the vault.

        Raises:
            synapse.exc.BadArg: `valu` is not a dictionary.
            synapse.exc.NoSuchIden: Vault with `iden` does not exist.
            synapse.exc.NotMsgpackSafe: `valu` is not msgpack safe.

        Returns: New configs.
        '''
        vault = await self.reqVault(iden)

        if not isinstance(valu, dict):
            short = textwrap.shorten(repr(valu), width=64)
            raise s_exc.BadArg(mesg='valu must be a dictionary.', name='valu', valu=short)

        try:
            s_msgpack.en(valu)
        except s_exc.NotMsgpackSafe:
            short = textwrap.shorten(repr(valu), width=64)
            raise s_exc.NotMsgpackSafe(
                mesg='Vault configs must be msgpack safe.',
                name='valu',
                valu=short) from None

        probe = dict(vault)
        probe['configs'] = valu
        probe = self._reqValidVault(probe)
        valu = probe['configs']

        return await self._push('vault:data:replace', iden, 'configs', valu)

    async def replaceVaultSecrets(self, iden, valu):
        '''
        Replace the entire vault secrets.

        Args:
            iden (str): The iden of the vault to edit.
            valu (dict): New secrets object to store on the vault.

        Raises:
            synapse.exc.BadArg: `valu` is not a dictionary.
            synapse.exc.NoSuchIden: Vault with `iden` does not exist.
            synapse.exc.NotMsgpackSafe: `valu` is not msgpack safe.

        Returns: New secrets.
        '''
        vault = await self.reqVault(iden)

        if not isinstance(valu, dict):
            short = textwrap.shorten(repr(valu), width=64)
            raise s_exc.BadArg(mesg='valu must be a dictionary.', name='valu', valu=short)

        try:
            s_msgpack.en(valu)
        except s_exc.NotMsgpackSafe:
            short = textwrap.shorten(repr(valu), width=64)
            raise s_exc.NotMsgpackSafe(
                mesg='Vault secrets must be msgpack safe.',
                name='valu',
                valu=short) from None

        probe = dict(vault)
        probe['secrets'] = valu
        probe = self._reqValidVault(probe)
        valu = probe['secrets']

        return await self._push('vault:data:replace', iden, 'secrets', valu)

    @s_nexus.Pusher.onPush('vault:data:replace', reader=False)
    async def _replaceVaultData(self, iden, obj, valu):
        vault = await self.reqVault(iden)
        bidn = s_common.uhex(iden)

        vault[obj] = valu

        await self.slab.put(bidn, s_msgpack.en(vault), db=self.vaultsdb)
        return valu

    async def getVaults(self, user=None):
        '''
        Get all vaults.

        Args:
            user (User|str|None): If set, only return vaults the user can read and hide secrets without edit permission.

        Raises:
            synapse.exc.NoSuchUser: `user` is an iden which does not exist.

        Returns: list of vault definition dictionaries.
        '''
        user = self._getVaultUser(user)

        retn = []

        for vault in self._getVaults():

            await asyncio.sleep(0)

            if user is not None:

                if not self._hasEasyPerm(vault, user, s_cell.PERM_READ):
                    continue

                vault = self._vaultForUser(user, vault)

            retn.append(vault)

        return retn

    async def setVaultPerm(self, viden, iden, level, user=None):
        '''
        Set vault permissions.

        Args:
            viden (str): The iden of the vault to edit.
            iden (str): Iden of the user/role to add permissions for.
            level (int): Easy perms level.
            user (User|None): If set, require admin permission on the vault.

        Raises:
            synapse.exc.NoSuchIden: Vault with `iden` does not exist.
            synapse.exc.AuthDeny: `user` does not have admin permission on the vault.

        Returns: Updated vault.
        '''
        vault = await self.reqVault(viden)

        if user is not None:
            self._reqVaultPerm(user, vault, s_cell.PERM_ADMIN)

        scope = 'users'
        ident = self.auth.user(iden)
        if ident is None:
            scope = 'roles'
            ident = self.auth.role(iden)
            if ident is None:
                raise s_exc.NoSuchIden(mesg=f'Iden {iden} is not a valid user or role.', iden=iden)

        await self._setEasyPerm(vault, scope, ident.iden, level)
        permissions = vault.get('permissions')
        vault = await self._push(('vault:set'), viden, 'permissions', permissions)
        return self._vaultForUser(user, vault)

    async def renameVault(self, iden, name):
        '''
        Rename a vault.

        Args:
            iden (str): Iden of the vault to rename.
            name (str): New vault name.

        Raises:
            synapse.exc.NoSuchIden: Vault with `iden` does not exist.
            synapse.exc.DupName: Vault with `name` already exists.

        Returns: Updated vault.
        '''
        if await self.getVaultByName(name) is not None:
            raise s_exc.DupName(mesg=f'Vault with name {name} already exists.', name=name)

        return await self._push(('vault:set'), iden, 'name', name)

    async def modVault(self, vdef, user=None):
        '''
        Atomically replace a vault with the given vdef (configs, secrets, name,
        permissions, type:version). Configs/secrets are validated against the
        schema for vdef['type:version']. The vault type, scope, and owner are immutable.
        If the permissions are unchanged, the stored permissions are kept.

        Args:
            vdef (dict): The full vault definition.
            user (User|str|None): If set, require edit permission on the vault, or admin
                permission if the permissions are changed.

        Raises:
            synapse.exc.AuthDeny: `user` does not have the required permission on the vault.
            synapse.exc.NoSuchUser: `user`, or a new or changed user in `permissions`, does not exist.
            synapse.exc.NoSuchRole: A new or changed role in `permissions` does not exist.

        Returns: the updated vault.
        '''
        user = self._getVaultUser(user)

        if user is not None and isinstance(vdef, dict):

            cur = await self.reqVault(vdef.get('iden'))

            level = s_cell.PERM_EDIT
            if vdef.get('permissions') != cur.get('permissions'):
                level = s_cell.PERM_ADMIN

            self._reqVaultPerm(user, cur, level)

        vdef = self._reqValidVault(vdef)

        iden = vdef['iden']
        cur = await self.reqVault(iden)

        for field in ('type', 'scope', 'owner'):
            if vdef.get(field) != cur.get(field):
                raise s_exc.BadArg(mesg=f'Cannot change vault {field} on update.')

        await self._reqVaultPermIdens(vdef, cur)

        vtype = cur['type']
        version = vdef.get('type:version')
        curvers = cur.get('type:version')

        # The type:version field is the type version the data conforms to (absent
        # when untyped). A typed vault may only move forward to a registered
        # version; it can be neither downgraded nor un-typed (version removed).
        if curvers is not None and (version is None or version < curvers):
            raise s_exc.BadArg(mesg=f'Cannot downgrade or un-type vault {iden}: version {curvers} to {version}.')

        if version is not None and self.getVaultType(vtype) is not None and self.getVaultType(vtype, version=version) is None:
            raise s_exc.BadArg(mesg=f'Vault type {vtype} has no registered version {version}.')

        try:
            s_msgpack.en(vdef)
        except s_exc.NotMsgpackSafe:
            raise s_exc.BadArg(mesg='Vault definition must be msgpack safe.') from None

        name = vdef['name']
        if name != cur['name']:
            other = await self.getVaultByName(name)
            if other is not None and other['iden'] != iden:
                raise s_exc.DupName(mesg=f'Vault with name {name} already exists.', name=name)

        # omit unchanged permissions so a concurrent permission change is kept
        if vdef['permissions'] == cur['permissions']:
            vdef = {k: v for k, v in vdef.items() if k != 'permissions'}

        vault = await self._push('vault:update', vdef)
        return self._vaultForUser(user, vault)

    async def _reqVaultPermIdens(self, vdef, cur):
        # only new or changed entries are checked so deleted idens may remain
        newperms = vdef['permissions']
        curperms = cur['permissions']

        for scope, reqfunc in (('users', self.auth.reqUser), ('roles', self.auth.reqRole)):
            curlevels = curperms.get(scope, {})
            for iden, level in newperms[scope].items():
                if curlevels.get(iden) != level:
                    await reqfunc(iden)

    @s_nexus.Pusher.onPush('vault:update', reader=False)
    async def _modVault(self, vdef):
        iden = vdef['iden']
        bidn = s_common.uhex(iden)

        cur = self._getVaultByBidn(bidn)
        if cur is None:
            return None

        # runs under the nexus lock: re-check version monotonicity here so a
        # write built from a now-stale read (e.g. a config update racing a
        # migration bump) cannot downgrade or un-type the stored vault. The
        # pre-push guard in modVault() cannot see concurrent applies, and
        # this keeps leader and mirror replay deterministically forward-only.
        curvers = cur.get('type:version')
        newvers = vdef.get('type:version')
        if curvers is not None and (newvers is None or newvers < curvers):
            return None

        if 'permissions' not in vdef:
            vdef = s_schemas.reqValidVault(dict(vdef, permissions=cur['permissions']))

        oldname = cur['name']
        newname = vdef['name']
        if newname != oldname:
            self.slab.delete(oldname.encode(), db=self.vaultsbynamedb)
            await self.slab.put(newname.encode(), bidn, db=self.vaultsbynamedb)

        await self.slab.put(bidn, s_msgpack.en(vdef), db=self.vaultsdb)
        return vdef

    @s_nexus.Pusher.onPush('vault:set', reader=False)
    async def _setVault(self, iden, key, valu):
        if key not in ('name', 'permissions'):  # pragma: no cover
            raise s_exc.BadArg(mesg='Only vault names and permissions can be changed.')

        vault = await self.reqVault(iden)
        oldv = vault.get(key)
        vault[key] = valu

        s_schemas.reqValidVault(vault)

        bidn = s_common.uhex(iden)

        if key == 'name':
            self.slab.delete(oldv.encode(), db=self.vaultsbynamedb)
            await self.slab.put(valu.encode(), bidn, db=self.vaultsbynamedb)

        await self.slab.put(bidn, s_msgpack.en(vault), db=self.vaultsdb)
        return vault

    async def delVault(self, iden, user=None):
        '''
        Delete a vault.

        Args:
            iden (str): Iden of the vault to delete.
            user (User|str|None): If set, require admin permission on the vault.

        Raises:
            synapse.exc.AuthDeny: `user` does not have admin permission on the vault.
            synapse.exc.NoSuchUser: `user` is an iden which does not exist.

        Returns: None
        '''
        user = self._getVaultUser(user)

        if user is not None:

            vault = await self.getVault(iden)
            if vault is None:
                return

            self._reqVaultPerm(user, vault, s_cell.PERM_ADMIN)

        return await self._push('vault:del', iden)

    @s_nexus.Pusher.onPush('vault:del', reader=False)
    async def _delVault(self, iden):
        vault = await self.getVault(iden)
        if vault is None:
            return

        bidn = s_common.uhex(iden)

        name = vault.get('name')
        vtype = vault.get('type')
        scope = vault.get('scope')

        tsi = None
        if scope == 'global':
            tsi = f'{vtype}:global'
        elif scope in ('user', 'role'):
            owner = vault.get('owner')
            tsi = f'{vtype}:{scope}:{owner}'

        if tsi is not None:
            self.slab.delete(tsi.encode(), db=self.vaultsbyTSIdb)

        self.slab.delete(name.encode(), db=self.vaultsbynamedb)
        self.slab.delete(bidn, db=self.vaultsdb)

class HasCore:
    '''
    Mixin for a Cell which uses a Cortex. The Cortex is resolved as an AHA peer
    by service type ( aha://cortex... ); a telepath client is created and
    getCore() returns a live proxy. Use getCore() / getCoreInfo() rather than
    the underlying objects.
    '''
    async def initServiceStorage(self):

        self._has_coreinfo = {}

        # the cortex is resolved as an AHA peer by service type. getCore()
        # returns a live proxy via the telepath client; a cell configured
        # without an AHA client fails to resolve the cortex only when it is
        # actually used.
        self._has_core_client = await s_telepath.ClientV2.anit('aha://cortex...', onlink=self._onLinkCore,
                                                              reqvalidcert=self.reqValidCert)
        self.onfini(self._has_core_client)

        # set up our cortex before delegating so the rest of the storage init
        # chain ( or an updated pattern ) can rely on getCore(). return the
        # parent result in case the callback ever produces one.
        return await super().initServiceStorage()

    async def _onLinkCore(self, proxy, urlinfo):
        # default onlink handler for the cortex client; refreshes the cached cell
        # info on every (re)connect. subclasses may override this to react to
        # (re)connects ( e.g. start a beholder or index loop ) and should call
        # super()._onLinkCore(...) to keep the cached info fresh.
        logger.debug('Connected to cortex')
        self._has_coreinfo = await proxy.getCellInfo()

    async def getCore(self, timeout=None):
        # returns a live proxy to the cortex ( embedded or remote ) so callers
        # get a uniform, prod-equivalent method-call interface.
        return await self._has_core_client.proxy(timeout=timeout)

    async def getCoreInfo(self):
        # lazily resolve and cache the cortex cell info. the remote onlink handler
        # refreshes it on (re)connect; if it is not populated yet we await a
        # proxy to fetch it here.
        if not self._has_coreinfo:
            core = await self.getCore()
            self._has_coreinfo = await core.getCellInfo()

        return self._has_coreinfo

@contextlib.asynccontextmanager
async def getTempCortex():
    '''
    Get a proxy to a cortex backed by a temporary directory.

    Notes:
        The cortex and temporary directory are town down on exit.
        This should only be called from synchronous code.

    Returns:
        Proxy to the cortex.
    '''
    with s_common.getTempDir() as dirn:
        logger.debug(f'Creating temporary cortex as {dirn}')
        conf = {
            'health:sysctl:checks': False,
        }
        async with await Cortex.anit(dirn, conf=conf) as core:
            async with core.getLocalProxy() as prox:
                yield prox
