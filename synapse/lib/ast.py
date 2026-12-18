import types
import asyncio
import decimal
import fnmatch
import logging
import itertools
import contextlib
import collections

import regex

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.base as s_base
import synapse.lib.coro as s_coro
import synapse.lib.node as s_node
import synapse.lib.cache as s_cache
import synapse.lib.const as s_const
import synapse.lib.scope as s_scope
import synapse.lib.msgpack as s_msgpack
import synapse.lib.spooled as s_spooled
import synapse.lib.stormctrl as s_stormctrl
import synapse.lib.stormtypes as s_stormtypes

from synapse.lib.stormtypes import tobool, toprim, tostr, tonumber, tocmprvalu, undef

SET_ALWAYS = 0
SET_UNSET = 1
SET_NEVER = 2
SET_MIN = 3
SET_MAX = 4

COND_EDIT_SET = {
    'always': SET_ALWAYS,
    'unset': SET_UNSET,
    'never': SET_NEVER,
    'min': SET_MIN,
    'max': SET_MAX,
}

# conditional set opers which combine the new value with the current one rather
# than gating whether the set happens at all
COND_EDIT_COMBINE = (SET_MIN, SET_MAX)

logger = logging.getLogger(__name__)

def parseNumber(x):
    return s_stormtypes.Number(x) if '.' in x else s_stormtypes.intify(x)

def getSelector(model, name):
    '''
    Return the (type, name) selector for an interface, form, or property name which lifts, pivots, or
    walks to nodes. A property selects by its form and an interface property by its interface.
    '''
    name = name.split('::', 1)[0]

    if (prop := model.prop(name)) is not None:
        return ('form', prop.form.name)

    if name in model.ifaces:
        return ('interface', name)

    if name in model.ifaceprops:
        parts = name.split(':')
        for size in range(len(parts) - 1, 0, -1):
            if (iname := ':'.join(parts[:size])) in model.ifaces:
                return ('interface', iname)

    return None

class AstNode:
    '''
    Base class for all nodes in the Storm abstract syntax tree.
    '''
    # set to True if recursive runt-safety checks should *not* recurse
    # into children of this node.
    runtopaque = False

    def __init__(self, astinfo, kids=()):
        self.kids = []
        self.astinfo = astinfo
        self.hasast = {}
        [self.addKid(k) for k in kids]

    def getAstText(self):
        return self.astinfo.text[self.astinfo.soff:self.astinfo.eoff]

    def getPosInfo(self):
        return {
            'hash': s_common.queryhash(self.astinfo.text),
            'lines': (self.astinfo.sline, self.astinfo.eline),
            'columns': (self.astinfo.scol, self.astinfo.ecol),
            'offsets': (self.astinfo.soff, self.astinfo.eoff),
        }

    def addExcInfo(self, exc):
        if 'highlight' not in exc.errinfo:
            exc.set('highlight', self.getPosInfo())
        return exc

    def repr(self):
        return f'{self.__class__.__name__}: {self.kids}'

    def __repr__(self):
        return self.repr()

    def addKid(self, astn):

        indx = len(self.kids)
        self.kids.append(astn)

        astn.parent = self
        astn.pindex = indx

    def sibling(self, offs=1):
        '''
        Return sibling node by relative offset from self.
        '''
        indx = self.pindex + offs

        if indx < 0:
            return None

        if indx >= len(self.parent.kids):
            return None

        return self.parent.kids[indx]

    def iterright(self):
        '''
        Yield "rightward" siblings until None.
        '''
        offs = 1
        while True:

            sibl = self.sibling(offs)
            if sibl is None:
                break

            yield sibl
            offs += 1

    def format(self, depth=0):

        yield (depth, self.repr())

        for kid in self.kids:
            for item in kid.format(depth=depth + 1):
                yield item

    def init(self, core):
        [k.init(core) for k in self.kids]
        self.prepare()

    def validate(self, runt):
        [k.validate(runt) for k in self.kids]

    def prepare(self):
        pass

    def hasAstClass(self, clss):
        if (hasast := self.hasast.get(clss)) is not None:
            return hasast

        retn = self._hasAstClass(clss)
        self.hasast[clss] = retn
        return retn

    def _hasAstClass(self, clss):

        for kid in self.kids:

            if isinstance(kid, clss):
                return True

            if isinstance(kid, (Edit, Function, CmdOper, SetVarOper, SetItemOper, VarListSetOper, Value, N1Walk, LiftOper)):
                continue

            if kid.hasAstClass(clss):
                return True

        return False

    def optimize(self):
        [k.optimize() for k in self.kids]

    def __iter__(self):
        for kid in self.kids:
            yield kid

    def getRuntVars(self, runt):
        for kid in self.kids:
            yield from kid.getRuntVars(runt)

    def isRuntSafe(self, runt):
        return all(k.isRuntSafe(runt) for k in self.kids)

    def isRuntSafeAtom(self, runt):
        return True

    def reqRuntSafe(self, runt, mesg):

        todo = collections.deque([self])

        # depth first search for an non-runtsafe atom.
        while todo:

            nkid = todo.popleft()
            if not nkid.isRuntSafeAtom(runt):
                raise nkid.addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

            if nkid.runtopaque:
                continue

            todo.extend(nkid.kids)

    def reqNotReadOnly(self, runt, mesg=None):
        if runt.readonly:
            if mesg is None:
                mesg = 'Storm runtime is in readonly mode, cannot create or edit nodes and other graph data.'
            raise self.addExcInfo(s_exc.IsReadOnly(mesg=mesg))

    def hasVarName(self, name):
        return any(k.hasVarName(name) for k in self.kids)

class LookList(AstNode): pass

class Query(AstNode):

    def __init__(self, astinfo, kids=()):

        AstNode.__init__(self, astinfo, kids=kids)

        # for options parsed from the query itself
        self.opts = {}
        self.text = self.getAstText()

    async def run(self, runt, genr):

        with s_scope.enter({'runt': runt}):
            async with contextlib.AsyncExitStack() as stack:
                for oper in self.kids:
                    genr = await stack.enter_async_context(contextlib.aclosing(oper.run(runt, genr)))

                async for node, path in genr:
                    yield node, path

    async def iterNodePaths(self, runt, genr=None):

        self.optimize()
        self.validate(runt)

        # turtles all the way down...
        if genr is None:
            genr = runt.getInput()

        count = 0
        limit = runt.getOpt('limit')

        async with contextlib.aclosing(self.run(runt, genr)) as agen:
            async for node, path in agen:

                yield node, path

                if limit is not None:
                    count += 1
                    if count >= limit:
                        break

class Lookup(Query):
    '''
    When storm input mode is "lookup"
    '''

    async def run(self, runt, genr):

        view = runt.view

        async def lookgenr():

            async for item in genr:
                yield item

            tokns = [await kid.compute(runt, None) for kid in self.kids[0]]
            if not tokns:
                return

            # build joined text and record each original token's char span within it
            tokn_spans = []
            pos = 0
            for tokn in tokns:
                tokn_spans.append((tokn, pos, pos + len(tokn)))
                pos += len(tokn) + 1
            text = ' '.join(tokns)

            rawscrapes = []
            async for form, valu, _, info, _ in view.scrapeIface(text):
                rawscrapes.append((form, valu, info))

            # filter to non-overlapping matches, preferring longer (more specific) matches
            rawscrapes.sort(key=lambda x: (x[2].get('offset', 0), -len(x[2].get('match', ''))))
            scrapes = []
            covered = -1
            for item in rawscrapes:
                offset = item[2].get('offset', 0)
                match = item[2].get('match', '')
                if offset >= covered:
                    scrapes.append(item)
                    covered = offset + len(match)

            for form, valu, info in scrapes:
                node = await view.getNodeByNdef((form, valu))
                if node is None:
                    await runt.bus.fire('look:miss', ndef=(form, valu))
                    continue

                yield node, runt.initPath(node)

            # collect covered character ranges from accepted scrapes
            covered = set()
            for _, _, info in scrapes:
                match = info.get('match')
                offset = info.get('offset')
                if match is None or offset is None:
                    continue
                covered.update(range(offset, offset + len(match)))

            # remainder: original tokens with no character in a covered scrape range
            remtokns = [tokn for tokn, start, end in tokn_spans
                        if not covered.intersection(range(start, end))]

            if not remtokns:
                return

            hints = runt.model.getLookupHints()

            # the remainder tokens are resolved by the data model lookup hints and
            # then by the search interface. Nodes from those two steps are
            # deduplicated against each other.
            async with await s_spooled.Set.anit(dirn=view.core.dirn, cell=view.core) as nidset:

                for tokn in remtokns:
                    for prop_name, cmpr in hints:
                        try:
                            async for node in view.nodesByPropValu(prop_name, cmpr, tokn):
                                if node.nid in nidset:
                                    await asyncio.sleep(0)
                                    continue

                                await nidset.add(node.nid)
                                yield node, runt.initPath(node)

                        except (s_exc.BadTypeValu, s_exc.BadCmprValu, s_exc.NoSuchCmpr):
                            continue

                todo = s_common.todo('search', remtokns)
                async for _, nid in view.mergeStormIface('search', todo):

                    nid = s_common.int64en(nid)
                    if nid in nidset:
                        await asyncio.sleep(0)
                        continue

                    await nidset.add(nid)

                    node = await view.getNodeByNid(nid)
                    if node is None:
                        continue

                    yield node, runt.initPath(node)

        realgenr = lookgenr()
        if len(self.kids) > 1:
            realgenr = self.kids[1].run(runt, realgenr)

        with s_scope.enter({'runt': runt}):
            async for node, path in realgenr:
                yield node, path

class SubGraph:
    '''
    An Oper like object which generates a subgraph.

    Notes:

        The rules format for the subgraph is shaped like the following::

                rules = {

                    'degrees': 1,

                    'edges': True,
                    'edgelimit': 3000,
                    'filterinput': True,
                    'yieldfiltered': False,

                    'filters': [
                        '-(#foo or #bar)',
                        '-(foo:bar or baz:faz)',
                    ],

                    'pivots': [
                        '-> * | limit 100',
                        '<- * | limit 100',
                    ]

                    'forms': {

                        'inet:fqdn':{
                            'filters': [],
                            'pivots': [],
                        }

                        '*': {
                            'filters': [],
                            'pivots': [],
                        },
                    },
                }

        Nodes which were original seeds have path.meta('graph:seed').

        All nodes have path.meta('edges') which is a list of (nid, info) tuples.

    '''

    def __init__(self, rules):

        self.omits = {}
        self.rules = rules

        self.graphnodes = set([s_common.uhex(b) for b in rules.get('graphnodes', ())])
        self.maxsize = min(rules.get('maxsize', 100000), 100000)

        self.rules.setdefault('forms', {})
        self.rules.setdefault('pivots', ())
        self.rules.setdefault('filters', ())
        self.rules.setdefault('existing', ())

        self.rules.setdefault('refs', True)
        self.rules.setdefault('edges', True)
        self.rules.setdefault('degrees', 1)
        self.rules.setdefault('maxsize', 100000)
        self.rules.setdefault('edgelimit', 3000)

        self.rules.setdefault('filterinput', True)
        self.rules.setdefault('yieldfiltered', False)

    async def omit(self, runt, node):

        answ = self.omits.get(node.nid)
        if answ is not None:
            return answ

        for filt in self.rules.get('filters'):
            if await node.filter(runt, filt):
                self.omits[node.nid] = True
                return True

        for ftyp in node.form.formtypes:
            if (rules := self.rules['forms'].get(ftyp)) is not None:
                break
        else:
            rules = self.rules['forms'].get('*')

        if rules is None:
            self.omits[node.nid] = False
            return False

        for filt in rules.get('filters', ()):
            if await node.filter(runt, filt):
                self.omits[node.nid] = True
                return True

        self.omits[node.nid] = False
        return False

    async def pivots(self, runt, node, path, existing):

        if self.rules.get('refs'):

            for formname, (cmpr, func) in node.form.type.pivs.items():
                valu = node.ndef[1]
                if func is not None:
                    valu = await func(valu)

                link = {'type': 'type'}
                for fname in runt.model.getChildForms(formname):
                    async for pivonode in node.view.nodesByPropValu(fname, cmpr, valu, norm=False):
                        yield pivonode, path.fork(pivonode, link), link

            for propname, ndef in node.getNodeRefs():
                pivonode = await node.view.getNodeByNdef(ndef)
                if pivonode is None:  # pragma: no cover
                    await asyncio.sleep(0)
                    continue

                link = {'type': 'prop', 'prop': propname}
                yield (pivonode, path.fork(pivonode, link), link)

            for nid in existing:
                othr = await node.view.getNodeByNid(s_common.int64en(nid))
                if othr is None:
                    await asyncio.sleep(0)
                    continue

                for propname, ndef in othr.getNodeRefs():
                    if ndef == node.ndef:
                        yield (othr, path, {'type': 'prop', 'prop': propname, 'reverse': True})

        for pivq in self.rules.get('pivots'):
            indx = 0
            async for n, p in node.storm(runt, pivq):
                yield n, p, {'type': 'rules', 'scope': 'global', 'index': indx}
                indx += 1

        for scope in node.form.formtypes:
            if (rules := self.rules['forms'].get(scope)) is not None:
                break
        else:
            scope = '*'
            rules = self.rules['forms'].get(scope)

        if rules is None:
            return

        for pivq in rules.get('pivots', ()):
            indx = 0
            async for n, p in node.storm(runt, pivq):
                yield (n, p, {'type': 'rules', 'scope': scope, 'index': indx})
                indx += 1

    async def _edgefallback(self, runt, results, node):
        async for nid1 in results:
            await asyncio.sleep(0)
            intnid1 = s_common.int64un(nid1)

            async for verb in node.iterEdgeVerbs(nid1):
                await asyncio.sleep(0)
                yield (intnid1, {'type': 'edge', 'verb': verb})

            # for existing nodes, we need to add n2 -> n1 edges in reverse. the edges
            # belong to nid1, so they stop at the layer which deleted nid1.
            stop = runt.view.getStopLayr(nid1)

            async for verb in runt.view.iterEdgeVerbs(nid1, node.nid, stop=stop):
                await asyncio.sleep(0)
                yield (intnid1, {'type': 'edge', 'verb': verb, 'reverse': True})

    async def run(self, runt, genr):

        # NOTE: this function must agressively yield the ioloop

        edgelimit = self.rules.get('edgelimit')
        doedges = self.rules.get('edges')
        degrees = self.rules.get('degrees')
        maxsize = self.rules.get('maxsize')
        existing = self.rules.get('existing')
        filterinput = self.rules.get('filterinput')
        yieldfiltered = self.rules.get('yieldfiltered')

        self.user = runt.user

        todo = collections.deque()

        async with contextlib.AsyncExitStack() as stack:
            core = runt.view.core

            done = await stack.enter_async_context(await s_spooled.Set.anit(dirn=core.dirn, cell=core))
            intodo = await stack.enter_async_context(await s_spooled.Set.anit(dirn=core.dirn, cell=core))
            results = await stack.enter_async_context(await s_spooled.Set.anit(dirn=core.dirn, cell=core))
            revpivs = await stack.enter_async_context(await s_spooled.Dict.anit(dirn=core.dirn, cell=core))

            revedge = await stack.enter_async_context(await s_spooled.Dict.anit(dirn=core.dirn, cell=core))
            n1delayed = await stack.enter_async_context(await s_spooled.Set.anit(dirn=core.dirn, cell=core))

            # load the existing graph as already done
            for nid in existing:
                nid = s_common.int64en(nid)
                await results.add(nid)

                if doedges:
                    if runt.view.getEdgeCount(nid) > edgelimit:
                        # We've hit a potential death star and need to deal with it specially
                        await n1delayed.add(nid)
                        continue

                    stop = runt.view.getStopLayr(nid)

                    async for verb, n2nid in runt.view.iterNodeEdgesN1(nid, stop=stop):
                        await asyncio.sleep(0)

                        if n2nid in results:
                            continue

                        if (re := revedge.get(n2nid)) is None:
                            re = {nid: [verb]}
                        elif nid not in re:
                            re[nid] = [verb]
                        else:
                            re[nid].append(verb)

                        await revedge.set(n2nid, re)

            async def todogenr():

                async for node, path in genr:
                    path.meta('graph:seed', True)
                    yield node, path, 0

                while todo:
                    yield todo.popleft()

            count = 0
            async for node, path, dist in todogenr():

                await asyncio.sleep(0)

                nid = node.nid
                if nid in done:
                    continue

                count += 1

                if count > maxsize:
                    await runt.warn(f'Graph projection hit max size {maxsize}. Truncating results.')
                    break

                await done.add(nid)
                intodo.discard(nid)

                omitted = False
                if dist > 0 or filterinput:
                    omitted = await self.omit(runt, node)

                    if omitted and not yieldfiltered:
                        continue

                # we must traverse the pivots for the node *regardless* of degrees
                # due to needing to tie any leaf nodes to nodes that were already yielded

                intnid = s_common.int64un(node.nid)
                edges = list(revpivs.get(nid, defv=()))
                async for pivn, pivp, pinfo in self.pivots(runt, node, path, existing):

                    await asyncio.sleep(0)

                    if results.has(pivn.nid):
                        edges.append((s_common.int64un(pivn.nid), pinfo))
                    else:
                        pinfo['reverse'] = True
                        pivedges = revpivs.get(pivn.nid, defv=())
                        await revpivs.set(pivn.nid, pivedges + ((intnid, pinfo),))

                    # we dont pivot from omitted nodes
                    if omitted:
                        continue

                    # no need to pivot to nodes we already did
                    if pivn.nid in done:
                        continue

                    # no need to queue up todos that are already in todo
                    if pivn.nid in intodo:
                        continue

                    # no need to pivot to existing nodes
                    if s_common.int64un(pivn.nid) in existing:
                        continue

                    # do we have room to go another degree out?
                    if degrees is None or dist < degrees:
                        todo.append((pivn, pivp, dist + 1))
                        await intodo.add(pivn.nid)

                if doedges:
                    await results.add(nid)

                    if runt.view.getEdgeCount(nid) > edgelimit:
                        # The current node in the pipeline has too many edges from it, so it's
                        # less prohibitive to just check against the graph
                        await n1delayed.add(nid)
                        async for e in self._edgefallback(runt, results, node):
                            edges.append(e)

                    else:
                        # Try to lift and cache the potential edges for a node so that if we end up
                        # seeing n2 later, we won't have to go back and check for it
                        async for verb, n2nid in runt.view.iterNodeEdgesN1(nid, stop=node.lastlayr()):
                            await asyncio.sleep(0)

                            if (re := revedge.get(n2nid)) is None:
                                re = {nid: [verb]}
                            elif nid not in re:
                                re[nid] = [verb]
                            else:
                                re[nid].append(verb)

                            await revedge.set(n2nid, re)

                            if n2nid in results:
                                edges.append((s_common.int64un(n2nid), {'type': 'edge', 'verb': verb}))

                        if revedge.has(nid):
                            for n2nid, verbs in revedge.get(nid).items():
                                n2intnid = s_common.int64un(n2nid)

                                for verb in verbs:
                                    await asyncio.sleep(0)
                                    edges.append((n2intnid, {'type': 'edge', 'verb': verb, 'reverse': True}))

                        async for n1nid in n1delayed:
                            n1intnid = s_common.int64un(n1nid)

                            # the edges belong to n1nid, so they stop at the layer
                            # which deleted n1nid.
                            stop = runt.view.getStopLayr(n1nid)

                            async for verb in runt.view.iterEdgeVerbs(n1nid, nid, stop=stop):
                                await asyncio.sleep(0)
                                edges.append((n1intnid, {'type': 'edge', 'verb': verb, 'reverse': True}))

                path.metadata['edges'] = edges
                yield node, path

class Oper(AstNode):

    async def yieldFromValu(self, runt, valu, vkid):

        viewiden = runt.view.iden

        # there is nothing in None... ;)
        if valu is None:
            return

        # a little DWIM on what we get back...
        # ( most common case will be stormtypes libs agenr -> nid )
        # nid -> node
        if isinstance(valu, int):
            if (node := await runt.view.getNodeByNid(s_common.int64en(valu))) is not None:
                yield node

            return

        if isinstance(valu, types.AsyncGeneratorType):
            try:
                async for item in valu:
                    async for node in self.yieldFromValu(runt, item, vkid):
                        yield node
            finally:
                await valu.aclose()
            return

        if isinstance(valu, types.GeneratorType):
            try:
                for item in valu:
                    async for node in self.yieldFromValu(runt, item, vkid):
                        yield node
            finally:
                valu.close()
            return

        if isinstance(valu, (list, tuple, set)):
            for item in valu:
                async for node in self.yieldFromValu(runt, item, vkid):
                    yield node
            return

        if isinstance(valu, s_stormtypes.NodeRef):
            if (node := await runt.view.getNodeByNdef(valu.valu)) is not None:
                yield node
            return

        if isinstance(valu, s_stormtypes.Node):
            valu = valu.valu
            if valu.view.iden != viewiden:
                mesg = f'Node is not from the current view. Node {valu.ndef} is from {valu.view.iden} expected {viewiden}'
                raise vkid.addExcInfo(s_exc.BadLiftValu(mesg=mesg))
            yield valu
            return

        if isinstance(valu, s_node.Node):
            if valu.view.iden != viewiden:
                mesg = f'Node is not from the current view. Node {valu.ndef} is from {valu.view.iden} expected {viewiden}'
                raise vkid.addExcInfo(s_exc.BadLiftValu(mesg=mesg))
            yield valu
            return

        if isinstance(valu, (s_stormtypes.List, s_stormtypes.Set)):
            for item in valu.valu:
                async for node in self.yieldFromValu(runt, item, vkid):
                    yield node
            return

        if isinstance(valu, s_stormtypes.Prim):
            async with contextlib.aclosing(valu.nodes()) as genr:
                async for node in genr:
                    if node.view.iden != viewiden:
                        mesg = f'Node is not from the current view. Node {node.ndef} is from {node.view.iden} expected {viewiden}'
                        raise vkid.addExcInfo(s_exc.BadLiftValu(mesg=mesg))
                    yield node
            return

        if isinstance(valu, str):
            try:
                valu = int(valu, 0)
            except ValueError as e:
                mesg = f'Failed to make an integer from {s_common.trimText(valu)}.'
                raise vkid.addExcInfo(s_exc.BadLiftValu(mesg=mesg))

            if (node := await runt.view.getNodeByNid(s_common.int64en(valu))) is not None:
                yield node

class SubQuery(Oper):

    def __init__(self, astinfo, kids=()):
        Oper.__init__(self, astinfo, kids)
        self.hasyield = False
        self.hasretn = self.hasAstClass(Return)

        self.text = ''
        if len(kids):
            self.text = kids[0].getAstText()

    def isRuntSafe(self, runt):
        return True

    async def run(self, runt, genr):

        subq = self.kids[0]

        async for item in genr:

            subp = None

            async for subp in subq.run(runt, s_common.agen(item)):
                if self.hasyield:
                    yield subp

            # dup any path variables from the last yielded
            if subp is not None:
                item[1].vars.update(subp[1].vars)

            yield item

    async def inline(self, runt, genr):
        '''
        Operate subquery as if it were inlined
        '''
        async for item in self.kids[0].run(runt, genr):
            yield item

    async def _compute(self, runt, path, limit):

        retn = []

        async with runt.getSubRuntime(self.kids[0]) as runt:
            async for valunode, valupath in runt.execute():

                retn.append(valunode)

                if len(retn) > limit:
                    query = self.kids[0].text
                    mesg = f'Subquery used as a value yielded too many (>{limit}) nodes. {s_common.trimText(query)}'
                    raise self.addExcInfo(s_exc.BadTypeValu(mesg=mesg, text=query))

        return retn

    async def compute(self, runt, path):
        '''
        Use subquery as a value.  It is error if the subquery used in this way doesn't yield exactly one node or has a
        return statement.

        Its value is the primary property of the node yielded, or the returned value.
        '''
        try:
            retn = await self._compute(runt, path, 1)

        except s_stormctrl.StormReturn as e:
            # a subquery assignment with a return; just use the returned value
            return e.item

        if retn == []:
            return None

        return retn[0]

    async def compute_array(self, runt, path):
        '''
        Use subquery as an array.
        '''
        try:
            return await self._compute(runt, path, 128)
        except s_stormctrl.StormReturn as e:
            # a subquery assignment with a return; just use the returned value
            return e.item


class InitBlock(AstNode):
    '''
    An AST node that runs only once before yielding nodes.

    Example:

        Using a init block::

            init {
                // stuff here runs *once* before the first node yield (even if there are no nodes)
            }

    '''

    async def run(self, runt, genr):

        subq = self.kids[0]

        once = False
        async for item in genr:

            if not once:
                async for innr in subq.run(runt, s_common.agen()):
                    yield innr

                # update the first node's path vars to catch any runt var updates
                # made during init so we're consistent with how subsequent nodes
                # will pull those values off the runt when constructing their path.
                item[1].vars |= runt.vars
                once = True

            yield item

        if not once:
            async for innr in subq.run(runt, s_common.agen()):
                yield innr

