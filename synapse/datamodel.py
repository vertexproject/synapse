'''
An API to assist with the creation and enforcement of cortex data models.
'''
import sys
import asyncio
import logging
import collections

import regex

import synapse.exc as s_exc
import synapse.data as s_data
import synapse.common as s_common

import synapse.lib.coro as s_coro
import synapse.lib.time as s_time
import synapse.lib.cache as s_cache
import synapse.lib.scope as s_scope
import synapse.lib.types as s_types
import synapse.lib.schemas as s_schemas
import synapse.lib.dyndeps as s_dyndeps
import synapse.lib.grammar as s_grammar

logger = logging.getLogger(__name__)

hexre = regex.compile('^[0-9a-z]+$')
eoldatere = regex.compile(r'\d{4}-\d{2}-\d{2}')

PREFIX_CACHE_SIZE = 1000
TYPESET_CACHE_SIZE = 1000
CHILDFORM_CACHE_SIZE = 1000
CHILDPROP_CACHE_SIZE = 1000
PIVCHAIN_CACHE_SIZE = 1000

_v2modelmap = None

def getV2ModelMap():
    '''
    Return the (cached) v2 -> v3 model name map loaded from synapse/data/v2modelmap.yaml.

    The map suggests the current v3 form, property, interface, or type name for a
    retired v2 name and explains the reason for the change. It is exposed to APIs
    under the model dict "v2map" key.
    '''
    global _v2modelmap
    if _v2modelmap is None:
        v2map = s_common.yamlload(s_data.path('v2modelmap.yaml'))
        s_schemas.reqValidV2ModelMap(v2map)
        _v2modelmap = v2map

    return _v2modelmap

class TagProp:

    def __init__(self, model, name, tdef, info):

        self.name = name
        self.info = info
        self.tdef = tdef
        self.model = model
        self.locked = False

        self.utf8 = name.encode()
        self.nenc = name.encode() + b'\x00'

        self.isext = name.startswith('_')

        self.base = self.model.types.get(tdef[0])
        if self.base is None:
            raise s_exc.NoSuchType(name=tdef[0])

        self.type = self.base.clone(tdef[1])

        if self.type.ismutable:
            mesg = f'Tag properties may only use immutable types. Got: {self.type.name}'
            raise s_exc.BadPropDef(mesg=mesg)

        model.tagpropsbytype[self.type.name][name] = self

    def pack(self):
        return {
            'name': self.name,
            'info': self.info,
            'type': self.tdef,
            'stortype': self.type.stortype,
            'extmodel': self.isext,
        }

    def getTagPropDef(self):
        return (self.name, self.tdef, self.info)

    def getRuntPode(self):
        props = self.model.form('syn:tagprop').wrapRuntProps({
            'doc': self.info.get('doc', ''),
            'type': self.type.name,
            'extmodel': self.isext,
        })

        return (('syn:tagprop', self.name), {'props': props})

# what a display column steps through of a prop a form will have, before it is added
DisplayStep = collections.namedtuple('DisplayStep', ('full', 'type'))

def reqValidPropDepr(full, depr):
    '''
    Validate a prop's deprecation info, which is a bool or a dict scheduling the removal.

    Returns the deprecation warning for dict info, or None for a bool.
    '''
    if not isinstance(depr, (bool, dict)):
        mesg = f'Deprecation info for property {full} must be a bool or dict, not {type(depr).__name__}.'
        raise s_exc.BadArg(mesg=mesg, prop=full)

    if not isinstance(depr, dict):
        return None

    badkeys = set(depr) - {'eoldate', 'eolvers', 'mesg'}
    if badkeys:
        mesg = f'Deprecation info for property {full} has invalid keys: {", ".join(sorted(badkeys))}'
        raise s_exc.BadArg(mesg=mesg, prop=full)

    eoldate = depr.get('eoldate')
    eolvers = depr.get('eolvers')

    if eoldate is None and eolvers is None:
        mesg = f'Deprecation info for property {full} must specify eoldate or eolvers.'
        raise s_exc.BadArg(mesg=mesg, prop=full)

    if eoldate is not None and eolvers is not None:
        mesg = f'Deprecation info for property {full} cannot specify both eoldate and eolvers.'
        raise s_exc.BadArg(mesg=mesg, prop=full)

    if eoldate is not None:
        badmesg = f'Deprecation info for property {full} has an invalid eoldate: {eoldate} (expected YYYY-MM-DD)'
        if not isinstance(eoldate, str) or eoldatere.fullmatch(eoldate) is None:
            raise s_exc.BadArg(mesg=badmesg, prop=full)

        try:
            s_time.parse(eoldate)
        except s_exc.BadTypeValu as e:
            raise s_exc.BadArg(mesg=badmesg, prop=full) from e

        mesg = f'The property {full} is deprecated and will be removed on or after {eoldate}.'

    else:
        mesg = f'The property {full} is deprecated and will be removed in {eolvers}.'

    if (extra := depr.get('mesg')) is not None:
        mesg = f'{mesg} {extra}'

    return mesg

class Prop:
    '''
    The Prop class represents a property defined within the data model.
    '''
    def __init__(self, modl, form, name, typedef, info, ptype=None):

        self.onsets = []
        self.ondels = []

        self.modl = modl
        self.name = name
        self.info = info
        self.isform = False     # for quick Prop()/Form() detection

        self.full = '%s:%s' % (form.name, name)
        self.isext = name.startswith('_')
        self.isrunt = form.isrunt

        self.setperm = ('node', 'prop', 'set', form.name, self.name)
        self.delperm = ('node', 'prop', 'del', form.name, self.name)

        self.form = form
        self.type = None
        self.typedef = typedef
        self.ifaces = []

        self.alts = None
        self.locked = False
        self.deprecated = self.info.get('deprecated', False)

        # validate before the prop is registered, since an empty dict is falsey
        deprmesg = reqValidPropDepr(self.full, self.deprecated)

        # typedef has already been poly converted by Model.processPropdefs(), so self.type is
        # a Poly for a non-array prop and an Array whose arraytype is a Poly for an array
        # one. self.type.ispoly is False for an array prop - the poly is on the element type,
        # not on the Array. See processPropdefs().
        if ptype is None:
            ptype = self.modl.getPropTypeClone(typedef, self.info)

        self.type = ptype
        self.typehash = self.type.typehash

        form.setProp(name, self)

        if not self.type.isarray:
            self.modl.propsbytype[self.type.name][self.full] = self

            if self.type.ispoly:
                if (ifaces := self.type.ifaces) is not None:
                    for iface in ifaces:
                        self.modl.polypropsbyiface[iface][self.full] = self
                        for fname in self.modl.formsbyiface.get(iface, ()):
                            self.modl.propsbytype[fname][self.full] = self

                if self.type.typeset:
                    for tname in self.type.typeset:
                        self.modl.propsbytype[tname][self.full] = self

        else:
            self.arraytypehash = self.type.arraytype.typehash

            self.modl.arraysbytype[self.type.arraytype.name][self.full] = self

            if (ifaces := self.type.arraytype.ifaces) is not None:
                for iface in ifaces:
                    self.modl.polyarraysbyiface[iface][self.full] = self
                    for fname in self.modl.formsbyiface.get(iface, ()):
                        self.modl.arraysbytype[fname][self.full] = self

            if self.type.arraytype.typeset:
                for tname in self.type.arraytype.typeset:
                    self.modl.arraysbytype[tname][self.full] = self

        ondef = self.info.get('on', {})
        self.onstormset = ondef.get('set', {}).get('q')
        self.onstormdel = ondef.get('del', {}).get('q')

        if self.deprecated:

            mesg = deprmesg
            if mesg is None:
                mesg = self._getDeprMesg()

            async def depfunc(node):
                if (runt := s_scope.get('runt')) is not None:
                    await runt.warnonce(mesg)

                if __debug__:
                    sys.audit('synapse.datamodel.Prop.deprecated', mesg, self.full)

            self.onSet(depfunc)

    def _getDeprMesg(self):
        # deprecated is True, since dict info has its own message
        return f'The property {self.full} is deprecated and will be removed in 4.0.0'

    def __repr__(self):
        return f'DataModel Prop: {self.full}'

    def onSet(self, func):
        '''
        Add a callback for setting this property.

        The callback is executed after the property is set.

        Args:
            func (function): A prop set callback.

        The callback is called within the current transaction,
        with the node, and the old property value (or None).

        def func(node):
            dostuff()
        '''
        self.onsets.append(func)

    def onDel(self, func):
        '''
        Add a callback for deleting this property.

        The callback is executed after the property is deleted.

        Args:
            func (function): A prop del callback.

        The callback is called within the current transaction,
        with the node, and the old property value (or None).

        def func(node):
            dostuff()
        '''
        self.ondels.append(func)

    async def wasSet(self, node):
        '''
        Fire the onset() handlers for this property.

        Args:
            node (synapse.lib.node.Node): The node whose property was set.
        '''
        for func in self.onsets:
            try:
                await s_coro.ornot(func, node)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('onset() error for %s' % (self.full,))

        if self.onstormset is not None:
            if not node.view.core.migration and not node.view.core.safemode:
                try:
                    await node.view.runOnStorm(node, self.onstormset)
                except Exception:
                    logger.exception(f'on.set model callback error for {self.full}')

    async def wasDel(self, node):
        for func in self.ondels:
            try:
                await s_coro.ornot(func, node)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('ondel() error for %s' % (self.full,))

        if self.onstormdel is not None:
            if not node.view.core.migration and not node.view.core.safemode:
                try:
                    await node.view.runOnStorm(node, self.onstormdel)
                except Exception:
                    logger.exception(f'on.del model callback error for {self.full}')

    def pack(self):
        info = {
            'name': self.name,
            'full': self.full,
            'type': self.typedef,
            'stortype': self.type.stortype,
        }
        info.update(self.info)
        return info

    def getPropDef(self):
        info = self.info.copy()
        info.pop('raw', None)
        return (self.name, self.typedef, info)

    def getRuntPode(self):

        typ = self.type
        isarray = typ.isarray
        if isarray:
            typ = typ.arraytype

        runtprops = {
            'doc': self.info.get('doc', ''),
            'type': tuple(t.name for t in typ.getTypeSet()),
            'array': isarray,
            'form': self.form.name,
            'relname': self.name,
            'base': self.name.split(':')[-1],
            'computed': bool(self.info.get('computed', False)),
            'extmodel': self.isext,
        }

        if (typedocs := typ.opts.get('docs')):
            runtprops['typedocs'] = typedocs

        props = self.modl.form('syn:prop').wrapRuntProps(runtprops)

        return (('syn:prop', self.full), {'props': props})

    def getAlts(self):
        '''
        Return a list of Prop instances that are considered
        alternative locations for our property value, including
        self.
        '''
        if self.alts is None:
            self.alts = [self]
            for name in self.info.get('alts', ()):
                self.alts.append(self.form.reqProp(name))
        return self.alts

