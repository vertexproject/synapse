'''
The Layer 2.0 archtecture introduces several optimized node/message serialization formats
used by the layers to optimize returning primitives and facilitate efficient node construction:

.. note::

    This interface is subject to change between minor revisions.

Storage Types (<stortype>)

    In Layers 2.0, each node property from the model has an associated "storage type".  Each
    storage type determines how the data is indexed and represented within the Layer.  This
    formalizes the separation of "data model" from "storage model".  Each data model type has
    a "stortype" property which coresponds to one of the STOR_TYPE_XXX values.  The knowledge
    of the mapping of data model types to storage types is the responsibility of the data model,
    making the Layer implementation fully decoupled from the data model.

Node Edits / Edits

    A node edit consists of a (<nid>, <form>, [edits]) tuple.  An edit is Tuple of (<type>, <info>, List[NodeEdits])
    where the first element is an int that matches to an EDIT_* constant below, the info is a tuple that varies
    depending on the first element, and the third element is a list of dependent NodeEdits that will only be applied
    if the edit actually makes a change.

Storage Node (<sode>)

    A storage node is a layer/storage optimized node representation which is similar to a "packed node".
    A storage node *may* be partial ( as it is produced by a given layer ) and are joined by the view
    into "full" storage nodes which are used to construct Node() instances.

    Sode format::

        (<nid>, {

            'ndef': (<formname>, <formvalu>),

            'props': {
                <propname>: <propvalu>,
            }

            'tags': {
                <tagname>: <tagvalu>,
            }

            'tagprops: {
                <tagname>: {
                    <propname>: <propvalu>,
                },
            }

            # changes that were *just* made.
            'edits': [
                <edit>
            ]

        }),

'''
import os
import math
import heapq
import shutil
import struct
import asyncio
import logging
import weakref
import contextlib
import collections

import regex
import xxhash

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.gis as s_gis
import synapse.lib.cell as s_cell
import synapse.lib.coro as s_coro
import synapse.lib.cache as s_cache
import synapse.lib.nexus as s_nexus
import synapse.lib.queue as s_queue

import synapse.lib.config as s_config
import synapse.lib.schemas as s_schemas
import synapse.lib.spooled as s_spooled
import synapse.lib.lmdbslab as s_lmdbslab

from synapse.lib.msgpack import deepcopy

ipaddress = s_common.ipaddress

logger = logging.getLogger(__name__)

import synapse.lib.msgpack as s_msgpack

reqValidLdef = s_config.getJsValidator({
    'type': 'object',
    'properties': {
        'iden': {'type': 'string', 'pattern': s_config.re_iden},
        'creator': {'type': 'string', 'pattern': s_config.re_iden},
        'created': {'type': 'integer', 'minimum': 0},
        'growsize': {'type': 'integer'},
        'lmdb:growsize': {'type': 'integer'},
        'cache:size': {'type': ['integer', 'null'], 'minimum': 1},
        'name': {'type': 'string'},
        'desc': {'type': 'string'},
        'readonly': {'type': 'boolean', 'default': False},
        # These are populated onto the def after the layer exists, but a def read back
        # off a live layer gets revalidated (see Cortex._twinLayer), so they belong on
        # the schema.
        #
        # model:version is written only by modelrev and the forward wind in
        # Cortex._addLayer(), but pack() hands the whole layrinfo out, so it is also
        # part of the layer shape which callers read.
        'model:version': {'type': 'array', 'items': {'type': 'integer'}},
        # Both are keyed by pdef iden, so the key space is open and each value is a pdef.
        'pushs': {
            'type': 'object',
            'additionalProperties': s_msgpack.deepcopy(s_schemas.layerPushPullSchema, use_list=True),
        },
        'pulls': {
            'type': 'object',
            'additionalProperties': s_msgpack.deepcopy(s_schemas.layerPushPullSchema, use_list=True),
        },
    },
    'additionalProperties': False,
    'required': ['iden', 'creator'],
})

WINDOW_MAXSIZE = 10_000
MIGR_COMMIT_SIZE = 1_000

# Number of bytes of a UTF8 value retained in its layer index. Values longer
# than this keep this many bytes and get an appended 8 byte xxhash suffix to
# keep the index value distinct for equality lifts.
LAYER_UTF8_INDEX_SIZE = 64

class LayerApi(s_cell.CellApi):

    async def __anit__(self, core, link, user, layr):

        await s_cell.CellApi.__anit__(self, core, link, user)

        self.layr = layr
        self.writeperm = ('layer', 'write')

    async def iterLayerNodeEdits(self, *, meta=False):
        '''
        Scan the full layer and yield artificial nodeedit sets.
        '''
        self.cell.reqUserCanReadLayer(self.user, self.layr.iden)
        async for item in self.layr.iterLayerNodeEdits(meta=meta):
            yield item
            await asyncio.sleep(0)

    @s_cell.adminapi()
    async def saveNodeEdits(self, edits, meta, compat=False):
        '''
        Save node edits to the layer and return the applied changes.
        '''
        meta['link:user'] = self.user.iden
        return await self.layr.saveNodeEdits(edits, meta, compat=compat)

    async def storNodeEdits(self, nodeedits, *, meta=None):

        self.user.confirm(self.writeperm, gateiden=self.layr.iden)

        if meta is None:
            meta = {'time': s_common.now(), 'user': self.user.iden}

        return await self.layr.saveNodeEdits(nodeedits, meta)

    async def syncNodeEdits(self, offs, *, wait=True, compat=False, withmeta=False):
        '''
        Yield (offs, nodeedits, meta) tuples from the nexus log starting from the given offset.

        The meta element is None unless withmeta is set. Once caught up with storage,
        yield them in realtime.
        '''
        self.cell.reqUserCanReadLayer(self.user, self.layr.iden)

        async for item in self.layr.syncNodeEdits(offs, wait=wait, compat=compat, withmeta=withmeta):
            yield item
            await asyncio.sleep(0)

    async def getEditIndx(self):
        '''
        Return the offset of the last edit entry for this layer. Returns -1 if the layer is empty.
        '''
        self.cell.reqUserCanReadLayer(self.user, self.layr.iden)
        return self.layr.getEditIndx()

    async def getIden(self):
        self.cell.reqUserCanReadLayer(self.user, self.layr.iden)
        return self.layr.iden

NID_CACHE_SIZE = 10000

STOR_TYPE_UTF8 = 1

STOR_TYPE_U8 = 2
STOR_TYPE_U16 = 3
STOR_TYPE_U32 = 4
STOR_TYPE_U64 = 5

STOR_TYPE_I8 = 6
STOR_TYPE_I16 = 7
STOR_TYPE_I32 = 8
STOR_TYPE_I64 = 9

STOR_TYPE_GUID = 10
STOR_TYPE_TIME = 11
STOR_TYPE_IVAL = 12
STOR_TYPE_MSGP = 13
STOR_TYPE_LATLONG = 14

STOR_TYPE_LOC = 15
STOR_TYPE_TAG = 16
STOR_TYPE_FQDN = 17
STOR_TYPE_IPV6 = 18  # no longer in use, migrated to STOR_TYPE_IPADDR

STOR_TYPE_U128 = 19
STOR_TYPE_I128 = 20

STOR_TYPE_MINTIME = 21

STOR_TYPE_FLOAT64 = 22
STOR_TYPE_HUGENUM = 23

STOR_TYPE_MAXTIME = 24
STOR_TYPE_NDEF = 25  # no longer in use, replaced by STOR_TYPE_POLY types
STOR_TYPE_IPADDR = 26

STOR_TYPE_ARRAY = 27

STOR_TYPE_NODEPROP = 28 # no longer in use

STOR_TYPE_POLY = 29

STOR_TYPE_TEXT = 30

STOR_TYPE_PRICERANGE = 31

STOR_TYPE_COMP = 32

STOR_TYPE_VERS = 33

# the maximum magnitude of a valid hugenum (mirrors synapse.lib.types.hugemax;
# duplicated here to avoid the types <-> layer import cycle).
HUGE_MAX = 730750818665451459101842

STOR_FLAG_ARRAY = 0x8000
STOR_FLAG_POLY = 0x4000

STOR_TYPE_POLYARRAY = STOR_FLAG_ARRAY | STOR_TYPE_POLY

STOR_MASK_ARRAY = 0x7fff
STOR_MASK_POLY = 0xbfff

def hasBoolDiff(stortype, valu, oldv):
    '''
    Return True if a new value stores a bool where an equal old value stores an int (True == 1).
    '''
    if stortype & STOR_FLAG_ARRAY:
        return any(aval[1].__class__ is bool and oval[1].__class__ is not bool for aval, oval in zip(valu, oldv))

    if (stortype & STOR_MASK_POLY) != STOR_TYPE_U8:
        return False

    if stortype & STOR_FLAG_POLY:
        valu = valu[1]
        oldv = oldv[1]

    return valu.__class__ is bool and oldv.__class__ is not bool

# Edit types (etyp)

EDIT_NODE_ADD = 0      # (<etyp>, (<valu>, <type>, <virts>))
EDIT_NODE_DEL = 1      # (<etyp>, ())
EDIT_PROP_SET = 2      # (<etyp>, (<prop>, <valu>, <type>, <virts>))
EDIT_PROP_DEL = 3      # (<etyp>, (<prop>,))
EDIT_TAG_SET = 4       # (<etyp>, (<tag>, <valu>))
EDIT_TAG_DEL = 5       # (<etyp>, (<tag>,))
EDIT_TAGPROP_SET = 6   # (<etyp>, (<tag>, <prop>, <valu>, <type>, <virts>))
EDIT_TAGPROP_DEL = 7   # (<etyp>, (<tag>, <prop>))
EDIT_NODEDATA_SET = 8  # (<etyp>, (<name>, <valu>))
EDIT_NODEDATA_DEL = 9  # (<etyp>, (<name>,))
EDIT_EDGE_ADD = 10     # (<etyp>, (<verb>, <destnodeiden>))
EDIT_EDGE_DEL = 11     # (<etyp>, (<verb>, <destnodeiden>))

EDIT_NODE_TOMB = 12          # (<etyp>, ())
EDIT_NODE_TOMB_DEL = 13      # (<etyp>, ())
EDIT_PROP_TOMB = 14          # (<etyp>, (<prop>))
EDIT_PROP_TOMB_DEL = 15      # (<etyp>, (<prop>))
EDIT_TAG_TOMB = 16           # (<etyp>, (<tag>))
EDIT_TAG_TOMB_DEL = 17       # (<etyp>, (<tag>))
EDIT_TAGPROP_TOMB = 18       # (<etyp>, (<tag>, <prop>))
EDIT_TAGPROP_TOMB_DEL = 19   # (<etyp>, (<tag>, <prop>))
EDIT_NODEDATA_TOMB = 20      # (<etyp>, (<name>))
EDIT_NODEDATA_TOMB_DEL = 21  # (<etyp>, (<name>))
EDIT_EDGE_TOMB = 22          # (<etyp>, (<verb>, <destnodeiden>))
EDIT_EDGE_TOMB_DEL = 23      # (<etyp>, (<verb>, <destnodeiden>))

EDIT_META_SET = 24           # (<etyp>, (<prop>, <valu>, <type>))

EDIT_PROGRESS = 100   # (used by syncNodeEdits) (<etyp>, ())

EDIT_NODE = {EDIT_NODE_ADD, EDIT_NODE_DEL, EDIT_NODE_TOMB, EDIT_NODE_TOMB_DEL}
EDIT_PROP = {EDIT_PROP_SET, EDIT_PROP_DEL, EDIT_PROP_TOMB, EDIT_PROP_TOMB_DEL}
EDIT_TAG = {EDIT_TAG_SET, EDIT_TAG_DEL, EDIT_TAG_TOMB, EDIT_TAG_TOMB_DEL}
EDIT_TAGPROP = {EDIT_TAGPROP_SET, EDIT_TAGPROP_DEL, EDIT_TAGPROP_TOMB, EDIT_TAGPROP_TOMB_DEL}
EDIT_EDGE = {EDIT_EDGE_ADD, EDIT_EDGE_DEL, EDIT_EDGE_TOMB, EDIT_EDGE_TOMB_DEL}
EDIT_NODEDATA = {EDIT_NODEDATA_SET, EDIT_NODEDATA_DEL, EDIT_NODEDATA_TOMB, EDIT_NODEDATA_TOMB_DEL}

INDX_PROP = b'\x00\x00'
INDX_TAGPROP = b'\x00\x01'

INDX_ARRAY = b'\x00\x02'

INDX_EDGE_N1 = b'\x00\x03'
INDX_EDGE_N2 = b'\x00\x04'
INDX_EDGE_N1N2 = b'\x00\x05'
INDX_EDGE_VERB = b'\x00\x06'

INDX_TAG = b'\x00\x07'
INDX_TAG_MAX = b'\x00\x08'
INDX_TAG_DURATION = b'\x00\x09'

INDX_IVAL_MAX = b'\x00\x0a'
INDX_IVAL_DURATION = b'\x00\x0b'

INDX_PRICERANGE_MAX = b'\x00\x14'
INDX_PRICERANGE_DELTA = b'\x00\x15'
INDX_PRICERANGE_RATE = b'\x00\x16'

INDX_VERS_INDEX = b'\x00\x17'

INDX_NODEDATA = b'\x00\x0c'

INDX_TOMB = b'\x00\x0d'

INDX_FORM = b'\x00\x0f'

INDX_VIRTUAL = b'\x00\x10'
INDX_VIRTUAL_TAGPROP = b'\x00\x12'

INDX_NODEPROP = b'\x00\x13'

FLAG_TOMB = b'\x00'
FLAG_NORM = b'\x01'

class IndxBy:
    '''
    IndxBy sub-classes encapsulate access methods and encoding details for
    various types of properties within the layer to be lifted/compared by
    storage types.
    '''
    def __init__(self, layr, abrv, db):
        self.db = db
        self.abrv = abrv
        self.layr = layr
        self.abrvlen = len(abrv)  # Dividing line between the abbreviations and the data-specific index

    def getStorType(self):
        raise s_exc.NoSuchImpl(name='getStorType')

    async def keyNidsByDups(self, indx, reverse=False):
        if reverse:
            genr = self.layr.layrslab.scanByDupsBack(self.abrv + indx, db=self.db)
        else:
            genr = self.layr.layrslab.scanByDups(self.abrv + indx, db=self.db)

        for item in genr:
            yield item

    async def keyNidsByPref(self, indx=b'', reverse=False):
        if reverse:
            genr = self.layr.layrslab.scanByPrefBack(self.abrv + indx, db=self.db)
        else:
            genr = self.layr.layrslab.scanByPref(self.abrv + indx, db=self.db)

        for item in genr:
            yield item

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        if reverse:
            genr = self.layr.layrslab.scanByRangeBack(self.abrv + maxindx, lmin=self.abrv + minindx, db=self.db)
        else:
            genr = self.layr.layrslab.scanByRange(self.abrv + minindx, lmax=self.abrv + maxindx, db=self.db)

        for item in genr:
            yield item

    async def countByDups(self, indx):
        return self.layr.layrslab.count(self.abrv + indx, db=self.db)

    async def countByPref(self, indx=b'', maxsize=None):
        return await self.layr.layrslab.countByPref(self.abrv + indx, db=self.db, maxsize=maxsize)

    def hasIndxNid(self, indx, nid):
        return self.layr.layrslab.hasdup(self.abrv + indx, nid, db=self.db)

    def indxToValu(self, indx):
        stortype = self.getStorType()
        return stortype.decodeIndx(indx)

    def getNodeValu(self, nid, lkey=None):

        if lkey is not None:
            valu = self.indxToValu(lkey[self.abrvlen:])
            if valu is not s_common.novalu:
                return valu

        sode = self.layr._getStorNode(nid)
        if sode is None:
            return s_common.novalu

        return self.getSodeValu(sode)

class IndxCount:
    '''
    Stands in for an IndxBy passed to a lifter, counting the rows the lifter selects
    from the index rather than scanning them. Only exact and prefix selections have a
    cheap count. A prefix count stops once the total reaches maxsize.
    '''
    def __init__(self, indxby, maxsize=None):
        self.count = 0
        self.indxby = indxby
        self.maxsize = maxsize

    async def keyNidsByDups(self, indx, reverse=False):
        self.count += await self.indxby.countByDups(indx)
        if False:  # pragma: no cover
            yield None

    async def keyNidsByPref(self, indx=b'', reverse=False):
        maxsize = None
        if self.maxsize is not None:
            maxsize = self.maxsize - self.count
            if maxsize <= 0:
                return

        self.count += await self.indxby.countByPref(indx, maxsize=maxsize)
        if False:  # pragma: no cover
            yield None

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        mesg = 'A range comparison has no cheap count.'
        raise s_exc.BadArg(mesg=mesg)
        if False:  # pragma: no cover
            yield None

class IndxByForm(IndxBy):

    def __init__(self, layr, form):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_PROP, form, None)
        IndxBy.__init__(self, layr, abrv, layr.indxdb)

        self.form = form

    def getStorType(self):
        form = self.layr.core.model.form(self.form)
        return self.layr.stortypes[form.type.stortype]

    def getSodeValu(self, sode):

        valt = sode.get('valu')
        if valt is not None:
            return valt[0]

        return s_common.novalu

class IndxByProp(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_PROP, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

    def getStorType(self):
        form = self.layr.core.model.form(self.form)
        if self.prop is None:
            typeindx = form.type.stortype
        else:
            typeindx = form.props.get(self.prop).type.stortype

        return self.layr.stortypes[typeindx]

    def getSodeValu(self, sode):
        valt = sode['props'].get(self.prop)
        if valt is not None:
            return valt[0]

        return s_common.novalu

    def __repr__(self):
        return f'IndxByProp: {self.form}:{self.prop}'

class IndxByPropKeys(IndxByProp):
    '''
    IndxBy sub-class for retrieving unique property values.
    '''
    async def keyNidsByDups(self, indx, reverse=False):
        lkey = self.abrv + indx
        if self.layr.layrslab.has(lkey, db=self.db):
            yield lkey, None

    async def keyNidsByPref(self, indx=b'', reverse=False):
        for lkey in self.layr.layrslab.scanKeysByPref(self.abrv + indx, db=self.db, nodup=True):
            yield lkey, None

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        for lkey in self.layr.layrslab.scanKeysByRange(self.abrv + minindx, lmax=self.abrv + maxindx, db=self.db, nodup=True):
            yield lkey, None

    def getNodeValu(self, nid, lkey=None):

        if lkey is None:  # pragma: no cover
            return s_common.novalu

        indx = lkey[self.abrvlen:]

        if (valu := self.indxToValu(indx)) is not s_common.novalu:
            return valu

        if (nid := self.layr.layrslab.get(self.abrv + indx, db=self.db)) is None:  # pragma: no cover
            return s_common.novalu

        if (sode := self.layr._getStorNode(nid)) is not None:
            if self.prop is None:
                valt = sode.get('valu')
            else:
                valt = sode['props'].get(self.prop)

            if valt is not None:
                return valt[0]

        return s_common.novalu

    def __repr__(self):
        return f'IndxByPropKeys: {self.form}:{self.prop}'

class IndxByPropArrayKeys(IndxByPropKeys):
    '''
    IndxBy sub-class for retrieving unique property array values.
    '''
    def __init__(self, layr, form, prop):
        abrv = layr.core.getIndxAbrv(INDX_ARRAY, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

    def getStorType(self):
        form = self.layr.core.model.form(self.form)
        typeindx = form.props.get(self.prop).type.arraytype.stortype

        return self.layr.stortypes[typeindx]

    def __repr__(self):
        return f'IndxByPropArrayKeys: {self.form}:{self.prop}'

class IndxByPoly(IndxBy):

    def __init__(self, layr, form, prop, stortype, typenames=None):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        self.stortype = stortype.to_bytes(2, 'big')
        abrv = layr.core.getIndxAbrv(INDX_PROP, form, prop) + self.stortype
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.multilen = 8

        self.form = form
        self.prop = prop
        self.abrvlen += self.multilen
        self.typeabrvs = self._initTypeAbrvs(layr, typenames)

    def _initTypeAbrvs(self, layr, typenames):
        if typenames is None:
            return None

        abrvs = set()
        for typename in typenames:
            try:
                abrvs.add(layr.core.getIndxAbrv(INDX_PROP, typename, None))
            except s_exc.NoSuchAbrv:
                pass

        return abrvs

    def getStorType(self):
        return self.layr.polytype

    def getSodeValu(self, sode):
        valt = sode['props'].get(self.prop)
        if valt is not None:
            return valt[0]

        return s_common.novalu

    def getNodeValu(self, nid, lkey=None):

        if lkey is not None:
            if (valu := self.indxToValu(lkey[8:])) is not s_common.novalu:
                return valu

        if (sode := self.layr._getStorNode(nid)) is None:
            return s_common.novalu

        return self.getSodeValu(sode)

    async def keyNidsByDups(self, indx, reverse=False):
        if reverse:
            genr = self.layr.layrslab.multiScanByDupsBack(self.abrv, self.multilen, indx, db=self.db, multifilt=self.typeabrvs)
        else:
            genr = self.layr.layrslab.multiScanByDups(self.abrv, self.multilen, indx, db=self.db, multifilt=self.typeabrvs)

        async for item in genr:
            yield item

    async def keyNidsByPref(self, indx=b'', reverse=False):
        if reverse:
            genr = self.layr.layrslab.multiScanByPrefBack(self.abrv, self.multilen, indx, db=self.db, multifilt=self.typeabrvs)
        else:
            genr = self.layr.layrslab.multiScanByPref(self.abrv, self.multilen, indx, db=self.db, multifilt=self.typeabrvs)

        async for item in genr:
            yield item

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        if reverse:
            genr = self.layr.layrslab.multiScanByRangeBack(self.abrv, self.multilen, maxindx, lmin=minindx, db=self.db, multifilt=self.typeabrvs)
        else:
            genr = self.layr.layrslab.multiScanByRange(self.abrv, self.multilen, minindx, lmax=maxindx, db=self.db, multifilt=self.typeabrvs)

        async for item in genr:
            yield item

    def hasIndxNid(self, indx, nid):
        return self.layr.layrslab.hasdup(self.abrv[:8] + indx, nid, db=self.db)

    async def countByPref(self, indx=b'', maxsize=None):
        # each poly key is <propabrv><stortype><typeabrv><value>; self.abrv is <propabrv><stortype>,
        # so count each member type's slice via the concrete <abrv><typeabrv><value> prefix.
        # constructed with typenames (getPolyPropPrefCount, countByPropVirt), so self.typeabrvs is
        # always a set here.
        count = 0
        for typeabrv in self.typeabrvs:
            size = None if maxsize is None else maxsize - count
            if size is not None and size <= 0:
                break

            count += await self.layr.layrslab.countByPref(self.abrv + typeabrv + indx,
                                                          db=self.db, maxsize=size)
        return count

    def __repr__(self):
        return f'IndxByPoly: {self.form}:{self.prop}'

class IndxByPolyArray(IndxByPoly):

    def __init__(self, layr, form, prop, stortype, typenames=None):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        self.stortype = stortype.to_bytes(2, 'big')

        abrv = layr.core.getIndxAbrv(INDX_ARRAY, form, prop) + self.stortype
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.multilen = 8

        self.form = form
        self.prop = prop
        self.abrvlen += self.multilen
        self.typeabrvs = self._initTypeAbrvs(layr, typenames)

    def getNodeValu(self, nid, lkey=None):

        if lkey is None:  # pragma: no cover
            return s_common.novalu

        indx = lkey[8:]
        stortype = self.getStorType()

        if (valu := stortype.decodeIndx(indx)) is not s_common.novalu:
            return valu

        if (sode := self.layr._getStorNode(nid)) is None:
            return s_common.novalu

        if (storvalu := self.getSodeValu(sode)) is not s_common.novalu:
            for sval in storvalu:
                if stortype.indx(sval)[0] == indx:
                    return sval

        return s_common.novalu

    def __repr__(self):
        return f'IndxByPolyArray: {self.form}:{self.prop}'

class IndxByPolyKeys(IndxByPoly):
    '''
    IndxBy sub-class for retrieving unique property values.
    '''
    async def keyNidsByDups(self, indx, reverse=False):
        async for lkey in self.layr.layrslab.multiScanKeysByDups(self.abrv, self.multilen, indx, db=self.db, nodup=True, multifilt=self.typeabrvs):
            yield lkey, None

    async def keyNidsByPref(self, indx=b'', reverse=False):
        async for lkey in self.layr.layrslab.multiScanKeysByPref(self.abrv, self.multilen, indx, db=self.db, nodup=True, multifilt=self.typeabrvs):
            yield lkey, None

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        async for lkey in self.layr.layrslab.multiScanKeysByRange(self.abrv, self.multilen, minindx, lmax=maxindx, db=self.db, nodup=True, multifilt=self.typeabrvs):
            yield lkey, None

    def getNodeValu(self, nid, lkey=None):

        if lkey is None:  # pragma: no cover
            return s_common.novalu

        if (valu := self.indxToValu(lkey[8:])) is not s_common.novalu:
            return valu

        if (nid := self.layr.layrslab.get(lkey, db=self.db)) is None:  # pragma: no cover
            return s_common.novalu

        if (sode := self.layr._getStorNode(nid)) is not None:
            valt = sode['props'].get(self.prop)

            if valt is not None:
                return valt[0]

        return s_common.novalu

class IndxByPolyArrayKeys(IndxByPolyKeys):
    '''
    IndxBy sub-class for retrieving unique property array values.
    '''
    def __init__(self, layr, form, prop, stortype, typenames=None):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        self.stortype = stortype.to_bytes(2, 'big')

        abrv = layr.core.getIndxAbrv(INDX_ARRAY, form, prop) + self.stortype
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.multilen = 8

        self.form = form
        self.prop = prop
        self.abrvlen += self.multilen
        self.typeabrvs = self._initTypeAbrvs(layr, typenames)

    def getNodeValu(self, nid, lkey=None):

        if lkey is None:  # pragma: no cover
            return s_common.novalu

        indx = lkey[8:]

        if (valu := self.indxToValu(indx)) is not s_common.novalu:
            return valu

        if (nid := self.layr.layrslab.get(lkey, db=self.db)) is None:  # pragma: no cover
            return s_common.novalu

        if (sode := self.layr._getStorNode(nid)) is not None:
            valt = sode['props'].get(self.prop)

            if valt is not None:
                indx = indx[10:]
                for atyp, aval in zip(valt[2]['_stortypes'], valt[0]):
                    if self.layr.stortypes[atyp & STOR_MASK_POLY].indx(aval[1])[0] == indx:
                        return aval

        return s_common.novalu

    def __repr__(self):
        return f'IndxByPolyArrayKeys: {self.form}:{self.prop}'

class IndxByVirt(IndxBy):

    def __init__(self, layr, form, prop, virt):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_VIRTUAL, form, prop, virt)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop
        self.virt = virt

    def __repr__(self):
        return f'IndxByVirt: {self.form}:{self.prop}.{self.virt}'

class IndxByPolyVirt(IndxBy):

    def __init__(self, layr, form, prop, virt, stortype):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        self.stortype = stortype.to_bytes(2, 'big')

        abrv = layr.core.getIndxAbrv(INDX_VIRTUAL, form, prop, virt) + self.stortype
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop
        self.virt = virt

    def __repr__(self):
        return f'IndxByPolyVirt: {self.form}:{self.prop}.{self.virt}'

class IndxByTagPropVirt(IndxBy):

    def __init__(self, layr, form, tag, prop, virt):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_VIRTUAL_TAGPROP, form, tag, prop, virt)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.tag = tag
        self.prop = prop
        self.virt = virt

    def __repr__(self):
        mesg = 'IndxByTagPropVirt: '
        if self.form:
            mesg += self.form

        mesg += '#'
        if self.tag:
            mesg += self.tag
        else:
            mesg += '*'

        mesg += f':{self.prop}.{self.virt}'
        return mesg

class IndxByPropArray(IndxByProp):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_ARRAY, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

    def getStorType(self):
        prop = self.layr.core.model.prop(f'{self.form}:{self.prop}')
        return self.layr.stortypes[prop.type.arraytype.stortype]

    def getNodeValu(self, nid, lkey=None):

        if lkey is None:
            return s_common.novalu

        indx = lkey[self.abrvlen:]
        stortype = self.getStorType()

        if (valu := stortype.decodeIndx(indx)) is not s_common.novalu:
            return valu

        if (sode := self.layr._getStorNode(nid)) is None:
            return s_common.novalu

        if (storvalu := self.getSodeValu(sode)) is not s_common.novalu:
            for sval in storvalu:
                if stortype.indx(sval)[0] == indx:
                    return sval

        return s_common.novalu

    def __repr__(self):
        return f'IndxByPropArray: {self.form}:{self.prop}'

class IndxByPropArrayValu(IndxByProp):

    def __repr__(self):
        return f'IndxByPropArrayValu: {self.form}:{self.prop}'

    async def keyNidsByDups(self, indx, reverse=False):
        # fold members (e.g. text) to match the write-side whole-array index
        indx = self.layr.arraytype.nidNorm(indx)
        indxvalu = len(indx).to_bytes(4, 'big') + s_common.buid(indx)
        if reverse:
            genr = self.layr.layrslab.scanByDupsBack(self.abrv + indxvalu, db=self.db)
        else:
            genr = self.layr.layrslab.scanByDups(self.abrv + indxvalu, db=self.db)

        for item in genr:
            yield item