class ExecBlock(AstNode):
    '''
    An AST node that runs only once before yielding nodes, like an init block,
    but drops any nodes yielded by its subquery.

    Example:

        Using an exec block::

            exec {
                // stuff here runs *once* and any nodes it yields are discarded
                [ inet:fqdn=vertex.link ]
                $lib.print(done)
            }

    '''

    def getRuntVars(self, runt):

        # classify the subquery vars separately so per-node vars stay per-node within it
        names = []
        outer = runt.runtvars
        inner = runt.runtvars = dict(outer)
        try:
            for name, isrunt in self.kids[0].getRuntVars(runt):
                names.append(name)
                if not inner.get(name):
                    inner[name] = isrunt

        finally:
            runt.runtvars = outer

        runt.execvars[self] = {name: inner[name] for name in names}

        # the block runs once, so the rest of the query sees its final values
        for name in names:
            yield name, True

    async def _drain(self, runt):

        # layer the block's own classifications over the current outer ones
        outer = runt.runtvars
        runt.runtvars = outer | runt.execvars[self]
        try:
            async for _ in self.kids[0].run(runt, s_common.agen()):
                pass

        finally:
            runt.runtvars = outer

    async def run(self, runt, genr):

        once = False
        async for item in genr:

            if not once:
                await self._drain(runt)

                # match InitBlock so the first node sees any runt var updates
                item[1].vars |= runt.vars
                once = True

            yield item

        if not once:
            await self._drain(runt)

class EmptyBlock(AstNode):
    '''
    An AST node that only runs if there are not inbound nodes in the pipeline. It is
    capable of yielding nodes into the pipeline.

    Example:

        Using an empty block::

            empty {
                // the pipeline is empty so this block will execute
            }

            [foo:bar=*]
            empty {
                // there is a node in the pipeline so this block will not run
            }
    '''
    async def run(self, runt, genr):

        subq = self.kids[0]

        empty = True
        async for item in genr:
            empty = False
            yield item

        if empty:
            async for subn in subq.run(runt, s_common.agen()):
                yield subn

class FiniBlock(AstNode):
    '''
    An AST node that runs only once after all nodes have been consumed.

    Example:

        Using a fini block::

            fini {
               // stuff here runs *once* after the last node yield (even if there are no nodes)
            }

    Notes:
        A fini block must be runtsafe.

    '''

    async def run(self, runt, genr):

        subq = self.kids[0]

        async for item in genr:
            yield item

        async for innr in subq.run(runt, s_common.agen()):
            yield innr

class TryCatch(AstNode):

    async def run(self, runt, genr):

        count = 0
        async for item in genr:
            count += 1
            try:
                agen = s_common.agen(item)
                async for subi in self.kids[0].run(runt, agen):
                    yield subi

            except s_exc.SynErr as e:
                block = await self.getCatchBlock(e.errname, runt, path=item[1])
                if block is None:
                    raise

                await item[1].setVar(block.errvar(), await self.getErrValu(e))

                agen = s_common.agen(item)
                async for subi in block.run(runt, agen):
                    yield subi

        if count == 0:
            try:
                async for item in self.kids[0].run(runt, genr):
                    yield item

            except s_exc.SynErr as e:
                block = await self.getCatchBlock(e.errname, runt)
                if block is None:
                    raise

                await runt.setVar(block.errvar(), await self.getErrValu(e))
                async for item in block.run(runt, s_common.agen()):
                    yield item

    async def getErrValu(self, e):
        mesg = e.errinfo.pop('mesg', 'No message given.')
        info = await s_stormtypes.toprim(e.errinfo)
        return {'name': e.errname, 'mesg': mesg, 'info': info}

    async def getCatchBlock(self, name, runt, path=None):
        for catchblock in self.kids[1:]:
            if await catchblock.catches(name, runt, path=path):
                return catchblock

class CatchBlock(AstNode):

    def _hasAstClass(self, clss):
        return self.kids[1].hasAstClass(clss)

    async def run(self, runt, genr):
        async for item in self.kids[2].run(runt, genr):
            yield item

    def getRuntVars(self, runt):
        yield (self.errvar(), True)
        yield from self.kids[2].getRuntVars(runt)

    def errvar(self):
        return self.kids[1].value()

    async def catches(self, name, runt, path=None):

        catchvalu = await self.kids[0].compute(runt, path)
        catchvalu = await s_stormtypes.toprim(catchvalu)

        if isinstance(catchvalu, str):
            if catchvalu == '*':
                return True
            return catchvalu == name

        if isinstance(catchvalu, (list, tuple)):
            for catchname in catchvalu:
                if catchname == name:
                    return True
            return False

        etyp = catchvalu.__class__.__name__
        mesg = f'catch block must be a str or list object. {etyp} not allowed.'
        raise self.kids[0].addExcInfo(s_exc.StormRuntimeError(mesg=mesg, type=etyp))

class ForLoop(Oper):

    def _hasAstClass(self, clss):
        return self.kids[2].hasAstClass(clss)

    def getRuntVars(self, runt):

        runtsafe = self.kids[1].isRuntSafe(runt)

        if isinstance(self.kids[0], VarList):
            for name in self.kids[0].value():
                yield name, runtsafe

        else:
            yield self.kids[0].value(), runtsafe

        yield from self.kids[2].getRuntVars(runt)

    async def run(self, runt, genr):

        subq = self.kids[2]
        name = self.kids[0].value()
        node = None

        async for node, path in genr:

            valu = await self.kids[1].compute(runt, path)

            if isinstance(valu, s_stormtypes.Prim):
                # returns an async genr instance...
                valu = valu.iter()

            if isinstance(valu, dict):
                valu = list(valu.items())

            if valu is None:
                valu = ()

            with s_scope.enter({'runt': runt}):
                async with contextlib.aclosing(s_coro.agen(valu)) as agen:

                    try:
                        agen, _ = await pullone(agen)
                    except TypeError:
                        styp = await s_stormtypes.totype(valu, basetypes=True)
                        mesg = f"'{styp}' object is not iterable: {s_common.trimText(repr(valu))}"
                        raise self.kids[1].addExcInfo(s_exc.StormRuntimeError(mesg=mesg, type=styp)) from None

                    async for item in agen:

                        if isinstance(name, (list, tuple)):

                            try:
                                numitems = len(item)
                            except TypeError:
                                mesg = f'Number of items to unpack does not match the number of variables: {s_common.trimText(repr(item))}'
                                exc = s_exc.StormVarListError(mesg=mesg, names=name)
                                raise self.kids[1].addExcInfo(exc)

                            if len(name) != numitems:
                                mesg = f'Number of items to unpack does not match the number of variables: {s_common.trimText(repr(item))}'
                                exc = s_exc.StormVarListError(mesg=mesg, names=name, numitems=numitems)
                                raise self.kids[1].addExcInfo(exc)

                            if isinstance(item, s_stormtypes.Prim):
                                item = await item.value()

                            for x, y in itertools.zip_longest(name, item):
                                await path.setVar(x, y)
                                await runt.setVar(x, y)

                        else:
                            # set both so inner subqueries have it in their runtime
                            await path.setVar(name, item)
                            await runt.setVar(name, item)

                        try:

                            # since it's possible to "multiply" the (node, path)
                            # we must make a clone of the path to prevent yield-then-use.
                            newg = s_common.agen((node, path.clone()))
                            async for item in subq.inline(runt, newg):
                                yield item

                        except s_stormctrl.StormBreak as e:
                            if (eitem := e.get('item')) is not None:
                                yield eitem
                            break

                        except s_stormctrl.StormContinue as e:
                            if (eitem := e.get('item')) is not None:
                                yield eitem
                            continue

                        finally:
                            # for loops must yield per item they iterate over
                            await asyncio.sleep(0)

        # no nodes and a runt safe value should execute once
        if node is None and self.kids[1].isRuntSafe(runt):

            valu = await self.kids[1].compute(runt, None)

            if isinstance(valu, s_stormtypes.Prim):
                # returns an async genr instance...
                valu = valu.iter()

            if isinstance(valu, dict):
                valu = list(valu.items())

            if valu is None:
                valu = ()

            with s_scope.enter({'runt': runt}):
                async with contextlib.aclosing(s_coro.agen(valu)) as agen:
                    try:
                        agen, _ = await pullone(agen)
                    except TypeError:
                        styp = await s_stormtypes.totype(valu, basetypes=True)
                        mesg = f"'{styp}' object is not iterable: {s_common.trimText(repr(valu))}"
                        raise self.kids[1].addExcInfo(s_exc.StormRuntimeError(mesg=mesg, type=styp)) from None

                    async for item in agen:

                        if isinstance(name, (list, tuple)):

                            try:
                                numitems = len(item)
                            except TypeError:
                                mesg = f'Number of items to unpack does not match the number of variables: {s_common.trimText(repr(item))}'
                                exc = s_exc.StormVarListError(mesg=mesg, names=name)
                                raise self.kids[1].addExcInfo(exc)

                            if len(name) != numitems:
                                mesg = f'Number of items to unpack does not match the number of variables: {s_common.trimText(repr(item))}'
                                exc = s_exc.StormVarListError(mesg=mesg, names=name, numitems=numitems)
                                raise self.kids[1].addExcInfo(exc)

                            if isinstance(item, s_stormtypes.Prim):
                                item = await item.value()

                            for x, y in itertools.zip_longest(name, item):
                                await runt.setVar(x, y)

                        else:
                            await runt.setVar(name, item)

                        try:
                            async for jtem in subq.inline(runt, s_common.agen()):
                                yield jtem

                        except s_stormctrl.StormBreak as e:
                            if (eitem := e.get('item')) is not None:
                                yield eitem
                            break

                        except s_stormctrl.StormContinue as e:
                            if (eitem := e.get('item')) is not None:
                                yield eitem
                            continue

                        finally:
                            # for loops must yield per item they iterate over
                            await asyncio.sleep(0)

class WhileLoop(Oper):

    def _hasAstClass(self, clss):
        return self.kids[1].hasAstClass(clss)

    async def run(self, runt, genr):
        subq = self.kids[1]
        node = None

        async for node, path in genr:

            while await tobool(await self.kids[0].compute(runt, path)):
                try:

                    newg = s_common.agen((node, path))
                    async for item in subq.inline(runt, newg):
                        yield item
                        await asyncio.sleep(0)

                except s_stormctrl.StormBreak as e:
                    if (eitem := e.get('item')) is not None:
                        yield eitem
                    break

                except s_stormctrl.StormContinue as e:
                    if (eitem := e.get('item')) is not None:
                        yield eitem
                    continue

                finally:
                    # while loops must yield each time they loop
                    await asyncio.sleep(0)

        # no nodes and a runt safe value should execute once
        if node is None and self.kids[0].isRuntSafe(runt):

            while await tobool(await self.kids[0].compute(runt, None)):

                try:
                    async for jtem in subq.inline(runt, s_common.agen()):
                        yield jtem
                        await asyncio.sleep(0)

                except s_stormctrl.StormBreak as e:
                    if (eitem := e.get('item')) is not None:
                        yield eitem
                    break

                except s_stormctrl.StormContinue as e:
                    if (eitem := e.get('item')) is not None:
                        yield eitem
                    continue

                finally:
                    # while loops must yield each time they loop
                    await asyncio.sleep(0)

async def pullone(genr):
    empty = False
    try:
        gotone = await genr.__anext__()
    except StopAsyncIteration:
        empty = True

    async def pullgenr():
        if empty:
            return

        yield gotone
        async for item in genr:
            yield item

    return pullgenr(), empty

class CmdOper(Oper):

    async def run(self, runt, genr):

        name = self.kids[0].value()

        ctor = runt.view.core.getStormCmd(name)
        if ctor is None:
            mesg = f'Storm command ({name}) not found.'
            exc = s_exc.NoSuchName(name=name, mesg=mesg)
            raise self.kids[0].addExcInfo(exc)

        runtsafe = self.kids[1].isRuntSafe(runt)

        scmd = ctor(runt, runtsafe)

        if runt.readonly and not scmd.isReadOnly():
            mesg = f'Command ({name}) is not marked safe for readonly use.'
            raise self.addExcInfo(s_exc.IsReadOnly(mesg=mesg))

        async def genx():

            async for node, path in genr:
                argv = await self.kids[1].compute(runt, path)
                if not await scmd.setArgv(argv):
                    raise s_stormctrl.StormExit()

                yield node, path

        # must pull through the genr to get opts set
        # ( many commands expect self.opts is set at run() )
        genr, empty = await pullone(genx())

        try:
            if runtsafe:
                argv = await self.kids[1].compute(runt, None)
                if not await scmd.setArgv(argv):
                    raise s_stormctrl.StormExit()

            if runtsafe or not empty:
                async with contextlib.aclosing(scmd.execStormCmd(runt, genr)) as agen:
                    async for item in agen:
                        yield item

        finally:
            await genr.aclose()

class SetVarOper(Oper):

    async def run(self, runt, genr):

        name = self.kids[0].value()

        vkid = self.kids[1]

        count = 0

        async for node, path in genr:
            count += 1

            valu = await vkid.compute(runt, path)
            await runt.setVar(name, valu)
            await path.setVar(name, valu)

            yield node, path

        if count == 0 and vkid.isRuntSafe(runt):
            valu = await vkid.compute(runt, None)
            await runt.setVar(name, valu)

    def getRuntVars(self, runt):

        name = self.kids[0].value()
        if runt.runtvars.get(name) is None and self.kids[1].hasVarName(name):
            exc = s_exc.NoSuchVar(mesg=f'Missing variable: {name}', name=name)
            raise self.kids[0].addExcInfo(exc)

        yield name, self.kids[1].isRuntSafe(runt)
        for k in self.kids:
            yield from k.getRuntVars(runt)

class SetItemOper(Oper):
    '''
    $foo.bar = baz
    $foo."bar baz" = faz
    $foo.$bar = baz
    '''
    # set by the parser on a member of $self within a class method
    selfkind = None
    methnode = None
    islit = False

    async def run(self, runt, genr):

        count = 0
        async for node, path in genr:

            count += 1

            if self.selfkind is not None:
                await self._setSelfItem(runt, path)
                yield node, path
                continue

            item = s_stormtypes.fromprim(await self.kids[0].compute(runt, path), basetypes=False)

            if runt.readonly and not getattr(item.setitem, '_storm_readonly', False):
                self.kids[0].reqNotReadOnly(runt)

            name = await self.kids[1].compute(runt, path)
            valu = await self.kids[2].compute(runt, path)

            with s_scope.enter({'runt': runt}):
                try:
                    await item.setitem(name, valu)
                except s_exc.SynErr as e:
                    raise self.kids[0].addExcInfo(e)

            yield node, path

        if count == 0 and self.isRuntSafe(runt):

            if self.selfkind is not None:
                await self._setSelfItem(runt, None)
                return

            item = s_stormtypes.fromprim(await self.kids[0].compute(runt, None), basetypes=False)

            name = await self.kids[1].compute(runt, None)
            valu = await self.kids[2].compute(runt, None)

            if runt.readonly and not getattr(item.setitem, '_storm_readonly', False):
                self.kids[0].reqNotReadOnly(runt)

            with s_scope.enter({'runt': runt}):
                try:
                    await item.setitem(name, valu)
                except s_exc.SynErr as e:
                    raise self.kids[0].addExcInfo(e)

    async def _setSelfItem(self, runt, path):

        # the member of the running instance is resolved from the method which
        # declared this reference, never from the value of a $self variable.
        name = await self.kids[1].compute(runt, path)
        valu = await self.kids[2].compute(runt, path)

        with s_scope.enter({'runt': runt}):
            try:
                ctx = runt.getMethCtx(self.methnode)
                name = await s_stormtypes.tostr(name)
                await ctx.obj.setSelf(ctx, name, valu, self.islit)

            except s_exc.SynErr as e:
                raise self.kids[0].addExcInfo(e)

class VarListSetOper(Oper):

    async def run(self, runt, genr):

        names = self.kids[0].value()
        vkid = self.kids[1]

        anynodes = False
        async for node, path in genr:
            anynodes = True
            item = await vkid.compute(runt, path)
            item = [i async for i in s_stormtypes.toiter(item)]

            if len(item) < len(names):
                mesg = f'Attempting to assign more items than we have variables to assign to: {s_common.trimText(repr(item))}'
                exc = s_exc.StormVarListError(mesg=mesg, names=names, numitems=len(item))
                raise self.kids[0].addExcInfo(exc)

            for name, valu in zip(names, item):
                await runt.setVar(name, valu)
                await path.setVar(name, valu)

            yield node, path

        if not anynodes and vkid.isRuntSafe(runt):

            item = await vkid.compute(runt, None)
            item = [i async for i in s_stormtypes.toiter(item)]

            if len(item) < len(names):
                mesg = f'Attempting to assign more items than we have variables to assign to: {s_common.trimText(repr(item))}'
                exc = s_exc.StormVarListError(mesg=mesg, names=names, numitems=len(item))
                raise self.kids[0].addExcInfo(exc)

            for name, valu in zip(names, item):
                await runt.setVar(name, valu)

            async for item in genr:
                yield item

            return

    def getRuntVars(self, runt):
        runtsafe = self.kids[1].isRuntSafe(runt)
        for name in self.kids[0].value():
            yield name, runtsafe

class VarEvalOper(Oper):
    '''
    Facilitate a stand-alone operator that evaluates a var.
    $foo.bar("baz")
    '''
    async def run(self, runt, genr):

        anynodes = False
        async for node, path in genr:
            anynodes = True
            valu = await self.kids[0].compute(runt, path)

            if isinstance(valu, types.AsyncGeneratorType):
                mesg = 'Standalone evaluation of a generator does not do anything, they must be yielded or iterated.'
                raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

            yield node, path

        if not anynodes and self.isRuntSafe(runt):
            valu = await self.kids[0].compute(runt, None)

            if isinstance(valu, types.AsyncGeneratorType):
                mesg = 'Standalone evaluation of a generator does not do anything, they must be yielded or iterated.'
                raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

class SwitchCase(Oper):

    def _hasAstClass(self, clss):

        for kid in self.kids[1:]:
            if kid.hasAstClass(clss):
                return True

        return False

    def prepare(self):
        self.cases = {}
        self.defcase = None

        for cent in self.kids[1:]:
            *vals, subq = cent.kids

            if cent.defcase:
                self.defcase = subq
                continue

            for valu in vals:
                self.cases[valu.value()] = subq

    async def run(self, runt, genr):
        count = 0
        async for node, path in genr:
            count += 1

            varv = await self.kids[0].compute(runt, path)

            subq = self.cases.get(await s_stormtypes.tostr(varv))
            if subq is None and self.defcase is not None:
                subq = self.defcase

            if subq is None:
                yield (node, path)
            else:
                async for item in subq.inline(runt, s_common.agen((node, path))):
                    yield item

        if count == 0 and self.kids[0].isRuntSafe(runt):
            # no nodes and a runt safe value should execute
            varv = await self.kids[0].compute(runt, None)

            subq = self.cases.get(await s_stormtypes.tostr(varv))
            if subq is None and self.defcase is not None:
                subq = self.defcase

            if subq is None:
                return

            async for item in subq.inline(runt, s_common.agen()):
                yield item

class CaseEntry(AstNode):
    def __init__(self, astinfo, kids=(), defcase=False):
        AstNode.__init__(self, astinfo, kids=kids)
        self.defcase = defcase

class LiftOper(Oper):

    def __init__(self, astinfo, kids=()):
        Oper.__init__(self, astinfo, kids=kids)
        self.reverse = False

    def reverseLift(self, astinfo):
        self.astinfo = astinfo
        self.reverse = True

    def getPivProps(self, runt, name, lookup=False):

        if name.find('::') != -1:
            parts = name.split('::')
            name, pivs = parts[0], parts[1:]

            props = runt.model.reqPropList(name, extra=self.kids[0].addExcInfo)
            if props[-1].isform:
                pivname = pivs.pop(0)
                prop = props[-1].reqProp(pivname, extra=self.kids[0].addExcInfo)
                props = runt.model.getChildProps(prop)

            # the chain is rooted on a known property, so every hop is checkable here
            # rather than one node at a time in the runtime.
            runt.model.reqPivChain(props, pivs, extra=self.kids[0].addExcInfo)

            return props, pivs

        if lookup:
            props = runt.model.reqPropsByLook(name, extra=self.kids[0].addExcInfo)
        else:
            props = runt.model.reqPropList(name, extra=self.kids[0].addExcInfo)

        return props, None

    def getPivLifts(self, runt, props, pivs):  # pragma: no cover
        # Pivot lifts through poly types are not supported yet, so nothing takes this path.
        return

        plist = [prop.full for prop in props]
        virt = None
        pivlifts = []

        ptyp = props[-1].type

        for piv in pivs:
            if ptyp.ispoly:
                return

            if (virtinfo := ptyp.virts.get(piv)) is not None:
                ptyp = virtinfo[0]
                virt = piv
                continue

            pivlifts.append((plist, virt))

            if (pivprop := runt.model.prop(f'{ptyp.name}:{piv}')) is None:
                found = False
                todo = collections.deque([ptyp.name])

                while todo:
                    nextform = todo.popleft()
                    for cform in runt.model.childforms.get(nextform, ()):
                        if (pivprop := runt.model.prop(f'{cform}:{piv}')) is not None:

                            # If we have an ndef prop or a prop is defined in multiple branches of the
                            # inheritance tree, fallback to lift + filter due to potential mixed types
                            if found:
                                return

                            found = True
                        else:
                            todo.append(cform)

                if not found:
                    raise self.kids[0].addExcInfo(s_exc.NoSuchProp.init(f'{ptyp.name}:{piv}'))

            plist = [prop.full for prop in runt.model.getChildProps(pivprop)]
            virt = None

            ptyp = pivprop.type

        pivlifts.append((plist, virt))

        return pivlifts

    async def pivlift(self, runt, pivlifts, genr):  # pragma: no cover
        async def pivvals(props, virt, pivgenr):
            if len(props) == 1:
                async for node in pivgenr:
                    async for pivo in runt.view.nodesByPropValu(props[0], '=', node.ndef[1], reverse=self.reverse, virt=virt):
                        yield pivo
                return

            async for node in pivgenr:
                valu = node.ndef[1]
                for prop in props:
                    async for pivo in runt.view.nodesByPropValu(prop, '=', valu, reverse=self.reverse, virt=virt):
                        yield pivo

        for names, virt in pivlifts[-2::-1]:
            genr = pivvals(names, virt, genr)

        async for node in genr:
            yield node

    async def pivfilter(self, runt, props, pivs, cmpr, valu, array=False, virt=None):

        cmprs = {}
        genrs = []
        relname = props[0].name
        filtprop = pivs[-1]

        for prop in props:
            genrs.append(runt.view.nodesByProp(prop.full, reverse=self.reverse))

        def cmprkey(node):
            return node.get(relname)

        async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
            pivo = node

            for piv in pivs[:-1]:

                pivvirt = None
                pivname = piv
                if '.' in piv:
                    pivname, pivvirt = piv.split('.', 1)

                if (pvalu := pivo.get(pivname)) is None:
                    break

                if (pivo := await runt.view.getNodeByNdef(pvalu)) is None:
                    break

                if pivvirt is not None:
                    (ptyp, getr) = pivo.form.type.getVirtInfo(pivvirt)
                    virtvalu = pivo.valu(getr=getr)
                    if virtvalu is None:
                        break

                    if (pivo := await runt.view.getNodeByNdef((ptyp.name, virtvalu))) is None:
                        break
            else:
                if (pprop := pivo.form.props.get(filtprop)) is not None:
                    if array:
                        if not pprop.type.isarray:
                            continue

                        ptyp = pprop.type.arraytype
                    else:
                        ptyp = pprop.type

                    if virt is not None:
                        rawv = pivo.getRawWithLayer(filtprop)
                        if rawv[1] is not None:
                            pvalu = rawv[0]

                            if not array:
                                ptyp = runt.model.type(pvalu[0][0])
                                (ptyp, getr) = ptyp.getVirtCmprInfo(virt)
                                pvalu = pivo.get(filtprop, getr=getr)
                            else:
                                for atyp in ptyp.getTypeSet():
                                    if (vinfo := atyp.virts.get(virt)) is not None:
                                        ptyp = vinfo[0]
                                        break
                                pvalu = pvalu[2].get(virt)
                    else:
                        pvalu = pivo.get(filtprop)

                    if pvalu is None:
                        continue

                    try:
                        if (pcmpr := cmprs.get(ptyp.typehash, s_common.novalu)) is s_common.novalu:
                            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                                pcmpr = cmprs[ptyp.typehash] = None
                            else:
                                pcmpr = cmprs[ptyp.typehash] = await ctor(valu)

                        if pcmpr is None:
                            continue

                        if not array:
                            if await pcmpr(pvalu):
                                yield node
                        else:
                            if virt is None:
                                for item in pvalu:
                                    if await pcmpr(item):
                                        yield node
                                        break
                            else:
                                for vval, vstor in pvalu:
                                    if vstor == ptyp.stortype:
                                        if await pcmpr(vval):
                                            yield node
                                            break

                    except s_exc.BadTypeValu:
                        pass

    async def run(self, runt, genr):

        if self.isRuntSafe(runt):

            # runtime safe lift operation
            async for item in genr:
                yield item

            selectors = [] if runt.doselector else None
            async for node in self.lift(runt, None, selectors):
                path = runt.initPath(node)
                if selectors:
                    path.selector = selectors[0]

                yield node, path

            return

        link = {'type': 'runtime'}
        async for node, path in genr:

            yield node, path

            selectors = [] if runt.doselector else None
            async for subn in self.lift(runt, path, selectors):
                subp = path.fork(subn, link)
                if selectors:
                    subp.selector = selectors[0]

                yield subn, subp

    def addSelector(self, runt, selectors, name):
        '''
        Record the selector for the name a lift resolved, when the runtime collects them.
        '''
        if selectors is None:
            return

        if (selector := getSelector(runt.model, name)) is not None:
            selectors.append(selector)

    async def lift(self, runt, path, selectors):  # pragma: no cover
        raise NotImplementedError('Must define lift(runt, path, selectors)')