class Form:
    '''
    The Form class implements data model logic for a node form.
    '''
    def __init__(self, modl, name, info):

        self.modl = modl
        self.name = name
        self.full = name    # so a Form() can act like a Prop().
        self.info = info

        self.isext = name.startswith('_')
        self.isform = True
        self.isrunt = bool(info.get('runt', False))

        self.onadds = []
        self.ondels = []

        self.addperm = ('node', 'add', self.name)
        self.delperm = ('node', 'del', self.name)

        self.type = modl.types.get(name)
        if self.type is None:
            raise s_exc.NoSuchType(name=name)

        self.typehash = self.type.typehash

        if self.type.isarray:
            mesg = 'Forms may not be array types.'
            raise s_exc.BadFormDef(mesg=mesg, form=self.name)

        self.form = self

        self.props = {}     # name: Prop()
        self.ifaces = {}    # name: <ifacedef>

        # effective guid deconfliction strategies, set by Model.addForm()
        self.deconflict = ()

        self.refsout = None

        self.formtypes = (name,)
        pform = self
        while (pform := modl.form(pform.type.subof)) is not None:
            self.formtypes += (pform.name,)

        self.locked = False
        self.deprecated = self.type.deprecated

        ondef = self.info.get('on', {})
        self.onstormadd = ondef.get('add', {}).get('q')
        self.onstormdel = ondef.get('del', {}).get('q')

        if self.deprecated:
            async def depfunc(node):
                mesg = f'The form {self.full} is deprecated or using a deprecated type and will be removed in 4.0.0'
                if (runt := s_scope.get('runt')) is not None:
                    await runt.warnonce(mesg)

                if __debug__:
                    sys.audit('synapse.datamodel.Form.deprecated', mesg, self.full)

            self.onAdd(depfunc)

        if self.isrunt and (liftfunc := self.info.get('liftfunc')) is not None and modl.core is not None:
            func = s_dyndeps.reqDynLocal(liftfunc)
            modl.core.addRuntLift(name, func)

    def implements(self, ifname):
        return ifname in self.ifaces

    def wrapRuntProps(self, props):
        wrapped = {}
        for name, valu in props.items():
            ptyp = self.props[name].type
            if ptyp.isarray:
                deftype = ptyp.arraytype.opts['types'][0]
                wrapped[name] = tuple((deftype, v) for v in valu)
            else:
                deftype = ptyp.opts['types'][0]
                wrapped[name] = (deftype, valu)

        return wrapped

    def getRuntPode(self):

        props = {
            'doc': self.info.get('doc', self.type.info.get('doc', '')),
            'runt': self.isrunt,
            'type': self.type.name,
            'extmodel': self.isext,
        }

        if (pform := self.modl.form(self.type.subof)) is not None:
            props['parent'] = pform.name

        if self.ifaces:
            props['interfaces'] = tuple(self.ifaces.keys())

        props = self.modl.form('syn:form').wrapRuntProps(props)

        return (('syn:form', self.full), {'props': props})

    def getRuntPropPode(self):

        props = self.modl.form('syn:prop').wrapRuntProps({
            'doc': self.info.get('doc', self.type.info.get('doc', '')),
            'type': (self.type.name,),
            'array': False,
            'extmodel': self.isext,
            'form': self.name,
        })

        return (('syn:prop', self.full), {'props': props})

    def setProp(self, name, prop):
        self.refsout = None
        self.props[name] = prop

    def delProp(self, name):
        self.refsout = None
        prop = self.props.pop(name, None)
        return prop

    def getRefsOut(self):

        if self.refsout is None:

            self.refsout = {
                'prop': [],
                'ndef': [],
                'virt': [],
                'array': [],
                'ndefarray': [],
            }

            for name, prop in self.props.items():

                if isinstance(prop.type, s_types.Array):
                    if prop.type.arraytype.hasforms:
                        self.refsout['ndefarray'].append(name)
                        continue

                    typename = prop.type.arraytype.name
                    if self.modl.forms.get(typename) is not None:
                        self.refsout['array'].append((name, typename))

                elif prop.type.hasforms:
                    self.refsout['ndef'].append(name)

                elif self.modl.forms.get(prop.type.name) is not None:
                    if prop.type.name in self.type.pivs:
                        continue
                    self.refsout['prop'].append((name, prop.type.name))

            for name, info in self.type.virts.items():
                typename = info[0].name
                if self.modl.forms.get(typename) is not None:
                    self.refsout['virt'].append((name, typename))

        return self.refsout

    def onAdd(self, func):
        '''
        Add a callback for adding this type of node.

        The callback is executed after node construction.

        Args:
            func (function): A callback func(node)

        def func(xact, node):
            dostuff()
        '''
        self.onadds.append(func)

    def offAdd(self, func):
        '''
        Unregister a callback for tag addition.

        Args:
            name (str): The name of the tag.
            func (function): The callback func(node)

        '''
        try:
            self.onadds.remove(func)
        except ValueError:  # pragma: no cover
            pass

    def onDel(self, func):
        self.ondels.append(func)

    async def wasAdded(self, node):
        '''
        Fire the onAdd() callbacks for node creation.
        '''
        for func in self.onadds:
            try:
                retn = func(node)
                if s_coro.iscoro(retn):
                    await retn
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('error on onadd for %s' % (self.name,))

        if self.onstormadd is not None:
            if not node.view.core.migration and not node.view.core.safemode:
                try:
                    await node.view.runOnStorm(node, self.onstormadd)
                except Exception:
                    logger.exception(f'on.add model callback error for {self.name}')

    async def wasDeleted(self, node):
        '''
        Fire the onDel() callbacks for node deletion.
        '''
        for func in self.ondels:
            try:
                retn = func(node)
                if s_coro.iscoro(retn):
                    await retn
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('error on ondel for %s' % (self.name,))

        if self.onstormdel is not None:
            if not node.view.core.migration and not node.view.core.safemode:
                try:
                    await node.view.runOnStorm(node, self.onstormdel)
                except Exception:
                    logger.exception(f'on.del model callback error for {self.name}')

    def prop(self, name: str):
        '''
        Return a secondary property for this form by relative prop name.

        Args:
            name (str): The relative property name.
        Returns:
            (synapse.datamodel.Prop): The property or None.
        '''
        return self.props.get(name)

    def reqProp(self, name, extra=None):
        prop = self.props.get(name)
        if prop is not None:
            return prop

        full = f'{self.name}:{name}'
        mesg = f'No property named {full}.'

        if (prevname := self.modl.propprevnames.get(full)) is not None:
            mesg += f' Did you mean {prevname}?'

        exc = s_exc.NoSuchProp.init(full, mesg=mesg)
        if extra is not None:
            exc = extra(exc)

        raise exc

    def pack(self):
        props = {p.name: p.pack() for p in self.props.values()}
        info = {
            'name': self.name,
            'props': props,
            'stortype': self.type.stortype,
        }
        info.update(self.info)

        if self.deconflict:
            info['deconflict'] = self.deconflict

        return info

    def getFormDef(self):
        propdefs = [p.getPropDef() for p in self.props.values()]
        return (self.name, self.info, propdefs)

class Edge:

    def __init__(self, modl, edgetype, edgeinfo):
        self.modl = modl
        self.edgetype = edgetype
        self.edgeinfo = edgeinfo

    def pack(self):
        return (self.edgetype, self.edgeinfo)

def getBaseModel():
    '''
    Get a Model loaded with the base type definitions.
    '''
    import synapse.models.base as s_base
    modl = Model()
    mdef = s_base.modeldefs[0]
    # Load only the base type definitions. A type may declare a 'props' key to
    # become a form, but those props can reference types which are not present
    # in the minimal base model, so strip them here.
    types = tuple(
        (name, typedef, {k: v for (k, v) in typeinfo.items() if k != 'props'})
        for (name, typedef, typeinfo) in mdef['types'] if typedef[0] is None
    )
    modl.addModelDefs([{'types': types}])
    return modl