class IndxByPropArraySize(IndxByProp):

    def __repr__(self):
        return f'IndxByPropArraySize: {self.form}:{self.prop}'

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):

        strt = self.abrv + minindx + (b'\x00' * 16)
        stop = self.abrv + maxindx + (b'\xff' * 16)
        if reverse:
            genr = self.layr.layrslab.scanByRangeBack(stop, strt, db=self.db)
        else:
            genr = self.layr.layrslab.scanByRange(strt, stop, db=self.db)

        for item in genr:
            yield item

    async def keyNidsByDups(self, indx, reverse=False):
        indx = indx.to_bytes(4, 'big')
        if reverse:
            genr = self.layr.layrslab.scanByPrefBack(self.abrv + indx, db=self.db)
        else:
            genr = self.layr.layrslab.scanByPref(self.abrv + indx, db=self.db)

        for item in genr:
            yield item

class IndxByPropIvalMin(IndxByPoly):

    def __init__(self, layr, form, prop, typenames=None):
        IndxByPoly.__init__(self, layr, form, prop, STOR_TYPE_IVAL, typenames=typenames)

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        minindx += self.layr.ivaltimetype.zerobyts
        maxindx += self.layr.ivaltimetype.fullbyts

        async for item in IndxByPoly.keyNidsByRange(self, minindx, maxindx, reverse=reverse):
            yield item