class YieldValu(Oper):

    async def run(self, runt, genr):

        node = None
        vkid = self.kids[0]

        async for node, path in genr:
            valu = await vkid.compute(runt, path)
            async with contextlib.aclosing(self.yieldFromValu(runt, valu, vkid)) as agen:
                async for subn in agen:
                    yield subn, runt.initPath(subn)
            yield node, path

        if node is None and self.kids[0].isRuntSafe(runt):
            valu = await vkid.compute(runt, None)
            async with contextlib.aclosing(self.yieldFromValu(runt, valu, vkid)) as agen:
                async for subn in agen:
                    yield subn, runt.initPath(subn)

class LiftTag(LiftOper):

    async def lift(self, runt, path, selectors):
        tag = await self.kids[0].compute(runt, path)

        async for node in runt.view.nodesByTag(tag, reverse=self.reverse):
            yield node

class LiftTagValu(LiftOper):

    async def lift(self, runt, path, selectors):
        tag = await self.kids[0].compute(runt, path)
        cmpr = await self.kids[1].compute(runt, path)
        valu = await toprim(await self.kids[2].compute(runt, path))

        async for node in runt.view.nodesByTagValu(tag, cmpr, valu, reverse=self.reverse):
            yield node

class LiftTagVirt(LiftOper):

    async def lift(self, runt, path, selectors):
        tag = await self.kids[0].compute(runt, path)
        virt = await self.kids[1].compute(runt, path)

        async for node in runt.view.nodesByTag(tag, reverse=self.reverse, virt=virt):
            yield node

class LiftTagVirtValu(LiftOper):

    async def lift(self, runt, path, selectors):
        tag = await self.kids[0].compute(runt, path)
        virt = await self.kids[1].compute(runt, path)
        cmpr = await self.kids[2].compute(runt, path)
        valu = await toprim(await self.kids[3].compute(runt, path))

        async for node in runt.view.nodesByTagValu(tag, cmpr, valu, reverse=self.reverse, virt=virt):
            yield node

class LiftByArray(LiftOper):
    '''
    :prop*[range=(200, 400)]
    '''
    async def lift(self, runt, path, selectors):

        name = await self.kids[0].compute(runt, path)
        cmpr = self.kids[1].value()
        valu = await s_stormtypes.tostor(await self.kids[2].compute(runt, path))

        props, pivs = self.getPivProps(runt, name)
        relname = props[0].name
        self.addSelector(runt, selectors, name)

        try:
            if pivs:
                if (pivlifts := self.getPivLifts(runt, props, pivs)) is None:

                    pivs.insert(0, relname)

                    async for node in self.pivfilter(runt, props, pivs, cmpr, valu, array=True):
                        yield node
                    return

                (plift, virt) = pivlifts[-1]

                genrs = []
                for prop in plift:
                    genrs.append(runt.view.nodesByPropArray(prop, cmpr, valu, reverse=self.reverse, virt=virt))

                def cmprkey(node):
                    return node.get(relname)

                genr = s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse)

                async for node in self.pivlift(runt, pivlifts, genr):
                    yield node
                return

            if not props[0].type.isarray:
                mesg = f'Array syntax is invalid on non array type: {props[0].type.name}.'
                raise s_exc.BadCmprType(mesg=mesg)

            genrs = []
            for prop in props:
                genrs.append(runt.view.nodesByPropArray(prop.full, cmpr, valu, reverse=self.reverse))

            if len(genrs) == 1:
                async for node in genrs[0]:
                    yield node
                return

            def cmprkey(node):
                return node.get(relname)

            async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
                yield node

        except s_exc.BadTypeValu as e:
            raise self.kids[2].addExcInfo(e)

        except s_exc.SynErr as e:
            raise self.addExcInfo(e)

class LiftByArrayVirt(LiftOper):
    '''
    :prop*[.min*range=(200, 400)]
    '''
    async def lift(self, runt, path, selectors):

        name = await self.kids[0].compute(runt, path)
        virt = await self.kids[1].compute(runt, path)
        cmpr = self.kids[2].value()
        valu = await s_stormtypes.tostor(await self.kids[3].compute(runt, path))

        props, pivs = self.getPivProps(runt, name)
        relname = props[0].name
        self.addSelector(runt, selectors, name)

        try:
            if pivs:
                if (pivlifts := self.getPivLifts(runt, props, pivs)) is None:
                    pivs.insert(0, relname)

                    async for node in self.pivfilter(runt, props, pivs, cmpr, valu, array=True, virt=virt):
                        yield node
                    return

                plift = pivlifts[-1][0]

                genrs = []
                for prop in plift:
                    genrs.append(runt.view.nodesByPropArray(prop, cmpr, valu, reverse=self.reverse, virt=virt))

                def cmprkey(node):
                    return node.get(relname)

                genr = s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse)

                async for node in self.pivlift(runt, pivlifts, genr):
                    yield node
                return

            if not props[0].type.isarray:
                mesg = f'Array syntax is invalid on non array type: {props[0].type.name}.'
                raise s_exc.BadCmprType(mesg=mesg)

            genrs = []
            for prop in props:
                genrs.append(runt.view.nodesByPropArray(prop.full, cmpr, valu, reverse=self.reverse, virt=virt))

            if len(genrs) == 1:
                async for node in genrs[0]:
                    yield node
                return

            def cmprkey(node):
                return node.get(relname)

            async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
                yield node

        except s_exc.BadTypeValu as e:
            raise self.kids[2].addExcInfo(e)

        except s_exc.SynErr as e:
            raise self.addExcInfo(e)

class LiftTagProp(LiftOper):
    '''
    #foo.bar:baz [ = x ]
    '''
    async def lift(self, runt, path, selectors):

        tag, prop = await self.kids[0].compute(runt, path)

        if len(self.kids) == 4:
            virt = await self.kids[1].compute(runt, path)
            cmpr = await self.kids[2].compute(runt, path)
            valu = await s_stormtypes.tostor(await self.kids[3].compute(runt, path))

            async for node in runt.view.nodesByTagPropValu(None, tag, prop, cmpr, valu, reverse=self.reverse, virt=virt):
                yield node

        elif len(self.kids) == 3:

            cmpr = await self.kids[1].compute(runt, path)
            valu = await s_stormtypes.tostor(await self.kids[2].compute(runt, path))

            async for node in runt.view.nodesByTagPropValu(None, tag, prop, cmpr, valu, reverse=self.reverse):
                yield node

        else:
            virt = None
            if len(self.kids) == 2:
                virt = await self.kids[1].compute(runt, path)

            async for node in runt.view.nodesByTagProp(None, tag, prop, reverse=self.reverse, virt=virt):
                yield node

class LiftFormTagProp(LiftOper):
    '''
    hehe:haha#foo.bar:baz [ = x ]
    '''

    async def lift(self, runt, path, selectors):

        formname, tag, prop = await self.kids[0].compute(runt, path)

        forms = runt.model.reqFormsByLook(formname, self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, formname)

        def cmprkey(node):
            return node.getTagProp(tag, prop)

        genrs = []

        if len(self.kids) == 4:
            virt = await self.kids[1].compute(runt, path)
            cmpr = await self.kids[2].compute(runt, path)
            valu = await s_stormtypes.tostor(await self.kids[3].compute(runt, path))

            for form in forms:
                genrs.append(runt.view.nodesByTagPropValu(form, tag, prop, cmpr, valu, reverse=self.reverse, virt=virt))

        elif len(self.kids) == 3:

            cmpr = await self.kids[1].compute(runt, path)
            valu = await s_stormtypes.tostor(await self.kids[2].compute(runt, path))

            for form in forms:
                genrs.append(runt.view.nodesByTagPropValu(form, tag, prop, cmpr, valu, reverse=self.reverse))

        elif len(self.kids) == 2:
            virt = await self.kids[1].compute(runt, path)

            for form in forms:
                genrs.append(runt.view.nodesByTagProp(form, tag, prop, reverse=self.reverse, virt=virt))

        else:
            for form in forms:
                genrs.append(runt.view.nodesByTagProp(form, tag, prop, reverse=self.reverse))

        async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
            yield node

class LiftTagTag(LiftOper):
    '''
    ##foo.bar
    '''

    async def lift(self, runt, path, selectors):

        tagname = await self.kids[0].compute(runt, path)

        node = await runt.view.getNodeByNdef(('syn:tag', tagname))
        if node is None:
            return

        # only apply the lift valu to the top level tag of tags, not to the sub tags
        if len(self.kids) == 3:
            cmpr = await self.kids[1].compute(runt, path)
            valu = await toprim(await self.kids[2].compute(runt, path))
            genr = runt.view.nodesByTagValu(tagname, cmpr, valu, reverse=self.reverse)

        else:

            genr = runt.view.nodesByTag(tagname, reverse=self.reverse)

        done = set([tagname])
        todo = collections.deque([genr])

        while todo:

            genr = todo.popleft()

            async for node in genr:

                if node.form.name == 'syn:tag':

                    tagname = node.ndef[1]
                    if tagname not in done:
                        done.add(tagname)
                        todo.append(runt.view.nodesByTag(tagname, reverse=self.reverse))

                    continue

                yield node

class LiftFormTag(LiftOper):

    async def lift(self, runt, path, selectors):

        formname = await self.kids[0].compute(runt, path)
        forms = runt.model.reqFormsByLook(formname, self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, formname)

        tag = await self.kids[1].compute(runt, path)

        genrs = []
        for form in forms:
            genrs.append(runt.view.nodesByTag(tag, form=form, reverse=self.reverse))

        def cmprkey(node):
            return node.getTag(tag, defval=(0, 0))

        async for node in s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse):
            yield node

class LiftFormTagValu(LiftOper):

    async def lift(self, runt, path, selectors):

        formname = await self.kids[0].compute(runt, path)
        forms = runt.model.reqFormsByLook(formname, self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, formname)

        tag = await self.kids[1].compute(runt, path)
        cmpr = await self.kids[2].compute(runt, path)
        valu = await toprim(await self.kids[3].compute(runt, path))

        genrs = []
        for form in forms:
            genrs.append(runt.view.nodesByTagValu(tag, cmpr, valu, form=form, reverse=self.reverse))

        def cmprkey(node):
            return node.getTag(tag, defval=(0, 0))

        async for node in s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse):
            yield node

class LiftFormTagVirt(LiftOper):

    async def lift(self, runt, path, selectors):

        formname = await self.kids[0].compute(runt, path)
        forms = runt.model.reqFormsByLook(formname, self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, formname)

        tag = await self.kids[1].compute(runt, path)
        virt = await self.kids[2].compute(runt, path)
        getr = runt.model.type('ival').getVirtGetr(virt)

        genrs = []
        for form in forms:
            genrs.append(runt.view.nodesByTag(tag, form=form, reverse=self.reverse, virt=virt))

        def cmprkey(node):
            return getr(node.getTag(tag, defval=(0, 0)))

        async for node in s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse):
            yield node

class LiftFormTagVirtValu(LiftOper):

    async def lift(self, runt, path, selectors):

        formname = await self.kids[0].compute(runt, path)
        forms = runt.model.reqFormsByLook(formname, self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, formname)

        tag = await self.kids[1].compute(runt, path)
        virt = await self.kids[2].compute(runt, path)
        getr = runt.model.type('ival').getVirtGetr(virt)

        cmpr = await self.kids[3].compute(runt, path)
        valu = await toprim(await self.kids[4].compute(runt, path))

        cmpr = f'{virt}{cmpr}'

        genrs = []
        for form in forms:
            genrs.append(runt.view.nodesByTagValu(tag, cmpr, valu, form=form, reverse=self.reverse))

        def cmprkey(node):
            return getr(node.getTag(tag, defval=(0, 0)))

        async for node in s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse):
            yield node

class LiftMeta(LiftOper):

    async def lift(self, runt, path, selectors):

        name = await tostr(await self.kids[0].compute(runt, path))

        mtyp = runt.model.reqMetaType(name, extra=self.kids[0].addExcInfo)

        if len(self.kids) == 1:
            async for node in runt.view.nodesByMeta(name, reverse=self.reverse):
                yield node
        else:
            cmpr = self.kids[1].value()
            valu = await self.kids[2].compute(runt, path)

            async for node in runt.view.nodesByMetaValu(name, cmpr, valu, reverse=self.reverse):
                yield node

class LiftProp(LiftOper):

    async def lift(self, runt, path, selectors):

        name = await self.kids[0].compute(runt, path)

        props = runt.model.reqPropsByLook(name, self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, name)

        if len(props) == 1 or props[0].isform:
            for prop in props:
                async for node in self.proplift(prop, runt, path):
                    yield node
            return

        relname = props[0].name

        def cmprkey(node):
            return node.get(relname)

        genrs = []
        for prop in props:
            genrs.append(self.proplift(prop, runt, path))

        async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
            yield node

    async def proplift(self, prop, runt, path):

        # check if we can optimize a form lift
        if prop.isform:

            async for hint in self.getRightHints(runt, path):
                if hint[0] == 'tag':
                    tagname = hint[1].get('name')
                    async for node in runt.view.nodesByTag(tagname, form=prop.full, reverse=self.reverse):
                        yield node
                    return

                if hint[0] == 'relprop':
                    relpropname = hint[1].get('name')
                    fullname = ':'.join([prop.full, relpropname])

                    if runt.model.prop(fullname) is None:

                        # a form which does not declare the property the filter names
                        # has no node which could have it, so a filter which only asks
                        # whether the node has it skips the form entirely.
                        if hint[1].get('has'):
                            return

                        # any other filter answers from the value of that property, and
                        # reports it missing when it reaches a node. lift the form whole
                        # so it answers exactly as it would have without the hint.
                        continue

                    cmpr = hint[1].get('cmpr')
                    valu = hint[1].get('valu')
                    virt = hint[1].get('virt')

                    if cmpr is not None and valu is not None:
                        try:
                            # try lifting by valu but no guarantee a cmpr or a virt index
                            # is available
                            async for node in runt.view.nodesByPropValu(fullname, cmpr, valu, reverse=self.reverse, virt=virt):
                                yield node
                            return
                        except Exception as e:
                            pass

                    async for node in runt.view.nodesByProp(fullname, reverse=self.reverse):
                        yield node
                    return

        async for node in runt.view.nodesByProp(prop.full, reverse=self.reverse):
            yield node

    async def getRightHints(self, runt, path):

        for oper in self.iterright():

            # we can skip other lifts but that's it...
            if isinstance(oper, LiftOper):
                continue

            if isinstance(oper, FiltOper):
                for hint in await oper.getLiftHints(runt, path):
                    yield hint
                continue

            return

class LiftPropVirt(LiftProp):

    async def lift(self, runt, path, selectors):

        name = await self.kids[0].compute(runt, path)
        virt = await self.kids[1].compute(runt, path)

        props = runt.model.reqPropsByLook(name, extra=self.kids[0].addExcInfo)
        self.addSelector(runt, selectors, name)

        metaname = None
        if props[0].isform and virt in runt.model.metatypes:
            metaname = virt

        genrs = []
        for prop in props:
            if metaname is not None:
                genrs.append(runt.view.nodesByMeta(metaname, form=prop.full, reverse=self.reverse))
            else:
                genrs.append(runt.view.nodesByProp(prop.full, reverse=self.reverse, virt=virt))

        if len(genrs) == 1:
            async for node in genrs[0]:
                yield node
            return

        relname = props[0].name

        if metaname is not None:
            def cmprkey(node):
                return node.getMeta(metaname)

        elif props[0].type.ispoly:

            def cmprkey(node):
                if (valu := node.get(relname)) is None:  # pragma: no cover
                    return None

                vtyp = runt.model.type(valu[0])
                (vtyp, vgetr) = vtyp.getVirtInfo(virt)

                return node.get(relname, getr=vgetr)
        else:
            vgetr = props[0].type.getVirtGetr(virt)
            def cmprkey(node):
                return node.get(relname, getr=vgetr)

        async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
            yield node

class LiftPropBy(LiftOper):

    async def safeGenr(self, genr):
        try:
            async for node in genr:
                yield node
        except Exception:
            return

    async def lift(self, runt, path, selectors):
        name = await self.kids[0].compute(runt, path)
        cmpr = await self.kids[1].compute(runt, path)
        valu = await self.kids[2].compute(runt, path)
        valu = await s_stormtypes.tostor(valu)

        props, pivs = self.getPivProps(runt, name)
        relname = props[0].name
        self.addSelector(runt, selectors, name)

        try:
            if pivs:
                if (pivlifts := self.getPivLifts(runt, props, pivs)) is None:

                    pivs.insert(0, relname)

                    async for node in self.pivfilter(runt, props, pivs, cmpr, valu):
                        yield node
                    return

                (plift, virt) = pivlifts[-1]

                genr = runt.view.nodesByPropValu(plift[-1], cmpr, valu, reverse=self.reverse, virt=virt)

                if len(plift) > 1:
                    genrs = []
                    for prop in plift[:-1]:
                        safegenr = self.safeGenr(runt.view.nodesByPropValu(prop, cmpr, valu, reverse=self.reverse, virt=virt))
                        genrs.append(safegenr)

                    genrs.append(genr)

                    def cmprkey(node):
                        return node.get(relname)

                    genr = s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse)

                async for node in self.pivlift(runt, pivlifts, genr):
                    yield node
                return

            basegenr = runt.view.nodesByPropValu(props[-1].full, cmpr, valu, reverse=self.reverse)
            if len(props) == 1:
                async for node in basegenr:
                    yield node
                return

            genrs = []
            for prop in props[:-1]:
                safegenr = self.safeGenr(runt.view.nodesByPropValu(prop.full, cmpr, valu, reverse=self.reverse))
                genrs.append(safegenr)

            genrs.append(basegenr)

            def cmprkey(node):
                return node.get(relname)

            async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
                yield node

        except s_exc.BadTypeValu as e:
            raise self.kids[2].addExcInfo(e)

        except s_exc.SynErr as e:
            raise self.addExcInfo(e)

class LiftPropVirtBy(LiftOper):

    async def lift(self, runt, path, selectors):
        name = await self.kids[0].compute(runt, path)
        virt = await self.kids[1].compute(runt, path)
        cmpr = await self.kids[2].compute(runt, path)
        valu = await self.kids[3].compute(runt, path)
        valu = await s_stormtypes.tostor(valu)

        props, pivs = self.getPivProps(runt, name, lookup=True)
        relname = props[0].name
        self.addSelector(runt, selectors, name)

        try:
            if pivs:
                if (pivlifts := self.getPivLifts(runt, props, pivs)) is None:
                    pivs.insert(0, relname)

                    async for node in self.pivfilter(runt, props, pivs, cmpr, valu, virt=virt):
                        yield node
                    return

                plift = pivlifts[-1][0]

                genrs = []
                for prop in plift:
                    genrs.append(runt.view.nodesByPropValu(prop, cmpr, valu, reverse=self.reverse, virt=virt))

                def cmprkey(node):
                    return node.get(relname)

                genr = s_common.merggenr2(genrs, cmprkey=cmprkey, reverse=self.reverse)

                async for node in self.pivlift(runt, pivlifts, genr):
                    yield node
                return

            metaname = None
            if props[0].isform and virt in runt.model.metatypes:
                metaname = virt

            genrs = []
            for prop in props:
                if metaname is not None:
                    genrs.append(runt.view.nodesByMetaValu(metaname, cmpr, valu, form=prop.full, reverse=self.reverse))
                else:
                    genrs.append(runt.view.nodesByPropValu(prop.full, cmpr, valu, reverse=self.reverse, virt=virt))

            if len(genrs) == 1:
                async for node in genrs[0]:
                    yield node
                return

            if metaname is not None:
                def cmprkey(node):
                    return node.getMeta(metaname)

            elif props[0].type.ispoly:

                if (virtinfo := props[0].type.virts.get(virt)) is not None:
                    vgetr = virtinfo[1]
                    def cmprkey(node):
                        return node.get(relname, getr=vgetr)

                else:
                    def cmprkey(node):
                        if (valu := node.get(relname)) is None:
                            return None

                        vtyp = runt.model.type(valu[0])
                        (vtyp, vgetr) = vtyp.getVirtInfo(virt)

                        return node.get(relname, getr=vgetr)

            else:
                vgetr = props[0].type.getVirtGetr(virt)
                def cmprkey(node):
                    return node.get(relname, getr=vgetr)

            async for node in s_common.merggenr2(genrs, cmprkey, reverse=self.reverse):
                yield node

        except s_exc.BadTypeValu as e:
            raise self.kids[2].addExcInfo(e)

        except s_exc.SynErr as e:
            raise self.addExcInfo(e)

class PivotOper(Oper):

    def __init__(self, astinfo, kids=(), isjoin=False):
        Oper.__init__(self, astinfo, kids=kids)
        self.isjoin = isjoin

    def buildgenr(self, runt, targets):

        pgenrs = []
        for (prop, virt, name) in targets:
            selector = None
            if runt.doselector:
                selector = getSelector(runt.model, name)

            pgenrs.append((self.pivogenr(runt, prop, virt=virt), selector))

        return pgenrs

    def repr(self):
        return f'{self.__class__.__name__}: {self.kids}, isjoin={self.isjoin}'

    def __repr__(self):
        return self.repr()

class RawPivot(PivotOper):
    '''
    -> { <varsfrompath> }
    '''
    async def run(self, runt, genr):
        query = self.kids[0]
        async for node, path in genr:
            async with runt.getSubRuntime(query) as subr:
                async for node, path in subr.execute():
                    yield node, path

class PivotOut(PivotOper):
    '''
    -> *
    '''
    async def run(self, runt, genr):

        async for node, path in genr:

            if self.isjoin:
                yield node, path

            async for item in self.getPivsOut(runt, node, path):
                yield item

    async def getPivsOut(self, runt, node, path):

        # <syn:tag> -> * is "from tags to nodes with tags"
        if node.form.name == 'syn:tag':

            link = {'type': 'tag', 'tag': node.ndef[1], 'reverse': True}
            async for pivo in runt.view.nodesByTag(node.ndef[1]):
                yield pivo, path.fork(pivo, link)

            return

        for formname, (cmpr, func) in node.form.type.pivs.items():
            valu = node.ndef[1]
            if func is not None:
                valu = await func(valu)

            link = {'type': 'type'}
            for fname in runt.model.getChildForms(formname):
                async for pivo in runt.view.nodesByPropValu(fname, cmpr, valu, norm=False):
                    yield pivo, path.fork(pivo, link)

        refs = node.form.getRefsOut()
        for name, form in refs['virt']:
            vname = f'.{name}'
            if (valu := node.get(vname)) is None:  # pragma: no cover
                continue

            for formname in runt.model.getChildForms(form):
                if (pivo := await runt.view.getNodeByNdef((formname, valu))) is not None:
                    break
            else:
                continue

            yield pivo, path.fork(pivo, {'type': 'prop', 'prop': vname})

        for name, form in refs['prop']:
            if (valu := node.get(name)) is None:
                continue

            prop = node.form.prop(name)
            if prop.isrunt:
                link = {'type': 'prop', 'prop': name}
                async for pivo in runt.view.nodesByPropValu(form, '=', valu):
                    yield pivo, path.fork(pivo, link)
                continue

            for formname in runt.model.getChildForms(form):
                if (pivo := await runt.view.getNodeByNdef((formname, valu))) is not None:
                    break
            else:
                continue

            # avoid self references
            if pivo.nid == node.nid:
                continue

            yield pivo, path.fork(pivo, {'type': 'prop', 'prop': name})

        for name, form in refs['array']:
            if (valu := node.get(name)) is not None:
                link = {'type': 'prop', 'prop': name}
                for aval in valu:
                    for formname in runt.model.getChildForms(form):
                        if (pivo := await runt.view.getNodeByNdef((formname, aval))) is not None:
                            break
                    else:
                        continue

                    if pivo.nid == node.nid:
                        continue

                    yield pivo, path.fork(pivo, link)

        for name in refs['ndef']:
            if (valu := node.get(name)) is not None and valu != node.ndef:
                if (pivo := await runt.view.getNodeByNdef(valu)) is not None:
                    yield pivo, path.fork(pivo, {'type': 'prop', 'prop': name})

                elif (rform := runt.model.form(valu[0])) is not None and rform.isrunt:
                    async for pivo in runt.view.nodesByPropValu(valu[0], '=', valu[1]):
                        yield pivo, path.fork(pivo, {'type': 'prop', 'prop': name})

        for name in refs['ndefarray']:
            if (valu := node.get(name)) is not None:
                link = {'type': 'prop', 'prop': name}
                for aval in valu:
                    if aval == node.ndef:
                        continue

                    if (pivo := await runt.view.getNodeByNdef(aval)) is not None:
                        yield pivo, path.fork(pivo, link)

                    elif (rform := runt.model.form(aval[0])) is not None and rform.isrunt:
                        async for pivo in runt.view.nodesByPropValu(aval[0], '=', aval[1]):
                            yield pivo, path.fork(pivo, link)

