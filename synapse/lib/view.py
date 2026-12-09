import shutil
import asyncio
import logging
import weakref
import contextlib
import collections

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.cell as s_cell
import synapse.lib.node as s_node
import synapse.lib.task as s_task
import synapse.lib.cache as s_cache
import synapse.lib.layer as s_layer
import synapse.lib.nexus as s_nexus
import synapse.lib.scope as s_scope
import synapse.lib.storm as s_storm
import synapse.lib.types as s_types
import synapse.lib.editor as s_editor
import synapse.lib.scrape as s_scrape
import synapse.lib.msgpack as s_msgpack
import synapse.lib.schemas as s_schemas
import synapse.lib.spooled as s_spooled
import synapse.lib.trigger as s_trigger
import synapse.lib.lmdbslab as s_lmdbslab
import synapse.lib.stormctrl as s_stormctrl
import synapse.lib.stormtypes as s_stormtypes

logger = logging.getLogger(__name__)

class ViewApi(s_cell.CellApi):

    async def __anit__(self, core, link, user, view):

        await s_cell.CellApi.__anit__(self, core, link, user)
        self.view = view
        self.allowedits = user.allowed(('node',), gateiden=view.wlyr.iden)

    async def storNodeEdits(self, edits, meta):

        if not self.allowedits:
            mesg = 'storNodeEdits() not allowed without node permission on layer.'
            raise s_exc.AuthDeny(mesg=mesg)

        if meta is None:
            meta = {}

        meta['time'] = s_common.now()
        meta['user'] = self.user.iden

        return await self.view.storNodeEdits(edits, meta)

    @s_cell.adminapi()
    async def saveNodeEdits(self, edits, meta):
        await self.view.reqValid()
        meta['link:user'] = self.user.iden
        user = meta.get('user', '')
        if not s_common.isguid(user):
            raise s_exc.BadArg(mesg=f'Meta argument requires user key to be a guid, got {user=}')
        return await self.view.saveNodeEdits(edits, meta)

    async def getCellIden(self):
        return self.view.iden