class IndxByPropIvalMax(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_IVAL_MAX, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

class IndxByPropIvalDuration(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_IVAL_DURATION, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

class IndxByPropVersIndex(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_VERS_INDEX, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

    def getSodeValu(self, sode):
        # it:version is always a poly-wrapped secondary prop, so the stored
        # value is (typename, realstring); unwrap to the real version string
        # for the refine pass.
        valt = sode['props'].get(self.prop)
        if valt is not None:
            return valt[0][1]

        return s_common.novalu

class IndxByPropPriceRangeMin(IndxByPoly):

    def __init__(self, layr, form, prop, typenames=None):
        IndxByPoly.__init__(self, layr, form, prop, STOR_TYPE_PRICERANGE, typenames=typenames)

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        minindx += self.layr.pricerangehugetype.zerobyts
        maxindx += self.layr.pricerangehugetype.fullbyts

        async for item in IndxByPoly.keyNidsByRange(self, minindx, maxindx, reverse=reverse):
            yield item

class IndxByPropPriceRangeMax(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_PRICERANGE_MAX, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

class IndxByPropPriceRangeDelta(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_PRICERANGE_DELTA, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

class IndxByPropPriceRangeRate(IndxBy):

    def __init__(self, layr, form, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_PRICERANGE_RATE, form, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop

class IndxByTagIval(IndxBy):

    def __init__(self, layr, form, tag):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_TAG, form, tag)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.tag = tag

class IndxByTagIvalMin(IndxByTagIval):

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        strt = self.abrv + minindx + self.layr.ivaltimetype.zerobyts
        stop = self.abrv + maxindx + self.layr.ivaltimetype.fullbyts
        if reverse:
            genr = self.layr.layrslab.scanByRangeBack(stop, strt, db=self.db)
        else:
            genr = self.layr.layrslab.scanByRange(strt, stop, db=self.db)

        for item in genr:
            yield item

class IndxByTagIvalMax(IndxBy):

    def __init__(self, layr, form, tag):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_TAG_MAX, form, tag)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.tag = tag

class IndxByTagIvalDuration(IndxBy):

    def __init__(self, layr, form, tag):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_TAG_DURATION, form, tag)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.tag = tag

class IndxByTagProp(IndxBy):

    def __init__(self, layr, form, tag, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_TAGPROP, form, tag, prop)
        IndxBy.__init__(self, layr, abrv, layr.indxdb)

        self.form = form
        self.prop = prop
        self.tag = tag

    def getStorType(self):
        typeindx = self.layr.core.model.getTagProp(self.prop).type.stortype
        return self.layr.stortypes[typeindx]

    async def keyNidsByDups(self, indx, reverse=False):
        if self.tag is not None:
            async for item in IndxBy.keyNidsByDups(self, indx, reverse=reverse):
                yield item
            return

        if reverse:
            genr = self.layr.layrslab.scanByPrefBack(self.abrv + indx, db=self.db)
        else:
            genr = self.layr.layrslab.scanByPref(self.abrv + indx, db=self.db)

        for item in genr:
            yield item

    def getSodeValu(self, sode):

        tagprops = sode.get('tagprops')
        if tagprops is None:
            return s_common.novalu

        props = tagprops.get(self.tag)
        if not props:
            return s_common.novalu

        valt = props.get(self.prop)
        if valt is None:
            return s_common.novalu

        return valt[0]

class IndxByTagPropIvalMin(IndxByTagProp):

    async def keyNidsByRange(self, minindx, maxindx, reverse=False):
        strt = self.abrv + minindx + self.layr.ivaltimetype.zerobyts
        stop = self.abrv + maxindx + self.layr.ivaltimetype.fullbyts
        if reverse:
            genr = self.layr.layrslab.scanByRangeBack(stop, strt, db=self.db)
        else:
            genr = self.layr.layrslab.scanByRange(strt, stop, db=self.db)

        for item in genr:
            yield item

class IndxByTagPropIvalMax(IndxBy):

    def __init__(self, layr, form, tag, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_IVAL_MAX, form, tag, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop
        self.tag = tag

class IndxByTagPropIvalDuration(IndxBy):

    def __init__(self, layr, form, tag, prop):
        '''
        Note:  may raise s_exc.NoSuchAbrv
        '''
        abrv = layr.core.getIndxAbrv(INDX_IVAL_DURATION, form, tag, prop)
        IndxBy.__init__(self, layr, abrv, db=layr.indxdb)

        self.form = form
        self.prop = prop
        self.tag = tag

class StorType:

    def __init__(self, layr, stortype):
        self.layr = layr
        self.stortype = stortype

        self.lifters = {}

    def nidNorm(self, valu):
        '''
        Convert a normalized value to the value that should be used for nid deconfliction.
        '''
        return valu

    async def indxBy(self, liftby, cmpr, valu, reverse=False):
        func = self.lifters.get(cmpr)
        if func is None:
            raise s_exc.NoSuchCmpr(cmpr=cmpr)

        abrvlen = liftby.abrvlen
        async for lkey, nid in func(liftby, valu, reverse=reverse):
            yield lkey[abrvlen:], nid

    async def indxByForm(self, form, cmpr, valu, reverse=False, virt=None):
        try:
            if virt:
                indxby = IndxByVirt(self.layr, form, None, virt)
            else:
                indxby = IndxByForm(self.layr, form)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            if virt:
                indxby = IndxByVirt(self.layr, form, prop, virt)
            else:
                indxby = IndxByProp(self.layr, form, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def countBy(self, liftby, cmpr, valu, maxsize=None):
        '''
        Return the number of index rows the cmpr lifter selects from liftby, counted
        without scanning them. Raises BadArg for a comparison with no cheap count.
        A count which reaches maxsize may stop there.
        '''
        counter = IndxCount(liftby, maxsize=maxsize)
        async for _ in self.lifters[cmpr](counter, valu):  # pragma: no cover
            pass

        return counter.count

    async def indxByPropArray(self, form, prop, cmpr, valu, reverse=False, virt=None):  # pragma: no cover
        raise NotImplementedError

    async def indxByTagProp(self, form, tag, prop, cmpr, valu, reverse=False, virt=None):
        try:
            if virt:
                indxby = IndxByTagPropVirt(self.layr, form, tag, prop, virt)
            else:
                indxby = IndxByTagProp(self.layr, form, tag, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    def indx(self, valu):  # pragma: no cover
        raise NotImplementedError

    def decodeIndx(self, valu):  # pragma: no cover
        return s_common.novalu

    def getVirtIndxVals(self, nid, form, prop, virts, isarray=False, poly=False):

        layr = self.layr
        kvpairs = []

        for name, valu in virts.items():
            if name[0] == '_':
                continue

            abrv = layr.core.setIndxAbrv(INDX_VIRTUAL, form, prop, name)

            if isarray:
                for aval, vtyp in valu:
                    pref = vtyp.to_bytes(2, 'big') if poly else b''
                    for indx in layr.getStorIndx(vtyp, aval):
                        kvpairs.append((abrv + pref + indx, nid))
                        layr.indxcounts.inc(abrv)

            else:
                valu, vtyp = valu
                pref = vtyp.to_bytes(2, 'big') if poly else b''
                for indx in layr.getStorIndx(vtyp, valu):
                    kvpairs.append((abrv + pref + indx, nid))
                    layr.indxcounts.inc(abrv)

        return kvpairs

    def delVirtIndxVals(self, nid, form, prop, virts, isarray=False, poly=False):

        layr = self.layr

        for name, valu in virts.items():
            if name[0] == '_':
                continue

            abrv = layr.core.setIndxAbrv(INDX_VIRTUAL, form, prop, name)

            if isarray:
                for aval, vtyp in valu:
                    pref = vtyp.to_bytes(2, 'big') if poly else b''
                    for indx in layr.getStorIndx(vtyp, aval):
                        layr.layrslab.delete(abrv + pref + indx, nid, db=layr.indxdb)
                        layr.indxcounts.inc(abrv, -1)

            else:
                valu, vtyp = valu
                pref = vtyp.to_bytes(2, 'big') if poly else b''
                for indx in layr.getStorIndx(vtyp, valu):
                    layr.layrslab.delete(abrv + pref + indx, nid, db=layr.indxdb)
                    layr.indxcounts.inc(abrv, -1)

    def getTagPropVirtIndxVals(self, nid, form, tag, tagabrv, prop, virts):

        layr = self.layr
        kvpairs = []

        for name, (valu, vtyp) in virts.items():

            # hidden ("_" prefixed) virts carry index metadata rather than a value to
            # index, as in getVirtIndxVals(). no tagprop type produces them today, since
            # a tagprop is never poly or array, but skipping them keeps this in step with
            # the property path rather than unpacking the metadata as a (valu, vtyp) pair
            if name[0] == '_':
                continue

            p_abrv = layr.core.setIndxAbrv(INDX_VIRTUAL_TAGPROP, None, None, prop, name)
            tp_abrv = layr.core.setIndxAbrv(INDX_VIRTUAL_TAGPROP, None, tag, prop, name)
            ftp_abrv = layr.core.setIndxAbrv(INDX_VIRTUAL_TAGPROP, form, tag, prop, name)

            for indx in layr.getStorIndx(vtyp, valu):
                kvpairs.append((p_abrv + indx + tagabrv, nid))
                kvpairs.append((tp_abrv + indx, nid))
                kvpairs.append((ftp_abrv + indx, nid))

                layr.indxcounts.inc(p_abrv)
                layr.indxcounts.inc(tp_abrv)
                layr.indxcounts.inc(ftp_abrv)

        return kvpairs

    def delTagPropVirtIndxVals(self, nid, form, tag, tagabrv, prop, virts):

        layr = self.layr

        for name, (valu, vtyp) in virts.items():

            # skipped on the way in (see getTagPropVirtIndxVals), so skipped on the way out
            if name[0] == '_':
                continue

            p_abrv = layr.core.setIndxAbrv(INDX_VIRTUAL_TAGPROP, None, None, prop, name)
            tp_abrv = layr.core.setIndxAbrv(INDX_VIRTUAL_TAGPROP, None, tag, prop, name)
            ftp_abrv = layr.core.setIndxAbrv(INDX_VIRTUAL_TAGPROP, form, tag, prop, name)

            for indx in layr.getStorIndx(vtyp, valu):
                layr.layrslab.delete(p_abrv + indx + tagabrv, nid, db=layr.indxdb)
                layr.layrslab.delete(tp_abrv + indx, nid, db=layr.indxdb)
                layr.layrslab.delete(ftp_abrv + indx, nid, db=layr.indxdb)

                layr.indxcounts.inc(p_abrv, -1)
                layr.indxcounts.inc(tp_abrv, -1)
                layr.indxcounts.inc(ftp_abrv, -1)

    async def _liftRegx(self, liftby, valu, reverse=False):

        regx = regex.compile(valu, flags=regex.I)

        abrvlen = liftby.abrvlen
        ispoly = isinstance(liftby, IndxByPoly)

        async for lkey, nid in liftby.keyNidsByPref(reverse=reverse):

            await asyncio.sleep(0)

            if (storvalu := liftby.getNodeValu(nid, lkey=lkey)) is s_common.novalu:
                continue

            if ispoly:
                storvalu = storvalu[1]

            def regexin(regx, storvalu):
                if isinstance(storvalu, str):
                    if regx.search(storvalu) is not None:
                        return True

                elif isinstance(storvalu, (tuple, list)):
                    return any(regexin(regx, sv) for sv in storvalu)

                return False

            if regexin(regx, storvalu):
                yield lkey, nid

class StorTypeUtf8(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_UTF8)

        self.lifters.update({
            '=': self._liftUtf8Eq,
            '~=': self._liftRegx,
            '^=': self._liftUtf8Prefix,
            'range=': self._liftUtf8Range,
        })

    async def _liftUtf8Eq(self, liftby, valu, reverse=False):
        indx = self._getIndxByts(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftUtf8Range(self, liftby, valu, reverse=False):
        minindx = self._getIndxByts(valu[0])
        maxindx = self._getIndxByts(valu[1])
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftUtf8Prefix(self, liftby, valu, reverse=False):

        byts = self._encode(valu)

        # a prefix which fits within the retained index base ( the bytes before
        # the appended hash ) matches the index directly
        if len(byts) <= LAYER_UTF8_INDEX_SIZE:
            async for item in liftby.keyNidsByPref(byts, reverse=reverse):
                yield item
            return

        # a longer prefix runs past the retained base so lift by the partial
        # index and filter on the real value
        ispoly = isinstance(liftby, IndxByPoly)
        async for lkey, nid in liftby.keyNidsByPref(byts[:LAYER_UTF8_INDEX_SIZE], reverse=reverse):

            if (storvalu := liftby.getNodeValu(nid, lkey=lkey)) is s_common.novalu:
                await asyncio.sleep(0)
                continue

            if ispoly:
                storvalu = storvalu[1]

            if self._encode(storvalu).startswith(byts):
                yield lkey, nid

    def _encode(self, valu):
        return valu.encode('utf8')

    def _getIndxByts(self, valu):

        indx = self._encode(valu)
        # keep up to LAYER_UTF8_INDEX_SIZE bytes of the value; longer values
        # retain that many bytes and get an appended xxhash suffix...
        if len(indx) <= LAYER_UTF8_INDEX_SIZE:
            return indx

        base = indx[:LAYER_UTF8_INDEX_SIZE]
        sufx = xxhash.xxh64(indx).digest()
        return base + sufx

    def indx(self, valu):
        return (self._getIndxByts(valu), )

    def decodeIndx(self, bytz):
        if len(bytz) >= LAYER_UTF8_INDEX_SIZE:
            return s_common.novalu
        return bytz.decode('utf8')

class StorTypeText(StorTypeUtf8):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_TEXT)

        self.lifters.update({
            '=': self._liftUtf8Eq,
            '~=': self._liftRegx,
            '^=': self._liftUtf8Prefix,
            'range=': self._liftUtf8Range,
        })

    def nidNorm(self, valu):
        '''
        Convert a normalized value to the value that should be used for nid deconfliction.
        '''
        return valu.lower()

    def _encode(self, valu):
        return valu.lower().encode('utf8')

class StorTypeHier(StorType):

    def __init__(self, layr, stortype, sepr='.'):
        StorType.__init__(self, layr, stortype)
        self.sepr = sepr

        self.lifters.update({
            '=': self._liftHierEq,
            '^=': self._liftHierPref,
        })

    def indx(self, valu):
        return (
            self.getHierIndx(valu),
        )

    def getHierIndx(self, valu):
        # encode the index values with a trailing sepr to allow ^=foo.bar to be boundary aware
        return (valu + self.sepr).encode()

    def decodeIndx(self, bytz):
        return bytz.decode()[:-len(self.sepr)]

    async def _liftHierEq(self, liftby, valu, reverse=False):
        indx = self.getHierIndx(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftHierPref(self, liftby, valu, reverse=False):
        indx = self.getHierIndx(valu)
        async for item in liftby.keyNidsByPref(indx, reverse=reverse):
            yield item

class StorTypeLoc(StorTypeHier):
    def __init__(self, layr):
        StorTypeHier.__init__(self, layr, STOR_TYPE_LOC)

class StorTypeTag(StorTypeHier):

    def __init__(self, layr):
        StorTypeHier.__init__(self, layr, STOR_TYPE_TAG)

class StorTypeFqdn(StorTypeUtf8):

    def indx(self, norm):
        return (
            self._getIndxByts(norm[::-1]),
        )

    def decodeIndx(self, bytz):
        if len(bytz) >= LAYER_UTF8_INDEX_SIZE:
            return s_common.novalu
        return bytz.decode('utf8')[::-1]

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_UTF8)
        self.lifters.update({
            '=': self._liftFqdnEq,
            '~=': self._liftRegx,
        })

    async def _liftFqdnEq(self, liftby, valu, reverse=False):

        if valu[0] == '*':
            indx = self._getIndxByts(valu[1:][::-1])
            async for item in liftby.keyNidsByPref(indx, reverse=reverse):
                yield item
            return

        async for item in StorTypeUtf8._liftUtf8Eq(self, liftby, valu[::-1], reverse=reverse):
            yield item

class StorTypeIpv6(StorType):  # pragma: no cover

    # no longer in use, remove after 3.0.0 migration is no longer needed

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_IPV6)

        self.lifters.update({
            '=': self._liftIPv6Eq,
            'range=': self._liftIPv6Range,
            '<': self._liftIPv6Lt,
            '>': self._liftIPv6Gt,
            '<=': self._liftIPv6Le,
            '>=': self._liftIPv6Ge,
        })

    def getIPv6Indx(self, valu):
        return ipaddress.IPv6Address(valu).packed

    def indx(self, valu):
        return (
            self.getIPv6Indx(valu),
        )

    def decodeIndx(self, bytz):
        return str(ipaddress.IPv6Address(bytz))

    async def _liftIPv6Eq(self, liftby, valu, reverse=False):
        indx = self.getIPv6Indx(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftIPv6Range(self, liftby, valu, reverse=False):
        minindx = self.getIPv6Indx(valu[0])
        maxindx = self.getIPv6Indx(valu[1])

        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftIPv6Lt(self, liftby, norm, reverse=False):
        minindx = self.getIPv6Indx('::')
        maxindx = self.getIPv6Indx(norm)
        maxindx = (int.from_bytes(maxindx) - 1).to_bytes(16)

        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftIPv6Gt(self, liftby, norm, reverse=False):
        minindx = self.getIPv6Indx(norm)
        minindx = (int.from_bytes(minindx) + 1).to_bytes(16)
        maxindx = self.getIPv6Indx('ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff')

        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftIPv6Le(self, liftby, norm, reverse=False):
        minindx = self.getIPv6Indx('::')
        maxindx = self.getIPv6Indx(norm)

        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftIPv6Ge(self, liftby, norm, reverse=False):
        minindx = self.getIPv6Indx(norm)
        maxindx = self.getIPv6Indx('ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff')

        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

class StorTypeInt(StorType):

    def __init__(self, layr, stortype, size, signed):

        StorType.__init__(self, layr, stortype)

        self.size = size
        self.signed = signed

        self.offset = 0
        if signed:
            self.offset = 2 ** ((self.size * 8) - 1) - 1

        self.maxval = 2 ** (self.size * 8) - 1

        self.lifters.update({
            '=': self._liftIntEq,
            '<': self._liftIntLt,
            '>': self._liftIntGt,
            '<=': self._liftIntLe,
            '>=': self._liftIntGe,
            'range=': self._liftIntRange,
        })

        self.zerobyts = b'\x00' * self.size
        self.fullbyts = b'\xff' * self.size

    def getIntIndx(self, valu):
        return (valu + self.offset).to_bytes(self.size, 'big')

    def indx(self, valu):
        return (self.getIntIndx(valu),)

    def decodeIndx(self, bytz):
        return int.from_bytes(bytz, 'big') - self.offset

    async def _liftIntEq(self, liftby, valu, reverse=False):
        indx = valu + self.offset
        if indx < 0 or indx > self.maxval:
            return

        pkey = indx.to_bytes(self.size, 'big')
        async for item in liftby.keyNidsByDups(pkey, reverse=reverse):
            yield item

    async def _liftIntGt(self, liftby, valu, reverse=False):
        async for item in self._liftIntGe(liftby, valu + 1, reverse=reverse):
            yield item

    async def _liftIntGe(self, liftby, valu, reverse=False):
        minv = valu + self.offset
        if minv > self.maxval:
            return

        minv = max(minv, 0)

        minindx = minv.to_bytes(self.size, 'big')
        maxindx = self.fullbyts
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftIntLt(self, liftby, valu, reverse=False):
        async for item in self._liftIntLe(liftby, valu - 1, reverse=reverse):
            yield item

    async def _liftIntLe(self, liftby, valu, reverse=False):
        maxv = valu + self.offset
        if maxv < 0:
            return

        maxv = min(maxv, self.maxval)

        minindx = self.zerobyts
        maxindx = maxv.to_bytes(self.size, 'big')
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftIntRange(self, liftby, valu, reverse=False):
        minv = valu[0] + self.offset
        maxv = valu[1] + self.offset
        if minv > self.maxval or maxv < 0:
            return

        minv = max(minv, 0)
        maxv = min(maxv, self.maxval)

        minindx = minv.to_bytes(self.size, 'big')
        maxindx = maxv.to_bytes(self.size, 'big')
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

class StorTypeHugeNum(StorType):

    def __init__(self, layr, stortype):
        StorType.__init__(self, layr, STOR_TYPE_HUGENUM)
        self.lifters.update({
            '=': self._liftHugeEq,
            '<': self._liftHugeLt,
            '>': self._liftHugeGt,
            '<=': self._liftHugeLe,
            '>=': self._liftHugeGe,
            'range=': self._liftHugeRange,
        })

        self.one = s_common.hugeexp
        self.offset = s_common.hugenum(0x7fffffffffffffffffffffffffffffffffffffff)

        self.zerobyts = b'\x00' * 20
        self.fullbyts = b'\xff' * 20

    def getHugeIndx(self, norm):
        scaled = s_common.hugescaleb(s_common.hugenum(norm), 24)
        byts = int(s_common.hugeadd(scaled, self.offset)).to_bytes(20, byteorder='big')
        return byts

    def indx(self, norm):
        return (self.getHugeIndx(norm),)

    def decodeIndx(self, bytz):
        huge = s_common.hugenum(int.from_bytes(bytz, 'big'))
        valu = s_common.hugescaleb(s_common.hugesub(huge, self.offset), -24)
        return '{:f}'.format(valu.normalize(s_common.hugectx))

    async def _liftHugeEq(self, liftby, valu, reverse=False):
        indx = self.getHugeIndx(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftHugeGt(self, liftby, valu, reverse=False):
        valu = s_common.hugenum(valu)
        async for item in self._liftHugeGe(liftby, s_common.hugeadd(valu, self.one), reverse=reverse):
            yield item

    async def _liftHugeLt(self, liftby, valu, reverse=False):
        valu = s_common.hugenum(valu)
        async for item in self._liftHugeLe(liftby, s_common.hugesub(valu, self.one), reverse=reverse):
            yield item

    async def _liftHugeGe(self, liftby, valu, reverse=False):
        minindx = self.getHugeIndx(valu)
        async for item in liftby.keyNidsByRange(minindx, self.fullbyts, reverse=reverse):
            yield item

    async def _liftHugeLe(self, liftby, valu, reverse=False):
        maxindx = self.getHugeIndx(valu)
        async for item in liftby.keyNidsByRange(self.zerobyts, maxindx, reverse=reverse):
            yield item

    async def _liftHugeRange(self, liftby, valu, reverse=False):
        minindx = self.getHugeIndx(valu[0])
        maxindx = self.getHugeIndx(valu[1])
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

class StorTypeFloat(StorType):
    FloatPacker = struct.Struct('>d')
    fpack = FloatPacker.pack
    FloatPackPosMax = FloatPacker.pack(math.inf)
    FloatPackPosMin = FloatPacker.pack(0.0)
    FloatPackNegMin = FloatPacker.pack(-math.inf)
    FloatPackNegMax = FloatPacker.pack(-0.0)

    def __init__(self, layr, stortype, size=8):
        '''
        Size reserved for later use
        '''
        assert size == 8

        StorType.__init__(self, layr, stortype)

        self.lifters.update({
            '=': self._liftFloatEq,
            '<': self._liftFloatLt,
            '>': self._liftFloatGt,
            '<=': self._liftFloatLe,
            '>=': self._liftFloatGe,
            'range=': self._liftFloatRange,
        })

    def indx(self, valu):
        return (self.fpack(valu),)

    def decodeIndx(self, bytz):
        return self.FloatPacker.unpack(bytz)[0]

    async def _liftFloatEq(self, liftby, valu, reverse=False):
        async for item in liftby.keyNidsByDups(self.fpack(valu), reverse=reverse):
            yield item

    async def _liftFloatGeCommon(self, liftby, valu, reverse=False):
        if math.isnan(valu):
            raise s_exc.NotANumberCompared()

        valupack = self.fpack(valu)

        if reverse:
            if math.copysign(1.0, valu) < 0.0:  # negative values and -0.0
                async for item in liftby.keyNidsByRange(self.FloatPackPosMin, self.FloatPackPosMax, reverse=True):
                    yield item
                async for item in liftby.keyNidsByRange(self.FloatPackNegMax, valupack):
                    yield item
            else:
                async for item in liftby.keyNidsByRange(valupack, self.FloatPackPosMax, reverse=True):
                    yield item

        else:
            if math.copysign(1.0, valu) < 0.0:  # negative values and -0.0
                async for item in liftby.keyNidsByRange(self.FloatPackNegMax, valupack, reverse=True):
                    yield item
                valupack = self.FloatPackPosMin

            async for item in liftby.keyNidsByRange(valupack, self.FloatPackPosMax):
                yield item

    async def _liftFloatGe(self, liftby, valu, reverse=False):
        async for item in self._liftFloatGeCommon(liftby, valu, reverse=reverse):
            yield item

    async def _liftFloatGt(self, liftby, valu, reverse=False):
        abrvlen = liftby.abrvlen
        valupack = self.fpack(valu)
        async for item in self._liftFloatGeCommon(liftby, valu, reverse=reverse):
            if item[0][abrvlen:] == valupack:
                continue
            yield item

    async def _liftFloatLeCommon(self, liftby, valu, reverse=False):
        if math.isnan(valu):
            raise s_exc.NotANumberCompared()

        valupack = self.fpack(valu)

        if reverse:
            if math.copysign(1.0, valu) > 0.0:
                async for item in liftby.keyNidsByRange(self.FloatPackPosMin, valupack, reverse=True):
                    yield item
                valupack = self.FloatPackNegMax

            async for item in liftby.keyNidsByRange(valupack, self.FloatPackNegMin):
                yield item
        else:
            if math.copysign(1.0, valu) > 0.0:
                async for item in liftby.keyNidsByRange(self.FloatPackNegMax, self.FloatPackNegMin, reverse=True):
                    yield item
                async for item in liftby.keyNidsByRange(self.FloatPackPosMin, valupack):
                    yield item
            else:
                async for item in liftby.keyNidsByRange(valupack, self.FloatPackNegMin, reverse=True):
                    yield item

    async def _liftFloatLe(self, liftby, valu, reverse=False):
        async for item in self._liftFloatLeCommon(liftby, valu, reverse=reverse):
            yield item

    async def _liftFloatLt(self, liftby, valu, reverse=False):
        abrvlen = liftby.abrvlen
        valupack = self.fpack(valu)
        async for item in self._liftFloatLeCommon(liftby, valu, reverse=reverse):
            if item[0][abrvlen:] == valupack:
                continue
            yield item

    async def _liftFloatRange(self, liftby, valu, reverse=False):
        valumin, valumax = valu

        if math.isnan(valumin) or math.isnan(valumax):
            raise s_exc.NotANumberCompared()

        assert valumin <= valumax

        pkeymin, pkeymax = (self.fpack(v) for v in valu)

        if math.copysign(1.0, valumin) > 0.0:
            # Entire range is nonnegative
            async for item in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):
                yield item
            return

        if math.copysign(1.0, valumax) < 0.0:  # negative values and -0.0
            # Entire range is negative
            async for item in liftby.keyNidsByRange(pkeymax, pkeymin, reverse=(not reverse)):
                yield item
            return

        if reverse:
            # Yield all values between max and 0
            async for item in liftby.keyNidsByRange(self.FloatPackPosMin, pkeymax, reverse=True):
                yield item

            # Yield all values between -0 and min
            async for item in liftby.keyNidsByRange(self.FloatPackNegMax, pkeymin):
                yield item

        else:
            # Yield all values between min and -0
            async for item in liftby.keyNidsByRange(self.FloatPackNegMax, pkeymin, reverse=True):
                yield item

            # Yield all values between 0 and max
            async for item in liftby.keyNidsByRange(self.FloatPackPosMin, pkeymax):
                yield item

class StorTypeGuid(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_GUID)
        self.lifters.update({
            '=': self._liftGuidEq,
            '^=': self._liftGuidPref,
        })

    async def _liftGuidPref(self, liftby, byts, reverse=False):
        # valu is already bytes of the guid prefix
        async for item in liftby.keyNidsByPref(byts, reverse=reverse):
            yield item

    async def _liftGuidEq(self, liftby, valu, reverse=False):
        indx = s_common.uhex(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    def indx(self, valu):
        return (s_common.uhex(valu),)

    def decodeIndx(self, bytz):
        return s_common.ehex(bytz)

class StorTypeTime(StorTypeInt):

    def __init__(self, layr):
        StorTypeInt.__init__(self, layr, STOR_TYPE_TIME, 8, True)
        self.unksize = 0x7fffffffffffffff
        self.futsize = 0x7ffffffffffffffe
        self.unkbyts = (self.unksize + self.offset).to_bytes(8, 'big')
        self.futbyts = (self.futsize + self.offset).to_bytes(8, 'big')
        self.lifters.update({
            '<': self._liftTimeLt,
            '>': self._liftTimeGt,
            '<=': self._liftTimeLe,
            '>=': self._liftTimeGe,
            '@=': self._liftAtIval,
        })

    # Ordered comparisons treat ongoing (*) as greater than any time, and never
    # match unknown (?) unless the query value is also ?.

    async def _liftTimeGt(self, liftby, valu, reverse=False):
        if valu >= self.futsize:
            return

        async for item in self._liftTimeGe(liftby, valu + 1, reverse=reverse):
            yield item

    async def _liftTimeGe(self, liftby, valu, reverse=False):
        if valu == self.unksize:
            async for item in self._liftIntEq(liftby, valu, reverse=reverse):
                yield item
            return

        minindx = max(valu + self.offset, 0).to_bytes(8, 'big')
        async for item in liftby.keyNidsByRange(minindx, self.futbyts, reverse=reverse):
            yield item

    async def _liftTimeLt(self, liftby, valu, reverse=False):
        if valu == self.unksize:
            return

        async for item in self._liftIntLe(liftby, valu - 1, reverse=reverse):
            yield item

    async def _liftTimeLe(self, liftby, valu, reverse=False):
        if valu == self.unksize:
            async for item in self._liftIntEq(liftby, valu, reverse=reverse):
                yield item
            return

        async for item in self._liftIntLe(liftby, valu, reverse=reverse):
            yield item

    def getVirtIndxVals(self, nid, form, prop, virt, isarray=False, poly=False):
        return ()

    def delVirtIndxVals(self, nid, form, prop, virt, isarray=False, poly=False):
        return

    def getTagPropVirtIndxVals(self, nid, form, tag, tagabrv, prop, virt):
        return ()

    def delTagPropVirtIndxVals(self, nid, form, tag, tagabrv, prop, virt):
        return

    async def _liftAtIval(self, liftby, valu, reverse=False):
        minindx = self.getIntIndx(valu[0])
        maxindx = self.getIntIndx(valu[1] - 1)
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

class StorTypeIval(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_IVAL)
        self.timetype = StorTypeTime(layr)

        self.unkdura = 0xffffffffffffffff
        self.futdura = 0xfffffffffffffffe
        self.maxdura = 0xfffffffffffffffd
        self.unkdurabyts = self.unkdura.to_bytes(8, 'big')
        self.futdurabyts = self.futdura.to_bytes(8, 'big')
        self.maxdurabyts = self.maxdura.to_bytes(8, 'big')

        # the lowest ongoing duration start index for a known min, just above the
        # one written for an ongoing ival with an unknown min, i.e. (?, *)
        self.minstrtbyts = (self.unkdura - (self.timetype.unksize + self.timetype.offset) + 1).to_bytes(8, 'big')

        self.lifters.update({
            '=': self._liftIvalEq,
            '@=': self._liftIvalAt,
            'min@=': self._liftIvalPartAt,
            'max@=': self._liftIvalPartAt,
            'duration=': self._liftIvalDurationEq,
            'duration<': self._liftIvalDurationLt,
            'duration>': self._liftIvalDurationGt,
            'duration<=': self._liftIvalDurationLe,
            'duration>=': self._liftIvalDurationGe,
        })

        for part in ('min', 'max'):
            self.lifters.update({
                f'{part}=': self._liftIvalPartEq,
                f'{part}<': self._liftIvalPartLt,
                f'{part}>': self._liftIvalPartGt,
                f'{part}<=': self._liftIvalPartLe,
                f'{part}>=': self._liftIvalPartGe,
            })

        self.propindx = {
            'min@=': IndxByPropIvalMin,
            'max@=': IndxByPropIvalMax,
        }

        self.tagpropindx = {
            'min@=': IndxByTagPropIvalMin,
            'max@=': IndxByTagPropIvalMax,
        }

        self.tagindx = {
            'min@=': IndxByTagIvalMin,
            'max@=': IndxByTagIvalMax
        }

        for cmpr in ('=', '<', '>', '<=', '>='):
            self.tagindx[f'min{cmpr}'] = IndxByTagIvalMin
            self.propindx[f'min{cmpr}'] = IndxByPropIvalMin
            self.tagpropindx[f'min{cmpr}'] = IndxByTagPropIvalMin

            self.tagindx[f'max{cmpr}'] = IndxByTagIvalMax
            self.propindx[f'max{cmpr}'] = IndxByPropIvalMax
            self.tagpropindx[f'max{cmpr}'] = IndxByTagPropIvalMax

            self.tagindx[f'duration{cmpr}'] = IndxByTagIvalDuration
            self.propindx[f'duration{cmpr}'] = IndxByPropIvalDuration
            self.tagpropindx[f'duration{cmpr}'] = IndxByTagPropIvalDuration

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxtype = self.propindx.get(cmpr, IndxByProp)
            indxby = indxtype(self.layr, form, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def indxByTagProp(self, form, tag, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxtype = self.tagpropindx.get(cmpr, IndxByTagProp)
            indxby = indxtype(self.layr, form, tag, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def indxByTag(self, tag, cmpr, valu, form=None, reverse=False):
        try:
            indxtype = self.tagindx.get(cmpr, IndxByTagIval)
            indxby = indxtype(self.layr, form, tag)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def _liftIvalEq(self, liftby, valu, reverse=False):
        indx = self.timetype.getIntIndx(valu[0]) + self.timetype.getIntIndx(valu[1])
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftIvalAt(self, liftby, valu, reverse=False):
        minindx = self.timetype.getIntIndx(valu[0])
        maxindx = self.timetype.getIntIndx(valu[1] - 1)

        pkeymin = self.timetype.zerobyts * 2
        pkeymax = maxindx + self.timetype.fullbyts

        async for lkey, nid in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):

            # check for non-overlap right
            if lkey[-8:] <= minindx:
                continue

            yield lkey, nid

    async def _liftIvalPartEq(self, liftby, valu, reverse=False):
        indx = self.timetype.getIntIndx(valu)
        async for item in liftby.keyNidsByPref(indx, reverse=reverse):
            yield item

    # Ordered comparisons of an ival min/max treat ongoing (*) as greater than
    # any time, and never match unknown (?) unless the query value is also ?.

    async def _liftIvalPartGt(self, liftby, valu, reverse=False):
        if valu >= self.timetype.futsize:
            return

        async for item in self._liftIvalPartGe(liftby, valu + 1, reverse=reverse):
            yield item

    async def _liftIvalPartGe(self, liftby, valu, reverse=False):
        if valu == self.timetype.unksize:
            async for item in self._liftIvalPartEq(liftby, valu, reverse=reverse):
                yield item
            return

        pkeymin = self.timetype.getIntIndx(max(valu, 0))
        pkeymax = self.timetype.futbyts
        async for item in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):
            yield item

    async def _liftIvalPartLt(self, liftby, valu, reverse=False):
        if valu == self.timetype.unksize:
            return

        async for item in self._liftIvalPartLe(liftby, valu - 1, reverse=reverse):
            yield item

    async def _liftIvalPartLe(self, liftby, valu, reverse=False):
        if valu == self.timetype.unksize:
            async for item in self._liftIvalPartEq(liftby, valu, reverse=reverse):
                yield item
            return

        maxv = min(valu, self.timetype.maxval)

        pkeymin = self.timetype.zerobyts
        pkeymax = self.timetype.getIntIndx(maxv)
        async for item in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):
            yield item

    async def _liftIvalPartAt(self, liftby, valu, reverse=False):
        pkeymin = self.timetype.getIntIndx(valu[0])
        pkeymax = self.timetype.getIntIndx(valu[1] - 1)
        async for item in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):
            yield item

    async def _liftIvalDurationEq(self, liftby, valu, reverse=False):
        norm, futstart = valu
        duraindx = norm.to_bytes(8, 'big')

        if futstart is not None:
            futindx = self.futdurabyts + (self.unkdura - (futstart + self.timetype.offset)).to_bytes(8, 'big')
            if reverse:
                indxs = (futindx, duraindx)
            else:
                indxs = (duraindx, futindx)
        else:
            indxs = (duraindx,)

        for indx in indxs:
            async for item in liftby.keyNidsByPref(indx, reverse=reverse):
                yield item

    async def _liftIvalDurationGt(self, liftby, valu, reverse=False):
        norm, futstart = valu
        if futstart is None:
            return

        async for item in self._liftIvalDurationGe(liftby, (norm + 1, futstart - 1), reverse=reverse):
            yield item

    async def _liftIvalDurationGe(self, liftby, valu, reverse=False):
        norm, futstart = valu

        if futstart is not None:
            duraindx = (norm.to_bytes(8, 'big'), self.maxdurabyts)

            strtindx = (self.unkdura - (futstart + self.timetype.offset)).to_bytes(8, 'big')
            futindx = (self.futdurabyts + strtindx, self.futdurabyts + self.unkdurabyts)
            if reverse:
                indxs = (futindx, duraindx)
            else:
                indxs = (duraindx, futindx)
        else:
            # If we got a >= ? or *, we're just going to get values = because > doesn't make sense.
            async for item in self._liftIvalDurationEq(liftby, valu, reverse=reverse):
                yield item
            return

        for (pkeymin, pkeymax) in indxs:
            async for item in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):
                yield item

    async def _liftIvalDurationLt(self, liftby, valu, reverse=False):
        norm, futstart = valu
        if futstart is None:
            return

        async for item in self._liftIvalDurationLe(liftby, (norm - 1, futstart + 1), reverse=reverse):
            yield item

    async def _liftIvalDurationLe(self, liftby, valu, reverse=False):
        norm, futstart = valu

        if futstart is not None:
            duraindx = (self.timetype.zerobyts, norm.to_bytes(8, 'big'))

            # an ongoing ival with an unknown min has no duration to compare
            strtindx = (self.unkdura - (futstart + self.timetype.offset)).to_bytes(8, 'big')
            futindx = (self.futdurabyts + self.minstrtbyts, self.futdurabyts + strtindx)
            if reverse:
                indxs = (futindx, duraindx)
            else:
                indxs = (duraindx, futindx)
        else:
            # If we got a <= ? or *, we're just going to get values = because < doesn't make sense.
            async for item in self._liftIvalDurationEq(liftby, valu, reverse=reverse):
                yield item
            return

        for (pkeymin, pkeymax) in indxs:
            async for item in liftby.keyNidsByRange(pkeymin, pkeymax, reverse=reverse):
                yield item

    def indx(self, valu):
        return (self.timetype.getIntIndx(valu[0]) + self.timetype.getIntIndx(valu[1]),)

    def decodeIndx(self, bytz):
        minv = self.timetype.decodeIndx(bytz[:8])
        maxv = self.timetype.decodeIndx(bytz[8:16])

        if maxv == self.timetype.futsize:
            return (minv, maxv, self.futdura)

        elif minv == self.timetype.unksize or maxv == self.timetype.unksize:
            return (minv, maxv, self.unkdura)

        return (minv, maxv, maxv - minv)

    def getDurationIndx(self, valu):

        if (dura := valu[2]) == self.unkdura:
            return self.unkdurabyts

        elif dura != self.futdura:
            return dura.to_bytes(8, 'big')

        return self.futdurabyts + (self.unkdura - (valu[0] + self.timetype.offset)).to_bytes(8, 'big')

    def getVirtIndxVals(self, nid, form, prop, virt, isarray=False, poly=False):
        return ()

    def delVirtIndxVals(self, nid, form, prop, virt, isarray=False, poly=False):
        return

    def getTagPropVirtIndxVals(self, nid, form, tag, tagabrv, prop, virt):
        return ()

    def delTagPropVirtIndxVals(self, nid, form, tag, tagabrv, prop, virt):
        return

class StorTypePriceRange(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_PRICERANGE)
        self.hugetype = StorTypeHugeNum(layr, STOR_TYPE_HUGENUM)

        self.zerobyts = self.hugetype.zerobyts
        self.fullbyts = self.hugetype.fullbyts

        # the reserved "unknown" sentinel (matches PriceRangeBase.unkprice). it
        # encodes to fullbyts (above every valid value) so ordered range lifts,
        # which cap at maxvalidbyts (the encoding of HUGE_MAX), exclude it.
        # (HUGE_MAX mirrors synapse.lib.types.hugemax; defined here to avoid
        # the types <-> layer import cycle.)
        self.unkprice = '?'
        self.unkbyts = self.fullbyts
        self.maxvalidbyts = self.hugetype.getHugeIndx(HUGE_MAX)

        self.lifters.update({
            '=': self._liftEq,
        })

        for part in ('min', 'start'):
            self.lifters.update({
                f'{part}=': self._liftPartEq,
                f'{part}<': self._liftPartLt,
                f'{part}>': self._liftPartGt,
                f'{part}<=': self._liftPartLe,
                f'{part}>=': self._liftPartGe,
            })

        for part in ('max', 'end', 'delta', 'rate'):
            self.lifters.update({
                f'{part}=': self._liftSideEq,
                f'{part}<': self._liftSideLt,
                f'{part}>': self._liftSideGt,
                f'{part}<=': self._liftSideLe,
                f'{part}>=': self._liftSideGe,
            })

        self.propindx = {}
        for part in ('min', 'start'):
            for cmpr in ('=', '<', '>', '<=', '>='):
                self.propindx[f'{part}{cmpr}'] = IndxByPropPriceRangeMin

        for cmpr in ('=', '<', '>', '<=', '>='):
            self.propindx[f'max{cmpr}'] = IndxByPropPriceRangeMax
            self.propindx[f'end{cmpr}'] = IndxByPropPriceRangeMax
            self.propindx[f'delta{cmpr}'] = IndxByPropPriceRangeDelta
            self.propindx[f'rate{cmpr}'] = IndxByPropPriceRangeRate

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxtype = self.propindx.get(cmpr, IndxByProp)
            indxby = indxtype(self.layr, form, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    def _priceIndx(self, valu):
        if valu == self.unkprice:
            return self.unkbyts

        return self.hugetype.getHugeIndx(valu)

    def indx(self, valu):
        return (self._priceIndx(valu[0]) + self._priceIndx(valu[1]),)

    def decodeIndx(self, bytz):
        return s_common.novalu  # pragma: no cover

    def getMaxIndx(self, valu):
        return self._priceIndx(valu[1])

    def getDeltaIndx(self, valu):
        return self._priceIndx(valu[2])

    def getRateIndx(self, valu):
        return self._priceIndx(valu[3])

    async def _liftEq(self, liftby, valu, reverse=False):
        indx = self._priceIndx(valu[0]) + self._priceIndx(valu[1])
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftPartEq(self, liftby, valu, reverse=False):
        indx = self.hugetype.getHugeIndx(valu)
        async for item in liftby.keyNidsByPref(indx, reverse=reverse):
            yield item

    async def _liftPartGt(self, liftby, valu, reverse=False):
        valu = s_common.hugeadd(s_common.hugenum(valu), self.hugetype.one)
        async for item in self._liftPartGe(liftby, valu, reverse=reverse):
            yield item

    async def _liftPartGe(self, liftby, valu, reverse=False):
        minindx = self.hugetype.getHugeIndx(valu)
        async for item in liftby.keyNidsByRange(minindx, self.maxvalidbyts, reverse=reverse):
            yield item

    async def _liftPartLt(self, liftby, valu, reverse=False):
        valu = s_common.hugesub(s_common.hugenum(valu), self.hugetype.one)
        async for item in self._liftPartLe(liftby, valu, reverse=reverse):
            yield item

    async def _liftPartLe(self, liftby, valu, reverse=False):
        maxindx = self.hugetype.getHugeIndx(valu)
        async for item in liftby.keyNidsByRange(self.zerobyts, maxindx, reverse=reverse):
            yield item

    async def _liftSideEq(self, liftby, valu, reverse=False):
        indx = self.hugetype.getHugeIndx(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftSideGt(self, liftby, valu, reverse=False):
        valu = s_common.hugeadd(s_common.hugenum(valu), self.hugetype.one)
        async for item in self._liftSideGe(liftby, valu, reverse=reverse):
            yield item

    async def _liftSideGe(self, liftby, valu, reverse=False):
        minindx = self.hugetype.getHugeIndx(valu)
        async for item in liftby.keyNidsByRange(minindx, self.maxvalidbyts, reverse=reverse):
            yield item

    async def _liftSideLt(self, liftby, valu, reverse=False):
        valu = s_common.hugesub(s_common.hugenum(valu), self.hugetype.one)
        async for item in self._liftSideLe(liftby, valu, reverse=reverse):
            yield item

    async def _liftSideLe(self, liftby, valu, reverse=False):
        maxindx = self.hugetype.getHugeIndx(valu)
        async for item in liftby.keyNidsByRange(self.zerobyts, maxindx, reverse=reverse):
            yield item

class StorTypeVers(StorTypeUtf8):
    '''
    Storage type for it:version. The primary value/index is a plain UTF8 string
    (inherited from StorTypeUtf8), so =, ~=, ^= behave exactly like a normal
    string. Ordered/range comparisons (>=, <=, range=) instead lift a coarse
    superset from a dedicated sortable-integer side index (INDX_VERS_INDEX,
    populated from the type's '_index' virt in _editPropSet/_editPropDel) and
    then refine each candidate against its real stored string via an opaque
    predicate supplied by the type -- so this layer never needs to know PEP 440
    or import packaging. (Similar in spirit to _liftUtf8Prefix / _liftRegx:
    coarse scan, then check the real sode value.)
    '''
    def __init__(self, layr):
        StorTypeUtf8.__init__(self, layr)
        self.stortype = STOR_TYPE_VERS

        # >, < are pre-widened to >=, <= by ItVersion.getStorCmprs before the
        # cmprval reaches the layer, so only these three need version handling.
        self.lifters.update({
            '>=': self._liftVersGe,
            '<=': self._liftVersLe,
            'range=': self._liftVersRange,
        })

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxby = IndxByPropVersIndex(self.layr, form, prop)
        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def _liftVers(self, liftby, minindx, maxindx, refine, reverse=False):
        async for lkey, nid in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            await asyncio.sleep(0)

            if (real := liftby.getNodeValu(nid)) is s_common.novalu:
                continue

            if await refine(real):
                yield lkey, nid

    async def _liftVersGe(self, liftby, valu, reverse=False):
        bound, refine = valu
        u128 = self.layr.stortypes[STOR_TYPE_U128]
        async for item in self._liftVers(liftby, u128.getIntIndx(bound), u128.fullbyts, refine, reverse=reverse):
            yield item

    async def _liftVersLe(self, liftby, valu, reverse=False):
        bound, refine = valu
        u128 = self.layr.stortypes[STOR_TYPE_U128]
        async for item in self._liftVers(liftby, u128.zerobyts, u128.getIntIndx(bound), refine, reverse=reverse):
            yield item

    async def _liftVersRange(self, liftby, valu, reverse=False):
        (minb, maxb), refine = valu
        u128 = self.layr.stortypes[STOR_TYPE_U128]
        async for item in self._liftVers(liftby, u128.getIntIndx(minb), u128.getIntIndx(maxb), refine, reverse=reverse):
            yield item

    def _versIndxKey(self, form, prop, virts):
        # the coarse sortable-int side-index row for it:version, encoded from the
        # type's internal '_index' virt (a (coarse_int, STOR_TYPE_U128) pair set
        # in _normPyStr). Non-PEP-440 strings never get an '_index', so they have
        # no side-index row and simply never match an ordered/range lift.
        if virts is None or (idxvalt := virts.get('_index')) is None:
            return None

        abrv = self.layr.core.setIndxAbrv(INDX_VERS_INDEX, form, prop)
        return abrv + self.layr.getStorIndx(idxvalt[1], idxvalt[0])[0]

    def getVirtIndxVals(self, nid, form, prop, virts, isarray=False, poly=False):
        # '_index' is skipped by the generic packer (name[0] == '_'), so handle
        # its dedicated side index here; any other (non-underscore) virt, e.g.
        # 'semver', still goes through the normal virtual index.
        kvpairs = list(super().getVirtIndxVals(nid, form, prop, virts, isarray=isarray, poly=poly))

        if (key := self._versIndxKey(form, prop, virts)) is not None:
            kvpairs.append((key, nid))

        return kvpairs

    def delVirtIndxVals(self, nid, form, prop, virts, isarray=False, poly=False):
        super().delVirtIndxVals(nid, form, prop, virts, isarray=isarray, poly=poly)

        if (key := self._versIndxKey(form, prop, virts)) is not None:
            self.layr.layrslab.delete(key, nid, db=self.layr.indxdb)

class StorTypeMsgp(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_MSGP)
        self.lifters.update({
            '=': self._liftMsgpEq,
            '~=': self._liftRegx,
        })

    async def _liftMsgpEq(self, liftby, valu, reverse=False):
        indx = s_common.buid(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    def indx(self, valu):
        return (s_common.buid(valu),)

class StorTypeComp(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_COMP)
        self.lifters.update({
            '=': self._liftCompEq,
            '~=': self._liftRegx,
        })

    def nidNorm(self, valu, stortypes=None):
        # Fold each (typename, fieldnorm) field through its real type's nidNorm.
        # The per-field stortypes come from the caller ("_stortypes" virt) during
        # edits so a value can be folded regardless of the current model. Non-edit
        # callers use the local model to resolve the stortype; attempting to lift
        # using an unknown type is invalid. A nested comp field's entry is itself
        # a stortypes sequence.
        norms = []
        for i, (typename, fieldnorm) in enumerate(valu):

            if stortypes is not None:
                realtype = stortypes[i]
            else:
                realtype = self.layr.core.model.reqType(typename).stortype

            if isinstance(realtype, (list, tuple)):
                norms.append((typename, self.nidNorm(fieldnorm, stortypes=realtype)))
            elif realtype == STOR_TYPE_COMP:
                norms.append((typename, self.nidNorm(fieldnorm)))
            else:
                norms.append((typename, self.layr.stortypes[realtype].nidNorm(fieldnorm)))

        return tuple(norms)

    def indx(self, valu, stortypes=None):
        return (s_common.buid(self.nidNorm(valu, stortypes=stortypes)),)

    async def _liftCompEq(self, liftby, valu, reverse=False):
        indx = s_common.buid(self.nidNorm(valu))
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

class StorTypeArray(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_ARRAY)
        self.sizetype = StorTypeInt(layr, STOR_TYPE_U32, 4, False)
        self.lifters.update({
            '=': self._liftArrayEq,
            '<': self.sizetype._liftIntLt,
            '>': self.sizetype._liftIntGt,
            '<=': self.sizetype._liftIntLe,
            '>=': self.sizetype._liftIntGe,
            'range=': self.sizetype._liftIntRange,
        })

        self.propindx = {
            'size': IndxByPropArraySize
        }

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxtype = IndxByPropArrayValu
            if virt:
                indxtype = self.propindx.get(virt, IndxByPropArrayValu)

            indxby = indxtype(self.layr, form, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    def nidNorm(self, valu, stortypes=None, elemvirts=None):
        # Fold each member through its stortype's nidNorm so the whole-array buid
        # preserves case folding (e.g. a text member), like StorTypeComp.nidNorm.
        # Order-preserving; canonical ordering is the norm layer's job (Array.getSortNorm).
        # Member stortypes come from the "_stortypes" virt (model-free, for edits) or the
        # model; a comp member's per-field stortypes ride along in "_elemvirts".
        norms = []
        for i, (typename, elemnorm) in enumerate(valu):

            if stortypes is not None:
                realtype = stortypes[i] & STOR_MASK_POLY
            else:
                realtype = self.layr.core.model.reqType(typename).stortype

            if realtype == STOR_TYPE_COMP:
                substypes = elemvirts[i].get('_stortypes') if elemvirts is not None else None
                norms.append((typename, self.layr.stortypes[STOR_TYPE_COMP].nidNorm(elemnorm, stortypes=substypes)))
            else:
                norms.append((typename, self.layr.stortypes[realtype].nidNorm(elemnorm)))

        return tuple(norms)

    def indx(self, valu, virts=None):
        stortypes = virts.get('_stortypes') if virts is not None else None
        elemvirts = virts.get('_elemvirts') if virts is not None else None
        return (len(valu).to_bytes(4, 'big') + s_common.buid(self.nidNorm(valu, stortypes=stortypes, elemvirts=elemvirts)),)

    async def _liftArrayEq(self, liftby, valu, reverse=False):
        async for item in liftby.keyNidsByDups(valu, reverse=reverse):
            yield item

class StorTypeNdef(StorType):

    # no longer in use, remove after 3.0.0 migration is no longer needed

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_NDEF)
        self.lifters |= {
            '=': self._liftNdefEq,
            'form=': self._liftNdefFormEq,
        }

    def indx(self, valu):
        formabrv = self.layr.core.setIndxAbrv(INDX_PROP, valu[0], None)
        return (formabrv + s_common.buid(valu),)

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxby = IndxByProp(self.layr, form, prop)
        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def indxByPropArray(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxby = IndxByPropArray(self.layr, form, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def _liftNdefEq(self, liftby, valu, reverse=False):
        try:
            formabrv = self.layr.core.getIndxAbrv(INDX_PROP, valu[0], None)
        except s_exc.NoSuchAbrv:
            return

        async for item in liftby.keyNidsByDups(formabrv + s_common.buid(valu), reverse=reverse):
            yield item

    async def _liftNdefFormEq(self, liftby, valu, reverse=False):
        try:
            formabrv = self.layr.core.getIndxAbrv(INDX_PROP, valu, None)
        except s_exc.NoSuchAbrv:
            return

        async for item in liftby.keyNidsByPref(formabrv, reverse=reverse):
            yield item

class StorTypePoly(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_POLY)
        self.lifters |= {
            'type=': self._liftTypeEq,
            'ndef=': self._liftNdefEq,
        }

    def indx(self, valu):
        realtype = self.layr.core.model.type(valu[0]).stortype
        typeabrv = self.layr.core.setIndxAbrv(INDX_PROP, valu[0], None)

        byts = self.layr.stortypes[realtype].indx(valu[1])[0]

        return (realtype.to_bytes(2, 'big') + typeabrv + byts,)

    def decodeIndx(self, bytz):
        realtype = int.from_bytes(bytz[:2], 'big')
        typename = self.layr.core.getAbrvIndx(bytz[2:10])[0]

        if (valu := self.layr.stortypes[realtype].decodeIndx(bytz[10:])) is s_common.novalu:
            return s_common.novalu

        # bool shares the U8 index with small ints
        if realtype == STOR_TYPE_U8 and (typ := self.layr.core.model.type(typename)) is not None and 'bool' in typ.types:
            valu = bool(valu)

        return (typename, valu)

    async def countByPropVirt(self, form, prop, cmpr, valu, virt, stortype, typenames, maxsize=None):
        '''
        Return the number of index rows a lift by a virtual prop of a polymorphic
        property selects, using the same index indxByProp() lifts from. A virtual
        prop lift scans every member type, so typenames names the member types
        whose slices of a per-type index are counted.
        '''
        realtype = stortype & STOR_MASK_POLY
        realstor = self.layr.stortypes[realtype]

        try:
            if realtype in (STOR_TYPE_IVAL, STOR_TYPE_PRICERANGE):
                indxtype = realstor.propindx.get(cmpr, IndxByProp)
                if issubclass(indxtype, IndxByPoly):
                    indxby = indxtype(self.layr, form, prop, typenames=typenames)
                else:
                    indxby = indxtype(self.layr, form, prop)
            else:
                indxby = IndxByPolyVirt(self.layr, form, prop, virt, realtype)

        except s_exc.NoSuchAbrv:
            return 0

        return await realstor.countBy(indxby, cmpr, valu, maxsize=maxsize)

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None, stortype=None):
        try:
            if (lift := self.lifters.get(cmpr)) is not None:
                indxby = IndxByProp(self.layr, form, prop)

                async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
                    yield item
            else:
                realtype = stortype & STOR_MASK_POLY

                if virt:
                    if realtype == STOR_TYPE_IVAL:
                        async for item in self.layr.stortypes[realtype].indxByProp(form, prop, cmpr, valu, reverse=reverse):
                            yield item
                        return
                    elif realtype == STOR_TYPE_PRICERANGE:
                        async for item in self.layr.stortypes[realtype].indxByProp(form, prop, cmpr, valu, reverse=reverse):
                            yield item
                        return
                    else:
                        indxby = IndxByPolyVirt(self.layr, form, prop, virt, realtype)
                else:
                    valu, typenames = valu

                    # it:version answers ordered/range comparisons on the bare
                    # value via StorTypeVers' dedicated side index; route those
                    # through its indxByProp (which builds the side-index
                    # IndxBy) rather than the main IndxByPoly index.
                    if realtype == STOR_TYPE_VERS and cmpr in ('>=', '<=', 'range='):
                        async for item in self.layr.stortypes[realtype].indxByProp(form, prop, cmpr, valu, reverse=reverse):
                            yield item
                        return

                    indxby = IndxByPoly(self.layr, form, prop, realtype, typenames=typenames)

                async for item in self.layr.stortypes[realtype].indxBy(indxby, cmpr, valu, reverse=reverse):
                    yield item

        except s_exc.NoSuchAbrv:
            return

    async def indxByPropArray(self, form, prop, cmpr, valu, reverse=False, virt=None, stortype=None):
        try:
            if (lift := self.lifters.get(cmpr)) is not None:
                indxby = IndxByPropArray(self.layr, form, prop)

                async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
                    yield item
            else:
                realtype = stortype & STOR_MASK_POLY
                if virt:
                    indxby = IndxByPolyVirt(self.layr, form, prop, virt, realtype)
                else:
                    valu, typenames = valu
                    indxby = IndxByPolyArray(self.layr, form, prop, realtype, typenames=typenames)

                async for item in self.layr.stortypes[realtype].indxBy(indxby, cmpr, valu, reverse=reverse):
                    yield item

        except s_exc.NoSuchAbrv:
            return

    async def _liftNdefEq(self, liftby, valu, reverse=False):
        typename, valu = valu
        try:
            typeabrv = self.layr.core.getIndxAbrv(INDX_PROP, typename, None)
        except s_exc.NoSuchAbrv:
            return

        tobj = self.layr.core.model.type(typename)
        stortype = tobj.stortype
        byts = self.layr.stortypes[stortype].indx(valu)[0]

        async for item in liftby.keyNidsByDups(stortype.to_bytes(2, 'big') + typeabrv + byts, reverse=reverse):
            yield item

    async def _liftTypeEq(self, liftby, valu, reverse=False):
        try:
            typeabrv = self.layr.core.getIndxAbrv(INDX_PROP, valu, None)
        except s_exc.NoSuchAbrv:
            return

        tobj = self.layr.core.model.type(valu)

        async for item in liftby.keyNidsByPref(tobj.stortype.to_bytes(2, 'big') + typeabrv, reverse=reverse):
            yield item

class StorTypeLatLon(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_LATLONG)

        self.scale = 10 ** 8
        self.latspace = 90 * 10 ** 8
        self.lonspace = 180 * 10 ** 8

        self.lifters.update({
            '=': self._liftLatLonEq,
            'near=': self._liftLatLonNear,
        })

    async def _liftLatLonEq(self, liftby, valu, reverse=False):
        indx = self._getLatLonIndx(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    async def _liftLatLonNear(self, liftby, valu, reverse=False):

        (lat, lon), dist = valu

        # latscale = (lat * self.scale) + self.latspace
        # lonscale = (lon * self.scale) + self.lonspace

        latmin, latmax, lonmin, lonmax = s_gis.bbox(lat, lon, dist)

        lonminindx = (round(lonmin * self.scale) + self.lonspace).to_bytes(5, 'big')
        lonmaxindx = (round(lonmax * self.scale) + self.lonspace).to_bytes(5, 'big')

        latminindx = (round(latmin * self.scale) + self.latspace).to_bytes(5, 'big')
        latmaxindx = (round(latmax * self.scale) + self.latspace).to_bytes(5, 'big')

        lonstrt = liftby.abrvlen
        latstrt = lonstrt + 5
        latstop = latstrt + 5

        # scan by lon range and down-select the results to matches.
        async for lkey, nid in liftby.keyNidsByRange(lonminindx, lonmaxindx, reverse=reverse):

            # lkey = <abrv> <lonindx> <latindx>

            # limit results to the bounding box before unpacking...
            latbyts = lkey[latstrt:latstop]

            if latbyts > latmaxindx:
                continue

            if latbyts < latminindx:
                continue

            lonbyts = lkey[lonstrt:latstrt]

            latvalu = (int.from_bytes(latbyts, 'big') - self.latspace) / self.scale
            lonvalu = (int.from_bytes(lonbyts, 'big') - self.lonspace) / self.scale

            if s_gis.haversine((lat, lon), (latvalu, lonvalu)) <= dist:
                yield lkey, nid

    def _getLatLonIndx(self, latlong):
        # yield index bytes in lon/lat order to allow cheap optimal indexing
        latindx = (round(latlong[0] * self.scale) + self.latspace).to_bytes(5, 'big')
        lonindx = (round(latlong[1] * self.scale) + self.lonspace).to_bytes(5, 'big')
        return lonindx + latindx

    def indx(self, valu):
        # yield index bytes in lon/lat order to allow cheap optimal indexing
        return (self._getLatLonIndx(valu),)

    def decodeIndx(self, bytz):
        lon = (int.from_bytes(bytz[:5], 'big') - self.lonspace) / self.scale
        lat = (int.from_bytes(bytz[5:], 'big') - self.latspace) / self.scale
        return (lat, lon)

class StorTypeIPAddr(StorType):

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_IPADDR)
        self.lifters.update({
            '=': self._liftAddrEq,
            '<': self._liftAddrLt,
            '>': self._liftAddrGt,
            '<=': self._liftAddrLe,
            '>=': self._liftAddrGe,
            'range=': self._liftAddrRange,
        })

        self.maxval = 2 ** 128 - 1

    async def _liftAddrEq(self, liftby, valu, reverse=False):
        indx = self._getIndxByts(valu)
        async for item in liftby.keyNidsByDups(indx, reverse=reverse):
            yield item

    def _getMaxIndx(self, valu):

        if valu[0] == 4:
            return b'\x04\xff\xff\xff\xff'

        return b'\x06\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff'

    def _getMinIndx(self, valu):

        if valu[0] == 4:
            return b'\x04\x00\x00\x00\x00'

        return b'\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'

    async def _liftAddrLe(self, liftby, valu, reverse=False):
        if valu[1] < 0:
            return

        minindx = self._getMinIndx(valu)
        maxindx = self._getIndxByts(valu)
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftAddrGe(self, liftby, valu, reverse=False):
        if valu[1] > self.maxval:
            return

        minindx = self._getIndxByts(valu)
        maxindx = self._getMaxIndx(valu)
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    async def _liftAddrLt(self, liftby, valu, reverse=False):
        async for item in self._liftAddrLe(liftby, (valu[0], valu[1] - 1), reverse=reverse):
            yield item

    async def _liftAddrGt(self, liftby, valu, reverse=False):
        async for item in self._liftAddrGe(liftby, (valu[0], valu[1] + 1), reverse=reverse):
            yield item

    async def _liftAddrRange(self, liftby, valu, reverse=False):

        minindx = self._getIndxByts(valu[0])
        maxindx = self._getIndxByts(valu[1])
        async for item in liftby.keyNidsByRange(minindx, maxindx, reverse=reverse):
            yield item

    def indx(self, valu):
        return (self._getIndxByts(valu),)

    def _getIndxByts(self, valu):

        if valu[0] == 4:
            return b'\x04' + valu[1].to_bytes(4, 'big')

        if valu[0] == 6:
            return b'\x06' + valu[1].to_bytes(16, 'big')

        mesg = f'Invalid STOR_TYPE_IPADDR: {valu}'
        raise s_exc.BadTypeValu(mesg=mesg)

    def decodeIndx(self, bytz):
        if bytz[0] == 4:
            return (4, int.from_bytes(bytz[1:], 'big'))
        return (6, int.from_bytes(bytz[1:], 'big'))

class StorTypeNodeProp(StorType):

    # no longer in use, remove after 3.0.0 migration is no longer needed

    def __init__(self, layr):
        StorType.__init__(self, layr, STOR_TYPE_NODEPROP)
        self.lifters |= {
            '=': self._liftNodePropEq,
            'prop=': self._liftNodePropNameEq,
        }

    def indx(self, valu):
        propabrv = self.layr.core.setIndxAbrv(INDX_NODEPROP, valu[0])
        return (propabrv + s_common.buid(valu),)

    async def indxByProp(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxby = IndxByProp(self.layr, form, prop)
        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def indxByPropArray(self, form, prop, cmpr, valu, reverse=False, virt=None):
        try:
            indxby = IndxByPropArray(self.layr, form, prop)
        except s_exc.NoSuchAbrv:
            return

        async for item in self.indxBy(indxby, cmpr, valu, reverse=reverse):
            yield item

    async def _liftNodePropEq(self, liftby, valu, reverse=False):
        try:
            propabrv = self.layr.core.getIndxAbrv(INDX_NODEPROP, valu[0])
        except s_exc.NoSuchAbrv:
            return

        async for item in liftby.keyNidsByDups(propabrv + s_common.buid(valu), reverse=reverse):
            yield item

    async def _liftNodePropNameEq(self, liftby, valu, reverse=False):
        try:
            propabrv = self.layr.core.getIndxAbrv(INDX_NODEPROP, valu)
        except s_exc.NoSuchAbrv:
            return

        async for item in liftby.keyNidsByPref(propabrv, reverse=reverse):
            yield item

class SodeEnvl:

    # envls are sort neutral, so a sort which falls back to one keeps whatever order the caller
    # already established. __eq__ tests the type rather than returning True because an
    # unconditional True would also make an envl equal to None and to any other object.
    __hash__ = object.__hash__

    # The generation this sode's edge counts were last read at, for a layer which
    # invalidates them by generation rather than by nid.
    n2gen = None

    def __init__(self, layriden, sode):
        self.layriden = layriden
        self.sode = sode

    def __eq__(self, envl): return isinstance(envl, SodeEnvl)
    def __lt__(self, envl): return False

class Layer(s_nexus.Pusher):
    '''
    The base class for a cortex layer.
    '''
    def __repr__(self):
        return f'Layer ({self.__class__.__name__}): {self.iden}'

    async def __anit__(self, core, layrinfo):

        self.core = core
        self.layrinfo = layrinfo

        self.addoffs = None  # The nexus log index where I was created
        self.deloffs = None  # The nexus log index where I was deleted
        self.isdeleted = False

        self.iden = layrinfo.get('iden')
        await s_nexus.Pusher.__anit__(self, self.iden, nexsroot=core.nexsroot, readonly=core.readonly)

        self.dirn = s_common.gendir(core.dirn, 'layers', self.iden)
        self.readonly = False

        self.growsize = self.layrinfo.get('growsize')

        # slim hooks to avoid async/fire
        self.nodeAddHook = None
        self.nodeDelHook = None

        path = s_common.genpath(self.dirn, 'layer_v2.lmdb')

        self.fresh = not os.path.exists(path)

        self.dirty = {}

        self.stortypes = [

            None,

            StorTypeUtf8(self),

            StorTypeInt(self, STOR_TYPE_U8, 1, False),
            StorTypeInt(self, STOR_TYPE_U16, 2, False),
            StorTypeInt(self, STOR_TYPE_U32, 4, False),
            StorTypeInt(self, STOR_TYPE_U64, 8, False),

            StorTypeInt(self, STOR_TYPE_I8, 1, True),
            StorTypeInt(self, STOR_TYPE_I16, 2, True),
            StorTypeInt(self, STOR_TYPE_I32, 4, True),
            StorTypeInt(self, STOR_TYPE_I64, 8, True),

            StorTypeGuid(self),
            StorTypeTime(self),
            StorTypeIval(self),
            StorTypeMsgp(self),
            StorTypeLatLon(self),

            StorTypeLoc(self),
            StorTypeTag(self),
            StorTypeFqdn(self),
            StorTypeIpv6(self),

            StorTypeInt(self, STOR_TYPE_U128, 16, False),
            StorTypeInt(self, STOR_TYPE_I128, 16, True),

            StorTypeTime(self),  # STOR_TYPE_MINTIME

            StorTypeFloat(self, STOR_TYPE_FLOAT64, 8),
            StorTypeHugeNum(self, STOR_TYPE_HUGENUM),

            StorTypeTime(self),  # STOR_TYPE_MAXTIME
            StorTypeNdef(self),
            StorTypeIPAddr(self),

            StorTypeArray(self),

            StorTypeNodeProp(self),

            StorTypePoly(self),

            StorTypeText(self),

            StorTypePriceRange(self),

            StorTypeComp(self),

            StorTypeVers(self),
        ]

        self.polytype = self.stortypes[STOR_TYPE_POLY]
        self.arraytype = self.stortypes[STOR_TYPE_ARRAY]

        self.timetype = self.stortypes[STOR_TYPE_TIME]
        self.ivaltype = self.stortypes[STOR_TYPE_IVAL]
        self.ivaltimetype = self.ivaltype.timetype

        self.pricerangetype = self.stortypes[STOR_TYPE_PRICERANGE]
        self.pricerangehugetype = self.pricerangetype.hugetype

        self.createdabrv = self.core.setIndxAbrv(INDX_VIRTUAL, None, None, 'created')
        self.updatedabrv = self.core.setIndxAbrv(INDX_VIRTUAL, None, None, 'updated')

        await self._initLayerStorage()

        self.editors = [
            self._editNodeAdd,
            self._editNodeDel,
            self._editPropSet,
            self._editPropDel,
            self._editTagSet,
            self._editTagDel,
            self._editTagPropSet,
            self._editTagPropDel,
            self._editNodeDataSet,
            self._editNodeDataDel,
            self._editNodeEdgeAdd,
            self._editNodeEdgeDel,
            self._editNodeTomb,
            self._editNodeTombDel,
            self._editPropTomb,
            self._editPropTombDel,
            self._editTagTomb,
            self._editTagTombDel,
            self._editTagPropTomb,
            self._editTagPropTombDel,
            self._editNodeDataTomb,
            self._editNodeDataTombDel,
            self._editNodeEdgeTomb,
            self._editNodeEdgeTombDel,
            self._editMetaSet,
        ]

        self.resolvers = [
            self._calcNodeAdd,
            self._calcNodeDel,
            self._calcPropSet,
            self._calcPropDel,
            self._calcTagSet,
            self._calcTagDel,
            self._calcTagPropSet,
            self._calcTagPropDel,
            self._calcNodeDataSet,
            self._calcNodeDataDel,
            self._calcNodeEdgeAdd,
            self._calcNodeEdgeDel,
            self._calcNodeTomb,
            self._calcNodeTombDel,
            self._calcPropTomb,
            self._calcPropTombDel,
            self._calcTagTomb,
            self._calcTagTombDel,
            self._calcTagPropTomb,
            self._calcTagPropTombDel,
            self._calcNodeDataTomb,
            self._calcNodeDataTombDel,
            self._calcNodeEdgeTomb,
            self._calcNodeEdgeTombDel,
            self._calcMetaSet,
        ]

        self.canrev = True
        self.ctorname = f'{self.__class__.__module__}.{self.__class__.__name__}'

        self.windows = set()

        self.nidcache = s_cache.LruDict(self._getNidCacheSize())
        self.weakcache = weakref.WeakValueDictionary()

        self.onfini(self._onLayrFini)

        # this must be last!
        self.readonly = layrinfo.get('readonly')

    def _getNidCacheSize(self):
        '''
        Resolve the NID cache size with priority: layer config > cortex conf > default.
        '''
        cachesize = self.layrinfo.get('cache:size')
        if cachesize is not None:
            return cachesize

        cachesize = self.core.conf.get('layers:cache:size')
        if cachesize is not None:
            return cachesize

        return NID_CACHE_SIZE

    def _reqNotReadOnly(self):
        if self.readonly and not self.core.migration:
            mesg = f'Layer {self.iden} is read only!'
            raise s_exc.IsReadOnly(mesg=mesg)

    async def verifyNidTag(self, nid, formname, tagname, tagvalu):
        abrv = self.core.getIndxAbrv(INDX_TAG, None, tagname)
        if not self.layrslab.hasdup(abrv, nid, db=self.indxdb):
            yield ('NoTagIndex', {'nid': nid, 'tag': tagname, 'valu': tagvalu})

        abrv = self.core.getIndxAbrv(INDX_TAG, formname, tagname)
        if not self.layrslab.hasdup(abrv, nid, db=self.indxdb):
            yield ('NoTagIndex', {'nid': nid, 'form': formname, 'tag': tagname, 'valu': tagvalu})

    def _testDelTagIndx(self, nid, form, tag):
        tagabrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        tagformabrv = self.core.setIndxAbrv(INDX_TAG, form, tag)
        self.layrslab.delete(tagabrv, nid, db=self.indxdb)
        self.layrslab.delete(tagformabrv, nid, db=self.indxdb)

    def _testDelPropIndx(self, nid, form, prop):
        sode = self._getStorNode(nid)
        storvalu, stortype, _ = sode['props'][prop]

        abrv = self.core.setIndxAbrv(INDX_PROP, form, prop)
        for indx in self.getStorIndx(stortype, storvalu):
            self.layrslab.delete(abrv + indx, nid, db=self.indxdb)

    def _testDelTagStor(self, nid, form, tag):
        sode = self._getStorNode(nid)
        sode['tags'].pop(tag, None)
        self.dirty[nid] = sode

    def _testDelPropStor(self, nid, form, prop):
        sode = self._getStorNode(nid)
        sode['props'].pop(prop, None)
        self.dirty[nid] = sode

    def _testDelFormValuStor(self, nid, form):
        sode = self._getStorNode(nid)
        sode['valu'] = None
        self.dirty[nid] = sode

    def _testAddPropIndx(self, nid, form, prop, valu):
        modlprop = self.core.model.prop(f'{form}:{prop}')
        abrv = self.core.setIndxAbrv(INDX_PROP, form, prop)
        for indx in self.getStorIndx(modlprop.type.stortype, valu):
            self.layrslab._put(abrv + indx, nid, db=self.indxdb)
            self.indxcounts.inc(abrv)

    def _testAddPropArrayIndx(self, nid, form, prop, valu):
        virts = None
        modlprop = self.core.model.prop(f'{form}:{prop}')

        if modlprop.type.getStorType(valu) == STOR_TYPE_POLYARRAY:
            ptyp = modlprop.type.arraytype
            virts = {'_stortypes': tuple(ptyp.getStorType(vval) for vval in valu)}

        abrv = self.core.setIndxAbrv(INDX_ARRAY, form, prop)
        for indx in self.getStorIndx(modlprop.type.stortype, valu, virts=virts):
            self.layrslab._put(abrv + indx, nid, db=self.indxdb)
            self.indxcounts.inc(abrv)

    def _testAddTagIndx(self, nid, form, tag):
        tagabrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        tagformabrv = self.core.setIndxAbrv(INDX_TAG, form, tag)
        self.layrslab._put(tagabrv, nid, db=self.indxdb)
        self.layrslab._put(tagformabrv, nid, db=self.indxdb)
        self.indxcounts.inc(tagabrv)
        self.indxcounts.inc(tagformabrv)

    def _testAddTagPropIndx(self, nid, form, tag, prop, valu):
        tabrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        pabrv = self.core.setIndxAbrv(INDX_TAGPROP, None, None, prop)
        tpabrv = self.core.setIndxAbrv(INDX_TAGPROP, None, tag, prop)
        ftpabrv = self.core.setIndxAbrv(INDX_TAGPROP, form, tag, prop)

        tagprop = self.core.model.tagprop(prop)
        for indx in self.stortypes[tagprop.type.stortype].indx(valu):
            self.layrslab._put(pabrv + indx + tabrv, nid, db=self.indxdb)
            self.layrslab._put(tpabrv + indx, nid, db=self.indxdb)
            self.layrslab._put(ftpabrv + indx, nid, db=self.indxdb)
            self.indxcounts.inc(pabrv)
            self.indxcounts.inc(tpabrv)
            self.indxcounts.inc(ftpabrv)

    async def verify(self, config=None):

        if config is None:
            config = {}

        defconf = None
        if config.get('scanall', True):
            defconf = {}

        scans = config.get('scans', {})

        tagsscan = scans.get('tagindex', defconf)
        if tagsscan is not None:
            async for error in self.verifyAllTags(tagsscan):
                yield error

        propscan = scans.get('propindex', defconf)
        if propscan is not None:
            async for error in self.verifyAllProps(propscan):
                yield error

        tagpropscan = scans.get('tagpropindex', defconf)
        if tagpropscan is not None:
            async for error in self.verifyAllTagProps(tagpropscan):
                yield error

        nodescan = scans.get('nodes', defconf)
        if nodescan is not None:
            async for error in self.verifyAllNids(nodescan):
                yield error

    async def verifyAllNids(self, scanconf=None):
        if scanconf is None:
            scanconf = {}

        async for nid, sode in self.getStorNodes():
            async for error in self.verifyByNid(nid, sode):
                yield error

    async def verifyAllTags(self, scanconf=None):

        if scanconf is None:
            scanconf = {}

        globs = None

        includes = scanconf.get('include', ())
        if includes:
            globs = s_cache.TagGlobs()
            for incname in includes:
                globs.add(incname, True)

        autofix = scanconf.get('autofix')
        if autofix not in (None, 'node', 'index'):
            mesg = f'invalid tag index autofix strategy "{autofix}"'
            raise s_exc.BadArg(mesg=mesg)

        for (form, name) in self.getTagIndexes():

            if globs is not None and not globs.get(name):
                continue

            async for error in self.verifyByTag(form, name, autofix=autofix):
                yield error

    async def verifyAllProps(self, scanconf=None):

        if scanconf is None:
            scanconf = {}

        autofix = scanconf.get('autofix')
        if autofix not in (None, 'index'):
            mesg = f'invalid prop index autofix strategy "{autofix}"'
            raise s_exc.BadArg(mesg=mesg)

        include = scanconf.get('include', None)

        for form, prop in self.getFormProps():

            if include is not None and (form, prop) not in include:
                continue

            async for error in self.verifyByProp(form, prop, autofix=autofix):
                yield error

        for form, prop in self.getArrayFormProps():

            if include is not None and (form, prop) not in include:
                continue

            async for error in self.verifyByPropArray(form, prop, autofix=autofix):
                yield error

    async def verifyAllTagProps(self, scanconf=None):

        if scanconf is None:
            scanconf = {}

        autofix = scanconf.get('autofix')
        if autofix not in (None, 'index'):
            mesg = f'invalid tagprop index autofix strategy "{autofix}"'
            raise s_exc.BadArg(mesg=mesg)

        include = scanconf.get('include', None)

        for form, tag, prop in self.getTagPropIndexes():

            if include is not None and prop not in include:
                continue

            async for error in self.verifyByTagProp(form, tag, prop, autofix=autofix):
                yield error

    async def verifyByTag(self, form, tag, autofix=None):
        tagabrv = self.core.getIndxAbrv(INDX_TAG, form, tag)

        async def tryfix(lkey, nid, form):
            if autofix == 'node':
                sode = self._genStorNode(nid)
                sode.setdefault('form', form)
                sode['tags'][tag] = (None, None, None)
                self.dirty[nid] = sode
            elif autofix == 'index':
                self.layrslab.delete(lkey, nid, db=self.indxdb)

        for lkey, nid in self.layrslab.scanByPref(tagabrv, db=self.indxdb):

            await asyncio.sleep(0)

            sode = self._getStorNode(nid)
            if not sode:
                await tryfix(lkey, nid, form)
                yield ('NoNodeForTagIndex', {'nid': s_common.ehex(nid), 'form': form, 'tag': tag})
                continue

            tags = sode.get('tags')
            if tags.get(tag) is None:
                await tryfix(lkey, nid, form)
                yield ('NoTagForTagIndex', {'nid': s_common.ehex(nid), 'form': form, 'tag': tag})
                continue

    async def verifyByProp(self, form, prop, autofix=None):

        abrv = self.core.getIndxAbrv(INDX_PROP, form, prop)

        async def tryfix(lkey, nid):
            if autofix == 'index':
                self.layrslab.delete(lkey, nid, db=self.indxdb)

        for lkey, nid in self.layrslab.scanByPref(abrv, db=self.indxdb):

            await asyncio.sleep(0)

            indx = lkey[len(abrv):]

            sode = self._getStorNode(nid)
            if not sode:
                await tryfix(lkey, nid)
                yield ('NoNodeForPropIndex', {'nid': s_common.ehex(nid), 'form': form, 'prop': prop, 'indx': indx})
                continue

            if prop is not None:
                props = sode.get('props')
                if props is None:
                    await tryfix(lkey, nid)
                    yield ('NoValuForPropIndex', {'nid': s_common.ehex(nid), 'form': form, 'prop': prop, 'indx': indx})
                    continue

                valu = props.get(prop)
                if valu is None:
                    await tryfix(lkey, nid)
                    yield ('NoValuForPropIndex', {'nid': s_common.ehex(nid), 'form': form, 'prop': prop, 'indx': indx})
                    continue
            else:
                valu = sode.get('valu')
                if valu is None:
                    await tryfix(lkey, nid)
                    yield ('NoValuForPropIndex', {'nid': s_common.ehex(nid), 'form': form, 'prop': prop, 'indx': indx})
                    continue

            propvalu, stortype, _ = valu
            if stortype & STOR_FLAG_ARRAY:
                stortype = STOR_TYPE_ARRAY

            try:
                for indx in self.getStorIndx(stortype, propvalu):
                    if abrv + indx == lkey:
                        break
                else:
                    await tryfix(lkey, nid)
                    yield ('SpurPropKeyForIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                   'prop': prop, 'indx': indx})

            except IndexError:
                await tryfix(lkey, nid)
                yield ('NoStorTypeForProp', {'nid': s_common.ehex(nid), 'form': form, 'prop': prop,
                                             'stortype': stortype})

    async def verifyByPropArray(self, form, prop, autofix=None):

        abrv = self.core.getIndxAbrv(INDX_ARRAY, form, prop)

        async def tryfix(lkey, nid):
            if autofix == 'index':
                self.layrslab.delete(lkey, nid, db=self.indxdb)

        for lkey, nid in self.layrslab.scanByPref(abrv, db=self.indxdb):

            await asyncio.sleep(0)

            indx = lkey[len(abrv):]

            sode = self._getStorNode(nid)
            if not sode:
                await tryfix(lkey, nid)
                yield ('NoNodeForPropArrayIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                   'prop': prop, 'indx': indx})
                continue

            props = sode.get('props')
            if props is None:
                await tryfix(lkey, nid)
                yield ('NoValuForPropArrayIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                   'prop': prop, 'indx': indx})
                continue

            valu = props.get(prop)
            if valu is None:
                await tryfix(lkey, nid)
                yield ('NoValuForPropArrayIndex', {'nid': s_common.ehex(nid),
                                                   'form': form, 'prop': prop, 'indx': indx})
                continue

            propvalu, stortype, virts = valu

            try:
                for indx in self.getStorIndx(stortype, propvalu, virts=virts):
                    if abrv + indx == lkey:
                        break
                else:
                    await tryfix(lkey, nid)
                    yield ('SpurPropArrayKeyForIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                        'prop': prop, 'indx': indx})

            except IndexError:
                await tryfix(lkey, nid)
                yield ('NoStorTypeForPropArray', {'nid': s_common.ehex(nid), 'form': form,
                                                  'prop': prop, 'stortype': stortype})

    async def verifyByTagProp(self, form, tag, prop, autofix=None):

        abrv = self.core.getIndxAbrv(INDX_TAGPROP, form, tag, prop)
        abrvlen = len(abrv)

        indxtag = False
        if tag is None:
            indxtag = True

        async def tryfix(lkey, nid):
            if autofix == 'index':
                self.layrslab.delete(lkey, nid, db=self.indxdb)

        for lkey, nid in self.layrslab.scanByPref(abrv, db=self.indxdb):

            await asyncio.sleep(0)

            if indxtag:
                indx = lkey[abrvlen:-abrvlen]
                tag = self.core.getAbrvIndx(lkey[-abrvlen:])[1]
            else:
                indx = lkey[abrvlen:]

            sode = self._getStorNode(nid)
            if not sode:
                await tryfix(lkey, nid)
                yield ('NoNodeForTagPropIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                 'tag': tag, 'prop': prop, 'indx': indx})
                continue

            tags = sode.get('tagprops')
            if tags is None:
                yield ('NoPropForTagPropIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                 'tag': tag, 'prop': prop, 'indx': indx})
                continue

            props = tags.get(tag)
            if props is None:
                await tryfix(lkey, nid)
                yield ('NoPropForTagPropIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                 'tag': tag, 'prop': prop, 'indx': indx})
                continue

            valu = props.get(prop)
            if valu is None:
                await tryfix(lkey, nid)
                yield ('NoValuForTagPropIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                 'tag': tag, 'prop': prop, 'indx': indx})
                continue

            propvalu, stortype, virts = valu

            try:
                for indx in self.stortypes[stortype].indx(propvalu):
                    if abrv + indx == lkey:
                        break
                else:
                    await tryfix(lkey, nid)
                    yield ('SpurTagPropKeyForIndex', {'nid': s_common.ehex(nid), 'form': form,
                                                      'tag': tag, 'prop': prop, 'indx': indx})
            except IndexError:
                await tryfix(lkey, nid)
                yield ('NoStorTypeForTagProp', {'nid': s_common.ehex(nid), 'form': form,
                                                'tag': tag, 'prop': prop, 'stortype': stortype})

    async def verifyByNid(self, nid, sode):

        await asyncio.sleep(0)

        form = sode.get('form')
        stortags = sode.get('tags')
        if stortags:
            for tagname, storvalu in stortags.items():
                async for error in self.verifyNidTag(nid, form, tagname, storvalu):
                    yield error

        storprops = sode.get('props')
        if storprops:
            for propname, (storvalu, stortype, _) in storprops.items():

                # TODO: we dont support verifying array property indexes just yet...
                if stortype & STOR_FLAG_ARRAY:
                    continue

                try:
                    if stortype & STOR_FLAG_POLY:
                        indxby = IndxByPoly(self, form, propname, stortype & STOR_MASK_POLY)
                    else:
                        indxby = IndxByProp(self, form, propname)

                    for indx in self.getStorIndx(stortype, storvalu):
                        if not indxby.hasIndxNid(indx, nid):
                            yield ('NoPropIndex', {'prop': propname, 'valu': storvalu})
                except IndexError as e:
                    yield ('NoStorTypeForProp', {'nid': s_common.ehex(nid), 'form': form, 'prop': propname,
                                                 'stortype': stortype})

    async def pack(self):
        ret = deepcopy(self.layrinfo)
        ret['totalsize'] = await self.getLayerSize()
        return ret

    async def iterWipeNodeEdits(self):

        await self._saveDirtySodes()

        async for nid, sode in self.getStorNodes():

            edits = []
            async for abrv, n2nid, tomb in self.iterNodeEdgesN1(nid):
                verb = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_EDGE_TOMB_DEL, (verb, s_common.int64un(n2nid))))
                else:
                    edits.append((EDIT_EDGE_DEL, (verb, s_common.int64un(n2nid))))

            async for abrv, valu, tomb in self.iterNodeData(nid):
                prop = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_NODEDATA_TOMB_DEL, (prop,)))
                else:
                    edits.append((EDIT_NODEDATA_DEL, (prop,)))

            for tag, propdict in sode.get('tagprops', {}).items():
                for prop, (valu, stortype, virts) in propdict.items():
                    edits.append((EDIT_TAGPROP_DEL, (tag, prop)))

            for tag, propdict in sode.get('antitagprops', {}).items():
                for prop  in propdict.keys():
                    edits.append((EDIT_TAGPROP_TOMB_DEL, (tag, prop)))

            for tag, tagv in sode.get('tags', {}).items():
                edits.append((EDIT_TAG_DEL, (tag,)))

            for tag in sode.get('antitags', {}).keys():
                edits.append((EDIT_TAG_TOMB_DEL, (tag,)))

            for prop, (valu, stortype, virts) in sode.get('props', {}).items():
                edits.append((EDIT_PROP_DEL, (prop,)))

            for prop in sode.get('antiprops', {}).keys():
                edits.append((EDIT_PROP_TOMB_DEL, (prop,)))

            valu = sode.get('valu')
            if valu is not None:
                edits.append((EDIT_NODE_DEL, ()))
            elif sode.get('antivalu') is not None:
                edits.append((EDIT_NODE_TOMB_DEL, ()))

            if (form := sode.get('form')) is None:
                ndef = self.core.getNidNdef(nid)
                form = ndef[0]

            yield (s_common.int64un(nid), form, edits)

    async def clone(self, newdirn):
        '''
        Copy the contents of this layer to a new layer
        '''
        for root, dnames, fnames in os.walk(self.dirn, topdown=True):

            relpath = os.path.relpath(root, start=self.dirn)

            for name in list(dnames):

                relname = os.path.join(relpath, name)

                srcpath = s_common.genpath(root, name)
                dstpath = s_common.genpath(newdirn, relname)

                if srcpath in s_lmdbslab.Slab.allslabs:
                    slab = s_lmdbslab.Slab.allslabs[srcpath]
                    await slab.copyslab(dstpath)

                    dnames.remove(name)
                    continue

                s_common.gendir(dstpath)

            for name in fnames:

                srcpath = s_common.genpath(root, name)
                # skip unix sockets etc...
                if not os.path.isfile(srcpath):
                    continue

                dstpath = s_common.genpath(newdirn, relpath, name)
                shutil.copy(srcpath, dstpath)

    async def _initSlabs(self, slabopts):

        otherslabopts = {
            **slabopts,
            'readahead': False,   # less-used slabs don't need readahead
        }

        path = s_common.genpath(self.dirn, 'layer_v2.lmdb')
        nodedatapath = s_common.genpath(self.dirn, 'nodedata.lmdb')

        self.layrslab = await s_lmdbslab.Slab.anit(path, **slabopts)
        self.dataslab = await s_lmdbslab.Slab.anit(nodedatapath, **otherslabopts)

        self.editindx = await self.layrslab.getHotCount('edit:indx')

        if self.fresh:
            self.editindx.set('edit:indx', -1)

        self.lastindx = self.editindx.get('edit:indx')
        self.lastedittime = self.editindx.get('edit:time', defv=None)

        self.bynid = self.layrslab.initdb('bynid')

        self.indxdb = self.layrslab.initdb('indx', dupsort=True, dupfixed=True)

        self.edgen1abrv = self.core.setIndxAbrv(INDX_EDGE_N1)
        self.edgen2abrv = self.core.setIndxAbrv(INDX_EDGE_N2)

        self.indxcounts = await self.layrslab.getLruHotCount('indxcounts')

        self.nodedata = self.dataslab.initdb('nodedata')
        self.dataname = self.dataslab.initdb('dataname', dupsort=True, dupfixed=True)

    async def _initLayerStorage(self):

        slabopts = {
            'readahead': s_common.envbool('SYNDEV_CORTEX_LAYER_READAHEAD', 'true'),
            # these slabs hold what the layer's nexus handlers write, so they are
            # committed per transaction rather than by the timed pulse
            'commitpulse': False,
        }

        if self.core.readonly:
            slabopts['readonly'] = True

        if self.growsize is not None:
            slabopts['growsize'] = self.growsize

        await self._initSlabs(slabopts)

        self.layrslab.addResizeCallback(self.core.checkFreeSpace)
        self.dataslab.addResizeCallback(self.core.checkFreeSpace)

        self.onfini(self.layrslab)
        self.onfini(self.dataslab)

    async def getLayerSize(self):
        '''
        Get the total storage size for the layer.
        '''
        realsize, _ = s_common.getDirSize(self.dirn)
        return realsize

    async def setLayerInfo(self, name, valu):
        if name != 'readonly':
            self._reqNotReadOnly()

        return await self._push('layer:set', name, valu)

    @s_nexus.Pusher.onPush('layer:set')
    async def _setLayerInfo(self, name, valu):
        '''
        Set a mutable layer property.
        '''
        if name not in ('name', 'desc', 'cache:size', 'readonly'):
            mesg = f'{name} is not a valid layer info key'
            raise s_exc.BadOptValu(mesg=mesg)

        if name == 'cache:size':
            valu = int(valu)
            if valu < 1:
                mesg = 'cache:size must be >= 1'
                raise s_exc.BadOptValu(mesg=mesg)

            self.nidcache = s_cache.LruDict(valu)

        elif name == 'readonly':
            valu = bool(valu)
            self.readonly = valu

        # TODO when we can set more props, we may need to parse values.
        if valu is None:
            self.layrinfo.pop(name, None)
        else:
            self.layrinfo[name] = valu

        # layerdefs is shared read-through on a readonly cortex (the leader
        # already committed the change); keep the in-memory layrinfo update above.
        if not self.core.readonly:
            self.core.layerdefs.set(self.iden, self.layrinfo)

        await self.core.feedBeholder('layer:set', {'iden': self.iden, 'name': name, 'valu': valu}, gates=[self.iden])
        return valu

    async def stat(self):
        ret = {**self.layrslab.statinfo(),
               }
        return ret

    async def _onLayrFini(self):
        [(await wind.fini()) for wind in tuple(self.windows)]

    async def getFormCounts(self):
        formcounts = {}

        for byts, abrv in self.core.indxabrv.iterByPref(INDX_PROP):
            (form, prop) = s_msgpack.un(byts[2:])

            if prop is None and (valu := self.indxcounts.get(abrv)) > 0:
                formcounts[form] = valu

        return formcounts

    def getFormProps(self):
        for byts, abrv in self.core.indxabrv.iterByPref(INDX_PROP):
            if self.indxcounts.get(abrv) > 0:
                yield s_msgpack.un(byts[2:])

    def getArrayFormProps(self):
        for byts, abrv in self.core.indxabrv.iterByPref(INDX_ARRAY):
            if self.indxcounts.get(abrv) > 0:
                yield s_msgpack.un(byts[2:])

    def getTagIndexes(self):
        for byts, abrv in self.core.indxabrv.iterByPref(INDX_TAG):
            if self.indxcounts.get(abrv) > 0:
                yield s_msgpack.un(byts[2:])

    def getTagPropIndexes(self):
        for byts, abrv in self.core.indxabrv.iterByPref(INDX_TAGPROP):
            if self.indxcounts.get(abrv) > 0:
                yield s_msgpack.un(byts[2:])

    def getTagProps(self):
        for form, tag, prop in self.getTagPropIndexes():
            if form is None and tag is not None:
                yield tag, prop

    async def _saveDirtySodes(self):

        if not self.dirty:
            return

        # flush any dirty storage nodes before the commit
        kvlist = []

        for nid, sode in self.dirty.items():
            self.nidcache[nid] = sode
            kvlist.append((nid, s_msgpack.en(sode)))

        self.layrslab._putmulti(kvlist, db=self.bynid)
        self.dirty.clear()

    def getStorNodeCount(self):
        info = self.layrslab.stat(db=self.bynid)
        return info.get('entries', 0)

    def _getStorNode(self, nid):
        '''
        Return the storage node for the given nid.
        '''
        # check the dirty nodes first
        sode = self.dirty.get(nid)
        if sode is not None:
            return sode

        sode = self.nidcache.get(nid)
        if sode is not None:
            return sode

        envl = self.weakcache.get(nid)
        if envl is not None:
            return envl.sode

        byts = self.layrslab.get(nid, db=self.bynid)
        if byts is None:
            return None

        sode = collections.defaultdict(dict)
        sode |= s_msgpack.un(byts)

        self.nidcache[nid] = sode

        return sode

    def genStorNodeRef(self, nid):

        envl = self.weakcache.get(nid)
        if envl is not None:
            return envl

        envl = SodeEnvl(self.iden, self._genStorNode(nid))

        self.weakcache[nid] = envl
        return envl

    def _genStorNode(self, nid):
        # get or create the storage node. this returns the *actual* storage node

        sode = self._getStorNode(nid)
        if sode is not None:
            return sode

        sode = collections.defaultdict(dict)
        self.nidcache[nid] = sode

        return sode

    async def getTagCount(self, tagname, formname=None):
        '''
        Return the number of tag rows in the layer for the given tag/form.
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_TAG, formname, tagname)
        except s_exc.NoSuchAbrv:
            return 0

        return self.indxcounts.get(abrv, 0)

    def getPropCount(self, formname, propname=None):
        '''
        Return the number of property rows in the layer for the given form/prop.
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_PROP, formname, propname)
        except s_exc.NoSuchAbrv:
            return 0

        return self.indxcounts.get(abrv, 0)

    async def countByPropVirt(self, form, prop, cmprvals, virt, typenames, maxsize=None):
        '''
        Return the number of index rows a liftByPropValu() by a virtual prop of a
        polymorphic property with the same arguments would yield. typenames names
        the property's member types. A count which reaches maxsize may stop there.
        '''
        count = 0
        for cmpr, valu, kind in cmprvals:
            size = None if maxsize is None else maxsize - count
            count += await self.polytype.countByPropVirt(form, prop, cmpr, valu, virt, kind, typenames, maxsize=size)

        return count

    def getPropValuCount(self, formname, propname, stortype, valu):
        try:
            abrv = self.core.getIndxAbrv(INDX_PROP, formname, propname)
        except s_exc.NoSuchAbrv:
            return 0

        if stortype & 0x8000:
            stortype = STOR_TYPE_ARRAY

        count = 0
        for indx in self.getStorIndx(stortype, valu):
            count += self.layrslab.count(abrv + indx, db=self.indxdb)

        return count

    async def getPropPrefCount(self, formname, propname, stortype, valu, maxsize=None):
        '''
        Return the number of property rows in the layer whose value has the given prefix, counted
        directly from the property index via slab.countByPref (no node reads).
        '''
        # only the plain string stortypes have a ^= lift that scans keyNidsByPref(indx(valu)), so the
        # prefix bytes are exactly indx(valu)[0]. types with bespoke ^= semantics (fqdn, ipaddr, ...)
        # are not supported. array/polyarray stortypes are intentionally excluded as well: a prefix
        # over an array as a whole is not meaningful (an array holds many values with no single value
        # to match), so we reject it rather than guess at per-element semantics.
        if stortype not in (STOR_TYPE_UTF8, STOR_TYPE_TEXT):
            mesg = f'Prefix counting is not supported for stortype {stortype}.'
            raise s_exc.BadArg(mesg=mesg)

        try:
            abrv = self.core.getIndxAbrv(INDX_PROP, formname, propname)
        except s_exc.NoSuchAbrv:
            return 0

        # valu has already been through the type's getStorCmprs (normForLift), so index it directly
        prefindx = self.stortypes[stortype].indx(valu)[0]
        return await self.layrslab.countByPref(abrv + prefindx, db=self.indxdb, maxsize=maxsize)

    async def getPolyPropPrefCount(self, formname, propname, stortype, typenames, valu, maxsize=None):
        '''
        Prefix row count for a polymorphic property, restricted to the given member type names and
        the given (string) member stortype, summed over each member type via slab.countByPref.
        '''
        # as in getPropPrefCount, only plain string member stortypes support a prefix scan; poly
        # members with bespoke ^= semantics and polyarray members (a prefix over an array as a whole
        # is not meaningful) are intentionally rejected rather than guessed at.
        if stortype not in (STOR_TYPE_UTF8, STOR_TYPE_TEXT):
            mesg = f'Prefix counting is not supported for poly member stortype {stortype}.'
            raise s_exc.BadArg(mesg=mesg)

        try:
            indxby = IndxByPoly(self, formname, propname, stortype, typenames=typenames)
        except s_exc.NoSuchAbrv:
            return 0

        # valu has already been through the type's getStorCmprs (normForLift), so index it directly
        prefindx = self.stortypes[stortype].indx(valu)[0]
        return await indxby.countByPref(prefindx, maxsize=maxsize)

    def getPolyPropTypeCount(self, formname, propname, stortype, typenames):
        '''
        Count the property rows of a polymorphic property whose value is one of the given member
        type names, summed from the per-member-type row counts maintained on poly prop edits (see
        _editPropSet / _editPropDel). `stortype` is the member type's stortype (the poly index keys
        each member by its stortype).
        '''
        try:
            indxby = IndxByPoly(self, formname, propname, stortype, typenames=typenames)
        except s_exc.NoSuchAbrv:
            return 0

        # indxby.abrv is <propabrv><stortype>; add each requested member type's abrv to read the
        # row count maintained for that (prop, member type) slice
        count = 0
        for typeabrv in indxby.typeabrvs:
            count += self.indxcounts.get(indxby.abrv + typeabrv, 0)

        return count

    def getPropArrayCount(self, formname, propname=None):
        '''
        Return the number of invidiual value rows in the layer for the given array form/prop.
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_ARRAY, formname, propname)
        except s_exc.NoSuchAbrv:
            return 0

        return self.indxcounts.get(abrv, 0)

    def getPropArrayValuCount(self, formname, propname, stortype, valu):
        try:
            abrv = self.core.getIndxAbrv(INDX_ARRAY, formname, propname)
        except s_exc.NoSuchAbrv:
            return 0

        count = 0
        for indx in self.getStorIndx(stortype, valu):
            count += self.layrslab.count(abrv + indx, db=self.indxdb)

        return count

    async def getTagPropCount(self, form, tag, prop):
        '''
        Return the number of property rows in the layer for the given form/tag/prop.
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_TAGPROP, form, tag, prop)
        except s_exc.NoSuchAbrv:
            return 0

        return self.indxcounts.get(abrv, 0)

    def getTagPropValuCount(self, form, tag, prop, stortype, valu):
        try:
            abrv = self.core.getIndxAbrv(INDX_TAGPROP, form, tag, prop)
        except s_exc.NoSuchAbrv:
            return 0

        count = 0
        for indx in self.getStorIndx(stortype, valu):
            count += self.layrslab.count(abrv + indx, db=self.indxdb)

        return count

    def getEdgeVerbCount(self, verb, n1form=None, n2form=None):
        '''
        Return the number of edges in the layer with a specific verb and optional
        N1 form and/or N2 form.
        '''
        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)

            if n1form is not None:
                n1abrv = self.core.getIndxAbrv(INDX_FORM, n1form)

            if n2form is not None:
                n2abrv = self.core.getIndxAbrv(INDX_FORM, n2form)

        except s_exc.NoSuchAbrv:
            return 0

        if n1form is None:
            if n2form is None:
                return self.indxcounts.get(vabrv, 0)
            else:
                return self.indxcounts.get(INDX_EDGE_N2 + n2abrv + vabrv, 0)
        else:
            return self.indxcounts.get(INDX_EDGE_N1 + n1abrv + vabrv, 0)

        return self.indxcounts.get(INDX_EDGE_N1N2 + n1abrv + vabrv + n2abrv, 0)

    async def iterPropValues(self, formname, propname, stortype):
        try:
            abrv = self.core.getIndxAbrv(INDX_PROP, formname, propname)
        except s_exc.NoSuchAbrv:
            return

        if stortype & 0x8000:
            stortype = STOR_TYPE_ARRAY

        stor = self.stortypes[stortype]
        abrvlen = len(abrv)

        async for lkey in s_coro.pause(self.layrslab.scanKeysByPref(abrv, db=self.indxdb, nodup=True)):

            indx = lkey[abrvlen:]
            valu = stor.decodeIndx(indx)
            if valu is not s_common.novalu:
                yield indx, valu
                continue

            nid = self.layrslab.get(lkey, db=self.indxdb)
            if nid is not None:
                sode = self._getStorNode(nid)
                if sode is not None:
                    if propname is None:
                        valt = sode.get('valu')
                    else:
                        valt = sode['props'].get(propname)

                    if valt is not None:
                        yield indx, valt[0]

    async def iterPropValuesWithCmpr(self, form, prop, cmprvals, array=False):

        try:
            if array:
                indxby = IndxByPropArrayKeys(self, form, prop)
            else:
                indxby = IndxByPropKeys(self, form, prop)
        except s_exc.NoSuchAbrv:
            return

        for cmpr, valu, kind in cmprvals:

            if kind & STOR_FLAG_POLY:
                kind = kind & STOR_MASK_POLY
                valu, typenames = valu
                if array:
                    indxby = IndxByPolyArrayKeys(self, form, prop, kind, typenames=typenames)
                else:
                    indxby = IndxByPolyKeys(self, form, prop, kind, typenames=typenames)
                realtype = self.polytype
                styp = self.stortypes[kind]
                abrvlen = indxby.abrvlen - 10
            else:
                styp = realtype = self.stortypes[kind]
                abrvlen = indxby.abrvlen

            if (func := styp.lifters.get(cmpr)) is None:
                raise s_exc.NoSuchCmpr(cmpr=cmpr)

            async for lkey, _ in func(indxby, valu):

                indx = lkey[abrvlen:]
                pval = realtype.decodeIndx(indx)
                if pval is not s_common.novalu:
                    yield indx, pval
                    continue

                nid = self.layrslab.get(lkey, db=self.indxdb)
                if nid is None or (sode := self._getStorNode(nid)) is None:  # pragma: no cover
                    continue

                if prop is None:
                    valt = sode.get('valu')
                else:
                    valt = sode['props'].get(prop)

                if valt is not None:
                    if array:
                        for aval in valt[0]:
                            if realtype.indx(aval)[0] == indx:
                                yield indx, aval
                                break
                    else:
                        yield indx, valt[0]

    async def iterPropIndxNids(self, formname, propname, indx, array=False):

        ityp = INDX_PROP
        if array:
            ityp = INDX_ARRAY

        try:
            abrv = self.core.getIndxAbrv(ityp, formname, propname)
        except s_exc.NoSuchAbrv:
            return

        async for _, nid in s_coro.pause(self.layrslab.scanByDups(abrv + indx, db=self.indxdb)):
            yield nid

    async def liftByTag(self, tag, form=None, reverse=False, indx=None):

        if indx is not None:
            try:
                abrv = self.core.getIndxAbrv(indx, form, tag)
            except s_exc.NoSuchAbrv:
                return

            if reverse:
                scan = self.layrslab.scanByRangeBack
                pkeymin = self.ivaltimetype.fullbyts * 2
                pkeymax = self.ivaltimetype.zerobyts
            else:
                scan = self.layrslab.scanByRange
                pkeymin = self.ivaltimetype.zerobyts
                pkeymax = self.ivaltimetype.fullbyts * 2

            for lkey, nid in scan(abrv + pkeymin, abrv + pkeymax, db=self.indxdb):
                yield lkey, nid, self.genStorNodeRef(nid)

        else:
            try:
                abrv = self.core.getIndxAbrv(INDX_TAG, form, tag)
            except s_exc.NoSuchAbrv:
                return

            if reverse:
                scan = self.layrslab.scanByPrefBack
            else:
                scan = self.layrslab.scanByPref

            for lkey, nid in scan(abrv, db=self.indxdb):
                # yield <sortkey>, <nid>, <SodeEnvl>
                yield lkey, nid, self.genStorNodeRef(nid)

    async def liftByTags(self, tags):
        # todo: support form and reverse kwargs

        async with await s_spooled.Set.anit(dirn=self.core.dirn) as nidset:
            for tag in tags:
                try:
                    abrv = self.core.getIndxAbrv(INDX_TAG, None, tag)
                except s_exc.NoSuchAbrv:
                    continue

                for lkey, nid in self.layrslab.scanByPref(abrv, db=self.indxdb):
                    if nid in nidset:
                        await asyncio.sleep(0)
                        continue

                    await nidset.add(nid)
                    yield nid, self.genStorNodeRef(nid)

    async def liftByTagValu(self, tag, cmprvals, form=None, reverse=False):

        for cmpr, valu, kind in cmprvals:
            async for indx, nid in self.stortypes[kind].indxByTag(tag, cmpr, valu, form=form, reverse=reverse):
                yield indx, nid, self.genStorNodeRef(nid)

    async def hasTagProp(self, name):
        async for _ in self.liftTagProp(name):
            return True

        return False

    async def hasNodeData(self, nid, name):
        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)
        except s_exc.NoSuchAbrv:
            return

        if self.dataslab.hasdup(abrv + FLAG_NORM, nid, db=self.dataname):
            return True

        if self.dataslab.hasdup(abrv + FLAG_TOMB, nid, db=self.dataname):
            return False

    async def liftTagProp(self, name):

        for tag, prop in self.getTagProps():

            if prop != name:
                continue

            try:
                abrv = self.core.getIndxAbrv(INDX_TAGPROP, None, tag, name)

            except s_exc.NoSuchAbrv:
                continue

            for _, nid in self.layrslab.scanByPref(abrv, db=self.indxdb):
                yield nid

    async def liftByTagProp(self, form, tag, prop, reverse=False, indx=None):

        try:
            if indx is None:
                abrv = self.core.getIndxAbrv(INDX_TAGPROP, form, tag, prop)
            elif isinstance(indx, bytes):
                abrv = self.core.getIndxAbrv(indx, form, tag, prop)
            else:
                abrv = self.core.getIndxAbrv(INDX_VIRTUAL_TAGPROP, form, tag, prop, indx)
        except s_exc.NoSuchAbrv:
            return

        if reverse:
            scan = self.layrslab.scanByPrefBack
        else:
            scan = self.layrslab.scanByPref

        for lval, nid in scan(abrv, db=self.indxdb):
            yield lval, nid, self.genStorNodeRef(nid)

    async def liftByTagPropValu(self, form, tag, prop, cmprvals, reverse=False, virt=None):
        '''
        Note: form and tag may be None
        '''
        for cmpr, valu, kind in cmprvals:
            async for indx, nid in self.stortypes[kind].indxByTagProp(form, tag, prop, cmpr, valu, reverse=reverse, virt=virt):
                yield indx, nid, self.genStorNodeRef(nid)

    async def liftByMeta(self, name, form=None, reverse=False):

        try:
            abrv = self.core.getIndxAbrv(INDX_VIRTUAL, form, None, name)
        except s_exc.NoSuchAbrv:
            return

        if reverse:
            scan = self.layrslab.scanByPrefBack
        else:
            scan = self.layrslab.scanByPref

        for lval, nid in scan(abrv, db=self.indxdb):
            sref = self.genStorNodeRef(nid)
            yield lval, nid, sref

    async def liftByMetaValu(self, name, cmprvals, form=None, reverse=False):
        for cmpr, valu, kind in cmprvals:
            async for indx, nid in self.stortypes[kind].indxByProp(form, None, cmpr, valu, reverse=reverse, virt=name):
                yield indx, nid, self.genStorNodeRef(nid)

    async def liftByProp(self, form, prop, reverse=False, indx=None):

        try:
            if indx is None:
                abrv = self.core.getIndxAbrv(INDX_PROP, form, prop)
            elif isinstance(indx, bytes):
                abrv = self.core.getIndxAbrv(indx, form, prop)
            else:
                abrv = self.core.getIndxAbrv(INDX_VIRTUAL, form, prop, indx)

        except s_exc.NoSuchAbrv:
            return

        if reverse:
            scan = self.layrslab.scanByPrefBack
        else:
            scan = self.layrslab.scanByPref

        for lval, nid in scan(abrv, db=self.indxdb):
            sref = self.genStorNodeRef(nid)
            yield lval, nid, sref

    # NOTE: form vs prop valu lifting is differentiated to allow merge sort
    async def liftByFormValu(self, form, cmprvals, reverse=False, virt=None):
        for cmpr, valu, kind in cmprvals:
            async for indx, nid in self.stortypes[kind].indxByForm(form, cmpr, valu, reverse=reverse, virt=virt):
                yield indx, nid, self.genStorNodeRef(nid)

    async def liftByPropValu(self, form, prop, cmprvals, reverse=False, virt=None):
        for cmpr, valu, kind in cmprvals:

            if kind & STOR_FLAG_POLY:
                async for indx, nid in self.polytype.indxByProp(form, prop, cmpr, valu, reverse=reverse, virt=virt, stortype=kind):
                    yield indx, nid, self.genStorNodeRef(nid)

                continue

            if kind & STOR_FLAG_ARRAY:
                kind = STOR_TYPE_ARRAY

            async for indx, nid in self.stortypes[kind].indxByProp(form, prop, cmpr, valu, reverse=reverse, virt=virt):
                yield indx, nid, self.genStorNodeRef(nid)

    async def liftByPropArray(self, form, prop, cmprvals, reverse=False, virt=None):
        for cmpr, valu, kind in cmprvals:

            if kind & STOR_FLAG_POLY:
                async for indx, nid in self.polytype.indxByPropArray(form, prop, cmpr, valu, reverse=reverse, virt=virt, stortype=kind):
                    yield indx, nid, self.genStorNodeRef(nid)

                continue

            async for indx, nid in self.stortypes[kind].indxByPropArray(form, prop, cmpr, valu, reverse=reverse, virt=virt):
                yield indx, nid, self.genStorNodeRef(nid)

    async def liftByDataName(self, name):
        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)

        except s_exc.NoSuchAbrv:
            return

        genrs = [
            s_coro.agen(self.dataslab.scanByDups(abrv + FLAG_TOMB, db=self.dataname)),
            s_coro.agen(self.dataslab.scanByDups(abrv + FLAG_NORM, db=self.dataname))
        ]

        async for lkey, nid in s_common.merggenr2(genrs, cmprkey=lambda x: x[1]):
            await asyncio.sleep(0)

            yield nid, self.genStorNodeRef(nid), lkey[-1:] == FLAG_TOMB

    async def setStorNodeProp(self, nid, prop, valu, meta):
        newp = self.core.model.reqProp(prop)

        newp_valu, info = await newp.type.norm(valu)
        newp_name = newp.name
        newp_formname = newp.form.name

        # the value's own stortype and hidden storage virts, not the type's declared
        # stortype: a poly indexes under STOR_FLAG_POLY plus its member type, and an
        # array member needs its "_stortypes" to be indexed without the model
        newp_stortype, newp_virts = newp.type.getStorInfo(newp_valu, virts=info.get('virts'))

        set_edit = (EDIT_PROP_SET, (newp_name, newp_valu, newp_stortype, newp_virts))
        nodeedits = [(s_common.int64un(nid), newp_formname, [set_edit])]

        changes = await self.saveNodeEdits(nodeedits, meta)
        return bool(changes)

    async def delStorNode(self, nid, meta):
        '''
        Delete all node information in this layer.

        Deletes props, tagprops, tags, n1edges, n2edges, nodedata, tombstones, and node valu.
        '''
        if (sode := self._getStorNode(nid)) is None:
            return False

        formname = sode.get('form')

        edits = []
        nodeedits = []
        intnid = s_common.int64un(nid)

        for propname in sode.get('props', {}).keys():
            edits.append((EDIT_PROP_DEL, (propname,)))

        for propname in sode.get('antiprops', {}).keys():
            edits.append((EDIT_PROP_TOMB_DEL, (propname,)))

        for tagname, tprops in sode.get('tagprops', {}).items():
            for propname, propvalu in tprops.items():
                edits.append((EDIT_TAGPROP_DEL, (tagname, propname)))

        for tagname, tprops in sode.get('antitagprops', {}).items():
            for propname in tprops.keys():
                edits.append((EDIT_TAGPROP_TOMB_DEL, (tagname, propname)))

        for tagname in sode.get('tags', {}).keys():
            edits.append((EDIT_TAG_DEL, (tagname,)))

        for tagname in sode.get('antitags', {}).keys():
            edits.append((EDIT_TAG_TOMB_DEL, (tagname,)))

        # EDIT_NODE_DEL will delete all nodedata and n1 edges if there is a valu in the sode
        if (valu := sode.get('valu')):
            edits.append((EDIT_NODE_DEL, ()))
        else:
            if (valu := sode.get('antivalu')):
                edits.append((EDIT_NODE_TOMB_DEL, ()))

            async for abrv, tomb in self.iterNodeDataKeys(nid):
                name = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_NODEDATA_TOMB_DEL, (name,)))
                else:
                    edits.append((EDIT_NODEDATA_DEL, (name,)))
                await asyncio.sleep(0)

            async for abrv, n2nid, tomb in self.iterNodeEdgesN1(nid):
                verb = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_EDGE_TOMB_DEL, (verb, s_common.int64un(n2nid))))
                else:
                    edits.append((EDIT_EDGE_DEL, (verb, s_common.int64un(n2nid))))
                await asyncio.sleep(0)

        nodeedits.append((intnid, formname, edits))

        n2edges = {}
        async for abrv, n2nid, tomb in self.iterNodeEdgesN2(nid):
            n2edges.setdefault(n2nid, []).append((abrv, tomb))
            await asyncio.sleep(0)

        @s_cache.memoize()
        def getN2Form(n2nid):
            return self.core.getNidNdef(n2nid)[0]

        changed = False

        async def batchEdits(size=1000):
            if len(nodeedits) < size:
                return changed

            changes = await self.saveNodeEdits(nodeedits, meta)

            nodeedits.clear()

            if changed: # pragma: no cover
                return changed

            return bool(changes)

        for n2nid, edges in n2edges.items():
            edits = []
            for (abrv, tomb) in edges:
                verb = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_EDGE_TOMB_DEL, (verb, intnid)))
                else:
                    edits.append((EDIT_EDGE_DEL, (verb, intnid)))

            nodeedits.append((s_common.int64un(n2nid), getN2Form(n2nid), edits))

            changed = await batchEdits()

        return await batchEdits(size=1)

    async def delStorNodeProp(self, nid, prop, meta):
        pprop = self.core.model.reqProp(prop)

        oldp_name = pprop.name
        oldp_formname = pprop.form.name
        oldp_stortype = pprop.type.stortype

        del_edit = (EDIT_PROP_DEL, (oldp_name,))
        nodeedits = [(s_common.int64un(nid), oldp_formname, [del_edit])]

        changes = await self.saveNodeEdits(nodeedits, meta)
        return bool(changes)

    async def delNodeData(self, nid, meta, name=None):
        '''
        Delete nodedata from a node in this layer. If name is not specified, delete all nodedata.
        '''
        if (sode := self._getStorNode(nid)) is None:
            return False

        edits = []
        if name is None:
            async for abrv, tomb in self.iterNodeDataKeys(nid):
                name = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_NODEDATA_TOMB_DEL, (name,)))
                else:
                    edits.append((EDIT_NODEDATA_DEL, (name,)))
                await asyncio.sleep(0)

        elif (data := await self.hasNodeData(nid, name)) is not None:
            if data:
                edits.append((EDIT_NODEDATA_DEL, (name,)))
            else:
                edits.append((EDIT_NODEDATA_TOMB_DEL, (name,)))

        if not edits:
            return False

        nodeedits = [(s_common.int64un(nid), sode.get('form'), edits)]

        changes = await self.saveNodeEdits(nodeedits, meta)

        return bool(changes)

    async def delEdge(self, n1nid, verb, n2nid, meta):
        if (sode := self._getStorNode(n1nid)) is None:
            return False

        if (edge := await self.hasNodeEdge(n1nid, verb, n2nid)) is None:
            return False

        if edge:
            edits = [(EDIT_EDGE_DEL, (verb, s_common.int64un(n2nid)))]
        else:
            edits = [(EDIT_EDGE_TOMB_DEL, (verb, s_common.int64un(n2nid)))]

        nodeedits = [(s_common.int64un(n1nid), sode.get('form'), edits)]

        changes = await self.saveNodeEdits(nodeedits, meta)
        return bool(changes)

    async def localToRemoteEdits(self, lnodeedits):
        rnodeedits = []
        async for nid, form, ledits in s_coro.pause(lnodeedits):
            if (ndef := self.core.getNidNdef(s_common.int64en(nid))) is None:
                continue

            redits = []
            async for edit in s_coro.pause(ledits):
                if edit[0] in EDIT_EDGE:
                    verb, n2nid = edit[1]
                    if (n2ndef := self.core.getNidNdef(s_common.int64en(n2nid))) is None:
                        continue

                    redits.append((edit[0], (verb, n2ndef)))
                    continue

                redits.append(edit)

            if redits:
                rnodeedits.append((*ndef, redits))

        return rnodeedits

    async def remoteToLocalEdits(self, rnodeedits):
        lnodeedits = []
        async for form, valu, redits in s_coro.pause(rnodeedits):

            ndef = (form, valu)
            if (nid := self.core.getNidByNdef(ndef)) is None:
                if redits[0][0] != 0:
                    # If we don't know this ndef and the first edit isn't
                    # a node add, this is an edit to a node we won't have
                    # and we need to use a nexus event to generate the NID

                    nid = s_common.int64un(await self.core.genNdefNid(ndef))
            else:
                nid = s_common.int64un(nid)

            ledits = []
            async for edit in s_coro.pause(redits):
                if edit[0] in EDIT_EDGE:
                    verb, n2ndef = edit[1]
                    n2nid = await self.core.genNdefNid(n2ndef)
                    ledits.append((edit[0], (verb, s_common.int64un(n2nid))))
                    continue

                ledits.append(edit)

            lnodeedits.append((nid, form, ledits))

        return lnodeedits

    async def _saveNodeEditsFollower(self, proxy, edits, meta, retnoffs=False):
        '''
        Forward node edits from a non-leader Cortex to the leader (the sole
        writer) and return the applied result once this Cortex has observed it.

        With retnoffs=True, return (saveindx, appliededits) where saveindx is
        this (follower) Cortex's nexus offset for the applied edits.
        '''
        with self.core.nexsroot._getResponseFuture() as (iden, futu):
            if (retn := await proxy.saveLayerNodeEdits(self.iden, edits, meta, waitiden=iden)) is not None:
                return retn
            saveindx, appliededits = await futu
            return (saveindx, appliededits) if retnoffs else appliededits

    async def saveNodeEdits(self, edits, meta, compat=False, waitiden=None, retnoffs=False):
        '''
        Save node edits to the layer and return the applied changes.
        '''
        self._reqNotReadOnly()

        if self.isdeleted:
            mesg = f'Layer {self.iden} has been deleted!'
            raise s_exc.NoSuchLayer(mesg=mesg)

        if compat:
            edits = await self.remoteToLocalEdits(edits)

        if not self.core.isactive:
            proxy = await self.core.nexsroot.getIssueProxy()

            if waitiden is not None:
                return await proxy.saveLayerNodeEdits(self.iden, edits, meta, waitiden=waitiden)

            return await self._saveNodeEditsFollower(proxy, edits, meta, retnoffs=retnoffs)

        await self.core.nexsroot.cell.nexslock.acquire()

        handoff = False

        try:
            if self.isdeleted:
                mesg = f'Layer {self.iden} has been deleted!'
                raise s_exc.NoSuchLayer(mesg=mesg)

            if (realedits := await self.calcEdits(edits, meta)):

                # saveToNexs issues with lock=False, which hands ownership of nexslock to
                # the nexus: it is released there, or by the apply task, exactly once. We
                # must not release it below however this call ends. There is no await
                # between here and that handoff, so a cancellation cannot land in between.
                handoff = True

                if (retn := await self.saveToNexs('edits', realedits, meta, waitiden=waitiden)) is not None:
                    return retn if retnoffs else retn[1]

                return

        finally:
            if not handoff:
                self.core.nexsroot.cell.nexslock.release()

        return ()

    async def calcEdits(self, nodeedits, meta):

        if meta.get('time') is None:
            meta['time'] = s_common.now()

        realedits = []
        for (nid, form, edits) in nodeedits:

            if nid is None:
                if edits[0][0] != 0:
                    continue

                # Generate NID without a nexus event, mirrors will populate
                # the mapping from the node add edit
                valu, stortype, virts = edits[0][1]
                if stortype == STOR_TYPE_COMP:
                    ndef = (form, self.stortypes[stortype].nidNorm(valu, stortypes=virts['_stortypes']))
                else:
                    ndef = (form, self.stortypes[stortype].nidNorm(valu))
                nid = await self.core._genNdefNid(ndef)
            else:
                nid = s_common.int64en(nid)

            sode = self._getStorNode(nid)
            changes = []
            for edit in edits:

                delt = self.resolvers[edit[0]](nid, edit, sode)
                if delt is not None:
                    changes.append(delt)

                await asyncio.sleep(0)

            if changes:
                realedits.append((s_common.int64un(nid), form, changes))

        await asyncio.sleep(0)
        return realedits

    @s_nexus.Pusher.onPush('edits', passitem=True)
    async def _storNodeEdits(self, nodeedits, meta, nexsitem):
        '''
        Execute a series of node edit operations, returning the updated nodes.

        Args:
            nodeedits:  List[Tuple(nid, form, edits)]  List of requested changes per node

        Returns:
            None
        '''
        kvpairs = []

        utime = meta['time']
        ubyts = self.timetype.getIntIndx(utime)

        for (nid, form, edits) in nodeedits:

            nid = s_common.int64en(nid)
            sode = self._genStorNode(nid)

            for edit in edits:
                kvpairs.extend(await self.editors[edit[0]](nid, form, edit, sode, meta))

                if len(kvpairs) > 20:
                    await self.layrslab.putmulti(kvpairs, db=self.indxdb)
                    kvpairs.clear()
                    await asyncio.sleep(0)

            if nid in self.dirty:
                metaabrv = self.core.setIndxAbrv(INDX_VIRTUAL, form, None, 'updated')

                if (last := sode['meta'].get('updated')) is not None:
                    oldbyts = self.timetype.getIntIndx(last[0])
                    self.layrslab.delete(metaabrv + oldbyts, nid, db=self.indxdb)
                    self.layrslab.delete(self.updatedabrv + oldbyts, nid, db=self.indxdb)

                kvpairs.append((metaabrv + ubyts, nid))
                kvpairs.append((self.updatedabrv + ubyts, nid))

                sode['meta']['updated'] = (utime, STOR_TYPE_TIME)

        if kvpairs:
            await self.layrslab.putmulti(kvpairs, db=self.indxdb)

        if nexsitem is not None:
            nexsoffs = nexsitem[0]
            if nexsoffs > self.lastindx:
                self.lastindx = nexsoffs
                self.editindx.set('edit:indx', nexsoffs)

                self.lastedittime = utime
                self.editindx.set('edit:time', utime)

                if self.windows:
                    for wind in tuple(self.windows):
                        await wind.put((nexsoffs, nodeedits, meta))

        # the sodes are saved here because they have no slab commit callback to flush
        # them; edit:indx and indxcounts do (see Slab.addCommitCallback).
        await self._saveDirtySodes()

        await asyncio.sleep(0)
        return nodeedits

    def mayDelNid(self, nid, sode):
        if sode.get('valu') or sode.get('antivalu'):
            return False

        if sode.get('props') or sode.get('antiprops'):
            return False

        if sode.get('tags') or sode.get('antitags'):
            return False

        if sode.get('tagprops') or sode.get('antitagprops'):
            return False

        if sode.get('n1verbs') or sode.get('n1antiverbs'):
            return False

        if sode.get('n2verbs') or sode.get('n2antiverbs'):
            return False

        if self.dataslab.prefexists(nid, self.nodedata):
            return False

        # no more refs in this layer.  time to pop it...
        form = sode.get('form')
        try:
            abrv = self.core.getIndxAbrv(INDX_FORM, form)
            self.layrslab.delete(abrv, val=nid, db=self.indxdb)
        except s_exc.NoSuchAbrv:
            pass

        if (last := sode['meta'].get('updated')) is not None:
            ubyts = self.timetype.getIntIndx(last[0])

            metaabrv = self.core.getIndxAbrv(INDX_VIRTUAL, form, None, 'updated')
            self.layrslab.delete(metaabrv + ubyts, nid, db=self.indxdb)
            self.layrslab.delete(self.updatedabrv + ubyts, nid, db=self.indxdb)

        self.dirty.pop(nid, None)
        self.nidcache.pop(nid, None)
        self.layrslab.delete(nid, db=self.bynid)

        envl = self.weakcache.get(nid)
        if envl is not None:
            envl.sode.clear()

        return True

    def _calcNodeAdd(self, nid, edit, sode):

        # sode['valu'] holds the whole (valu, stortype, virts) tuple that edit[1] carries
        if sode is not None and sode.get('valu') == edit[1]:
            return

        return edit

    def _calcNodeDel(self, nid, edit, sode):

        if sode is None or (oldv := sode.get('valu')) is None:
            return

        return edit

    def _calcNodeTomb(self, nid, edit, sode):

        if sode is not None and sode.get('antivalu') is not None:
            return

        return edit

    def _calcNodeTombDel(self, nid, edit, sode):

        if sode is None or sode.get('antivalu') is None:
            return

        return edit

    def _calcMetaSet(self, nid, edit, sode):

        name, valu, stortype = edit[1]

        if sode is not None and (meta := sode.get('meta')) is not None:

            oldv, oldt = meta.get(name, (None, None))

            if valu == oldv:
                return

            if oldv is not None:
                if stortype == STOR_TYPE_MINTIME:
                    if valu >= oldv:
                        return

        return edit

    def _calcPropSet(self, nid, edit, sode):

        prop, valu, stortype, virts = edit[1]

        if sode is not None and (props := sode.get('props')) is not None:

            oldv, _, oldvirts = props.get(prop, (None, None, None))

            if valu == oldv and virts == oldvirts and (oldv is None or not hasBoolDiff(stortype, valu, oldv)):
                return

        return edit

    def _calcPropDel(self, nid, edit, sode):

        if sode is None or (props := sode.get('props')) is None:
            return

        if (valt := props.get(edit[1][0])) is None:
            return

        return edit

    def _calcPropTomb(self, nid, edit, sode):

        if sode is not None:
            antiprops = sode.get('antiprops')
            if antiprops is not None and antiprops.get(edit[1][0]) is not None:
                return

        return edit

    def _calcPropTombDel(self, nid, edit, sode):

        if sode is None:
            return
        else:
            antiprops = sode.get('antiprops')
            if antiprops is None or antiprops.get(edit[1][0]) is None:
                return

        return edit

    def _calcTagSet(self, nid, edit, sode):

        if sode is not None and (tags := sode.get('tags')) is not None:
            tag, valu = edit[1]
            if (oldv := tags.get(tag)) is not None and oldv == valu:
                return

        return edit

    def _calcTagDel(self, nid, edit, sode):

        if sode is None or (tags := sode.get('tags')) is None:
            return

        if tags.get(edit[1][0]) is None:
            return

        return edit

    def _calcTagTomb(self, nid, edit, sode):

        if sode is not None:
            antitags = sode.get('antitags')
            if antitags is not None and antitags.get(edit[1][0]) is not None:
                return

        return edit

    def _calcTagTombDel(self, nid, edit, sode):

        if sode is None:
            return
        else:
            antitags = sode.get('antitags')
            if antitags is None or antitags.get(edit[1][0]) is None:
                return

        return edit

    def _calcTagPropSet(self, nid, edit, sode):

        if sode is not None and (tagprops := sode.get('tagprops')) is not None:
            tag, prop, valu, stortype, virts = edit[1]
            if (tp_dict := tagprops.get(tag)) is not None:
                if (curv := tp_dict.get(prop)) == (valu, stortype, virts) and not hasBoolDiff(stortype, valu, curv[0]):
                    return

        return edit

    def _calcTagPropDel(self, nid, edit, sode):

        if sode is None or (tagprops := sode.get('tagprops')) is None:
            return

        tag, prop = edit[1]

        if (tp_dict := tagprops.get(tag)) is None:
            return

        if (oldv := tp_dict.get(prop)) is None:
            return

        return edit

    def _calcTagPropTomb(self, nid, edit, sode):

        if sode is not None:
            if (antitags := sode.get('antitagprops')) is not None:
                tag, prop = edit[1]
                if (antiprops := antitags.get(tag)) is not None and prop in antiprops:
                    return

        return edit

    def _calcTagPropTombDel(self, nid, edit, sode):

        if sode is None:
            return
        else:
            if (antitags := sode.get('antitagprops')) is None:
                return

            tag, prop = edit[1]
            if (antiprops := antitags.get(tag)) is None or prop not in antiprops:
                return

        return edit

    def _calcNodeDataSet(self, nid, edit, sode):

        if sode is None:
            return edit

        name, valu = edit[1]
        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)
        except s_exc.NoSuchAbrv:
            return edit

        byts = s_msgpack.en(valu)

        if (oldb := self.dataslab.get(nid + abrv + FLAG_NORM, db=self.nodedata)) is not None:
            if oldb == byts:
                return

        return edit

    def _calcNodeDataDel(self, nid, edit, sode):

        if sode is None:
            return

        name = edit[1][0]
        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)
        except s_exc.NoSuchAbrv:
            return

        if not self.dataslab.has(nid + abrv + FLAG_NORM, db=self.nodedata):
            return

        return edit

    def _calcNodeDataTomb(self, nid, edit, sode):

        name = edit[1][0]

        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)
        except s_exc.NoSuchAbrv:
            return

        if self.dataslab.has(nid + abrv + FLAG_TOMB, db=self.nodedata):
            return

        return edit

    def _calcNodeDataTombDel(self, nid, edit, sode):

        name = edit[1][0]

        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)
        except s_exc.NoSuchAbrv:
            return

        if not self.dataslab.has(nid + abrv + FLAG_TOMB, db=self.nodedata):
            return

        return edit

    def _calcNodeEdgeAdd(self, nid, edit, sode):

        verb, n2nid = edit[1]

        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
        except s_exc.NoSuchAbrv:
            return edit

        if sode is not None and self.layrslab.hasdup(self.edgen1abrv + FLAG_NORM + nid + vabrv, s_common.int64en(n2nid), db=self.indxdb):
            return

        return edit

    def _calcNodeEdgeDel(self, nid, edit, sode):

        if sode is None:
            return

        verb, n2nid = edit[1]

        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
        except s_exc.NoSuchAbrv:
            return

        if not self.layrslab.hasdup(self.edgen1abrv + FLAG_NORM + nid + vabrv, s_common.int64en(n2nid), db=self.indxdb):
            return

        return edit

    def _calcNodeEdgeTomb(self, nid, edit, sode):

        verb, n2nid = edit[1]

        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
        except s_exc.NoSuchAbrv:
            return

        if sode is not None and self.layrslab.hasdup(self.edgen1abrv + FLAG_TOMB + nid + vabrv, s_common.int64en(n2nid), db=self.indxdb):
            return

        return edit

    def _calcNodeEdgeTombDel(self, nid, edit, sode):

        verb, n2nid = edit[1]

        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
        except s_exc.NoSuchAbrv:
            return

        if sode is None or not self.layrslab.hasdup(self.edgen1abrv + FLAG_TOMB + nid + vabrv, s_common.int64en(n2nid), db=self.indxdb):
            return

        return edit

    async def _editNodeAdd(self, nid, form, edit, sode, meta):

        if (cval := sode.get('valu')) is not None:

            # a folding nidNorm() such as the one on the text type maps values which
            # differ only by case onto the same nid, so the incoming value may differ
            # from the one we hold. the index rows are built from the folded value and
            # are the same either way, leaving the storage node as the only update.
            if cval != edit[1]:
                sode['valu'] = edit[1]
                self.dirty[nid] = sode

            return ()

        valu, stortype, virts = sode['valu'] = edit[1]

        typeobj = self.stortypes[stortype]

        if not self.core.hasNidNdef(nid):
            if stortype == STOR_TYPE_COMP:
                ndef = (form, typeobj.nidNorm(valu, stortypes=virts['_stortypes']))
            else:
                ndef = (form, typeobj.nidNorm(valu))
            self.core.setNidNdef(nid, ndef)

        self.dirty[nid] = sode

        kvpairs = []

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        ctime = meta['time']
        sode['meta']['created'] = (ctime, STOR_TYPE_MINTIME)
        cbyts = self.timetype.getIntIndx(ctime)

        metaabrv = self.core.setIndxAbrv(INDX_VIRTUAL, form, None, 'created')
        kvpairs.append((metaabrv + cbyts, nid))
        kvpairs.append((self.createdabrv + cbyts, nid))

        abrv = self.core.setIndxAbrv(INDX_PROP, form, None)

        for indx in self.getStorIndx(stortype, valu, virts=virts):
            kvpairs.append((abrv + indx, nid))
            self.indxcounts.inc(abrv)

        if virts is not None:
            kvpairs.extend(typeobj.getVirtIndxVals(nid, form, None, virts))

        if sode.pop('antivalu', None) is not None:
            self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        if self.nodeAddHook is not None:
            self.nodeAddHook()

        return kvpairs

    async def _editMetaSet(self, nid, form, edit, sode, meta):

        name, valu, stortype = edit[1]

        oldv, oldt = sode['meta'].get(name, (None, None))

        if valu == oldv:
            return ()

        kvpairs = []

        metaabrv = self.core.setIndxAbrv(INDX_VIRTUAL, form, None, name)
        univabrv = self.core.setIndxAbrv(INDX_VIRTUAL, None, None, name)

        if oldv is not None:
            for oldi in self.getStorIndx(oldt, oldv):
                self.layrslab.delete(metaabrv + oldi, nid, db=self.indxdb)
                self.layrslab.delete(univabrv + oldi, nid, db=self.indxdb)

        sode['meta'][name] = (valu, stortype)
        self.dirty[nid] = sode

        for indx in self.getStorIndx(stortype, valu):
            kvpairs.append((metaabrv + indx, nid))
            kvpairs.append((univabrv + indx, nid))

        return kvpairs

    async def _editNodeDel(self, nid, form, edit, sode, meta):

        if (valt := sode.pop('valu', None)) is None:
            self.mayDelNid(nid, sode)
            return ()

        (valu, stortype, virts) = valt

        ctime = sode['meta']['created'][0]
        cbyts = self.timetype.getIntIndx(ctime)

        metaabrv = self.core.setIndxAbrv(INDX_VIRTUAL, form, None, 'created')
        self.layrslab.delete(metaabrv + cbyts, nid, db=self.indxdb)
        self.layrslab.delete(self.createdabrv + cbyts, nid, db=self.indxdb)

        abrv = self.core.setIndxAbrv(INDX_PROP, form, None)

        for indx in self.getStorIndx(stortype, valu, virts=virts):
            self.layrslab.delete(abrv + indx, nid, db=self.indxdb)
            self.indxcounts.inc(abrv, -1)

        if virts is not None:
            self.stortypes[stortype].delVirtIndxVals(nid, form, None, virts)

        if self.nodeDelHook is not None:
            self.nodeDelHook()

        await self._wipeNodeData(nid, sode)
        await self._delNodeEdges(nid, form, sode)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _delNodeLiveValues(self, nid, form, sode):
        '''
        Delete every live value this layer holds for a node, leaving its tombstones intact.

        Notes:
            The caller is expected to have set sode['antivalu'] already, so that the
            mayDelNid() calls made by the edit handlers below keep the storage node.
        '''
        # tagprops come off before their tags, since _editTagDel() does not cascade
        if (tagprops := sode.get('tagprops')) is not None:
            for tag, props in list(tagprops.items()):
                for prop in list(props.keys()):
                    await self._editTagPropDel(nid, form, (EDIT_TAGPROP_DEL, (tag, prop)), sode, None)

        if (tags := sode.get('tags')) is not None:
            for tag in sorted(tags.keys(), key=len, reverse=True):
                await self._editTagDel(nid, form, (EDIT_TAG_DEL, (tag,)), sode, None)

        if (props := sode.get('props')) is not None:
            for prop in list(props.keys()):
                await self._editPropDel(nid, form, (EDIT_PROP_DEL, (prop,)), sode, None)

        if sode.get('valu') is not None:
            # _editNodeDel() wipes the node data and edges for us
            await self._editNodeDel(nid, form, (EDIT_NODE_DEL, ()), sode, None)
        else:
            await self._wipeNodeData(nid, sode)
            await self._delNodeEdges(nid, form, sode)

    async def _editNodeTomb(self, nid, form, edit, sode, meta):

        if sode.get('antivalu') is not None:
            return ()

        abrv = self.core.setIndxAbrv(INDX_PROP, form, None)

        sode['antivalu'] = True

        kvpairs = [(INDX_TOMB + abrv, nid)]

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        self.dirty[nid] = sode

        # a tombstone and a live value for the same node are mutually exclusive within a
        # layer, which is what lets _joinSodes() build a node from whichever sode holds
        # the valu without consulting antivalu. an editor delete removes the live values
        # ahead of the tombstone; a tombstone arriving on its own, as a layer push or a
        # mirror replays it, removes them here.
        await self._delNodeLiveValues(nid, form, sode)

        # a whole node tombstone also supersedes any part-of-node tombstones. the node
        # data and edge tombstones are already gone via _wipeNodeData()/_delNodeEdges();
        # clear the remaining three here so the sode matches the lone EDIT_NODE_TOMB that
        # iterLayerNodeEdits() replays for it to a mirror or a merge.
        if (antitagprops := sode.get('antitagprops')) is not None:
            for tag, props in list(antitagprops.items()):
                for prop in list(props.keys()):
                    await self._editTagPropTombDel(nid, form, (EDIT_TAGPROP_TOMB_DEL, (tag, prop)), sode, None)

        if (antitags := sode.get('antitags')) is not None:
            for tag in list(antitags.keys()):
                await self._editTagTombDel(nid, form, (EDIT_TAG_TOMB_DEL, (tag,)), sode, None)

        if (antiprops := sode.get('antiprops')) is not None:
            for prop in list(antiprops.keys()):
                await self._editPropTombDel(nid, form, (EDIT_PROP_TOMB_DEL, (prop,)), sode, None)

        return kvpairs

    async def _editNodeTombDel(self, nid, form, edit, sode, meta):

        if sode.pop('antivalu', None) is None:
            self.mayDelNid(nid, sode)
            return ()

        abrv = self.core.setIndxAbrv(INDX_PROP, form, None)

        self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    def _getRealStorType(self, stortype):
        # resolve the member stortype (flags stripped).
        return self.stortypes[stortype & STOR_MASK_ARRAY & STOR_MASK_POLY]

    async def _editPropSet(self, nid, form, edit, sode, meta):

        prop, valu, stortype, virts = edit[1]

        oldv, oldt, oldvirts = sode['props'].get(prop, (None, None, None))

        if valu == oldv and (oldv is None or not hasBoolDiff(stortype, valu, oldv)):
            if virts != oldvirts:
                sode['props'][prop] = (valu, stortype, virts)
                self.dirty[nid] = sode

                kvpairs = []

                # oldt is None when the prop is absent and the edit sets it to None
                isarray = oldt is not None and oldt & STOR_FLAG_ARRAY

                if oldvirts is not None:
                    self._getRealStorType(oldt).delVirtIndxVals(nid, form, prop, oldvirts, isarray=isarray, poly=True)

                if virts is not None:
                    if (virtkeys := self._getRealStorType(stortype).getVirtIndxVals(nid, form, prop, virts, isarray=isarray, poly=True)):
                        kvpairs.extend(virtkeys)

                return kvpairs

            return ()

        abrv = self.core.setIndxAbrv(INDX_PROP, form, prop)

        if oldv is not None:

            if (isarray := oldt & STOR_FLAG_ARRAY):

                realtype = oldt & STOR_MASK_ARRAY

                arryabrv = self.core.setIndxAbrv(INDX_ARRAY, form, prop)
                self.indxcounts.inc(arryabrv, len(oldv) * -1)

                for oldi in self.getStorIndx(oldt, oldv, virts=oldvirts):
                    self.layrslab.delete(arryabrv + oldi, nid, db=self.indxdb)
                    await asyncio.sleep(0)

                for indx in self.arraytype.indx(oldv, virts=oldvirts):
                    self.layrslab.delete(abrv + indx, nid, db=self.indxdb)
                    self.indxcounts.inc(abrv, -1)

            else:

                realtype = oldt

                for oldi in self.getStorIndx(oldt, oldv, virts=oldvirts):
                    self.layrslab.delete(abrv + oldi, nid, db=self.indxdb)
                    self.indxcounts.inc(abrv, -1)
                    if oldt & STOR_FLAG_POLY:
                        self.indxcounts.inc(abrv + oldi[:10], -1)

                if (oldt & STOR_MASK_POLY) == STOR_TYPE_IVAL:
                    oldival = oldv[1]
                    dura = self.ivaltype.getDurationIndx(oldival)
                    duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, form, prop)
                    self.layrslab.delete(duraabrv + dura, nid, db=self.indxdb)

                    if not oldival[1] == valu[1][1]:
                        maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, form, prop)
                        self.layrslab.delete(maxabrv + oldi[-8:], nid, db=self.indxdb)

                elif (oldt & STOR_MASK_POLY) == STOR_TYPE_PRICERANGE:
                    self._delPriceRangeSideIndx(nid, form, prop, oldv[1])

            if oldvirts is not None:
                self._getRealStorType(oldt).delVirtIndxVals(nid, form, prop, oldvirts, isarray=isarray, poly=True)

        if (antiprops := sode.get('antiprops')) is not None:
            tomb = antiprops.pop(prop, None)
            if tomb is not None:
                self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        sode['props'][prop] = (valu, stortype, virts)
        self.dirty[nid] = sode

        kvpairs = []

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        if (isarray := stortype & STOR_FLAG_ARRAY):

            realtype = stortype & STOR_MASK_ARRAY

            arryabrv = self.core.setIndxAbrv(INDX_ARRAY, form, prop)

            for indx in self.getStorIndx(stortype, valu, virts=virts):
                kvpairs.append((arryabrv + indx, nid))
                self.indxcounts.inc(arryabrv)
                await asyncio.sleep(0)

            for indx in self.arraytype.indx(valu, virts=virts):
                kvpairs.append((abrv + indx, nid))
                self.indxcounts.inc(abrv)

        else:
            realtype = stortype

            for indx in self.getStorIndx(stortype, valu, virts=virts):
                kvpairs.append((abrv + indx, nid))
                self.indxcounts.inc(abrv)
                if stortype & STOR_FLAG_POLY:
                    # maintain a per-member-type count keyed <propabrv><stortype><typeabrv> (the prop
                    # abrv plus the first 10 bytes of the poly index value, which are the member
                    # stortype and type abrv) so getPolyPropTypeCount can sum members without a scan
                    self.indxcounts.inc(abrv + indx[:10])

            if (stortype & STOR_MASK_POLY) == STOR_TYPE_IVAL:
                ival = valu[1]
                dura = self.ivaltype.getDurationIndx(ival)
                duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, form, prop)
                kvpairs.append((duraabrv + dura, nid))

                if oldv is None or oldv[1][1] != ival[1]:
                    maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, form, prop)
                    kvpairs.append((maxabrv + indx[-8:], nid))

            elif (stortype & STOR_MASK_POLY) == STOR_TYPE_PRICERANGE:
                kvpairs.extend(self._getPriceRangeSideIndx(nid, form, prop, valu[1]))

        if virts is not None:
            if (virtkeys := self._getRealStorType(stortype).getVirtIndxVals(nid, form, prop, virts, isarray=isarray, poly=True)):
                kvpairs.extend(virtkeys)

        return kvpairs

    def _priceRangeSideAbrvs(self, form, prop, valu):
        # yield (abrv, indx) pairs for the price-range side-index DBs (max/end,
        # delta, and rate for pricechange), skipping fields set to the unknown
        # sentinel so they never pollute ordered range lifts.
        prtype = self.pricerangetype

        if valu[1] != prtype.unkprice:
            maxabrv = self.core.setIndxAbrv(INDX_PRICERANGE_MAX, form, prop)
            yield (maxabrv, prtype.getMaxIndx(valu))

        if valu[2] != prtype.unkprice:
            deltaabrv = self.core.setIndxAbrv(INDX_PRICERANGE_DELTA, form, prop)
            yield (deltaabrv, prtype.getDeltaIndx(valu))

        if len(valu) >= 4 and valu[3] != prtype.unkprice:
            rateabrv = self.core.setIndxAbrv(INDX_PRICERANGE_RATE, form, prop)
            yield (rateabrv, prtype.getRateIndx(valu))

    def _getPriceRangeSideIndx(self, nid, form, prop, valu):
        return [(abrv + indx, nid) for (abrv, indx) in self._priceRangeSideAbrvs(form, prop, valu)]

    def _delPriceRangeSideIndx(self, nid, form, prop, valu):
        for (abrv, indx) in self._priceRangeSideAbrvs(form, prop, valu):
            self.layrslab.delete(abrv + indx, nid, db=self.indxdb)

    async def _editPropDel(self, nid, form, edit, sode, meta):

        prop = edit[1][0]

        if (valt := sode['props'].pop(prop, None)) is None:
            self.mayDelNid(nid, sode)
            return ()

        valu, stortype, virts = valt
        abrv = self.core.setIndxAbrv(INDX_PROP, form, prop)

        if (isarray := stortype & STOR_FLAG_ARRAY):

            realtype = stortype & STOR_MASK_ARRAY

            arryabrv = self.core.setIndxAbrv(INDX_ARRAY, form, prop)
            self.indxcounts.inc(arryabrv, len(valu) * -1)

            for oldi in self.getStorIndx(stortype, valu, virts=virts):
                self.layrslab.delete(arryabrv + oldi, nid, db=self.indxdb)
                await asyncio.sleep(0)

            for indx in self.arraytype.indx(valu, virts=virts):
                self.layrslab.delete(abrv + indx, nid, db=self.indxdb)
                self.indxcounts.inc(abrv, -1)

        else:

            realtype = stortype

            for indx in self.getStorIndx(stortype, valu, virts=virts):
                self.layrslab.delete(abrv + indx, nid, db=self.indxdb)
                self.indxcounts.inc(abrv, -1)
                if stortype & STOR_FLAG_POLY:
                    self.indxcounts.inc(abrv + indx[:10], -1)

            if (stortype & STOR_MASK_POLY) == STOR_TYPE_IVAL:
                maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, form, prop)
                self.layrslab.delete(maxabrv + indx[-8:], nid, db=self.indxdb)

                dura = self.ivaltype.getDurationIndx(valu[1])
                duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, form, prop)
                self.layrslab.delete(duraabrv + dura, nid, db=self.indxdb)

            elif (stortype & STOR_MASK_POLY) == STOR_TYPE_PRICERANGE:
                self._delPriceRangeSideIndx(nid, form, prop, valu[1])

        if virts is not None:
            self._getRealStorType(stortype).delVirtIndxVals(nid, form, prop, virts, isarray=isarray, poly=True)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editPropTomb(self, nid, form, edit, sode, meta):

        prop = edit[1][0]

        if (antiprops := sode.get('antiprops')) is not None and prop in antiprops:
            return ()

        abrv = self.core.setIndxAbrv(INDX_PROP, form, prop)

        kvpairs = [(INDX_TOMB + abrv, nid)]

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        # set the tombstone before dropping the live value so mayDelNid() keeps the sode
        sode['antiprops'][prop] = True
        self.dirty[nid] = sode

        # a tombstone hides the prop, so a value this layer still holds for it is
        # unreachable. dropping it keeps the tombstone and live rows mutually exclusive.
        await self._editPropDel(nid, form, (EDIT_PROP_DEL, (prop,)), sode, None)

        return kvpairs

    async def _editPropTombDel(self, nid, form, edit, sode, meta):

        prop = edit[1][0]

        if (antiprops := sode.get('antiprops')) is None or antiprops.pop(prop, None) is None:
            self.mayDelNid(nid, sode)
            return ()

        abrv = self.core.setIndxAbrv(INDX_PROP, form, prop)

        self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editTagSet(self, nid, form, edit, sode, meta):

        tag, valu = edit[1]

        oldv = sode['tags'].get(tag)
        if valu == oldv:
            return ()

        abrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        formabrv = self.core.setIndxAbrv(INDX_TAG, form, tag)

        if oldv is None:
            self.indxcounts.inc(abrv)
            self.indxcounts.inc(formabrv)

        else:

            if oldv == (None, None, None):
                self.layrslab.delete(abrv, nid, db=self.indxdb)
                self.layrslab.delete(formabrv, nid, db=self.indxdb)
            else:
                dura = self.ivaltype.getDurationIndx(oldv)
                duraabrv = self.core.setIndxAbrv(INDX_TAG_DURATION, None, tag)
                duraformabrv = self.core.setIndxAbrv(INDX_TAG_DURATION, form, tag)

                self.layrslab.delete(duraabrv + dura, nid, db=self.indxdb)
                self.layrslab.delete(duraformabrv + dura, nid, db=self.indxdb)

                minindx = self.ivaltimetype.getIntIndx(oldv[0])
                maxindx = self.ivaltimetype.getIntIndx(oldv[1])

                self.layrslab.delete(abrv + minindx + maxindx, nid, db=self.indxdb)
                self.layrslab.delete(formabrv + minindx + maxindx, nid, db=self.indxdb)

                if not oldv[1] == valu[1]:
                    maxabrv = self.core.setIndxAbrv(INDX_TAG_MAX, None, tag)
                    maxformabrv = self.core.setIndxAbrv(INDX_TAG_MAX, form, tag)

                    self.layrslab.delete(maxabrv + maxindx, nid, db=self.indxdb)
                    self.layrslab.delete(maxformabrv + maxindx, nid, db=self.indxdb)

        sode['tags'][tag] = valu
        self.dirty[nid] = sode

        if (antitags := sode.get('antitags')) is not None:
            tomb = antitags.pop(tag, None)
            if tomb is not None:
                self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        kvpairs = []

        if sode.get('form') is None:
            sode['form'] = form
            # formabrv is the INDX_TAG (form, tag) abrv that the tag index rows below are
            # written under, so the form row uses its own abrv
            kvpairs.append((self.core.setIndxAbrv(INDX_FORM, form), nid))

        if valu == (None, None, None):
            kvpairs.append((abrv, nid))
            kvpairs.append((formabrv, nid))
        else:
            dura = self.ivaltype.getDurationIndx(valu)
            duraabrv = self.core.setIndxAbrv(INDX_TAG_DURATION, None, tag)
            duraformabrv = self.core.setIndxAbrv(INDX_TAG_DURATION, form, tag)

            kvpairs.append((duraabrv + dura, nid))
            kvpairs.append((duraformabrv + dura, nid))

            minindx = self.ivaltimetype.getIntIndx(valu[0])
            maxindx = self.ivaltimetype.getIntIndx(valu[1])

            kvpairs.append((abrv + minindx + maxindx, nid))
            kvpairs.append((formabrv + minindx + maxindx, nid))

            if oldv is None or oldv[1] != valu[1]:
                maxabrv = self.core.setIndxAbrv(INDX_TAG_MAX, None, tag)
                maxformabrv = self.core.setIndxAbrv(INDX_TAG_MAX, form, tag)

                kvpairs.append((maxabrv + maxindx, nid))
                kvpairs.append((maxformabrv + maxindx, nid))

        return kvpairs

    async def _editTagDel(self, nid, form, edit, sode, meta):

        tag = edit[1][0]

        if (oldv := sode['tags'].pop(tag, None)) is None:
            self.mayDelNid(nid, sode)
            return ()

        abrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        formabrv = self.core.setIndxAbrv(INDX_TAG, form, tag)

        self.indxcounts.inc(abrv, -1)
        self.indxcounts.inc(formabrv, -1)

        if oldv == (None, None, None):
            self.layrslab.delete(abrv, nid, db=self.indxdb)
            self.layrslab.delete(formabrv, nid, db=self.indxdb)
        else:
            dura = self.ivaltype.getDurationIndx(oldv)
            duraabrv = self.core.setIndxAbrv(INDX_TAG_DURATION, None, tag)
            duraformabrv = self.core.setIndxAbrv(INDX_TAG_DURATION, form, tag)

            self.layrslab.delete(duraabrv + dura, nid, db=self.indxdb)
            self.layrslab.delete(duraformabrv + dura, nid, db=self.indxdb)

            minindx = self.ivaltimetype.getIntIndx(oldv[0])
            maxindx = self.ivaltimetype.getIntIndx(oldv[1])

            self.layrslab.delete(abrv + minindx + maxindx, nid, db=self.indxdb)
            self.layrslab.delete(formabrv + minindx + maxindx, nid, db=self.indxdb)

            maxabrv = self.core.setIndxAbrv(INDX_TAG_MAX, None, tag)
            maxformabrv = self.core.setIndxAbrv(INDX_TAG_MAX, form, tag)

            self.layrslab.delete(maxabrv + maxindx, nid, db=self.indxdb)
            self.layrslab.delete(maxformabrv + maxindx, nid, db=self.indxdb)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editTagTomb(self, nid, form, edit, sode, meta):

        tag = edit[1][0]

        if (antitags := sode.get('antitags')) is not None and tag in antitags:
            return ()

        abrv = self.core.setIndxAbrv(INDX_TAG, None, tag)

        kvpairs = [(INDX_TOMB + abrv, nid)]

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        # set the tombstone before dropping the live value so mayDelNid() keeps the sode
        sode['antitags'][tag] = True
        self.dirty[nid] = sode

        # a tombstone hides the tag, so a value this layer still holds for it is
        # unreachable. dropping it keeps the tombstone and live rows mutually exclusive.
        await self._editTagDel(nid, form, (EDIT_TAG_DEL, (tag,)), sode, None)

        return kvpairs

    async def _editTagTombDel(self, nid, form, edit, sode, meta):

        tag = edit[1][0]

        if (antitags := sode.get('antitags')) is None or antitags.pop(tag, None) is None:
            self.mayDelNid(nid, sode)
            return ()

        abrv = self.core.setIndxAbrv(INDX_TAG, None, tag)

        self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editTagPropSet(self, nid, form, edit, sode, meta):

        tag, prop, valu, stortype, virts = edit[1]

        t_abrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        p_abrv = self.core.setIndxAbrv(INDX_TAGPROP, None, None, prop)
        tp_abrv = self.core.setIndxAbrv(INDX_TAGPROP, None, tag, prop)
        ftp_abrv = self.core.setIndxAbrv(INDX_TAGPROP, form, tag, prop)

        oldv = None

        if (tp_dict := sode['tagprops'].get(tag)) is not None:
            if (oldv := tp_dict.get(prop)) is not None:

                (oldv, oldt, oldvirts) = oldv

                if (valu, stortype) == (oldv, oldt) and not hasBoolDiff(stortype, valu, oldv):
                    if virts != oldvirts:
                        sode['tagprops'][tag][prop] = (valu, stortype, virts)
                        self.dirty[nid] = sode

                        kvpairs = []

                        if oldvirts is not None:
                            self.stortypes[oldt].delTagPropVirtIndxVals(nid, form, tag, t_abrv, prop, oldvirts)

                        if virts is not None:
                            if (virtkeys := self.stortypes[stortype].getTagPropVirtIndxVals(nid, form, tag, t_abrv, prop, virts)):
                                kvpairs.extend(virtkeys)

                        return kvpairs

                    return ()

                for oldi in self.getStorIndx(oldt, oldv):
                    self.layrslab.delete(p_abrv + oldi + t_abrv, nid, db=self.indxdb)
                    self.layrslab.delete(tp_abrv + oldi, nid, db=self.indxdb)
                    self.layrslab.delete(ftp_abrv + oldi, nid, db=self.indxdb)

                    self.indxcounts.inc(p_abrv, -1)
                    self.indxcounts.inc(tp_abrv, -1)
                    self.indxcounts.inc(ftp_abrv, -1)

                if oldt == STOR_TYPE_IVAL:
                    dura = self.ivaltype.getDurationIndx(oldv)
                    p_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, None, None, prop)
                    tp_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, None, tag, prop)
                    ftp_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, form, tag, prop)

                    self.layrslab.delete(p_duraabrv + dura + t_abrv, nid, db=self.indxdb)
                    self.layrslab.delete(tp_duraabrv + dura, nid, db=self.indxdb)
                    self.layrslab.delete(ftp_duraabrv + dura, nid, db=self.indxdb)

                    if not oldv[1] == valu[1]:
                        oldi = oldi[8:]
                        p_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, None, None, prop)
                        tp_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, None, tag, prop)
                        ftp_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, form, tag, prop)

                        self.layrslab.delete(p_maxabrv + oldi + t_abrv, nid, db=self.indxdb)
                        self.layrslab.delete(tp_maxabrv + oldi, nid, db=self.indxdb)
                        self.layrslab.delete(ftp_maxabrv + oldi, nid, db=self.indxdb)

                if oldvirts is not None:
                    self.stortypes[oldt].delTagPropVirtIndxVals(nid, form, tag, t_abrv, prop, oldvirts)
        else:
            sode['tagprops'][tag] = {}

        if (antitags := sode.get('antitagprops')) is not None:
            if (antiprops := antitags.get(tag)) is not None:
                tomb = antiprops.pop(prop, None)
                if tomb is not None:
                    self.layrslab.delete(INDX_TOMB + ftp_abrv, nid, db=self.indxdb)

                    if len(antiprops) == 0:
                        antitags.pop(tag)

        sode['tagprops'][tag][prop] = (valu, stortype, virts)
        self.dirty[nid] = sode

        kvpairs = []

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        for indx in self.getStorIndx(stortype, valu):
            kvpairs.append((p_abrv + indx + t_abrv, nid))
            kvpairs.append((tp_abrv + indx, nid))
            kvpairs.append((ftp_abrv + indx, nid))

            self.indxcounts.inc(p_abrv)
            self.indxcounts.inc(tp_abrv)
            self.indxcounts.inc(ftp_abrv)

        if stortype == STOR_TYPE_IVAL:
            dura = self.ivaltype.getDurationIndx(valu)
            p_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, None, None, prop)
            tp_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, None, tag, prop)
            ftp_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, form, tag, prop)

            kvpairs.append((p_duraabrv + dura + t_abrv, nid))
            kvpairs.append((tp_duraabrv + dura, nid))
            kvpairs.append((ftp_duraabrv + dura, nid))

            if oldv is None or oldv[1] != valu[1]:
                indx = indx[8:]
                p_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, None, None, prop)
                tp_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, None, tag, prop)
                ftp_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, form, tag, prop)

                kvpairs.append((p_maxabrv + indx + t_abrv, nid))
                kvpairs.append((tp_maxabrv + indx, nid))
                kvpairs.append((ftp_maxabrv + indx, nid))

        if virts is not None:
            if (virtkeys := self.stortypes[stortype].getTagPropVirtIndxVals(nid, form, tag, t_abrv, prop, virts)):
                kvpairs.extend(virtkeys)

        return kvpairs

    async def _editTagPropDel(self, nid, form, edit, sode, meta):

        tag, prop = edit[1]

        if (tp_dict := sode['tagprops'].get(tag)) is None or (oldv := tp_dict.pop(prop, None)) is None:
            self.mayDelNid(nid, sode)
            return ()

        (oldv, oldt, oldvirts) = oldv

        if len(tp_dict) == 0:
            sode['tagprops'].pop(tag)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        t_abrv = self.core.setIndxAbrv(INDX_TAG, None, tag)
        p_abrv = self.core.setIndxAbrv(INDX_TAGPROP, None, None, prop)
        tp_abrv = self.core.setIndxAbrv(INDX_TAGPROP, None, tag, prop)
        ftp_abrv = self.core.setIndxAbrv(INDX_TAGPROP, form, tag, prop)

        for oldi in self.getStorIndx(oldt, oldv):
            self.layrslab.delete(p_abrv + oldi + t_abrv, nid, db=self.indxdb)
            self.layrslab.delete(tp_abrv + oldi, nid, db=self.indxdb)
            self.layrslab.delete(ftp_abrv + oldi, nid, db=self.indxdb)

            self.indxcounts.inc(p_abrv, -1)
            self.indxcounts.inc(tp_abrv, -1)
            self.indxcounts.inc(ftp_abrv, -1)

        if oldt == STOR_TYPE_IVAL:
            dura = self.ivaltype.getDurationIndx(oldv)
            p_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, None, None, prop)
            tp_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, None, tag, prop)
            ftp_duraabrv = self.core.setIndxAbrv(INDX_IVAL_DURATION, form, tag, prop)

            self.layrslab.delete(p_duraabrv + dura + t_abrv, nid, db=self.indxdb)
            self.layrslab.delete(tp_duraabrv + dura, nid, db=self.indxdb)
            self.layrslab.delete(ftp_duraabrv + dura, nid, db=self.indxdb)

            indx = oldi[8:]
            p_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, None, None, prop)
            tp_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, None, tag, prop)
            ftp_maxabrv = self.core.setIndxAbrv(INDX_IVAL_MAX, form, tag, prop)

            self.layrslab.delete(p_maxabrv + indx + t_abrv, nid, db=self.indxdb)
            self.layrslab.delete(tp_maxabrv + indx, nid, db=self.indxdb)
            self.layrslab.delete(ftp_maxabrv + indx, nid, db=self.indxdb)

        if oldvirts is not None:
            self.stortypes[oldt].delTagPropVirtIndxVals(nid, form, tag, t_abrv, prop, oldvirts)

        return ()

    async def _editTagPropTomb(self, nid, form, edit, sode, meta):

        tag, prop = edit[1]

        if (antitags := sode.get('antitagprops')) is not None:
            if (antiprops := antitags.get(tag)) is not None and prop in antiprops:
                return ()

        abrv = self.core.setIndxAbrv(INDX_TAGPROP, form, tag, prop)

        kvpairs = [(INDX_TOMB + abrv, nid)]

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        if antitags is None or antiprops is None:
            sode['antitagprops'][tag] = {}

        # set the tombstone before dropping the live value so mayDelNid() keeps the sode
        sode['antitagprops'][tag][prop] = True
        self.dirty[nid] = sode

        # a tombstone hides the tagprop, so a value this layer still holds for it is
        # unreachable. dropping it keeps the tombstone and live rows mutually exclusive.
        await self._editTagPropDel(nid, form, (EDIT_TAGPROP_DEL, (tag, prop)), sode, None)

        return kvpairs

    async def _editTagPropTombDel(self, nid, form, edit, sode, meta):

        tag, prop = edit[1]

        if (antitags := sode.get('antitagprops')) is None:
            self.mayDelNid(nid, sode)
            return ()

        if (antiprops := antitags.get(tag)) is None or antiprops.pop(prop, None) is None:
            self.mayDelNid(nid, sode)
            return ()

        if len(antiprops) == 0:
            antitags.pop(tag)

        abrv = self.core.setIndxAbrv(INDX_TAGPROP, form, tag, prop)

        self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editNodeDataSet(self, nid, form, edit, sode, meta):

        name, valu = edit[1]
        abrv = self.core.setIndxAbrv(INDX_NODEDATA, name)

        await self.dataslab.put(nid + abrv + FLAG_NORM, s_msgpack.en(valu), db=self.nodedata)
        await self.dataslab.put(abrv + FLAG_NORM, nid, db=self.dataname)

        if self.dataslab.delete(abrv + FLAG_TOMB, nid, db=self.dataname):
            self.dataslab.delete(nid + abrv + FLAG_TOMB, db=self.nodedata)
            self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        self.dirty[nid] = sode

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            return ((formabrv, nid),)

        return ()

    async def _editNodeDataDel(self, nid, form, edit, sode, meta):

        name = edit[1][0]
        abrv = self.core.setIndxAbrv(INDX_NODEDATA, name)

        if self.dataslab.delete(nid + abrv + FLAG_NORM, db=self.nodedata):
            self.dataslab.delete(abrv + FLAG_NORM, nid, db=self.dataname)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editNodeDataTomb(self, nid, form, edit, sode, meta):

        name = edit[1][0]
        abrv = self.core.setIndxAbrv(INDX_NODEDATA, name)

        if self.dataslab.delete(nid + abrv + FLAG_NORM, db=self.nodedata):
            self.dataslab.delete(abrv + FLAG_NORM, nid, db=self.dataname)

        if not await self.dataslab.put(abrv + FLAG_TOMB, nid, db=self.dataname):
            return ()

        await self.dataslab.put(nid + abrv + FLAG_TOMB, s_msgpack.en(None), db=self.nodedata)
        self.dirty[nid] = sode

        kvpairs = [(INDX_TOMB + abrv, nid)]

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        return kvpairs

    async def _editNodeDataTombDel(self, nid, form, edit, sode, meta):

        name = edit[1][0]
        abrv = self.core.setIndxAbrv(INDX_NODEDATA, name)

        if not self.dataslab.delete(abrv + FLAG_TOMB, nid, db=self.dataname):
            self.mayDelNid(nid, sode)
            return ()

        self.dataslab.delete(nid + abrv + FLAG_TOMB, db=self.nodedata)
        self.layrslab.delete(INDX_TOMB + abrv, nid, db=self.indxdb)

        if not self.mayDelNid(nid, sode):
            self.dirty[nid] = sode

        return ()

    async def _editNodeEdgeAdd(self, nid, form, edit, sode, meta):

        verb, n2nid = edit[1]
        n2nid = s_common.int64en(n2nid)

        vabrv = self.core.setIndxAbrv(INDX_EDGE_VERB, verb)

        if self.layrslab.hasdup(self.edgen1abrv + FLAG_NORM + nid + vabrv, n2nid, db=self.indxdb):
            return ()

        n2sode = self._genStorNode(n2nid)

        if self.layrslab.delete(INDX_TOMB + vabrv + nid, n2nid, db=self.indxdb):
            self._delNodeEdgeTomb(nid, form, verb, vabrv, n2nid, sode, maydel=False)

        self.dirty[nid] = sode
        self.dirty[n2nid] = n2sode

        kvpairs = [
            (vabrv + FLAG_NORM + nid, n2nid),
            (self.edgen1abrv + FLAG_NORM + nid + vabrv, n2nid),
            (self.edgen2abrv + FLAG_NORM + n2nid + vabrv, nid),
        ]

        formabrv = self.core.setIndxAbrv(INDX_FORM, form)

        if sode.get('form') is None:
            sode['form'] = form
            kvpairs.append((formabrv, nid))

        self.indxcounts.inc(vabrv, 1)
        self.indxcounts.inc(INDX_EDGE_N1 + formabrv + vabrv, 1)

        if (n2form := n2sode.get('form')) is None:
            n2form = self.core.getNidNdef(n2nid)[0]
            n2sode['form'] = n2form
            n2formabrv = self.core.setIndxAbrv(INDX_FORM, n2form)
            kvpairs.append((n2formabrv, n2nid))
        else:
            n2formabrv = self.core.setIndxAbrv(INDX_FORM, n2form)

        if (n1cnts := sode['n1verbs'].get(verb)) is None:
            n1cnts = sode['n1verbs'][verb] = {}

        if (n2cnts := n2sode['n2verbs'].get(verb)) is None:
            n2cnts = n2sode['n2verbs'][verb] = {}

        n1cnts[n2form] = n1cnts.get(n2form, 0) + 1
        n2cnts[form] = n2cnts.get(form, 0) + 1

        self.indxcounts.inc(INDX_EDGE_N2 + n2formabrv + vabrv, 1)
        self.indxcounts.inc(INDX_EDGE_N1N2 + formabrv + vabrv + n2formabrv, 1)

        return kvpairs

    def _delNodeEdgeCounts(self, nid, form, verb, n2nid, sode, keys, maydel=True):
        '''
        Decrement the per node edge verb counts for an edge within this layer.

        Args:
            keys (tuple): The sode count names, ('n1verbs', 'n2verbs') or the anti equivalents.
            maydel (bool): Allow the nid to be removed once it has no counts left.

        Notes:
            A tombstone handler must use maydel=False, since mayDelNid() may clear
            the sode which it is still populating.

        Returns:
            str: The form of the n2 node.
        '''
        n1key, n2key = keys

        n2sode = self._genStorNode(n2nid)
        if (n2form := n2sode.get('form')) is None:
            n2form = self.core.getNidNdef(n2nid)[0]

        n1cnts = sode[n1key][verb]
        n2cnts = n2sode[n2key][verb]

        newvalu = n1cnts.get(n2form, 0) - 1
        if newvalu == 0:
            n1cnts.pop(n2form)
            if not n1cnts:
                sode[n1key].pop(verb)
                if maydel and not self.mayDelNid(nid, sode):
                    self.dirty[nid] = sode
        else:
            n1cnts[n2form] = newvalu
            self.dirty[nid] = sode

        newvalu = n2cnts.get(form, 0) - 1
        if newvalu == 0:
            n2cnts.pop(form)
            if not n2cnts:
                n2sode[n2key].pop(verb)
                if maydel and not self.mayDelNid(n2nid, n2sode):
                    self.dirty[n2nid] = n2sode
        else:
            n2cnts[form] = newvalu
            self.dirty[n2nid] = n2sode

        return n2form

    def _delNodeEdgeLive(self, nid, form, verb, vabrv, n2nid, sode, maydel=True):
        '''
        Delete the live index rows and counts for an edge within this layer.

        Notes:
            The caller is expected to have removed the verb index row already, since
            that delete is used to test for the edge.
        '''
        self.layrslab.delete(self.edgen1abrv + FLAG_NORM + nid + vabrv, n2nid, db=self.indxdb)
        self.layrslab.delete(self.edgen2abrv + FLAG_NORM + n2nid + vabrv, nid, db=self.indxdb)

        keys = ('n1verbs', 'n2verbs')
        n2form = self._delNodeEdgeCounts(nid, form, verb, n2nid, sode, keys, maydel=maydel)

        formabrv = self.core.setIndxAbrv(INDX_FORM, form)
        n2formabrv = self.core.setIndxAbrv(INDX_FORM, n2form)

        self.indxcounts.inc(vabrv, -1)
        self.indxcounts.inc(INDX_EDGE_N1 + formabrv + vabrv, -1)
        self.indxcounts.inc(INDX_EDGE_N2 + n2formabrv + vabrv, -1)
        self.indxcounts.inc(INDX_EDGE_N1N2 + formabrv + vabrv + n2formabrv, -1)

    def _delNodeEdgeTomb(self, nid, form, verb, vabrv, n2nid, sode, maydel=True):
        '''
        Delete the tombstone index rows and counts for an edge within this layer.

        Notes:
            The caller is expected to have removed the INDX_TOMB row already, since
            that delete is used to test for the tombstone.
        '''
        self.layrslab.delete(vabrv + FLAG_TOMB + nid, n2nid, db=self.indxdb)
        self.layrslab.delete(self.edgen1abrv + FLAG_TOMB + nid + vabrv, n2nid, db=self.indxdb)
        self.layrslab.delete(self.edgen2abrv + FLAG_TOMB + n2nid + vabrv, nid, db=self.indxdb)

        keys = ('n1antiverbs', 'n2antiverbs')
        self._delNodeEdgeCounts(nid, form, verb, n2nid, sode, keys, maydel=maydel)

        self.indxcounts.inc(INDX_TOMB + vabrv, -1)

    async def _editNodeEdgeDel(self, nid, form, edit, sode, meta):

        verb, n2nid = edit[1]
        n2nid = s_common.int64en(n2nid)

        vabrv = self.core.setIndxAbrv(INDX_EDGE_VERB, verb)

        if not self.layrslab.delete(vabrv + FLAG_NORM + nid, n2nid, db=self.indxdb):
            self.mayDelNid(nid, sode)
            return ()

        self._delNodeEdgeLive(nid, form, verb, vabrv, n2nid, sode)

        return ()

    async def _editNodeEdgeTomb(self, nid, form, edit, sode, meta):

        verb, n2nid = edit[1]
        n2nid = s_common.int64en(n2nid)

        vabrv = self.core.setIndxAbrv(INDX_EDGE_VERB, verb)

        if self.layrslab.delete(vabrv + FLAG_NORM + nid, n2nid, db=self.indxdb):
            self._delNodeEdgeLive(nid, form, verb, vabrv, n2nid, sode, maydel=False)

        if not await self.layrslab.put(INDX_TOMB + vabrv + nid, n2nid, db=self.indxdb):
            return ()

        n2sode = self._genStorNode(n2nid)

        self.dirty[nid] = sode
        self.dirty[n2nid] = n2sode

        kvpairs = [
            (vabrv + FLAG_TOMB + nid, n2nid),
            (self.edgen1abrv + FLAG_TOMB + nid + vabrv, n2nid),
            (self.edgen2abrv + FLAG_TOMB + n2nid + vabrv, nid),
        ]

        self.indxcounts.inc(INDX_TOMB + vabrv)

        if sode.get('form') is None:
            sode['form'] = form
            formabrv = self.core.setIndxAbrv(INDX_FORM, form)
            kvpairs.append((formabrv, nid))

        if (n2form := n2sode.get('form')) is None:
            n2form = self.core.getNidNdef(n2nid)[0]
            n2sode['form'] = n2form
            n2formabrv = self.core.setIndxAbrv(INDX_FORM, n2form)
            kvpairs.append((n2formabrv, n2nid))

        if (n1cnts := sode['n1antiverbs'].get(verb)) is None:
            n1cnts = sode['n1antiverbs'][verb] = {}

        if (n2cnts := n2sode['n2antiverbs'].get(verb)) is None:
            n2cnts = n2sode['n2antiverbs'][verb] = {}

        n1cnts[n2form] = n1cnts.get(n2form, 0) + 1
        n2cnts[form] = n2cnts.get(form, 0) + 1

        return kvpairs

    async def _editNodeEdgeTombDel(self, nid, form, edit, sode, meta):

        verb, n2nid = edit[1]
        n2nid = s_common.int64en(n2nid)

        vabrv = self.core.setIndxAbrv(INDX_EDGE_VERB, verb)

        if not self.layrslab.delete(INDX_TOMB + vabrv + nid, n2nid, db=self.indxdb):
            self.mayDelNid(nid, sode)
            return ()

        self._delNodeEdgeTomb(nid, form, verb, vabrv, n2nid, sode)

        return ()

    async def getEdgeVerbs(self):
        for byts, abrv in self.core.indxabrv.iterByPref(INDX_EDGE_VERB):
            if self.indxcounts.get(abrv) > 0:
                yield s_msgpack.un(byts[2:])[0]

    async def getEdges(self, verb=None):

        if verb is None:
            for lkey, lval, tomb in self._scanEdgeIndx(self.edgen1abrv):
                yield lkey[-16:-8], lkey[-8:], lval, tomb
            return

        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
        except s_exc.NoSuchAbrv:
            return

        for lkey, lval, tomb in self._scanEdgeIndx(vabrv):
            # n1nid, verbabrv, n2nid, tomb
            yield lkey[-8:], vabrv, lval, tomb

    async def getTagsByPref(self, pref, depth=0):
        try:
            abrv = self.core.getIndxAbrv(INDX_PROP, 'syn:tag', None)
        except s_exc.NoSuchAbrv:
            return

        fullpref = abrv + pref.encode()

        async for lkey in self.layrslab.scanKeysByHierPref(fullpref, depth=depth, db=self.indxdb, nodup=True):
            yield lkey[8:].decode()

    async def _delNodeEdges(self, nid, form, sode):

        formabrv = self.core.setIndxAbrv(INDX_FORM, form)

        sode.pop('n1verbs', None)
        sode.pop('n1antiverbs', None)

        for lkey, n2nid, istomb in self._scanEdgeIndx(self.edgen1abrv, pref=nid):
            await asyncio.sleep(0)

            tomb = FLAG_TOMB if istomb else FLAG_NORM
            vabrv = lkey[-8:]

            self.layrslab.delete(vabrv + tomb + nid, n2nid, db=self.indxdb)
            self.layrslab.delete(self.edgen1abrv + tomb + nid + vabrv, n2nid, db=self.indxdb)
            self.layrslab.delete(self.edgen2abrv + tomb + n2nid + vabrv, nid, db=self.indxdb)

            verb = self.core.getAbrvIndx(vabrv)[0]
            n2sode = self._genStorNode(n2nid)

            if istomb:
                self.layrslab.delete(INDX_TOMB + vabrv + nid, n2nid, db=self.indxdb)
                n2cnts = n2sode['n2antiverbs'][verb]
                newvalu = n2cnts.get(form, 0) - 1
                if newvalu == 0:
                    n2cnts.pop(form)
                    if not n2cnts:
                        n2sode['n2antiverbs'].pop(verb)
                        if not self.mayDelNid(n2nid, n2sode):
                            self.dirty[n2nid] = n2sode
                else:
                    n2cnts[form] = newvalu
                    self.dirty[n2nid] = n2sode

                # a tombstone is only counted by the tombstone verb count (see
                # _delNodeEdgeTomb) so the live edge counts are left alone here
                self.indxcounts.inc(INDX_TOMB + vabrv, -1)
                continue

            n2cnts = n2sode['n2verbs'][verb]
            newvalu = n2cnts.get(form, 0) - 1
            if newvalu == 0:
                n2cnts.pop(form)
                if not n2cnts:
                    n2sode['n2verbs'].pop(verb)
                    if not self.mayDelNid(n2nid, n2sode):
                        self.dirty[n2nid] = n2sode
            else:
                n2cnts[form] = newvalu
                self.dirty[n2nid] = n2sode

            self.indxcounts.inc(vabrv, -1)
            self.indxcounts.inc(INDX_EDGE_N1 + formabrv + vabrv, -1)

            if (n2form := n2sode.get('form')) is None:
                n2form = self.core.getNidNdef(n2nid)[0]

            n2formabrv = self.core.setIndxAbrv(INDX_FORM, n2form)
            self.indxcounts.inc(INDX_EDGE_N2 + n2formabrv + vabrv, -1)
            self.indxcounts.inc(INDX_EDGE_N1N2 + formabrv + vabrv + n2formabrv, -1)

    def getStorIndx(self, stortype, valu, virts=None):

        if stortype & STOR_FLAG_ARRAY:

            retn = []
            realtype = stortype & STOR_MASK_ARRAY

            if realtype == STOR_TYPE_POLY:
                # forward each member's hidden virts (e.g. a comp member's
                # _stortypes) so it can be indexed without resolving its type.
                elemvirts = virts.get('_elemvirts')
                for i, (atyp, aval) in enumerate(zip(virts['_stortypes'], valu)):
                    avirts = elemvirts[i] if elemvirts is not None else None
                    retn.extend(self.getStorIndx(atyp, aval, virts=avirts))
            else:
                [retn.extend(self.getStorIndx(realtype, aval)) for aval in valu]

            return retn

        elif stortype & STOR_FLAG_POLY:

            realtype = stortype & STOR_MASK_POLY

            sbyts = realtype.to_bytes(2, 'big')
            typeabrv = self.core.setIndxAbrv(INDX_PROP, valu[0], None)

            retn = []
            for indx in self.getStorIndx(realtype, valu[1], virts=virts):
                retn.append(sbyts + typeabrv + indx)

            return retn

        elif stortype == STOR_TYPE_COMP:

            # virts may be absent here: getStorIndx is also reached without virts
            # from generic local paths (index verify/reindex and prop/array/tagprop
            # counts), where the comp folds via the (present) model instead.
            stortypes = virts.get('_stortypes') if virts is not None else None
            return self.stortypes[stortype].indx(valu, stortypes)

        return self.stortypes[stortype].indx(valu)

    def _scanEdgeIndx(self, abrv, pref=b''):
        '''
        Yield (lkey, lval, tomb) rows from an edge index.

        Notes:
            The tombstone flag is stored ahead of the rest of the key so that the
            rows may be yielded in sorted order. The values are sorted by the key
            bytes which follow the flag and then by dup value, which is the order
            that the view layer merge requires. A tombstone is yielded ahead of
            the row it hides.
        '''
        offs = len(abrv) + 1

        def rows(flag):
            for lkey, lval in self.layrslab.scanByPref(abrv + flag + pref, db=self.indxdb):
                yield lkey, lval, flag == FLAG_TOMB

        # heapq.merge() is stable, so passing the tombstones first breaks ties in
        # their favor.
        return heapq.merge(rows(FLAG_TOMB), rows(FLAG_NORM), key=lambda item: (item[0][offs:], item[1]))

    def _scanEdgeVerbs(self, abrv, nid):
        '''
        Yield (lkey, tomb) keys from an edge index, one per verb, in verb order.
        '''
        def keys(flag):
            for lkey in self.layrslab.scanKeysByPref(abrv + flag + nid, db=self.indxdb, nodup=True):
                yield lkey, flag == FLAG_TOMB

        offs = len(abrv) + 1
        return heapq.merge(keys(FLAG_TOMB), keys(FLAG_NORM), key=lambda item: item[0][offs:])

    async def iterNodeEdgesN1(self, nid, verb=None):

        pref = nid
        if verb is not None:
            try:
                pref += self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
            except s_exc.NoSuchAbrv:
                return

        for lkey, n2nid, tomb in self._scanEdgeIndx(self.edgen1abrv, pref=pref):
            yield lkey[-8:], n2nid, tomb

    async def iterNodeEdgesN2(self, nid, verb=None):

        pref = nid
        if verb is not None:
            try:
                pref += self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
            except s_exc.NoSuchAbrv:
                return

        for lkey, n1nid, tomb in self._scanEdgeIndx(self.edgen2abrv, pref=pref):
            yield lkey[-8:], n1nid, tomb

    async def iterEdgeVerbs(self, n1nid, n2nid):
        for lkey, tomb in self._scanEdgeVerbs(self.edgen1abrv, n1nid):
            if self.layrslab.hasdup(lkey, n2nid, db=self.indxdb):
                yield lkey[-8:], tomb

    async def iterNodeEdgeVerbsN1(self, nid):
        for lkey, tomb in self._scanEdgeVerbs(self.edgen1abrv, nid):
            yield lkey[-8:], tomb

    async def hasNodeEdge(self, n1nid, verb, n2nid):
        try:
            vabrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
        except s_exc.NoSuchAbrv:
            return None

        if self.layrslab.hasdup(self.edgen1abrv + FLAG_NORM + n1nid + vabrv, n2nid, db=self.indxdb):
            return True

        elif self.layrslab.hasdup(self.edgen1abrv + FLAG_TOMB + n1nid + vabrv, n2nid, db=self.indxdb):
            return False

    async def iterFormRows(self, form, stortype=None, startvalu=None):
        '''
        Yields nid, valu tuples of nodes of a single form, optionally (re)starting at startvalu.

        Args:
            form (str):  A form name.
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        try:
            indxby = IndxByForm(self, form)

        except s_exc.NoSuchAbrv:
            return

        async for item in self._iterRows(indxby, stortype=stortype, startvalu=startvalu):
            yield item

    async def iterPropRows(self, form, prop, stortype=None, startvalu=None):
        '''
        Yields nid, valu tuples of nodes with a particular secondary property, optionally (re)starting at startvalu.

        If stortype is provided and is a poly flagged stortype, only property values of that specific stortype
        will be yielded.

        Args:
            form (str):  A form name.
            prop (str):  A property name.
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        try:
            if stortype is not None and stortype & STOR_FLAG_POLY:
                indxby = IndxByPoly(self, form, prop, stortype & STOR_MASK_POLY)
            else:
                indxby = IndxByProp(self, form, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self._iterRows(indxby, stortype=stortype, startvalu=startvalu):
            yield item

    async def iterTagRows(self, tag, form=None, starttupl=None):
        '''
        Yields (nid, valu) values that match a tag and optional form.

        Args:
            tag (str): the tag to match
            form (Optional[str]):  if present, only yields nids of nodes that match the form.
            starttupl (Optional[Tuple[nid, Tuple[int, int, int] | Tuple[None, None, None]]]): if present, (re)starts the stream of values there.

        Yields:
            (nid, valu)
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_TAG, form, tag)
        except s_exc.NoSuchAbrv:
            return

        abrvlen = len(abrv)
        ivallen = self.ivaltimetype.size

        nonetupl = (None, None, None)
        startkey = None
        startvalu = None

        if starttupl is not None:
            (nid, valu) = starttupl
            startvalu = nid
            if valu != (None, None, None):
                minindx = self.ivaltimetype.getIntIndx(valu[0])
                maxindx = self.ivaltimetype.getIntIndx(valu[1])
                startkey = minindx + maxindx

        for lkey, nid in self.layrslab.scanByPref(abrv, startkey=startkey, startvalu=startvalu, db=self.indxdb):
            await asyncio.sleep(0)

            if len(lkey) == abrvlen:
                yield nid, nonetupl
                continue

            yield nid, self.ivaltype.decodeIndx(lkey[abrvlen:])

    async def iterTagPropRows(self, tag, prop, form=None, stortype=None, startvalu=None):
        '''
        Yields (nid, valu) that match a tag:prop, optionally (re)starting at startvalu.

        Args:
            tag (str):  tag name
            prop (str):  prop name
            form (Optional[str]):  optional form name
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any):  The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple(nid, valu)]
        '''
        try:
            indxby = IndxByTagProp(self, form, tag, prop)

        except s_exc.NoSuchAbrv:
            return

        async for item in self._iterRows(indxby, stortype=stortype, startvalu=startvalu):
            yield item

    async def _iterRows(self, indxby, stortype=None, startvalu=None):
        '''
        Args:
            stortype (Optional[int]): a STOR_TYPE_* integer representing the type of form:prop
            startvalu (Any): The value to start at.  May only be not None if stortype is not None.

        Returns:
            AsyncIterator[Tuple[nid,valu]]
        '''
        assert stortype is not None or startvalu is None

        abrv = indxby.abrv
        abrvlen = indxby.abrvlen
        startbytz = None

        if startvalu is not None:
            stortype = indxby.getStorType()
            startbytz = stortype.indx(startvalu)[0]

            if isinstance(indxby, IndxByPoly):
                startbytz = startbytz[2:]

        for key, nid in self.layrslab.scanByPref(abrv, startkey=startbytz, db=indxby.db):

            await asyncio.sleep(0)

            valu = indxby.getNodeValu(nid, lkey=key)
            if valu is s_common.novalu:
                continue

            yield nid, valu

    async def getNodeData(self, nid, name):
        '''
        Return a single element of a nid's node data
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_NODEDATA, name)
        except s_exc.NoSuchAbrv:
            return False, None, None

        byts = self.dataslab.get(nid + abrv + FLAG_NORM, db=self.nodedata)
        if byts is None:
            if self.dataslab.get(nid + abrv + FLAG_TOMB, db=self.nodedata):
                return True, None, True
            return False, None, None

        return True, s_msgpack.un(byts), False

    async def iterNodeData(self, nid):
        '''
        Return a generator of all a node's data by nid.
        '''
        for lkey, byts in self.dataslab.scanByPref(nid, db=self.nodedata):
            abrv = lkey[8:-1]
            valu = s_msgpack.un(byts)
            yield abrv, valu, lkey[-1:] == FLAG_TOMB

    async def iterNodeDataKeys(self, nid):
        '''
        Return a generator of all a nid's node data keys
        '''
        for lkey in self.dataslab.scanKeysByPref(nid, db=self.nodedata):
            abrv = lkey[8:-1]
            yield abrv, lkey[-1:] == FLAG_TOMB

    async def iterPropTombstones(self, form, prop):
        try:
            abrv = self.core.getIndxAbrv(INDX_PROP, form, prop)
        except s_exc.NoSuchAbrv:
            return

        for _, nid in self.layrslab.scanByPref(INDX_TOMB + abrv, db=self.indxdb):
            await asyncio.sleep(0)
            yield nid

    async def iterTagTombstones(self, tag):
        '''
        Yield the nid of each node in this layer with a tombstone for the given tag.
        '''
        # tag tombstones are stored under the form agnostic (None, tag) abrv
        try:
            abrv = self.core.getIndxAbrv(INDX_TAG, None, tag)
        except s_exc.NoSuchAbrv:
            return

        for _, nid in self.layrslab.scanByPref(INDX_TOMB + abrv, db=self.indxdb):
            await asyncio.sleep(0)
            yield nid

    async def iterEdgeTombstones(self, verb=None):
        if verb is not None:
            try:
                abrv = self.core.getIndxAbrv(INDX_EDGE_VERB, verb)
            except s_exc.NoSuchAbrv:
                return

            for lkey in self.layrslab.scanKeysByPref(INDX_TOMB + abrv, db=self.indxdb):
                n1nid = s_common.int64un(lkey[10:18])
                for _, n2nid in self.layrslab.scanByDups(lkey, db=self.indxdb):
                    yield (n1nid, verb, s_common.int64un(n2nid))
            return

        for byts, abrv in self.core.indxabrv.iterByPref(INDX_EDGE_VERB):
            if self.indxcounts.get(INDX_TOMB + abrv) == 0:
                continue

            verb = s_msgpack.un(byts[2:])[0]

            for lkey in self.layrslab.scanKeysByPref(INDX_TOMB + abrv, db=self.indxdb):
                n1nid = s_common.int64un(lkey[10:18])
                for _, n2nid in self.layrslab.scanByDups(lkey, db=self.indxdb):
                    yield (n1nid, verb, s_common.int64un(n2nid))

    async def iterTombstones(self):

        for lkey in self.layrslab.scanKeysByPref(INDX_TOMB, db=self.indxdb):
            byts = self.core.indxabrv.abrvToByts(lkey[2:10])
            tombtype = byts[:2]
            tombinfo = s_msgpack.un(byts[2:])

            # nids are yielded as ints, matching iterEdgeTombstones() and $node.nid
            if tombtype == INDX_EDGE_VERB:
                n1nid = s_common.int64un(lkey[10:18])

                for _, n2nid in self.layrslab.scanByDups(lkey, db=self.indxdb):
                    yield (n1nid, tombtype, (tombinfo[0], s_common.int64un(n2nid)))

            else:

                for _, nid in self.layrslab.scanByDups(lkey, db=self.indxdb):
                    yield (s_common.int64un(nid), tombtype, tombinfo)

    async def confirmLayerEditPerms(self, user, gateiden, delete=False):
        if user.allowed(('node',), gateiden=gateiden, deepdeny=True):
            return

        perm_del_form = ('node', 'del')
        perm_del_prop = ('node', 'prop', 'del')
        perm_del_tag = ('node', 'tag', 'del')
        perm_del_ndata = ('node', 'data', 'del')
        perm_del_edge = ('node', 'edge', 'del')

        perm_add_form = ('node', 'add')
        perm_add_prop = ('node', 'prop', 'set')
        perm_add_tag = ('node', 'tag', 'add')
        perm_add_ndata = ('node', 'data', 'set')
        perm_add_edge = ('node', 'edge', 'add')

        if all((
            (allow_add_forms := user.allowed(perm_add_form, gateiden=gateiden, deepdeny=True)),
            (allow_add_props := user.allowed(perm_add_prop, gateiden=gateiden, deepdeny=True)),
            (allow_add_tags := user.allowed(perm_add_tag, gateiden=gateiden, deepdeny=True)),
            (allow_add_ndata := user.allowed(perm_add_ndata, gateiden=gateiden, deepdeny=True)),
            (allow_add_edges := user.allowed(perm_add_edge, gateiden=gateiden, deepdeny=True)),

            (allow_del_forms := user.allowed(perm_del_form, gateiden=gateiden, deepdeny=True)),
            (allow_del_props := user.allowed(perm_del_prop, gateiden=gateiden, deepdeny=True)),
            (allow_del_tags := user.allowed(perm_del_tag, gateiden=gateiden, deepdeny=True)),
            (allow_del_ndata := user.allowed(perm_del_ndata, gateiden=gateiden, deepdeny=True)),
            (allow_del_edges := user.allowed(perm_del_edge, gateiden=gateiden, deepdeny=True)),
        )):
            return

        if delete:
            perm_forms = perm_del_form
            allow_forms = allow_del_forms

            allow_props = allow_del_props

            perm_tags = perm_del_tag
            allow_tags = allow_del_tags

            perm_ndata = perm_del_ndata
            allow_ndata = allow_del_ndata

            perm_edges = perm_del_edge
            allow_edges = allow_del_edges
        else:
            perm_forms = perm_add_form
            allow_forms = allow_add_forms

            allow_props = allow_add_props

            perm_tags = perm_add_tag
            allow_tags = allow_add_tags

            perm_ndata = perm_add_ndata
            allow_ndata = allow_add_ndata

            perm_edges = perm_add_edge
            allow_edges = allow_add_edges

        # nodes & props
        if not allow_forms or not allow_props:
            async for form, prop in s_coro.pause(self.getFormProps()):
                if form is None: # pragma: no cover
                    continue

                if prop:
                    if allow_props:
                        continue

                    realform = self.core.model.form(form)
                    if not realform: # pragma: no cover
                        mesg = f'Invalid form: {form}'
                        raise s_exc.NoSuchForm(mesg=mesg, form=form)

                    realprop = realform.prop(prop)
                    if not realprop: # pragma: no cover
                        mesg = f'Invalid prop: {form}:{prop}'
                        raise s_exc.NoSuchProp(mesg=mesg, form=form, prop=prop)

                    if delete:
                        user.confirm(realprop.delperm, gateiden=gateiden)
                    else:
                        user.confirm(realprop.setperm, gateiden=gateiden)

                elif not allow_forms:
                    user.confirm(perm_forms + (form,), gateiden=gateiden)

        # tagprops
        if not allow_tags:
            async for tag, prop in s_coro.pause(self.getTagProps()):
                perm = perm_tags + tuple(tag.split('.'))
                user.confirm(perm, gateiden=gateiden)

        # nodedata
        if not allow_ndata:
            async for abrv in s_coro.pause(self.dataslab.scanKeys(db=self.dataname, nodup=True)):
                if abrv[8:] == FLAG_TOMB:
                    continue

                key = self.core.getAbrvIndx(abrv[:8])
                perm = perm_ndata + key
                user.confirm(perm, gateiden=gateiden)

        # edges
        if not allow_edges:
            async for verb in s_coro.pause(self.getEdgeVerbs()):
                perm = perm_edges + (verb,)
                user.confirm(perm, gateiden=gateiden)

        # tombstones
        async for lkey in s_coro.pause(self.layrslab.scanKeysByPref(INDX_TOMB, db=self.indxdb, nodup=True)):
            byts = self.core.indxabrv.abrvToByts(lkey[2:10])
            tombtype = byts[:2]
            tombinfo = s_msgpack.un(byts[2:])

            if tombtype == INDX_PROP:
                (form, prop) = tombinfo
                if delete:
                    if prop:
                        perm = perm_add_prop + tombinfo
                    else:
                        perm = perm_add_form + (form,)
                    allowed = allow_del_props
                else:
                    if prop:
                        perm = perm_del_prop + tombinfo
                    else:
                        perm = perm_del_form + (form,)
                    allowed = allow_add_props

            elif tombtype == INDX_TAG:
                if delete:
                    perm = perm_add_tag + tuple(tombinfo[1].split('.'))
                    allowed = allow_del_tags
                else:
                    perm = perm_del_tag + tuple(tombinfo[1].split('.'))
                    allowed = allow_add_tags

            elif tombtype == INDX_TAGPROP:
                if delete:
                    perm = perm_add_tag + tombinfo[1:]
                    allowed = allow_del_tags
                else:
                    perm = perm_del_tag + tombinfo[1:]
                    allowed = allow_add_tags

            elif tombtype == INDX_NODEDATA:
                if delete:
                    perm = perm_add_ndata + tombinfo
                    allowed = allow_del_ndata
                else:
                    perm = perm_del_ndata + tombinfo
                    allowed = allow_add_ndata

            elif tombtype == INDX_EDGE_VERB:
                if delete:
                    perm = perm_add_edge + tombinfo
                    allowed = allow_del_edges
                else:
                    perm = perm_del_edge + tombinfo
                    allowed = allow_add_edges

            else:
                extra = self.core.getLogExtra(tombtype=tombtype, delete=delete, tombinfo=tombinfo)
                logger.debug(f'Encountered unknown tombstone type: {tombtype}.', extra=extra)
                continue

            if not allowed:
                user.confirm(perm, gateiden=gateiden)

        # tags
        # NB: tag perms should be yielded for every leaf on every node in the layer
        if not allow_tags:
            async with self.core.getSpooledDict() as tagdict:
                async for byts, abrv in s_coro.pause(self.core.indxabrv.iterByPref(INDX_TAG)):
                    (form, tag) = s_msgpack.un(byts[2:])
                    if form is None:
                        continue

                    async for _, nid in s_coro.pause(self.layrslab.scanByPref(abrv, db=self.indxdb)):
                        tags = list(tagdict.get(nid, []))
                        tags.append(tag)
                        await tagdict.set(nid, tags)

                # Iterate over each node and it's tags
                async for nid, tags in s_coro.pause(tagdict.items()):
                    leaf = {}

                    if len(tags) == 1:
                        # Easy optimization: If there's only one tag, then it's a
                        # leaf by default
                        perm = perm_tags + tuple(tags[0].split('.'))
                        user.confirm(perm, gateiden=gateiden)

                    else:
                        for tag in tags:
                            parts = tag.split('.')
                            for idx in range(1, len(parts) + 1):
                                key = tuple(parts[:idx])
                                leaf.setdefault(key, 0)
                                leaf[key] += 1

                        for key, count in leaf.items():
                            if count == 1:
                                perm = perm_tags + key
                                user.confirm(perm, gateiden=gateiden)

    async def iterLayerNodeEdits(self, meta=False):
        '''
        Scan the full layer and yield artificial sets of nodeedits.
        '''
        await self._saveDirtySodes()

        for nid, byts in self.layrslab.scanByFull(db=self.bynid):

            sode = s_msgpack.un(byts)
            ndef = self.core.getNidNdef(nid)

            form = ndef[0]

            edits = []
            intnid = s_common.int64un(nid)
            nodeedit = (intnid, form, edits)

            valt = sode.get('valu')
            if valt is not None:
                edits.append((EDIT_NODE_ADD, valt))

            elif sode.get('antivalu') is not None:
                edits.append((EDIT_NODE_TOMB, ()))
                yield nodeedit
                continue

            if meta and (mval := sode.get('meta')) is not None:
                if (cval := mval.get('created')) is not None:
                    (valu, stortype) = cval
                    edits.append((EDIT_META_SET, ('created', valu, stortype)))

            for prop, (valu, stortype, virts) in sode.get('props', {}).items():
                edits.append((EDIT_PROP_SET, (prop, valu, stortype, virts)))

            for prop in sode.get('antiprops', {}).keys():
                edits.append((EDIT_PROP_TOMB, (prop,)))

            for tag, tagv in sode.get('tags', {}).items():
                edits.append((EDIT_TAG_SET, (tag, tagv)))

            for tag in sode.get('antitags', {}).keys():
                edits.append((EDIT_TAG_TOMB, (tag,)))

            for tag, propdict in sode.get('tagprops', {}).items():
                for prop, (valu, stortype, virts) in propdict.items():
                    edits.append((EDIT_TAGPROP_SET, (tag, prop, valu, stortype, virts)))

            for tag, propdict in sode.get('antitagprops', {}).items():
                for prop in propdict.keys():
                    edits.append((EDIT_TAGPROP_TOMB, (tag, prop)))

            async for abrv, valu, tomb in self.iterNodeData(nid):
                prop = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_NODEDATA_TOMB, (prop,)))
                else:
                    edits.append((EDIT_NODEDATA_SET, (prop, valu)))

            async for abrv, n2nid, tomb in self.iterNodeEdgesN1(nid):
                verb = self.core.getAbrvIndx(abrv)[0]
                if tomb:
                    edits.append((EDIT_EDGE_TOMB, (verb, s_common.int64un(n2nid))))
                else:
                    edits.append((EDIT_EDGE_ADD, (verb, s_common.int64un(n2nid))))

                if len(edits) >= 100:
                    yield nodeedit
                    edits = []
                    nodeedit = (intnid, form, edits)

            yield nodeedit

    async def _wipeNodeData(self, nid, sode):
        '''
        Remove all node data for a nid
        '''
        for lkey, _ in self.dataslab.scanByPref(nid, db=self.nodedata):
            await asyncio.sleep(0)
            self.dataslab.delete(lkey, db=self.nodedata)
            self.dataslab.delete(lkey[8:], nid, db=self.dataname)

            if lkey[-1:] == FLAG_TOMB:
                self.layrslab.delete(INDX_TOMB + lkey[8:-1], nid, db=self.indxdb)

    async def getModelVers(self):
        return self.layrinfo.get('model:version', (-1, -1, -1))

    async def setModelVers(self, vers):
        self._reqNotReadOnly()
        return await self._push('layer:set:modelvers', vers)

    @s_nexus.Pusher.onPush('layer:set:modelvers')
    async def _setModelVers(self, vers):
        self.layrinfo['model:version'] = vers
        if not self.core.readonly:
            self.core.layerdefs.set(self.iden, self.layrinfo)

    async def getStorNodes(self):
        '''
        Yield (nid, sode) tuples for all the nodes with props/tags/tagprops stored in this layer.
        '''
        # flush any dirty sodes so we can yield them from the index in nid order
        await self._saveDirtySodes()

        for nid, byts in self.layrslab.scanByFull(db=self.bynid):
            await asyncio.sleep(0)
            yield nid, s_msgpack.un(byts)

    async def getStorNodesByForm(self, form):
        '''
        Yield (nid, sode) tuples for nodes of a given form with any data in this layer.
        '''
        try:
            abrv = self.core.getIndxAbrv(INDX_FORM, form)
        except s_exc.NoSuchAbrv:
            return

        for _, nid in self.layrslab.scanByDups(abrv, db=self.indxdb):
            sode = self.getStorNode(nid)
            yield nid, sode
            await asyncio.sleep(0)

    def getStorNode(self, nid):
        '''
        Return a *COPY* of the storage node (or an empty default dict).
        '''
        sode = self._getStorNode(nid)
        if sode is not None:
            return deepcopy(sode)
        return collections.defaultdict(dict)

    async def syncNodeEdits(self, offs, wait=True, compat=False, withmeta=False):
        async for item in self.core.syncLayerNodeEdits(self, offs, wait=wait, compat=compat, withmeta=withmeta):
            yield item

    @contextlib.asynccontextmanager
    async def getNodeEditWindow(self):
        async with await s_queue.Window.anit(maxsize=WINDOW_MAXSIZE) as wind:

            async def fini():
                self.windows.discard(wind)

            wind.onfini(fini)

            self.windows.add(wind)

            yield wind

    def getEditIndx(self):
        '''
        Return the offset of the last edit entry for this layer. Returns -1 if the layer is empty.
        '''
        return self.lastindx

    async def delete(self):
        '''
        Delete the underlying storage
        '''
        self.isdeleted = True
        await self.fini()

        if self.core.readonly:
            return

        shutil.rmtree(self.dirn, ignore_errors=True)