class N1WalkNPivo(PivotOut):

    async def run(self, runt, genr):

        async for node, path in genr:

            if self.isjoin:
                yield node, path

            async for item in self.getPivsOut(runt, node, path):
                yield item

            async for (verb, n2nid) in node.iterEdgesN1():
                wnode = await runt.view.getNodeByNid(n2nid)
                if wnode is not None:
                    yield wnode, path.fork(wnode, {'type': 'edge', 'verb': verb})

class PivotToTags(PivotOper):
    '''
    -> #                pivot to all leaf tag nodes
    -> #*               pivot to all tag nodes
    -> #cno.*           pivot to all tag nodes which match cno.*
    -> #foo.bar         pivot to the tag node foo.bar if present
    '''
    async def run(self, runt, genr):

        leaf = False

        assert len(self.kids) == 1
        kid = self.kids[0]
        assert isinstance(kid, TagMatch)

        if kid.isconst:

            mval = kid.constval

            if not mval:

                leaf = True

                async def filter(x, path):
                    return True

            elif kid.hasglob():

                # glob matcher...
                async def filter(x, path):
                    return fnmatch.fnmatch(x, mval)

            else:

                async def filter(x, path):
                    return x == mval
        else:  # We have a $var as a segment

            if kid.hasglob():

                async def filter(x, path):
                    valu = await kid.compute(runt, path)
                    return fnmatch.fnmatch(x, valu)

            else:

                async def filter(x, path):
                    valu = await kid.compute(runt, path)
                    return x == valu

        async for node, path in genr:

            if self.isjoin:
                yield node, path

            for name, _ in node.getTags(leaf=leaf):

                if not await filter(name, path):
                    await asyncio.sleep(0)
                    continue

                pivo = await runt.view.getNodeByNdef(('syn:tag', name))
                if pivo is None:
                    continue

                yield pivo, path.fork(pivo, {'type': 'tag', 'tag': name})

class PivotIn(PivotOper):
    '''
    <- *
    '''

    async def run(self, runt, genr):

        async for node, path in genr:

            if self.isjoin:
                yield node, path

            async for item in self.getPivsIn(runt, node, path):
                yield item

    async def getPivsIn(self, runt, node, path):

        name, valu = node.ndef

        for formtype in node.form.formtypes:
            for formname, virtname in runt.model.getVirtsByType(formtype):
                link = {'type': 'prop', 'prop': f'.{virtname}', 'reverse': True}

                async for pivo in runt.view.nodesByPropValu(formname, '=', valu, norm=False, virt=virtname):
                    yield pivo, path.fork(pivo, link)

        for formtype in node.form.formtypes:
            for prop in runt.model.getPropsByType(formtype):
                link = {'type': 'prop', 'prop': prop.name, 'reverse': True}

                async for pivo in runt.view.nodesByPropValu(prop.full, '=', node):
                    yield pivo, path.fork(pivo, link)

        for formtype in node.form.formtypes:
            for prop in runt.model.getArrayPropsByType(formtype):
                link = {'type': 'prop', 'prop': prop.name, 'reverse': True}

                async for pivo in runt.view.nodesByPropArray(prop.full, '=', node):
                    yield pivo, path.fork(pivo, link)

        for formtype in node.form.formtypes:
            for prop in runt.model.getTagPropsByType(formtype):
                norm = node.form.typehash is not prop.type.typehash
                async for pivo, link in runt.view.getTagPropRefs(prop.name, valu, norm=norm):
                    yield pivo, path.fork(pivo, link)

class N2WalkNPivo(PivotIn):

    async def run(self, runt, genr):

        async for node, path in genr:

            if self.isjoin:
                yield node, path

            async for item in self.getPivsIn(runt, node, path):
                yield item

            async for (verb, n1nid) in node.iterEdgesN2():
                wnode = await runt.view.getNodeByNid(n1nid)
                if wnode is not None:
                    yield wnode, path.fork(wnode, {'type': 'edge', 'verb': verb, 'reverse': True})

class FormPivot(PivotOper):
    '''
    -> foo:bar
    '''

    def pivogenr(self, runt, prop, virt=None):

        if not prop.isform or virt is not None:

            # plain old pivot...
            async def pgenr(node, strict=True):
                if prop.type.isarray:
                    if not prop.type.arraytype.formfilter(node.form):
                        ngenr = runt.view.nodesByPropArray(prop.full, '?=', node.ndef[1], virt=virt)
                    else:
                        ngenr = runt.view.nodesByPropArray(prop.full, '=', node, virt=virt)

                else:
                    cmpr = '='
                    norm = False
                    ispiv = False
                    valu = node.ndef[1]

                    if prop.type.ispoly:
                        ptyps = prop.type.getTypeSet()
                    else:
                        ptyps = (prop.type,)

                    if virt is not None:
                        vtyps = []
                        for ptyp in ptyps:
                            if (vinfo := ptyp.virts.get(virt)) is not None:
                                vtyps.append(vinfo[0])
                        ptyps = vtyps
                    else:
                        norm = prop.type.ispoly

                    for ptyp in ptyps:
                        if (pivs := node.form.type.pivs):
                            for tname in ptyp.types:
                                if (tpiv := pivs.get(tname)) is not None:
                                    cmpr, func = tpiv
                                    if func is not None:
                                        valu = await func(valu)
                                    ispiv = True
                                    break

                        if ispiv:
                            break

                    if not norm and ptyp.typehash is not node.form.typehash:
                        norm = True

                    if norm and not ispiv:
                        cmpr = '?='

                    ngenr = runt.view.nodesByPropValu(prop.full, cmpr, valu, norm=norm, virt=virt)

                link = {'type': 'prop', 'prop': prop.name, 'reverse': True}
                async for pivo in ngenr:
                    yield pivo, link

        else:
            # form -> form pivot is nonsensical. Lets help out...

            # form name and type name match
            destform = prop

            async def pgenr(node, strict=True):

                # <syn:tag> -> <form> is "from tags to nodes" pivot
                if node.form.name == 'syn:tag' and prop.isform:
                    link = {'type': 'tag', 'tag': node.ndef[1], 'reverse': True}
                    async for pivo in runt.view.nodesByTag(node.ndef[1], form=prop.name):
                        yield pivo, link

                    return

                #########################################################################
                # regular "-> form" pivot (ie inet:dns:a -> inet:fqdn)

                found = False   # have we found a ref/pivot?

                if (pivs := node.form.type.pivs):
                    for pform in prop.formtypes:
                        if (tpiv := pivs.get(pform)) is not None:
                            found = True
                            cmpr, func = tpiv
                            valu = node.ndef[1]
                            if func is not None:
                                valu = await func(valu)

                            link = {'type': 'type'}
                            async for pivo in runt.view.nodesByPropValu(prop.full, cmpr, valu, norm=False):
                                yield pivo, link

                refs = node.form.getRefsOut()

                for refsname, refsform in refs.get('virt'):

                    if refsform not in destform.formtypes:
                        continue

                    found = True
                    vname = f'.{refsname}'

                    if (refsvalu := node.get(vname)) is None:  # pragma: no cover
                        continue

                    link = {'type': 'prop', 'prop': vname}
                    async for pivo in runt.view.nodesByPropValu(destform.name, '=', refsvalu, norm=False):
                        yield pivo, link

                for refsname, refsform in refs.get('prop'):

                    if refsform not in destform.formtypes:
                        continue

                    found = True

                    if (refsvalu := node.get(refsname)) is None:
                        continue

                    link = {'type': 'prop', 'prop': refsname}
                    async for pivo in runt.view.nodesByPropValu(destform.name, '=', refsvalu, norm=False):
                        yield pivo, link

                for refsname, refsform in refs.get('array'):

                    if refsform not in destform.formtypes:
                        continue

                    found = True

                    if (refsvalu := node.get(refsname)) is None:
                        continue

                    link = {'type': 'prop', 'prop': refsname}

                    for refselem in refsvalu:
                        async for pivo in runt.view.nodesByPropValu(destform.name, '=', refselem, norm=False):
                            yield pivo, link

                for refsname in refs.get('ndef'):

                    if not found:
                        if node.form.prop(refsname).type.formfilter(destform):
                            found = True

                    refsvalu = node.get(refsname)
                    if refsvalu is not None and refsvalu[0] == destform.name:
                        if (pivo := await runt.view.getNodeByNdef(refsvalu, runts=True)) is not None:
                            yield pivo, {'type': 'prop', 'prop': refsname}

                for refsname in refs.get('ndefarray'):

                    if not found:
                        if node.form.prop(refsname).type.arraytype.formfilter(destform):
                            found = True

                    if (refsvalu := node.get(refsname)) is not None:
                        link = {'type': 'prop', 'prop': refsname}
                        for aval in refsvalu:
                            if aval[0] == destform.name:
                                if (pivo := await runt.view.getNodeByNdef(aval, runts=True)) is not None:
                                    yield pivo, link

                #########################################################################
                # reverse "-> form" pivots (ie inet:fqdn -> inet:dns:a)
                refs = destform.getRefsOut()

                # "reverse" virtual property references...
                for refsname, refsform in refs.get('virt'):

                    if refsform not in node.form.formtypes:
                        continue

                    found = True

                    link = {'type': 'prop', 'prop': f'.{refsname}', 'reverse': True}
                    async for pivo in runt.view.nodesByPropValu(destform.name, '=', node.ndef[1], norm=False, virt=refsname):
                        yield pivo, link

                # "reverse" property references...
                for refsname, refsform in refs.get('prop'):

                    if refsform not in node.form.formtypes:
                        continue

                    found = True

                    refsprop = destform.props.get(refsname)
                    link = {'type': 'prop', 'prop': refsname, 'reverse': True}
                    async for pivo in runt.view.nodesByPropValu(refsprop.full, '=', node.ndef[1], norm=False):
                        yield pivo, link

                # "reverse" array references...
                for refsname, refsform in refs.get('array'):

                    if refsform not in node.form.formtypes:
                        continue

                    found = True

                    destprop = destform.props.get(refsname)
                    link = {'type': 'prop', 'prop': refsname, 'reverse': True}
                    async for pivo in runt.view.nodesByPropArray(destprop.full, '=', node.ndef[1], norm=False):
                        yield pivo, link

                # "reverse" ndef references...
                for refsname in refs.get('ndef'):

                    refsprop = destform.props.get(refsname)
                    link = {'type': 'prop', 'prop': refsname, 'reverse': True}

                    if not refsprop.type.formfilter(node.form):
                        continue

                    found = True
                    async for pivo in runt.view.nodesByPropValu(refsprop.full, '=', node):
                        yield pivo, link

                for refsname in refs.get('ndefarray'):

                    refsprop = destform.props.get(refsname)
                    link = {'type': 'prop', 'prop': refsname, 'reverse': True}

                    if not refsprop.type.arraytype.formfilter(node.form):
                        continue

                    found = True
                    async for pivo in runt.view.nodesByPropArray(refsprop.full, '=', node):
                        yield pivo, link

                if strict and not found:
                    mesg = f'No pivot found for {node.form.name} -> {destform.name}.'
                    raise self.addExcInfo(s_exc.NoSuchPivot(n1=node.form.name, n2=destform.name, mesg=mesg))

        return pgenr

    async def run(self, runt, genr):

        pgenrs = None
        strict = True
        warned = False

        async for node, path in genr:

            if pgenrs is None or self.kids[0].constval is None:
                targets = await self.kids[0].compute(runt, None)
                pgenrs = self.buildgenr(runt, targets)
                strict = len(pgenrs) == 1

            if self.isjoin:
                yield node, path

            for pgenr, selector in pgenrs:
                async for pivo, link in pgenr(node, strict=strict):
                    pivp = path.fork(pivo, link)
                    if selector is not None:
                        pivp.selector = selector

                    yield pivo, pivp

class PropPivotOut(PivotOper):
    '''
    :prop -> *
    '''
    async def run(self, runt, genr):

        warned = False
        async for node, path in genr:

            if self.isjoin:
                yield node, path

            srctype, valu, srcname = await self.kids[0].getTypeValuProp(runt, path, strict=False)
            if valu is None:
                # all filters must sleep
                await asyncio.sleep(0)
                continue

            link = {'type': 'prop', 'prop': srcname}
            for typename, (cmpr, func) in srctype.pivs.items():
                pivvalu = valu
                if func is not None:
                    pivvalu = await func(pivvalu)

                for fname in runt.model.getChildForms(typename):
                    async for pivo in runt.view.nodesByPropValu(fname, cmpr, pivvalu, norm=False):
                        yield pivo, path.fork(pivo, link)

            if srctype.isarray:
                if not srctype.arraytype.hasforms:
                    if not warned:
                        mesg = f'The source property "{srcname}" does not allow any forms. Cannot pivot.'
                        await runt.warn(mesg, log=False)
                        warned = True
                    continue

                for item in valu:
                    if (pivo := await runt.view.getNodeByNdef(item, runts=True)) is not None:
                        yield pivo, path.fork(pivo, link)

                continue

            # :prop -> *
            fname = srctype.name
            if runt.model.form(fname) is None:
                if warned is False:
                    await runt.warn(f'The source property "{srcname}" type "{fname}" is not a form. Cannot pivot.', log=False)
                    warned = True
                continue

            # A node explicitly deleted in the graph or missing from a underlying layer
            # could cause this lift to return None.
            for formname in runt.model.getChildForms(fname):
                if (pivo := await runt.view.getNodeByNdef((formname, valu), runts=True)) is not None:
                    yield pivo, path.fork(pivo, link)
                    break

class PropPivot(PivotOper):
    '''
    :foo -> bar:foo
    '''

    async def valupivot(self, runt, prop, valu):
        '''
        Pivot to a form by norming the source value as the destination type.

        Values which are not valid for the destination type are skipped rather than raising.
        '''
        async for pivo in runt.view.nodesByPropValu(prop.form.name, '?=', valu, norm=True):
            yield pivo

    def pivogenr(self, runt, prop, virt=None):

        async def pgenr(node, srcname, srctype, valu):

            link = {'type': 'prop', 'prop': srcname}
            if not prop.isform:
                link['dest'] = prop.full

            ptyp = prop.type
            if not ptyp.ispoly and virt is not None:
                ptyp = ptyp.getVirtType(virt)

            if srctype.pivs:
                norm = False
                if not ptyp.ispoly:
                    ptyps = (ptyp,)
                else:
                    ptyps = ptyp.getTypeSet()
                    if virt is not None:
                        vtyps = []
                        for ptyp in ptyps:
                            if (vinfo := ptyp.virts.get(virt)) is not None:
                                vtyps.append(vinfo[0])
                        ptyps = vtyps
                    else:
                        norm = True

                for ptyp in ptyps:
                    for tname in ptyp.types:
                        if (tpiv := srctype.pivs.get(tname)) is not None:
                            cmpr, func = tpiv
                            pivvalu = valu
                            if func is not None:
                                pivvalu = await func(pivvalu)

                            async for pivo in runt.view.nodesByPropValu(prop.full, cmpr, pivvalu, norm=norm, virt=virt):
                                yield pivo, link
                            return

            # pivoting from an array prop to a non-array prop needs an extra loop
            if srctype.isarray and not prop.type.isarray:
                if prop.isform:
                    formname = prop.form.name
                    for aval in valu:

                        # the array element references the destination form directly
                        if aval[0] == formname:

                            if (pivo := await runt.view.getNodeByNdef(aval, runts=True)) is not None:
                                yield pivo, link

                            continue

                        async for pivo in self.valupivot(runt, prop, aval[1]):
                            yield pivo, link

                    return

                cmpr = '='
                if (norm := srctype.arraytype.typehash is not ptyp.typehash):
                    cmpr = '?='

                for arrayval in valu:
                    async for pivo in runt.view.nodesByPropValu(prop.full, cmpr, arrayval, norm=norm, virt=virt):
                        yield pivo, link

                return

            if prop.isform:
                if srctype.name != prop.form.name:
                    async for pivo in self.valupivot(runt, prop, valu):
                        yield pivo, link
                    return

                if (pivo := await runt.view.getNodeByNdef((prop.form.name, valu), runts=True)) is not None:
                    yield pivo, link

                return

            if prop.type.isarray and not srctype.isarray:
                if ptyp.arraytypehash is not srctype.typehash:
                    genr = runt.view.nodesByPropArray(prop.full, '?=', valu, norm=True, virt=virt)
                else:
                    genr = runt.view.nodesByPropArray(prop.full, '=', valu, norm=False, virt=virt)
            else:
                if ptyp.typehash is not srctype.typehash:
                    genr = runt.view.nodesByPropValu(prop.full, '?=', valu, norm=True, virt=virt)
                else:
                    genr = runt.view.nodesByPropValu(prop.full, '=', valu, norm=False, virt=virt)

            async for pivo in genr:
                yield pivo, link

        return pgenr

    async def run(self, runt, genr):

        pgenrs = None
        warned = False

        async for node, path in genr:

            if pgenrs is None or self.kids[1].constval is None:
                targets = await self.kids[1].compute(runt, None)
                pgenrs = self.buildgenr(runt, targets)

            if self.isjoin:
                yield node, path

            srctype, valu, srcname = await self.kids[0].getTypeValuProp(runt, path)
            if valu is None:
                # all filters must sleep
                await asyncio.sleep(0)
                continue

            for pgenr, selector in pgenrs:
                async for pivo, link in pgenr(node, srcname, srctype, valu):
                    pivp = path.fork(pivo, link)
                    if selector is not None:
                        pivp.selector = selector

                    yield pivo, pivp

class Value(AstNode):
    '''
    The base class for all values and value expressions.
    '''

    def __init__(self, astinfo, kids=(), cast=False):
        AstNode.__init__(self, astinfo, kids=kids)
        self.cast = cast

    def __repr__(self):
        return self.repr()

    def isRuntSafe(self, runt):
        return all(k.isRuntSafe(runt) for k in self.kids)

    async def compute(self, runt, path):  # pragma: no cover
        raise self.addExcInfo(s_exc.NoSuchImpl(name=f'{self.__class__.__name__}.compute()'))

    async def getLiftHints(self, runt, path):
        return ()

    async def getCondEval(self, runt):
        '''
        Return a function that may be used to evaluate the boolean truth
        of the value expression using a runtime and optional node path.
        '''
        async def cond(node, path):
            return await tobool(await self.compute(runt, path))

        return cond

class Cond(Value):
    '''
    A condition that is evaluated to filter nodes.
    '''
    # Keeping the distinction of Cond as a subclass of Value
    # due to the fact that Cond instances may always presume
    # they are being evaluated per node.

class SubqCond(Cond):

    def __init__(self, astinfo, kids=()):
        Cond.__init__(self, astinfo, kids=kids)
        self.funcs = {
            '=': self._subqCondEq,
            '>': self._subqCondGt,
            '<': self._subqCondLt,
            '>=': self._subqCondGe,
            '<=': self._subqCondLe,
            '!=': self._subqCondNe,
        }

    async def _runSubQuery(self, runt, node, path):
        size = 1
        genr = s_common.agen((node, path))
        async for item in self.kids[0].run(runt, genr):
            yield size, item
            size += 1

    def _subqCondEq(self, runt):

        async def cond(node, path):

            size = 0
            item = None
            valu = s_stormtypes.intify(await self.kids[2].compute(runt, path))

            async for size, item in self._runSubQuery(runt, node, path):
                if size > valu:
                    path.vars.update(item[1].vars)
                    return False

            if item:
                path.vars.update(item[1].vars)
            return size == valu

        return cond

    def _subqCondGt(self, runt):

        async def cond(node, path):

            item = None
            valu = s_stormtypes.intify(await self.kids[2].compute(runt, path))
            async for size, item in self._runSubQuery(runt, node, path):
                if size > valu:
                    path.vars.update(item[1].vars)
                    return True

            if item:
                path.vars.update(item[1].vars)
            return False

        return cond

    def _subqCondLt(self, runt):

        async def cond(node, path):

            item = None
            valu = s_stormtypes.intify(await self.kids[2].compute(runt, path))
            async for size, item in self._runSubQuery(runt, node, path):
                if size >= valu:
                    path.vars.update(item[1].vars)
                    return False

            if item:
                path.vars.update(item[1].vars)
            return True

        return cond

    def _subqCondGe(self, runt):

        async def cond(node, path):

            item = None
            valu = s_stormtypes.intify(await self.kids[2].compute(runt, path))
            async for size, item in self._runSubQuery(runt, node, path):
                if size >= valu:
                    path.vars.update(item[1].vars)
                    return True

            if item:
                path.vars.update(item[1].vars)
            return False

        return cond

    def _subqCondLe(self, runt):

        async def cond(node, path):

            item = None
            valu = s_stormtypes.intify(await self.kids[2].compute(runt, path))
            async for size, item in self._runSubQuery(runt, node, path):
                if size > valu:
                    path.vars.update(item[1].vars)
                    return False

            if item:
                path.vars.update(item[1].vars)
            return True

        return cond

    def _subqCondNe(self, runt):

        async def cond(node, path):

            size = 0
            item = None
            valu = s_stormtypes.intify(await self.kids[2].compute(runt, path))

            async for size, item in self._runSubQuery(runt, node, path):
                if size > valu:
                    path.vars.update(item[1].vars)
                    return True

            if item:
                path.vars.update(item[1].vars)
            return size != valu

        return cond

    async def getCondEval(self, runt):

        if len(self.kids) == 3:
            cmpr = await self.kids[1].compute(runt, None)
            ctor = self.funcs.get(cmpr)
            if ctor is None:
                raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, type='subquery'))

            return ctor(runt)

        subq = self.kids[0]

        async def cond(node, path):
            genr = s_common.agen((node, path))
            async for _, subp in subq.run(runt, genr):
                path.vars.update(subp.vars)
                return True
            return False

        return cond

class OrCond(Cond):
    '''
    <cond> or <cond>
    '''
    async def getCondEval(self, runt):

        cond0 = await self.kids[0].getCondEval(runt)
        cond1 = await self.kids[1].getCondEval(runt)

        async def cond(node, path):

            if await cond0(node, path):
                return True

            return await cond1(node, path)

        return cond

class AndCond(Cond):
    '''
    <cond> and <cond>
    '''
    async def getLiftHints(self, runt, path):
        h0 = await self.kids[0].getLiftHints(runt, path)
        h1 = await self.kids[1].getLiftHints(runt, path)
        return h0 + h1

    async def getCondEval(self, runt):

        cond0 = await self.kids[0].getCondEval(runt)
        cond1 = await self.kids[1].getCondEval(runt)

        async def cond(node, path):

            if not await cond0(node, path):
                return False

            return await cond1(node, path)

        return cond

class NotCond(Cond):
    '''
    not <cond>
    '''

    async def getCondEval(self, runt):

        kidcond = await self.kids[0].getCondEval(runt)

        async def cond(node, path):
            return not await kidcond(node, path)

        return cond

class TagCond(Cond):
    '''
    #foo.bar
    '''
    async def getLiftHints(self, runt, path):

        kid = self.kids[0]

        if kid.hasglob():
            return ()

        if kid.isconst:
            return (
                ('tag', {'name': await kid.compute(None, None)}),
            )

        if kid.isRuntSafe(runt):
            name = await kid.compute(runt, path)
            if name and '*' not in name:
                return (
                    ('tag', {'name': name}),
                )

        return ()

    async def getCondEval(self, runt):

        assert len(self.kids) == 1

        # kid is a non-runtsafe VarValue: dynamically evaluate value of variable for each node
        async def cond(node, path):
            name = await self.kids[0].compute(runt, path)
            if name == '*':
                return bool(node.getTagNames())

            if '*' in name:
                reobj = s_cache.getTagGlobRegx(name)
                return any(reobj.fullmatch(p) for p in node.getTagNames())

            return node.getTag(name) is not None

        return cond

class HasRelPropCond(Cond):

    async def getCondEval(self, runt):

        assert isinstance(self.kids[0], RelProp)

        virt = None
        if len(self.kids) == 2:
            virt = await self.kids[1].compute(runt, None)

        # only the chain is checked here: "+:foo.bar" asks whether the node has that
        # virtual property, so an unknown name answers False rather than raising.
        self.kids[0].reqPivChain(runt)

        async def cond(node, path):
            return await self.hasProp(node, runt, path, virt=virt)

        return cond

    async def hasProp(self, node, runt, path, virt=None):

        # asking whether a node has a property is answered rather than raised, so a
        # chain which this form cannot express answers False the same way the last
        # name of the chain does below.
        realnode, name, _ = await self.kids[0].resolvePivs(node, runt, path, strict=False)
        if realnode is None:
            return False

        if (prop := realnode.form.props.get(name)) is None:
            return False

        if virt is None:
            return realnode.has(name)

        ptyp = prop.type
        if ptyp.ispoly:
            if (valu := node.get(name)) is None:
                return False

            if ptyp.virts.get(virt) is not None:
                return True

            ptyp = runt.model.type(valu[0])

        try:
            vgetr = ptyp.getVirtGetr(virt)
        except s_exc.NoSuchVirt:
            for ntyp in prop.type.getTypeSet():
                if virt in ntyp.virts:
                    return False

            typename = prop.type.name
            mesg = f'Virtual prop {virt} is not valid for any types supported by {typename}.'
            raise self.kids[1].addExcInfo(s_exc.NoSuchVirt.init(virt, prop.type, mesg=mesg))

        return realnode.has(name, getr=vgetr)

    async def getLiftHints(self, runt, path):

        relprop = self.kids[0]

        # "has" marks a filter which only asks whether the node has the property, so a
        # form which does not declare it has no node to yield and need not be lifted.
        name = await relprop.compute(runt, path)
        ispiv = name.find('::') != -1
        if ispiv:
            return (
                ('relprop', {'name': name.split('::')[0], 'has': True}),
            )

        hint = {
            'name': name,
            'has': True,
        }

        return (
            ('relprop', hint),
        )