class View(s_nexus.Pusher):  # type: ignore
    '''
    A view represents a cortex as seen from a specific set of layers.

    The view class is used to implement Copy-On-Write layers as well as
    interact with a subset of the layers configured in a Cortex.
    '''
    tagcachesize = 1000
    nodecachesize = 10000

    async def __anit__(self, core, vdef):
        '''
        Async init the view.

        Args:
            core (Cortex):  The cortex that owns the view.
            vdef (dict): The dictionary containing the view definition.
        '''
        self.iden = vdef.get('iden')
        self.bidn = s_common.uhex(self.iden)
        self.info = vdef

        self.core = core
        self.dirn = s_common.gendir(core.dirn, 'views', self.iden)

        # a shared read-only normopts for norms which resolve against this view.
        self.normopts = {'view': self}

        slabpath = s_common.genpath(self.dirn, 'viewstate.lmdb')

        self.viewslab = await s_lmdbslab.Slab.anit(slabpath, readonly=self.core.readonly,
                                                   commitpulse=False)
        self.viewslab.addResizeCallback(core.checkFreeSpace)

        self.trigqueue = self.viewslab.getSeqn('trigqueue')

        self.trigdict = self.core.cortexdata.getSubKeyVal(f'view:{self.iden}:trigger:')

        self.triggers = s_trigger.Triggers(self)
        for tdef in self.trigdict.values():
            try:
                await self.triggers.load(tdef)

            except Exception: # pragma: no cover
                logger.exception(f'Failed to load trigger {tdef!r}')

        await s_nexus.Pusher.__anit__(self, iden=self.iden, nexsroot=core.nexsroot, readonly=core.readonly)

        self.onfini(self.viewslab.fini)

        self.layers = []
        self.invalid = None
        self.parent = None  # The view this view was forked from
        self._children = []  # views forked from this view; maintained alongside info['parent']

        # This will be True for a view which has a merge in progress
        self.merging = self.info.get('merging', False)

        # isolate some initialization to easily override.
        await self._initViewLayers()

        self.trigtask = None
        await self.initTrigTask()

        self.mergetask = None

        self.nodecache = collections.deque(maxlen=self.nodecachesize)
        self.livenodes = weakref.WeakValueDictionary()

    def clearCache(self):
        self.nodecache.clear()
        self.livenodes.clear()

    def clearCachedNode(self, nid):
        self.livenodes.pop(nid, None)

    async def saveNodeEdits(self, edits, meta, bus=None):
        '''
        Save node edits and run triggers/callbacks.
        '''

        useriden = meta.get('user')
        if useriden is None:
            mesg = 'meta is missing user key. Cannot process edits.'
            raise s_exc.BadArg(mesg=mesg, name='user')

        callbacks = []

        wlyr = self.layers[0]

        # hold a reference to  all the nodes about to be edited...
        nodes = {e[0]: await self.getNodeByNid(s_common.int64en(e[0])) for e in edits if e[0] is not None}

        nodeedits = await wlyr.saveNodeEdits(edits, meta)

        fireedits = None
        if bus is not None and bus.view.iden == self.iden:
            fireedits = []

        # make a pass through the returned edits, apply the changes to our Nodes()
        # and collect up all the callbacks to fire at once at the end.  It is
        # critical to fire all callbacks after applying all Node() changes.

        for intnid, form, edits in nodeedits:

            nid = s_common.int64en(intnid)

            if (node := nodes.get(intnid)) is None:
                node = await self.getNodeByNid(nid)

                if node is None:  # pragma: no cover
                    continue

            if fireedits is not None:
                editset = []

            sode = node.sodes[0]
            edgedels = None

            for edit in edits:

                etyp, parms = edit

                if etyp == s_layer.EDIT_NODE_ADD:
                    callbacks.append((node.form.wasAdded, (node,)))
                    callbacks.append((self.runNodeAdd, (node, useriden)))

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_NODE_DEL or etyp == s_layer.EDIT_NODE_TOMB:

                    # the node is deleted once, so a tombstone which removed the write
                    # layer value fires for the pair
                    if etyp == s_layer.EDIT_NODE_TOMB or sode.get('antivalu') is None:
                        callbacks.append((node.form.wasDeleted, (node,)))
                        callbacks.append((self.runNodeDel, (node, useriden)))

                    self.clearCachedNode(nid)

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_NODE_TOMB_DEL:
                    if not node.istomb():
                        callbacks.append((node.form.wasAdded, (node,)))
                        callbacks.append((self.runNodeAdd, (node, useriden)))

                        if fireedits is not None:
                            editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_PROP_SET:

                    (name, valu, stype, vprops) = parms

                    prop = node.form.props.get(name)
                    if prop is None:  # pragma: no cover
                        logger.warning(f'saveNodeEdits got EDIT_PROP_SET for bad prop {name} on form {node.form.full}')
                        continue

                    callbacks.append((prop.wasSet, (node,)))
                    callbacks.append((self.runPropSet, (node, prop, useriden)))

                    if fireedits is not None:
                        virts = {}
                        stype &= s_layer.STOR_MASK_POLY

                        if stype & s_layer.STOR_FLAG_ARRAY:
                            if vprops is not None:
                                virts = {}
                                for key, vvals in vprops.items():
                                    if key[0] == '_':
                                        continue
                                    virts[key] = [(vval[0], vcnt) for vval, vcnt in vvals.items()]

                            virts['size'] = len(valu)

                            # TODO: Decision about (poly)arrays that have virts
                            # because right now this overrides virts if an array has >1 ival in it
                            # which we whistlye past for now because no base model elements exercise that
                            subtype = stype & s_layer.STOR_MASK_ARRAY
                            if virtfunc := s_node.storvirts.get(subtype):  # pragma: no cover
                                for v in valu:
                                    ptyp = prop.modl.type(v[0])
                                    virts.update(virtfunc(v[1], vprops, ptyp))
                        else:
                            virts['type'] = valu[0]

                            if vprops is not None:
                                for vname, vval in vprops.items():
                                    virts[vname] = vval[0]

                            if virtfunc := s_node.storvirts.get(stype):
                                ptyp = prop.modl.type(valu[0])
                                virts.update(virtfunc(valu[1], vprops, ptyp))

                        editset.append((etyp, (name, valu, stype, virts)))
                    continue

                if etyp == s_layer.EDIT_PROP_TOMB_DEL:

                    name = parms[0]

                    if (oldv := node.getWithVirts(name)) is not None:
                        prop = node.form.props.get(name)
                        if prop is None:  # pragma: no cover
                            logger.warning(f'saveNodeEdits got EDIT_PROP_TOMB_DEL for bad prop {name} on form {node.form.full}')
                            continue

                        callbacks.append((prop.wasSet, (node,)))
                        callbacks.append((self.runPropSet, (node, prop, useriden)))

                        if fireedits is not None:
                            editset.append((etyp, (name, *oldv)))
                    continue

                if etyp == s_layer.EDIT_PROP_DEL:

                    name = parms[0]

                    prop = node.form.props.get(name)
                    if prop is None:  # pragma: no cover
                        logger.warning(f'saveNodeEdits got EDIT_PROP_DEL for bad prop {name} on form {node.form.full}')
                        continue

                    # the prop changed once, so a tombstone which removed the write layer
                    # value fires for the pair
                    if (antiprops := sode.get('antiprops')) is None or name not in antiprops:
                        callbacks.append((prop.wasDel, (node,)))
                        callbacks.append((self.runPropSet, (node, prop, useriden)))

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_PROP_TOMB:

                    name = parms[0]

                    oldv = node.getFromLayers(name, strt=1, defv=s_common.novalu)
                    if oldv is s_common.novalu:  # pragma: no cover
                        continue

                    prop = node.form.props.get(name)
                    if prop is None:  # pragma: no cover
                        logger.warning(f'saveNodeEdits got EDIT_PROP_TOMB for bad prop {name} on form {node.form.full}')
                        continue

                    callbacks.append((prop.wasDel, (node,)))
                    callbacks.append((self.runPropSet, (node, prop, useriden)))

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_TAG_SET:

                    (tag, valu) = parms

                    callbacks.append((self.runTagAdd, (node, tag, useriden)))

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_TAG_TOMB_DEL:
                    tag = parms[0]

                    if (oldv := node.getTag(tag)) is not None:
                        callbacks.append((self.runTagAdd, (node, tag, useriden)))

                        if fireedits is not None:
                            editset.append((etyp, (tag, oldv)))
                    continue

                if etyp == s_layer.EDIT_TAG_DEL:
                    tag = parms[0]

                    # the tag changed once, so a tombstone which removed the write layer
                    # value fires for the pair
                    if (antitags := sode.get('antitags')) is None or tag not in antitags:
                        callbacks.append((self.runTagDel, (node, tag, useriden)))

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_TAG_TOMB:

                    tag = parms[0]

                    oldv = node.getTagFromLayers(tag, strt=1, defval=s_common.novalu)
                    if oldv is s_common.novalu:  # pragma: no cover
                        continue

                    callbacks.append((self.runTagDel, (node, tag, useriden)))

                    if fireedits is not None:
                        editset.append(edit)
                    continue

                if etyp == s_layer.EDIT_EDGE_ADD or etyp == s_layer.EDIT_EDGE_TOMB_DEL:
                    verb, n2nid = parms
                    n2ndef = self.core.getNidNdef(s_common.int64en(n2nid))
                    n2form = n2ndef[0] if n2ndef else None
                    callbacks.append((self.runEdgeAdd, (node, verb, n2nid, n2form, useriden)))

                    if fireedits is not None:
                        editset.append((etyp, (verb, n2nid, n2ndef)))
                    continue

                if etyp == s_layer.EDIT_EDGE_DEL or etyp == s_layer.EDIT_EDGE_TOMB:
                    verb, n2nid = parms
                    n2ndef = self.core.getNidNdef(s_common.int64en(n2nid))
                    n2form = n2ndef[0] if n2ndef else None

                    # the edge changed once, so the removal fires for a pair. the sode
                    # counts edge tombstones by form, so the edit set is what names the
                    # edge, and only a tombstone needs to go looking.
                    if etyp == s_layer.EDIT_EDGE_TOMB and edgedels is None:
                        edgedels = {e[1] for e in edits if e[0] == s_layer.EDIT_EDGE_DEL}

                    if etyp == s_layer.EDIT_EDGE_DEL or parms not in edgedels:
                        callbacks.append((self.runEdgeDel, (node, verb, n2nid, n2form, useriden)))

                    if fireedits is not None:
                        editset.append((etyp, (verb, n2nid, n2ndef)))
                    continue

                if fireedits is not None:
                    editset.append(edit)

            if fireedits is not None:
                fireedits.append((intnid, node.ndef, editset))

        for func, args in callbacks:
            await func(*args)

        if fireedits:
            await bus.fire('edits', edits=fireedits, time=meta.get('time'))

        return nodeedits

    @contextlib.asynccontextmanager
    async def getNodeEditor(self, node, runt=None, transaction=False, user=None):

        if node.form.isrunt:
            mesg = f'Cannot edit runt nodes: {node.form.name}.'
            raise s_exc.IsRuntForm(mesg=mesg)

        if runt is None:
            runt = s_scope.get('runt')

        if user is None and runt is not None:
            user = runt.user

        if user is None:
            user = self.core.auth.rootuser

        tagcache = runt.tagcaches[self] if runt is not None else None

        errs = False
        editor = s_editor.NodeEditor(self, user, tagcache=tagcache)
        protonode = editor.loadNode(node)

        try:
            yield protonode
        except Exception:
            errs = True
            raise
        finally:
            try:
                if not (errs and transaction):
                    nodeedits = editor.getNodeEdits()
                    if nodeedits:
                        meta = editor.getEditorMeta()

                        if runt is not None:
                            bus = runt.bus
                        else:
                            bus = None

                        await self.saveNodeEdits(nodeedits, meta, bus=bus)

            finally:
                editor.clear()

    @contextlib.asynccontextmanager
    async def getEditor(self, runt=None, transaction=False, user=None):

        if runt is None:
            runt = s_scope.get('runt')

        if user is None and runt is not None:
            user = runt.user

        if user is None:
            user = self.core.auth.rootuser

        tagcache = runt.tagcaches[self] if runt is not None else None

        errs = False
        editor = s_editor.NodeEditor(self, user, tagcache=tagcache)

        try:
            yield editor
        except Exception:
            errs = True
            raise
        finally:
            try:
                if not (errs and transaction):
                    nodeedits = editor.getNodeEdits()
                    if nodeedits:
                        meta = editor.getEditorMeta()

                        if runt is not None:
                            bus = runt.bus
                        else:
                            bus = None

                        await self.saveNodeEdits(nodeedits, meta, bus=bus)

            finally:
                editor.clear()

    def getParentQuorum(self):

        if self.parent is None:
            return None

        return self.parent.info.get('quorum')

    def reqParentQuorum(self):

        if self.parent is None:
            mesg = f'View ({self.iden}) has no parent.'
            raise s_exc.BadState(mesg=mesg)

        quorum = self.parent.info.get('quorum')
        if quorum is None:
            mesg = f'Parent view of ({self.iden}) does not require quorum voting.'
            raise s_exc.BadState(mesg=mesg)

        if self.parent.wlyr.readonly:
            mesg = f'Parent view of ({self.iden}) has a read-only top layer.'
            raise s_exc.BadState(mesg=mesg)

        return quorum

    def reqNoParentQuorum(self):

        if self.parent is None:
            return

        quorum = self.parent.info.get('quorum')
        if quorum is not None:
            mesg = f'Parent view of ({self.iden}) requires quorum voting.'
            raise s_exc.SynErr(mesg=mesg)

    async def _wipeViewMeta(self):
        for lkey in self.core.slab.scanKeysByPref(self.bidn, db='view:meta'):
            self.core.slab.delete(lkey, db='view:meta')
            await asyncio.sleep(0)

    def getMergeRequest(self):
        byts = self.core.slab.get(self.bidn + b'merge:req', db='view:meta')
        if byts is not None:
            return s_msgpack.un(byts)

    async def getMergingViews(self):
        if self.info.get('quorum') is None:
            mesg = f'View ({self.iden}) does not require quorum voting.'
            raise s_exc.BadState(mesg=mesg)

        idens = []
        for view in self._children:
            await asyncio.sleep(0)
            if view.getMergeRequest() is not None:
                idens.append(view.iden)
        return idens

    async def setMergeRequest(self, mergeinfo):
        self.reqParentQuorum()
        if self.info.get('protected'):
            mesg = f'Cannot create a merge request for view ({self.iden}) that has protected set.'
            raise s_exc.CantMergeView(mesg=mesg)

        await self.core._runViewHooks('merging', self)

        mergeinfo['iden'] = s_common.guid()
        mergeinfo['created'] = s_common.now()
        return await self._push('merge:set', mergeinfo)

    def hasKids(self):
        return bool(self._children)

    @s_nexus.Pusher.onPush('merge:set', reader=False)
    async def _setMergeRequest(self, mergeinfo):
        self.reqParentQuorum()

        s_schemas.reqValidMerge(mergeinfo)
        lkey = self.bidn + b'merge:req'
        await self.core.slab.put(lkey, s_msgpack.en(mergeinfo), db='view:meta')
        await self.core.feedBeholder('view:merge:request:set', {'view': self.iden, 'merge': mergeinfo})
        return mergeinfo

    async def setMergeComment(self, comment):
        return await self._push('merge:set:comment', s_common.now(), comment)

    @s_nexus.Pusher.onPush('merge:set:comment', reader=False)
    async def _setMergeRequestComment(self, updated, comment):
        self.reqParentQuorum()
        merge = self.getMergeRequest()
        if merge is None:
            mesg = 'Cannot set the comment of a merge request that does not exist.'
            raise s_exc.BadState(mesg=mesg)

        merge['updated'] = updated
        merge['comment'] = comment
        s_schemas.reqValidMerge(merge)
        lkey = self.bidn + b'merge:req'
        await self.core.slab.put(lkey, s_msgpack.en(merge), db='view:meta')

        await self.core.feedBeholder('view:merge:set', {'view': self.iden, 'merge': merge})

        return merge

    async def delMergeRequest(self):
        return await self._push('merge:del')

    @s_nexus.Pusher.onPush('merge:del', reader=False)
    async def _delMergeRequest(self):
        self.reqParentQuorum()
        byts = self.core.slab.pop(self.bidn + b'merge:req', db='view:meta')

        await self._delMergeMeta()

        if byts is not None:
            merge = s_msgpack.un(byts)
            await self.core.feedBeholder('view:merge:request:del', {'view': self.iden, 'merge': merge})
            return merge

    async def _delMergeMeta(self):
        # merge metadata lives entirely on the shared slab (read-through).
        if self.core.readonly:
            return
        for lkey in self.core.slab.scanKeysByPref(self.bidn + b'merge:', db='view:meta'):
            await asyncio.sleep(0)
            self.core.slab.delete(lkey, db='view:meta')

    async def getMergeVotes(self):
        for lkey, byts in self.core.slab.scanByPref(self.bidn + b'merge:vote', db='view:meta'):
            await asyncio.sleep(0)
            yield s_msgpack.un(byts)

    async def getMerges(self):
        '''
        Yield the historical merges into this view.
        '''
        for lkey, bidn in self.core.slab.scanByPrefBack(self.bidn + b'hist:merge:time', db='view:meta'):
            byts = self.core.slab.get(self.bidn + b'hist:merge:iden' + bidn, db='view:meta')
            if byts is not None:
                yield s_msgpack.un(byts)
            await asyncio.sleep(0)

    async def tryToMerge(self, tick):
        # NOTE: must be called from within a nexus handler!

        if self.merging: # pragma: no cover
            return

        if self.core.safemode:
            return

        if self.info.get('protected'):  # pragma: no cover
            # defensive: setMergeRequest and setViewInfo both refuse to
            # land a protected + pending-request state, so this branch is
            # unreachable through the public API.
            return

        if not await self.isMergeReady():
            return

        merge = self.getMergeRequest()
        votes = [vote async for vote in self.getMergeVotes()]

        merge['votes'] = votes

        await self._initMergeState(merge, tick)

    async def _initMergeState(self, merge, tick):
        # NOTE: must be called from within a nexus handler!
        # flips the view into the "merging" state shared by quorum and
        # default merges: read-only layer, persisted merging flag, history
        # entries on the parent, and a scheduled background runViewMerge.

        self.merging = True
        self.info['merging'] = True

        self.wlyr.readonly = True
        self.wlyr.layrinfo['readonly'] = True

        # in-memory merging state is set above; the durable view/layer defs
        # are shared read-through.
        if not self.core.readonly:
            self.core.viewdefs.set(self.iden, self.info)
            self.core.layerdefs.set(self.wlyr.iden, self.wlyr.layrinfo)

        merge['merged'] = tick

        votes = merge.get('votes', ())

        tick = s_common.int64en(tick)
        bidn = s_common.uhex(merge.get('iden'))

        if not self.core.readonly:
            lkey = self.parent.bidn + b'hist:merge:iden' + bidn
            await self.core.slab.put(lkey, s_msgpack.en(merge), db='view:meta')

            lkey = self.parent.bidn + b'hist:merge:time' + tick + bidn
            await self.core.slab.put(lkey, bidn, db='view:meta')

        await self.core.feedBeholder('view:merge:init', {'view': self.iden, 'merge': merge, 'votes': votes})

        await self.initMergeTask()

    async def setMergeVote(self, vote):
        self.reqParentQuorum()
        vote['created'] = s_common.now()
        vote['offset'] = self.wlyr.getEditIndx()
        return await self._push('merge:vote:set', vote)

    def reqValidVoter(self, useriden):

        merge = self.getMergeRequest()
        if merge is None:
            raise s_exc.BadState(mesg=f'View ({self.iden}) does not have a merge request.')

        if merge.get('creator') == useriden:
            raise s_exc.AuthDeny(mesg='A user may not vote for their own merge request.')

    @s_nexus.Pusher.onPush('merge:vote:set', reader=False)
    async def _setMergeVote(self, vote):

        self.reqParentQuorum()
        s_schemas.reqValidVote(vote)

        useriden = vote.get('user')

        self.reqValidVoter(useriden)

        bidn = s_common.uhex(useriden)

        await self.core.slab.put(self.bidn + b'merge:vote' + bidn, s_msgpack.en(vote), db='view:meta')

        await self.core.feedBeholder('view:merge:vote:set', {'view': self.iden, 'vote': vote})

        tick = vote.get('created')
        await self.tryToMerge(tick)

        return vote

    async def setMergeVoteComment(self, useriden, comment):
        return await self._push('merge:vote:set:comment', s_common.now(), useriden, comment)

    @s_nexus.Pusher.onPush('merge:vote:set:comment', reader=False)
    async def _setMergeVoteComment(self, tick, useriden, comment):
        self.reqParentQuorum()

        uidn = s_common.uhex(useriden)

        lkey = self.bidn + b'merge:vote' + uidn
        byts = self.core.slab.pop(lkey, db='view:meta')

        if byts is None:
            mesg = 'Cannot set the comment for a vote that does not exist.'
            raise s_exc.BadState(mesg=mesg)

        vote = s_msgpack.un(byts)
        vote['updated'] = tick
        vote['comment'] = comment
        await self.core.slab.put(lkey, s_msgpack.en(vote), db='view:meta')
        await self.core.feedBeholder('view:merge:vote:set', {'view': self.iden, 'vote': vote})

        return vote

    async def delMergeVote(self, useriden):
        return await self._push('merge:vote:del', useriden, s_common.now())

    @s_nexus.Pusher.onPush('merge:vote:del', reader=False)
    async def _delMergeVote(self, useriden, tick):

        self.reqParentQuorum()
        uidn = s_common.uhex(useriden)

        vote = None
        byts = self.core.slab.pop(self.bidn + b'merge:vote' + uidn, db='view:meta')

        if byts is not None:
            vote = s_msgpack.un(byts)
            await self.core.feedBeholder('view:merge:vote:del', {'view': self.iden, 'vote': vote})

        await self.tryToMerge(tick)

        return vote

    async def initMergeTask(self):

        if not self.merging:
            return

        if not await self.core.isCellActive():
            return

        if self.core.safemode:
            return

        self.mergetask = self.core.schedCoro(self.runViewMerge())

    async def finiMergeTask(self):
        if self.mergetask is not None:
            self.mergetask.cancel()
            self.mergetask = None

    async def _mergeLayerEdits(self, editor, meta, intnid, form, edits):

        nid = s_common.int64en(intnid)

        # a whole node tombstone deletes the parent node outright, which
        # subsumes every other edit the fork staged for it. test for the edit
        # rather than for a lone edit, so this does not depend on
        # iterLayerNodeEdits() happening to yield it by itself.
        if any(edit[0] == s_layer.EDIT_NODE_TOMB for edit in edits):
            protonode = await editor.getNodeByNid(nid)
            if protonode is None:
                return []

            await protonode.delEdgesN2(meta=meta)
            await protonode.delete()

            nodeedits = editor.getNodeEdits()
            editor.clear()
            return nodeedits

        realedits = []

        protonode = None
        for edit in edits:
            etyp, parms = edit

            if etyp == s_layer.EDIT_PROP_TOMB:
                if protonode is None:
                    if (protonode := await editor.getNodeByNid(nid)) is None:
                        continue

                await protonode.pop(parms[0])
                continue

            if etyp == s_layer.EDIT_TAG_TOMB:
                if protonode is None:
                    if (protonode := await editor.getNodeByNid(nid)) is None:
                        continue

                await protonode.delTag(parms[0])
                continue

            if etyp == s_layer.EDIT_TAGPROP_TOMB:
                if protonode is None:
                    if (protonode := await editor.getNodeByNid(nid)) is None:
                        continue

                (tag, prop) = parms

                await protonode.delTagProp(tag, prop)
                continue

            if etyp == s_layer.EDIT_NODEDATA_TOMB:
                if protonode is None:
                    if (protonode := await editor.getNodeByNid(nid)) is None:
                        continue

                await protonode.popData(parms[0])
                continue

            if etyp == s_layer.EDIT_EDGE_TOMB:
                if protonode is None:
                    if (protonode := await editor.getNodeByNid(nid)) is None:
                        continue

                (verb, n2nid) = parms

                await protonode.delEdge(verb, s_common.int64en(n2nid))
                continue

            realedits.append(edit)

        if protonode is None:
            return [(intnid, form, realedits)]

        deledits = editor.getNodeEdits()
        editor.clear()
        if deledits:
            deledits[0][2].extend(realedits)
            return deledits

        return [(intnid, form, realedits)]

    async def runViewMerge(self):
        # run a view merge which eventually results in removing the view and top layer
        # this routine must be able to be resumed and may assume that the top layer is
        # not receiving any edits.
        try:

            # ensure there are none marked dirty
            await self.wlyr._saveDirtySodes()

            merge = self.getMergeRequest()
            votes = [vote async for vote in self.getMergeVotes()]

            # merge edits as the merge request user
            meta = {
                'user': merge.get('creator'),
                'merge': merge.get('iden'),
            }

            async def chunked():
                nodeedits = []
                editor = s_editor.NodeEditor(self.parent, merge.get('creator'), meta=meta)

                try:
                    async for (intnid, form, edits) in self.wlyr.iterLayerNodeEdits(meta=True):
                        nodeedits.extend(await self._mergeLayerEdits(editor, meta, intnid, form, edits))

                        if len(nodeedits) >= 5:
                            yield nodeedits
                            nodeedits.clear()

                    if nodeedits:
                        yield nodeedits

                finally:
                    editor.clear()

            total = self.wlyr.getStorNodeCount()

            count = 0
            nextprog = 1000

            await self.core.feedBeholder('view:merge:prog', {'view': self.iden, 'count': count, 'total': total, 'merge': merge, 'votes': votes})

            async for edits in chunked():

                meta['time'] = s_common.now()

                await self.parent.saveNodeEdits(edits, meta)
                await asyncio.sleep(0)

                count += len(edits)

                if count >= nextprog:
                    await self.core.feedBeholder('view:merge:prog', {'view': self.iden, 'count': count, 'total': total, 'merge': merge, 'votes': votes})
                    nextprog += 1000

            await self.core.feedBeholder('view:merge:fini', {'view': self.iden, 'merge': merge, 'votes': votes})

            # remove the view and top layer via the standard nexus events;
            # delView re-parents children and unhooks the top layer from
            # their stacks, then delLayer removes the now-orphan layer.
            layriden = self.wlyr.iden
            await self.core.delView(self.iden, hooks=False)
            await self.core.delLayer(layriden)

        except Exception as e: # pragma: no cover
            logger.exception(f'Error while merging view: {self.iden}')

    async def isMergeReady(self):
        # count the current votes and potentially trigger a merge

        offset = self.wlyr.getEditIndx()

        quorum = self.reqParentQuorum()

        approvals = 0
        async for vote in self.getMergeVotes():

            if vote.get('offset') != offset:
                continue

            # any disapprovals will hold merging
            if not vote.get('approved'):
                return False

            approvals += 1

        return approvals >= quorum.get('count')

    async def detach(self):
        '''
        Detach the view from its parent but do not change the layers.
        ( this is not reversible! )
        '''
        if not self.parent:
            mesg = 'A view with no parent is already detached.'
            raise s_exc.BadArg(mesg=mesg)

        return await self._push('view:detach')

    @s_nexus.Pusher.onPush('view:detach')
    async def _detach(self):

        # remove any pending merge requests or votes
        await self._delMergeMeta()

        oldparent = self.parent
        self.parent = None
        if self.info.pop('parent', None) is not None:
            if not self.core.readonly:
                self.core.viewdefs.set(self.iden, self.info)
            if oldparent is not None:
                oldparent._children.remove(self)

        await self.core.feedBeholder('view:set', {'iden': self.iden, 'name': 'parent', 'valu': None},
                                     gates=[self.iden, self.wlyr.iden])

    async def mergeStormIface(self, name, todo):
        '''
        Allow an interface which specifies a generator use case to yield
        (priority, value) tuples and merge results from multiple generators
        yielded in ascending priority order.
        '''
        await self.reqValid()

        root = self.core.auth.rootuser
        funcname, funcargs, funckwargs = todo

        runts = []
        genrs = []

        try:
            for moddef in await self.core.getStormIfaces(name):
                try:
                    query = await self.core.getStormQueryForDef(moddef)
                    modconf = s_stormtypes.toReadOnly(moddef.get('modconf', {}))
                    runt = await s_storm.Runtime.anit(query, self, opts={'vars': {'modconf': modconf}}, user=root)
                    runts.append(runt)

                    # let it initialize the function
                    async for item in runt.execute():
                        await asyncio.sleep(0)

                    func = runt.vars.get(funcname)
                    if func is None:
                        continue

                    genrs.append(await func(*funcargs, **funckwargs))

                except Exception as e:  # pragma: no cover
                    logger.exception('mergeStormIface()')

            if genrs:
                async for item in s_common.merggenr2(genrs):
                    yield item

        finally:
            for runt in runts:
                await runt.fini()

    async def callStormIface(self, name, todo):

        await self.reqValid()

        root = self.core.auth.rootuser
        funcname, funcargs, funckwargs = todo

        for moddef in await self.core.getStormIfaces(name):
            try:
                query = await self.core.getStormQueryForDef(moddef)

                modconf = s_stormtypes.toReadOnly(moddef.get('modconf', {}))

                # TODO look at caching the function returned as presume a persistant runtime?
                opts = {'vars': {'modconf': modconf}}
                async with await s_storm.Runtime.anit(query, self, opts=opts, user=root) as runt:

                    # let it initialize the function
                    async for item in runt.execute():
                        await asyncio.sleep(0)

                    func = runt.vars.get(funcname)
                    if func is None:
                        continue

                    valu = await func(*funcargs, **funckwargs)
                    yield await s_stormtypes.toprim(valu)

            except Exception as e:
                modname = moddef.get('name')
                logger.exception(f'callStormIface {name} mod: {modname}')

    async def initTrigTask(self):

        if self.trigtask is not None:
            return

        if not await self.core.isCellActive():
            return

        if self.core.safemode:
            return

        self.trigtask = self.schedCoro(self._trigQueueLoop())

    async def finiTrigTask(self):

        if self.trigtask is not None:
            self.trigtask.cancel()
            self.trigtask = None

    async def _trigQueueLoop(self):

        while not self.isfini:

            async for offs, triginfo in self.trigqueue.gets(0):

                nid = triginfo.get('nid')
                varz = triginfo.get('vars')
                trigiden = triginfo.get('trig')

                try:
                    trig = self.triggers.get(trigiden)
                    if trig is None:
                        continue

                    node = await self.getNodeByNid(nid)
                    if node is None:
                        continue

                    await trig._execute(node, vars=varz)

                except asyncio.CancelledError:  # pragma: no cover
                    raise

                except Exception as e:  # pragma: no cover
                    logger.exception(f'trigQueueLoop() on trigger: {trigiden} view: {self.iden}')

                finally:
                    await self.delTrigQueue(offs)

    async def getStorNodes(self, nid):
        '''
        Return a list of storage nodes for the given nid in layer order.
        NOTE: This returns a COPY of the storage node and will not receive updates!
        '''
        return [layr.getStorNode(nid) for layr in self.layers]

    def init2(self):
        '''
        We have a second round of initialization so the views can get a handle to their parents which might not
        be initialized yet
        '''
        parent = self.info.get('parent')
        if parent is not None:
            self.parent = self.core.getView(parent)
            if self.parent is not None:
                self.parent._children.append(self)

    def isafork(self):
        return self.parent is not None

    def isForkOf(self, viewiden):
        view = self.parent
        while view is not None:
            if view.iden == viewiden:
                return True
            view = view.parent
        return False

    async def _calcForkLayers(self):
        # recompute the proper set of layers for a forked view
        # (this may only be called from within a nexus handler)
        '''
        We spent a lot of time thinking/talking about this so some hefty
        comments are in order:

        For a given stack of views (example below), only the bottom view of
        the stack may have more than one original layer. When adding a new view to the
        top of the stack (via `<viewE>.setViewInfo('parent', <viewD>)`), we
        grab the top layer of each of the views from View D to View B and then
        all of the layers from View A. We know this is the right behavior
        because all views above the bottom view only have one original layer
        (but will include all of the layers of it's parents) which is enforced
        by `setViewInfo()`.

        View D
        - Layer 6 (original to View D)
        - Layer 5 (copied from View C)
        - Layer 4 (copied from View B)
        - Layer 3 (copied from View A)
        - Layer 2 (copied from View A)
        - Layer 1 (copied from View A)

        View C (parent of D)
        - Layer 5 (original to View C)
        - Layer 4 (copied from View B)
        - Layer 3 (copied from View A)
        - Layer 2 (copied from View A)
        - Layer 1 (copied from View A)

        View B (parent of C)
        - Layer 4 (original to View B)
        - Layer 3 (copied from View A)
        - Layer 2 (copied from View A)
        - Layer 1 (copied from View A)

        View A (parent of B)
        - Layer 3
        - Layer 2
        - Layer 1

        Continuing the exercise: when adding View E, it has it's own layer
        (Layer 7). We then copy Layer 6 from View D, Layer 5 from View C, Layer
        4 from View B, and Layers 3-1 from View A (the bottom view). This gives
        us the new view which looks like this:

        View E:
        - Layer 7 (original to View E)
        - Layer 6 (copied from View D)
        - Layer 5 (copied from View C)
        - Layer 4 (copied from View B)
        - Layer 3 (copied from View A)
        - Layer 2 (copied from View A)
        - Layer 1 (copied from View A)

        View D (now parent of View E)
        ... (everything from View D and below is the same as above)
        '''

        layers = []

        # Add the top layer from each of the views that aren't the bottom view.
        # This is the view's original layer.
        view = self
        while view.parent is not None:
            layers.append(view.wlyr)
            view = view.parent

        # Add all of the bottom view's layers.
        layers.extend(view.layers)

        self.layers = layers
        self.wlyr = layers[0]
        self.clearCache()

        layridens = [layr.iden for layr in layers]

        self.layers = layers
        self.info['layers'] = layridens
        if not self.core.readonly:
            self.core.viewdefs.set(self.iden, self.info)

        await self.core.feedBeholder('view:setlayers', {'iden': self.iden, 'layers': layridens}, gates=[self.iden, self.layers[0].iden])

    async def pack(self):
        d = {'iden': self.iden}
        d.update(self.info)

        layrinfo = [await lyr.pack() for lyr in self.layers]
        d['layers'] = layrinfo

        triginfo = [t.pack() for _, t in self.triggers.list()]
        d['triggers'] = triginfo

        return d

    async def getFormCounts(self):
        counts = collections.defaultdict(int)
        for layr in self.layers:
            for name, valu in (await layr.getFormCounts()).items():
                counts[name] += valu
        return counts

    async def getTagCount(self, tagname, formname=None):

        # a fast approximate count, the same shape as getPropCount(): per-layer row counts summed
        # without resolving which layer wins, so a tag counts in each layer holding it. exact
        # would mean de-duplicating nids across the stack -- a lift, not a counter.
        #
        # matches Layer.getTagCount(): an unindexed or un-normalized name counts zero rather than
        # raising, and tags are stored lowercased
        count = 0
        for layr in self.layers:
            await asyncio.sleep(0)
            count += await layr.getTagCount(tagname, formname=formname)

        return count

    async def getPropCount(self, propname, valu=s_common.novalu, norm=True, cmpr='=', type=None):

        # only '=' (exact) and '^=' (prefix) are supported: each maps to a direct count from the
        # index. ranges and '~=' have no cheap count primitive, so reject them rather than scan
        if cmpr not in ('=', '^='):
            mesg = f'getPropCount() only supports the = and ^= comparators, not {cmpr}.'
            raise s_exc.BadArg(mesg=mesg)

        # the type filter counts a single polymorphic member type from its index slice; a value
        # comparison would need per-value machinery it does not implement, so reject that combo
        if type is not None and valu is not s_common.novalu:
            mesg = 'getPropCount() does not support a type filter together with a valu.'
            raise s_exc.BadArg(mesg=mesg)

        styp = None
        if type is not None:
            styp = self.core.model.reqType(type).stortype

        props = self.core.model.reqPropList(propname)
        count = 0

        for prop in props:
            await asyncio.sleep(0)

            if prop.isform:
                formname = prop.name
                propname = None
            else:
                formname = prop.form.name
                propname = prop.name

            if valu is s_common.novalu:
                if type is not None:
                    if not prop.type.ispoly:
                        mesg = f'The type filter is only supported for polymorphic properties, not {prop.full}.'
                        raise s_exc.BadArg(mesg=mesg)

                    for layr in self.layers:
                        count += layr.getPolyPropTypeCount(formname, propname, styp, (type,))
                    continue

                for layr in self.layers:
                    count += layr.getPropCount(formname, propname)
                continue

            if cmpr == '^=':
                if prop.type.ispoly:
                    # sum a prefix count per poly member type (the index carries a per-type prefix).
                    # getPolyPropPrefCount rejects member stortypes whose ^= is not a plain-string
                    # index prefix (e.g. fqdn), so we do not silently undercount.
                    # Poly.getStorCmprs always flags STOR_FLAG_POLY and (with no virt) yields a
                    # (value, tnames) cval, so every entry is a poly member-type group here
                    cmprvals = await prop.type.getStorCmprs(cmpr, valu)
                    for _, (prefval, tnames), kind in cmprvals:
                        styp = kind & s_layer.STOR_MASK_POLY
                        for layr in self.layers:
                            count += await layr.getPolyPropPrefCount(formname, propname, styp, tnames, prefval)

                    continue

                # route through getStorCmprs so string types apply their normForLift behaviour to
                # the prefix value (lower/strip/replace/...) exactly as a lift would
                cmprvals = await prop.type.getStorCmprs(cmpr, valu)
                for _, prefval, kind in cmprvals:
                    for layr in self.layers:
                        count += await layr.getPropPrefCount(formname, propname, kind, prefval)
                continue

            normv = valu
            if norm:
                normv, info = await prop.type.norm(normv, opts=self.normopts)

            for layr in self.layers:
                count += layr.getPropValuCount(formname, propname, prop.type.stortype, normv)

        return count

    async def getTagPropCount(self, form, tag, propname, valu=s_common.novalu):
        prop = self.core.model.reqTagProp(propname)
        count = 0

        if valu is s_common.novalu:
            for layr in self.layers:
                await asyncio.sleep(0)
                count += await layr.getTagPropCount(form, tag, prop.name)
            return count

        norm, info = await prop.type.norm(valu, opts=self.normopts)

        for layr in self.layers:
            await asyncio.sleep(0)
            count += layr.getTagPropValuCount(form, tag, prop.name, prop.type.stortype, norm)

        return count

    async def getPropArrayCount(self, propname, valu=s_common.novalu, norm=True):

        props = self.core.model.reqPropList(propname)

        if not props[0].type.isarray:
            mesg = f'Property is not an array type: {propname}.'
            raise s_exc.BadTypeValu(mesg=mesg)

        count = 0

        for prop in props:
            await asyncio.sleep(0)

            if prop.isform:
                formname = prop.name
                propname = None
            else:
                formname = prop.form.name
                propname = prop.name

            if valu is s_common.novalu:
                for layr in self.layers:
                    count += layr.getPropArrayCount(formname, propname)
                continue

            atyp = prop.type.arraytype
            normv = valu
            if norm:
                normv, info = await atyp.norm(normv, opts=self.normopts)

            for layr in self.layers:
                count += layr.getPropArrayValuCount(formname, propname, atyp.stortype, normv)

        return count

    async def iterEdgeVerbs(self, n1nid, n2nid, strt=0, stop=None):

        last = None
        gens = [layr.iterEdgeVerbs(n1nid, n2nid) for layr in self.layers[strt:stop]]

        async for abrv, tomb in s_common.merggenr2(gens, cmprkey=lambda x: x[0]):
            if abrv == last:
                continue

            await asyncio.sleep(0)
            last = abrv

            if tomb:
                continue

            yield self.core.getAbrvIndx(abrv)[0]

    def getStopLayr(self, nid):
        '''
        Return the index of the layer where a nid was deleted, or None.
        '''
        for indx, layr in enumerate(self.layers):
            if (sode := layr._getStorNode(nid)) is not None and sode.get('antivalu') is not None:
                return indx

    def getEdgeCount(self, nid, verb=None, n2=False):

        if n2:
            key = 'n2verbs'
        else:
            key = 'n1verbs'

        ecnt = 0

        for layr in self.layers:
            if (sode := layr._getStorNode(nid)) is None:
                continue

            if not n2 and sode.get('antivalu') is not None:
                return ecnt

            if (verbs := sode.get(key)) is None:
                continue

            if verb is not None:
                if (forms := verbs.get(verb)) is not None:
                    ecnt += sum(forms.values())
            else:
                ecnt += sum([sum(form.values()) for form in verbs.values()])

        return ecnt

    async def iterPropValues(self, propname):

        props = self.core.model.reqPropList(propname)

        async def wrapgenr(lidx, genr, formname, propname):
            async for indx, valu in genr:
                yield indx, valu, lidx, formname, propname

        genrs = []

        for prop in props:
            if prop.isform:
                formname = prop.name
                propname = None
            else:
                formname = prop.form.name
                propname = prop.name

            for lidx, layr in enumerate(self.layers):
                genr = layr.iterPropValues(formname, propname, prop.type.stortype)
                genrs.append(wrapgenr(lidx, genr, formname, propname))

        async for indx, valu in self._mergeNodeValues(genrs):
            yield valu

    async def iterPropValuesWithCmpr(self, propname, cmpr, valu, array=False, types=None, limit=None):

        props = self.core.model.reqPropList(propname)

        if array and not props[0].type.isarray:
            mesg = f'Property is not an array type: {propname}.'
            raise s_exc.BadTypeValu(mesg=mesg)

        async def wrapgenr(lidx, genr, formname, propname):
            async for indx, valu in genr:
                yield indx, valu, lidx, formname, propname

        genrs = []

        for prop in props:
            ptyp = prop.type
            if array:
                ptyp = ptyp.arraytype

            # a member-type filter only makes sense for a polymorphic property; reject it for a
            # homogeneous one rather than silently returning nothing
            if types is not None and not ptyp.ispoly:
                mesg = f'The type filter is only supported for polymorphic properties, not {propname}.'
                raise s_exc.BadArg(mesg=mesg)

            if not (cmprvals := await ptyp.getStorCmprs(cmpr, valu)):
                continue

            # restrict a polymorphic property to specific member type(s); the tnames flow into the
            # layer as IndxByPolyKeys(typenames=...) so the filter stays index-native
            if types is not None:
                cmprvals = self._filterCmprValsByType(cmprvals, types)
                if not cmprvals:
                    continue

            if prop.isform:
                formname = prop.name
                propname = None
            else:
                formname = prop.form.name
                propname = prop.name

            for lidx, layr in enumerate(self.layers):
                genr = layr.iterPropValuesWithCmpr(formname, propname, cmprvals, array=array)
                genrs.append(wrapgenr(lidx, genr, formname, propname))

        # the limit is applied to the merged, de-duplicated stream (never per-layer), since dedup and
        # the higher-layer overwrite/tombstone checks in _mergeNodeValues change which values survive
        count = 0
        async for item in self._mergeNodeValues(genrs, array=array):
            yield item

            count += 1
            if limit is not None and count >= limit:
                return

    @staticmethod
    def _filterCmprValsByType(cmprvals, types):
        typeset = set(types)
        retn = []
        for cmpr, cval, kind in cmprvals:
            # only polymorphic cmprvals carry member type names (the (valu, tnames) shape); a member
            # type filter is meaningless for a homogeneous property, so drop non-poly cmprvals
            if not kind & s_layer.STOR_FLAG_POLY:
                continue

            fval, tnames = cval
            keep = tuple(tname for tname in tnames if tname in typeset)
            if keep:
                retn.append((cmpr, (fval, keep), kind))

        return retn

    async def _mergeNodeValues(self, genrs, array=False):

        lastvalu = None

        async for indx, valu, lidx, formname, propname in s_common.merggenr2(genrs):
            if valu == lastvalu:
                continue

            if lidx == 0:
                lastvalu = valu
                yield indx, valu
            else:
                async for nid in self.layers[lidx].iterPropIndxNids(formname, propname, indx, array=array):
                    for layr in self.layers[0:lidx]:
                        if (sode := layr._getStorNode(nid)) is None:
                            continue

                        if sode.get('antivalu') is not None:
                            break

                        if propname is not None:

                            if (props := sode.get('props')) is not None and props.get(propname) is not None:
                                break

                            if (antiprops := sode.get('antiprops')) is not None and antiprops.get(propname) is not None:
                                break
                    else:
                        lastvalu = valu
                        yield indx, valu
                        break

    async def getEdgeVerbs(self):

        for byts, abrv in self.core.indxabrv.iterByPref(s_layer.INDX_EDGE_VERB):
            for layr in self.layers:
                if layr.indxcounts.get(abrv) > 0:
                    yield s_msgpack.un(byts[2:])[0]
                    break

    async def getNodeEdgeVerbsN1(self, nid, strt=0, stop=None):
        '''
        Return the edge verbs which this view has for a node as n1.

        Notes:
            A verb is returned when some layer has a live edge row for it. That row
            may still be tombstoned by a higher layer, since resolving that requires
            pairing the verb with each n2 nid, so callers must use hasNodeEdge().
        '''
        abrvs = set()

        for layr in self.layers[strt:stop]:
            async for vabrv, tomb in layr.iterNodeEdgeVerbsN1(nid):
                await asyncio.sleep(0)

                # a verb with only tombstone rows in every layer cannot have a live edge.
                if not tomb:
                    abrvs.add(vabrv)

        return [self.core.getAbrvIndx(abrv)[0] for abrv in abrvs]

    async def hasNodeEdge(self, n1nid, verb, n2nid, strt=0, stop=None):
        for layr in self.layers[strt:stop]:
            if (retn := await layr.hasNodeEdge(n1nid, verb, n2nid)) is not None:
                return retn

    async def getEdges(self, verb=None):

        last = None
        genrs = [layr.getEdges(verb=verb) for layr in self.layers]

        async for item in s_common.merggenr2(genrs, cmprkey=lambda x: x[:3]):
            edge = item[:3]
            if edge == last:
                continue

            await asyncio.sleep(0)
            last = edge

            if item[-1]:
                continue

            yield edge

    async def iterNodeEdgesN1(self, nid, verb=None, strt=0, stop=None):

        last = None
        gens = [layr.iterNodeEdgesN1(nid, verb=verb) for layr in self.layers[strt:stop]]

        async for item in s_common.merggenr2(gens, cmprkey=lambda x: x[:2]):
            edge = item[:2]
            if edge == last:
                continue

            await asyncio.sleep(0)
            last = edge

            if item[-1]:
                continue

            if verb is None:
                yield self.core.getAbrvIndx(edge[0])[0], edge[1]
            else:
                yield verb, edge[1]

    async def iterNodeEdgesN2(self, nid, verb=None):

        last = None

        async def wrap_liftgenr(lidn, genr):
            async for abrv, n1nid, tomb in genr:
                yield abrv, n1nid, lidn, tomb

        gens = []
        for indx, layr in enumerate(self.layers):
            gens.append(wrap_liftgenr(indx, layr.iterNodeEdgesN2(nid, verb=verb)))

        async for (abrv, n1nid, indx, tomb) in s_common.merggenr2(gens, cmprkey=lambda x: x[:3]):
            if (abrv, n1nid) == last:
                continue

            await asyncio.sleep(0)
            last = (abrv, n1nid)

            if tomb:
                continue

            if indx > 0:
                for layr in self.layers[0:indx]:
                    sode = layr._getStorNode(n1nid)
                    if sode is not None and sode.get('antivalu') is not None:
                        break
                else:
                    if verb is None:
                        yield self.core.getAbrvIndx(abrv)[0], n1nid
                    else:
                        yield verb, n1nid

            else:
                if verb is None:
                    yield self.core.getAbrvIndx(abrv)[0], n1nid
                else:
                    yield verb, n1nid

    async def getTagPropRefs(self, propname, valu, norm=True):

        prop = self.core.model.reqTagProp(propname)
        if norm:
            valu = (await prop.type.norm(valu))[0]

        cmprvals = (('=', valu, prop.type.stortype),)

        if len(self.layers) == 1:
            async for indx, nid, sref in self.wlyr.liftByTagPropValu(None, None, propname, cmprvals):
                if (node := await self._joinSodes(nid, [sref])) is not None:
                    tag = self.core.getAbrvIndx(indx[-8:])[1]
                    yield node, {'type': 'tagprop', 'tag': tag, 'prop': propname, 'reverse': True}
            return

        async def wrapgenr(lidx, genr):
            async for indx, nid, _ in genr:
                yield indx, nid, lidx

        last = None
        genrs = []

        for lidx, layr in enumerate(self.layers):
            genr = layr.liftByTagPropValu(None, None, propname, cmprvals)
            genrs.append(wrapgenr(lidx, genr))

        async for indx, nid, lidx in s_common.merggenr2(genrs):
            if (indx, nid) == last:
                continue

            last = (indx, nid)

            node = await self.getNodeByNid(nid)
            tag = self.core.getAbrvIndx(indx[-8:])[1]

            (valu, valulayr) = node.getTagPropWithLayer(tag, propname)

            if lidx == valulayr:
                yield node, {'type': 'tagprop', 'tag': tag, 'prop': propname, 'reverse': True}

    async def hasNodeData(self, nid, name, strt=0, stop=None):
        '''
        Return True if the nid has nodedata set on it under the given name,
        False otherwise.
        '''
        for layr in self.layers[strt:stop]:
            if (retn := await layr.hasNodeData(nid, name)) is not None:
                return retn
        return False

    async def getNodeData(self, nid, name, defv=None, strt=0, stop=None):
        '''
        Get nodedata from closest to write layer, no merging involved.
        '''
        for layr in self.layers[strt:stop]:
            ok, valu, tomb = await layr.getNodeData(nid, name)
            if ok:
                if tomb:
                    return defv
                return valu
        return defv

    async def getNodeDataFromLayers(self, nid, name, strt=0, stop=None, defv=None):
        '''
        Get nodedata from closest to write layer, within a specific set of layers.
        '''
        for layr in self.layers[strt:stop]:
            ok, valu, tomb = await layr.getNodeData(nid, name)
            if ok:
                if tomb:
                    return defv
                return valu
        return defv

    async def iterNodeData(self, nid, strt=0, stop=None):
        '''
        Returns:  Iterable[Tuple[str, Any]]
        '''
        last = None
        gens = [layr.iterNodeData(nid) for layr in self.layers[strt:stop]]

        async for abrv, valu, tomb in s_common.merggenr2(gens, cmprkey=lambda x: x[0]):
            if abrv == last:
                continue

            await asyncio.sleep(0)
            last = abrv

            if tomb:
                continue

            yield self.core.getAbrvIndx(abrv)[0], valu

    async def iterNodeDataKeys(self, nid, strt=0, stop=None):
        '''
        Yield each data key from the given node by nid.
        '''
        last = None
        gens = [layr.iterNodeDataKeys(nid) for layr in self.layers[strt:stop]]

        async for abrv, tomb in s_common.merggenr2(gens, cmprkey=lambda x: x[0]):
            if abrv == last:
                continue

            await asyncio.sleep(0)
            last = abrv

            if tomb:
                continue

            yield self.core.getAbrvIndx(abrv)[0]

    async def getTagsByPref(self, pref, depth=0):

        genrs = [layr.getTagsByPref(pref, depth=depth) for layr in self.layers]

        lastvalu = None
        async for valu in s_common.merggenr2(genrs):
            if valu == lastvalu:
                continue

            lastvalu = valu
            yield valu

    async def _initViewLayers(self):

        self.layers = []
        for iden in self.info.get('layers'):

            layr = self.core.layers.get(iden)

            if layr is None:
                self.invalid = iden
                logger.warning('view %r has missing layer %r' % (self.iden, iden))
                continue

            self.layers.append(layr)

        self.wlyr = self.layers[0]

    async def reqValid(self):
        if self.invalid is not None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {self.invalid}', iden=self.invalid)

    async def eval(self, text, opts=None):
        '''
        Evaluate a storm query and yield Nodes only.
        '''
        await self.reqValid()

        opts = self.core._initStormOpts(opts)
        user = self.core._userFromOpts(opts)

        info = {'mode': opts.get('mode', 'storm'), 'view': self.iden}
        self.core._logStormQuery(text, user, info=info, meta=opts.get('meta'))

        taskiden = opts.get('task')
        taskinfo = {'query': text, 'view': self.iden}

        with s_scope.enter({'user': user}):

            await self.core.boss.promote('storm', user=user, info=taskinfo, taskiden=taskiden)

            mode = opts.get('mode', 'storm')

            query = await self.core.getStormQuery(text, mode=mode)
            async with self.core.getStormRuntime(query, opts=opts, view=self, user=user) as runt:
                async for node, path in runt.execute():
                    yield node

    async def callStorm(self, text, opts=None):
        user = self.core._userFromOpts(opts)
        with s_scope.enter({'user': user}):
            try:

                async for item in self.eval(text, opts=opts):
                    await asyncio.sleep(0)  # pragma: no cover

            except s_stormctrl.StormReturn as e:
                # Catch return( ... ) values and return the
                # primitive version of that item.
                return await s_stormtypes.toprim(e.item)

            except asyncio.CancelledError:
                extra = self.core.getLogExtra(text=text)
                logger.warning('callStorm cancelled', extra=extra)
                raise

            except (s_stormctrl.StormLoopCtrl, s_stormctrl.StormGenrCtrl) as e:
                if isinstance(e, s_stormctrl.StormLoopCtrl):
                    mesg = f'Loop control statement "{e.statement}" used outside of a loop.'
                else:
                    mesg = f'Generator control statement "{e.statement}" used outside of a generator function.'
                logmesg = f'Error during storm execution for {{ {text} }} - {mesg}'
                logger.error(logmesg, extra=self.core.getLogExtra(text=text))
                raise s_exc.StormRuntimeError(mesg=mesg, statement=e.statement, highlight=e.get('highlight')) from e

            except Exception as e:
                logger.error(f'Error during callStorm execution for {{ {text} }}: {e}',
                             extra=self.core.getLogExtra(text=text, view=self.iden))
                # Any other exceptions will be raised to
                # callers as expected.
                raise

    async def nodes(self, text, opts=None):
        '''
        A simple non-streaming way to return a list of nodes.
        '''
        return [n async for n in self.eval(text, opts=opts)]

    async def stormlist(self, text, opts=None):
        # an ease-of-use API for testing
        return [m async for m in self.storm(text, opts=opts)]

    async def storm(self, text, opts=None):
        '''
        Evaluate a storm query and yield result messages.
        Yields:
            ((str,dict)): Storm messages.
        '''
        await self.reqValid()

        if not isinstance(text, str):
            mesg = 'Storm query text must be a string'
            raise s_exc.BadArg(mesg=mesg)

        opts = self.core._initStormOpts(opts)
        user = self.core._userFromOpts(opts)

        MSG_QUEUE_SIZE = 1000
        chan = asyncio.Queue(MSG_QUEUE_SIZE)

        taskinfo = {'query': text, 'view': self.iden}
        taskiden = opts.get('task')
        meta = opts.get('meta')
        keepalive = opts.get('keepalive')
        if keepalive is not None and keepalive <= 0:
            raise s_exc.BadArg(mesg=f'keepalive must be > 0; got {keepalive}')

        synt = s_task.current()
        if synt is None or taskiden is not None:
            # we only want to promote if we aren't already a syntask because we're probably a worker task that shouldn't
            # show up in the main task list. a caller which asked for a specific task iden gets
            # that iden or a BadArg, never a different one, so promote to let the Boss enforce it.
            synt = await self.core.boss.promote('storm', user=user, info=taskinfo, taskiden=taskiden)

        # None means no filtering. A list, including an empty one, means exactly the
        # message types it names and nothing else.
        show = opts.get('show')

        # the inverse of show: every message type except the ones it names. An empty
        # list hides nothing. _initStormOpts() has already rejected setting both.
        hide = opts.get('hide')
        if hide is not None:
            hide = set(hide)

        def isshown(name):
            if show is not None:
                return name in show

            if hide is not None:
                return name not in hide

            return True

        mode = opts.get('mode', 'storm')

        texthash = s_storm.queryhash(text)

        async def runStorm():
            cancelled = False
            tick = s_common.now()
            abstick = s_common.mononow()
            count = 0
            try:

                initinfo = {'tick': tick, 'text': text, 'abstick': abstick,
                            'hash': texthash, 'task': synt.iden}

                # echoed by reference; the opts dict belongs to the caller.
                if meta is not None:
                    initinfo['meta'] = meta

                if isshown('init'):
                    await chan.put(('init', initinfo))

                # Try text parsing. If this fails, we won't be able to get a storm
                # runtime, so catch and pass the `err` message
                query = await self.core.getStormQuery(text, mode=mode)

                shownode = isshown('node')

                async with self.core.getStormRuntime(query, opts=opts, view=self, user=user) as runt:

                    if keepalive:
                        runt.schedCoro(runt.keepalive(keepalive))

                    if show is not None:
                        [runt.bus.on(n, chan.put) for n in show]

                    elif hide:
                        # link() has no per event filtering, so the relay drops the
                        # hidden types itself. An empty hide filters nothing and so
                        # takes the plain relay below.
                        async def putshown(mesg):
                            if mesg[0] not in hide:
                                await chan.put(mesg)

                        runt.bus.link(putshown)

                    else:
                        runt.bus.link(chan.put)

                    if shownode:
                        async for pode in runt.iterStormPodes():
                            await chan.put(('node', pode))
                            count += 1

                    else:
                        info = {'mode': opts.get('mode', 'storm'), 'view': self.iden}
                        self.core._logStormQuery(text, user, info=info, meta=opts.get('meta'))
                        async for item in runt.execute():
                            count += 1

            except s_stormctrl.StormExit:
                pass

            except asyncio.CancelledError:
                extra = self.core.getLogExtra(text=text)
                logger.warning('Storm runtime cancelled.', extra=extra)
                cancelled = True
                raise

            except Exception as e:
                mesg = ''
                if isinstance(e, s_stormctrl.StormLoopCtrl):
                    mesg = f'Loop control statement "{e.statement}" used outside of a loop.'
                    e = s_exc.StormRuntimeError(mesg=mesg, statement=e.statement, highlight=e.get('highlight'))
                elif isinstance(e, s_stormctrl.StormGenrCtrl):
                    mesg = f'Generator control statement "{e.statement}" used outside of a generator function.'
                    e = s_exc.StormRuntimeError(mesg=mesg, statement=e.statement, highlight=e.get('highlight'))
                logmesg = f'Error during storm execution for {{ {text} }}'
                if mesg:
                    logmesg = f'{logmesg} - {mesg}'
                else:
                    logmesg = f'{logmesg}: {e}'

                logger.error(logmesg, extra=self.core.getLogExtra(text=text, view=self.iden))

                enfo = s_common.err(e)
                enfo[1].pop('esrc', None)
                enfo[1].pop('ename', None)

                if isshown('err'):
                    await chan.put(('err', enfo))

            finally:
                if not cancelled:
                    abstock = s_common.mononow()
                    abstook = abstock - abstick
                    tock = tick + abstook
                    nexsoffs = await self.core.getNexsOffs()

                    # always queued, because it is what terminates the message pump
                    # below. Whether the caller sees it is decided there.
                    await chan.put(('fini', {'tock': tock, 'abstock': abstock, 'took': abstook,
                                             'count': count, 'nexsoffs': nexsoffs}))

        with s_scope.enter({'user': user}):

            await synt.worker(runStorm(), name='runstorm')

            while True:

                mesg = await chan.get()
                kind = mesg[0]

                if kind == 'node':
                    yield mesg
                    continue

                if kind == 'fini':
                    if isshown('fini'):
                        yield mesg
                    break

                yield mesg

    async def iterStormPodes(self, text, opts=None):

        await self.reqValid()

        opts = self.core._initStormOpts(opts)
        user = self.core._userFromOpts(opts)

        taskinfo = {'query': text, 'view': self.iden}
        taskiden = opts.get('task')
        await self.core.boss.promote('storm', user=user, info=taskinfo, taskiden=taskiden)

        mode = opts.get('mode', 'storm')
        query = await self.core.getStormQuery(text, mode=mode)

        with s_scope.enter({'user': user}):
            async with self.core.getStormRuntime(query, opts=opts, view=self, user=user) as runt:
                async for pode in runt.iterStormPodes():
                    yield pode

    @s_nexus.Pusher.onPushAuto('trig:q:add', passitem=True, reader=False)
    async def addTrigQueue(self, triginfo, nexsitem):
        nexsoff, nexsmesg = nexsitem
        self.trigqueue.add(triginfo, indx=nexsoff)

    @s_nexus.Pusher.onPushAuto('trig:q:del', reader=False)
    async def delTrigQueue(self, offs):
        self.trigqueue.pop(offs)

    @s_nexus.Pusher.onPushAuto('view:set')
    async def setViewInfo(self, name, valu):
        '''
        Set a mutable view property.
        '''
        if name not in ('name', 'desc', 'parent', 'protected', 'quorum'):
            mesg = f'{name} is not a valid view info key'
            raise s_exc.BadOptValu(mesg=mesg)

        if name == 'parent':

            parent = self.core.reqView(valu, mesg='The parent view must already exist.')
            if parent.iden == self.iden:
                mesg = 'A view may not have parent set to itself.'
                raise s_exc.BadArg(mesg=mesg)

            if parent.isForkOf(self.iden):
                mesg = 'Circular dependency of view parents is not supported.'
                raise s_exc.BadArg(mesg=mesg)

            if self.parent is not None:
                if self.parent.iden == parent.iden:
                    return valu
                mesg = 'You may not set parent on a view which already has one.'
                raise s_exc.BadArg(mesg=mesg)

            if len(self.layers) != 1:
                mesg = 'You may not set parent on a view which has more than one layer.'
                raise s_exc.BadArg(mesg=mesg)

            self.parent = parent
            self.info[name] = valu
            if not self.core.readonly:
                self.core.viewdefs.set(self.iden, self.info)
            parent._children.append(self)

            await self._calcForkLayers()

            for view in self.core.views.values():
                if view.isForkOf(self.iden):
                    await view._calcForkLayers()

            self.core._calcViewsByLayer()

        else:
            if name == 'protected' and valu:
                if self.merging:
                    mesg = f'Cannot protect view ({self.iden}); a merge is already in progress.'
                    raise s_exc.BadState(mesg=mesg, view=self.iden)

                if self.getMergeRequest() is not None:
                    mesg = (f'Cannot protect view ({self.iden}); a quorum merge request '
                            f'is already pending. Resolve or withdraw the request first.')
                    raise s_exc.BadState(mesg=mesg, view=self.iden)

            if name == 'quorum':
                # TODO hack a schema test until the setViewInfo API is updated to
                # enforce ( which will need to be done very carefully to prevent
                # existing non-compliant values from causing issues with existing views )
                if valu is not None:
                    vdef = s_msgpack.deepcopy(self.info)
                    vdef['quorum'] = s_msgpack.deepcopy(valu)
                    s_schemas.reqValidView(vdef)
                else:
                    for view in list(self._children):
                        if view.getMergeRequest() is not None:
                            await view._delMergeRequest()

            if valu is None:
                self.info.pop(name, None)
            else:
                self.info[name] = valu

            if not self.core.readonly:
                self.core.viewdefs.set(self.iden, self.info)

        await self.core.feedBeholder('view:set', {'iden': self.iden, 'name': name, 'valu': valu},
                                     gates=[self.iden, self.layers[0].iden])
        return valu

    async def _setLayerIdens(self, idens):
        # this may only be called from within a nexus handler...
        self.info['layers'] = idens
        if not self.core.readonly:
            self.core.viewdefs.set(self.iden, self.info)
        await self._initViewLayers()
        await self.core.feedBeholder('view:set', {'iden': self.iden, 'name': 'layers', 'valu': idens},
                                     gates=[self.iden, self.layers[0].iden])

    async def addLayer(self, layriden, indx=None):
        if any(layriden == layr.iden for layr in self.layers):
            raise s_exc.DupIden(mesg='May not have the same layer in a view twice')

        return await self._push('view:addlayer', layriden, indx)

    @s_nexus.Pusher.onPush('view:addlayer')
    async def _addLayer(self, layriden, indx=None):

        for view in self.core.views.values():
            if view.parent is self:
                raise s_exc.ReadOnlyLayer(mesg='May not change layers that have been forked from')

        if self.parent is not None:
            raise s_exc.ReadOnlyLayer(mesg='May not change layers of forked view')

        layr = self.core.layers.get(layriden)
        if layr is None:
            raise s_exc.NoSuchLayer(mesg=f'No such layer {layriden}', iden=layriden)

        if layr in self.layers:
            return

        if indx is None:
            self.layers.append(layr)
        else:
            self.layers.insert(indx, layr)

        self.wlyr = self.layers[0]

        self.info['layers'] = [lyr.iden for lyr in self.layers]
        if not self.core.readonly:
            self.core.viewdefs.set(self.iden, self.info)

        await self.core.feedBeholder('view:addlayer', {'iden': self.iden, 'layer': layriden, 'indx': indx}, gates=[self.iden, layriden])
        self.core._calcViewsByLayer()

    @s_nexus.Pusher.onPushAuto('view:setlayers')
    async def setLayers(self, layers):
        '''
        Set the view layers from a list of idens.
        NOTE: view layers are stored "top down" (the write layer is self.layers[0])
        '''
        layrs = []

        if self.parent is not None:
            mesg = 'You cannot set the layers of a forked view.'
            raise s_exc.BadArg(mesg=mesg)

        for iden in layers:
            layr = self.core.layers.get(iden)
            if layr is None:
                raise s_exc.NoSuchLayer(mesg=f'No such layer {iden}', iden=iden)
            if not layrs and layr.readonly:
                raise s_exc.ReadOnlyLayer(mesg=f'First layer {layr.iden} must not be read-only')

            layrs.append(layr)

        self.invalid = None
        self.layers = layrs
        self.wlyr = layrs[0]
        self.clearCache()

        self.info['layers'] = layers
        if not self.core.readonly:
            self.core.viewdefs.set(self.iden, self.info)

        await self.core.feedBeholder('view:setlayers', {'iden': self.iden, 'layers': layers}, gates=[self.iden, layers[0]])

        await self._calcChildViews()
        self.core._calcViewsByLayer()

    async def _calcChildViews(self):

        todo = collections.deque([self])

        byparent = collections.defaultdict(list)
        for view in self.core.views.values():
            if view.parent is None:
                continue

            byparent[view.parent].append(view)

        while todo:

            view = todo.pop()

            for child in byparent.get(view, ()):

                layers = [child.layers[0]]
                layers.extend(view.layers)

                child.layers = layers
                child.wlyr = layers[0]
                child.clearCache()

                # convert layers to a list of idens...
                lids = [layr.iden for layr in layers]
                child.info['layers'] = lids
                if not self.core.readonly:
                    self.core.viewdefs.set(child.iden, child.info)

                await self.core.feedBeholder('view:setlayers', {'iden': child.iden, 'layers': lids}, gates=[child.iden, lids[0]])

                todo.append(child)

    def children(self):
        return tuple(self._children)

    async def insertParentFork(self, useriden, name=None):
        '''
        Insert a new View between a forked View and its parent.

        Returns:
            New view definition with the same perms as the current fork.
        '''
        if not self.isafork():
            mesg = f'View ({self.iden}) is not a fork, cannot insert a new fork between it and parent.'
            raise s_exc.BadState(mesg=mesg)

        self._reqNotMerging()

        ctime = s_common.now()
        layriden = s_common.guid()

        ldef = {
            'iden': layriden,
            'created': ctime,
            'creator': useriden,
            'readonly': False
        }

        if name is None:
            if (pname := self.parent.info.get('name')) is not None:
                name = f'inserted fork of {pname}'
            else:
                name = f'inserted fork of {self.parent.iden}'

        vdef = {
            'iden': s_common.guid(),
            'name': name,
            'created': ctime,
            'creator': useriden,
            'parent': self.parent.iden,
            'layers': [layriden] + [lyr.iden for lyr in self.parent.layers]
        }

        s_layer.reqValidLdef(ldef)
        s_schemas.reqValidView(vdef)

        self.core._reqCreatedHookDepth()

        pack = await self._push('view:forkparent', ldef, vdef)
        return await self.core._runCreatedHooks(vdef['iden'], pack)

    @s_nexus.Pusher.onPush('view:forkparent', passitem=True)
    async def _insertParentFork(self, ldef, vdef, nexsitem):

        s_layer.reqValidLdef(ldef)
        s_schemas.reqValidView(vdef)

        # a merge may have started since the request was validated
        self._reqNotMerging()

        if self.getMergeRequest() is not None:
            await self._delMergeRequest()

        await self.core._addLayer(ldef, nexsitem)
        await self.core._addView(vdef)

        forkiden = vdef.get('iden')
        oldparent = self.parent
        self.info['parent'] = forkiden
        self.parent = self.core.reqView(forkiden)
        if not self.core.readonly:
            self.core.viewdefs.set(self.iden, self.info)
        if oldparent is not None:
            oldparent._children.remove(self)
        self.parent._children.append(self)

        mesg = {'iden': self.iden, 'name': 'parent', 'valu': forkiden}
        await self.core.feedBeholder('view:set', mesg, gates=[self.iden, self.layers[0].iden])

        await self._calcForkLayers()

        for view in self.core.views.values():
            if view.isForkOf(self.iden):
                await view._calcForkLayers()

        self.core._calcViewsByLayer()

        await self._copyGatePerms(self.iden, forkiden)

        return await self.parent.pack()

    async def insertChildFork(self, useriden, name=None):
        '''
        Insert a new View between this View and all of its child Views.

        Returns:
            New view definition with the same perms as the current view.
        '''
        self._reqNotMerging()

        ctime = s_common.now()
        layriden = s_common.guid()

        ldef = {
            'iden': layriden,
            'created': ctime,
            'creator': useriden,
            'readonly': False
        }

        if name is None:
            if (vname := self.info.get('name')) is not None:
                name = f'inserted fork of {vname}'
            else:
                name = f'inserted fork of {self.iden}'

        vdef = {
            'iden': s_common.guid(),
            'name': name,
            'created': ctime,
            'creator': useriden,
            'parent': self.iden,
            'layers': [layriden] + [lyr.iden for lyr in self.layers]
        }

        # the forks' pending merge requests now target the new view, so it
        # carries this view's quorum to keep them (and their votes) valid.
        if (quorum := self.info.get('quorum')) is not None:
            vdef['quorum'] = s_msgpack.deepcopy(quorum, use_list=True)

        s_layer.reqValidLdef(ldef)
        s_schemas.reqValidView(vdef)

        self.core._reqCreatedHookDepth()

        pack = await self._push('view:forkchild', ldef, vdef)
        return await self.core._runCreatedHooks(vdef['iden'], pack)

    @s_nexus.Pusher.onPush('view:forkchild', passitem=True)
    async def _insertChildFork(self, ldef, vdef, nexsitem):

        s_layer.reqValidLdef(ldef)
        s_schemas.reqValidView(vdef)

        # a merge may have started since the request was validated
        self._reqNotMerging()

        forkiden = vdef.get('iden')

        # snapshot the children before the new fork becomes one of them. a child
        # which is merging stays put so its merge completes into this view.
        kids = [view for view in self.children() if view.iden != forkiden and not view.merging]

        await self.core._addLayer(ldef, nexsitem)
        await self.core._addView(vdef)

        fork = self.core.reqView(forkiden)

        for kid in kids:

            kid.info['parent'] = forkiden
            kid.parent = fork
            if not self.core.readonly:
                self.core.viewdefs.set(kid.iden, kid.info)

            self._children.remove(kid)
            fork._children.append(kid)

            mesg = {'iden': kid.iden, 'name': 'parent', 'valu': forkiden}
            await self.core.feedBeholder('view:set', mesg, gates=[kid.iden, kid.layers[0].iden])

        await fork._calcChildViews()

        self.core._calcViewsByLayer()

        await self._copyGatePerms(self.iden, forkiden)
        await self._copyGatePerms(self.wlyr.iden, ldef.get('iden'))

        return await fork.pack()

    def _reqNotMerging(self):
        if self.merging:
            mesg = f'View ({self.iden}) is currently merging, cannot insert a new fork.'
            raise s_exc.BadState(mesg=mesg)

    async def _copyGatePerms(self, srciden, gateiden):
        '''
        Copy the user and role rules from one AuthGate to another AuthGate.
        '''
        authgate = await self.core.getAuthGate(srciden)
        if authgate is None:  # pragma: no cover
            return

        # these are durable auth writes
        if not self.core.readonly:
            for userinfo in authgate.get('users'):
                useriden = userinfo.get('iden')
                if (user := self.core.auth.user(useriden)) is None:  # pragma: no cover
                    logger.warning(f'AuthGate {srciden} refers to unknown user {useriden}')
                    continue

                await user.setRules(userinfo.get('rules'), gateiden=gateiden, nexs=False)
                # grant only, so the creator never loses admin on a new gate
                if userinfo.get('admin'):
                    await user.setAdmin(True, gateiden=gateiden, logged=False)

            for roleinfo in authgate.get('roles'):
                roleiden = roleinfo.get('iden')
                if (role := self.core.auth.role(roleiden)) is None:  # pragma: no cover
                    logger.warning(f'AuthGate {srciden} refers to unknown role {roleiden}')
                    continue

                await role.setRules(roleinfo.get('rules'), gateiden=gateiden, nexs=False)

    async def fork(self, ldef=None, vdef=None):
        '''
        Make a new view inheriting from this view with the same layers and a new write layer on top

        Args:
            ldef:  layer parameter dict
            vdef:  view parameter dict
            Passed through to cortex.addLayer

        Returns:
            new view object, with an iden the same as the new write layer iden
        '''
        if ldef is None:
            ldef = {}

        if vdef is None:
            vdef = {}

        self.core._reqCreatedHookDepth()

        ldef = await self.core.addLayer(ldef)
        layriden = ldef.get('iden')

        vdef['parent'] = self.iden
        vdef['layers'] = [layriden] + [lyr.iden for lyr in self.layers]

        return await self.core.addView(vdef)

    async def merge(self, useriden=None, force=False):
        '''
        Schedule a merge of this forked view into its parent.

        The forking layer is flipped to read-only and a background task
        copies the edits into the parent. The call returns immediately with
        the merge info. The forked view and its top layer are removed when
        the merge completes. The merge resumes automatically across cell
        restarts.
        '''
        if useriden is None:
            user = await self.core.auth.getUserByName('root')
        else:
            user = await self.core.auth.reqUser(useriden)

        # Flip the forking layer to read-only via Nexus before checking
        # mergeAllowed so mirrors converge and no new edits can land
        # between the check and the nexus handler running. The handler
        # does not re-check mergeAllowed. Restore the prior readonly
        # state if the check or a merging hook fails or is cancelled so the caller can recover.
        wasreadonly = self.wlyr.readonly
        if not wasreadonly:
            await self.wlyr.setLayerInfo('readonly', True)
        try:
            await self.mergeAllowed(user, force=force)
            await self.core._runViewHooks('merging', self)
        except (asyncio.CancelledError, Exception):
            if not wasreadonly:
                await self.wlyr.setLayerInfo('readonly', False)
            raise

        mergeinfo = {
            'iden': s_common.guid(),
            'creator': user.iden,
            'created': s_common.now(),
        }

        return await self._push('view:merge', mergeinfo)

    @s_nexus.Pusher.onPush('view:merge')
    async def _merge(self, mergeinfo):

        if self.merging:
            return self.getMergeRequest()

        if not self.core.readonly:
            lkey = self.bidn + b'merge:req'
            await self.core.slab.put(lkey, s_msgpack.en(mergeinfo), db='view:meta')

        await self._initMergeState(dict(mergeinfo), mergeinfo.get('created'))

        return mergeinfo

    async def swapLayer(self):
        oldlayr = self.layers[0]
        newlayr = await self.core._twinLayer(oldlayr)
        await self.core.swapLayer(oldlayr.iden, newlayr.iden)
        await self.core.delLayer(oldlayr.iden)

    async def wipeLayer(self, useriden=None):
        '''
        Delete the data in the write layer by generating del nodeedits.
        Triggers will be run.
        '''

        if useriden is None:
            user = await self.core.auth.getUserByName('root')
        else:
            user = await self.core.auth.reqUser(useriden)

        await self.wipeAllowed(user)

        meta = {
            'time': s_common.now(),
            'user': user.iden
        }

        async for nodeedit in self.layers[0].iterWipeNodeEdits():
            await self.saveNodeEdits([nodeedit], meta)

    def _confirm(self, user, perms):
        layriden = self.layers[0].iden
        if user.allowed(perms, gateiden=layriden):
            return

        perm = '.'.join(perms)
        mesg = f'User ({user.name}) must have permission {perm} on write layer {layriden} of view {self.iden}'
        raise s_exc.AuthDeny(mesg=mesg, perm=perm, user=user.iden, username=user.name)

    async def mergeAllowed(self, user=None, force=False):
        '''
        Check whether a user can merge a view into its parent.

        NOTE: This API may not be used to check for merges based on quorum votes.
        '''
        if self.parent is None:
            raise s_exc.CantMergeView(mesg=f'Cannot merge view ({self.iden}) that has not been forked.')

        if self.info.get('protected'):
            raise s_exc.CantMergeView(mesg=f'Cannot merge view ({self.iden}) that has protected set.')

        if self.parent.info.get('quorum') is not None:
            raise s_exc.CantMergeView(mesg=f'Cannot merge view({self.iden}). Parent view requires quorum voting.')

        if self.trigqueue.size and not force:
            raise s_exc.CantMergeView(mesg=f'There are still {self.trigqueue.size} triggers waiting to complete.', canforce=True)

        parentlayr = self.parent.layers[0]
        if parentlayr.readonly:
            raise s_exc.ReadOnlyLayer(mesg="May not merge if the parent's write layer is read-only")

        if user is None or user.isAdmin() or user.isAdmin(gateiden=parentlayr.iden):
            return

        fromlayr = self.layers[0]
        await fromlayr.confirmLayerEditPerms(user, parentlayr.iden)

        # The merge background task ends by deleting the forking view and
        # its write layer. Pre-check those perms here so the caller sees a
        # synchronous AuthDeny rather than a silently-dropped error.
        user.confirm(('view', 'del'), gateiden=self.iden)
        user.confirm(('layer', 'del'), gateiden=fromlayr.iden)

    async def wipeAllowed(self, user=None):
        '''
        Check whether a user can wipe the write layer in the current view.
        '''
        if user is None or user.isAdmin():
            return

        layer = self.layers[0]
        await layer.confirmLayerEditPerms(user, layer.iden, delete=True)

    async def runOnStorm(self, node, storm):
        '''Execute a Storm query as a data model on-event callback.'''
        if self.core.migration or self.core.safemode:
            return

        user = self.core.auth.rootuser
        if (runt := s_scope.get('runt')) is not None:
            user = runt.user

        query = await self.core.getStormQuery(storm)
        async with await s_storm.Runtime.anit(query, self, user=user) as runt:
            runt.asroot = True
            runt.addInput(node)
            await s_common.aspin(runt.execute())

    async def runTagAdd(self, node, tag, useriden):

        if self.core.safemode:
            return

        # Run any trigger handlers
        await self.triggers.runTagAdd(node, tag, useriden)

    async def runTagDel(self, node, tag, useriden):

        if self.core.safemode:
            return

        await self.triggers.runTagDel(node, tag, useriden)

    async def runNodeAdd(self, node, useriden):

        if self.core.safemode:
            return

        await self.triggers.runNodeAdd(node, useriden)

    async def runNodeDel(self, node, useriden):

        if self.core.safemode:
            return

        await self.triggers.runNodeDel(node, useriden)

    async def runPropSet(self, node, prop, useriden):
        '''
        Handle when a prop set trigger event fired
        '''
        if self.core.safemode:
            return

        await self.triggers.runPropSet(node, prop, useriden)

    async def runEdgeAdd(self, n1, edge, n2nid, n2form, useriden):

        if self.core.safemode:
            return

        await self.triggers.runEdgeAdd(n1, edge, n2nid, n2form, useriden)

    async def runEdgeDel(self, n1, edge, n2nid, n2form, useriden):

        if self.core.safemode:
            return

        await self.triggers.runEdgeDel(n1, edge, n2nid, n2form, useriden)

    async def addTrigger(self, tdef):
        '''
        Adds a trigger to the view.
        '''
        iden = tdef.get('iden')
        if iden is None:
            tdef['iden'] = s_common.guid()
        elif self.triggers.get(iden) is not None:
            raise s_exc.DupIden(mesg='A trigger with this iden already exists')

        tdef['view'] = self.iden

        root = await self.core.auth.getUserByName('root')

        tdef.setdefault('created', s_common.now())
        tdef.setdefault('user', root.iden)
        tdef.setdefault('creator', tdef.get('user'))
        tdef.setdefault('async', False)
        tdef.setdefault('enabled', True)

        s_schemas.reqValidTriggerDef(tdef)

        return await self._push('trigger:add', tdef)

    @s_nexus.Pusher.onPush('trigger:add')
    async def _onPushAddTrigger(self, tdef):

        s_schemas.reqValidTriggerDef(tdef)

        # guard on the in-memory triggers registry (what this handler builds), not
        # the read-through trigdict.
        if (trig := self.triggers.get(tdef['iden'])) is not None:
            return trig.pack()

        # reqNoAuthGate is a leader-side precondition; on a readonly cortex the gate
        # already exists (shared read-through).
        if not self.core.readonly:
            self.core.auth.reqNoAuthGate(tdef['iden'])

        user = self.core.auth.user(tdef['user'])
        await self.core.getStormQuery(tdef['storm'])

        trig = await self.triggers.load(tdef)

        # the trigger def, auth gate and admin grant are shared read-through.
        if not self.core.readonly:
            self.trigdict.set(trig.iden, tdef)
            await self.core.auth.addAuthGate(trig.iden, 'trigger')
            await user.setAdmin(True, gateiden=tdef.get('iden'), logged=False)

        await self.core.feedBeholder('trigger:add', trig.pack(), gates=[trig.iden])

        return trig.pack()

    async def getTrigger(self, iden):
        trig = self.triggers.get(iden)
        if trig is None:
            raise s_exc.NoSuchIden(mesg=f"Trigger not found {iden=}", iden=iden)

        return trig

    async def delTrigger(self, iden):
        trig = self.triggers.get(iden)
        if trig is None:
            raise s_exc.NoSuchIden(mesg=f"Trigger not found {iden=}", iden=iden)

        return await self._push('trigger:del', iden)

    @s_nexus.Pusher.onPush('trigger:del')
    async def _delTrigger(self, iden):
        '''
        Delete a trigger from the view.
        '''
        trig = self.triggers.pop(iden)
        if trig is None:
            return

        await self.core.feedBeholder('trigger:del', {'iden': trig.iden, 'view': trig.view.iden}, gates=[trig.iden])
        if not self.core.readonly:
            self.trigdict.pop(trig.iden)
            await self.core.auth.delAuthGate(trig.iden)

    @s_nexus.Pusher.onPushAuto('trigger:set')
    async def setTriggerInfo(self, iden, edits):
        trig = self.triggers.get(iden)
        if trig is None:
            raise s_exc.NoSuchIden(mesg=f"Trigger not found {iden=}", iden=iden)

        for name, valu in edits.items():
            await trig.set(name, valu)

        await self.core.feedBeholder('trigger:set', {'iden': trig.iden, 'view': trig.view.iden, 'name': name, 'valu': valu}, gates=[trig.iden])
        return trig.pack()

    async def listTriggers(self):
        '''
        List all the triggers in the view.
        '''
        trigs = self.triggers.list()
        return trigs

    async def delete(self):
        '''
        Delete the metadata for this view.

        Note: this does not delete any layer storage.
        '''
        await self.fini()

        # a readonly cortex drops the view from its in-memory state (done by
        # fini's onfini handler above), but it must NEVER delete the on-disk
        # storage.
        if self.core.readonly:
            return

        await self.trigdict.truncate()
        await self._wipeViewMeta()
        shutil.rmtree(self.dirn, ignore_errors=True)

    async def addNode(self, form, valu, props=None, user=None, norminfo=None):

        await self.reqValid()

        if user is None:
            if (runt := s_scope.get('runt')) is not None:
                user = runt.user
            else:
                user = self.core.auth.rootuser

        async with self.getEditor(user=user, transaction=True) as editor:
            node = await editor.addNode(form, valu, props=props, norminfo=norminfo)

        return await self.getNodeByNdef(node.ndef)

    async def addNodes(self, nodedefs, user=None):
        '''
        Add/merge nodes in bulk.

        The addNodes API is designed for bulk adds which will
        also set properties, add tags, add edges, and set nodedata to existing nodes.
        Nodes are specified as a list of the following tuples:

            ( (form, valu), {'props':{}, 'tags':{}})

        Args:
            nodedefs (list): A list of nodedef tuples.
            user (User): The user to add the nodes as.

        Returns:
            (list): A list of xact messages.
        '''
        await self.reqValid()

        runt = s_scope.get('runt')

        if user is None:
            if runt is not None:
                user = runt.user
            else:
                user = self.core.auth.rootuser

        for nodedefn in nodedefs:

            node = await self._addNodeDef(nodedefn, user=user, runt=runt)
            if node is not None:
                yield node

            await asyncio.sleep(0)

    async def _replayPodeVirts(self, tobj, valu, norminfo, envl):
        """
        Replay the virtual property values carried by a packed node envelope onto a
        value which has already been normed.

        The envelope renders every virtual property, including the ones derived from
        the value rather than set on it, so one which cannot be set on its own (an
        ival duration, say) is skipped. Those already hold the value they describe.
        """
        virts = envl[1].get('v')
        if virts is None:
            return valu, norminfo

        norminfo = dict(norminfo)

        for vname, vitem in virts.items():

            try:
                valu, vinfo = await tobj.normVirt(vname, valu, vitem[0], oldvirts=norminfo.get('virts'))

            except (s_exc.BadTypeValu, s_exc.NoSuchVirt):
                continue

            for vkey, vvalu in vinfo.items():
                if vkey == 'adds':
                    adds = list(norminfo.get('adds') or [])
                    adds.extend(vvalu)
                    norminfo['adds'] = adds
                else:
                    norminfo[vkey] = vvalu

        return valu, norminfo

    async def _addNodeDef(self, nodedefn, user, runt=None):

        (formname, formvalu), forminfo = nodedefn

        if isinstance(formvalu, list):
            formvalu = tuple(formvalu)

        props = forminfo.get('props')

        async with self.getEditor(user=user) as editor:

            try:
                form = self.core.model.form(formname)
                if form is None:
                    raise s_exc.NoSuchForm(mesg=f'No form named {formname} for valu={formvalu}.')

                norm, norminfo = await form.type.normFromTypedValu(formvalu, opts=self.normopts)
                protonode = await editor.addNode(formname, norm, norminfo=norminfo)
            except Exception as e:
                if runt is not None:
                    await runt.warn(str(e))

                logger.exception(f'Error adding node {formname}={formvalu}')
                return

            if props is not None:
                for propname, propvalu in props.items():
                    try:
                        if (prop := protonode.form.props.get(propname)) is None:
                            raise s_exc.NoSuchProp.init(propname)

                        if prop.info.get('computed'):
                            continue

                        typedvalu = s_node.getPodeTval(protonode.form, prop, propvalu)

                        norm, norminfo = await prop.type.normFromTypedValu(typedvalu, opts=self.normopts)
                        norm, norminfo = await self._replayPodeVirts(prop.type, norm, norminfo, propvalu)

                        await protonode.set(propname, norm, norminfo=norminfo)
                    except Exception as e:
                        if runt is not None:
                            await runt.warn(str(e))

                        mesg = f'Error adding prop {propname}={propvalu} to node {formname}={formvalu}'
                        logger.exception(mesg)

            tags = forminfo.get('tags')
            if tags is not None:
                for tagname, tagenvl in tags.items():
                    tagvalu = None
                    try:
                        # a tag is packed as an envelope like any other value
                        tagvalu, _taginfo = tagenvl

                        await protonode.addTag(tagname, tagvalu)
                    except Exception as e:
                        if runt is not None:
                            await runt.warn(str(e))

                        mesg = f'Error adding tag {tagname}'
                        if tagvalu is not None:
                            mesg += f'={tagvalu}'
                        mesg += f' to node {formname}={formvalu}'
                        logger.exception(mesg)

            nodedata = forminfo.get('nodedata')
            if isinstance(nodedata, dict):
                for dataname, datavalu in nodedata.items():
                    if not isinstance(dataname, str):
                        continue

                    try:
                        await protonode.setData(dataname, datavalu)
                    except Exception as e:
                        if runt is not None:
                            await runt.warn(str(e))

                        logger.exception(f'Error adding nodedata {dataname} to node {formname}={formvalu}')

            tagprops = forminfo.get('tagprops')
            if tagprops is not None:
                for tag, props in tagprops.items():
                    for name, envl in props.items():
                        valu = None
                        try:
                            # a tag property is packed as an envelope like any other
                            # value, and an unvalidated unpack would both abort the
                            # batch and accept any two element sequence.
                            if not isinstance(envl, (tuple, list)) or len(envl) != 2 or not isinstance(envl[1], dict):
                                mesg = f'Tag property {tag}:{name} is not a packed node property envelope.'
                                raise s_exc.BadTypeValu(mesg=mesg, tag=tag, prop=name, valu=envl)

                            valu = envl[0]

                            # the packed value is the stored norm, so it is re-normed as
                            # the typed value it is rather than as fresh input. an unknown
                            # tag property is left for setTagProp() to reject, since it
                            # adds the tag before it validates the property name
                            norminfo = None
                            if (tprop := self.core.model.tagprop(name)) is not None:
                                valu, norminfo = await tprop.type.normFromTypedValu(valu, opts=self.normopts)
                                valu, norminfo = await self._replayPodeVirts(tprop.type, valu, norminfo, envl)

                            await protonode.setTagProp(tag, name, valu, norminfo=norminfo)
                        except Exception as e:
                            if runt is not None:
                                await runt.warn(str(e))

                            mesg = f'Error adding tagprop {tag}:{name}={valu} to node {formname}={formvalu}'
                            logger.exception(mesg)

            if (edges := forminfo.get('edges')) is not None:
                n2adds = []
                for verb, n2dest in edges:
                    if isinstance(n2dest, (tuple, list)):
                        (n2formname, n2valu) = n2dest
                        n2form = self.core.model.form(n2formname)
                        if n2form is None:
                            continue

                        try:
                            n2valu, _ = await n2form.type.norm(n2valu, opts=self.normopts)
                        except s_exc.BadTypeValu as e:
                            continue

                        nidval = self.wlyr.stortypes[n2form.type.stortype].nidNorm(n2valu)
                        n2nid = self.core.getNidByNdef((n2formname, nidval))
                        if n2nid is None:
                            n2adds.append((n2formname, n2valu, verb, nidval))
                            continue

                    else:
                        continue

                    try:
                        await protonode.addEdge(verb, n2nid)
                    except Exception as e:
                        if runt is not None:
                            await runt.warn(str(e))

                        logger.exception(f'Error adding edge -({verb})> {n2dest} to node {formname}={formvalu}')

                if n2adds:
                    async with self.getEditor() as n2editor:
                        for (n2form, n2valu, _, _) in n2adds:
                            try:
                                await n2editor.addNode(n2form, n2valu)
                            except Exception as e:
                                if runt is not None:
                                    await runt.warn(str(e))

                                logger.exception(f'Error adding node {n2form}={n2valu}')

                    for (n2form, n2valu, verb, nidval) in n2adds:
                        if (nid := self.core.getNidByNdef((n2form, nidval))) is not None:
                            try:
                                await protonode.addEdge(verb, nid, n2form=n2form)
                            except Exception as e:
                                if runt is not None:
                                    await runt.warn(str(e))

                                logger.exception(f'Error adding edge -({verb})> {n2form}={n2valu} to node {formname}={formvalu}')

        return await self.getNodeByNdef(protonode.ndef)

    async def getPropAltCount(self, prop, valu):
        # valu must be normalized in advance
        count = 0
        prophash = prop.type.typehash
        for prop in prop.getAlts():
            if prop.type.isarray and prop.type.arraytype.typehash is prophash:
                count += await self.getPropArrayCount(prop.full, valu=valu, norm=False)
            else:
                count += await self.getPropCount(prop.full, valu=valu, norm=False)
        return count

    async def getPropVirtCount(self, prop, valu, virt, maxsize=None):
        '''
        Return the number of nodes an exact lift by a virtual prop of a polymorphic
        property would yield. valu must be normalized in advance. If maxsize is set,
        counting may stop once the count reaches it.
        '''
        cmprvals = await prop.type.getStorCmprs('=', valu, virt=virt)
        typenames = [ntyp.name for ntyp in prop.type.getTypeSet()]

        count = 0
        for layr in self.layers:

            size = None
            if maxsize is not None:
                size = maxsize - count
                if size <= 0:
                    break

            count += await layr.countByPropVirt(prop.form.name, prop.name, cmprvals, virt, typenames, maxsize=size)

        return count

    async def nodesByPropAlts(self, prop, cmpr, valu, norm=True, virt=None):
        prophash = prop.type.typehash
        for prop in prop.getAlts():
            if prop.type.isarray and prop.type.arraytype.typehash is prophash:
                async for node in self.nodesByPropArray(prop.full, cmpr, valu, norm=norm, virt=virt):
                    yield node
            else:
                async for node in self.nodesByPropValu(prop.full, cmpr, valu, norm=norm, virt=virt):
                    yield node

    def getTagCache(self):
        '''
        Create a new tag cache bound to this view's syn:tag resolution.
        '''
        return s_cache.FixedCache(self._getTagNode, size=self.tagcachesize)

    async def _getTagNode(self, tagnorm):
        '''
        Resolve a (normed) tag name to its syn:tag node, following any :isnow
        redirects. Returns s_common.novalu when the tag does not exist. Does not
        add. This is the (uncached) getter backing a tag cache (see getTagCache).
        '''

        tagnode = await self.getNodeByNdef(('syn:tag', tagnorm))
        if tagnode is not None:
            seen = {tagnorm}
            isnow = tagnode.get('isnow')
            while isnow is not None:
                if isnow[1] in seen:
                    mesg = f'Tag redirection cycle detected while resolving {tagnorm}.'
                    raise s_exc.BadTag(mesg=mesg, tag=tagnorm)

                seen.add(isnow[1])
                tagnode = await self.getNodeByNdef(('syn:tag', isnow[1]))
                isnow = tagnode.get('isnow')

        if tagnode is None:
            return s_common.novalu

        return tagnode

    async def getNodeByNid(self, nid, tombs=False):
        return await self._joinStorNode(nid, tombs=tombs)

    async def getNodeByNdef(self, ndef, tombs=False, runts=False):
        '''
        Return a single Node by (form,valu) tuple.

        Args:
            ndef ((str,obj)): A (form,valu) ndef tuple.  valu must be
            normalized.

            tombs (bool): Resolve nodes which have been deleted.

            runts (bool): Resolve runt forms by lifting them. Runt nodes have no
            nid, so they are never resolved by the default ndef lookup.

        Returns:
            (synapse.lib.node.Node): The Node or None.
        '''
        form, valu = ndef

        if runts and (fobj := self.core.model.form(form)) is not None and fobj.isrunt:
            async for node in self.nodesByPropValu(form, '=', valu):
                return node

            return None

        if (ntyp := self.core.model.type(form)) is None:
            return None

        nval = self.wlyr.stortypes[ntyp.stortype].nidNorm(valu)

        if (nid := self.core.getNidByNdef((form, nval))) is not None:
            return await self._joinStorNode(nid, tombs=tombs)

    async def _joinStorNode(self, nid, tombs=False):

        node = self.livenodes.get(nid)
        if node is not None:
            await asyncio.sleep(0)

            if not tombs and not node.hasvalu():
                return None
            return node

        soderefs = []
        for layr in self.layers:
            sref = layr.genStorNodeRef(nid)
            if tombs is False:
                if sref.sode.get('antivalu') is not None:
                    return None
                elif sref.sode.get('valu') is not None:
                    tombs = True

            soderefs.append(sref)

        return await self._joinSodes(nid, soderefs)

    async def _joinSodes(self, nid, soderefs):

        node = self.livenodes.get(nid)
        if node is not None:
            await asyncio.sleep(0)
            return node

        ndef = None
        # make sure at least one layer has the primary property
        for envl in soderefs:
            valt = envl.sode.get('valu')
            if valt is not None:
                ndef = (envl.sode.get('form'), valt[0])
                break

        if ndef is None:
            await asyncio.sleep(0)
            return None

        node = s_node.Node(self, nid, ndef, soderefs)

        self.livenodes[nid] = node
        self.nodecache.append(node)

        await asyncio.sleep(0)
        return node

    async def addNodeEdits(self, edits, meta):
        '''
        A telepath compatible way to apply node edits to a view.

        NOTE: This does cause trigger execution.
        '''
        await self.reqValid()

        user = await self.core.auth.reqUser(meta.get('user'))

        # go with the anti-pattern for now...
        await self.saveNodeEdits(edits, meta=meta)

    async def storNodeEdits(self, edits, meta):
        await self.saveNodeEdits(edits, meta=meta)

    def _getTagTombDelEdits(self, tag):
        '''
        Get the edits which restore a tag along with each of the tags above it.

        Notes:
            A node may not carry a tag without also carrying the tags above it, so a
            restore cascades up the way NodeEditor.addTag() does. It does not cascade
            down, since a tag without the tags beneath it is a valid state.
        '''
        parts = tag.split('.')
        return [(s_layer.EDIT_TAG_TOMB_DEL, ('.'.join(parts[:indx]),)) for indx in range(1, len(parts) + 1)]

    async def delTombstone(self, nid, tombtype, tombinfo, runt):
        '''
        Remove a tombstone from the write layer of this view.

        Notes:
            Removing a tombstone makes the masked value visible again, so it is
            confirmed against the "add" permission for the value, not the "del" one.

        Returns:
            bool: True if the tombstone was removed, False if it was not present.
        '''
        if (ndef := self.core.getNidNdef(nid)) is None:
            mesg = f'delTombstone() got an invalid nid: {nid}'
            raise s_exc.BadArg(mesg=mesg, nid=nid)

        form = self.core.model.reqForm(ndef[0])

        if tombtype == s_layer.INDX_PROP:

            (_, propname) = tombinfo

            if propname is None:
                tomb = (s_layer.EDIT_NODE_TOMB_DEL, ())
                runt.layerConfirm(form.addperm)
            else:
                if (prop := form.props.get(propname)) is None:
                    mesg = f'delTombstone() got an invalid property: {form.name}:{propname}'
                    raise s_exc.BadArg(mesg=mesg, form=form.name, prop=propname)

                tomb = (s_layer.EDIT_PROP_TOMB_DEL, (propname,))
                runt.confirmPropSet(prop)

            edits = [tomb]

        elif tombtype == s_layer.INDX_TAG:

            (_, tag) = tombinfo
            edits = self._getTagTombDelEdits(tag)
            tomb = edits[-1]
            runt.layerConfirm(('node', 'tag', 'add', *tag.split('.')))

        elif tombtype == s_layer.INDX_TAGPROP:

            (_, tag, prop) = tombinfo
            tomb = (s_layer.EDIT_TAGPROP_TOMB_DEL, (tag, prop))

            # the tag comes back with the tagprop, since a node may not carry a
            # tagprop for a tag it does not have
            edits = self._getTagTombDelEdits(tag)
            edits.append(tomb)

            runt.layerConfirm(('node', 'tag', 'add', *tag.split('.')))

        elif tombtype == s_layer.INDX_NODEDATA:

            (name,) = tombinfo
            tomb = (s_layer.EDIT_NODEDATA_TOMB_DEL, (name,))
            edits = [tomb]
            runt.layerConfirm(('node', 'data', 'set', name))

        elif tombtype == s_layer.INDX_EDGE_VERB:

            (verb, n2nid) = tombinfo
            tomb = (s_layer.EDIT_EDGE_TOMB_DEL, (verb, n2nid))
            edits = [tomb]
            runt.layerConfirm(('node', 'edge', 'add', verb))

        else:
            mesg = f'delTombstone() got an unknown tombstone type: {tombtype!r}'
            raise s_exc.BadArg(mesg=mesg, tombtype=tombtype)

        meta = {
            'user': runt.user.iden,
            'time': s_common.now()
        }

        nodeedit = (s_common.int64un(nid), form.name, edits)
        nodeedits = await self.saveNodeEdits([nodeedit], meta, bus=runt.bus)

        # the layer drops a *_TOMB_DEL edit which has no tombstone to remove, so the
        # tombstone the caller named only comes back when it was really removed
        return any(tomb in changes for (_, _, changes) in nodeedits)

    async def scrapeIface(self, text, unique=False, refang=True):

        # Yields (form, normed valu, norminfo, info, raw valu) tuples. norminfo is
        # the result of norming the scraped value; node creation paths reuse it via
        # addNode(norminfo=...) to avoid a lossy re-norm (e.g. a guid constructor
        # sub-node would lose its deconf props). info is the match context. raw valu
        # is the scraped value prior to norming; callers that must re-norm it later
        # (e.g. after a round trip that drops norminfo) use it instead of the normed
        # valu, which a guid comp cannot re-norm from (its raw sub-fields are gone).
        async with await s_spooled.Set.anit(dirn=self.core.dirn, cell=self.core) as matches:  # type: s_spooled.Set
            # The synapse.lib.scrape APIs handle form arguments for us.
            async for item in s_scrape.contextScrapeAsync(text, refang=refang, first=False):
                form = item.pop('form')
                rawvalu = item.pop('valu')

                try:
                    tobj = self.core.model.type(form)
                    # norming a guid constructor dict mutates it in place;
                    # norm a copy so we can still yield the raw value.
                    valu, norminfo = await tobj.norm(s_msgpack.deepcopy(rawvalu, use_list=True), opts=self.normopts)
                except s_exc.BadTypeValu:
                    await asyncio.sleep(0)
                    continue

                # Dedup on the normed valu; the raw scraped valu may be
                # unhashable (e.g. a guid constructor dict).
                if unique:
                    key = (form, valu)
                    if key in matches:
                        await asyncio.sleep(0)
                        continue
                    await matches.add(key)

                yield form, valu, norminfo, item, rawvalu

            # Return early if the scrape interface is disabled
            if not self.core.stormiface_scrape:
                return

            # Scrape interface:
            #
            # The expected scrape interface takes a text and optional form
            # argument.
            #
            # The expected interface implementation returns a list/tuple of
            # (form, valu, info) results. Info is expected to contain the
            # match offset and raw valu.
            #
            # Scrape implementers are responsible for ensuring that their
            # resulting match and offsets are found in the text we sent
            # to them.
            todo = s_common.todo('scrape', text)
            async for results in self.callStormIface('scrape', todo):
                for (form, rawvalu, info) in results:

                    try:
                        tobj = self.core.model.type(form)
                        # norming a guid constructor dict mutates it in place;
                        # norm a copy so we can still yield the raw value.
                        valu, norminfo = await tobj.norm(s_msgpack.deepcopy(rawvalu, use_list=True), opts=self.normopts)
                    except AttributeError:  # pragma: no cover
                        logger.exception(f'Scrape interface yielded unknown form {form}')
                        await asyncio.sleep(0)
                        continue
                    except (s_exc.BadTypeValu):  # pragma: no cover
                        await asyncio.sleep(0)
                        continue

                    # Dedup on the normed valu; the raw scraped valu may be
                    # unhashable (e.g. a guid constructor dict).
                    if unique:
                        key = (form, valu)
                        if key in matches:
                            await asyncio.sleep(0)
                            continue
                        await matches.add(key)

                    yield form, valu, norminfo, info, rawvalu
                    await asyncio.sleep(0)

    async def getRuntPodes(self, prop, cmprvalu=None):
        liftfunc = self.core.getRuntLift(prop.form.name)
        if liftfunc is not None:
            async for pode in liftfunc(self, prop, cmprvalu=cmprvalu):
                yield pode

    async def getDeletedRuntNode(self, nid):
        if (ndef := self.core.getNidNdef(nid)) is None:
            mesg = f'getDeletedRuntNode() got an invalid nid: {nid}'
            raise s_exc.BadArg(mesg=mesg, nid=nid)

        sodes = await self.getStorNodes(nid)
        props = {
            'nid': ('int', s_common.int64un(nid)),
            'form': ('str', ndef[0]),
            'value': ('data', ndef[1]),
            'sodes': ('data', sodes)
        }
        pode = (('syn:deleted', ndef), {'props': props})

        return s_node.RuntNode(self, pode, nid=nid)

    async def _genSrefList(self, nid, smap, filtercmpr=None):
        srefs = []
        filt = True
        hasvalu = False

        for layr in self.layers:
            if (sref := smap.get(layr.iden)) is None:
                sref = layr.genStorNodeRef(nid)
                if filt:
                    if filtercmpr is not None and filtercmpr(sref.sode):
                        return
                    if sref.sode.get('antivalu') is not None:
                        return
            else:
                filt = False

            if not hasvalu:
                if sref.sode.get('valu') is not None:
                    hasvalu = True
                elif sref.sode.get('antivalu') is not None:
                    return

            srefs.append(sref)

        if hasvalu:
            return srefs

    async def _mergeLiftRows(self, genrs, filtercmpr=None, reverse=False):
        lastnid = None
        smap = {}
        async for indx, nid, sref in s_common.merggenr2(genrs, reverse=reverse):
            if not nid == lastnid or sref.layriden in smap:
                if lastnid is not None:
                    srefs = await self._genSrefList(lastnid, smap, filtercmpr)
                    if srefs is not None:
                        yield lastnid, srefs

                    smap.clear()

                lastnid = nid

            smap[sref.layriden] = sref

        if lastnid is not None:
            srefs = await self._genSrefList(lastnid, smap, filtercmpr)
            if srefs is not None:
                yield lastnid, srefs

    # view "lift by" functions yield (nid, srefs) tuples for results.
    async def liftByProp(self, form, prop, reverse=False, indx=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByProp(form, prop, reverse=reverse, indx=indx):
                yield nid, [sref]
            return

        def filt(sode):
            if (antiprops := sode.get('antiprops')) is not None and antiprops.get(prop):
                return True

            if (props := sode.get('props')) is None:
                return False

            return props.get(prop) is not None

        genrs = [layr.liftByProp(form, prop, reverse=reverse, indx=indx) for layr in self.layers]
        async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
            yield item

    async def liftByFormValu(self, form, cmprvals, reverse=False, virt=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByFormValu(form, cmprvals, reverse=reverse, virt=virt):
                yield nid, [sref]
            return

        for cval in cmprvals:
            genrs = [layr.liftByFormValu(form, (cval,), reverse=reverse, virt=virt) for layr in self.layers]
            async for item in self._mergeLiftRows(genrs, reverse=reverse):
                yield item

    async def liftByPropValu(self, form, prop, cmprvals, reverse=False, virt=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByPropValu(form, prop, cmprvals, reverse=reverse, virt=virt):
                yield nid, [sref]
            return

        def filt(sode):
            if (antiprops := sode.get('antiprops')) is not None and antiprops.get(prop):
                return True

            if (props := sode.get('props')) is None:
                return False

            return props.get(prop) is not None

        for cval in cmprvals:
            genrs = [layr.liftByPropValu(form, prop, (cval,), reverse=reverse, virt=virt) for layr in self.layers]
            async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
                yield item

    async def liftByTag(self, tag, form=None, reverse=False, indx=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByTag(tag, form=form, reverse=reverse, indx=indx):
                yield nid, [sref]
            return

        def filt(sode):
            if (antitags := sode.get('antitags')) is not None and antitags.get(tag):
                return True

            if (tags := sode.get('tags')) is None:
                return False

            return tags.get(tag) is not None

        genrs = [layr.liftByTag(tag, form=form, reverse=reverse, indx=indx) for layr in self.layers]
        async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
            yield item

    async def liftByTagValu(self, tag, cmprvals, form=None, reverse=False):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByTagValu(tag, cmprvals, form=form, reverse=reverse):
                yield nid, [sref]
            return

        def filt(sode):
            if (antitags := sode.get('antitags')) is not None and antitags.get(tag):
                return True

            if (tags := sode.get('tags')) is None:
                return False

            return tags.get(tag) is not None

        for cval in cmprvals:
            genrs = [layr.liftByTagValu(tag, (cval,), form=form, reverse=reverse) for layr in self.layers]
            async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
                yield item

    async def liftByTagProp(self, form, tag, prop, reverse=False, indx=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByTagProp(form, tag, prop, reverse=reverse, indx=indx):
                yield nid, [sref]
            return

        def filt(sode):
            if (antitags := sode.get('antitagprops')) is not None:
                if (antiprops := antitags.get(tag)) is not None and antiprops.get(prop):
                    return True

            if (tagprops := sode.get('tagprops')) is None:
                return False

            if (props := tagprops.get(tag)) is None:
                return False

            return props.get(prop) is not None

        genrs = [layr.liftByTagProp(form, tag, prop, reverse=reverse, indx=indx) for layr in self.layers]
        async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
            yield item

    async def liftByTagPropValu(self, form, tag, prop, cmprvals, reverse=False, virt=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByTagPropValu(form, tag, prop, cmprvals, reverse=reverse, virt=virt):
                yield nid, [sref]
            return

        def filt(sode):
            if (antitags := sode.get('antitagprops')) is not None:
                if (antiprops := antitags.get(tag)) is not None and antiprops.get(prop):
                    return True

            if (tagprops := sode.get('tagprops')) is None:
                return False

            if (props := tagprops.get(tag)) is None:
                return False

            return props.get(prop) is not None

        for cval in cmprvals:
            genrs = [layr.liftByTagPropValu(form, tag, prop, (cval,), reverse=reverse, virt=virt) for layr in self.layers]
            async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
                yield item

    async def liftByPropArray(self, form, prop, cmprvals, reverse=False, virt=None):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByPropArray(form, prop, cmprvals, reverse=reverse, virt=virt):
                yield nid, [sref]
            return

        if prop is None:
            filt = None
        else:
            def filt(sode):
                if (antiprops := sode.get('antiprops')) is not None and antiprops.get(prop):
                    return True

                if (props := sode.get('props')) is None:
                    return False

                return props.get(prop) is not None

        for cval in cmprvals:
            genrs = [layr.liftByPropArray(form, prop, (cval,), reverse=reverse, virt=virt) for layr in self.layers]
            async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
                yield item

    async def liftByDataName(self, name):

        if len(self.layers) == 1:
            async for nid, sref, tomb in self.wlyr.liftByDataName(name):
                if not tomb:
                    yield nid, [sref]
            return

        genrs = [layr.liftByDataName(name) for layr in self.layers]

        lastnid = None
        istomb = False
        smap = {}

        async for nid, sref, tomb in s_common.merggenr2(genrs, cmprkey=lambda x: x[0]):
            if not nid == lastnid or sref.layriden in smap:
                if lastnid is not None:
                    if not istomb:
                        srefs = await self._genSrefList(lastnid, smap)
                        if srefs is not None:
                            yield lastnid, srefs

                    # the sodes are per nid, so they must not carry over
                    smap.clear()

                # a layer yields tombstones first, so only the first row of a nid
                # decides whether the nodedata is deleted.
                if not nid == lastnid:
                    istomb = tomb

                lastnid = nid

            smap[sref.layriden] = sref

        if lastnid is not None and not istomb:
            srefs = await self._genSrefList(lastnid, smap)
            if srefs is not None:
                yield lastnid, srefs

    async def nodesByDataName(self, name):
        async for nid, srefs in self.liftByDataName(name):
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def nodesByMeta(self, name, form=None, reverse=False):
        async for nid, srefs in self.liftByMeta(name, form=form, reverse=reverse):
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def liftByMeta(self, name, form=None, reverse=False):
        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByMeta(name, form=form, reverse=reverse):
                yield nid, [sref]
            return

        def filt(sode):
            if (meta := sode.get('meta')) is None:
                return False

            return meta.get(name) is not None

        genrs = [layr.liftByMeta(name, form=form, reverse=reverse) for layr in self.layers]
        async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
            yield item

    async def nodesByMetaValu(self, name, cmpr, valu, form=None, reverse=False):

        mtyp = self.core.model.reqMetaType(name)

        if not (cmprvals := await mtyp.getStorCmprs(cmpr, valu)):
            return

        async for nid, srefs in self.liftByMetaValu(name, cmprvals, form=form, reverse=reverse):
            if (node := await self._joinSodes(nid, srefs)) is not None:
                yield node

    async def liftByMetaValu(self, name, cmprvals, form=None, reverse=False):

        if len(self.layers) == 1:
            async for _, nid, sref in self.wlyr.liftByMetaValu(name, cmprvals, form=form, reverse=reverse):
                yield nid, [sref]
            return

        def filt(sode):
            if (meta := sode.get('meta')) is None:
                return False

            return meta.get(name) is not None

        for cval in cmprvals:
            genrs = [layr.liftByMetaValu(name, (cval,), form=form, reverse=reverse) for layr in self.layers]
            async for item in self._mergeLiftRows(genrs, filtercmpr=filt, reverse=reverse):
                yield item

    async def nodesByProp(self, full, reverse=False, virt=None):

        prop = self.core.model.prop(full)
        if prop is None:
            mesg = f'No property named "{full}".'
            raise s_exc.NoSuchProp(mesg=mesg)

        if prop.isrunt:
            async for node in self.getRuntNodes(prop, virt=virt):
                yield node
            return

        indx = None
        if virt is not None:
            indx = prop.type.getVirtIndx(virt)

        if prop.isform:
            genr = self.liftByProp(prop.name, None, reverse=reverse, indx=indx)
        else:
            genr = self.liftByProp(prop.form.name, prop.name, reverse=reverse, indx=indx)

        async for nid, srefs in genr:
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def nodesByPropValu(self, full, cmpr, valu, reverse=False, norm=True, virt=None):

        prop = self.core.model.prop(full)
        if prop is None:
            mesg = f'No property named "{full}".'
            raise s_exc.NoSuchProp(mesg=mesg)

        if norm or virt is not None:
            cmprvals = await prop.type.getStorCmprs(cmpr, valu, virt=virt)
            # an empty return probably means ?= with invalid value
            if not cmprvals:
                return
        else:
            cmprvals = ((cmpr, valu, prop.type.stortype),)

        if prop.isrunt:
            if virt is not None:
                # storage cmprs are layer specific, so compare the virtual value with the caller's own
                async for node in self.getRuntNodes(prop, cmprvalu=(cmpr, valu), virt=virt):
                    yield node
                return

            for storcmpr, storvalu, _ in cmprvals:
                async for node in self.getRuntNodes(prop, cmprvalu=(storcmpr, storvalu), norm=norm):
                    yield node
            return

        if prop.isform:
            genr = self.liftByFormValu(prop.name, cmprvals, reverse=reverse, virt=virt)
        else:
            genr = self.liftByPropValu(prop.form.name, prop.name, cmprvals, reverse=reverse, virt=virt)

        async for nid, srefs in genr:
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def nodesByTag(self, tag, form=None, reverse=False, virt=None):

        indx = None
        if virt is not None:
            indx = self.core.model.type('ival').getTagVirtIndx(virt)

        async for nid, srefs in self.liftByTag(tag, form=form, reverse=reverse, indx=indx):
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def nodesByTagValu(self, tag, cmpr, valu, form=None, reverse=False, virt=None):

        cmprvals = await self.core.model.type('ival').getStorCmprs(cmpr, valu, virt=virt)
        async for nid, srefs in self.liftByTagValu(tag, cmprvals, form, reverse=reverse):
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def nodesByPropTypeValu(self, name, valu, cmpr='='):

        _type = self.core.model.types.get(name)
        if _type is None:
            raise s_exc.NoSuchType(name=name)

        norm, info = await _type.norm(valu)

        async for node in self.nodesByPropTypeNorm(name, norm, cmpr=cmpr, virts=info.get('virts')):
            yield node

    async def nodesByPropTypeNorm(self, name, norm, cmpr='=', virts=None):
        '''
        Find nodes whose props reference an already-normalized value of the given
        type. Unlike nodesByPropTypeValu, this takes a normalized value directly
        (e.g. a node's stored primary value) and does not re-normalize it.
        '''
        _type = self.core.model.types.get(name)
        if _type is None:
            raise s_exc.NoSuchType(name=name)

        info = {'virts': virts}

        if (form := self.core.model.form(name)) is not None:
            ftyps = form.formtypes[::-1]
            nrefs = [s_stormtypes.NodeRef(((ftyp, norm), info.get('virts'))) for ftyp in ftyps]

            for idx, ftyp in enumerate(ftyps):
                refset = nrefs[idx:]
                for prop in self.core.model.getPropsByType(ftyp):
                    for nref in refset:
                        async for node in self.nodesByPropValu(prop.full, cmpr, nref):
                            yield node

                for prop in self.core.model.getArrayPropsByType(name):
                    for nref in refset:
                        async for node in self.nodesByPropArray(prop.full, cmpr, nref):
                            yield node
        else:
            nref = _type.tostorm(norm, virts=info.get('virts'))

            for prop in self.core.model.getPropsByType(name):
                async for node in self.nodesByPropValu(prop.full, cmpr, nref):
                    yield node

            for prop in self.core.model.getArrayPropsByType(name):
                async for node in self.nodesByPropArray(prop.full, cmpr, nref):
                    yield node

    async def nodesByPropArray(self, full, cmpr, valu, reverse=False, norm=True, virt=None):

        prop = self.core.model.prop(full)
        if prop is None:
            mesg = f'No property named "{full}".'
            raise s_exc.NoSuchProp(mesg=mesg)

        if not isinstance(prop.type, s_types.Array):
            mesg = f'Array syntax is invalid on non array type: {prop.type.name}.'
            raise s_exc.BadCmprType(mesg=mesg)

        if norm or virt is not None:
            cmprvals = await prop.type.arraytype.getStorCmprs(cmpr, valu, virt=virt)
        else:
            cmprvals = ((cmpr, valu, prop.type.arraytype.stortype),)

        if prop.isrunt:
            etype = prop.type.arraytype
            getr = None

            if virt is not None:
                (etype, getr) = etype.getVirtCmprInfo(virt)

            ctor = etype.getCmprCtor(cmpr)
            filt = await ctor(valu)

            async for pode in self.getRuntPodes(prop):
                aval = pode[1]['props'].get(prop.name)

                if aval is None:  # pragma: no cover
                    await asyncio.sleep(0)
                    continue

                for elem in aval:
                    if getr is not None:
                        elem = getr((elem, None, None))

                    if await filt(elem):
                        yield s_node.RuntNode(self, pode)
                        break
            return

        if prop.type.isuniq and not virt:
            genr = self.liftByPropArray(prop.form.name, prop.name, cmprvals, reverse=reverse, virt=virt)

            async for nid, srefs in genr:
                node = await self._joinSodes(nid, srefs)
                if node is not None:
                    yield node
            return

        if not virt:
            for cmprval in cmprvals:
                last = None
                genrs = []
                stortype = cmprval[-1]

                if (poly := stortype & s_layer.STOR_FLAG_POLY):
                    realtype = self.layers[0].stortypes[stortype & s_layer.STOR_MASK_POLY]
                else:
                    realtype = self.layers[0].stortypes[stortype]

                for layr in self.layers:
                    genrs.append(layr.liftByPropArray(prop.form.name, prop.name, (cmprval,), reverse=reverse, virt=virt))

                async for (indx, nid, _), lidx in s_common.merggenr2(genrs, reverse=reverse, withordr=True):
                    if (indx, nid) == last:
                        continue

                    last = (indx, nid)

                    if (node := await self.getNodeByNid(nid)) is None:
                        continue

                    (pvalu, valulayr) = node.getRawWithLayer(prop.name)
                    if lidx != valulayr:
                        continue

                    avals = pvalu[0]

                    if poly:
                        if (aval := realtype.decodeIndx(indx)) is s_common.novalu:
                            for styp, sval in zip(pvalu[2]['_stortypes'], avals):
                                if styp != stortype:
                                    continue

                                if realtype.indx(sval[1])[0] == indx:
                                    aval = sval[1]
                                    break
                            else:
                                continue

                        for item in avals:
                            if item[1] == aval:
                                yield node
                                await asyncio.sleep(0)

                    else:
                        if (aval := realtype.decodeIndx(indx)) is s_common.novalu:
                            for sval in avals:
                                if realtype.indx(sval)[0] == indx:
                                    aval = sval
                                    break
                            else:
                                continue

                        for _ in range(avals.count(aval)):
                            yield node
                            await asyncio.sleep(0)

            return

        for cmprval in cmprvals:
            last = None
            genrs = []
            stortype = cmprval[-1]

            vgetr = None
            if (vinfo := prop.type.arraytype.virts.get(virt)) is not None:
                vgetr = vinfo[1]
                stortype = self.layers[0].polytype
            else:
                realtype = stortype & s_layer.STOR_MASK_POLY
                stortype = self.layers[0].stortypes[realtype]

            for layr in self.layers:
                genrs.append(layr.liftByPropArray(prop.form.name, prop.name, (cmprval,), reverse=reverse, virt=virt))

            async for (indx, nid, _), lidx in s_common.merggenr2(genrs, reverse=reverse, withordr=True):
                if (indx, nid) == last:
                    continue

                last = (indx, nid)

                if (node := await self.getNodeByNid(nid)) is None:
                    continue

                if vgetr is not None:
                    pvalu, valulayr = node.getWithLayer(prop.name)
                    if lidx != valulayr:
                        continue

                    # currently form is the only liftable poly virt and is always decodable
                    if (aval := stortype.decodeIndx(indx)) is s_common.novalu:  # pragma: no cover
                        for vval in pvalu:
                            if stortype.indx(vval)[0] == indx:
                                aval = vval
                                break
                        else:
                            continue

                    vcnt = pvalu.count(aval)

                else:
                    (pvalu, valulayr) = node.getRawWithLayer(prop.name)
                    if lidx != valulayr:
                        continue

                    if (vinfo := pvalu[2].get(virt)) is None:
                        continue

                    if (aval := stortype.decodeIndx(indx)) is s_common.novalu:
                        for (vval, vtyp) in vinfo:
                            if stortype.indx(vval)[0] == indx:
                                aval = vval
                                break
                        else:
                            continue

                    if (vcnt := vinfo.get((aval, realtype))) is None:
                        continue

                for _ in range(vcnt):
                    yield node
                    await asyncio.sleep(0)

    async def nodesByTagProp(self, form, tag, name, reverse=False, virt=None):
        prop = self.core.model.reqTagProp(name)
        indx = None
        if virt is not None:
            indx = prop.type.getVirtIndx(virt)

        async for nid, srefs in self.liftByTagProp(form, tag, name, reverse=reverse, indx=indx):
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def nodesByTagPropValu(self, form, tag, name, cmpr, valu, reverse=False, virt=None):

        prop = self.core.model.reqTagProp(name)

        cmprvals = await prop.type.getStorCmprs(cmpr, valu, virt=virt)
        # an empty return probably means ?= with invalid value
        if not cmprvals:
            return

        async for nid, srefs in self.liftByTagPropValu(form, tag, name, cmprvals, reverse=reverse, virt=virt):
            node = await self._joinSodes(nid, srefs)
            if node is not None:
                yield node

    async def getRuntNodes(self, prop, cmprvalu=None, norm=True, virt=None):

        now = s_common.now()

        filt = None
        getr = None
        ctype = prop.type

        if virt is not None:
            (ctype, getr) = prop.type.getVirtCmprInfo(virt)

        if cmprvalu is not None:

            cmpr, valu = cmprvalu
            if cmpr == 'ndef=':
                cmpr = '='
                valu = valu[1]
                cmprvalu = (cmpr, valu)

            elif virt is None and prop.type.ispoly:
                # a normed poly cmpr value is (valu, (typenames,)) from getStorCmprs
                # while an un-normed one is a poly value of (typename, valu).
                valu = valu[0] if norm else valu[1]
                cmprvalu = (cmpr, valu)

            ctor = ctype.getCmprCtor(cmpr)
            if ctor is None:
                mesg = f'Bad comparison ({cmpr}) for type {ctype.name}.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu, cmpr=cmpr)

            filt = await ctor(valu)

        # lift funcs only use it for form =
        lift = cmprvalu if virt is None else None

        async for pode in self.getRuntPodes(prop, cmprvalu=lift):

            if prop.isform:
                nval = pode[0][1]
            else:
                nval = pode[1]['props'].get(prop.name, s_common.novalu)

            if nval is s_common.novalu:
                await asyncio.sleep(0)
                continue

            if getr is not None:
                nval = getr((nval, None, None))

            if filt is not None and not await filt(nval):
                await asyncio.sleep(0)
                continue

            yield s_node.RuntNode(self, pode)