class Model:
    '''
    The data model used by a Cortex hypergraph.
    '''
    def __init__(self, core=None):

        self.core = core
        self.types = {}  # name: Type()
        self.typesbyhash = {}
        self.forms = {}  # name: Form()
        self.props = {}  # (form,name): Prop() and full: Prop()
        self.edges = {}  # (n1form, verb, n2form): Edge()
        self._valid_edges = {} #  (n1form, verb, n2form): Edge()
        self.ifaces = {}  # name: <ifdef>
        self.ifacepolys = {}  # name: Poly synthesized per interface so interface names resolve as poly types
        self.tagprops = {}  # name: TagProp()
        self.formabbr = {}  # name: [Form(), ... ]
        self.modeldefs = []

        self.forminfos = {}

        # reverse-lookup maps from retired v2 names to their current v3 names,
        # populated from the v2 model map (see getV2ModelMap). These drive the
        # "Did you mean?" errors and v2 -> v3 migration.
        self.formprevnames = {}
        self.propprevnames = {}

        self.v2modelmap = getV2ModelMap()
        for prevname, entry in self.v2modelmap.get('changes', {}).items():

            # a retired form/type/interface maps its old name to its v3 name.
            if (became := entry.get('became')) is not None:
                self.formprevnames[prevname] = became

            # changed properties are nested under their (current) form record,
            # keyed by the relative prop name, and expanded to full names here.
            # a prop became: is either relative to that form (leading colon) or
            # a full path to a prop which moved to a different form.
            for prevprop, propentry in entry.get('props', {}).items():

                if (became := propentry.get('became')) is None:
                    continue

                if became.startswith(':'):
                    became = f'{prevname}{became}'

                self.propprevnames[f'{prevname}:{prevprop}'] = became

        self.metatypes = {}  # name: Type()

        self.propsbytype = collections.defaultdict(dict)  # name: Prop()
        self.arraysbytype = collections.defaultdict(dict)
        self.tagpropsbytype = collections.defaultdict(dict)

        self.ifaceprops = collections.defaultdict(list)
        self.formsbyiface = collections.defaultdict(list)
        self.polypropsbyiface = collections.defaultdict(dict)
        self.polyarraysbyiface = collections.defaultdict(dict)

        self.edgesbyn1 = collections.defaultdict(set)
        self.edgesbyn2 = collections.defaultdict(set)

        self.typesetcache = s_cache.LruDict(TYPESET_CACHE_SIZE)

        self.childforms = collections.defaultdict(list)
        self.childformcache = s_cache.LruDict(CHILDFORM_CACHE_SIZE)
        self.childpropcache = s_cache.LruDict(CHILDPROP_CACHE_SIZE)

        self.pivchaincache = s_cache.LruDict(PIVCHAIN_CACHE_SIZE)

        self.formprefixcache = s_cache.LruDict(PREFIX_CACHE_SIZE)

        self._lookup_hints = None
        self._virts_by_type = None

        self._modeldict = None

        self._type_pends = collections.defaultdict(list)
        self._modeldef = {
            'types': [],
            'forms': [],
            'edges': [],
        }

    def getPropsByType(self, name):
        if (props := self.propsbytype.get(name)) is None:
            return ()

        return tuple(props.values())

    def _clearCaches(self):
        # everything derived from the model, which any change to it clears
        self.typesetcache.clear()
        self.childformcache.clear()
        self.childpropcache.clear()
        self.pivchaincache.clear()
        self.formprefixcache.clear()
        self._lookup_hints = None
        self._virts_by_type = None
        self._modeldict = None

    def getLookupHints(self):
        '''
        Return a cached list of (prop_full_name, cmpr) tuples for all forms/props
        that define lookup mode hints in the data model.
        '''
        if self._lookup_hints is not None:
            return self._lookup_hints

        hints = []

        for name, form in self.forms.items():
            lhints = form.type.info.get('modes', {}).get('lookup')
            if not lhints:
                continue

            for hint in lhints:
                cmpr = hint.get('cmpr')
                if cmpr is None:
                    continue

                hints.append((form.name, cmpr))

        for name, prop in self.props.items():
            lhints = prop.info.get('modes', {}).get('lookup')
            if not lhints:
                continue

            for hint in lhints:
                cmpr = hint.get('cmpr')
                if cmpr is None:
                    continue

                hints.append((prop.full, cmpr))

        self._lookup_hints = hints
        return self._lookup_hints

    def getArrayPropsByType(self, name):
        if (props := self.arraysbytype.get(name)) is None:
            return ()

        return tuple(props.values())

    def getTagPropsByType(self, name):
        if (props := self.tagpropsbytype.get(name)) is None:
            return ()
        return list(props.values())

    def getVirtsByType(self, name):
        '''
        Return the (formname, virtname) tuples for the indexed virtual properties
        of a form primary property which reference the given form name. A virt on
        a secondary property is not a ref because the node for the property value
        carries the ref, the same as Form.getRefsOut().
        '''
        if self._virts_by_type is None:

            virtsbytype = collections.defaultdict(list)

            for formname, form in self.forms.items():
                for virtname, virtinfo in form.type.virts.items():

                    typename = virtinfo[0].name
                    if self.forms.get(typename) is None:
                        continue

                    if form.type.virtindx.get(virtname) is None:
                        continue

                    virtsbytype[typename].append((formname, virtname))

            self._virts_by_type = virtsbytype

        return self._virts_by_type.get(name, ())

    def getProps(self):
        return [pobj for pname, pobj in self.props.items()
                if not (isinstance(pname, tuple))]

    def getFormsByPrefix(self, prefix):
        forms = self.formprefixcache.get(prefix)
        if forms is not None:
            return forms

        forms = set()
        for form in self.forms:
            if form.startswith(prefix):
                forms.update(self.getChildForms(form))

        forms = tuple(sorted(forms))
        self.formprefixcache[prefix] = forms
        return forms

    def reqProp(self, name, extra=None):
        prop = self.prop(name)
        if prop is not None:
            return prop

        mesg = None
        if (prevname := self.propprevnames.get(name)) is not None:
            mesg = f'No property named {name}. Did you mean {prevname}?'

        exc = s_exc.NoSuchProp.init(name, mesg=mesg)
        if extra is not None:
            raise extra(exc)
        raise exc

    def reqPropList(self, name, extra=None):
        if (prop := self.prop(name)) is not None:
            return self.getChildProps(prop)

        if (props := self.ifaceprops.get(name)) is not None:
            return tuple(self.props.get(prop) for prop in props)

        mesg = None

        if ((prevname := self.propprevnames.get(name)) is not None or
            (prevname := self.formprevnames.get(name)) is not None):
            mesg = f'No property named {name}. Did you mean {prevname}?'

        exc = s_exc.NoSuchProp.init(name, mesg=mesg)
        if extra is not None:
            exc = extra(exc)

        raise exc

    def reqMetaType(self, name, extra=None):
        if (mtyp := self.metatypes.get(name)) is not None:
            return mtyp

        exc = s_exc.NoSuchProp.init(name, mesg=f'No meta property named {name}.')
        if extra is not None:
            exc = extra(exc)

        raise exc

    def reqTagProp(self, name, extra=None):
        prop = self.getTagProp(name)
        if prop is not None:
            return prop

        mesg = f'No tag property named {name}.'
        exc = s_exc.NoSuchTagProp(mesg=mesg, name=name)
        if extra is not None:
            exc = extra(exc)

        raise exc

    def reqFormsByPrefix(self, prefix, extra=None):
        forms = self.getFormsByPrefix(prefix)
        if not forms:
            mesg = f'No forms match prefix {prefix}.'
            exc = s_exc.NoSuchForm(name=prefix, mesg=mesg)
            if extra is not None:
                exc = extra(exc)
            raise exc

        return forms

    def reqFormsByLook(self, name, extra=None):
        if (form := self.form(name)) is not None:
            return self.getChildForms(form.name)

        if (forms := self.formsbyiface.get(name)) is not None:
            return tuple(forms)

        if name.endswith('*'):
            return self.reqFormsByPrefix(name[:-1], extra=extra)

        mesg = None
        if (prevname := self.formprevnames.get(name)) is not None:
            mesg = f'No form named {name}. Did you mean {prevname}?'

        exc = s_exc.NoSuchForm.init(name, mesg=mesg)
        if extra is not None:
            exc = extra(exc)

        raise exc

    def getTypeSet(self, types=None, interfaces=None):
        key = (types, interfaces)
        if (typeset := self.typesetcache.get(key)) is not None:
            return typeset

        typeset = set()

        if types:
            for typename in types:
                if self.form(typename) is not None:
                    for cform in self.getChildForms(typename):
                        typeset.add(self.form(cform).type)
                else:
                    typeset.add(self.type(typename))

        if interfaces:
            for iface in interfaces:
                for form in self.formsbyiface.get(iface, ()):
                    typeset.add(self.form(form).type)

        typeset = tuple(sorted(typeset, key=lambda t: t.name))
        self.typesetcache[key] = typeset
        return typeset

    def getChildForms(self, formname, depth=0):
        if depth == 0 and (forms := self.childformcache.get(formname)) is not None:
            return forms

        if (kids := self.childforms.get(formname)) is None:
            if depth == 0:
                childforms = (formname,)
                self.childformcache[formname] = childforms
                return childforms
            return ((depth, formname),)

        childforms = [(depth, formname)]
        for kid in kids:
            childforms.extend(self.getChildForms(kid, depth=(depth + 1)))

        if depth == 0:
            childforms.sort(reverse=True)
            childforms = tuple(cform[1] for cform in childforms)
            self.childformcache[formname] = childforms

        return childforms

    def getChildProps(self, prop, depth=0):
        if depth == 0 and (props := self.childpropcache.get(prop.full)) is not None:
            return props

        if (kids := self.childforms.get(prop.form.name)) is None:
            if depth == 0:
                childprops = (prop,)
                self.childpropcache[prop.full] = childprops
                return childprops
            return ((depth, prop),)

        suffix = ''
        if not prop.isform:
            suffix = f':{prop.name}'

        childprops = [(depth, prop)]
        for kid in kids:
            childprop = self.props[f'{kid}{suffix}']
            childprops.extend(self.getChildProps(childprop, depth=(depth + 1)))

        if depth == 0:
            childprops.sort(reverse=True, key=lambda x: (x[0], x[1].name))
            childprops = tuple(cprop[1] for cprop in childprops)
            self.childpropcache[prop.full] = childprops

        return childprops

    def reqPropsByLook(self, name, extra=None):
        if (prop := self.prop(name)) is not None:
            return self.getChildProps(prop)

        if (forms := self.formsbyiface.get(name)) is not None:
            return tuple(self.prop(name) for name in forms)

        if (props := self.ifaceprops.get(name)) is not None:
            return tuple(self.prop(name) for name in props)

        if name.endswith('*'):
            forms = self.reqFormsByPrefix(name[:-1], extra=extra)
            return tuple(self.prop(name) for name in forms)

        mesg = None
        if (prevname := self.propprevnames.get(name)) is not None:
            mesg = f'No property named {name}. Did you mean {prevname}?'

        exc = s_exc.NoSuchProp.init(name, mesg=mesg)
        if extra is not None:
            exc = extra(exc)

        raise exc

    def _getPivScanTypes(self, ptyps):
        '''
        Yield each candidate type and the concrete types a value of it may hold, which
        together are the types a pivot chain resolves a name against.
        '''
        for ptyp in ptyps:

            yield ptyp

            if ptyp.ispoly:
                yield from self.getTypeSet(types=ptyp.typeset, interfaces=ptyp.ifaces)
                continue

            if (form := self.form(ptyp.name)) is not None:
                for name in self.getChildForms(form.name):
                    yield self.form(name).type

    def _getPivHopTypes(self, ptyps, piv):
        '''
        Return the types reachable from ptyps via a prop or virt named piv. An empty
        result means no value of any candidate could supply that name.
        '''
        htyps = []

        for ptyp in self._getPivScanTypes(ptyps):

            if (vinfo := ptyp.virts.get(piv)) is not None:
                htyps.append(vinfo[0])

            if (form := self.form(ptyp.name)) is not None:
                if (prop := form.props.get(piv)) is not None:
                    htyps.append(prop.type)

        # the hop carries every candidate forward, so they are keyed by identity rather
        # than by name: every poly type is named "poly", and keying by name would
        # collapse unrelated candidates into an arbitrary one.
        return tuple({id(htyp): htyp for htyp in htyps}.values())

    def _getPivFormNames(self, ptyp):
        '''
        Return the live form names a value of ptyp may reference. Only a poly type
        declares them; any other type holds a plain value which names no form.
        '''
        if not ptyp.ispoly:
            if self.form(ptyp.name) is not None:
                return {ptyp.name}
            return set()

        names = set(ptyp.formtypes)
        for iface in ptyp.ifaces:
            names.update(self.formsbyiface.get(iface, ()))

        return {name for name in names if self.form(name) is not None}

    def _getPivVirtTypes(self, ptyps, virt):
        '''
        Return the types a virt named virt resolves to across ptyps. An empty result
        means no candidate could supply that name.
        '''
        vtyps = []
        for ptyp in self._getPivScanTypes(ptyps):
            if (vinfo := ptyp.virts.get(virt)) is not None:
                vtyps.append(vinfo[0])

        # keyed by identity for the reason given in _getPivHopTypes()
        return tuple({id(vtyp): vtyp for vtyp in vtyps}.values())

    def _reqPivChain(self, ptyps, pivs, virt=None, cmpr=None, elem=False):
        '''
        Walk a "::" pivot chain against the model and raise if it could never resolve.

        A hop is satisfiable when any candidate type can supply it, so a chain which is
        valid for some forms and not others resolves quietly here and is filtered per
        node at runtime. A chain rooted on a relative property seeds its candidates from
        every property of that name, which is a superset of the ones the inbound node
        could carry, so the same rule holds for it.
        '''
        cands = tuple(ptyps)
        if not cands:
            return

        for indx, piv in enumerate(pivs):

            # a hop may carry virtual property suffixes (eg "client.ip"), which resolve
            # against the type the leading property name landed on.
            name, *vnames = piv.split('.')

            htyps = self._getPivHopTypes(cands, name)

            if not htyps:
                raise s_exc.NoSuchProp.init(piv)

            for vname in vnames:
                if not (vtyps := self._getPivVirtTypes(htyps, vname)):
                    raise s_exc.NoSuchVirt.init(vname, htyps[0])

                htyps = vtyps

            # a non-terminal hop is pivoted through, so it must reach a live form. a hop
            # which names no forms holds a plain value and has no node on the far side,
            # and one which names only deleted forms has none left to reach. the names
            # come from live form state rather than Type.hasforms, which is computed once
            # when the type is constructed and stays True after the form it named is
            # deleted.
            if indx != len(pivs) - 1:
                if not any(self._getPivFormNames(htyp) for htyp in htyps):
                    raise s_exc.NoSuchForm.init(htyps[0].name)

            cands = htyps

        # an array filter compares the elements, so the virt below resolves against the
        # element type rather than the array container.
        if elem:
            cands = tuple(ptyp.arraytype if ptyp.isarray else ptyp for ptyp in cands)

        # a virt belongs to the declared type rather than the node, so it is checked
        # the same way whether or not the root of the chain was statically known.
        if virt is not None:
            if not (vtyps := self._getPivVirtTypes(cands, virt)):
                raise s_exc.NoSuchVirt.init(virt, cands[0])

            cands = vtyps

        if cmpr is not None:
            if not any(ptyp.getCmprCtor(cmpr) is not None for ptyp in cands):
                raise s_exc.NoSuchCmpr(cmpr=cmpr, name=cands[0].name)

    def reqPivChain(self, props, pivs, virt=None, cmpr=None, elem=False, extra=None):
        '''
        Check a pivot chain rooted on a known property list. See _reqPivChain().
        '''
        props = tuple(props)
        pivs = tuple(pivs)

        key = ('prop', tuple(p.full for p in props), pivs, virt, cmpr, elem)
        ptyps = tuple(p.type for p in props)

        return self._reqPivChainCached(key, ptyps, pivs, virt, cmpr, elem, extra=extra)

    def reqRelPivChain(self, pivs, virt=None, cmpr=None, elem=False, extra=None):
        '''
        Check a pivot chain rooted on a relative property, where the inbound form is
        not known until runtime. See _reqPivChain().
        '''
        pivs = tuple(pivs)

        key = ('rel', pivs, virt, cmpr, elem)

        return self._reqPivChainCached(key, None, pivs[1:], virt, cmpr, elem,
                                       name=pivs[0], extra=extra)

    def _reqPivChainCached(self, key, ptyps, pivs, virt, cmpr, elem, name=None, extra=None):

        # a valid chain caches as None. an invalid one caches the class and errinfo of
        # its exception so a repeated parse re-raises without walking the model again.
        if (info := self.pivchaincache.get(key, s_common.novalu)) is s_common.novalu:

            if name is not None:
                # a chain rooted on a relative name is seeded with every prop which
                # declares it. that walk is only worth making on a cache miss.
                ptyps = tuple(p.type for p in self.props.values()
                              if not p.isform and p.name == name)

            info = None
            try:
                self._reqPivChain(ptyps, pivs, virt=virt, cmpr=cmpr, elem=elem)
            except s_exc.SynErr as e:
                info = (e.__class__, dict(e.errinfo))

            self.pivchaincache[key] = info

        if info is None:
            return

        exc = info[0](**info[1])
        if extra is not None:
            raise extra(exc)

        raise exc

    def getTypeClone(self, typedef):

        base = self.types.get(typedef[0])
        if base is None:
            raise s_exc.NoSuchType.init(typedef[0])

        return base.clone(typedef[1])

    def getPropTypeClone(self, typedef, info):
        '''
        Clone the type for a prop def.

        An array prop declares its element type in the typedef slot and its container opts
        (uniq/sorted/split) under the 'array' prop info key; reconstruct the internal array
        type from those two surfaces. Any other prop clones its typedef directly.
        '''
        arrayinfo = info.get('array')
        if arrayinfo is None:
            return self.getTypeClone(typedef)

        # A poly element sits in the typedef slot as a tuple of constituents; a named
        # element is a (name, {}) tuple. The Array type consumes either shape via its
        # 'type' opt (a constituent tuple or a type name).
        if isinstance(typedef[0], tuple):
            elemtype = typedef
        else:
            elemtype = typedef[0]

        return self.getTypeClone(('array', {'type': elemtype, **arrayinfo}))

    def getModelDef(self):
        '''
        Returns:
            A model definition dictionary representing the current data model.
        '''
        mdef = self._modeldef.copy()
        # dynamically generate form defs due to extended props.
        mdef['forms'] = [f.getFormDef() for f in self.forms.values()]
        mdef['tagprops'] = [t.getTagPropDef() for t in self.tagprops.values()]
        mdef['interfaces'] = list(self.ifaces.items())
        mdef['edges'] = [e.pack() for e in self.edges.values()]
        return mdef

    def _getResolvedIfaces(self):
        '''Return a copy of interfaces with default template values resolved in docs and types.'''
        resolved = {}
        for name, info in self.ifaces.items():
            template = self._prepIfaceTemplate(info, {})
            template['$self'] = name
            resolved[name] = self._convertTemplate(info, name, template)
        return resolved

    def getModelDict(self):
        '''
        Get a dictionary which describes the data model.

        Notes:
            The return value is a cached structure shared across callers and
            must not be mutated.

        Returns:
            dict: A dictionary representation of the data model.
        '''
        modeldict = self._modeldict
        if modeldict is not None:
            return modeldict

        retn = {
            'metas': (
                ('created', ('time', {}), {
                    'doc': 'The time that the node was created.'}),

                ('updated', ('time', {}), {
                    'doc': 'The time that the node was most recently modified.'}),
            ),
            'types': {},
            'forms': {},
            'edges': [],
            'tagprops': {},
            'interfaces': self._getResolvedIfaces(),
            'v2map': self.v2modelmap,
        }

        for tobj in self.types.values():
            if tobj.name in self.ifacepolys:
                continue
            retn['types'][tobj.name] = tobj.pack()

        for fobj in self.forms.values():
            retn['forms'][fobj.name] = fobj.pack()

        for pobj in self.tagprops.values():
            retn['tagprops'][pobj.name] = pobj.pack()

        for eobj in self.edges.values():
            retn['edges'].append(eobj.pack())

        self._modeldict = retn
        return retn

    def convertPolyinfo(self, propdef):

        types = []
        ifaces = []
        docs = {}

        for typename, typeinfo in propdef:
            if typeinfo:
                invalid = typeinfo.keys() - self._polyMemberKeys
                if invalid:
                    mesg = 'Typeopts not valid on poly props'
                    raise s_exc.BadPropDef(mesg=mesg, valu=propdef)

            if typename in self.ifaces:
                ifaces.append(typename)
            else:
                types.append(typename)

            if (doc := typeinfo.get('doc')):
                docs[typename] = doc

        polyinfo = {}
        if ifaces:
            polyinfo['interfaces'] = tuple(ifaces)

        if types:
            polyinfo['types'] = tuple(types)

        if docs:
            polyinfo['docs'] = docs

        return polyinfo

    def convertTypedef(self, typedef):
        '''
        Return the given prop typedef in poly form.

        Everything comes back as a ('poly', {...}) typedef: a tuple of constituents is
        converted, and anything else is wrapped as a single member poly. A typedef which
        already names a Poly or an Array type is the one case returned as it stands, since it
        is in that form already.

        Note that converting a typedef here does not make the resulting Prop.type a Poly. An
        array prop declares its *element* type here and its container opts under the 'array'
        prop info key, so getPropTypeClone() wraps what this returns in an Array - leaving
        Prop.type an Array with ispoly False and the poly on Prop.type.arraytype. See
        processPropdefs().
        '''
        typename = typedef[0]

        if not isinstance(typename, tuple):
            tobj = self.type(typename)
            if isinstance(tobj, (s_types.Poly, s_types.Array)) and typename not in self.ifacepolys:
                return typedef

            if tobj is None and typename not in self.ifaces:
                raise s_exc.NoSuchType(name=typename)

            typedef = (typedef,)

        return ('poly', self.convertPolyinfo(typedef))

    # Keys permitted in a poly constituent's typeinfo -- member metadata, not type opts.
    _polyMemberKeys = frozenset(('doc',))

    # Container opts permitted in the 'array' prop info key.
    _arrayOptKeys = frozenset(('uniq', 'sorted', 'split'))

    def _reqValidPropTypedef(self, propname, typedef, info, formname=None):
        '''
        Enforce where inline type opts may be declared on a prop.

        A prop type is declared `(typename, opts)` and must reference a named type with empty
        opts (or, for a poly prop, a tuple of named constituents). A prop that needs custom
        normalization opts (`regex`, `enums`, `names`, `precision`, ...) must be declared
        once as a named type and referenced by name.

        An array prop declares its element type in the typedef slot and its container opts
        (`uniq`/`sorted`/`split`) under the `array` prop info key. The legacy
        `('array', {...})` container typedef is no longer supported.
        '''
        prefix = f'{formname}:{propname}' if formname is not None else propname

        typename = typedef[0]

        # The legacy ('array', {...}) container typedef is no longer supported. An element type
        # of 'array' (array of arrays) is left to the Array type to reject as a BadTypeDef.
        if typename == 'array' and 'array' not in info:
            mesg = f'The ("array", {{...}}) typedef is no longer supported for prop {prefix}; ' \
                   f'declare the element type as the prop type and the container opts under ' \
                   f'the "array" prop info key.'
            raise s_exc.BadPropDef(mesg=mesg, name=propname)

        if (arrayinfo := info.get('array')) is not None:
            self._reqValidArrayInfo(prefix, propname, arrayinfo)

        # Poly prop declared as a tuple of (name, memberinfo) constituents.
        if isinstance(typename, tuple):
            for cname, cinfo in typedef:
                if cinfo.keys() - self._polyMemberKeys:
                    mesg = f'Inline type opts are not allowed on prop {prefix}; declare a ' \
                           f'named type for {cname} and reference it by name.'
                    raise s_exc.BadPropDef(mesg=mesg, name=propname)
            return

        # 'poly' is the already-converted structural poly type; nothing to validate here.
        if typename == 'poly':
            return

        # Any other single type: only poly member metadata (doc) may accompany it.
        if typedef[1].keys() - self._polyMemberKeys:
            mesg = f'Inline type opts are not allowed on prop {prefix}; ' \
                   f'declare a named type instead.'
            raise s_exc.BadPropDef(mesg=mesg, name=propname)

    def _reqValidArrayInfo(self, prefix, propname, arrayinfo):
        '''Validate the container opts declared under the 'array' prop info key.'''
        if not isinstance(arrayinfo, dict):
            mesg = f'The "array" prop info on {prefix} must be a dict of container opts.'
            raise s_exc.BadPropDef(mesg=mesg, name=propname)

        invalid = arrayinfo.keys() - self._arrayOptKeys
        if invalid:
            mesg = f'Invalid array container opts {sorted(invalid)} on prop {prefix}; ' \
                   f'allow only {sorted(self._arrayOptKeys)}.'
            raise s_exc.BadPropDef(mesg=mesg, name=propname)

    def processPropdefs(self, propdefs, formname=None):
        '''
        Validate and poly convert a sequence of prop definitions.

        Every prop typedef is converted to poly form here via convertTypedef(), whatever it
        was declared as - so by the time Prop.__init__() calls getPropTypeClone(), the
        declared typedef is always ('poly', {...}). Two consequences are worth stating
        outright, because the conversion sits two indirections away from where a reader
        looking at Prop.__init__() or at a Type subclass would find it:

        * Every property's *value* type is a Poly, but for an array prop that Poly is
          Prop.type.arraytype rather than Prop.type itself. getPropTypeClone() wraps the
          converted element type in an Array, and Array.postTypeInit() clones the poly onto
          arraytype, so Prop.type is a Poly for a non-array prop and an Array for an array
          one. Prop.type.ispoly is therefore True for exactly the non-array props and False
          for every array prop - `if not prop.type.ispoly` is a live test which selects the
          array props (see getTypeForms() and getStepForms()), not a dead branch. Code
          reaching for a property's member type wants `prop.type.arraytype if
          prop.type.isarray else prop.type`.

        * A stored property value is always a typed value - a (typename, valu) tuple - and
          not a bare one, including each element of an array. Re-normalizing a stored value
          goes through Type.normFromTypedValu() rather than Type.norm().

        Args:
            propdefs (list): The (name, typedef, propinfo) triples to process.
            formname (str): The name of the form these props belong to, if any.

        Returns:
            tuple: The processed (name, typedef, propinfo) triples.
        '''
        realdefs = []

        for pname, typedef, propinfo in propdefs:

            if typedef is None:
                mesg = f'Prop {pname} declares a None type which may only be used on a ' \
                       f'form prop to inherit a type from a parent form or interface.'
                raise s_exc.BadPropDef(mesg=mesg, name=pname)

            self._reqValidPropTypedef(pname, typedef, propinfo, formname=formname)

            # An array prop keeps its element typedef raw so the Array type can be
            # reconstructed from it and the 'array' prop info key.
            if 'array' in propinfo:
                realdefs.append((pname, typedef, propinfo))
            else:
                realdefs.append((pname, self.convertTypedef(typedef), propinfo))

        return tuple(realdefs)

    def addModelDefs(self, mods):
        '''
        Add a list of model definition dictionaries.

        A model definition (mdef) is structured as follows::

            {
                "types":(
                    # A named type may carry type opts. The 'array' type is prop-only
                    # (see the prop note below) and may not be used as a basetype here.
                    ('name', ('basetype', {typeopts}), {info}),

                    # Types with custom Python classes use None as the base
                    # with the 'ctor' key specifying the class path:
                    ('name', (None, {'ctor': 'class.path', ...typeopts}), {info}),

                    # A type becomes a form by declaring a 'props' key in its
                    # info. The props value is a tuple of secondary property
                    # definitions (it may be empty for a form with no props):
                    ('name', ('basetype', {typeopts}), {
                        'props': (
                            # A prop typedef must have EMPTY type opts. A prop that
                            # needs custom type opts (regex, enums, ival names/precision,
                            # ...) must reference a named type declared in "types" above.
                            # An array prop declares its element type in the typedef slot
                            # and its container opts (uniq/sorted/split) under the 'array'
                            # prop info key; the element type must itself be named:
                            (propname, (typename, {}), {info}),
                            (propname, (typename, {}), {'array': {...}, ...info}),

                            # A form prop may declare a None type to inherit
                            # its type from a parent form or implemented
                            # interface which declares a prop of the same
                            # name. This allows overriding the info (e.g. doc)
                            # without restating the type:
                            (propname, None, {info}),
                        ),
                    }),
                ),

                "tagprops":(
                    (tagpropname, (typename, typeopts), {info}),
                )
                "interfaces":(
                    (ifacename, {
                        'props': ((propname, (typename, typeopts), {info}),),
                        'doc': docstr,
                        'interfaces': (ifacename,),

                        # Optional guid deconfliction strategies, in precedence order, each with a
                        # display name, used by guid forms which do not declare the deconflict type option.
                        # The first interface which declares them wins, checking each interface's own
                        # interfaces before the next one. Not supported on interfaces added with a prefix.
                        'deconflict': ({'name': 'by propname', 'props': (propname,), 'unsets': (otherprop,)},),
                    }),
                )
            }

        Args:
            mods (list):  The list of model definition dicts.

        Returns:
            None

        '''

        self.modeldefs.extend(mods)

        allforms = []

        # Gather all the forms first
        for mdef in mods:

            # Props declared directly on a type definition make it a form...
            for typename, _, typeinfo in mdef.get('types', ()):
                if (props := typeinfo.get('props')) is not None:
                    forminfo = {}
                    for key in ('on', 'runt', 'liftfunc'):
                        if (valu := typeinfo.get(key)) is not None:
                            forminfo[key] = valu
                    allforms.append((typename, forminfo, props))
                    self.forminfos[typename] = forminfo

        # load all the interfaces...
        for mdef in mods:
            for name, info in mdef.get('interfaces', ()):
                self.addIface(name, info)

        ctors = {}

        # first pass: load ctor-based types (base type is None)
        for mdef in mods:
            for typename, typedef, typeinfo in mdef.get('types', ()):
                if typedef[0] is not None:
                    continue

                typeopts = dict(typedef[1])
                ctor = typeopts.pop('ctor')
                item = s_dyndeps.reqDynFunc(ctor, self, typename, typeinfo, typeopts, skipinit=True)
                self.types[typename] = item
                ctors[typename] = ctor

        # second pass: load all derived types
        for mdef in mods:
            for typename, typedef, typeinfo in mdef.get('types', ()):
                if typedef[0] is None:
                    continue

                if isinstance(typedef[0], tuple):
                    basename = 'poly'
                    typeopts = self.convertPolyinfo(typedef)
                else:
                    basename, typeopts = typedef

                self.addType(typename, basename, typeopts, typeinfo, skipinit=True)

        for ifname, ifinfo in self.ifaces.items():
            if ifname in self.types:
                continue
            self.addType(ifname, 'poly', {'interfaces': (ifname,)}, {'doc': ifinfo.get('doc', '')}, skipinit=True)
            self.ifacepolys[ifname] = self.types[ifname]

        # finish initializing types
        for name, tobj in self.types.items():
            tobj._initType()
            if name in self.ifacepolys:
                continue
            if (ctor := ctors.get(name)) is not None:
                opts = dict(tobj.opts)
                opts['ctor'] = ctor
                self._modeldef['types'].append((name, (None, opts), dict(tobj.info)))
            else:
                self._modeldef['types'].append(tobj.getTypeDef())

        # Load all the tagprops
        for mdef in mods:
            for tpname, typedef, tpinfo in mdef.get('tagprops', ()):
                self.addTagProp(tpname, typedef, tpinfo)

        formchildren = collections.defaultdict(list)
        childforms = set()

        # Compute child form dependencies
        for formname, forminfo, propdefs in allforms:
            if (ftyp := self.types.get(formname)) is not None and ftyp.subof in self.forminfos and self.form(ftyp.subof) is None:
                formchildren[ftyp.subof].append((formname, forminfo, propdefs))
                childforms.add(formname)

        def addForms(infos, children=False):
            for formname, forminfo, propdefs in infos:
                if formname in childforms and not children:
                    continue

                self.addForm(formname, forminfo, propdefs, checks=False)

                if (cinfos := formchildren.pop(formname, None)) is not None:
                    addForms(cinfos, children=True)

        # now we can load all the forms...
        addForms(allforms)

        # now we can load edge definitions...
        for mdef in mods:
            for etype, einfo in mdef.get('edges', ()):
                self.addEdge(etype, einfo)

        # now we can check the forms display settings...
        for form in self.forms.values():
            self._checkFormDisplay(form)

        # initialize metatypes if the time type is available
        if self.types.get('time') is not None:
            self.metatypes['created'] = self.getTypeClone(('time', {'ismin': True}))
            self.metatypes['updated'] = self.getTypeClone(('time', {}))

        # the ctor-based type pass above writes self.types / self.ifacepolys directly
        self._clearCaches()

    def _getFormsMaybeIface(self, name):

        form = self.forms.get(name)
        if form is not None:
            return self.getChildForms(name)

        forms = self.formsbyiface.get(name)
        if forms is None:
            mesg = f'No form or interface named {name}.'
            raise s_exc.NoSuchForm(mesg=mesg, name=name)

        return tuple(forms)

    def addEdge(self, edgetype, edgeinfo):

        n1form, verb, n2form = edgetype

        if not isinstance(verb, str):
            mesg = f'Edge definition verb must be a string: {edgetype}.'
            raise s_exc.BadArg(mesg=mesg)

        if (edge := self.edges.get(edgetype)) is not None:
            # this extra check allows more specific edges to be defined
            # while less specific interface based edges are also present.
            if edge.edgetype == edgetype:
                mesg = f'Duplicate edge declared: {edgetype}.'
                raise s_exc.BadArg(mesg=mesg)

        n1forms = (None,)
        if n1form is not None:
            n1forms = self._getFormsMaybeIface(n1form)

        n2forms = (None,)
        if n2form is not None:
            n2forms = self._getFormsMaybeIface(n2form)

        edge = Edge(self, edgetype, edgeinfo)
        self.edges[edgetype] = edge

        [self.edgesbyn1[n1form].add(edge) for n1form in n1forms]
        [self.edgesbyn2[n2form].add(edge) for n2form in n2forms]

        self._valid_edges[edgetype] = edge
        for n1form in n1forms:
            for n2form in n2forms:
                self._valid_edges[(n1form, verb, n2form)] = edge

        self._clearCaches()

    def delEdge(self, edgetype):

        edge = self.edges.get(edgetype)
        if edge is None:
            return

        n1form, verb, n2form = edgetype

        n1forms = (None,)
        if n1form is not None:
            n1forms = self._getFormsMaybeIface(n1form)

        n2forms = (None,)
        if n2form is not None:
            n2forms = self._getFormsMaybeIface(n2form)

        self.edges.pop(edgetype, None)

        [self.edgesbyn1[n1form].discard(edge) for n1form in n1forms]
        [self.edgesbyn2[n2form].discard(edge) for n2form in n2forms]

        self._valid_edges.pop(edgetype, None)
        for n1form in n1forms:
            for n2form in n2forms:
                self._valid_edges.pop((n1form, verb, n2form), None)

        self._clearCaches()

    def _reqFormName(self, name):
        form = self.forms.get(name)
        if form is None:
            raise s_exc.NoSuchForm.init(name)
        return form

    def addType(self, typename, basename, typeopts, typeinfo, skipinit=False):
        assert typename not in self.types, f'{typename} type already present in model'

        base = self.types.get(basename)
        if base is None:
            raise s_exc.NoSuchType(name=basename)

        # The array type is a prop-only structural container declared inline on a property
        # (an anonymous clone); it may not be the base for a named type.
        if base.isarray:
            mesg = f'The array type may only be used inline on a property, not as the base ' \
                   f'for a named type ({typename}).'
            raise s_exc.BadTypeDef(mesg=mesg, name=typename)

        newtype = base.extend(typename, typeopts, typeinfo, skipinit=skipinit)

        if newtype.deprecated:
            mesg = f'The type {typename} is based on a deprecated type {newtype.name} which ' \
                   f'will be removed in 4.0.0.'
            logger.warning(mesg)

        self.types[typename] = newtype

        if not skipinit:
            self._modeldef['types'].append(newtype.getTypeDef())

        self._clearCaches()

    def reqVirtTypes(self, virts):

        for (name, tdef, info) in virts:
            if self.types.get(tdef[0]) is None:
                raise s_exc.NoSuchType(name=tdef[0])

    def mergeVirts(self, v0, v1):
        types = {}
        infos = {}

        for (name, typedef, info) in v0:

            if typedef is not None:
                types[name] = typedef

            infos.setdefault(name, {})
            infos[name].update(info)

        for (name, typedef, info) in v1:

            if typedef is not None:
                types[name] = typedef

            infos.setdefault(name, {})
            infos[name].update(info)

        virts = []
        for name, info in infos.items():
            virts.append((name, types.get(name), info))

        return tuple(virts)

    def addForm(self, formname, forminfo, propdefs, checks=True):

        if not s_grammar.isFormName(formname):
            mesg = f'Invalid form name {formname}'
            raise s_exc.BadFormDef(name=formname, mesg=mesg)

        if self.forms.get(formname) is not None:
            raise s_exc.DupName(mesg=f'Form name conflicts with existing form: {formname}')

        if self.ifaces.get(formname) is not None:
            raise s_exc.DupName(mesg=f'Form name conflicts with existing interface: {formname}')

        if (_type := self.types.get(formname)) is None:
            raise s_exc.NoSuchType(name=formname)

        if _type.virtstor:
            mesg = 'Forms cannot be created from types with editable virtual properties.'
            raise s_exc.BadFormDef(mesg=mesg, name=formname)

        for propdef in propdefs:
            if len(propdef) != 3:
                mesg = f'Invalid propdef tuple length: {len(propdef)}, expected 3'
                raise s_exc.BadPropDef(mesg=mesg, valu=propdef)

        # all of the form is checked before any of it is added, so one which fails leaves nothing behind
        pform = self.form(_type.subof)
        (form, props, ifaces) = self._reqFormDef(formname, _type, pform, forminfo, propdefs)

        if checks:
            self._checkFormDisplay(form, props=props)

        self.forminfos[formname] = forminfo

        if pform is not None:
            self.childforms[pform.name].append(formname)

        self.forms[formname] = form
        self.props[formname] = form

        for (propname, (typedef, propinfo, ptype, iprops)) in props.items():

            prop = Prop(self, form, propname, typedef, propinfo, ptype=ptype)
            self.props[prop.full] = prop

            for iprop in iprops:
                prop.ifaces.append(iprop)
                if prop.full not in (fulls := self.ifaceprops[iprop]):
                    fulls.append(prop.full)

        for (ifname, iface) in ifaces:

            if iface.get('deprecated'):
                mesg = f'Form {form.name} depends on deprecated interface {ifname} which will be removed in 4.0.0'
                logger.warning(mesg)

            form.ifaces[ifname] = iface
            if form.name not in (forms := self.formsbyiface[ifname]):
                forms.append(form.name)

                if (iprops := self.polypropsbyiface.get(ifname)):
                    self.propsbytype[form.name] |= iprops

                if (iprops := self.polyarraysbyiface.get(ifname)):
                    self.arraysbytype[form.name] |= iprops

        if hasattr(_type, 'postFormInit'):
            _type.postFormInit(form)

        self._clearCaches()

        return form

    def _reqFormDef(self, formname, _type, pform, forminfo, propdefs):
        '''
        Resolve and check a form, its props, and its interfaces, without adding any of them.

        Returns:
            tuple: The Form, the (typedef, info, type, ifaceprops) of each of its props by
                   name, and the (name, iface) of each of its interfaces.
        '''
        if pform is not None:
            forminfo = pform.info | forminfo

            child_propnames = {pdef[0] for pdef in propdefs}

            pprops = [
                (prop.name, prop.typedef, prop.info)
                for prop in pform.props.values()
                if (not prop.ifaces or 'raw' in prop.info) and prop.name not in child_propnames
            ]

            propdefs = tuple(pprops) + propdefs

        virts = []

        if (typevirts := _type.info.get('virts')) is not None:
            virts = self.mergeVirts(virts, typevirts)

        if (formvirts := forminfo.get('virts')) is not None:
            virts = self.mergeVirts(virts, formvirts)

        if virts:
            self.reqVirtTypes(virts)
            forminfo['virts'] = virts

        form = Form(self, formname, forminfo)

        template = {}
        for ifname, ifinfo in form.type.info.get('interfaces', ()):
            iface = self._reqIface(ifname)
            self._prepIfaceTemplate(iface, ifinfo, template=template)

        template.update(form.type.info.get('template', {}))
        template['$self'] = form.full

        propdefs = self._resolveInheritedTypedefs(form, propdefs)

        props = {}
        for propname, typedef, propinfo in self.processPropdefs(propdefs, formname=formname):

            rawinfo = propinfo.get('raw', propinfo)
            propinfo = self._convertTemplate(rawinfo, form.name, template)
            propinfo['raw'] = rawinfo

            props[propname] = (typedef, propinfo, self._reqPropDef(form, propname, typedef, propinfo), [])

        # interfaces are listed in typeinfo for the form to
        # maintain backward compatibility for populated models
        ifaces = []
        for ifname, ifinfo in form.type.info.get('interfaces', ()):
            self._reqFormIface(form, ifname, ifinfo, props, ifaces)

        form.deconflict = self.reqFormDeconflict(form.name, form.type, form.type.info.get('interfaces', ()), props)

        return (form, props, ifaces)

    def _iterFormIfaces(self, ifaces):
        # yield (name, iface, prefix) in the order _reqFormIface() adds them to a form
        for ifname, ifinfo in ifaces:
            iface = self._reqIface(ifname)
            yield ifname, iface, ifinfo.get('prefix', iface.get('prefix'))
            yield from self._iterFormIfaces(iface.get('interfaces', ()))

    def reqFormDeconflict(self, formname, formtype, ifaces, propnames):
        '''
        Get the effective guid deconfliction strategies for a form.

        Args:
            formname (str): The name of the form.
            formtype (synapse.lib.types.Type): The type of the form.
            ifaces (list): The (name, info) interfaces of the form.
            propnames (list): Names of the form's properties, besides those of its interfaces.

        Returns:
            tuple: The strategy dictionaries, which are empty if the form has none.

        Raises:
            s_exc.BadFormDef: If the strategies are from a prefixed interface or use a property the form does not have.
        '''
        if not isinstance(formtype, s_types.Guid):
            return ()

        propnames = set(propnames)

        # an interface reached by more than one path keeps its first position and last info
        ifdefs = {}
        for ifname, iface, prefix in self._iterFormIfaces(ifaces):

            ifdefs[ifname] = (iface, prefix)

            for propname, _, _ in iface.get('props', ()):

                if prefix:
                    propname = f'{prefix}:{propname}' if propname else prefix

                if propname:
                    propnames.add(propname)

        # a form level value, including an empty one, wins over the first interface which declares one
        deconf = formtype.opts.get('deconflict')
        if deconf is None:
            for ifname, (iface, prefix) in ifdefs.items():
                if (deconf := iface.get('deconflict')):

                    if prefix:
                        mesg = f'Form {formname} uses deconflict strategies from interface {ifname} ' \
                               f'which is added with a prefix. Deconflict strategies are not supported on prefixed interfaces.'
                        raise s_exc.BadFormDef(mesg=mesg, name=formname, interface=ifname)

                    break

        if not deconf:
            return ()

        for strat in deconf:
            for name in strat['props'] + strat['unsets']:
                if name not in propnames:
                    mesg = f'Deconflict strategy for form {formname} uses property {name} which is not on the form.'
                    raise s_exc.BadFormDef(mesg=mesg, name=formname, prop=name)

        return deconf

    def _checkFormDisplay(self, form, props=None):
        '''
        Check the display columns of a form, from its props, or from the props it
        will have, see _reqFormDef(), before it is added.
        '''
        formtype = self.types.get(form.full)

        display = formtype.info.get('display')
        if display is None:
            return

        for column in display.get('columns', ()):
            coltype = column.get('type')
            colopts = column.get('opts')

            if coltype == 'prop':
                self._checkDisplayColumn(form, colopts.get('name'), props=props)

            else:
                mesg = f'Form {form.name} defines column with invalid type ({coltype}).'
                raise s_exc.BadFormDef(mesg=mesg)

    def _checkDisplayColumn(self, form, propname, props=None):
        '''
        Confirm that a display column property path resolves within the model.

        A step through a poly property may land on any of the forms which the poly
        accepts, so the remainder of the path must resolve for at least one of them.
        This is the same rule the UI uses when it resolves an embed path.

        The last step may end in a virtual property, such as period.min, which the
        property's type, or one of the types a poly property accepts, must offer.

        A path which starts with "." and has no "::" steps names a virtual property
        of the form's own type, such as .port, which that type must offer.
        '''
        if propname.startswith('.') and '::' not in propname:
            virt = propname[1:]
            if virt not in form.type.virts:
                mesg = (f'Form {form.name} defines prop column {propname}'
                        f' but {form.name} has no virtual property named {virt}.')
                raise s_exc.BadFormDef(mesg=mesg)

            return

        def getProp(curform, name):
            if props is None or curform is not form:
                return curform.prop(name)

            if (pdef := props.get(name)) is not None:
                return DisplayStep(f'{form.name}:{name}', pdef[2])

        curforms = (form,)
        parts = propname.split('::')

        # a leading "." is a primary virt, which a "::" step never reaches
        virt = None
        if parts[-1].find('.') > 0:
            parts[-1], virt = parts[-1].split('.', 1)

        for i, partname in enumerate(parts):

            steps = [step for step in [getProp(curform, partname) for curform in curforms]
                     if step is not None]

            if not steps:
                formnames = ', '.join(sorted(curform.full for curform in curforms))
                mesg = (f'Form {form.name} defines prop column {propname}'
                        f' but {formnames} has no property named {partname}.')
                raise s_exc.BadFormDef(mesg=mesg)

            if i == len(parts) - 1:
                if virt is not None and not self._getPivVirtTypes([step.type for step in steps], virt):
                    propnames = ', '.join(sorted(step.full for step in steps))
                    mesg = (f'Form {form.name} defines prop column {propname}'
                            f' but property {propnames} has no virtual property named {virt}.')
                    raise s_exc.BadFormDef(mesg=mesg)

                return

            curforms = []
            for step in steps:
                curforms.extend(self._getDisplayStepForms(step, form))

            if not curforms:
                propnames = ', '.join(sorted(step.full for step in steps))
                mesg = (f'Form {form.name} defines prop column {propname}'
                        f' but property {propnames} does not reference a form.')
                raise s_exc.NoSuchForm(mesg=mesg)

    def _getDisplayStepForms(self, prop, form):
        '''
        Return the forms which a display column property path may step through,
        including the form whose columns are checked, which may not be added yet.

        Only the forms named by a poly type are traversable, so a property which is
        not poly typed (an array) steps to no forms.
        '''
        if not prop.type.ispoly:
            return ()

        stepforms = [form if ptyp.name == form.name else self.form(ptyp.name) for ptyp in prop.type.getTypeSet()]
        return [stepform for stepform in stepforms if stepform is not None]

    def delForm(self, formname):

        form = self.forms.get(formname)
        if form is None:
            return

        # form.ifaces keeps one entry per name, so read the props instead
        ifaceprops = {name for name, prop in form.props.items() if prop.ifaces}

        parentform = None
        parentprops = set()
        if len(form.formtypes) > 1:
            parentform = self.forms.get(form.formtypes[1])
            parentprops.update([name for name in parentform.props.keys() if name not in ifaceprops])

        formprops = []
        for propname, prop in form.props.items():
            if propname in ifaceprops or propname in parentprops:
                continue
            formprops.append(prop)

        if formprops:
            propnames = ', '.join(prop.name for prop in formprops)
            mesg = f'Form has extended properties: {propnames}'
            raise s_exc.CantDelForm(mesg=mesg)

        for ifname, ifinfo in form.type.info.get('interfaces', ()):
            self._delFormIface(form, ifname, ifinfo)

        for propname in parentprops:
            self.delFormProp(formname, propname)

        self.forms.pop(formname, None)
        self.props.pop(formname, None)
        self.forminfos.pop(formname, None)

        if parentform:
            self.childforms[parentform.name].remove(formname)

        self._clearCaches()

    def addIface(self, name, info):
        if name in self.forminfos is not None:
            raise s_exc.DupName(mesg=f'Interface name conflicts with existing form: {name}')

        if self.ifaces.get(name) is not None:
            raise s_exc.DupName(mesg=f'Interface name conflicts with existing interface: {name}')

        if (deconf := info.get('deconflict')) is not None:
            info = info | {'deconflict': s_types._reqValidDeconflict(name, deconf)}

        self.ifaces[name] = info
        self._clearCaches()

    def _isTypeDeclared(self, ptyp, typename):
        if ptyp.name == typename:
            return True

        return ptyp.ispoly and typename in ptyp.typeset

    def reqTypeNotInUse(self, typename):
        # only props declared with the type block deleting it, not ones found through an interface
        if (props := self.propsbytype.get(typename)) is not None:
            if any(self._isTypeDeclared(prop.type, typename) for prop in props.values()):
                mesg = f'Cannot delete type {typename} as it is still in use by properties.'
                raise s_exc.CantDelType(mesg=mesg, name=typename)

        if self.tagpropsbytype.get(typename):
            mesg = f'Cannot delete type {typename} as it is still in use by tag properties.'
            raise s_exc.CantDelType(mesg=mesg, name=typename)

        if (props := self.arraysbytype.get(typename)) is not None:
            if any(self._isTypeDeclared(prop.type.arraytype, typename) for prop in props.values()):
                mesg = f'Cannot delete type {typename} as it is still in use by array properties.'
                raise s_exc.CantDelType(mesg=mesg, name=typename)

        for _type in self.types.values():
            if typename in _type.info['bases']:
                mesg = f'Cannot delete type {typename} as it is still in use by other types.'
                raise s_exc.CantDelType(mesg=mesg, name=typename)

    def addExtTypesForms(self, types, forms):
        '''
        Add extended types and forms in the order they depend on each other, since
        one may be based on, or name in its type options, one which sorts after it.

        Args:
            types (list): The (name, base, opts, info) of each extended type.
            forms (list): The (name, base, opts, info) of each extended form.

        Returns:
            tuple: The forms which were added, and the (kind, name, exc) of each type
                   or form which could not be, with the error it last raised.
        '''
        added = []
        todo = [('type', tdef) for tdef in types] + [('form', fdef) for fdef in forms]

        while todo:

            retry = []
            for (kind, (name, base, opts, info)) in todo:

                try:
                    self.addType(name, base, opts, info)
                except Exception as e:
                    retry.append((kind, (name, base, opts, info), e))
                    continue

                if kind == 'type':
                    continue

                try:
                    added.append(self.addForm(name, {}, ()))
                except Exception as e:
                    self.delType(name)
                    retry.append((kind, (name, base, opts, info), e))

            # once a pass adds nothing, what is left cannot be added
            if len(retry) == len(todo):
                return (added, [(kind, edef[0], e) for (kind, edef, e) in retry])

            todo = [(kind, edef) for (kind, edef, _) in retry]

        return (added, [])

    def delType(self, typename):

        _type = self.types.get(typename)
        if _type is None:
            return

        self.reqTypeNotInUse(typename)

        self.types.pop(typename, None)
        self.propsbytype.pop(typename, None)
        self.arraysbytype.pop(typename, None)
        self.tagpropsbytype.pop(typename, None)
        self._clearCaches()

    def addFormProp(self, formname, propname, tdef, info):
        form = self.forms.get(formname)
        if form is None:
            raise s_exc.NoSuchForm.init(formname)

        self._reqValidPropTypedef(propname, tdef, info, formname=formname)

        # An array prop keeps its element typedef raw so the Array type can be
        # reconstructed from it and the 'array' prop info key.
        if 'array' not in info:
            try:
                tdef = self.convertTypedef(tdef)
            except s_exc.NoSuchType:
                typename = tdef[0] if isinstance(tdef[0], str) else str(tdef[0])
                mesg = f'No type named {typename} while declaring prop {formname}:{propname}.'
                raise s_exc.NoSuchType(mesg=mesg, name=typename) from None

        return self._addFormProp(form, propname, tdef, info)

    def _resolveInheritedTypedefs(self, form, propdefs):

        # Allow a prop to declare a None typedef to dynamically resolve its
        # type from a parent form or an implemented interface which declares a
        # prop of the same name. This lets a form override the info (e.g. doc)
        # of an inherited prop without restating its type. Form props are added
        # before interfaces are processed (and _reqFormIface defers to existing
        # form props), so the form's override is preserved.
        if not any(typedef is None for (_, typedef, _) in propdefs):
            return propdefs

        inherited = {}

        if (pform := self.form(form.type.subof)) is not None:
            for prop in pform.props.values():
                inherited.setdefault(prop.name, (prop.typedef, prop.info.get('array')))

        for ifname, ifinfo in form.type.info.get('interfaces', ()):
            self._collectIfaceTypedefs(form, ifname, ifinfo, inherited)

        realdefs = []
        for (name, typedef, info) in propdefs:

            if typedef is None:
                inh = inherited.get(name)
                if inh is None:
                    mesg = f'Prop {form.name}:{name} declares a None type to inherit ' \
                           f'its type but no parent form or interface declares {name}.'
                    raise s_exc.BadPropDef(mesg=mesg, name=name, form=form.name)

                typedef, arrayinfo = inh

                # Inherit the parent/interface 'array' container opts unless the child
                # restated them, so a None-typedef override of an array prop stays an array.
                if arrayinfo is not None and 'array' not in info:
                    info = dict(info)
                    info['array'] = arrayinfo

            realdefs.append((name, typedef, info))

        return tuple(realdefs)

    def _collectIfaceTypedefs(self, form, name, ifinfo, inherited):

        iface = self._prepFormIface(form, self._reqIface(name), ifinfo)

        for propname, typedef, propinfo in iface.get('props', ()):
            if typedef is not None:
                inherited.setdefault(propname, (typedef, propinfo.get('array')))

        for subname, subinfo in iface.get('interfaces', ()):
            self._collectIfaceTypedefs(form, subname, subinfo, inherited)

    def _addFormProp(self, form, name, tdef, info):

        ptype = self._reqPropDef(form, name, tdef, info)

        for formname in self.getChildForms(form.name):
            form = self.form(formname)
            prop = Prop(self, form, name, tdef, info, ptype=ptype)
            ptype = None

            self.props[prop.full] = prop

        self._clearCaches()

        return prop

    def _reqPropDef(self, form, name, tdef, info):
        '''
        Check what adding a prop to a form would reject, without adding it.

        Returns:
            synapse.lib.types.Type: The type of the prop.
        '''
        virts = []

        # An array prop declares its element type in the typedef slot and its container
        # opts under the 'array' info key; the Array type validates the element itself.
        if 'array' not in info:

            (basename, typeinfo) = tdef

            if self.types.get(basename) is None:
                mesg = f'No type named {basename} while declaring prop {form.name}:{name}.'
                raise s_exc.NoSuchType(mesg=mesg, name=basename)

            for typename in typeinfo.get('types', ()):
                _type = self.types.get(typename)
                if _type is None:
                    mesg = f'No type named {typename} while declaring prop {form.name}:{name}.'
                    raise s_exc.NoSuchType(mesg=mesg, name=name)

                if (typevirts := _type.info.get('virts')) is not None:
                    virts = self.mergeVirts(virts, typevirts)

        if (propvirts := info.get('virts')) is not None:
            virts = self.mergeVirts(virts, propvirts)

        if virts:
            self.reqVirtTypes(virts)
            info['virts'] = virts

        reqValidPropDepr(f'{form.name}:{name}', info.get('deprecated', False))

        return self.getPropTypeClone(tdef, info)

    def _reqIface(self, name):
        iface = self.ifaces.get(name)
        if iface is None:
            raise s_exc.NoSuchIface.init(name)
        return iface

    def _prepIfaceTemplate(self, iface, ifinfo, template=None):

        # outer interface templates take precedence
        if template is None:
            template = {}

        for subname, subinfo in iface.get('interfaces', ()):
            subi = self._reqIface(subname)
            self._prepIfaceTemplate(subi, subinfo, template=template)

        template.update(iface.get('template', {}))
        template.update(ifinfo.get('template', {}))

        return template

    def _convertTemplate(self, item, formname, template):

        if isinstance(item, str):

            if item == '$self':
                return formname

            item = s_common.format(item, **template)

            # warn but do not blow up. there may be extended model elements
            # with {}s which are not used for templates...
            if item.find('{') != -1: # pragma: no cover
                logger.warning(f'Missing template specifier in: {item} on {formname}')

            return item

        if isinstance(item, dict):
            return {self._convertTemplate(k, formname, template): self._convertTemplate(v, formname, template) for (k, v) in item.items()}

        if isinstance(item, (list, tuple)):
            return tuple([self._convertTemplate(v, formname, template) for v in item])

        return item

    def _prepFormIface(self, form, iface, ifinfo):

        prefix = iface.get('prefix')
        prefix = ifinfo.get('prefix', prefix)

        template = self._prepIfaceTemplate(iface, ifinfo)
        template.update(form.type.info.get('template', {}))
        template['$self'] = form.full

        iface = self._convertTemplate(iface, form.name, template)

        if prefix is not None:

            props = []
            for propname, typeinfo, propinfo in iface.get('props'):

                if prefix:
                    if propname:
                        propname = f'{prefix}:{propname}'
                    else:
                        propname = prefix

                # allow a property named by the prefix to fall away if prefix is ""
                if propname:
                    props.append((propname, typeinfo, propinfo))

            iface['props'] = tuple(props)

        return iface

    def _reqFormIface(self, form, name, ifinfo, props, ifaces, ifaceparents=None):
        '''
        Resolve and check an interface of a form, and those it has, adding to the props
        and interfaces of _reqFormDef() without adding any of them.
        '''
        iface = self._prepFormIface(form, self._reqIface(name), ifinfo)

        for propname, typedef, propinfo in self.processPropdefs(iface.get('props', ()), formname=form.name):

            # allow form props to take precedence
            if (pdef := props.get(propname)) is None:
                pdef = props[propname] = (typedef, propinfo, self._reqPropDef(form, propname, typedef, propinfo), [])

            # an interface may be reached by more than one path
            for iname in (name, *(ifaceparents or ())):
                if (iprop := f'{iname}:{propname}') not in pdef[3]:
                    pdef[3].append(iprop)

        ifaces.append((name, iface))

        for subname, subinfo in iface.get('interfaces', ()):

            if ifaceparents is None:
                subparents = [name]
            else:
                subparents = ifaceparents + [name]

            self._reqFormIface(form, subname, subinfo, props, ifaces, ifaceparents=subparents)

    def _delFormIface(self, form, name, ifinfo, ifaceparents=None):

        if (iface := self.ifaces.get(name)) is None:
            return

        iface = self._prepFormIface(form, iface, ifinfo)

        # an interface may be reached by more than one path
        for propname, typedef, propinfo in iface.get('props', ()):
            fullprop = f'{form.name}:{propname}'
            if form.prop(propname) is not None:
                self.delFormProp(form.name, propname)

            if fullprop in (fulls := self.ifaceprops[f'{name}:{propname}']):
                fulls.remove(fullprop)

            if ifaceparents is not None:
                for iname in ifaceparents:
                    if fullprop in (fulls := self.ifaceprops[f'{iname}:{propname}']):
                        fulls.remove(fullprop)

        form.ifaces.pop(name, None)
        if form.name in (forms := self.formsbyiface[name]):
            forms.remove(form.name)

        for subname, subinfo in iface.get('interfaces', ()):

            if ifaceparents is None:
                subparents = [name]
            else:
                subparents = ifaceparents + [name]

            self._delFormIface(form, subname, subinfo, ifaceparents=subparents)

    def delTagProp(self, name):
        if (prop := self.tagprops.pop(name, None)) is not None:
            self.tagpropsbytype[prop.type.name].pop(name, None)
            self._clearCaches()
        return prop

    def addTagProp(self, name, tdef, info):
        if name in self.tagprops:
            raise s_exc.DupTagPropName(mesg=name)

        prop = TagProp(self, name, tdef, info)
        self.tagprops[name] = prop

        if prop.type.deprecated:
            mesg = f'The tag property {prop.name} is using a deprecated type {prop.type.name} which will' \
                   f' be removed in 4.0.0'
            logger.warning(mesg)

        self._clearCaches()

        return prop

    def getTagProp(self, name):
        return self.tagprops.get(name)

    def delFormProp(self, formname, propname):

        form = self.forms.get(formname)
        if form is None:
            raise s_exc.NoSuchForm.init(formname)

        prop = form.delProp(propname)
        if prop is None:
            name = f'{formname}:{propname}'
            mesg = f'No prop {name}'
            raise s_exc.NoSuchProp(mesg=mesg, name=name)

        self.props.pop(prop.full, None)
        self.props.pop((form.name, prop.name), None)

        if not prop.type.isarray:
            self.propsbytype[prop.type.name].pop(prop.full, None)

            if prop.type.ispoly:
                if (ifaces := prop.type.ifaces) is not None:
                    for iface in ifaces:
                        self.polypropsbyiface[iface].pop(prop.full, None)
                        for fname in self.formsbyiface.get(iface, ()):
                            self.propsbytype[fname].pop(prop.full, None)

                if prop.type.typeset:
                    for tname in prop.type.typeset:
                        self.propsbytype[tname].pop(prop.full, None)

        else:
            self.arraysbytype[prop.type.arraytype.name].pop(prop.full, None)

            if (ifaces := prop.type.arraytype.ifaces) is not None:
                for iface in ifaces:
                    self.polyarraysbyiface[iface].pop(prop.full, None)
                    for fname in self.formsbyiface.get(iface, ()):
                        self.arraysbytype[fname].pop(prop.full, None)

            if prop.type.arraytype.typeset:
                for tname in prop.type.arraytype.typeset:
                    self.arraysbytype[tname].pop(prop.full, None)

        if (kids := self.childforms.get(formname)) is not None:
            for kid in kids:
                self.delFormProp(kid, propname)

        self._clearCaches()

    def type(self, name):
        '''
        Return a synapse.lib.types.Type by name.
        '''
        return self.types.get(name)

    def reqType(self, name):
        if (tobj := self.types.get(name)) is not None:
            return tobj

        raise s_exc.NoSuchType(mesg=f'No type named {name}.', name=name)

    def prop(self, name):
        return self.props.get(name)

    def form(self, name):
        return self.forms.get(name)

    def reqForm(self, name):
        form = self.forms.get(name)
        if form is not None:
            return form

        mesg = f'No form named {name}.'
        if (prevname := self.formprevnames.get(name)) is not None:
            mesg += f' Did you mean {prevname}?'

        raise s_exc.NoSuchForm(mesg=mesg, name=name)

    def tagprop(self, name):
        return self.tagprops.get(name)

    def edge(self, edgetype):
        return self._valid_edges.get(edgetype)

    def edgeIsValid(self, n1form, verb, n2form):
        if self._valid_edges.get((n1form, verb, n2form)):
            return True
        if self._valid_edges.get((None, verb, None)):
            return True
        if self._valid_edges.get((None, verb, n2form)):
            return True
        if self._valid_edges.get((n1form, verb, None)):
            return True
        return False