class HasTagPropCond(Cond):

    async def getCondEval(self, runt):

        async def cond(node, path):
            tag = await self.kids[0].compute(runt, path)
            name = await self.kids[1].compute(runt, path)

            if tag == '*':
                tagprops = node._getTagPropsDict()
                return any(name in props for props in tagprops.values())

            if '*' in tag:
                reobj = s_cache.getTagGlobRegx(tag)
                tagprops = node._getTagPropsDict()
                for tagname, props in tagprops.items():
                    if reobj.fullmatch(tagname) and name in props:
                        return True

            return node.hasTagProp(tag, name)

        return cond

class HasAbsPropCond(Cond):

    async def getCondEval(self, runt):

        name = await self.kids[0].compute(runt, None)

        virt = None
        if len(self.kids) == 2:
            virt = await self.kids[1].compute(runt, None)

        prop = runt.model.props.get(name)
        if prop is not None:

            if prop.isform and virt is not None and virt in runt.model.metatypes:

                async def cond(node, path):
                    if prop.name not in node.form.formtypes:
                        return False
                    return node.getMeta(virt) is not None

                return cond

            vgetr = None
            if virt is not None:
                vgetr = prop.type.getVirtGetr(virt)

            if prop.isform:
                if virt is None:
                    async def cond(node, path):
                        return prop.name in node.form.formtypes
                else:
                    async def cond(node, path):
                        if prop.name not in node.form.formtypes:
                            return False
                        return node.valu(getr=vgetr) is not None

                return cond

            async def cond(node, path):
                if prop.form.name not in node.form.formtypes:
                    return False

                return node.has(prop.name, getr=vgetr)

            return cond

        if name.endswith('*'):
            formlist = runt.model.reqFormsByPrefix(name[:-1], extra=self.kids[0].addExcInfo)

            async def cond(node, path):
                return node.form.name in formlist

            return cond

        if (formlist := runt.model.formsbyiface.get(name)) is not None:

            async def cond(node, path):
                return node.form.name in formlist

            return cond

        if (proplist := runt.model.ifaceprops.get(name)) is not None:

            formlist = []
            for propname in proplist:
                prop = runt.model.props.get(propname)
                formlist.append(prop.form.name)
                relname = prop.name

            if virt is None:
                async def cond(node, path):
                    if node.form.name not in formlist:
                        return False
                    return node.has(relname)

            elif not prop.type.ispoly:
                vgetr = prop.type.getVirtGetr(virt)

                async def cond(node, path):
                    if node.form.name not in formlist:
                        return False
                    return node.has(relname, getr=vgetr)

            else:
                async def cond(node, path):
                    if node.form.name not in formlist:
                        return False

                    if (valu := node.get(relname)) is None:
                        return False

                    vgetr = runt.model.type(valu[0]).getVirtGetr(virt)
                    return node.has(relname, getr=vgetr)

            return cond

        raise self.kids[0].addExcInfo(s_exc.NoSuchProp.init(name))

class HasVirtPropCond(Cond):

    async def getCondEval(self, runt):

        async def cond(node, path):
            virt = await self.kids[0].compute(runt, path)
            if virt in runt.model.metatypes:
                return node.getMeta(virt) is not None

            getr = node.form.type.getVirtGetr(virt)
            return node.valu(getr=getr) is not None

        return cond

class VirtPropCond(Cond):

    async def getCondEval(self, runt):

        cmpr = self.kids[1].value()

        async def cond(node, path):

            (ptyp, val1) = await self.kids[0].getTypeValu(runt, path)
            if val1 is None:
                return False

            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            val2 = await self.kids[2].compute(runt, path)
            return await (await ctor(val2))(val1)

        return cond

class ArrayCond(Cond):

    async def getCondEval(self, runt):

        offs = 0
        vkid = None
        if len(self.kids) == 4:
            offs = 1
            vkid = self.kids[1]

        relprop = self.kids[0]
        cmpr = self.kids[offs + 1].value()
        valukid = self.kids[offs + 2]

        # the virt below is resolved from each node's value, so reject a name which no
        # candidate element type could supply rather than matching nothing.
        virt = None
        if vkid is not None:
            virt = vkid.const

        relprop.reqPivChain(runt, virt=virt, elem=True)

        async def cond(node, path):

            realnode, realprop, _ = await relprop.resolvePivs(node, runt, path)
            if realnode is None:
                return False

            if (prop := realnode.form.props.get(realprop)) is None:
                raise self.kids[0].addExcInfo(s_exc.NoSuchProp.init(realprop))

            if not prop.type.isarray:
                mesg = f'Array filter syntax is invalid for non-array prop {realprop}.'
                raise self.kids[offs + 1].addExcInfo(s_exc.BadCmprType(mesg=mesg))

            ptyp = prop.type.arraytype

            if vkid is None:
                if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                    raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

                if (items := realnode.get(realprop)) is None:
                    return False

                val2 = await valukid.compute(runt, path)
                vcmp = await ctor(val2)

                for item in items:
                    if await vcmp(item):
                        return True

                return False

            else:
                virt = await vkid.compute(runt, path)

                valu, vvals = realnode.getWithVirts(realprop)
                if not valu:
                    return False

                val2 = await valukid.compute(runt, path)

                if ptyp.virts.get(virt) is not None:
                    vtyp = ptyp.getVirtType(virt)

                    if (ctor := vtyp.getCmprCtor(cmpr)) is None:
                        raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=vtyp.name))

                    vcmp = await ctor(val2)

                    for item in valu:
                        if await vcmp(item[0]):
                            return True

                    return False

                else:
                    if (vval := vvals.get(virt)) is None:
                        return False

                    tnames = set(v[0] for v in valu)

                    cmprs = {}
                    for tname in tnames:
                        ftyp = runt.model.type(tname)
                        vtyp = ftyp.getVirtType(virt)

                        if vtyp.stortype not in cmprs:
                            if (ctor := vtyp.getCmprCtor(cmpr)) is None:
                                continue

                            cmprs[vtyp.stortype] = await ctor(val2)

                    for item in vval:
                        if (vcmp := cmprs.get(item[1])) is None:
                            continue

                        if await vcmp(item[0]):
                            return True

                    return False

        return cond

class AbsPropCond(Cond):

    async def getCondEval(self, runt):

        name = await self.kids[0].compute(runt, None)
        iface = False

        if (prop := runt.model.props.get(name)) is None:
            if (proplist := runt.model.ifaceprops.get(name)) is not None:
                iface = True
                prop = runt.model.props.get(proplist[0])
                forms = [runt.model.props.get(p).form.name for p in proplist]
            else:
                raise self.kids[0].addExcInfo(s_exc.NoSuchProp.init(name))

        cmpr = await self.kids[1].compute(runt, None)

        if (ctor := prop.type.getCmprCtor(cmpr)) is None:
            raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=prop.type.name))

        if prop.isform:
            async def cond(node, path):
                if name not in node.form.formtypes:
                    return False

                val1 = node.ndef[1]
                val2 = await self.kids[2].compute(runt, path)
                return await (await ctor(val2))(val1)

            return cond

        async def cond(node, path):
            if iface:
                if node.ndef[0] not in forms:
                    return False

            elif prop.form.name not in node.form.formtypes:
                return False

            if (val1 := node.get(prop.name)) is None:
                return False

            val2 = await self.kids[2].compute(runt, path)
            return await (await ctor(val2))(val1)

        return cond

class AbsVirtPropCond(Cond):

    async def getCondEval(self, runt):

        name = await self.kids[0].compute(runt, None)
        virt = await self.kids[1].compute(runt, None)
        cmpr = await self.kids[2].compute(runt, None)

        props = runt.model.reqPropList(name, extra=self.kids[0].addExcInfo)
        prop = props[0]

        if prop.isform and (ptyp := runt.model.metatypes.get(virt)) is not None:
            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            metaname = virt

            async def cond(node, path):
                if name not in node.form.formtypes:
                    return False

                val1 = node.getMeta(metaname)
                val2 = await self.kids[3].compute(runt, path)
                return await (await ctor(val2))(val1)

            return cond

        if prop.isform:
            (ptyp, getr) = prop.type.getVirtCmprInfo(virt)

            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            async def cond(node, path):
                if name not in node.form.formtypes:
                    return False

                if (val1 := node.valu(getr=getr)) is None:
                    return False

                val2 = await self.kids[3].compute(runt, path)
                return await (await ctor(val2))(val1)

            return cond

        forms = set([prop.form.name for prop in props])

        if not prop.type.ispoly or prop.type.virts.get(virt) is not None:
            (ptyp, getr) = prop.type.getVirtCmprInfo(virt)

            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            async def cond(node, path):
                if node.ndef[0] not in forms:
                    return False

                if (val1 := node.get(prop.name, getr=getr)) is None:
                    return False

                val2 = await self.kids[3].compute(runt, path)
                return await (await ctor(val2))(val1)

            return cond

        # a poly resolves its virt from the value's type, so the checks below happen per
        # node and never run when no node carries the prop. a virt belongs to the declared
        # type rather than the node, so reject names no candidate type could supply. the
        # virt is checked on its own first so that it reports against the virt name and
        # the comparison reports against the comparison.
        runt.model.reqPivChain(props, (), virt=virt, extra=self.kids[1].addExcInfo)
        runt.model.reqPivChain(props, (), virt=virt, cmpr=cmpr, extra=self.kids[2].addExcInfo)

        async def cond(node, path):
            if node.ndef[0] not in forms:
                return False

            if (valu := node.get(prop.name)) is None:
                return False

            ptyp = runt.model.type(valu[0])
            (ptyp, getr) = ptyp.getVirtCmprInfo(virt)

            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            if (val1 := node.get(prop.name, getr=getr)) is None:
                return False

            val2 = await self.kids[3].compute(runt, path)
            return await (await ctor(val2))(val1)

        return cond

class TagValuCond(Cond):

    async def getCondEval(self, runt):

        lval = self.kids[0]
        cmpr = await self.kids[1].compute(runt, None)
        rval = self.kids[2]

        ival = runt.model.type('ival')
        if (cmprctor := ival.getCmprCtor(cmpr)) is None:
            raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ival.name))

        if isinstance(lval, VarValue) or not lval.isconst:
            async def cond(node, path):
                name = await lval.compute(runt, path)
                if '*' in name:
                    mesg = f'Wildcard tag names may not be used in conjunction with tag value comparison: {name}'
                    raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, name=name))

                valu = await rval.compute(runt, path)
                return await (await cmprctor(valu))(node.getTag(name))

            return cond

        name = await lval.compute(runt, None)

        if isinstance(rval, Const):
            valu = await rval.compute(runt, None)
            cmpr = await cmprctor(valu)

            async def cond(node, path):
                return await cmpr(node.getTag(name))

            return cond

        # it's a runtime value...
        async def cond(node, path):
            valu = await rval.compute(runt, path)
            return await (await cmprctor(valu))(node.getTag(name))

        return cond

class TagVirtCond(Cond):

    async def getCondEval(self, runt):

        lval = self.kids[0]
        vkid = self.kids[1]
        cmpr = await self.kids[2].compute(runt, None)
        rval = self.kids[3]

        ival = runt.model.type('ival')

        if isinstance(lval, VarValue) or not lval.isconst:
            async def cond(node, path):
                name = await lval.compute(runt, path)
                if '*' in name:
                    mesg = f'Wildcard tag names may not be used in conjunction with tag value comparison: {name}'
                    raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, name=name))

                valu = await rval.compute(runt, path)
                virt = await vkid.compute(runt, path)

                (ptyp, getr) = ival.getTagVirtCmprInfo(virt)

                if (cmprctor := ptyp.getCmprCtor(cmpr)) is None:
                    raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

                if (tval := node.getTag(name, getr=getr)) is None:
                    return False

                return await (await cmprctor(valu))(tval)

            return cond

        name = await lval.compute(runt, None)

        if isinstance(rval, Const):
            valu = await rval.compute(runt, None)
            virt = await vkid.compute(runt, None)

            (ptyp, getr) = ival.getTagVirtCmprInfo(virt)

            if (cmprctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            cmpr = await cmprctor(valu)

            async def cond(node, path):
                if (tval := node.getTag(name, getr=getr)) is None:
                    return False

                return await cmpr(tval)

            return cond

        # it's a runtime value...
        async def cond(node, path):
            valu = await rval.compute(runt, path)
            virt = await vkid.compute(runt, path)

            (ptyp, getr) = ival.getTagVirtCmprInfo(virt)

            if (cmprctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            if (tval := node.getTag(name, getr=getr)) is None:
                return False

            return await (await cmprctor(valu))(tval)

        return cond

class RelPropCond(Cond):
    '''
    :foo:bar <cmpr> <value>
    '''
    async def getCondEval(self, runt):

        cmpr = self.kids[1].value()
        valukid = self.kids[2]

        self.kids[0].reqPivChain(runt)

        async def cond(node, path):
            # keep the poly type unresolved so the comparison validates the value
            # against the whole type set and tolerates per-value type mismatches.
            ptyp, valu, _ = await self.kids[0].getTypeValuProp(runt, path, resolvepoly=False, forcmpr=True)

            xval = await valukid.compute(runt, path)
            xval = await s_stormtypes.tostor(xval)

            if xval is None or valu is None:
                return False

            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[1].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            return await (await ctor(xval))(valu)

        return cond

    async def getLiftHints(self, runt, path):

        propvalu = self.kids[0]

        name = await propvalu.kids[0].compute(runt, path)
        ispiv = name.find('::') != -1
        if ispiv:
            return (
                ('relprop', {'name': name.split('::')[0]}),
            )

        hint = {'name': name}

        # a cast compares the property value as another type, so the lift may only use
        # the presence of the property.
        if not propvalu.cast:

            hint['cmpr'] = await self.kids[1].compute(runt, path)
            hint['valu'] = await self.kids[2].compute(runt, path)

            if propvalu.virt is not None:
                hint['virt'] = await propvalu.virt.compute(runt, path)

        return (
            ('relprop', hint),
        )

class TagPropCond(Cond):

    async def getCondEval(self, runt):

        offs = 0
        virt = None
        if len(self.kids) == 5:
            offs = 1
            virt = await self.kids[2].compute(runt, None)

        cmpr = self.kids[offs + 2].value()
        rval = self.kids[offs + 3]

        async def cond(node, path):

            tag = await self.kids[0].compute(runt, path)
            name = await self.kids[1].compute(runt, path)

            if '*' in tag:
                mesg = f'Wildcard tag names may not be used in conjunction with tagprop value comparison: {tag}'
                raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, name=tag))

            prop = runt.model.reqTagProp(name, extra=self.kids[0].addExcInfo)

            curv = node.getTagProp(tag, name)
            if curv is None:
                return False

            valu = await rval.compute(runt, path)

            getr = None
            ptyp = prop.type
            if virt is not None:
                (ptyp, getr) = ptyp.getVirtCmprInfo(virt)

            if (ctor := ptyp.getCmprCtor(cmpr)) is None:
                raise self.kids[2].addExcInfo(s_exc.NoSuchCmpr(cmpr=cmpr, name=ptyp.name))

            if getr is not None:
                curv = getr(curv)

            return await (await ctor(valu))(curv)

        return cond

class FiltOper(Oper):

    async def getLiftHints(self, runt, path):

        if await self.kids[0].compute(None, None) != '+':
            return ()

        return await self.kids[1].getLiftHints(runt, path)

    async def run(self, runt, genr):

        must = await self.kids[0].compute(None, None) == '+'
        cond = await self.kids[1].getCondEval(runt)

        async for node, path in genr:
            answ = await cond(node, path)
            if (must and answ) or (not must and not answ):
                yield node, path
            else:
                # all filters must sleep
                await asyncio.sleep(0)

class ArgvQuery(Value):

    runtopaque = True

    def isRuntSafe(self, runt):
        # an argv query is really just a string, so it's runtsafe.
        return True

    def validate(self, runt):
        # validation is done by the sub-runtime
        pass

    async def compute(self, runt, path):
        varz = {}
        varz.update(runt.getScopeVars())

        if path is not None:
            varz.update(path.vars)

        return s_stormtypes.Query(self.kids[0].text, varz, runt, path=path,
                                  origin=self.kids[0].astinfo)

class PropValue(Value):

    def prepare(self):
        self.isconst = isinstance(self.kids[0], Const)

        self.astype = None
        self.consttype = None

        propkids = self.kids
        if self.cast:
            self.astype = self.kids[-1]
            if isinstance(self.astype, Const):
                self.consttype = self.astype.value()
            propkids = self.kids[:-1]

        self.virt = None
        self.constvirt = None

        if len(propkids) > 1:
            self.virt = propkids[1]
            if isinstance(self.virt.kids[0], Const):
                self.constvirt = self.virt.kids[0].value()

    def isRuntSafe(self, runt):
        return False

    def isRuntSafeAtom(self, runt):
        return False

    def reqPivChain(self, runt):
        if isinstance(self.kids[0], PropName):
            self.kids[0].reqPivChain(runt, virt=self.constvirt)

    async def getTypeValuProp(self, runt, path, strict=True, resolvepoly=True, forcmpr=False):
        ptyp, valu, _, fullname = await self._getTypeValuVirts(runt, path, strict=strict, resolvepoly=resolvepoly,
                                                               forcmpr=forcmpr)
        return ptyp, valu, fullname

    async def _getTypeValuVirts(self, runt, path, strict=True, resolvepoly=True, forcmpr=False):
        if not path:
            return None, None, None, None

        node, realprop, fullname = await self.kids[0].resolvePivs(path.node, runt, path, strict=strict)
        if node is None:
            return None, None, None, None

        if (prop := node.form.props.get(realprop)) is None:
            propname = await self.kids[0].compute(runt, path)
            if (exc := await s_stormtypes.typeerr(propname, str)) is None:
                if not strict:
                    return None, None, None, None

                mesg = f'No property named {propname}.'
                exc = s_exc.NoSuchProp(mesg=mesg, name=propname, form=path.node.form.name)

            raise self.kids[0].addExcInfo(exc)

        getr = None
        ptyp = prop.type
        virts = None

        if self.virt is not None:
            if (virt := self.constvirt) is None:
                virt = await self.virt.compute(runt, path)

            if ptyp.ispoly and ptyp.virts.get(virt) is None:
                if (valu := node.get(realprop)) is None:
                    return None, None, None, None
                ptyp = runt.model.type(valu[0])

            # a filter compares the virt by its comparison view, which may differ
            # from the value it reports
            if forcmpr:
                (ptyp, getr) = ptyp.getVirtCmprInfo(virt)
            else:
                (ptyp, getr) = ptyp.getVirtInfo(virt)

            fullname += f".{virt}"

            if (valu := node.get(realprop, getr=getr)) is None:
                return None, None, None, None

        elif ptyp.ispoly:
            if (valt := node.getWithVirts(realprop))[0] is None:
                return None, None, None, None

            valu, virts = valt

            if resolvepoly:
                ptyp = runt.model.type(valu[0])
                valu = valu[1]

        else:
            if (valu := node.get(realprop)) is None:
                return None, None, None, None

        if self.astype is not None:
            if (astype := self.consttype) is None:
                astype = await self.astype.compute(runt, path)

            if ptyp.ispoly and not resolvepoly:
                valu = valu[1]

            ptyp = runt.model.reqType(astype)
            try:
                valu, info = await ptyp.norm(valu)
            except s_exc.BadTypeValu:
                return None, None, None, None

            virts = info.get('virts')

        return ptyp, valu, virts, fullname

    async def compute(self, runt, path):
        ptyp, valu, virts, _ = await self._getTypeValuVirts(runt, path)

        if ptyp:
            valu = ptyp.tostorm(valu, virts=virts)

        return valu

class RelPropValue(PropValue):
    pass

class ValueAs(Value):

    def prepare(self):
        self.consttype = None
        if isinstance(self.kids[-1], Const):
            self.consttype = self.kids[-1].value()

    async def compute(self, runt, path):
        valu = await self.kids[0].compute(runt, path)

        if (astype := self.consttype) is None:
            astype = await self.kids[-1].compute(runt, path)

        ptyp = runt.model.reqType(astype)
        try:
            norm, info = await ptyp.norm(valu)
        except s_exc.BadTypeValu:
            return undef

        return ptyp.tostorm(norm, virts=info.get('virts'))

class VirtPropValue(PropValue):

    def prepare(self):
        self.const = self.kids[0].const

    async def getTypeValu(self, runt, path):

        node = path.node

        if (virt := self.const) is None:
            virt = await self.kids[0].compute(runt, path)

        if (mtyp := runt.model.metatypes.get(virt)) is not None:
            return mtyp, node.getMeta(virt)

        (ptyp, getr) = node.form.type.getVirtInfo(virt)

        if (valu := node.valu(getr=getr)) is None:
            return ptyp, None

        return ptyp, valu

    async def compute(self, runt, path):
        ptyp, valu = await self.getTypeValu(runt, path)

        if ptyp:
            valu = ptyp.tostorm(valu)

        return valu

class TagValue(Value):

    def isRuntSafe(self, runt):
        return False

    def isRuntSafeAtom(self, runt):
        return False

    async def compute(self, runt, path):
        name = await self.kids[0].compute(runt, path)

        # a tag with no time interval is stored as the all-None sentinel
        if (valu := path.node.getTag(name)) is None or valu == (None, None, None):
            return None

        return runt.model.type('ival').tostorm(valu)

class TagVirtValue(Value):

    def isRuntSafe(self, runt):
        return False

    def isRuntSafeAtom(self, runt):
        return False

    async def compute(self, runt, path):
        name = await self.kids[0].compute(runt, path)
        virt = await self.kids[1].compute(runt, path)

        (_, getr) = runt.model.type('ival').getTagVirtInfo(virt)
        return path.node.getTag(name, getr=getr)

class TagProp(Value):

    async def compute(self, runt, path):
        tag = await self.kids[0].compute(runt, path)
        prop = await self.kids[1].compute(runt, path)
        prop = await tostr(prop)
        return (tag, prop)

class FormTagProp(Value):

    async def compute(self, runt, path):
        form = await self.kids[0].compute(runt, path)
        tag = await self.kids[1].compute(runt, path)
        prop = await self.kids[2].compute(runt, path)
        prop = await tostr(prop)
        return (form, tag, prop)

class TagPropValue(Value):
    async def compute(self, runt, path):
        if not path:
            return

        tag, prop = await self.kids[0].compute(runt, path)

        tprop = runt.model.reqTagProp(prop, extra=self.kids[0].addExcInfo)
        vgetr = None
        if len(self.kids) > 1:
            virt = await self.kids[1].compute(runt, path)
            vgetr = tprop.type.getVirtGetr(virt)

        return path.node.getTagProp(tag, prop, getr=vgetr)

class CallArgs(Value):

    async def compute(self, runt, path):
        return [await k.compute(runt, path) for k in self.kids]

class CallKwarg(CallArgs):
    pass

class CallKwargs(CallArgs):
    pass

class VirtProp(Value):
    def prepare(self):
        self.const = None
        if isinstance(self.kids[0], Const):
            self.const = self.kids[0].value()

    async def compute(self, runt, path):
        if self.const is not None:
            return self.const
        return await self.kids[0].compute(runt, path)

class VarValue(Value):

    # set by the parser on a $self or $super reference within a class method
    selfkind = None
    methnode = None

    def validate(self, runt):

        # $self and $super are provided by the running method, not a variable
        if self.selfkind is not None:
            return

        if runt.runtvars.get(self.name) is None:
            exc = s_exc.NoSuchVar(mesg=f'Missing variable: {self.name}', name=self.name)
            raise self.addExcInfo(exc)

    def prepare(self):
        assert isinstance(self.kids[0], Const)
        self.name = self.kids[0].value()
        self.isconst = False

    def isRuntSafe(self, runt):
        if self.selfkind is not None:
            return True

        return runt.isRuntVar(self.name)

    def isRuntSafeAtom(self, runt):
        if self.selfkind is not None:
            return True

        return runt.isRuntVar(self.name)

    def hasVarName(self, name):
        return self.kids[0].value() == name

    async def compute(self, runt, path):

        if self.selfkind is not None:
            try:
                return runt.getMethCtx(self.methnode).obj
            except s_exc.SynErr as e:
                raise self.addExcInfo(e)

        if path is not None:
            valu = path.getVar(self.name, defv=s_common.novalu)
            if valu is not s_common.novalu:
                return valu

        valu = runt.getVar(self.name, defv=s_common.novalu)
        if valu is not s_common.novalu:
            return valu

        if runt.isRuntVar(self.name):
            exc = s_exc.NoSuchVar(mesg=f'Runtsafe variable used before assignment: {self.name}',
                                  name=self.name, runtsafe=True)
        else:
            exc = s_exc.NoSuchVar(mesg=f'Non-runtsafe variable used before assignment: {self.name}',
                                  name=self.name, runtsafe=False)

        raise self.addExcInfo(exc)

class VarDeref(Value):

    # set by the parser on a member of $self or $super within a class method
    selfkind = None
    methnode = None
    iscall = False
    islit = False
    superinit = False

    async def compute(self, runt, path):

        if self.selfkind is not None:
            return await self._computeSelf(runt, path)

        base = await self.kids[0].compute(runt, path)
        # the deref of None is always None
        if base is None:
            return None

        name = await self.kids[1].compute(runt, path)

        valu = s_stormtypes.fromprim(base, path=path)
        with s_scope.enter({'runt': runt}):
            try:
                return await valu.deref(name)
            except s_exc.SynErr as e:
                raise self.kids[1].addExcInfo(e)

    async def _computeSelf(self, runt, path):

        # the member of the running instance is resolved from the method which
        # declared this reference, never from the value of a $self variable.
        name = await self.kids[1].compute(runt, path)

        with s_scope.enter({'runt': runt}):
            try:
                ctx = runt.getMethCtx(self.methnode)
                name = await s_stormtypes.tostr(name)

                if self.selfkind == 'super':
                    return await ctx.obj.derefSuper(ctx, name, self.superinit)

                return await ctx.obj.derefSelf(ctx, name, self.iscall, self.islit)

            except s_exc.SynErr as e:
                raise self.kids[1].addExcInfo(e)

class FuncCall(Value):

    async def compute(self, runt, path):

        func = await self.kids[0].compute(runt, path)
        if not callable(func):
            text = self.getAstText()
            styp = await s_stormtypes.totype(func, basetypes=True)
            mesg = f"'{styp}' object is not callable: {text}"
            raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

        if runt.readonly and not getattr(func, '_storm_readonly', False):
            funcname = getattr(func, '_storm_funcpath', None) or func.__name__
            mesg = f'{funcname}() is not marked readonly safe.'
            raise self.kids[0].addExcInfo(s_exc.IsReadOnly(mesg=mesg))

        argv = await self.kids[1].compute(runt, path)
        kwargs = {k: v for (k, v) in await self.kids[2].compute(runt, path)}

        with s_scope.enter({'runt': runt}):
            try:
                retn = func(*argv, **kwargs)
                if s_coro.iscoro(retn):
                    return await retn
                return retn

            except TypeError as e:
                mesg = str(e)
                if (funcpath := getattr(func, '_storm_funcpath', None)) is not None:
                    mesg = f"{funcpath}(){mesg.split(')', 1)[1]}"

                raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

            except s_exc.SynErr as e:
                if getattr(func, '_storm_runtime_lib_func', None) is not None:
                    e.errinfo.pop('highlight', None)
                raise self.addExcInfo(e)

class DollarExpr(Value):
    '''
    Top level node for $(...) expressions
    '''
    async def compute(self, runt, path):
        return await self.kids[0].compute(runt, path)

async def expr_add(x, y):
    return await tonumber(x) + await tonumber(y)

async def expr_sub(x, y):
    return await tonumber(x) - await tonumber(y)

async def expr_mod(x, y):
    return await tonumber(x) % await tonumber(y)

async def expr_mul(x, y):
    return await tonumber(x) * await tonumber(y)

async def expr_div(x, y):
    x = await tonumber(x)
    y = await tonumber(y)
    if isinstance(x, int) and isinstance(y, int):
        return x // y
    return x / y

async def expr_pow(x, y):
    return await tonumber(x) ** await tonumber(y)

async def expr_eq(x, y):
    return await tocmprvalu(x) == await tocmprvalu(y)

async def expr_ne(x, y):
    return await tocmprvalu(x) != await tocmprvalu(y)

async def expr_gt(x, y):
    return await tonumber(x) > await tonumber(y)

async def expr_lt(x, y):
    return await tonumber(x) < await tonumber(y)

async def expr_ge(x, y):
    return await tonumber(x) >= await tonumber(y)

async def expr_le(x, y):
    return await tonumber(x) <= await tonumber(y)

async def expr_prefix(x, y):
    x, y = await tostr(x), await tostr(y)
    return x.startswith(y)

async def expr_re(x, y):
    if regex.search(await tostr(y), await tostr(x), flags=regex.I):
        return True
    return False

async def expr_in(x, y):
    x = await toprim(x)
    if hasattr(y, '_storm_contains'):
        return await y._storm_contains(x)

    return x in await toprim(y)

async def expr_notin(x, y):
    x = await toprim(x)
    if hasattr(y, '_storm_contains'):
        return not (await y._storm_contains(x))

    return x not in await toprim(y)

_ExprFuncMap = {
    '+': expr_add,
    '-': expr_sub,
    '%': expr_mod,
    '*': expr_mul,
    '/': expr_div,
    '**': expr_pow,
    '=': expr_eq,
    '!=': expr_ne,
    '~=': expr_re,
    '>': expr_gt,
    '<': expr_lt,
    '>=': expr_ge,
    '<=': expr_le,
    '^=': expr_prefix,
    'in': expr_in,
    'not in': expr_notin,
}

async def expr_not(x):
    return not await tobool(x)

async def expr_neg(x):
    return await tonumber(x) * -1

_UnaryExprFuncMap = {
    '-': expr_neg,
    'not': expr_not,
}

class UnaryExprNode(Value):
    '''
    A unary (i.e. single-argument) expression node
    '''
    def prepare(self):
        assert len(self.kids) == 2
        assert isinstance(self.kids[0], Const)

        oper = self.kids[0].value()
        self._operfunc = _UnaryExprFuncMap[oper]

    async def compute(self, runt, path):
        return await self._operfunc(await self.kids[1].compute(runt, path))

class ExprNode(Value):
    '''
    A binary (i.e. two argument) expression node
    '''
    def prepare(self):

        assert len(self.kids) == 3
        assert isinstance(self.kids[1], Const)

        self.oper = self.kids[1].value()
        self._operfunc = _ExprFuncMap[self.oper]

    async def compute(self, runt, path):
        parm1 = await self.kids[0].compute(runt, path)
        parm2 = await self.kids[2].compute(runt, path)
        try:
            if isinstance(parm1, s_stormtypes.Valu):
                res = await parm1._storm_oper(self.oper, parm2)
                if res is not None:
                    return res

            if isinstance(parm2, s_stormtypes.Valu):
                res = await parm2._storm_oper(self.oper, parm1, reverse=True)
                if res is not None:
                    return res

            return await self._operfunc(parm1, parm2)
        except ZeroDivisionError:
            exc = s_exc.StormRuntimeError(mesg='Cannot divide by zero')
            raise self.kids[2].addExcInfo(exc)
        except decimal.InvalidOperation:
            exc = s_exc.StormRuntimeError(mesg='Invalid operation on a Number')
            raise self.addExcInfo(exc)
        except TypeError as e:
            exc = s_exc.StormRuntimeError(mesg=f'Error evaluating "{self.oper}" operator: {str(e)}')
            raise self.addExcInfo(exc)

class ExprOrNode(Value):
    async def compute(self, runt, path):
        parm1 = await self.kids[0].compute(runt, path)
        if await tobool(parm1):
            return True
        parm2 = await self.kids[2].compute(runt, path)
        return await tobool(parm2)

class ExprAndNode(Value):
    async def compute(self, runt, path):
        parm1 = await self.kids[0].compute(runt, path)
        if not await tobool(parm1):
            return False
        parm2 = await self.kids[2].compute(runt, path)
        return await tobool(parm2)

class TagName(Value):

    def prepare(self):
        self.isconst = not self.kids or all(isinstance(k, Const) for k in self.kids)
        if self.isconst and self.kids:
            self.constval = '.'.join([k.value() for k in self.kids])
        else:
            self.constval = None

    async def compute(self, runt, path):

        if self.isconst:
            return self.constval

        if not isinstance(self.kids[0], Const):
            valu = await self.kids[0].compute(runt, path)
            valu = await s_stormtypes.toprim(valu)

            if not isinstance(valu, str):
                mesg = 'Invalid value type for tag name, tag names must be strings.'
                raise self.addExcInfo(s_exc.BadTypeValu(mesg=mesg))

            normtupl = await runt.view.core.getTagNorm(valu)
            return normtupl[0]

        vals = []
        for kid in self.kids:
            part = await kid.compute(runt, path)
            if part is None:
                mesg = f'Null value from var ${kid.name} is not allowed in tag names.'
                raise kid.addExcInfo(s_exc.BadTypeValu(mesg=mesg))

            part = await tostr(part)
            partnorm = await runt.view.core.getTagNorm(part)
            vals.append(partnorm[0])

        return '.'.join(vals)

    async def computeTagArray(self, runt, path, excignore=()):

        if self.isconst:
            return (self.constval,)

        if not isinstance(self.kids[0], (Const, FormatString)):
            tags = []
            vals = await self.kids[0].compute(runt, path)
            vals = await s_stormtypes.toprim(vals)

            if not isinstance(vals, (tuple, list, set)):
                vals = (vals,)

            for valu in vals:
                try:
                    if not isinstance(valu, str):
                        mesg = 'Invalid value type for tag name, tag names must be strings.'
                        raise s_exc.BadTypeValu(mesg=mesg)

                    normtupl = await runt.view.core.getTagNorm(valu)
                    if normtupl is None:
                        continue

                    tags.append(normtupl[0])
                except excignore:
                    pass

                except (s_exc.BadTypeValu, s_exc.BadTag) as e:
                    raise self.addExcInfo(e)

            return tags

        vals = []
        for kid in self.kids:
            part = await kid.compute(runt, path)
            if part is None:
                mesg = f'Null value from var ${kid.name} is not allowed in tag names.'
                raise kid.addExcInfo(s_exc.BadTypeValu(mesg=mesg))

            part = await tostr(part)
            partnorm = await runt.view.core.getTagNorm(part)
            vals.append(partnorm[0])

        return ('.'.join(vals),)

class TagMatch(TagName):
    '''
    Like TagName, but can have asterisks
    '''
    def hasglob(self):
        assert self.kids
        return any('*' in kid.valu for kid in self.kids if isinstance(kid, Const))

    async def compute(self, runt, path):

        if self.isconst:
            return self.constval

        if not isinstance(self.kids[0], Const):
            valu = await self.kids[0].compute(runt, path)
            valu = await s_stormtypes.toprim(valu)

            if not isinstance(valu, str):
                mesg = 'Invalid value type for tag name, tag names must be strings.'
                raise self.addExcInfo(s_exc.BadTypeValu(mesg=mesg))

            return valu

        vals = []
        for kid in self.kids:
            part = await kid.compute(runt, path)
            if part is None:
                mesg = f'Null value from var ${kid.name} is not allowed in tag names.'
                raise kid.addExcInfo(s_exc.BadTypeValu(mesg=mesg))

            vals.append(await tostr(part))

        return '.'.join(vals)

class Const(Value):

    def __init__(self, astinfo, valu, kids=()):
        Value.__init__(self, astinfo, kids=kids)
        self.isconst = True
        self.valu = valu

    def repr(self):
        return f'{self.__class__.__name__}: {self.valu}'

    def isRuntSafe(self, runt):
        return True

    def value(self):
        return self.valu

    async def compute(self, runt, path):
        return self.valu

class ExprDict(Value):

    def prepare(self):
        self.const = None
        if all(isinstance(k, Const) and not isinstance(k, EmbedQuery) and not isinstance(k.value(), s_stormtypes.Number) for k in self.kids):
            valu = {}
            for i in range(0, len(self.kids), 2):
                valu[self.kids[i].value()] = self.kids[i + 1].value()
            self.const = s_msgpack.en(valu)

    async def compute(self, runt, path):

        if self.const is not None:
            return s_stormtypes.Dict(s_msgpack.un(self.const))

        valu = {}
        for i in range(0, len(self.kids), 2):

            key = await self.kids[i].compute(runt, path)

            if s_stormtypes.ismutable(key):
                key = await s_stormtypes.torepr(key)
                exc = s_exc.BadArg(mesg='Mutable values are not allowed as dictionary keys', name=key)
                raise self.kids[0].addExcInfo(exc)

            key = await toprim(key)

            valu[key] = await self.kids[i + 1].compute(runt, path)

        return s_stormtypes.Dict(valu)

class ExprList(Value):

    def prepare(self):
        self.const = None
        if all(isinstance(k, Const) and not isinstance(k, EmbedQuery) and not isinstance(k.value(), s_stormtypes.Number) for k in self.kids):
            self.const = s_msgpack.en([k.value() for k in self.kids])

    async def compute(self, runt, path):
        if self.const is not None:
            return s_stormtypes.List(list(s_msgpack.un(self.const)))
        return s_stormtypes.List([await v.compute(runt, path) for v in self.kids])

class FormatString(Value):

    def prepare(self):
        self.isconst = not self.kids or (len(self.kids) == 1 and isinstance(self.kids[0], Const))
        self.constval = self.kids[0].value() if self.isconst and self.kids else ''

    async def compute(self, runt, path):
        if self.isconst:
            return self.constval
        reprs = [await s_stormtypes.torepr(await k.compute(runt, path), usestr=True) for k in self.kids]
        return ''.join(reprs)

class VarList(Const):
    pass

class Bool(Const):
    pass

class EmbedQuery(Const):
    runtopaque = True

    def validate(self, runt):
        # var scope validation occurs in the sub-runtime
        pass

    def hasVarName(self, name):
        # similar to above, the sub-runtime handles var scoping
        return False

    def getRuntVars(self, runt):
        if 0:
            yield

    async def compute(self, runt, path):

        varz = {}
        varz.update(runt.getScopeVars())

        if path is not None:
            varz.update(path.vars)

        return s_stormtypes.Query(self.valu, varz, runt, path=path, origin=self.astinfo)

class List(Value):

    def prepare(self):
        self.isconst = all(isinstance(k, Const) for k in self.kids)

    def repr(self):
        return 'List: %s' % self.kids

    async def compute(self, runt, path):
        return [await k.compute(runt, path) for k in self.kids]

class PropName(Value):

    def reqPivChain(self, runt, virt=None, elem=False):
        '''
        Check that this chain could resolve against the model. Called once per query
        run rather than at init, since an initialised query is cached for the life of
        the Cortex and the model may change under it.
        '''
        if not self.isconst:
            return

        if len(self.pivs) == 1 and virt is None:
            return

        runt.model.reqRelPivChain(self.pivs, virt=virt, elem=elem, extra=self.kids[0].addExcInfo)

    def prepare(self):
        self.isconst = isinstance(self.kids[0], Const)
        if self.isconst:
            self.name = self.kids[0].value()
            self.pivs = self.name.split('::')

    async def compute(self, runt, path):
        return await self.kids[0].compute(runt, path)

    async def resolvePivs(self, node, runt, path, strict=True):
        '''
        Walk the chain from node and return the node the last name belongs to.

        A hop which the form does not declare is reported the same way the last name
        of the chain is: a caller which reads a value raises, since the chain names a
        property this form has no way to reach, while one which asks whether the node
        has it answers False. A hop which the form declares but the node has unset, or
        which points at a node that is gone, is an ordinary miss for either caller.
        '''
        if self.isconst:
            pivs = self.pivs
            name = self.name
        else:
            propname = await self.compute(runt, path)
            name = await tostr(propname)
            pivs = name.split('::')

        realprop = pivs[-1]

        for name in pivs[:-1]:
            if (prop := node.form.props.get(name)) is None:
                if strict:
                    exc = s_exc.NoSuchProp(mesg=f'No property named {name}.', name=name, form=node.form.name)
                    raise self.addExcInfo(exc)

                return None, None, None

            if (valu := node.get(name)) is None:
                return None, None, None

            if not prop.type.hasforms:
                raise self.addExcInfo(s_exc.NoSuchForm.init(prop.type.name))

            if (node := await runt.view.getNodeByNdef(valu)) is None:
                return None, None, None

        return node, realprop, name

class FormName(Value):

    async def compute(self, runt, path):
        return await self.kids[0].compute(runt, path)

class PivotTarget(Value):

    def init(self, core):
        [k.init(core) for k in self.kids]

        self.constval = None
        self.constprops = None
        if isinstance(self.kids[0], Const):
            self.constprops = self.getPropList(self.kids[0].value(), core.model)
            self.constval = [(prop, None, name) for (prop, name) in self.constprops]

    def getPropList(self, name, model):
        props = model.reqPropsByLook(name, extra=self.kids[0].addExcInfo)
        return [(prop, name) for prop in props]

    async def compute(self, runt, path):
        if self.constval is not None:
            return self.constval

        valu = await self.kids[0].compute(runt, path)
        if not isinstance(valu, list):
            props = self.getPropList(valu, runt.model)
        else:
            props = []
            for name in valu:
                props += self.getPropList(name, runt.model)

        return [(prop, None, name) for (prop, name) in props]

class PivotTargetVirt(Value):

    def init(self, core):
        [k.init(core) for k in self.kids]

        self.virt = self.kids[1]
        self.constvirt = None
        if isinstance(self.virt.kids[0], Const):
            self.constvirt = self.virt.kids[0].value()

        self.constprops = None
        if isinstance(self.kids[0], Const):
            self.constprops = self.getPropList(self.kids[0].value(), core.model)

        self.constval = None
        if self.constprops and self.constvirt:
            self.constval = [(prop, self.constvirt, name) for (prop, name) in self.constprops]

    def getPropList(self, name, model):
        props = model.reqPropList(name, extra=self.kids[0].addExcInfo)
        return [(prop, name) for prop in props]

    async def compute(self, runt, path):
        if self.constval is not None:
            return self.constval

        if (virt := self.constvirt) is None:
            virt = await self.virt.compute(runt, path)

        if (props := self.constprops) is None:
            valu = await self.kids[0].compute(runt, path)
            if not isinstance(valu, list):
                props = self.getPropList(valu, runt.model)
            else:
                props = []
                for name in valu:
                    props += self.getPropList(name, runt.model)

        return [(prop, virt, name) for (prop, name) in props]

class PivotTargetList(List):

    def prepare(self):
        self.constval = None
        if all(k.constval is not None for k in self.kids):
            self.constval = []
            for kid in self.kids:
                self.constval += kid.constval

    async def compute(self, runt, path):
        if self.constval is not None:
            return self.constval

        targets = []
        for kid in self.kids:
            targets += await kid.compute(runt, path)

        return targets

class DerefProps(Value):
    async def compute(self, runt, path):
        valu = await toprim(await self.kids[0].compute(runt, path))
        if (exc := await s_stormtypes.typeerr(valu, str)) is not None:
            raise self.kids[0].addExcInfo(exc)
        return valu

class RelProp(PropName):
    pass

class Edit(Oper):
    pass

class EditParens(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        nodeadd = self.kids[0]
        assert isinstance(nodeadd, EditNodeAdd)

        formname = await nodeadd.kids[0].compute(runt, None)

        runt.layerConfirm(('node', 'add', formname))

        # create an isolated generator for the add vs edit
        if nodeadd.isRuntSafe(runt):

            # Luke, let the (node,path) tuples flow through you
            async for item in genr:
                yield item

            # isolated runtime stack...
            genr = s_common.agen()
            for oper in self.kids:
                genr = oper.run(runt, genr)

            async for item in genr:
                yield item

        else:

            # do a little genr-jig.
            async for node, path in genr:

                formname = await nodeadd.kids[0].compute(runt, path)
                form = runt.model.form(formname)

                yield node, path

                async def editgenr():
                    async for item in nodeadd.addFromPath(form, runt, path):
                        yield item

                fullgenr = editgenr()
                for oper in self.kids[1:]:
                    fullgenr = oper.run(runt, fullgenr)

                async for item in fullgenr:
                    yield item

class EditNodeAdd(Edit):

    def prepare(self):

        assert isinstance(self.kids[0], FormName)
        assert isinstance(self.kids[1], Const)

        self.oper = self.kids[1].value()
        self.excignore = (s_exc.BadTypeValu, ) if self.oper == '?=' else ()

    async def addFromPath(self, form, runt, path):
        '''
        Add a node using the context from path.

        NOTE: CALLER MUST CHECK PERMS
        '''
        vals = await self.kids[2].compute(runt, path)

        try:
            vals = await s_stormtypes.tostor(vals)

            async for valu in form.type.getTypeVals(vals):
                try:
                    newn = await runt.view.addNode(form.name, valu)
                except self.excignore:
                    pass
                else:
                    if newn is not None:
                        yield newn, runt.initPath(newn)

        except self.excignore:
            await asyncio.sleep(0)

        except s_exc.BadTypeValu as e:
            raise self.kids[2].addExcInfo(e)

    async def run(self, runt, genr):

        # the behavior here is a bit complicated...

        # single value add (runtime computed per node )
        # In the cases below, $hehe is input to the storm runtime vars.
        # case 1: [ foo:bar="lols" ]
        # case 2: [ foo:bar=$hehe ]
        # case 2: [ foo:bar=$lib.func(20, $hehe) ]
        # case 3: ($foo, $bar) = $hehe [ foo:bar=($foo, $bar) ]

        # iterative add ( node add is executed once per inbound node )
        # case 1: <query> [ foo:bar=(:baz, 20) ]
        # case 2: <query> [ foo:bar=($node, 20) ]
        # case 2: <query> $blah=:baz [ foo:bar=($blah, 20) ]

        self.reqNotReadOnly(runt)

        runtsafe = self.isRuntSafe(runt)

        async def feedfunc():

            if not runtsafe:

                async for node, path in genr:

                    # must reach back first to trigger sudo / etc
                    name = await self.kids[0].compute(runt, path)
                    formname = await tostr(name)
                    runt.layerConfirm(('node', 'add', formname))

                    form = runt.model.form(formname)
                    if form is None:
                        if (exc := await s_stormtypes.typeerr(name, str)) is None:
                            exc = s_exc.NoSuchForm.init(formname)

                        raise self.kids[0].addExcInfo(exc)

                    # must use/resolve all variables from path before yield
                    async for item in self.addFromPath(form, runt, path):
                        yield item

                    yield node, path
                    await asyncio.sleep(0)

            else:

                name = await self.kids[0].compute(runt, None)
                formname = await tostr(name)
                runt.layerConfirm(('node', 'add', formname))

                form = runt.model.form(formname)
                if form is None:
                    if (exc := await s_stormtypes.typeerr(name, str)) is None:
                        exc = s_exc.NoSuchForm.init(formname)

                    raise self.kids[0].addExcInfo(exc)

                valu = await self.kids[2].compute(runt, None)
                valu = await s_stormtypes.tostor(valu)

                try:
                    async for valu in form.type.getTypeVals(valu):
                        try:
                            node = await runt.view.addNode(formname, valu)
                        except self.excignore:
                            continue

                        if node is not None:
                            yield node, runt.initPath(node)
                        await asyncio.sleep(0)

                except self.excignore:
                    await asyncio.sleep(0)

                except s_exc.BadTypeValu as e:
                    raise self.kids[2].addExcInfo(e)

        if runtsafe:
            async for node, path in genr:
                yield node, path

        async with contextlib.aclosing(s_base.schedGenr(feedfunc())) as agen:
            async for item in agen:
                yield item

class CondSetOper(Oper):
    def __init__(self, astinfo, kids, errok=False):
        Value.__init__(self, astinfo, kids=kids)
        self.errok = errok

    def prepare(self):
        self.isconst = False
        if isinstance(self.kids[0], Const):
            self.isconst = True
            self.valu = COND_EDIT_SET.get(self.kids[0].value())

    async def compute(self, runt, path):
        if self.isconst:
            return self.valu

        valu = await self.kids[0].compute(runt, path)
        if (retn := COND_EDIT_SET.get(valu)) is not None:
            return retn

        mesg = f'Invalid conditional set operator ({valu}).'
        exc = s_exc.StormRuntimeError(mesg=mesg)
        raise self.addExcInfo(exc)

async def getUnkValu(atype):
    '''
    Return the type's "unknown" sentinel (what it norms ``?`` to), or None when
    the type has no such value. Used so *min/*max treat an unknown end as absent
    rather than comparing its near-maxint storage value.

    Memoized on the type since it is constant for one, and a type belongs to a
    model. Norming per edit is not free, and for a type with no unknown value it
    means constructing and catching a BadTypeValu on every node.
    '''
    unkv = getattr(atype, '_storm_unkvalu', s_common.novalu)
    if unkv is s_common.novalu:
        try:
            unkv = (await atype.norm('?'))[0]
        except (s_exc.BadTypeValu, s_exc.NoSuchFunc):
            unkv = None

        atype._storm_unkvalu = unkv

    return unkv

async def condCombine(atype, oper, oldv, newv, ctor):
    '''
    Combine the current and new values for a *min/*max conditional set oper.
    An unknown sentinel on either side is treated as absent, which reproduces
    the asymmetry in Ival.merge: an unknown end is replaced by a real value, and
    an incoming unknown never overwrites one.

    Both values must be in the shape the type's comparator expects: a typed
    value for a poly type, the stored value otherwise. The ctor comes from
    reqCondCombine so the comparator is resolved once per node rather than twice.
    '''
    # nothing to compare against, and no reason to norm the unknown sentinel
    if oldv is None:
        return newv

    unkv = await getUnkValu(atype)

    if oldv == unkv:
        return newv

    if newv == unkv:
        return oldv

    # a poly comparator answers False for a stored member type it built no comparison
    # for, which is indistinguishable from a real "not greater". Poly.getCmprCtor
    # builds one per member type that accepts THIS right hand value, so asking the
    # stored type whether it supports '>' at all is the wrong question -- a type which
    # does, but cannot take this value, still lands on that ambiguous False. Ask the
    # same question the comparator does, and reject the pair instead, so it behaves
    # the same in both directions and stays suppressible with the try oper rather
    # than silently replacing a value.
    if atype.ispoly:
        tctor = atype.modl.reqType(oldv[0]).getCmprCtor('>')
        if tctor is None:
            mesg = f'The *min and *max edit operators require a comparable type, the stored {oldv[0]} value is not.'
            raise s_exc.BadTypeValu(mesg=mesg, name=atype.name)

        try:
            await tctor(newv[1])
        except s_exc.BadTypeValu:
            mesg = f'The *min and *max edit operators cannot compare a stored {oldv[0]} value with a {newv[0]} value.'
            raise s_exc.BadTypeValu(mesg=mesg, name=atype.name) from None

    # compare through the type rather than with the python opers. storage order
    # is not compare order for every comparable type (hugenum stores a decimal
    # string) and a poly value must be compared by its concrete member type. the
    # ctor takes a bare right hand side, while the returned cmpr takes the left
    # hand side in stored shape.
    cmpr = await ctor(newv[1] if atype.ispoly else newv)

    if await cmpr(oldv):
        return oldv if oper == SET_MAX else newv

    return newv if oper == SET_MAX else oldv

def reqCondCombine(oper, atype, name, extra):
    '''
    Return the type's greater-than ctor for a *min/*max oper, or None when the
    oper does not combine. Raises when the oper cannot work on the type.
    '''
    if oper not in COND_EDIT_COMBINE:
        return None

    if (ctor := atype.getCmprCtor('>')) is None:
        mesg = f'The *min and *max edit operators require a comparable type, {name} is not.'
        raise extra(s_exc.BadArg(mesg=mesg, name=name))

    return ctor

class EditCondPropSet(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        excignore = (s_exc.BadTypeValu,) if self.kids[1].errok else ()
        rval = self.kids[2]

        async for node, path in genr:

            propname = await self.kids[0].compute(runt, path)
            name = await tostr(propname)

            prop = node.form.reqProp(name, extra=self.kids[0].addExcInfo)

            oper = await self.kids[1].compute(runt, path)

            oldv = node.get(name)

            if oper == SET_NEVER or (oper == SET_UNSET and oldv is not None):
                yield node, path
                await asyncio.sleep(0)
                continue

            # resolved ahead of the value so a prop whose type cannot be ordered is
            # reported even when the value would not norm either: the try oper is for
            # bad data, not for a prop the oper cannot work on.
            ctor = reqCondCombine(oper, prop.type, prop.full, self.kids[1].addExcInfo)

            if not node.form.isrunt:
                # runt node property permissions are enforced by the callback
                runt.confirmPropSet(prop)

            try:
                valu = await rval.compute(runt, path)
                valu = await s_stormtypes.tostor(valu)

                doset = True
                norminfo = None

                if oper in COND_EDIT_COMBINE:
                    valu, norminfo = await prop.type.norm(valu)
                    # when the value already on the node wins there is nothing to
                    # set, and its norminfo is not ours to reconstruct
                    doset = await condCombine(prop.type, oper, oldv, valu, ctor) == valu

                    # the oper has decided, so do not let the editor merge on top of
                    # it. a type carrying ismin/ismax would otherwise apply its own
                    # extreme and could invert the one asked for. the virt store
                    # paths clear this for the same reason.
                    norminfo['merge'] = False

                if doset:
                    await node.set(name, valu, norminfo=norminfo)

            except excignore:
                pass

            except s_exc.BadTypeValu as e:
                raise rval.addExcInfo(e)

            yield node, path

            await asyncio.sleep(0)

class EditVirtCondPropSet(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        excignore = (s_exc.BadTypeValu,) if self.kids[2].errok else ()
        rval = self.kids[3]

        async for node, path in genr:

            propname = await self.kids[0].compute(runt, path)
            name = await tostr(propname)

            prop = node.form.reqProp(name, extra=self.kids[0].addExcInfo)

            virt = await self.kids[1].compute(runt, path)
            oper = await self.kids[2].compute(runt, path)

            oldv, oldvirts = node.getWithVirts(name)

            vtype = prop.type.getVirtType(virt)

            # let the node resolve the getter, since it holds the storage tuple the
            # getters expect and the shape differs by virt
            oldvirt = node.get(f'{name}.{virt}')

            if oper == SET_NEVER or (oper == SET_UNSET and oldvirt is not None
                                     and oldvirt != await getUnkValu(vtype)):
                yield node, path
                await asyncio.sleep(0)
                continue

            # resolved ahead of the value so a prop whose type cannot be ordered is
            # reported even when the value would not norm either: the try oper is for
            # bad data, not for a prop the oper cannot work on.
            ctor = reqCondCombine(oper, vtype, f'{prop.full}.{virt}', self.kids[2].addExcInfo)

            if not node.form.isrunt:
                # runt node property permissions are enforced by the callback
                runt.confirmPropSet(prop)

            try:
                valu = await rval.compute(runt, path)
                valu = await s_stormtypes.tostor(valu)

                doset = True
                if oper in COND_EDIT_COMBINE:
                    # compare with a normed copy but hand normVirt the original, so
                    # the virt store path sees exactly what a plain set gives it
                    normv, _ = await vtype.norm(valu)
                    doset = await condCombine(vtype, oper, oldvirt, normv, ctor) == normv

                if doset:
                    newv, norminfo = await prop.type.normVirt(virt, oldv, valu, oldvirts=oldvirts)
                    if oper in COND_EDIT_COMBINE:
                        # the oper picked this value; do not let the editor merge over
                        # it. only the combining opers need that -- the rest decide
                        # whether the set happens, so they must land where a plain set
                        # would rather than diverge from it.
                        norminfo['merge'] = False

                    await node.set(name, newv, norminfo=norminfo)

            except excignore:
                pass

            except s_exc.BadTypeValu as e:
                raise rval.addExcInfo(e)

            yield node, path

            await asyncio.sleep(0)

class EditVirtPropSet(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        oper = await self.kids[2].compute(runt, None)
        excignore = (s_exc.BadTypeValu,) if oper in ('?=', '?+=', '?-=') else ()

        rval = self.kids[3]

        async for node, path in genr:

            propname = await self.kids[0].compute(runt, path)
            name = await tostr(propname)

            prop = node.form.reqProp(name, extra=self.kids[0].addExcInfo)

            if not node.form.isrunt:
                # runt node property permissions are enforced by the callback
                runt.confirmPropSet(prop)

            virt = await self.kids[1].compute(runt, path)

            try:
                oldv, oldvirts = node.getWithVirts(name)
                valu = await rval.compute(runt, path)
                valu = await s_stormtypes.tostor(valu)
                newv, norminfo = await prop.type.normVirt(virt, oldv, valu, oldvirts=oldvirts)

                await node.set(name, newv, norminfo=norminfo)
            except excignore:
                pass

            except s_exc.BadTypeValu as e:
                raise rval.addExcInfo(e)

            yield node, path
            await asyncio.sleep(0)

class EditPropSet(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        oper = await self.kids[1].compute(runt, None)
        excignore = (s_exc.BadTypeValu,) if oper in ('?=', '?+=', '?-=') else ()

        isadd = oper in ('+=', '?+=')
        issub = oper in ('-=', '?-=')
        rval = self.kids[2]
        expand = True

        async for node, path in genr:

            propname = await self.kids[0].compute(runt, path)
            name = await tostr(propname)
            virt = None
            if '.' in name:
                # $p = "seen.min" [$p=now]
                name, virt = name.split('.', 1)

            prop = node.form.props.get(name)
            if prop is None:
                if (exc := await s_stormtypes.typeerr(propname, str)) is None:
                    mesg = f'No property named {name} on form {node.form.name}.'
                    exc = s_exc.NoSuchProp(mesg=mesg, name=name, form=node.form.name)

                raise self.kids[0].addExcInfo(exc)

            if not node.form.isrunt:
                # runt node property permissions are enforced by the callback
                runt.confirmPropSet(prop)

            isarray = prop.type.isarray
            norminfo = None

            try:

                if isarray and isinstance(rval, SubQuery):
                    valu = await rval.compute_array(runt, path)
                    expand = False

                else:
                    valu = await rval.compute(runt, path)

                valu = await s_stormtypes.tostor(valu)

                if isadd or issub:

                    if not isarray:
                        mesg = f'Property set using ({oper}) is only valid on arrays.'
                        exc = s_exc.StormRuntimeError(mesg=mesg)
                        raise self.kids[0].addExcInfo(exc)

                    arry = node.get(name)
                    if arry is None:
                        arry = ()

                    # make arry mutable
                    arry = list(arry)

                    if expand:
                        valu = (valu,)

                    newinfos = {}
                    if isadd:
                        for v in valu:
                            norm, info = await prop.type.arraytype.norm(v, opts=runt.view.normopts)
                            arry.append(norm)
                            newinfos[norm] = info

                    else:
                        assert issub
                        # we cant remove something we cant norm...
                        # but that also means it can't be in the array so...
                        for v in valu:
                            norm, info = await prop.type.arraytype.norm(v, opts=runt.view.normopts)
                            try:
                                arry.remove(norm)
                            except ValueError:
                                pass

                    valu, norminfo = await prop.type.norm(arry, opts={'view': runt.view, 'newinfos': newinfos})

                if node.form.isrunt:
                    await node.set(name, valu)
                else:
                    async with runt.view.getNodeEditor(node, runt=runt) as protonode:
                        if virt is not None:
                            oldv, oldvirts = node.getWithVirts(name)
                            valu, norminfo = await prop.type.normVirt(virt, oldv, valu, oldvirts=oldvirts)
                        await protonode.set(name, valu, norminfo=norminfo)

            except excignore:
                pass

            except (s_exc.BadTypeValu, s_exc.NoSuchVirt) as e:
                raise rval.addExcInfo(e)

            yield node, path

            await asyncio.sleep(0)

class EditPropSetMulti(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        rval = self.kids[2]
        oper = await self.kids[1].compute(runt, None)

        isadd = '+' in oper
        excignore = (s_exc.BadTypeValu,) if '?' in oper else ()

        async for node, path in genr:

            propname = await self.kids[0].compute(runt, path)
            name = await tostr(propname)

            prop = node.form.props.get(name)
            if prop is None:
                if (exc := await s_stormtypes.typeerr(propname, str)) is None:
                    exc = s_exc.NoSuchProp.init(f'{node.form.name}:{name}')

                raise self.kids[0].addExcInfo(exc)

            runt.confirmPropSet(prop)

            if not prop.type.isarray:
                mesg = f'Property set using ({oper}) is only valid on arrays.'
                exc = s_exc.StormRuntimeError(mesg=mesg)
                raise self.kids[0].addExcInfo(exc)

            if isinstance(rval, SubQuery):
                valu = await rval.compute_array(runt, path)
            else:
                valu = await rval.compute(runt, path)

            if valu is None:
                yield node, path
                await asyncio.sleep(0)
                continue

            atyp = prop.type.arraytype
            valu = await s_stormtypes.tostor(valu)

            if (arry := node.get(name)) is None:
                arry = ()

            arry = list(arry)

            try:
                newinfos = {}
                for item in valu:
                    await asyncio.sleep(0)

                    try:
                        norm, info = await atyp.norm(item, opts=runt.view.normopts)
                    except excignore:
                        continue
                    except s_exc.BadTypeValu as e:
                        raise rval.addExcInfo(e)

                    if isadd:
                        arry.append(norm)
                        newinfos[norm] = info
                    else:
                        try:
                            arry.remove(norm)
                        except ValueError:
                            pass

                valu, norminfo = await prop.type.norm(arry, opts={'view': runt.view, 'newinfos': newinfos})

            except TypeError:
                styp = await s_stormtypes.totype(valu, basetypes=True)
                mesg = f"'{styp}' object is not iterable: {s_common.trimText(repr(valu))}"
                raise rval.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, type=styp)) from None

            await node.set(name, valu, norminfo=norminfo)

            yield node, path
            await asyncio.sleep(0)

class EditPropDel(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        async for node, path in genr:
            propname = await self.kids[0].compute(runt, path)
            name = await tostr(propname)

            prop = node.form.props.get(name)
            if prop is None:
                if (exc := await s_stormtypes.typeerr(propname, str)) is None:
                    mesg = f'No property named {name}.'
                    exc = s_exc.NoSuchProp(mesg=mesg, name=name, form=node.form.name)

                raise self.kids[0].addExcInfo(exc)

            runt.confirmPropDel(prop)

            await node.pop(name)

            yield node, path

            await asyncio.sleep(0)

class N1Walk(Oper):

    def __init__(self, astinfo, kids=(), isjoin=False, reverse=False):
        Oper.__init__(self, astinfo, kids=kids)
        self.isjoin = isjoin
        self.reverse = reverse

    def repr(self):
        return f'{self.__class__.__name__}: {self.kids}, isjoin={self.isjoin}'

    async def walkNodeEdges(self, runt, node, verb=None):
        async for verb, nid in node.iterEdgesN1(verb=verb):
            walknode = await runt.view.getNodeByNid(nid)
            if walknode is not None:
                yield verb, walknode

    def getDestCover(self, runt, destforms):
        '''
        Return the set of forms the destinations match outright, and a dict of form name to the props a
        node of that form must have for them to match.
        '''
        forms = set()
        formprops = collections.defaultdict(dict)

        for destform in destforms:
            prop = runt.model.prop(destform)
            if prop is not None:
                # a form or prop name also matches the forms which inherit from it
                if prop.isform:
                    forms.update(runt.model.getChildForms(destform))
                else:
                    for cprop in runt.model.getChildProps(prop):
                        formprops[cprop.form.name][cprop.name] = cprop
                continue

            formlist = runt.model.reqFormsByLook(destform, extra=self.kids[0].addExcInfo)
            forms.update(formlist)

        return forms, formprops

    def buildfilter(self, runt, destforms, cmpr, cover=None):
        '''
        Return a filter for walked nodes which match the destinations, given their cover when the caller has it.
        '''
        if '*' in destforms:
            if cmpr is not None:
                mesg = 'Wild card walk operations do not support comparison.'
                raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

            return False

        if cover is None:
            cover = self.getDestCover(runt, destforms)

        forms, formprops = cover

        if cmpr is None:
            async def destfilt(node, path, cmprvalu):
                if node.form.full in forms:
                    return True

                props = formprops.get(node.form.full)
                if props is not None:
                    for prop in props:
                        if node.get(prop) is not None:
                            return True

                return False

            return destfilt

        async def destfilt(node, path, cmprvalu):

            if node.form.full in forms:
                return await node.form.type.cmpr(node.ndef[1], cmpr, cmprvalu)

            props = formprops.get(node.form.full)
            if props is not None:
                for name, prop in props.items():
                    if (propvalu := node.get(name)) is not None:
                        if prop.type.ispoly:
                            if await runt.model.type(propvalu[0]).cmpr(propvalu[1], cmpr, cmprvalu):
                                return True

                        elif await prop.type.cmpr(propvalu, cmpr, cmprvalu):
                            return True

            return False

        return destfilt

    def buildselectors(self, runt, destforms, cmpr):
        '''
        Return a function giving, for the form of a walked node which passed the destination filter, a
        (selector, candidates) tuple: the selector when the form settles it, else None and the (selector,
        destfilt) candidates to try in order. Destinations apply forms deepest first, so the node's own
        form and then its nearest parent, then interfaces in the order given.
        '''
        if '*' in destforms:
            return None

        forms = []
        ifaces = []
        others = []

        for destform in destforms:

            cover = self.getDestCover(runt, (destform,))
            if (selector := getSelector(runt.model, destform)) is None:
                others.append(cover)
                continue

            item = (selector, cover, self.buildfilter(runt, (destform,), cmpr, cover=cover))
            if selector[0] == 'interface':
                ifaces.append(item)
                continue

            forms.append(item)

        if not forms and not ifaces:
            return None

        forms.sort(key=lambda item: len(runt.model.form(item[0][1]).formtypes), reverse=True)
        dests = forms + ifaces

        plans = {}

        def getPlan(form):

            plan = []
            for selector, (fset, fprops), destfilt in dests:

                if form in fset:
                    if cmpr is None:
                        plan.append((selector, None))
                        break

                    plan.append((selector, destfilt))

                elif form in fprops:
                    plan.append((selector, destfilt))

            if not plan:
                return (None, None)

            if plan[0][1] is None:
                return (plan[0][0], None)

            # the node passed the walk filter, so one candidate matched unless a selector-less name did
            if len(set(item[0] for item in plan)) == 1:
                if not any(form in fset or form in fprops for fset, fprops in others):
                    return (plan[0][0], None)

            return (None, plan)

        def getFormPlan(form):
            if (plan := plans.get(form)) is None:
                plan = plans[form] = getPlan(form)

            return plan

        return getFormPlan

    async def run(self, runt, genr):

        cmpr = None
        cmprvalu = None
        destfilt = None
        selplan = None

        if len(self.kids) == 4:
            cmpr = await self.kids[2].compute(runt, None)

        async for node, path in genr:

            if self.isjoin:
                yield node, path

            verbs = await self.kids[0].compute(runt, path)
            verbs = await s_stormtypes.toprim(verbs)

            if not isinstance(verbs, (str, list, tuple)):
                mesg = f'walk operation expected a string or list.  got: {verbs!r}.'
                raise self.kids[0].addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

            if isinstance(verbs, str):
                verbs = (verbs,)

            if cmpr is not None:
                cmprvalu = await self.kids[3].compute(runt, path)

            if destfilt is None or not self.kids[1].isconst:
                dest = await self.kids[1].compute(runt, path)
                dest = await s_stormtypes.toprim(dest)

                if isinstance(dest, (tuple, list)):
                    dest = [await s_stormtypes.tostr(form) for form in dest]
                else:
                    dest = (await s_stormtypes.tostr(dest),)

                destfilt = self.buildfilter(runt, dest, cmpr)

                if runt.doselector:
                    selplan = self.buildselectors(runt, dest, cmpr)

            for verb in verbs:

                verb = await s_stormtypes.tostr(verb)

                if verb == '*':
                    verb = None

                async for verbname, walknode in self.walkNodeEdges(runt, node, verb=verb):

                    if destfilt and not await destfilt(walknode, path, cmprvalu):
                        continue

                    link = {'type': 'edge', 'verb': verbname}
                    if self.reverse:
                        link['reverse'] = True

                    walkp = path.fork(walknode, link)
                    if selplan is not None:
                        selector, cands = selplan(walknode.form.full)
                        if cands is not None:
                            for candsel, candfilt in cands:
                                if candfilt is None or await candfilt(walknode, path, cmprvalu):
                                    selector = candsel
                                    break

                        if selector is not None:
                            walkp.selector = selector

                    yield walknode, walkp

class N2Walk(N1Walk):

    def __init__(self, astinfo, kids=(), isjoin=False):
        N1Walk.__init__(self, astinfo, kids=kids, isjoin=isjoin, reverse=True)

    async def walkNodeEdges(self, runt, node, verb=None):
        async for verb, nid in node.iterEdgesN2(verb=verb):
            walknode = await runt.view.getNodeByNid(nid)
            if walknode is not None:
                yield verb, walknode

class EditEdgeAdd(Edit):

    def __init__(self, astinfo, kids=(), n2=False):
        Edit.__init__(self, astinfo, kids=kids)
        self.n2 = n2

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        constverb = False
        if self.kids[0].isconst:
            constverb = True
            verb = await tostr(await self.kids[0].compute(runt, None))
            runt.layerConfirm(('node', 'edge', 'add', verb))
        else:
            hits = set()
            def allowed(x):
                if x in hits:
                    return

                runt.layerConfirm(('node', 'edge', 'add', x))
                hits.add(x)

        isvar = False
        vkid = self.kids[1]

        if not isinstance(vkid, SubQuery):
            isvar = True
        else:
            query = vkid.kids[0]

        async for node, path in genr:

            if node.form.isrunt:
                mesg = f'Edges cannot be used with runt nodes: {node.form.full}'
                raise self.addExcInfo(s_exc.IsRuntForm(mesg=mesg, form=node.form.full))

            if not constverb:
                verb = await tostr(await self.kids[0].compute(runt, path))
                allowed(verb)

            if isvar:
                valu = await vkid.compute(runt, path)
                async with contextlib.aclosing(self.yieldFromValu(runt, valu, vkid)) as agen:
                    if self.n2:
                        nid = node.nid
                        form = node.form.name
                        async for subn in agen:
                            await subn.addEdge(verb, nid, n2form=form, extra=self.addExcInfo)
                    else:
                        async with node.view.getEditor() as editor:
                            proto = editor.loadNode(node)
                            async for subn in agen:
                                if subn.form.isrunt:
                                    mesg = f'Edges cannot be used with runt nodes: {subn.form.full}'
                                    raise self.addExcInfo(s_exc.IsRuntForm(mesg=mesg, form=subn.form.full))

                                await proto.addEdge(verb, subn.nid, n2form=subn.form.name)
                                await asyncio.sleep(0)

            else:
                async with runt.getSubRuntime(query) as subr:
                    if self.n2:
                        nid = node.nid
                        form = node.form.name
                        async for subn, subp in subr.execute():
                            await subn.addEdge(verb, nid, n2form=form, extra=self.addExcInfo)
                    else:
                        async with node.view.getEditor() as editor:
                            proto = editor.loadNode(node)
                            async for subn, subp in subr.execute():
                                if subn.form.isrunt:
                                    mesg = f'Edges cannot be used with runt nodes: {subn.form.full}'
                                    raise self.addExcInfo(s_exc.IsRuntForm(mesg=mesg, form=subn.form.full))

                                await proto.addEdge(verb, subn.nid, n2form=subn.form.name)
                                await asyncio.sleep(0)

            yield node, path

class EditEdgeDel(Edit):

    def __init__(self, astinfo, kids=(), n2=False):
        Edit.__init__(self, astinfo, kids=kids)
        self.n2 = n2

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        isvar = False
        vkid = self.kids[1]

        if not isinstance(vkid, SubQuery):
            isvar = True
        else:
            query = vkid.kids[0]

        constverb = False
        if self.kids[0].isconst:
            constverb = True
            verb = await tostr(await self.kids[0].compute(runt, None))
            runt.layerConfirm(('node', 'edge', 'del', verb))
        else:
            hits = set()
            def allowed(x):
                if x in hits:
                    return

                runt.layerConfirm(('node', 'edge', 'del', x))
                hits.add(x)

        async for node, path in genr:

            if node.form.isrunt:
                mesg = f'Edges cannot be used with runt nodes: {node.form.full}'
                raise self.addExcInfo(s_exc.IsRuntForm(mesg=mesg, form=node.form.full))

            if not constverb:
                verb = await tostr(await self.kids[0].compute(runt, path))
                allowed(verb)

            if isvar:
                valu = await vkid.compute(runt, path)
                async with contextlib.aclosing(self.yieldFromValu(runt, valu, vkid)) as agen:
                    if self.n2:
                        nid = node.nid
                        async for subn in agen:
                            await subn.delEdge(verb, nid, extra=self.addExcInfo)
                    else:
                        async with node.view.getEditor() as editor:
                            proto = editor.loadNode(node)
                            async for subn in agen:
                                if subn.form.isrunt:
                                    mesg = f'Edges cannot be used with runt nodes: {subn.form.full}'
                                    raise self.addExcInfo(s_exc.IsRuntForm(mesg=mesg, form=subn.form.full))

                                await proto.delEdge(verb, subn.nid)
                                await asyncio.sleep(0)

            else:
                async with runt.getSubRuntime(query) as subr:
                    if self.n2:
                        nid = node.nid
                        async for subn, subp in subr.execute():
                            await subn.delEdge(verb, nid, extra=self.addExcInfo)
                    else:
                        async with node.view.getEditor() as editor:
                            proto = editor.loadNode(node)
                            async for subn, subp in subr.execute():
                                if subn.form.isrunt:
                                    mesg = f'Edges cannot be used with runt nodes: {subn.form.full}'
                                    raise self.addExcInfo(s_exc.IsRuntForm(mesg=mesg, form=subn.form.full))

                                await proto.delEdge(verb, subn.nid)
                                await asyncio.sleep(0)

            yield node, path

class EditTagAdd(Edit):

    def __init__(self, astinfo, kids=(), istry=False):
        Edit.__init__(self, astinfo, kids=kids)
        self.excignore = ()
        if istry:
            self.excignore = (s_exc.BadTypeValu,)

        self.tryset_ignore = ()
        if len(self.kids) == 3 and self.kids[1].value() == '?=':
            self.tryset_ignore = (s_exc.BadTypeValu,)

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        namekid = self.kids[0]

        valukid = None
        if len(self.kids) == 3:
            valukid = self.kids[2]

        valu = (None, None, None)
        norminfo = None

        async for node, path in genr:

            try:
                names = await namekid.computeTagArray(runt, path, excignore=self.excignore)
            except self.excignore:
                yield node, path
                await asyncio.sleep(0)
                continue

            if node.form.isrunt:
                raise s_exc.IsRuntForm(mesg='Cannot add tags to runt nodes.', form=node.form.full, tag=names[0])

            for name in names:
                parts = name.split('.')
                runt.layerConfirm(('node', 'tag', 'add', *parts))

            if valukid is not None:
                valu = await valukid.compute(runt, path)
                valu = await s_stormtypes.toprim(valu)
                try:
                    valu, norminfo = await runt.view.core.model.type('ival').norm(valu)
                except self.tryset_ignore:
                    valu = (None, None, None)
                except self.excignore:
                    yield node, path
                    await asyncio.sleep(0)
                    continue
                except s_exc.BadTypeValu as e:
                    raise valukid.addExcInfo(e)

            async with node.view.getEditor() as editor:
                proto = editor.loadNode(node)
                for name in names:
                    try:
                        await proto.addTag(name, valu=valu, norminfo=norminfo)
                    except self.excignore:
                        pass
                    except s_exc.BadTypeValu as e:
                        raise namekid.addExcInfo(e)
                    await asyncio.sleep(0)

            yield node, path

            await asyncio.sleep(0)

class EditTagVirtSet(Edit):

    def __init__(self, astinfo, kids=(), istry=False):
        Edit.__init__(self, astinfo, kids=kids)
        self.excignore = ()
        if istry:
            self.excignore = (s_exc.BadTypeValu,)

        self.tryset_ignore = ()
        if self.kids[2].value() == '?=':
            self.tryset_ignore = (s_exc.BadTypeValu,)

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        namekid = self.kids[0]
        virtkid = self.kids[1]
        valukid = self.kids[3]

        ival = runt.model.type('ival')

        async for node, path in genr:

            try:
                names = await namekid.computeTagArray(runt, path, excignore=self.excignore)
            except self.excignore:
                yield node, path
                await asyncio.sleep(0)
                continue

            if node.form.isrunt:
                raise s_exc.IsRuntForm(mesg='Cannot add tags to runt nodes.', form=node.form.full, tag=names[0])

            for name in names:
                parts = name.split('.')
                runt.layerConfirm(('node', 'tag', 'add', *parts))

            valu = await valukid.compute(runt, path)
            valu = await s_stormtypes.toprim(valu)
            norminfo = None

            virt = await virtkid.compute(runt, path)

            async with node.view.getEditor() as editor:
                proto = editor.loadNode(node)
                for name in names:
                    await asyncio.sleep(0)

                    try:
                        # a tag with no timestamps reads as (None, None, None), which the
                        # virt store path cannot compare against
                        oldv = node.getTag(name)
                        if oldv is not None and oldv[0] is None:
                            oldv = None

                        newv, norminfo = await ival.normVirt(virt, oldv, valu)
                    except self.tryset_ignore:
                        newv = (None, None, None)
                    except self.excignore:
                        continue
                    except s_exc.BadTypeValu as e:
                        raise valukid.addExcInfo(e)

                    try:
                        await node.addTag(name, valu=newv, norminfo=norminfo)
                    except self.excignore:
                        pass
                    except s_exc.BadTypeValu as e:  # pragma: no cover
                        raise namekid.addExcInfo(e)

            yield node, path
            await asyncio.sleep(0)

class EditTagVirtCondSet(Edit):
    '''
    A tag timestamp virt set through a conditional oper, e.g.
    ``+?#(foo.published).min*min=$created``.
    '''
    def __init__(self, astinfo, kids=(), istry=False):
        Edit.__init__(self, astinfo, kids=kids)
        self.excignore = ()
        if istry:
            self.excignore = (s_exc.BadTypeValu,)

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        namekid = self.kids[0]
        virtkid = self.kids[1]
        operkid = self.kids[2]
        valukid = self.kids[3]

        tryset_ignore = (s_exc.BadTypeValu,) if operkid.errok else ()

        ival = runt.model.type('ival')

        async for node, path in genr:

            try:
                names = await namekid.computeTagArray(runt, path, excignore=self.excignore)
            except self.excignore:
                yield node, path
                await asyncio.sleep(0)
                continue

            if node.form.isrunt:
                raise s_exc.IsRuntForm(mesg='Cannot add tags to runt nodes.', form=node.form.full, tag=names[0])

            for name in names:
                parts = name.split('.')
                runt.layerConfirm(('node', 'tag', 'add', *parts))

            virt = await virtkid.compute(runt, path)
            oper = await operkid.compute(runt, path)

            vtype, vgetr = ival.getVirtInfo(virt)

            # the virt getters take a storage property tuple. a tag ival carries no
            # storvirts, so a virt derived from those (precision) reads as unset.

            # hoisted for the same reason as the prop paths, and because the ctor is
            # used once per tag name below
            ctor = reqCondCombine(oper, vtype, f'tag timestamp virt {virt}', operkid.addExcInfo)

            if oper == SET_NEVER:
                yield node, path
                await asyncio.sleep(0)
                continue

            valu = await valukid.compute(runt, path)
            valu = await s_stormtypes.toprim(valu)

            async with node.view.getEditor() as editor:
                editor.loadNode(node)
                for name in names:
                    await asyncio.sleep(0)

                    # a tag with no timestamps reads as (None, None, None), which neither
                    # the comparison nor the virt store path can handle
                    oldv = node.getTag(name)
                    if oldv is not None and oldv[0] is None:
                        oldv = None

                    oldvirt = vgetr((oldv, None, None)) if oldv is not None else None

                    if oper == SET_UNSET and oldvirt is not None \
                            and oldvirt != await getUnkValu(vtype):
                        continue

                    try:
                        if oper in COND_EDIT_COMBINE:
                            # compare with a normed copy but hand normVirt the
                            # original, as a plain set would
                            normv, _ = await vtype.norm(valu)
                            if await condCombine(vtype, oper, oldvirt, normv, ctor) != normv:
                                continue

                        newv, norminfo = await ival.normVirt(virt, oldv, valu)
                        # the oper has decided; do not let the editor merge over it. the
                        # min/max/duration virt stores clear this themselves, precision does not.
                        if oper in COND_EDIT_COMBINE:
                            norminfo['merge'] = False

                    except tryset_ignore:
                        newv = (None, None, None)
                        norminfo = None
                    except self.excignore:
                        continue
                    except s_exc.BadTypeValu as e:
                        raise valukid.addExcInfo(e)

                    try:
                        await node.addTag(name, valu=newv, norminfo=norminfo)
                    except self.excignore:  # pragma: no cover
                        pass
                    except s_exc.BadTypeValu as e:
                        raise namekid.addExcInfo(e)

            yield node, path
            await asyncio.sleep(0)

class EditTagDel(Edit):

    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        async for node, path in genr:

            names = await self.kids[0].computeTagArray(runt, path, excignore=(s_exc.BadTypeValu, s_exc.BadTag))

            for name in names:

                parts = name.split('.')

                runt.layerConfirm(('node', 'tag', 'del', *parts))

                await node.delTag(name)

            yield node, path

            await asyncio.sleep(0)

class EditTagPropSet(Edit):
    '''
    [ +#foo.bar:baz=10 ]
    '''
    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        oper = await self.kids[1].compute(runt, None)
        excignore = s_exc.BadTypeValu if oper == '?=' else ()

        async for node, path in genr:

            tag, prop = await self.kids[0].compute(runt, path)

            valu = await self.kids[2].compute(runt, path)
            valu = await s_stormtypes.tostor(valu)

            tagparts = tag.split('.')

            # for now, use the tag add perms
            runt.layerConfirm(('node', 'tag', 'add', *tagparts))

            try:
                await node.setTagProp(tag, prop, valu)
            except excignore:
                pass
            except Exception as e:
                raise self.addExcInfo(e)

            yield node, path

            await asyncio.sleep(0)

class EditTagPropVirtSet(Edit):
    '''
    [ +#foo.bar:baz.precision=day ]
    '''
    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        oper = await self.kids[2].compute(runt, None)
        excignore = (s_exc.BadTypeValu,) if oper == '?=' else ()

        rval = self.kids[3]

        async for node, path in genr:

            tag, propname = await self.kids[0].compute(runt, path)

            prop = runt.model.reqTagProp(propname, extra=self.kids[0].addExcInfo)
            virt = await self.kids[1].compute(runt, path)

            # setting a tagprop virt is gated by the add perms for the tag it lives on
            runt.layerConfirm(('node', 'tag', 'add', *tag.split('.')))

            try:
                oldv, oldvirts = node.getTagPropWithVirts(tag, propname)
                valu = await rval.compute(runt, path)
                newv, norminfo = await prop.type.normVirt(virt, oldv, valu, oldvirts=oldvirts)

                await node.setTagProp(tag, propname, newv, norminfo=norminfo)
            except excignore:
                pass

            except s_exc.BadTypeValu as e:
                raise rval.addExcInfo(e)

            yield node, path
            await asyncio.sleep(0)

class EditTagPropDel(Edit):
    '''
    [ -#foo.bar:baz ]
    '''
    async def run(self, runt, genr):

        self.reqNotReadOnly(runt)

        async for node, path in genr:

            tag, prop = await self.kids[0].compute(runt, path)
            tagparts = tag.split('.')

            # removing a tagprop is gated by the del perms for the tag it lives on
            runt.layerConfirm(('node', 'tag', 'del', *tagparts))

            await node.delTagProp(tag, prop)

            yield node, path

            await asyncio.sleep(0)

class BreakOper(AstNode):

    async def run(self, runt, genr):

        # we must be a genr...
        for _ in ():
            yield _

        async for node, path in genr:
            raise self.addExcInfo(s_stormctrl.StormBreak(item=(node, path)))

        raise self.addExcInfo(s_stormctrl.StormBreak())

class ContinueOper(AstNode):

    async def run(self, runt, genr):

        # we must be a genr...
        for _ in ():
            yield _

        async for node, path in genr:
            raise self.addExcInfo(s_stormctrl.StormContinue(item=(node, path)))

        raise self.addExcInfo(s_stormctrl.StormContinue())

class IfClause(AstNode):
    pass

class IfStmt(Oper):

    def _hasAstClass(self, clss):

        clauses = self.kids

        if not isinstance(clauses[-1], IfClause):
            if clauses[-1].hasAstClass(clss):
                return True

            clauses = clauses[:-1]

        for clause in clauses:
            if clause.kids[1].hasAstClass(clss):
                return True

        return False

    def prepare(self):
        if isinstance(self.kids[-1], IfClause):
            self.elsequery = None
            self.clauses = self.kids
        else:
            self.elsequery = self.kids[-1]
            self.clauses = self.kids[:-1]

    async def _runtsafe_calc(self, runt):
        '''
        All conditions are runtsafe: figure out which clause wins
        '''
        for clause in self.clauses:
            expr, subq = clause.kids

            exprvalu = await expr.compute(runt, None)
            if await tobool(exprvalu):
                return subq
        else:
            return self.elsequery

    async def run(self, runt, genr):
        count = 0

        allcondsafe = all(clause.kids[0].isRuntSafe(runt) for clause in self.clauses)

        async for node, path in genr:
            count += 1

            for clause in self.clauses:
                expr, subq = clause.kids

                exprvalu = await expr.compute(runt, path)
                if await tobool(exprvalu):
                    break
            else:
                subq = self.elsequery

            if subq:
                assert isinstance(subq, SubQuery)

                async for item in subq.inline(runt, s_common.agen((node, path))):
                    yield item
            else:
                # If none of the if branches were executed and no else present, pass the stream through unaltered
                yield node, path

        if count != 0 or not allcondsafe:
            return

        # no nodes and a runt safe value should execute the winning clause once
        subq = await self._runtsafe_calc(runt)
        if subq:
            async for item in subq.inline(runt, s_common.agen()):
                yield item

class Return(Oper):

    async def run(self, runt, genr):

        # fake out a generator...
        for item in ():
            yield item  # pragma: no cover

        valu = None
        async for node, path in genr:
            if self.kids:
                valu = await self.kids[0].compute(runt, path)

            raise s_stormctrl.StormReturn(valu)

        # no items in pipeline... execute
        if self.isRuntSafe(runt):
            if self.kids:
                valu = await self.kids[0].compute(runt, None)
            raise s_stormctrl.StormReturn(valu)

class Emit(Oper):

    async def run(self, runt, genr):

        count = 0
        async for node, path in genr:
            count += 1
            try:
                await runt.emit(await self.kids[0].compute(runt, path))
            except s_exc.StormRuntimeError as e:
                raise self.addExcInfo(e)
            yield node, path

        # no items in pipeline and runtsafe. execute once.
        if count == 0 and self.isRuntSafe(runt):
            try:
                await runt.emit(await self.kids[0].compute(runt, None))
            except s_exc.StormRuntimeError as e:
                raise self.addExcInfo(e)

class Stop(Oper):

    async def run(self, runt, genr):
        for _ in (): yield _
        async for node, path in genr:
            raise self.addExcInfo(s_stormctrl.StormStop())
        raise self.addExcInfo(s_stormctrl.StormStop())

class FuncArgType(AstNode):
    '''
    Represents the "as <type>" annotation on a function or method argument.
    '''

    async def compute(self, runt, path):
        return await s_stormtypes.tostr(await self.kids[0].compute(runt, path))

class FuncArg(AstNode):
    '''
    Represents a single argument in a function or method definition.

    ( name, [type], [default] )
    '''

    def __init__(self, astinfo, kids=()):

        AstNode.__init__(self, astinfo, kids=kids)

        self.name = self.kids[0].value()

        self.typekid = None
        self.defvkid = None

        for kid in self.kids[1:]:
            if isinstance(kid, FuncArgType):
                self.typekid = kid
                continue

            self.defvkid = kid

    async def compute(self, runt, path):

        argtype = None
        if self.typekid is not None:
            argtype = await self.typekid.compute(runt, path)

        defv = s_common.novalu
        if self.defvkid is not None:
            defv = await self.defvkid.compute(runt, path)

            if s_stormtypes.ismutable(defv):
                exc = s_exc.StormRuntimeError(mesg='Mutable default parameter value not allowed')
                raise self.defvkid.addExcInfo(exc)

        return (self.name, argtype, defv)

class FuncArgs(AstNode):
    '''
    Represents the function arguments in a function definition
    '''

    async def compute(self, runt, path):
        return [await kid.compute(runt, path) for kid in self.kids]

class Function(AstNode):
    '''
    ( name, args, body )

    // use args/kwargs syntax
    function bar(x, v=$(30)) {
    }

    # we auto-detect the behavior of the target function

    # return a value
    function bar(x, y) { return ($(x + y)) }

    # a function that produces nodes
    function bar(x, y) { [ baz:faz=(x, y) ] }

    $foo = $bar(10, v=20)
    '''
    runtopaque = True

    def prepare(self):
        assert isinstance(self.kids[0], Const)
        self.name = self.kids[0].value()
        self.hasemit = self.hasAstClass(Emit)
        self.hasretn = self.hasAstClass(Return)

    def isRuntSafe(self, runt):
        return True

    async def run(self, runt, genr):
        argskid = self.kids[1]
        if not argskid.isRuntSafe(runt):
            exc = s_exc.StormRuntimeError(mesg='Non-runtsafe default parameter value not allowed')
            raise argskid.addExcInfo(exc)

        async def once():
            argdefs = await argskid.compute(runt, None)

            @s_stormtypes.stormfunc(readonly=True)
            async def realfunc(*args, **kwargs):
                return await self.callfunc(runt, argdefs, args, kwargs, realfunc._storm_funcpath)

            realfunc._storm_funcpath = self.name
            await runt.setVar(self.name, realfunc)

        count = 0

        async for node, path in genr:
            count += 1
            if count == 1:
                await once()

            yield node, path

        if count == 0:
            await once()

    def getRuntVars(self, runt):
        yield (self.kids[0].value(), True)

    def validate(self, runt):
        # var scope validation occurs in the sub-runtime
        pass

    async def castArgs(self, runt, argdefs, mergargs, funcpath):
        '''
        Enforce any "as <type>" annotations declared on the arguments.

        A (null) value is only allowed for an argument whose default is (null),
        so that an argument which is not optional always receives a valid value.
        '''
        for name, argtype, defv in argdefs:

            if argtype is None:
                continue

            valu = mergargs.get(name)
            if valu is None:

                if defv is None:
                    continue

                mesg = f'{funcpath}() parameter "{name}" requires a valid {argtype}, not (null).'
                raise self.kids[1].addExcInfo(s_exc.BadArg(mesg=mesg, name=name, type=argtype))

            mergargs[name] = await self.castArgValu(runt, funcpath, name, argtype, valu)

    async def castArgValu(self, runt, funcpath, name, argtype, valu):

        styp = runt.model.type(argtype)
        if styp is None:
            mesg = f'{funcpath}() parameter "{name}" declares unknown type {argtype}.'
            raise self.kids[1].addExcInfo(s_exc.NoSuchType(mesg=mesg, name=argtype))

        try:
            norm, info = await styp.norm(await s_stormtypes.tostor(valu))
        except s_exc.BadTypeValu as e:
            mesg = f'{funcpath}() parameter "{name}" requires a valid {argtype}: {e.get("mesg")}'
            raise self.kids[1].addExcInfo(s_exc.BadArg(mesg=mesg, name=name, type=argtype)) from e

        return styp.tostorm(norm, virts=info.get('virts'))

    async def callfunc(self, runt, argdefs, args, kwargs, funcpath, methctx=None):
        '''
        Execute a function call using the given runtime.

        The methctx is the context of a Storm class method call, which provides
        the $self and $super references within the method body. It is attached to
        the sub runtime which runs the body and is active only while it runs.

        The body runs in a sub runtime of runt, the runtime which declared the
        function, so variables resolve lexically through it and the body runs
        with its user and privileges.

        This function may return a value / generator / async generator
        '''
        mergargs = {}
        posnames = set()  # Positional argument names

        argcount = len(args) + len(kwargs)
        if argcount > len(argdefs):
            mesg = f'{funcpath}() takes {len(argdefs)} arguments but {argcount} were provided'
            raise self.kids[1].addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

        # Fill in the positional arguments
        for pos, argv in enumerate(args):
            name = argdefs[pos][0]
            mergargs[name] = argv
            posnames.add(name)

        # Merge in the rest from kwargs or the default values set at function definition
        for name, _, defv in argdefs[len(args):]:
            valu = kwargs.pop(name, s_common.novalu)
            if valu is s_common.novalu:
                if defv is s_common.novalu:
                    mesg = f'{funcpath}() missing required argument "{name}"'
                    raise self.kids[1].addExcInfo(s_exc.StormRuntimeError(mesg=mesg))
                valu = defv

            mergargs[name] = valu

        if kwargs:
            # Repeated kwargs are caught at parse time, so query either repeated a positional parameter, or
            # used a kwarg not defined.
            kwkeys = list(kwargs.keys())
            if kwkeys[0] in posnames:
                mesg = f'{funcpath}() got multiple values for parameter "{kwkeys[0]}"'
                raise self.kids[1].addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

            plural = 's' if len(kwargs) > 1 else ''
            names = ', '.join(f'"{k}"' for k in kwkeys)
            mesg = f'{funcpath}() got unexpected keyword argument{plural}: {names}'
            raise self.kids[1].addExcInfo(s_exc.StormRuntimeError(mesg=mesg))

        assert len(mergargs) == len(argdefs)

        await self.castArgs(runt, argdefs, mergargs, funcpath)

        opts = {'vars': mergargs}

        if (self.hasretn and not self.hasemit):
            async with runt.getSubRuntime(self.kids[2], opts=opts) as subr:

                # inform the sub runtime to use function scope rules
                subr.funcscope = True

                if methctx is not None:
                    methctx.activate(subr)

                try:
                    await asyncio.sleep(0)
                    async for item in subr.execute():
                        await asyncio.sleep(0)

                    return None
                except s_stormctrl.StormReturn as e:
                    return e.item
                except s_stormctrl.StormLoopCtrl as e:
                    mesg = f'function {self.name} - Loop control statement "{e.statement}" used outside of a loop.'
                    raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, function=self.name,
                                                                  statement=e.statement)) from e
                except s_stormctrl.StormGenrCtrl as e:
                    mesg = f'function {self.name} - Generator control statement "{e.statement}" used outside of a generator function.'
                    raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, function=self.name,
                                                                  statement=e.statement)) from e
                finally:
                    if methctx is not None:
                        methctx.active = False

        async def genr():
            async with runt.getSubRuntime(self.kids[2], opts=opts) as subr:
                # inform the sub runtime to use function scope rules
                subr.funcscope = True

                # a generator method may be created while the instance is live
                # and iterated after it is finalized, so the body is guarded here.
                if methctx is not None:
                    methctx.activate(subr)

                try:
                    if self.hasemit:
                        await asyncio.sleep(0)
                        async with contextlib.aclosing(await subr.emitter()) as agen:
                            async for item in agen:
                                yield item
                                await asyncio.sleep(0)
                    else:
                        await asyncio.sleep(0)
                        async with contextlib.aclosing(subr.execute()) as agen:
                            async for node, path in agen:
                                yield node, path
                except s_stormctrl.StormStop:
                    return
                except s_stormctrl.StormLoopCtrl as e:
                    mesg = f'function {self.name} - Loop control statement "{e.statement}" used outside of a loop.'
                    raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, function=self.name,
                                                                  statement=e.statement)) from e
                finally:
                    if methctx is not None:
                        methctx.active = False

        return genr()

class Method(Function):
    '''
    ( name, args, body )

    A method declared within a Storm class definition. A method is bound to an
    instance by the class which declares it rather than being bound into the
    enclosing variable scope the way a function is.

    class Foo {
        method bar(x as int) { return($x) }
    }
    '''
    def prepare(self):

        Function.prepare(self)

        # __storm_init() and __storm_fini() are built-in methods invoked by the
        # runtime, so they always run to completion rather than being classified
        # as node yielding generator functions when they declare no return() value.
        if self.name in s_const.STORM_BUILTIN_METHODS:
            self.hasretn = True
            self.hasemit = False

class ClassExtends(AstNode):
    '''
    Represents the "extends <name>" clause of a Storm class definition.
    '''
    def prepare(self):
        self.name = self.kids[0].value()

class Class(AstNode):
    '''
    ( name, [extends], methods... )

    class Foo {
        method __storm_init(x as int) {
            $self.x = $x
            return()
        }
        method bar() { return($self.x) }
    }

    class Bar extends Foo {
        method __storm_init(x as int) {
            $super.__storm_init($x)
            return()
        }
    }

    $foo = $Bar((10))
    $lib.print($foo.bar())
    '''
    runtopaque = True

    def prepare(self):
        assert isinstance(self.kids[0], Const)
        self.name = self.kids[0].value()

        self.basename = None
        self.methods = []

        for kid in self.kids[1:]:

            if isinstance(kid, ClassExtends):
                self.basename = kid.name
                continue

            self.methods.append(kid)

    # a class definition is always runtsafe: every kid ( the name, the extends
    # clause and each Method ) is itself runtsafe, so the inherited
    # AstNode.isRuntSafe() already returns True.

    def getRuntVars(self, runt):
        yield (self.name, True)

    def validate(self, runt):
        # var scope validation occurs in the method sub-runtimes
        pass

    def getBaseClass(self, runt):

        valu = runt.getVar(self.basename, defv=s_common.novalu)
        if valu is s_common.novalu:
            mesg = f'Class {self.name} extends unknown class {self.basename}.'
            raise self.addExcInfo(s_exc.NoSuchVar(mesg=mesg, name=self.basename))

        clsinfo = getattr(valu, '_storm_class', None)
        if clsinfo is None:
            mesg = f'Class {self.name} may not extend ${self.basename} which is not a class.'
            raise self.addExcInfo(s_exc.StormRuntimeError(mesg=mesg, name=self.basename))

        return clsinfo

    async def run(self, runt, genr):

        for meth in self.methods:
            argskid = meth.kids[1]
            if not argskid.isRuntSafe(runt):
                exc = s_exc.StormRuntimeError(mesg='Non-runtsafe default parameter value not allowed')
                raise argskid.addExcInfo(exc)

        async def once():

            base = None
            if self.basename is not None:
                base = self.getBaseClass(runt)

            meths = {}
            for meth in self.methods:
                meths[meth.name] = (meth, await meth.kids[1].compute(runt, None), runt)

            # the root AST which declared this class names its module
            rootquery = self
            while getattr(rootquery, 'parent', None) is not None:
                rootquery = rootquery.parent

            clsinfo = s_stormtypes.StormClass(self.name, base, meths, runt, rootquery)

            @s_stormtypes.stormfunc(readonly=True)
            async def realctor(*args, **kwargs):
                return await clsinfo.instance(args, kwargs)

            realctor._storm_funcpath = self.name
            realctor._storm_class = clsinfo

            await runt.setVar(self.name, realctor)

        count = 0

        async for node, path in genr:
            count += 1
            if count == 1:
                await once()

            yield node, path

        if count == 0:
            await once()
